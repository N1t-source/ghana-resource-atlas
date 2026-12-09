"""Check staged surfaces and raster PMTiles against Ghana and selected inputs."""

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import importlib
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image
from pmtiles.reader import MmapSource, Reader, all_tiles
from pmtiles.tile import Compression, TileType
import rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform
from rasterio.windows import bounds, Window
from shapely.geometry import box, Point
from shapely.prepared import prep

from terrain_tiles import (
    COPYRIGHT, COPYRIGHT_NOTICE, MAX_ZOOM, MERCATOR, MIN_ZOOM, SIZE,
    tile_bounds, tile_coverages, tile_range,
)


terrain = importlib.import_module("01_terrain")
CHECKS = (
    ("Leklata summit, owner-approved replacement for Afadja", 0.603200, 7.026980, 900),
    ("Accra, Kotoka airport", -0.166790, 5.605190, 60),
    ("Kumasi, GeoNames city center", -1.624432, 6.688477, 250),
    ("Tamale, GeoNames city center", -0.839296, 9.400785, 180),
    ("Lake Volta, open water", -0.015000, 6.370000, 85),
)
DIAGNOSTICS = (
    ("Afadja summit, original acceptance reference", 0.562041, 7.022447, 885),
    ("Afadja summit, coordinate-specific published elevation", 0.562041, 7.022447, 587),
    ("Alternative published Afadja position near Leklata", 0.603333, 7.026944, 885),
    ("Wikidata Afadja position", 0.355000, 7.144400, 885),
)


def verify_profile(datasets, buffered):
    transform, width, height = terrain.grid(buffered)
    for dataset in datasets:
        if (dataset.crs != terrain.UTM or dataset.transform != transform
                or dataset.shape != (height, width) or dataset.count != 1):
            raise AssertionError(f"Unexpected grid in {dataset.name}")
    return {"epsg": 32630, "shape": [height, width], "affine": list(transform)[:6]}


def verify_masks(datasets, buffered):
    dem = datasets[0]
    prepared = prep(buffered)
    count = 0
    extents = [[float("inf"), float("-inf")] for _ in datasets]
    for _, window in dem.block_windows(1):
        block = box(*bounds(window, dem.transform))
        if prepared.intersects(block):
            keep = geometry_mask([buffered], (int(window.height), int(window.width)),
                                 dem.window_transform(window), invert=True)
        else:
            keep = np.zeros((int(window.height), int(window.width)), dtype=bool)
        count += int(keep.sum())
        for dataset, extent in zip(datasets, extents, strict=True):
            values = dataset.read(1, window=window)
            valid = np.isfinite(values) & (values != dataset.nodata)
            if not np.array_equal(valid, keep):
                raise AssertionError(f"Missing or exposed buffer cell in {dataset.name} at {window}")
            if keep.any():
                extent[0] = min(extent[0], float(values[keep].min()))
                extent[1] = max(extent[1], float(values[keep].max()))
    if not (0 <= extents[1][0] <= extents[1][1] < 90 and 0 <= extents[2][0] <= extents[2][1] < 360):
        raise AssertionError(f"Impossible slope or aspect range: {extents}")
    return {"buffer_valid_cells": count, "value_ranges": extents}


def elevation_records(dem, source_paths, country):
    with ExitStack() as stack:
        tiles = [stack.enter_context(rasterio.open(path)) for path in source_paths]
        records = []
        for name, lon, lat, benchmark in (*CHECKS, *DIAGNOSTICS):
            x, y = transform(terrain.LON_LAT, dem.crs, [lon], [lat])
            point = (x[0], y[0])
            elevation = float(next(dem.sample([point]))[0])
            if not np.isfinite(elevation) or elevation == dem.nodata:
                raise AssertionError(f"Missing DEM elevation for {name}")
            [tile] = [tile for tile in tiles if box(*tile.bounds).contains(Point(lon, lat))]
            raw = float(next(tile.sample([(lon, lat)]))[0])
            records.append({
                "point": name, "longitude": lon, "latitude": lat, "benchmark_m": benchmark,
                "utm_dem_m": round(elevation, 3), "raw_dem_m": round(raw, 3),
                "distance_to_ghana_m": round(country.distance(Point(point)), 1),
                "within_25m": bool(abs(elevation - benchmark) <= 25),
            })
    return records[:len(CHECKS)], records[len(CHECKS):]


def verify_horn_plane():
    x = np.broadcast_to(np.arange(5, dtype=np.float32), (5, 5))
    descending_north = np.broadcast_to(np.arange(5, dtype=np.float32)[:, None], (5, 5))
    for heights, expected_aspect in ((x * 30, 270), (descending_north * 30, 0)):
        slope, aspect, _ = terrain.derivatives(heights)
        np.testing.assert_allclose(slope, 45)
        np.testing.assert_allclose(aspect, expected_aspect)


def local_summit(dem, country, lon, lat, radius):
    x, y = transform(terrain.LON_LAT, dem.crs, [lon], [lat])
    neighborhood = Point(x[0], y[0]).buffer(radius)
    left, bottom, right, top = neighborhood.bounds
    upper, left_col = dem.index(left, top)
    lower, right_col = dem.index(right, bottom)
    window = Window(left_col, upper, right_col - left_col + 1, lower - upper + 1)
    data = dem.read(1, window=window)
    local_transform = dem.window_transform(window)
    results = {}
    for label, geometry in (("buffered_dem_max_m", neighborhood),
                            ("national_dem_max_m", neighborhood.intersection(country))):
        keep = geometry_mask([geometry], data.shape, local_transform, invert=True)
        results[label] = round(float(data[keep].max()), 3)
    return {"longitude": lon, "latitude": lat, "radius_m": radius, **results}


def verify_native_edges(mosaic, sources):
    tile_at = {}
    with ExitStack() as stack:
        native = stack.enter_context(rasterio.open(mosaic))
        for path in (*sources, mosaic.with_name("ocean_N04_W004.tif")):
            raster = stack.enter_context(rasterio.open(path))
            tile_at[round(raster.bounds.left), round(raster.bounds.top)] = raster
        pairs = 0
        for (col, row), current in tile_at.items():
            for target, first, second in (
                ((col + 1, row), Window(3599, 0, 1, 3600), Window(0, 0, 1, 3600)),
                ((col, row - 1), Window(0, 3599, 3600, 1), Window(0, 0, 3600, 1)),
            ):
                neighbor = tile_at.get(target)
                if neighbor is None:
                    continue
                for dataset, window in ((current, first), (neighbor, second)):
                    row_offset, col_offset = native.index(*dataset.xy(int(window.row_off), int(window.col_off)))
                    native_window = Window(col_offset, row_offset, window.width, window.height)
                    np.testing.assert_array_equal(dataset.read(1, window=window),
                                                  native.read(1, window=native_window))
                pairs += 1
    return {"native_tile_edges_compared": pairs, "native_edge_cells_compared": pairs * 7200}


def verify_surfaces(options, sources, national):
    projected = terrain.project(national, terrain.LON_LAT, terrain.UTM)
    buffered = projected.buffer(terrain.BUFFER_M)
    verify_horn_plane()
    seams = verify_native_edges(options.work / "native_mosaic.vrt", sources)
    with ExitStack() as stack:
        datasets = [stack.enter_context(rasterio.open(options.derived / f"{name}.tif"))
                    for name in (*terrain.FLOAT_RASTERS, "hillshade")]
        grid = verify_profile(datasets, buffered)
        elevations, diagnostics = elevation_records(datasets[0], sources, projected)
        maxima = {
            name: local_summit(datasets[0], projected, longitude, latitude, radius)
            for name, longitude, latitude, radius in (
                ("Afadja", 0.562041, 7.022447, 100), ("Leklata", 0.603200, 7.026980, 600),
            )
        }
        masks = verify_masks(datasets, buffered)
    return {**grid, **masks, **seams, "horn_plane": "pass",
            "elevation_checks": elevations, "summit_diagnostics": diagnostics, "local_summit_maxima": maxima}


def verify_tiles(options, national):
    mercator = terrain.project(national, terrain.LON_LAT, MERCATOR)
    prepared = prep(mercator)
    totals = {}
    expected_tiles = set()
    for zoom in range(MIN_ZOOM, MAX_ZOOM + 1):
        start_x, start_y, end_x, end_y = tile_range(mercator, zoom)
        for x in range(start_x, end_x):
            for y in range(start_y, end_y):
                tile = box(*tile_bounds(x, y, zoom))
                if prepared.covers(tile) or (prepared.intersects(tile) and tile_coverages(mercator, prepared, tile).any()):
                    expected_tiles.add((zoom, x, y))

    for name in ("terrain-rgb", "hillshade"):
        path = options.tiles / f"{name}.pmtiles"
        with path.open("rb") as file:
            get_bytes = MmapSource(file)
            archive = Reader(get_bytes)
            header = archive.header()
            metadata = archive.metadata()
            if (header["tile_type"] != TileType.PNG or header["tile_compression"] != Compression.NONE
                    or header["min_zoom"] != MIN_ZOOM or header["max_zoom"] != MAX_ZOOM
                    or metadata["tileSize"] != SIZE or metadata["attribution"] != COPYRIGHT
                    or metadata["notice"] != COPYRIGHT_NOTICE):
                raise AssertionError(f"Unexpected PMTiles header or metadata in {path}")
            tiles = set()
            for zxy, data in all_tiles(get_bytes):
                zoom, x, y = zxy
                with Image.open(io.BytesIO(data)) as image:
                    if image.size != (SIZE, SIZE) or image.format != "PNG":
                        raise AssertionError(f"Bad raster image {zxy} in {path}")
                    if name == "terrain-rgb":
                        rgb = np.array(image.convert("RGB"), dtype=np.int32)
                        elevation = (rgb[:, :, 0] * 65536 + rgb[:, :, 1] * 256 + rgb[:, :, 2]) * 0.1 - 10000
                        if elevation.min() < -100 or elevation.max() > 1500:
                            raise AssertionError(f"Bad Terrain-RGB elevations {zxy} in {path}")
                    if name == "hillshade":
                        expected = tile_coverages(mercator, prepared, box(*tile_bounds(x, y, zoom)))
                        alpha = np.array(image.convert("RGBA"))[:, :, 3]
                        np.testing.assert_array_equal(np.rint(expected * 63.75), alpha,
                                                      err_msg=f"Border clip at {zxy}")
                tiles.add(zxy)
            totals[name] = {"bytes": path.stat().st_size, "tile_count_by_zoom":
                            dict(sorted(Counter(zoom for zoom, _, _ in tiles).items())),
                            "sha256": hashlib.file_digest(file, "sha256").hexdigest()}
            if len(tiles) != header["addressed_tiles_count"]:
                raise AssertionError(f"Unexpected count of addressed tiles in {path}")
            if (tiles != expected_tiles
                    or set(totals[name]["tile_count_by_zoom"]) != set(range(MIN_ZOOM, MAX_ZOOM + 1))):
                raise AssertionError(f"Missing or extra coverage in {path}")
            for zoom in range(MIN_ZOOM, MAX_ZOOM + 1):
                point = min(zxy for zxy in tiles if zxy[0] == zoom)
                if archive.get(*point) is None:
                    raise AssertionError(f"PMTiles indexed retrieval failed at {point} in {path}")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["all", "surfaces", "tiles"], default="all")
    parser.add_argument("--sources", type=Path, default=terrain.PIPELINE / "sources.yaml")
    parser.add_argument("--raw", type=Path, default=terrain.PIPELINE / "raw")
    parser.add_argument("--work", type=Path, default=terrain.WORK)
    parser.add_argument("--derived", type=Path, default=terrain.PIPELINE / "derived")
    parser.add_argument("--tiles", type=Path, default=terrain.PIPELINE / "tiles")
    options = parser.parse_args()
    sources, national = terrain.read_inputs(options)
    reports = {}
    with rasterio.Env(GDAL_CACHEMAX=128 * 1024**2):
        if options.stage != "tiles":
            reports["surfaces"] = verify_surfaces(options, sources, national)
        if options.stage != "surfaces":
            reports["tiles"] = verify_tiles(options, national)
    print(json.dumps(reports, indent=2), flush=True)
    if "surfaces" in reports and not all(item["within_25m"] for item in reports["surfaces"]["elevation_checks"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
