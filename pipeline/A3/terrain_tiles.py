"""Render the staged surfaces to Web Mercator raster PMTiles."""

from contextlib import ExitStack
import io
import math
from pathlib import Path
import tempfile

import numpy as np
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.shutil import copy as copy_raster
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_geom
from rasterio.windows import Window
from shapely.geometry import box, shape
from shapely.prepared import prep


MERCATOR = CRS.from_epsg(3857)
WORLD = math.pi * 6_378_137
SIZE = 256
MIN_ZOOM = 0
MAX_ZOOM = 12
SHADE_LEVELS = 63
COPYRIGHT = (
    "produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence "
    "and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; "
    "all rights reserved. Ghana boundary: geoBoundaries (Runfola et al.), based on Stanford "
    "Digital Repository, 2007 national boundary (public domain)."
)
COPYRIGHT_NOTICE = (
    "The organisations in charge of the Copernicus programme by law or by delegation "
    "do not incur any liability for any use of the Copernicus WorldDEM-30."
)


def tile_bounds(x, y, zoom):
    span = 2 * WORLD / (1 << zoom)
    return -WORLD + x * span, WORLD - (y + 1) * span, -WORLD + (x + 1) * span, WORLD - y * span


def tile_range(geometry, zoom):
    span = 2 * WORLD / (1 << zoom)
    min_x, min_y, max_x, max_y = geometry.bounds
    return (math.floor((min_x + WORLD) / span), math.floor((WORLD - max_y) / span),
            math.ceil((max_x + WORLD) / span), math.ceil((WORLD - min_y) / span))


def warp_view(source, zoom, start_x, start_y, end_x, end_y, oversample):
    pixel = 2 * WORLD / ((1 << zoom) * SIZE * oversample)
    west, _, _, north = tile_bounds(start_x, start_y, zoom)
    tile_transform = rasterio.Affine(pixel, 0, west, 0, -pixel, north)
    return WarpedVRT(
        source, crs=MERCATOR, transform=tile_transform, nodata=source.nodata,
        width=(end_x - start_x) * SIZE * oversample, height=(end_y - start_y) * SIZE * oversample,
        resampling=Resampling.average, warp_mem_limit=256,
    )


def overview_for_zoom(stack, source, zoom, oversample):
    pixel = 2 * WORLD / ((1 << zoom) * SIZE * oversample)
    factors = source.overviews(1)
    available = [index for index, factor in enumerate(factors) if factor * source.res[0] <= pixel]
    if available:
        return stack.enter_context(rasterio.open(source.name, overview_level=available[-1]))
    return source


def tile_coverages(border, prepared, tile):
    if prepared.covers(tile):
        return np.full((SIZE, SIZE), 4, dtype=np.uint8)
    west, south, east, north = tile.bounds
    high = rasterio.transform.from_bounds(west, south, east, north, SIZE * 2, SIZE * 2)
    mask = geometry_mask([border], (SIZE * 2, SIZE * 2), high, invert=True)
    return mask.reshape(SIZE, 2, SIZE, 2).sum(axis=(1, 3), dtype=np.uint8)


def png(image, **kwargs):
    output = io.BytesIO()
    image.save(output, format="PNG", compress_level=4, **kwargs)
    return output.getvalue()


def read_tile_raster(dataset, window, coverage, oversample):
    if oversample == 1:
        return dataset.read(1, window=window)
    # Coarse pixels can partly cover Ghana while their center is beyond the
    # warped source. Integrate over a finer grid, reading only near the border.
    rows, cols = np.nonzero(coverage)
    row, col = int(rows.min()), int(cols.min())
    height, width = int(rows.max()) - row + 1, int(cols.max()) - col + 1
    crop = Window((window.col_off + col) * oversample, (window.row_off + row) * oversample,
                  width * oversample, height * oversample)
    values = dataset.read(1, window=crop).reshape(height, oversample, width, oversample)
    valid = values != dataset.nodata
    counts = valid.sum(axis=(1, 3))
    sums = values.sum(axis=(1, 3), where=valid)
    average = np.full((height, width), dataset.nodata, dtype=np.float32)
    np.divide(sums, counts, out=average, where=counts > 0)
    output = np.full((SIZE, SIZE), dataset.nodata, dtype=dataset.dtypes[0])
    if output.dtype == np.uint8:
        average = np.rint(average)
    output[row:row + height, col:col + width] = average
    return output


def terrain_png(elevation, nodata):
    # Use lossless PNG at integer-metre precision. A per-tile palette keeps
    # flat coastal and savanna areas compact while preserving RGB bytes.
    meters = np.rint(np.where(elevation == nodata, 0, elevation)).astype(np.int32)
    packed = (meters + 10_000) * 10
    if packed.min() < 0 or packed.max() > 0xFFFFFF:
        raise ValueError("Elevation is outside the Terrain-RGB encoding domain")

    def rgb(values):
        return np.stack([values >> 16, (values >> 8) & 255, values & 255], axis=-1).astype(np.uint8)

    palette, indices = np.unique(packed, return_inverse=True)
    if len(palette) <= 256:
        image = Image.fromarray(indices.reshape(packed.shape).astype(np.uint8))
        image.putpalette(rgb(palette).tobytes())
        bits = next(value for value in (1, 2, 4, 8) if 2**value >= len(palette))
        return png(image, bits=bits)
    return png(Image.fromarray(rgb(packed)))


def hillshade_png(shade, coverage):
    # 63 evenly spaced shades with alpha in quarters, plus transparent outside.
    levels = (shade.astype(np.uint16) * (SHADE_LEVELS - 1) + 127) // 255
    codes = np.where(coverage, (coverage - 1) * SHADE_LEVELS + levels + 1, 0)
    palette = b"\x00\x00\x00" + bytes(
        round(level * 255 / (SHADE_LEVELS - 1))
        for _ in range(4) for level in range(SHADE_LEVELS) for _ in range(3)
    )
    alpha = b"\x00" + b"".join(bytes([round(level * 255 / 4)]) * SHADE_LEVELS
                              for level in range(1, 5))
    image = Image.fromarray(codes.astype(np.uint8))
    image.putpalette(palette)
    return png(image, transparency=alpha)


def write_tile_rows(dem, shade, border, terrain_writer, relief_writer):
    prepared = prep(border)
    for zoom in range(MIN_ZOOM, MAX_ZOOM + 1):
        start_x, start_y, end_x, end_y = tile_range(border, zoom)
        tile_ids = sorted(
            (zxy_to_tileid(zoom, x, y), x, y)
            for x in range(start_x, end_x) for y in range(start_y, end_y)
        )
        written = 0
        oversample = 1 << max(0, 5 - zoom)
        with ExitStack() as stack:
            dem_source = overview_for_zoom(stack, dem, zoom, oversample)
            shade_source = overview_for_zoom(stack, shade, zoom, oversample)
            web_dem = stack.enter_context(warp_view(
                dem_source, zoom, start_x, start_y, end_x, end_y, oversample
            ))
            web_shade = stack.enter_context(warp_view(
                shade_source, zoom, start_x, start_y, end_x, end_y, oversample
            ))
            for tile_id, x, y in tile_ids:
                tile = box(*tile_bounds(x, y, zoom))
                if not prepared.intersects(tile):
                    continue
                coverage = tile_coverages(border, prepared, tile)
                if not coverage.any():
                    continue
                window = Window((x - start_x) * SIZE, (y - start_y) * SIZE, SIZE, SIZE)
                dem_tile = read_tile_raster(web_dem, window, coverage, oversample)
                shade_tile = read_tile_raster(web_shade, window, coverage, oversample)
                if np.any((coverage > 0) & (shade_tile == shade.nodata)):
                    raise ValueError(f"Boundary pixel lacks source hillshade at {zoom}/{x}/{y}")
                terrain_writer.write_tile(tile_id, terrain_png(dem_tile, dem.nodata))
                relief_writer.write_tile(tile_id, hillshade_png(shade_tile, coverage))
                written += 1
        print(f"Rendered z{zoom}: {written} terrain and relief tiles", flush=True)


def with_overviews(path, scratch):
    # Use independent external overviews. A5 can read the original DEM while
    # this stage prepares downsampled terrain for broad zooms.
    vrt = scratch / f"{path.stem}.vrt"
    copy_raster(path, vrt, driver="VRT")
    with rasterio.Env(COMPRESS_OVERVIEW="DEFLATE"), rasterio.open(vrt, "r+") as dataset:
        dataset.build_overviews([2, 4, 8, 16, 32, 64, 128], Resampling.average)
    return rasterio.open(vrt)


def write_tiles(national, derived, tiles, work):
    border = shape(transform_geom("EPSG:4326", MERCATOR, national.__geo_interface__))
    west, south, east, north = national.bounds
    header = {
        "min_zoom": MIN_ZOOM, "max_zoom": MAX_ZOOM, "tile_type": TileType.PNG,
        "tile_compression": Compression.NONE, "min_lon_e7": round(west * 1e7),
        "min_lat_e7": round(south * 1e7), "max_lon_e7": round(east * 1e7),
        "max_lat_e7": round(north * 1e7), "center_lon_e7": round((west + east) * 5e6),
        "center_lat_e7": round((south + north) * 5e6), "center_zoom": 6,
    }
    metadata = {"attribution": COPYRIGHT, "notice": COPYRIGHT_NOTICE, "format": "png", "scheme": "xyz",
                "minzoom": MIN_ZOOM, "maxzoom": MAX_ZOOM, "tileSize": SIZE}
    output = {"terrain-rgb": tiles / "terrain-rgb.pmtiles", "hillshade": tiles / "hillshade.pmtiles"}
    tiles.mkdir(parents=True, exist_ok=True)
    # The PMTiles library spools data to a temporary file. Keep it on the
    # workspace drive alongside the build scratch files.
    saved_temp = tempfile.tempdir
    tempfile.tempdir = str(Path(work).resolve())
    try:
        pending = {key: path.with_suffix(".pending") for key, path in output.items()}
        with ExitStack() as stack:
            scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="terrain-web-")))
            print("Preparing terrain and hillshade overviews", flush=True)
            dem = stack.enter_context(with_overviews(derived / "dem_utm.tif", scratch))
            shade = stack.enter_context(with_overviews(derived / "hillshade.tif", scratch))
            writers = {
                key: Writer(stack.enter_context(path.open("wb"))) for key, path in pending.items()
            }
            write_tile_rows(dem, shade, border, writers["terrain-rgb"], writers["hillshade"])
            writers["terrain-rgb"].finalize(header.copy(), {
                **metadata, "name": "Ghana Terrain-RGB", "encoding": "mapbox",
                "description": "Copernicus DEM surface heights in metres relative to EGM2008.",
            })
            writers["hillshade"].finalize(header.copy(), {
                **metadata, "name": "Ghana shaded relief",
                "description": "Multi-azimuth hillshade clipped to the geoBoundaries Ghana border.",
            })
        for key, path in output.items():
            pending[key].replace(path)
    finally:
        tempfile.tempdir = saved_temp
    return {path.name: path.stat().st_size for path in output.values()}
