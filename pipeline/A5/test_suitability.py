from pathlib import Path
from io import StringIO
from tempfile import TemporaryDirectory
import json
import unittest

import numpy as np
import rasterio as rio
import yaml
from shapely.geometry import box, shape
from shapely import union_all

from prepare import limited_distance, read_osm, stage_signature, write_masks
from score import linear_score, raster_scores, rules, score_models, sieve_models, slope_score
from spatial import Grid, local_soil_vrt, tiled_vrt
from pyproj import Transformer
from vectorize import FeatureWriter, vectorize


CONFIG = yaml.safe_load(Path(__file__).with_name('suitability.yaml').read_text(encoding='utf-8'))
CARBON = {'lower_g_per_kg': 2, 'upper_g_per_kg': 12}


def factors(shape):
    defaults = {'slope': 1., 'land_cover': 40, 'boundary': 1, 'seasonality': 0,
                'road_distance': 500., 'settlement_distance': 3000., 'water_distance': 800.,
                'soil_ph': 6., 'soil_organic_carbon': 10., 'annual_rainfall': 1300.,
                'rivers': 0, 'protected': 0}
    return {key: np.full(shape, value, dtype='uint8' if isinstance(value, int) else 'float32')
            for key, value in defaults.items()}


class SuitabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = Path(__file__).resolve().parent / '.work'
        cls.workspace.mkdir(exist_ok=True)

    def test_breakpoints_are_inclusive_as_proposed(self):
        values = np.array([0, 4.999, 5, 7.999, 8, 14.999, 15, 15.001, 25, 25.001, np.nan])
        np.testing.assert_allclose(slope_score(values, CONFIG['buildable']['slope']),
                                   [1, 1, .7, .7, .3, .3, .3, 0, 0, 0, np.nan])
        np.testing.assert_allclose(slope_score(values, CONFIG['farmable']['slope']),
                                   [1, 1, 1, 1, .6, .6, .2, .2, .2, 0, np.nan])
        np.testing.assert_allclose(linear_score([4, 4.5, 5, 5.5, 7, 7.75, 8.5, 9], CONFIG['farmable']['soil_ph']),
                                   [0, 0, .5, 1, 1, .5, 0, 0])
        np.testing.assert_allclose(linear_score([599, 600, 800, 1000, 1600, 2200, 2800, 2801], CONFIG['farmable']['annual_rainfall']),
                                   [0, 0, .5, 1, 1, .5, 0, 0])

    def test_water_distance_and_nodata(self):
        values = factors((1, 7))
        values['seasonality'][0] = [0, 0, 3, 12, 255, 255, 0]
        values['water_distance'][0] = [500, 501, 0, 0, 15, 45, 600]
        values['slope'][0, 5] = 26
        values['soil_ph'][0, 6] = np.nan
        scoring, masks = rules(values, CONFIG, CARBON)
        np.testing.assert_allclose(scoring['buildable']['flood_exposure'][0], [.3, 1, 0, 0, np.nan, np.nan, 1])
        np.testing.assert_array_equal(masks['known_mask'][0], [True, True, True, True, False, True, True])
        np.testing.assert_array_equal(masks['constrained'][0], [False, False, False, True, False, True, False])
        _, classes = score_models(scoring, masks, CONFIG)
        self.assertNotEqual(classes['buildable'][0, 6], 0)
        self.assertEqual(classes['farmable'][0, 6], 0)

    def test_capped_utm_distance(self):
        targets = np.zeros((3, 5), dtype=bool)
        np.testing.assert_equal(limited_distance(targets, 30, 60), np.full(targets.shape, 60))
        targets[0, 0] = True
        np.testing.assert_allclose(limited_distance(targets, 30, 60)[1], [30, 30 * np.sqrt(2), 60, 60, 60])

    def test_osm_tags_are_extracted_and_rasterized(self):
        osm_fixture = '''<osm version="0.6" generator="suitability-test">
  <node id="1" version="1" lat="5.5" lon="-3.0"><tag k="place" v="village"/></node>
  <node id="2" version="1" lat="5.5" lon="-2.999"/>
  <node id="3" version="1" lat="5.501" lon="-2.999"/>
  <node id="4" version="1" lat="5.501" lon="-3.0"/>
  <way id="5" version="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="residential"/></way>
  <way id="6" version="1"><nd ref="3"/><nd ref="4"/><tag k="waterway" v="river"/></way>
  <way id="7" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
    <tag k="boundary" v="national_park"/><tag k="area" v="yes"/></way>
  <way id="8" version="1"><nd ref="2"/><nd ref="3"/><tag k="highway" v="secondary"/>
    <tag k="motor_vehicle" v="private"/></way>
</osm>'''
        with TemporaryDirectory(dir=self.workspace) as temp:
            work = Path(temp)
            source = work / 'test.osm'
            source.write_text(osm_fixture, encoding='utf-8')
            output = work / 'inputs.gpkg'
            evidence = read_osm(source, output, CONFIG)
            self.assertEqual(evidence['written'], {'roads': 1, 'settlements': 1, 'rivers': 1, 'protected': 1})
            centre = Transformer.from_crs('EPSG:4326', 'EPSG:32630', always_xy=True).transform(-3, 5.5)
            boundary = box(centre[0] - 180, centre[1] - 180, centre[0] + 240, centre[1] + 240)
            grid = Grid.from_bounds('EPSG:32630', boundary.bounds, 30)
            write_masks(grid, boundary, output, work)
            for kind in evidence['written']:
                with rio.open(work / f'{kind}.tif') as raster:
                    self.assertGreater(raster.read(1).sum(), 0)

    def test_soil_mosaic_rejects_a_missing_native_tile(self):
        with TemporaryDirectory(dir=self.workspace) as temp:
            root = Path(temp)
            inputs = [root / 'west.tif', root / 'east.tif']
            for left, filename in zip((500000, 500500), inputs, strict=True):
                grid = Grid.from_bounds('EPSG:32630', (left, 600000, left + 500, 600500), 250)
                with grid.raster(filename, 'uint8', 0) as raster:
                    raster.write(np.ones((2, 2), dtype='uint8'), 1)
            source = root / 'source.vrt'
            output = root / 'pinned.vrt'
            footprint = box(500250, 600100, 500750, 600400)
            tiled_vrt(inputs, source, 0)
            with self.assertRaisesRegex(ValueError, 'Unpinned SoilGrids tile'):
                local_soil_vrt(source, output, {inputs[0]}, footprint, 'EPSG:32630')
            local_soil_vrt(source, output, set(inputs), footprint, 'EPSG:32630')
            with rio.open(output) as raster:
                np.testing.assert_equal(raster.read(1), np.ones((2, 4), dtype='uint8'))

    def test_soc_catalogue_addition_only_invalidates_the_soc_stage(self):
        catalogue = {'sources': {source: {'files': []} for source in CONFIG['source_ids'].values()}}
        before = {step: stage_signature(step, CONFIG, catalogue, 'recipe')
                  for step in ('soil_ph', 'soil_soc', 'osm_features', 'category_rasters')}
        catalogue['sources'][CONFIG['source_ids']['soil']]['files'].append({'path': 'soc_0-5cm_mean/example.tif'})
        after = {step: stage_signature(step, CONFIG, catalogue, 'recipe') for step in before}
        self.assertEqual([step for step in before if before[step] != after[step]], ['soil_soc'])

    def test_geographic_export_clips_reprojection_intersections(self):
        stream = StringIO()
        writer = FeatureWriter(stream, 'EPSG:32630')
        upper = box(700000, 600000, 715000, 600060)
        lower = [box(700000, 599940, 707500, 600000), box(707500, 599940, 715000, 600000)]
        excluded = union_all([writer.geographic(polygon) for polygon in lower])
        self.assertTrue(excluded.relate_pattern(writer.geographic(upper), 'T********'))
        writer.add(upper, 'buildable', 'high', 0.8, 'slope', exclusions=[excluded])
        writer.finish()
        geography = shape(json.loads(stream.getvalue())['features'][0]['geometry'])
        self.assertFalse(excluded.relate_pattern(geography, 'T********'))
        self.assertEqual(writer.display_repairs, 1)

    def test_raster_sieve_vector_smoke(self):
        with TemporaryDirectory(dir=self.workspace) as temp:
            work = Path(temp)
            output = work / 'output'
            output.mkdir()
            projected = box(501000, 611100, 501600, 611700)
            grid = Grid.from_bounds('EPSG:32630', projected.bounds, 30)
            values = factors((grid.height, grid.width))
            values['protected'][2:6, 2:6] = 1
            values['seasonality'][10:12, 10:12] = 12
            values['slope'][14:16, 14:16] = 26
            values['rivers'][17:18, :] = 1
            values['land_cover'][7, 7] = 95
            for key, data in values.items():
                with grid.raster(work / f'{key}.tif', data.dtype, None) as dataset:
                    dataset.write(data, 1)
            slope = work / 'slope.tif'
            counts = raster_scores(work, output, slope, grid, CONFIG, CARBON)
            sieve_models(work, grid, CONFIG)
            summary = vectorize(work, output, grid, projected, slope, CONFIG, CARBON)
            with rio.open(work / 'build_class.tif') as classes:
                image = classes.read(1)
                self.assertEqual(image[7, 7], 3)
                self.assertEqual(image[2, 2], 0)
            self.assertEqual(counts['constraint_overlap'], 0)
            self.assertEqual(counts['unclassified'], 0)
            self.assertGreater(counts['buildable_and_farmable'], 0)
            self.assertTrue(summary['overlap_check_pass'])
            data = json.loads((output / 'suitability.geojson').read_text(encoding='utf-8'))
            classes = {feature['properties']['class'] for feature in data['features']}
            self.assertEqual(classes, {'buildable', 'farmable', 'constrained'})
            expected = {name for name in CONFIG['constraints']['precedence']}
            actual = {feature['properties']['limiting_factor'] for feature in data['features']
                      if feature['properties']['class'] == 'constrained'}
            self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
