"""Build the Ghana atlas terrain outputs from the selected local source catalogue."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.fill import fillnodata
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_geom
from rasterio.windows import Window, bounds
from shapely import make_valid, union_all
from shapely.geometry import box, shape
from shapely.prepared import prep
import yaml


HERE = Path(__file__).resolve().parent
PIPELINE = HERE if (HERE / "sources.yaml").is_file() else HERE.parent
WORK = PIPELINE / "derived" / ".terrain-work" if HERE == PIPELINE else HERE / ".work"
UTM = CRS.from_epsg(32630)
LON_LAT = CRS.from_epsg(4326)
CELL = 30
BUFFER_M = 10_000
NODATA = -9999.0
SHADE_NODATA = 0
MAX_FILL = 12
FLOAT_RASTERS = ("dem_utm", "slope_deg", "aspect")
SHADING_LIGHTS = ((225, 0.15), (270, 0.25), (315, 0.35), (360, 0.25))
# This water-only one-degree cell has no file in the AWS inventory. Validate that
# it intersects no Ghana cells before applying the publisher's zero-height rule.
OCEAN_TILE = (-4, 4, -3, 5)


@dataclass(frozen=True)
class DemTile:
    path: Path
    transform: rasterio.Affine
    width: int
    height: int
    nodata: float | None


def source_paths(catalogue, raw, source_id):
    record = catalogue["sources"][source_id]
    if record["state"] != "selected":
        raise ValueError(f"{source_id} is not selected")
    paths = [raw / source_id / entry["path"] for entry in record["files"]]
    if not paths or any(not path.is_file() for path in paths):
        raise FileNotFoundError(f"Pinned files missing from {raw / source_id}")
    return paths


def national_polygon(boundary):
    collection = json.loads(boundary.read_text(encoding="utf-8"))
    return union_all([make_valid(shape(item["geometry"])) for item in collection["features"]])


def project(geometry, source, destination):
    return shape(transform_geom(source, destination, geometry.__geo_interface__))


def make_native_mosaic(paths, national, work):
    tiles = []
    for path in paths:
        with rasterio.open(path) as dataset:
            if (dataset.crs != LON_LAT or dataset.shape != (3600, 3600)
                    or dataset.dtypes != ("float32",) or any(dataset.transform[i] != 0 for i in (1, 3))):
                raise ValueError(f"Unexpected Copernicus COG layout in {path}")
            tiles.append(DemTile(path, dataset.transform, dataset.width, dataset.height, dataset.nodata))

    base = tiles[0].transform
    left, _, _, top = OCEAN_TILE
    if national.intersects(box(*OCEAN_TILE)):
        raise ValueError("The missing Copernicus ocean cell intersects Ghana's boundary")
    # Copernicus source data are pixel-is-point. Use the same half-pixel offset
    # as the pinned source grid when introducing the documented seawater cell.
    ocean_transform = rasterio.Affine(
        base.a, 0, left + base.c - round(base.c),
        0, base.e, top + base.f - round(base.f),
    )
    ocean = work / "ocean_N04_W004.tif"
    with rasterio.open(ocean, "w", driver="GTiff", width=3600, height=3600, count=1,
                       dtype="float32", crs=LON_LAT, transform=ocean_transform, compress="deflate") as dataset:
        dataset.write(np.zeros((3600, 3600), dtype=np.float32), 1)
    tiles.append(DemTile(ocean, ocean_transform, 3600, 3600, None))

    min_x = min(tile.transform.c for tile in tiles)
    max_y = max(tile.transform.f for tile in tiles)
    xres, yres = base.a, base.e
    placed = []
    for tile in tiles:
        col = (tile.transform.c - min_x) / xres
        row = (tile.transform.f - max_y) / yres
        if (not math.isclose(col, round(col), abs_tol=1e-6)
                or not math.isclose(row, round(row), abs_tol=1e-6)
                or tile.transform.a != xres or tile.transform.e != yres):
            raise ValueError(f"DEM tiles do not share one native grid: {tile.path}")
        placed.append((tile, round(col), round(row)))
    width = max(col + tile.width for tile, col, _ in placed)
    height = max(row + tile.height for tile, _, row in placed)
    vrt = ET.Element("VRTDataset", rasterXSize=str(width), rasterYSize=str(height))
    ET.SubElement(vrt, "SRS").text = LON_LAT.to_wkt()
    ET.SubElement(vrt, "GeoTransform").text = f"{min_x}, {xres}, 0, {max_y}, 0, {yres}"
    band = ET.SubElement(vrt, "VRTRasterBand", dataType="Float32", band="1")
    ET.SubElement(band, "NoDataValue").text = str(NODATA)
    for tile, col, row in placed:
        source = ET.SubElement(band, "ComplexSource")
        ET.SubElement(source, "SourceFilename", relativeToVRT="0").text = tile.path.as_posix()
        ET.SubElement(source, "SourceBand").text = "1"
        size = {"xSize": str(tile.width), "ySize": str(tile.height)}
        ET.SubElement(source, "SrcRect", xOff="0", yOff="0", **size)
        ET.SubElement(source, "DstRect", xOff=str(col), yOff=str(row), **size)
        if tile.nodata is not None:
            ET.SubElement(source, "NODATA").text = str(tile.nodata)
    mosaic = work / "native_mosaic.vrt"
    ET.ElementTree(vrt).write(mosaic, encoding="utf-8", xml_declaration=True)
    return mosaic


def grid(geometry):
    west, south, east, north = geometry.bounds
    west, south = (math.floor(value / CELL) * CELL for value in (west, south))
    east, north = (math.ceil(value / CELL) * CELL for value in (east, north))
    return rasterio.Affine(CELL, 0, west, 0, -CELL, north), (east - west) // CELL, (north - south) // CELL


def raster_profile(transform, width, height, integer):
    return {
        "driver": "GTiff", "crs": UTM, "transform": transform, "width": width, "height": height,
        "count": 1, "dtype": "uint8" if integer else "float32", "tiled": True,
        "blockxsize": 512, "blockysize": 512, "compress": "zstd", "zstd_level": 3,
        "predictor": 2 if integer else 3, "nodata": SHADE_NODATA if integer else NODATA,
        "BIGTIFF": "IF_SAFER", "SPARSE_OK": "TRUE",
    }


def outer_window(inner, margin):
    return Window(inner.col_off - margin, inner.row_off - margin,
                  inner.width + margin * 2, inner.height + margin * 2)


def read_padded(dataset, window):
    clipped = window.intersection(Window(0, 0, dataset.width, dataset.height))
    values = dataset.read(1, window=clipped)
    top, left = int(clipped.row_off - window.row_off), int(clipped.col_off - window.col_off)
    bottom = int(window.height - clipped.height) - top
    right = int(window.width - clipped.width) - left
    return np.pad(values, ((top, bottom), (left, right)), constant_values=NODATA)


def dem_values(warped, output_window):
    padded_window = outer_window(output_window, MAX_FILL + 1)
    padded = read_padded(warped, padded_window)
    valid = np.isfinite(padded) & (padded != NODATA)
    before = valid[MAX_FILL + 1:-MAX_FILL - 1, MAX_FILL + 1:-MAX_FILL - 1]
    # Ocean and far-outside-coverage portions are kept disjoint from unresolved
    # terrestrial voids by the separate buffered mask checked by the caller.
    if not valid.all():
        padded[~valid] = NODATA
        padded = fillnodata(padded, valid.astype(np.uint8), max_search_distance=MAX_FILL)
    return padded[MAX_FILL:-MAX_FILL, MAX_FILL:-MAX_FILL], before


def derivatives(padded):
    """Horn slope, downhill aspect clockwise from north, and multi-light shade."""
    height, width = padded.shape[0] - 2, padded.shape[1] - 2
    center = padded[1:-1, 1:-1]

    def neighbor(row, col):
        data = padded[row:row + height, col:col + width]
        return np.where(data == NODATA, center, data)

    nw, n, ne = (neighbor(0, col) for col in range(3))
    w, e = neighbor(1, 0), neighbor(1, 2)
    sw, s, se = (neighbor(2, col) for col in range(3))
    east_gradient = (ne + 2 * e + se - nw - 2 * w - sw) / (CELL * 8)
    north_gradient = (nw + 2 * n + ne - sw - 2 * s - se) / (CELL * 8)
    tangent = np.hypot(east_gradient, north_gradient)
    slope = np.degrees(np.arctan(tangent))
    aspect = np.mod(np.degrees(np.arctan2(-east_gradient, -north_gradient)), 360.0)
    aspect[(tangent == 0) | (aspect == 360)] = 0  # Undefined on flats; companion slope is zero.

    sun_angle = math.radians(45)
    horizontal, vertical = math.cos(sun_angle), math.sin(sun_angle)
    shade = np.zeros_like(center)
    for azimuth, weight in SHADING_LIGHTS:
        angle = math.radians(azimuth)
        dot = (vertical - horizontal * (east_gradient * math.sin(angle)
                                       + north_gradient * math.cos(angle)))
        shade += weight * np.maximum(dot, 0)
    shade /= np.hypot(tangent, 1)
    brightness = np.clip(np.rint(shade * 254) + 1, 1, 255).astype(np.uint8)
    return slope, aspect, brightness


def write_surfaces(mosaic, national, derived):
    projected = project(national, LON_LAT, UTM)
    buffer = projected.buffer(BUFFER_M)
    transform, width, height = grid(buffer)
    prepared = prep(buffer)
    names = (*FLOAT_RASTERS, "hillshade")
    derived.mkdir(parents=True, exist_ok=True)
    pending = [derived / f"{name}.pending.tif" for name in names]
    filled = 0
    cells = 0
    print(f"Writing UTM 30N surfaces on a {width} × {height} grid", flush=True)
    with ExitStack() as stack:
        source = stack.enter_context(rasterio.open(mosaic))
        warped = stack.enter_context(WarpedVRT(
            source, crs=UTM, width=width + 2, height=height + 2,
            transform=transform * rasterio.Affine.translation(-1, -1), nodata=NODATA,
            resampling=Resampling.bilinear, warp_mem_limit=256,
        ))
        destinations = [
            stack.enter_context(rasterio.open(path, "w", **raster_profile(
                transform, width, height, name == "hillshade"
            )))
            for name, path in zip(names, pending, strict=True)
        ]
        for (row, col), window in destinations[0].block_windows(1):
            if col == 0 and row % 8 == 0:
                print(f"Processed {int(window.row_off)} of {height} raster rows", flush=True)
            if not prepared.intersects(box(*bounds(window, transform))):
                continue
            keep = geometry_mask([buffer], (int(window.height), int(window.width)),
                                 destinations[0].window_transform(window), invert=True)
            if not keep.any():
                continue
            warped_window = Window(window.col_off + 1, window.row_off + 1, window.width, window.height)
            padded, before = dem_values(warped, warped_window)
            dem = padded[1:-1, 1:-1]
            if not np.all(np.isfinite(dem[keep]) & (dem[keep] != NODATA)):
                raise ValueError(f"Unfilled cells in the 10 km Ghana buffer at {bounds(window, transform)}")
            filled += int(np.count_nonzero(keep & ~before))
            cells += int(keep.sum())
            slope, aspect, hillshade = derivatives(padded)
            for output, array in zip(destinations, (dem, slope, aspect, hillshade), strict=True):
                output.write(np.where(keep, array, output.nodata).astype(output.dtypes[0]), 1, window=window)
        for output in destinations:
            output.update_tags(source_id="copernicus-dem", vertical_datum="EGM2008",
                               border_source_id="ghana-adm0", buffer_m=str(BUFFER_M))
    for path, name in zip(pending, names, strict=True):
        path.replace(derived / f"{name}.tif")
    return {"shape": [height, width], "affine": list(transform)[:6], "epsg": UTM.to_epsg(),
            "buffer_m": BUFFER_M, "valid_cells": cells, "filled_cells": filled}


def read_inputs(options):
    catalogue = yaml.safe_load(options.sources.read_text(encoding="utf-8"))
    dem = source_paths(catalogue, options.raw, "copernicus-dem")
    [boundary] = source_paths(catalogue, options.raw, "ghana-adm0")
    return dem, national_polygon(boundary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["all", "surfaces", "tiles"], default="all")
    parser.add_argument("--sources", type=Path, default=PIPELINE / "sources.yaml")
    parser.add_argument("--raw", type=Path, default=PIPELINE / "raw")
    parser.add_argument("--work", type=Path, default=WORK)
    parser.add_argument("--derived", type=Path, default=PIPELINE / "derived")
    parser.add_argument("--tiles", type=Path, default=PIPELINE / "tiles")
    options = parser.parse_args()
    options.work = options.work.resolve()
    options.work.mkdir(parents=True, exist_ok=True)
    tiles, national = read_inputs(options)
    with rasterio.Env(GDAL_CACHEMAX=256 * 1024**2):
        if options.stage != "tiles":
            mosaic = make_native_mosaic(tiles, national, options.work)
            info = write_surfaces(mosaic, national, options.derived)
            print(json.dumps(info, indent=2), flush=True)
        if options.stage != "surfaces":
            from terrain_tiles import write_tiles

            info = write_tiles(national, options.derived, options.tiles, options.work)
            print(json.dumps(info, indent=2), flush=True)


if __name__ == "__main__":
    main()
