"""Offline preparation of the non-slope model inputs."""

from contextlib import ExitStack
from hashlib import sha256
from math import ceil, floor
import json

import numpy as np
import osmium
import pyogrio.raw
import rasterio as rio
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds
from scipy.ndimage import distance_transform_edt
from shapely import from_wkb, make_valid, to_wkb, transform

from spatial import Grid, boundary_at, local_soil_vrt, pinned_files, tiled_vrt


STAGE_INPUT_ROLES = {
    'osm_features': ('access_and_constraints',),
    'osm_masks': ('access_and_constraints', 'boundary'),
    'access': ('access_and_constraints', 'boundary'),
    'category_rasters': ('land_cover', 'surface_water', 'boundary'),
    'soil_ph': ('soil', 'boundary'),
    'soil_soc': ('soil', 'surface_water', 'boundary'),
    'rainfall': ('rainfall', 'boundary'),
    'water_distance': ('surface_water', 'boundary'),
}


def stage_signature(name, config, catalogue, recipe_digest):
    pins = {}
    for role in STAGE_INPUT_ROLES[name]:
        source_id = config['source_ids'][role]
        source = catalogue['sources'][source_id]
        files = source['files']
        if role == 'soil':
            prefix = 'phh2o_' if name == 'soil_ph' else 'soc_'
            files = [record for record in files if record['path'].startswith(prefix)]
        pins[source_id] = sorted(files, key=lambda record: record['path'])
    scoped = json.dumps([recipe_digest, config, pins], sort_keys=True, default=str).encode('utf-8')
    return sha256(scoped).hexdigest()


class OsmInputs(osmium.SimpleHandler):
    def __init__(self, settings, crs, river_buffer, output):
        super().__init__()
        self.settings = settings
        self.crs = crs
        self.river_buffer = river_buffer
        self.output = output
        self.project = Transformer.from_crs('EPSG:4326', crs, always_xy=True).transform
        self.factory = osmium.geom.WKBFactory()
        self.kinds = ('roads', 'settlements', 'rivers', 'protected')
        self.pending = {key: [] for key in self.kinds}
        self.counts = {key: 0 for key in self.kinds}
        self.rejected = {key: 0 for key in self.kinds}

    def save(self, key, build_geometry, feature):
        try:
            geometry = from_wkb(build_geometry(feature))
        except (RuntimeError, osmium.InvalidLocationError):
            self.rejected[key] += 1
            return
        geometry = make_valid(transform(geometry, self.project, interleaved=False))
        if key == 'rivers':
            geometry = geometry.buffer(self.river_buffer)
        if geometry.is_empty:
            self.rejected[key] += 1
            return
        self.pending[key].append(to_wkb(geometry))
        if len(self.pending[key]) == 10_000:
            self.flush(key)

    def flush(self, key):
        pending = self.pending[key]
        if pending:
            # GeoPackage retains an R-tree index for windowed rasterization.
            pyogrio.raw.write(
                self.output, np.asarray(pending, dtype=object), [], [],
                layer=key, driver='GPKG', geometry_type='Unknown', crs=self.crs,
                append=self.counts[key] > 0,
            )
            self.counts[key] += len(pending)
            pending.clear()

    def node(self, node):
        if node.tags.get('place') in self.settings['settlement_place_values']:
            self.save('settlements', self.factory.create_point, node)

    def way(self, way):
        if way.tags.get('waterway') == self.settings['river_waterway_value']:
            self.save('rivers', self.factory.create_linestring, way)
        if way.tags.get('highway') in self.settings['road_highway_values'] and not any(
            way.tags.get(key) in self.settings['restricted_access_values']
            for key in self.settings['restricted_access_tags']
        ):
            self.save('roads', self.factory.create_linestring, way)

    def area(self, area):
        if area.tags.get('boundary') in self.settings['protected_boundary_values']:
            self.save('protected', self.factory.create_multipolygon, area)
        if area.tags.get('place') in self.settings['settlement_place_values']:
            self.save('settlements', self.factory.create_multipolygon, area)


def read_osm(source, output, config):
    partial = output.with_name('extracting.gpkg')
    partial.unlink(missing_ok=True)
    handler = OsmInputs(config['inputs']['osm'], config['grid']['crs'],
                        config['constraints']['river_buffer_m'], partial)
    handler.apply_file(str(source), locations=True, idx='flex_mem')
    for key in handler.kinds:
        handler.flush(key)
    if not all(handler.counts.values()):
        raise ValueError(f'Missing OSM feature category {handler.counts}')
    partial.replace(output)
    return {'written': handler.counts, 'rejected_geometry': handler.rejected}


def write_categorical(vrt, grid, target, nodata, method):
    with rio.open(vrt) as source, grid.view(source, method, nodata, 'uint8') as view:
        with grid.raster(target, 'uint8', nodata) as destination:
            for window in grid.windows():
                destination.write(view.read(1, window=window), 1, window=window)


def write_masks(grid, boundary, osm, work):
    with ExitStack() as stack:
        layers = ('roads', 'settlements', 'rivers', 'protected')
        destinations = {
            name: stack.enter_context(grid.raster(work / f'{name}.tif', 'uint8', None))
            for name in (*layers, 'boundary')
        }
        for window in grid.windows():
            bounds = rio.windows.bounds(window, grid.transform)
            destinations['boundary'].write(grid.burn([boundary], window), 1, window=window)
            for name in layers:
                _, _, records, _ = pyogrio.raw.read(osm, layer=name, bbox=bounds)
                data = grid.burn(from_wkb(records), window, all_touched=name == 'roads')
                destinations[name].write(data, 1, window=window)


def limited_distance(targets, resolution, cap):
    if not targets.any():
        return np.full(targets.shape, cap, dtype='float32')
    distances = distance_transform_edt(~targets, sampling=resolution)
    return np.minimum(distances, cap).astype('float32')


def write_distance(source, grid, target, cap, targets_from_values):
    resolution = grid.transform.a
    pad = ceil(cap / resolution) + 1
    with rio.open(source) as dataset, grid.raster(target, 'float32', None) as destination:
        for window in grid.windows(1024):
            halo = grid.halo(window, pad)
            targets = targets_from_values(dataset.read(1, window=halo))
            distances = limited_distance(targets, resolution, cap)
            row = int(window.row_off - halo.row_off)
            col = int(window.col_off - halo.col_off)
            result = distances[row: row + int(window.height), col: col + int(window.width)]
            destination.write(result, 1, window=window)


def soil_grid_products(grid, soil_grid, soil_files, work, boundary, seasonality, config, properties):
    settings = config['inputs']['soil']
    selected_tiles = {path.resolve() for path in soil_files if path.suffix == '.tif'}
    depths = settings['depths_cm']
    total_depth = sum(bottom - top for top, bottom in depths)
    method = Resampling[settings['resampling']]
    percentile_range = None
    for prefix, name in properties.items():
        projected = work / f'{name}_250m.tif'
        samples = []
        with ExitStack() as stack:
            sources = []
            for top, bottom in depths:
                vrt_name = f'{prefix}_{top}-{bottom}cm_mean.vrt'
                source = next(path for path in soil_files if path.name == vrt_name)
                sanitized = work / vrt_name
                local_soil_vrt(source, sanitized, selected_tiles, boundary, soil_grid.crs)
                vrt = stack.enter_context(rio.open(sanitized))
                sources.append(stack.enter_context(soil_grid.view(vrt, method, np.nan, 'float32')))
            jrc = stack.enter_context(rio.open(seasonality))
            jrc_settings = config['inputs']['jrc']
            water = stack.enter_context(soil_grid.view(
                jrc, Resampling[jrc_settings['resampling']], jrc_settings['unknown_code'], 'uint8',
            ))
            with soil_grid.raster(projected, 'float32', np.nan) as result:
                for window in soil_grid.windows():
                    composite = sum(
                        src.read(1, window=window) * (bottom - top)
                        for src, (top, bottom) in zip(sources, depths, strict=True)
                    ) / (total_depth * settings['stored_value_per_unit'])
                    lower, upper = (0, 14) if name == 'soil_ph' else (0, 1000)
                    composite[(composite < lower) | (composite > upper)] = np.nan
                    result.write(composite, 1, window=window)
                    if name == 'soil_organic_carbon':
                        jrc_values = water.read(1, window=window)
                        inland = soil_grid.burn([boundary], window).astype(bool)
                        eligible = inland & np.isfinite(composite) & (jrc_values < jrc_settings['permanent_water_code'])
                        samples.append(composite[eligible])
        if samples:
            quantiles = config['farmable']['soil_organic_carbon']
            values = np.concatenate(samples)
            if not values.size:
                raise ValueError('No valid Ghana land cells for SOC normalization')
            low, high = np.percentile(values, quantiles['percentile_limits'], method=quantiles['percentile_method'])
            if not low < high:
                raise ValueError('SOC normalization requires two distinct quantiles')
            percentile_range = {'lower_g_per_kg': float(low), 'upper_g_per_kg': float(high), 'samples': int(values.size)}
        with rio.open(projected) as source, grid.view(source, method, np.nan, 'float32') as view:
            with grid.raster(work / f'{name}.tif', 'float32', np.nan) as target:
                for window in grid.windows():
                    target.write(view.read(1, window=window), 1, window=window)
    return percentile_range


def write_rainfall(grid, files, boundary, work, settings):
    year_first, year_last = settings['years_inclusive']
    years = set(range(year_first, year_last + 1))
    file_years = {int(path.stem.rsplit('.', 1)[-1]) for path in files}
    if len(files) != len(years) or file_years != years or not settings['require_all_years']:
        raise ValueError('CHIRPS inputs must provide exactly the configured set of years')
    with rio.open(files[0]) as source:
        crs = source.crs
        affine = source.transform
        bounds = transform_bounds(grid.crs, crs, *boundary.bounds, densify_pts=21)
        raw_window = from_bounds(*bounds, transform=affine)
        col = max(0, floor(raw_window.col_off) - 2)
        row = max(0, floor(raw_window.row_off) - 2)
        end_col = min(source.width, ceil(raw_window.col_off + raw_window.width) + 2)
        end_row = min(source.height, ceil(raw_window.row_off + raw_window.height) + 2)
        window = Window(col, row, end_col - col, end_row - row)
        subset = Grid(crs, source.window_transform(window), int(window.height), int(window.width))
    total = np.zeros((subset.height, subset.width), dtype='float64')
    for path in files:
        with rio.open(path) as source:
            if source.crs != crs or source.transform != affine or source.width < end_col or source.height < end_row:
                raise ValueError(f'CHIRPS raster lattice changed for {path.name}')
            values = source.read(1, window=window, out_dtype='float32', masked=True).filled(np.nan)
            values[values < 0] = np.nan
            total += values
    mean_path = work / 'rainfall_annual_mean_native.tif'
    with subset.raster(mean_path, 'float32', np.nan) as output:
        output.write((total / len(files)).astype('float32'), 1)
    with rio.open(mean_path) as source, grid.view(
        source, Resampling[settings['resampling']], np.nan, 'float32',
    ) as view:
        with grid.raster(work / 'annual_rainfall.tif', 'float32', np.nan) as result:
            for dst in grid.windows():
                result.write(view.read(1, window=dst), 1, window=dst)


def prepare(raw, catalog, config, work, recipe_digest, only=None):
    def source(role):
        return pinned_files(raw, catalog, config['source_ids'][role])

    work.mkdir(parents=True, exist_ok=True)
    crs = config['grid']['crs']
    boundary = boundary_at(source('boundary')[0], crs)
    resolution = config['grid']['resolution_m']
    max_access_distance = int(max(config['buildable'][key][-1][0] for key in ('road_distance', 'settlement_distance')))
    grid = Grid.from_bounds(crs, boundary.buffer(max_access_distance + resolution).bounds, resolution)
    osm = work / 'osm_inputs.gpkg'

    def cached(name, outputs, run):
        inputs_digest = stage_signature(name, config, catalog, recipe_digest)
        marker = work / f'prepared_{name}.json'
        if marker.is_file() and all((work / output).is_file() for output in outputs):
            stored = json.loads(marker.read_text(encoding='utf-8'))
            if stored['inputs_digest'] == inputs_digest:
                print(f'Reusing {name} preparation', flush=True)
                return stored['result']
        print(f'Preparing {name}', flush=True)
        marker.unlink(missing_ok=True)
        result = run()
        temporary = marker.with_suffix('.partial')
        temporary.write_text(json.dumps({'inputs_digest': inputs_digest, 'result': result}), encoding='utf-8')
        temporary.replace(marker)
        return result

    def align_categories():
        categories = (
            ('land_cover', source('land_cover'), 0, config['inputs']['land_cover']['resampling']),
            ('seasonality', [path for path in source('surface_water') if path.name.startswith('seasonality_')],
             config['inputs']['jrc']['unknown_code'], config['inputs']['jrc']['resampling']),
        )
        for name, paths, nodata, method in categories:
            mosaic = work / f'{name}.vrt'
            tiled_vrt(paths, mosaic, nodata)
            write_categorical(mosaic, grid, work / f'{name}.tif', nodata, Resampling[method])

    def calculate_access():
        for name, access in (('roads', 'road_distance'), ('settlements', 'settlement_distance')):
            cap = config['buildable'][access][-1][0]
            write_distance(work / f'{name}.tif', grid, work / f'{access}.tif', cap, lambda values: values == 1)

    osm_evidence = None
    soc_stats = None
    if only in (None, 'osm'):
        osm_evidence = cached('osm_features', ['osm_inputs.gpkg'],
                              lambda: read_osm(source('access_and_constraints')[0], osm, config))
        cached('osm_masks', ['roads.tif', 'settlements.tif', 'rivers.tif', 'protected.tif', 'boundary.tif'],
               lambda: write_masks(grid, boundary, osm, work))
        cached('access', ['road_distance.tif', 'settlement_distance.tif'], calculate_access)
    if only in (None, 'natural'):
        cached('category_rasters', ['land_cover.tif', 'seasonality.tif'], align_categories)
        soil_grid = Grid.from_bounds(crs, boundary.buffer(1000).bounds,
                                     config['grid']['soil_statistics_resolution_m'])
        cached('soil_ph', ['soil_ph.tif'],
               lambda: soil_grid_products(grid, soil_grid, source('soil'), work, boundary,
                                          work / 'seasonality.tif', config, {'phh2o': 'soil_ph'}))
        soc_stats = cached('soil_soc', ['soil_organic_carbon.tif'],
                           lambda: soil_grid_products(grid, soil_grid, source('soil'), work, boundary,
                                                      work / 'seasonality.tif', config,
                                                      {'soc': 'soil_organic_carbon'}))
        cached('rainfall', ['annual_rainfall.tif'],
               lambda: write_rainfall(grid, source('rainfall'), boundary, work, config['inputs']['rainfall']))
        flood_buffer = config['buildable']['flood_exposure']['buffer_m']
        jrc = config['inputs']['jrc']
        cached('water_distance', ['water_distance.tif'],
               lambda: write_distance(
                   work / 'seasonality.tif', grid, work / 'water_distance.tif', flood_buffer + resolution,
                   lambda values: (values >= jrc['seasonal_codes_inclusive'][0]) & (values <= jrc['permanent_water_code']),
               ))
    return {
        'grid': {'crs': crs, 'resolution_m': resolution, 'width': grid.width, 'height': grid.height,
                 'transform': list(grid.transform)},
        'osm': osm_evidence,
        'soil_organic_carbon': soc_stats,
    }
