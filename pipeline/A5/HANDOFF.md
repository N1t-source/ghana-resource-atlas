# Suitability handoff

## Status

The owner approved [the scoring proposal](SCORING-PROPOSAL.md) and its [configuration](suitability.yaml) in `TASKS.md`. Non-slope input preparation is complete against the corrected catalogue. Production scoring is running against the canonical A3 slope in `pipeline/derived/slope_deg.tif`. The slope and preparation rasters share the same 30 m EPSG:32630 lattice. The slope starts exactly 667 cells east and south of the buffered preparation grid, which has 25,765 rows and 18,417 columns.

**Source correction promoted.** Only 2,408,873 of 3,694,317 dry 250 m cells had an SOC value with the first catalogue. The publisher's SOC VRT at the Tamale rural sample points to `tileSG-016-044_4-2.tif`, absent from the original pins even though the pH VRT points to a pinned tile there. The pH and SOC VRTs use different tile tessellations. All required pH tiles were already pinned. Each SOC depth omitted 16 of its 31 required tiles. I downloaded, hashed and decoded all 48 omitted SOC tiles from ISRIC. [Source additions and spatial audit](soil-source-additions.json)

The orchestrator promoted 17,642,300 verified bytes and their pins to the canonical catalogue and raw directory. Full acquisition verification passed for 361 files. The audit also identifies omitted clay tiles. Clay carries no weight in the approved model and its omitted files are absent from the additions. The rebuilt SOC raster now covers 3,640,264 dry 250 m sample cells, or 98.54% of the comparison grid. Its realized 5th and 95th percentiles are 8.15 and 75.53 g/kg. The pH, surface-water, land-cover and rainfall stages reused their verified outputs. The preparation code checks that the pins cover every native VRT tile intersecting the Ghana footprint.

Eight synthetic tests passed. They cover projected OSM tag extraction and rasterization, factor thresholds, distance bounds, NoData, rejection of incomplete soil pins, selective invalidation of preparation stages, the raster-to-GeoJSON path with overlapping scores and a masked sieve, and clipping of output intersections introduced by geographic reprojection.

The pinned JRC seasonality raster has valid observed status across the national raster footprint. It contains 8,867,964 permanent-water cells. Ghana's raster area minus those cells is 230,890.65 km² before suitability-data gaps. The model and vector union checks will report their measured dry areas separately.

The pinned OSM extract yielded 346,376 qualifying road ways, 10,488 settlement geometries, 1,483 river ways and 87 protected-area geometries. An early check using the validated slope, seasonality raster and OSM geometries found constrained coverage of 39.55% in the 7.5 km Atewa window, 14.85% in the 10 km Akwapim–Togo window, and 32.61% in the 10 km Lower Volta window. These three sample windows fall below the majority expected in the brief. In Lower Volta, protected areas cover 30.79%, permanent water 1.41%, and mapped river buffers 1.33%, with overlap between reasons. Preserve the approved model rules and use the full national result to verify these spot checks before seeking owner disposition.

Before sieving, the production inputs put 91.05% of the Accra Plains diagnostic window in the high build band and 99.05% of the northern savanna window near Tamale in the high farm band. The final spot-check report uses the sieved classifications.

## Staged files

- `03_suitability.py` is the entry point. Promote it and `suitability.yaml` to the top-level `pipeline/` directory. The reusable implementation modules remain under `pipeline/A5/`.
- `prepare.py`, `score.py`, `spatial.py`, and `vectorize.py` contain the offline raster and polygon workflow. `requirements.txt` pins the Python dependencies used by this implementation.
- `.work/model/` contains generated input rasters, the input evidence JSON, and the final `output/` directory. Local package installation and processing scratch are ignored.

## Reproduction

Use Python 3.11 and install `pipeline/A5/requirements.txt` in an isolated environment. On this host, the inherited `PROJ_LIB` points to another application's older PROJ database. Clear `PROJ_LIB` and `PROJ_DATA` in the command's environment so Rasterio and PyProj use their bundled databases. Execute after the verified raw inputs are present.

```powershell
python -B pipeline/A5/test_suitability.py -v
python -B pipeline/03_suitability.py prepare
python -B pipeline/03_suitability.py score
```

The default slope path after promotion is `pipeline/derived/slope_deg.tif`. Use `--slope` for the staged A3 path. The scorer checks EPSG:32630, square 30 m cells, and origin alignment before using the slope. The project records scoring approval and validates staged production inputs in its task log.

Preparation supports independent `--prepare-only osm` and `--prepare-only natural` runs. Complete `prepare` once afterwards to combine their checkpoints. It reuses finished stages when source pins, configuration and preparation code match.

A mirrored `pipeline/` layout passed the canonical entry-point test for default raw data, catalogue, configuration, slope, and helper-module resolution.

## Output contract

- `suitability_build.tif` and `suitability_farm.tif` store independent continuous scores from 0 to 1. Areas with unknown inputs or a hard exclusion are NaN. `constrained.tif` uses 1 for constrained, 0 for known and clear of hard constraints, and 255 for unknown or outside the national footprint.
- `suitability.geojson` contains polygons in EPSG:4326. Properties are `class` (`buildable`, `farmable`, `constrained`), `band` (`low`, `moderate`, `high`, or null for constrained), `score_mean`, `area_ha` and `limiting_factor`. The projected national sieve precedes 512-cell polygonization windows, which split some features at tile edges. The 50 m simplification keeps model polygons inside their source geometry and preserves at least 99% of each clipped polygon. Hard-mask boundaries are preserved.
  The geographic export checks the local and adjacent-window hard-mask geometry for interpolation intersections and clips those before serialization. All measured polygon areas use EPSG:32630.
- `suitability-model.json` provides the inputs, weights, component rules, model date, and realized SOC normalization for the UI. Display the two overlapping models independently. Disclose the role of the OSM protected-area replacement and the 2024 surface-water observation window.
- `verification.json` publishes the union, hard-mask overlap and independent score coverage, as well as named sample windows. A6 must verify the archive's browser-visible layer and size budget if the GeoJSON requires packaging as vector PMTiles.

The Atewa sample is centred on the published reserve reference point. The Akwapim–Togo sample lies between A3's two documented summit reference points. The Lower Volta sample checks for a broader floodplain mismatch. Ghana's meteorological agency documented widespread flooding downstream of the Akosombo Dam in 2023. The model uses observed water from 2024 and the approved 100 m mapped-river constraint. [Atewa reserve reference](https://www.apesatlas.iucnapesportal.org/index.php/Atewa_Range_Forest_Reserve) · [A3 terrain handoff](../A3/HANDOFF.md) · [Ghana Meteorological Agency climate report](https://www.meteo.gov.gh/documents/9826/Ghana_Climate_Atlas_Report_2026_WLyLYyL.pdf#page=57)
