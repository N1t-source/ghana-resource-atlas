"""The pinned Ghana suitability rules and raster outputs."""

from collections import Counter
from contextlib import ExitStack
from math import ceil, isclose
import json

import numpy as np
import rasterio as rio
from rasterio.enums import Resampling
from rasterio.features import sieve
from rasterio.windows import Window
from shapely.geometry import Point
from pyproj import Transformer

from spatial import Grid, boundary_at, pinned_files


INPUTS = (
    'boundary', 'land_cover', 'seasonality', 'road_distance', 'settlement_distance',
    'water_distance', 'soil_ph', 'soil_organic_carbon', 'annual_rainfall', 'rivers', 'protected',
)
MODELS = {'buildable': 'build', 'farmable': 'farm'}
UNKNOWN = 255


def linear_score(values, breakpoints):
    positions, scores = zip(*breakpoints, strict=True)
    return np.interp(values, positions, scores).astype('float32')


def slope_score(values, settings):
    edges = settings['edges_degrees']
    bands = np.searchsorted(edges, values, side='right')
    if settings['inclusive_upper_edge']:
        bands[values == edges[-1]] -= 1
    result = np.take(np.asarray(settings['scores'], dtype='float32'), bands)
    result[~np.isfinite(values)] = np.nan
    return result


def rules(values, config, soc_stats):
    jrc = config['inputs']['jrc']
    build = config['buildable']
    farm = config['farmable']
    slope = values['slope']
    inland = values['boundary'].astype(bool)
    valid_slope = np.isfinite(slope) & (slope >= 0) & (slope <= 90)
    slope = np.where(valid_slope, slope, np.nan)
    seasonality = values['seasonality']
    water_known = (seasonality == jrc['non_water_code']) | (
        (seasonality >= jrc['seasonal_codes_inclusive'][0]) &
        (seasonality <= jrc['permanent_water_code'])
    )
    permanent = seasonality == jrc['permanent_water_code']
    masks = {
        'permanent_water': permanent,
        'protected_area': values['protected'].astype(bool),
        'steep_slope': slope > config['constraints']['slope_gt_degrees'],
        'river_buffer': values['rivers'].astype(bool),
    }
    constraint_code = np.zeros(slope.shape, dtype='uint8')
    for code, key in enumerate(config['constraints']['precedence'], start=1):
        constraint_code[(constraint_code == 0) & masks[key]] = code
    constrained = inland & (constraint_code != 0)
    known_mask = inland & ((valid_slope & water_known) | constrained)
    eligible = known_mask & ~constrained
    flood = build['flood_exposure']
    flood_score = np.full(slope.shape, flood['background_score'], dtype='float32')
    flood_score[values['water_distance'] <= flood['buffer_m']] = flood['near_water_score']
    flood_score[water_known & (seasonality != jrc['non_water_code'])] = flood['water_score']
    flood_score[~water_known] = np.nan
    soc_ranges = [(soc_stats['lower_g_per_kg'], 0), (soc_stats['upper_g_per_kg'], 1)]
    factors = {
        'buildable': {
            'slope': slope_score(slope, build['slope']),
            'land_cover': cover_score(values['land_cover'], build['land_cover']),
            'road_distance': linear_score(values['road_distance'], build['road_distance']),
            'flood_exposure': flood_score,
            'settlement_distance': linear_score(values['settlement_distance'], build['settlement_distance']),
        },
        'farmable': {
            'slope': slope_score(slope, farm['slope']),
            'soil_ph': linear_score(values['soil_ph'], farm['soil_ph']),
            'soil_organic_carbon': linear_score(values['soil_organic_carbon'], soc_ranges),
            'annual_rainfall': linear_score(values['annual_rainfall'], farm['annual_rainfall']),
            'land_cover': cover_score(values['land_cover'], farm['land_cover']),
        },
    }
    masks.update(permanent=permanent, known_mask=known_mask, constrained=constrained,
                 constraint_code=constraint_code, inland=inland, eligible=eligible)
    return factors, masks


def cover_score(values, ratings):
    lookup = np.full(256, np.nan, dtype='float32')
    for code, rating in ratings.items():
        lookup[code] = rating
    return lookup[values]


def score_models(factors, masks, config):
    scores = {}
    classes = {}
    limits = config['output']
    for model, weights in ((key, config[key]['weights']) for key in MODELS):
        if not isclose(sum(weights.values()), 1):
            raise ValueError(f'{model} weights must sum to one')
        weighted = sum(factors[model][key].astype('float64') * weight for key, weight in weights.items())
        weighted = weighted.astype('float32')
        weighted[~masks['eligible']] = np.nan
        classes[model] = np.select(
            [weighted >= limits['high_minimum'], weighted >= limits['moderate_minimum'], np.isfinite(weighted)],
            [3, 2, 1], default=0,
        ).astype('uint8')
        scores[model] = weighted
    return scores, classes


def views_from_inputs(stack, work, slope_path, grid):
    inputs = {key: stack.enter_context(rio.open(work / f'{key}.tif')) for key in INPUTS}
    for name, source in inputs.items():
        if Grid.from_raster(source) != grid:
            raise ValueError(f'Prepared input changed grid {name}')
    slope = stack.enter_context(rio.open(slope_path))
    transform = slope.transform
    offset = (
        (transform.c - grid.transform.c) / grid.transform.a,
        (transform.f - grid.transform.f) / grid.transform.e,
    )
    if slope.crs != grid.crs or (transform.a, transform.b, transform.d, transform.e) != (
        grid.transform.a, grid.transform.b, grid.transform.d, grid.transform.e,
    ) or not np.allclose(offset, np.rint(offset), rtol=0, atol=1e-7):
        raise ValueError('Validated A3 slope must share the exact 30 m UTM grid lattice')
    inputs['slope'] = stack.enter_context(grid.view(slope, Resampling.nearest, np.nan, 'float32'))
    return inputs


def read_window(inputs, window):
    return {key: raster.read(1, window=window) for key, raster in inputs.items()}


def raster_scores(work, output, slope, grid, config, soc_stats):
    counts = Counter()
    with ExitStack() as stack:
        inputs = views_from_inputs(stack, work, slope, grid)
        score_files = {
            model: stack.enter_context(grid.raster(output / f'suitability_{name}.tif', 'float32', np.nan))
            for model, name in MODELS.items()
        }
        class_files = {
            model: stack.enter_context(grid.raster(work / f'{name}_class_raw.tif', 'uint8', 0))
            for model, name in MODELS.items()
        }
        constraint_file = stack.enter_context(grid.raster(output / 'constrained.tif', 'uint8', UNKNOWN))
        code_file = stack.enter_context(grid.raster(work / 'constraint_codes.tif', 'uint8', 0))
        for window in grid.windows():
            inland = inputs['boundary'].read(1, window=window)
            if not inland.any():
                missing = np.full(inland.shape, np.nan, dtype='float32')
                constraint_file.write(np.full_like(inland, UNKNOWN), 1, window=window)
                code_file.write(inland, 1, window=window)
                for model in MODELS:
                    score_files[model].write(missing, 1, window=window)
                    class_files[model].write(inland, 1, window=window)
                continue
            values = read_window({key: raster for key, raster in inputs.items() if key != 'boundary'}, window)
            values['boundary'] = inland
            factors, masks = rules(values, config, soc_stats)
            scores, classes = score_models(factors, masks, config)
            constrained_values = np.where(masks['known_mask'], masks['constrained'], UNKNOWN).astype('uint8')
            constraint_file.write(constrained_values, 1, window=window)
            code_file.write(np.where(masks['inland'], masks['constraint_code'], 0), 1, window=window)
            build_valid = classes['buildable'] > 0
            farm_valid = classes['farmable'] > 0
            classified = build_valid | farm_valid | masks['constrained']
            measured = {
                'national': masks['inland'],
                'permanent_water': masks['inland'] & masks['permanent'],
                'constrained': masks['constrained'],
                'buildable': build_valid,
                'farmable': farm_valid,
                'buildable_and_farmable': build_valid & farm_valid,
                'constraint_overlap': (build_valid | farm_valid) & masks['constrained'],
                'unknown_hard_mask': masks['inland'] & ~masks['known_mask'],
                'unclassified': masks['inland'] & ~classified,
                'full_classified_union': classified,
                'dry_classified_union': classified & ~masks['permanent'],
            }
            counts.update({key: int(np.count_nonzero(mask)) for key, mask in measured.items()})
            for model in MODELS:
                score_files[model].write(scores[model], 1, window=window)
                class_files[model].write(classes[model], 1, window=window)
                counts.update({f'{model}_unknown_{key}': int(np.count_nonzero(masks['eligible'] & ~np.isfinite(value)))
                               for key, value in factors[model].items()})
                counts[f'{model}_missing_score'] += int(np.count_nonzero(masks['eligible'] & (classes[model] == 0)))
    return counts


def sieve_models(work, grid, config):
    threshold = ceil(config['output']['sieve_below_ha'] * 10_000 / grid.transform.a**2)
    changed = Counter()
    for model, key in MODELS.items():
        with rio.open(work / f'{key}_class_raw.tif') as source:
            mask = work / 'sieve_mask.tif'
            with grid.raster(mask, 'uint8', 0) as mask_file:
                for window in grid.windows():
                    mask_file.write((source.read(1, window=window) > 0).astype('uint8'), 1, window=window)
            mapped_path = work / 'sieve_result.bin'
            mapped = np.memmap(mapped_path, mode='w+', dtype='uint8', shape=(grid.height, grid.width))
            with rio.open(mask) as mask_file, grid.raster(work / f'{key}_class.tif', 'uint8', 0) as result:
                sieve(rio.band(source, 1), size=threshold, out=mapped,
                      mask=rio.band(mask_file, 1), connectivity=config['output']['sieve_connectivity'])
                for window in grid.windows():
                    previous = source.read(1, window=window)
                    revised = mapped[window.toslices()]
                    if np.any((previous > 0) != (revised > 0)):
                        raise ValueError(f'{model} sieve changed which cells have known model scores')
                    changed[model] += int(np.count_nonzero(previous != revised))
                    result.write(revised, 1, window=window)
                    del revised
            del mapped
            mapped_path.unlink()
            mask.unlink()
    return dict(changed)


def spot_checks(work, grid):
    # Each circle is a reproducible diagnostic sample centred on the named area.
    locations = {
        'accra_plains': (-0.15, 5.74, 10_000, 'build_high'),
        'atewa_range': (-0.600267, 6.170532, 7_500, 'constrained'),
        'akwapim_togo_ranges': (0.58, 7.025, 10_000, 'constrained'),
        'lower_volta_floodplain': (0.64, 6.00, 10_000, 'constrained'),
        'northern_savanna_tamale_rural': (-0.69, 9.52, 10_000, 'farm_high'),
    }
    to_utm = Transformer.from_crs('EPSG:4326', grid.crs, always_xy=True)
    checks = {}
    pixel_size = grid.transform.a
    with ExitStack() as stack:
        inputs = {
            key: stack.enter_context(rio.open(work / filename)) for key, filename in {
                'build': 'build_class.tif', 'farm': 'farm_class.tif',
                'constraint': 'constraint_codes.tif', 'border': 'boundary.tif',
            }.items()
        }
        for name, (lon, lat, radius, expected) in locations.items():
            center = Point(*to_utm.transform(lon, lat))
            row, col = inputs['border'].index(*center.coords[0])
            pad = ceil(radius / pixel_size)
            window = grid.halo(Window(col, row, 1, 1), pad)
            circle = grid.burn([center.buffer(radius, quad_segs=32)], window).astype(bool)
            values = read_window(inputs, window)
            land = circle & (values['border'] == 1)
            count = int(np.count_nonzero(land))
            ratios = {f'{model}_{band}': int(np.count_nonzero(land & (values[model] == value))) / count
                      for model in ('build', 'farm') for value, band in enumerate(('low', 'moderate', 'high'), start=1)}
            ratios['constrained'] = int(np.count_nonzero(land & (values['constraint'] > 0))) / count
            checks[name] = {'centre_lon_lat': [lon, lat], 'radius_m': radius, 'national_cells': count,
                            'fractions': ratios, 'expected_majority': expected, 'pass': ratios[expected] > 0.5}
    return checks


def score(work, slope, config, catalog, raw, preparation):
    from vectorize import vectorize

    output = work / 'output'
    output.mkdir(exist_ok=True)
    (output / 'verification.json').unlink(missing_ok=True)
    (output / 'verification-raster.json').unlink(missing_ok=True)
    (output / 'suitability-model.json').unlink(missing_ok=True)
    with rio.open(work / 'boundary.tif') as source:
        grid = Grid.from_raster(source)
    soc_stats = preparation['soil_organic_carbon']
    print('Scoring both models and the hard exclusion mask', flush=True)
    counts = raster_scores(work, output, slope, grid, config, soc_stats)
    print('Sieving both classified rasters', flush=True)
    sieve_changes = sieve_models(work, grid, config)
    boundary_source = pinned_files(raw, catalog, config['source_ids']['boundary'])[0]
    boundary = boundary_at(boundary_source, grid.crs)
    cell_sq_km = grid.transform.a**2 / 1_000_000
    areas = {name: amount * cell_sq_km for name, amount in counts.items()}
    dry_area = areas['dry_classified_union']
    rules_config = config['output']
    expected = rules_config['land_area_reference_sq_km']
    difference = (dry_area - expected) / expected
    evidence = {
        'preparation': preparation,
        'model_date': config['model_date'],
        'slope': str(slope),
        'cell_counts': dict(counts),
        'areas_sq_km': areas,
        'boundary_vector_area_sq_km': boundary.area / 1_000_000,
        'expected_dry_land_area_sq_km': expected,
        'dry_area_difference_fraction': difference,
        'area_check_pass': abs(difference) <= rules_config['land_area_tolerance_fraction'],
        'raster_overlap_check_pass': counts['constraint_overlap'] == 0,
        'sieve_changed_cell_counts': sieve_changes,
        'spot_checks': spot_checks(work, grid),
    }
    (output / 'verification-raster.json').write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
    factors = {
        'date': config['model_date'], 'inputs': list(dict.fromkeys(config['source_ids'].values())),
        'rules': config,
        'soil_organic_carbon_normalization': soc_stats,
    }
    (output / 'suitability-model.json').write_text(json.dumps(factors, indent=2) + '\n', encoding='utf-8')
    print('Polygonizing and validating the coverage', flush=True)
    evidence['map'] = vectorize(work, output, grid, boundary, slope, config, soc_stats)
    (output / 'verification.json').write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
