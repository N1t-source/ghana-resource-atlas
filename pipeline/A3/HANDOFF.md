# Terrain handoff

## Availability

The four terrain rasters are complete under `pipeline/A3/.work/build/derived/`.
A5 may now read the final `dem_utm.tif` and `slope_deg.tif`. The native build
found 293,158,808 valid cells in each raster and no void requiring interpolation.
All four raster masks exactly matched the buffered national boundary. The slope
calculation passed the analytical test on 45° planes rising east and falling
north. All 424,800 cells across 59 adjacent native tile edges matched their
source tiles. All five approved elevation checks passed. See
[surfaces-verification.json](surfaces-verification.json).

- Horizontal reference and grid are EPSG:32630 and 30 m square cells. Cell centers within
  the authoritative Ghana ADM0 polygon plus a 10 km buffer are valid. Buffer cells outside
  Ghana support slope and tile edges. Clip to ADM0 for national statistics.
- Elevation is in metres relative to EGM2008. The licensed Copernicus input is a digital
  surface model, so trees and buildings can affect local heights and slopes.
- The data value marking missing cells in both outputs is `-9999`.
- The grid has 24,431 rows and 17,082 columns. Its Rasterio affine tuple is
  `(30, 0, 461760, 0, -30, 1246530)`.

| Staged raster | Data | Bytes |
|---|---|---:|
| `dem_utm.tif` | Float32, metres | 697,783,807 |
| `slope_deg.tif` | Float32, slope in degrees | 901,606,003 |
| `aspect.tif` | Float32, downhill compass bearing in degrees | 902,128,851 |
| `hillshade.tif` | UInt8, multi-azimuth brightness with 0 reserved for NoData | 124,987,119 |

## Rendered terrain contract

The terrain archives are complete and verified under `pipeline/A3/.work/build/tiles/`.
Both use PNG and 256-pixel tiles from zoom 0 to 12, identified by source IDs
`copernicus-dem` and `ghana-adm0`. Each archive has 3,711 tiles. Every tile
decoded, the archive index returned a sample tile at each zoom, and every
hillshade alpha pixel matched Ghana's antialiased boundary mask. A visual check
of the assembled z8 hillshade confirmed the national outline and visible relief.
See [tiles-verification.json](tiles-verification.json) for sizes and hashes.

| Archive | Bytes | Packaging |
|---|---:|---|
| `terrain-rgb.pmtiles` | 116,328,258 | Exceeds the 90 MB deployment budget by itself. A6 needs a range-served external origin that fits the site's privacy decision. |
| `hillshade.pmtiles` | 55,573,771 | Leaves 34,426,229 bytes for the remaining files if bundled in the static deployment. |

- `hillshade.pmtiles` is a raster layer. Its antialiased alpha follows geoBoundaries
  Ghana ADM0. The four illumination directions are 225°, 270°, 315° and 360°, weighted
  0.15, 0.25, 0.35 and 0.25 at 45° altitude. Use this clipped source for visible relief.
- `terrain-rgb.pmtiles` uses MapLibre's `raster-dem` source with `encoding: 'mapbox'`,
  `tileSize: 256` and `maxzoom: 12`. It preserves buffered elevations where they overlap
  its addressable tiles for boundary continuity. It encodes integer metres in lossless PNG.
  Visible clipping is supplied by the hillshade alpha.

## Pipeline tools

The build uses Python 3.11, Rasterio 1.4.4 and its GDAL 3.10.3 / PROJ 9.6.0 Windows
wheel. `requirements.txt` pins the Python toolchain. Rasterio handles the GDAL mosaic
and warp. The tile stage writes PMTiles v3 directly using Pillow and the Python
`pmtiles` writer. Promote
`01_terrain.py`, `terrain_tiles.py` and `verify_terrain.py` together if moving the
entry point to `pipeline/`.

Run these commands from the repository root after installing the pinned tools.

```powershell
python pipeline/A3/01_terrain.py --work pipeline/A3/.work/build --derived pipeline/A3/.work/build/derived --tiles pipeline/A3/.work/build/tiles
python pipeline/A3/verify_terrain.py --work pipeline/A3/.work/build --derived pipeline/A3/.work/build/derived --tiles pipeline/A3/.work/build/tiles
```

A third-party PROJ installation can override the wheel on Windows. Point both
`PROJ_DATA` and `PROJ_LIB` at the installed Rasterio package's `proj_data` directory
in the build shell if it inherits a foreign PROJ path.

The AWS inventory omits the open-water N04 W004 raster. Its intersection with
the pinned national polygon is empty. About 20.619 km² of its ocean intersects the buffered
grid, so the native mosaic fills that cell at zero elevation per the provider.
Any remaining 10 km buffer holes fail the build after limited local interpolation.
[AWS dataset and ocean guidance](https://registry.opendata.aws/copernicus-dem/)

## Afadja benchmark

The pinned source tile gives 575.1 m at the commonly climbed Afadja summit
(7.022447°N, 0.562041°E) and 907.6 m near Leklata (7.026980°N, 0.603200°E), about
4.6 km east. The Ministry of Tourism lists 885 m for Afadja without a survey point or
vertical datum. The owner approved Leklata at about 900 m as the replacement at ±25 m,
while retaining the original comparison. Leklata's published coordinate is about 374 m
outside the pinned geoBoundaries polygon, so the buffered DEM covers it. Field accounts
place it on the Ghana–Togo border. Use this as an elevation checkpoint with the boundary
discrepancy disclosed. [Afadja coordinates and summit photo](https://www.peakbagger.com/Peak.aspx?pid=89646)
· [Leklata field visit](https://www.countryhighpoints.com/highpoints-of-ghana-togo-benin/)
· [Tourism ministry benchmark](https://www.motcca.gov.gh/tourist-sites/)

| Checkpoint | Latitude | Longitude | Target m | Projected DEM m | ±25 m |
|---|---:|---:|---:|---:|---|
| Leklata | 7.026980 | 0.603200 | 900 | 903.913 | Pass |
| Accra, Kotoka airport | 5.605190 | -0.166790 | 60 | 60.471 | Pass |
| Kumasi, GeoNames city center | 6.688477 | -1.624432 | 250 | 269.889 | Pass |
| Tamale, GeoNames city center | 9.400785 | -0.839296 | 180 | 195.836 | Pass |
| Lake Volta, open water | 6.370000 | -0.015000 | 85 | 79.500 | Pass |
| Afadja, original comparison | 7.022447 | 0.562041 | 885 | 575.040 | Fail, replaced by owner approval |

The Lake Volta sample is permanent water in the pinned JRC seasonality raster.
The 85 m target approximates the Volta River Authority's published maximum
operating level of 84.73 m and the reservoir level varies. [Kotoka checkpoint](https://www.geonames.org/2299288/kotoka-international-airport.html)
· [Kumasi checkpoint](https://www.geonames.org/search.html?country=GH&q=Coomassie)
· [Tamale checkpoint](https://www.geonames.org/advanced-search.html?country=GH&q=Kana)
· [Reservoir operating levels](https://vra.com/our_mandate/akosombo_hydro_plant.php)
