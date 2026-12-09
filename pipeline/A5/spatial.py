from contextlib import ExitStack
from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path
from xml.etree import ElementTree as ET
import json

import numpy as np
import rasterio as rio
from rasterio.crs import CRS
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window
from shapely import make_valid, transform, union_all
from shapely.geometry import box, shape
from pyproj import Transformer


@dataclass(frozen=True)
class Grid:
    crs: CRS
    transform: rio.Affine
    height: int
    width: int

    @classmethod
    def from_bounds(cls, crs, bounds, resolution):
        west, south, east, north = bounds
        xmin, ymin = floor(west / resolution), floor(south / resolution)
        xmax, ymax = ceil(east / resolution), ceil(north / resolution)
        return cls(
            CRS.from_user_input(crs),
            from_origin(xmin * resolution, ymax * resolution, resolution, resolution),
            ymax - ymin,
            xmax - xmin,
        )

    @classmethod
    def from_raster(cls, raster):
        return cls(raster.crs, raster.transform, raster.height, raster.width)

    def windows(self, size=1024):
        for row in range(0, self.height, size):
            for col in range(0, self.width, size):
                yield Window(col, row, min(size, self.width - col), min(size, self.height - row))

    def halo(self, window, pixels):
        col = max(0, int(window.col_off) - pixels)
        row = max(0, int(window.row_off) - pixels)
        end_col = min(self.width, int(window.col_off + window.width) + pixels)
        end_row = min(self.height, int(window.row_off + window.height) + pixels)
        return Window(col, row, end_col - col, end_row - row)

    def raster(self, path, dtype, nodata, count=1):
        return rio.open(
            path, 'w', driver='GTiff', crs=self.crs, transform=self.transform,
            width=self.width, height=self.height, count=count, dtype=dtype, nodata=nodata,
            tiled=True, blockxsize=512, blockysize=512, compress='deflate',
            predictor=3 if np.dtype(dtype).kind == 'f' else 2, BIGTIFF='IF_SAFER',
        )

    def view(self, dataset, resampling, nodata, dtype):
        return WarpedVRT(
            dataset, crs=self.crs, transform=self.transform, width=self.width,
            height=self.height, resampling=resampling, nodata=nodata, dtype=dtype,
            warp_mem_limit=64,
        )

    def burn(self, geometries, window, all_touched=False):
        return rasterize(
            geometries, out_shape=(int(window.height), int(window.width)),
            transform=rio.windows.transform(window, self.transform), fill=0,
            default_value=1, dtype='uint8', all_touched=all_touched,
        )


def boundary_at(path, crs):
    with Path(path).open(encoding='utf-8') as source:
        feature_collection = json.load(source)
    boundary = union_all([make_valid(shape(feature['geometry'])) for feature in feature_collection['features']])
    projector = Transformer.from_crs('EPSG:4326', crs, always_xy=True)
    return transform(boundary, projector.transform, interleaved=False)


def pinned_files(raw, catalog, source_id):
    return [raw / source_id / file['path'] for file in catalog['sources'][source_id]['files']]


def tiled_vrt(paths, target, nodata):
    """Mosaic the aligned source tiles before reprojection, including across tile edges."""
    with ExitStack() as stack:
        sources = [stack.enter_context(rio.open(path)) for path in paths]
        first = sources[0]
        west = min(source.bounds.left for source in sources)
        east = max(source.bounds.right for source in sources)
        north = max(source.bounds.top for source in sources)
        south = min(source.bounds.bottom for source in sources)
        xres, yres = first.res
        root = ET.Element('VRTDataset', rasterXSize=str(round((east - west) / xres)),
                          rasterYSize=str(round((north - south) / yres)))
        ET.SubElement(root, 'SRS').text = first.crs.to_wkt()
        ET.SubElement(root, 'GeoTransform').text = f'{west},{xres},0,{north},0,{-yres}'
        if first.dtypes[0] != 'uint8':
            raise ValueError('The categorical mosaic expects byte-valued source tiles')
        band = ET.SubElement(root, 'VRTRasterBand', dataType='Byte', band='1')
        ET.SubElement(band, 'NoDataValue').text = str(nodata)
        for path, source in zip(paths, sources, strict=True):
            if source.crs != first.crs or not np.allclose(source.res, first.res):
                raise ValueError(f'Incompatible categorical tile {path}')
            x_offset = (source.bounds.left - west) / xres
            y_offset = (north - source.bounds.top) / yres
            if not np.allclose((x_offset, y_offset), (round(x_offset), round(y_offset)), rtol=0, atol=1e-5):
                raise ValueError(f'Tile alignment does not match the mosaic {path}')
            node = ET.SubElement(band, 'ComplexSource')
            ET.SubElement(node, 'SourceFilename', relativeToVRT='0').text = path.resolve().as_posix()
            ET.SubElement(node, 'SourceBand').text = '1'
            ET.SubElement(node, 'SrcRect', xOff='0', yOff='0',
                          xSize=str(source.width), ySize=str(source.height))
            ET.SubElement(node, 'DstRect', xOff=str(round(x_offset)), yOff=str(round(y_offset)),
                          xSize=str(source.width), ySize=str(source.height))
            ET.SubElement(node, 'NODATA').text = str(nodata)
    ET.ElementTree(root).write(target, encoding='utf-8')


def local_soil_vrt(source, target, selected_tiles, boundary, boundary_crs):
    """Narrow the global VRT after checking the coverage of its own native tile layout."""
    tree = ET.parse(source)
    with rio.open(source) as raster:
        projector = Transformer.from_crs(boundary_crs, raster.crs, always_xy=True)
        footprint = transform(boundary.buffer(1500), projector.transform, interleaved=False)
        native = raster.transform
    left, bottom, right, top = footprint.bounds
    for band in tree.getroot().findall('VRTRasterBand'):
        for item in list(band):
            filename = item.find('SourceFilename')
            if filename is None:
                continue
            candidate = (source.parent / filename.text).resolve()
            if candidate not in selected_tiles:
                rectangle = item.find('DstRect')
                x, y, width, height = (float(rectangle.get(key)) for key in ('xOff', 'yOff', 'xSize', 'ySize'))
                west, north = native @ (x, y)
                east, south = native @ (x + width, y + height)
                plausible = west <= right and east >= left and south <= top and north >= bottom
                if plausible and footprint.intersects(box(west, south, east, north)):
                    raise ValueError(f'Unpinned SoilGrids tile intersects the Ghana processing footprint: {filename.text}')
                band.remove(item)
                continue
            if not candidate.is_file():
                raise FileNotFoundError(candidate)
            filename.text = candidate.as_posix()
            filename.set('relativeToVRT', '0')
    tree.write(target, encoding='utf-8')
