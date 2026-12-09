"""Convert the Ghana hard mask and overlapping model classes to GeoJSON."""

from collections import Counter
from contextlib import ExitStack
from functools import lru_cache
import json

import numpy as np
import rasterio as rio
from pyproj import Transformer
from rasterio.features import rasterize, shapes
from rasterio.windows import Window
from shapely import make_valid, prepare, segmentize, transform, union_all
from shapely.geometry import Polygon, box, mapping, shape

from score import MODELS, read_window, rules, score_models, views_from_inputs


def polygonal(geometry):
    if geometry.geom_type in ('Polygon', 'MultiPolygon'):
        return geometry
    if geometry.geom_type == 'GeometryCollection':
        parts = [polygonal(item) for item in geometry.geoms]
        return union_all([part for part in parts if not part.is_empty])
    return Polygon()


def class_shapes(values, affine):
    return [(polygonal(make_valid(shape(geometry))), int(code))
            for geometry, code in shapes(values, mask=values > 0, connectivity=4, transform=affine)]


def feature_geometry(raw, clip, tolerance):
    bounded = raw if clip is None else polygonal(raw.intersection(clip))
    if not tolerance or bounded.is_empty:
        return bounded
    candidate = polygonal(bounded.simplify(tolerance, preserve_topology=True).intersection(bounded))
    # On highly fragmented interfaces the safe inward simplification can drop
    # narrow lobes. Preserve at least 99% of each classified polygon's area.
    return candidate if candidate.area >= bounded.area * 0.99 else bounded


def summarize_regions(records, values, affine, statistics):
    count = len(records)
    if count == 0:
        return np.empty((len(statistics), 0))
    labels = rasterize(
        ((geometry, index) for index, (geometry, _) in enumerate(records, start=1)),
        out_shape=values.shape, transform=affine, fill=0, dtype='int32',
    )
    occupied = labels > 0
    chosen = labels[occupied]
    pixels = np.bincount(chosen, minlength=count + 1)[1:]
    if np.any(pixels == 0):
        raise ValueError('Polygon has no cells from its own classified raster')
    columns = []
    for item in statistics:
        weights = item[occupied]
        if not np.isfinite(weights).all():
            raise ValueError('Sieved model polygon extends over an unscored cell')
        columns.append(np.bincount(chosen, weights=weights, minlength=count + 1)[1:] / pixels)
    return np.asarray(columns)


class FeatureWriter:
    def __init__(self, stream, crs):
        self.stream = stream
        self.projector = Transformer.from_crs(crs, 'EPSG:4326', always_xy=True).transform
        self.inverse = Transformer.from_crs('EPSG:4326', crs, always_xy=True).transform
        self.feature_count = 0
        self.display_repairs = 0
        self.display_removed_m2 = 0.0
        stream.write('{"type":"FeatureCollection","features":[\n')

    def geographic(self, geometry):
        display = transform(geometry, self.projector, interleaved=False)
        return display if display.is_valid else polygonal(make_valid(display))

    def add(self, geometry, category, band, score_mean, limiting_factor, display=None, exclusions=()):
        display = self.geographic(geometry) if display is None else display
        area = geometry.area
        adjusted = False
        for excluded in exclusions:
            if excluded.intersects(display) and excluded.relate_pattern(display, 'T********'):
                display = polygonal(display.difference(excluded))
                adjusted = True
        if adjusted:
            # The export stores straight geographic segments. Clip intersections
            # introduced by projection, then measure the removed patches in UTM.
            self.display_repairs += 1
            if display.is_empty:
                self.display_removed_m2 += area
                return
            geographic_cut = polygonal(self.geographic(geometry).difference(display))
            removed = transform(segmentize(geographic_cut, 0.001), self.inverse, interleaved=False).area
            self.display_removed_m2 += removed
            area = max(0, area - removed)
        feature = {
            'type': 'Feature', 'id': self.feature_count + 1,
            'geometry': mapping(display),
            'properties': {'class': category, 'band': band, 'score_mean': score_mean,
                           'area_ha': round(area / 10_000, 4),
                           'limiting_factor': limiting_factor},
        }
        if self.feature_count:
            self.stream.write(',\n')
        self.stream.write(json.dumps(feature, allow_nan=False, separators=(',', ':')))
        self.feature_count += 1

    def finish(self):
        self.stream.write('\n]}\n')


def polygons_for_window(writer, classes, factors, scores, config, affine, clip, envelope, exclusions):
    output = {}
    small = Counter()
    classes_by_code = {1: 'low', 2: 'moderate', 3: 'high'}
    window_outline = envelope.boundary
    for model in MODELS:
        values = classes[model]
        records = class_shapes(values, affine)
        factor_keys = list(config[model]['weights'])
        means = summarize_regions(records, values, affine, [scores[model], *[factors[model][key] for key in factor_keys]])
        geometries = []
        for index, (geometry, band) in enumerate(records):
            if geometry.area < config['output']['sieve_below_ha'] * 10_000:
                small[f'{model}_small_interior_components' if not geometry.intersects(window_outline)
                      else f'{model}_small_tile_edge_fragments'] += 1
            mapped = feature_geometry(geometry, clip, config['output']['simplify_m'])
            if not mapped.is_empty:
                limiting = factor_keys[int(np.argmin(means[1:, index]))]
                writer.add(mapped, model, classes_by_code[band], round(float(means[0, index]), 6), limiting,
                           exclusions=exclusions)
                geometries.append(mapped)
        output[model] = union_all(geometries)
    return output, small


def vectorize(work, output, grid, boundary, slope, config, soc_stats):
    counts = Counter()
    areas = Counter()
    target = output / 'suitability.geojson'
    temporary = target.with_suffix('.geojson.partial')
    constraint_keys = config['constraints']['precedence']
    window_size = 512
    with ExitStack() as stack:
        inputs = views_from_inputs(stack, work, slope, grid)
        classes = {model: stack.enter_context(rio.open(work / f'{name}_class.tif'))
                   for model, name in MODELS.items()}
        constraints = stack.enter_context(rio.open(work / 'constraint_codes.tif'))
        stream = stack.enter_context(temporary.open('w', encoding='utf-8', newline='\n'))
        writer = FeatureWriter(stream, grid.crs)

        @lru_cache(maxsize=3 * (grid.width // window_size + 2))
        def constraint_chunk(col, row):
            window = Window(col, row, min(window_size, grid.width - col), min(window_size, grid.height - row))
            envelope = box(*rio.windows.bounds(window, grid.transform))
            if not boundary.intersects(envelope):
                return (), Polygon()
            clip = None if boundary.covers(envelope) else boundary.intersection(envelope)
            affine = rio.windows.transform(window, grid.transform)
            features = []
            for geometry, reason in class_shapes(constraints.read(1, window=window), affine):
                mapped = feature_geometry(geometry, clip, 0)
                if not mapped.is_empty:
                    features.append((mapped, writer.geographic(mapped), reason))
            display = union_all([feature[1] for feature in features])
            prepare(display)
            return features, display

        for window in grid.windows(window_size):
            envelope = box(*rio.windows.bounds(window, grid.transform))
            if not boundary.intersects(envelope):
                continue
            clip = None if boundary.covers(envelope) else boundary.intersection(envelope)
            affine = rio.windows.transform(window, grid.transform)
            values = read_window(inputs, window)
            factors, masks = rules(values, config, soc_stats)
            scores, _ = score_models(factors, masks, config)
            class_values = read_window(classes, window)
            col, row = int(window.col_off), int(window.row_off)
            exclusions = [
                constraint_chunk(x, y)[1]
                for y in range(max(0, row - window_size), min(grid.height, row + 2 * window_size), window_size)
                for x in range(max(0, col - window_size), min(grid.width, col + 2 * window_size), window_size)
            ]
            features, _ = constraint_chunk(col, row)
            coverage, small = polygons_for_window(writer, class_values, factors, scores, config,
                                                  affine, clip, envelope, exclusions)
            counts.update(small)
            for mapped, display, reason in features:
                writer.add(mapped, 'constrained', None, None, constraint_keys[reason - 1], display=display)
            constrained = union_all([mapped for mapped, _, _ in features])
            suitable = union_all(list(coverage.values()))
            overlap = suitable.intersection(constrained).area
            areas['constraint_overlap'] += overlap
            areas['classified_union'] += suitable.area + constrained.area - overlap
            if np.any(masks['inland'] & masks['permanent']):
                water = [feature_geometry(geometry, clip, 0) for geometry, _ in class_shapes(
                    (masks['inland'] & masks['permanent']).astype('uint8'), affine,
                )]
                areas['permanent_water'] += sum(geometry.area for geometry in water)
        writer.finish()
        feature_count = writer.feature_count
        display_repairs = writer.display_repairs
        display_removal = writer.display_removed_m2
    temporary.replace(target)
    classified_dry = areas['classified_union'] - areas['permanent_water']
    expected = config['output']['land_area_reference_sq_km']
    area_fraction_delta = (classified_dry / 1_000_000 - expected) / expected
    display_dry_lower_bound = (classified_dry - display_removal) / 1_000_000
    lower_bound_delta = (display_dry_lower_bound - expected) / expected
    return {
        'feature_count': feature_count,
        'geojson_bytes': target.stat().st_size,
        'constraint_overlap_m2': areas['constraint_overlap'],
        'overlap_check_pass': areas['constraint_overlap'] <= 1e-6,
        'display_reprojection_repairs': display_repairs,
        'display_removed_area_m2_upper_bound': display_removal,
        'dry_classified_union_sq_km': classified_dry / 1_000_000,
        'display_dry_classified_union_lower_bound_sq_km': display_dry_lower_bound,
        'dry_area_difference_fraction': area_fraction_delta,
        'area_check_pass': max(abs(area_fraction_delta), abs(lower_bound_delta)) <= config['output']['land_area_tolerance_fraction'],
        'small_components': dict(counts),
        'polygon_windows': '512 × 512 cells after national sieve. Features crossing window seams are split.',
    }
