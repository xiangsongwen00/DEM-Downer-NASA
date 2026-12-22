import csv
import math
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_geom
from rasterio.windows import Window, bounds, from_bounds
from shapely import prepare
from shapely.geometry import box, mapping, shape

from src.catalog import check_cancel
from src.downloads import RESERVE, require_space


TILE_SIZE = 512
NODATA = -32768.0


@dataclass(frozen=True)
class Grid:
    crs: str
    transform: object
    width: int
    height: int
    boundary: object

    @property
    def storage(self):
        return (math.ceil(self.width / TILE_SIZE) * math.ceil(self.height / TILE_SIZE)
                * TILE_SIZE * TILE_SIZE * 4)


def project(geometry, crs):
    if crs == "EPSG:4326":
        return geometry
    return shape(transform_geom("EPSG:4326", crs, mapping(geometry)))


def make_grid(plan):
    if plan.product.arcseconds:
        crs = "EPSG:4326"
        step = plan.product.arcseconds / 3600
        offset = 0.5
    else:
        center = plan.geometry.centroid
        zone = max(1, min(60, math.floor((center.x + 180) / 6) + 1))
        crs = f"EPSG:{(32600 if center.y >= 0 else 32700) + zone}"
        step, offset = 12.5, 0
    boundary = project(plan.geometry, crs)
    left, bottom, right, top = boundary.bounds
    x0, y0 = math.floor(left / step + offset), math.floor(bottom / step + offset)
    x1, y1 = math.ceil(right / step + offset), math.ceil(top / step + offset)
    transform = from_origin((x0 - offset) * step, (y1 - offset) * step, step, step)
    return Grid(crs, transform, x1 - x0, y1 - y0, boundary)


def windows_for(grid, polygon):
    window = from_bounds(*polygon.bounds, transform=grid.transform)
    row0 = max(0, math.floor(window.row_off / TILE_SIZE) * TILE_SIZE)
    col0 = max(0, math.floor(window.col_off / TILE_SIZE) * TILE_SIZE)
    row1 = min(grid.height, math.ceil(window.row_off + window.height))
    col1 = min(grid.width, math.ceil(window.col_off + window.width))
    prepare(polygon)
    for row in range(row0, row1, TILE_SIZE):
        for col in range(col0, col1, TILE_SIZE):
            block = Window(col, row, min(TILE_SIZE, grid.width - col), min(TILE_SIZE, grid.height - row))
            if polygon.intersects(box(*bounds(block, grid.transform))):
                yield block


def mask_for(dataset, window, polygon):
    extent = box(*dataset.window_bounds(window))
    dimensions = (int(window.height), int(window.width))
    if polygon.covers(extent):
        return np.ones(dimensions, dtype=bool)
    overlapped = polygon.intersection(extent)
    if not overlapped.area:
        return np.zeros(dimensions, dtype=bool)
    return geometry_mask([overlapped], out_shape=dimensions,
                         transform=dataset.window_transform(window), invert=True)


def fill_candidate(dataset, grid, geometry, get_scene, stop):
    polygon = project(geometry, grid.crs).intersection(grid.boundary)
    path = None
    added = 0
    if polygon.is_empty:
        return path, added
    with ExitStack() as resources:
        warped = None
        for window in windows_for(grid, polygon):
            check_cancel(stop)
            block = dataset.read(1, window=window)
            missing = (block == NODATA) & mask_for(dataset, window, polygon)
            if not missing.any():
                continue
            if warped is None:
                path = get_scene()
                source = resources.enter_context(rasterio.open(path))
                warped = resources.enter_context(WarpedVRT(
                    source, crs=grid.crs, transform=grid.transform, width=grid.width,
                    height=grid.height, dtype="float32", nodata=NODATA,
                ))
            elevation = warped.read(1, window=window, masked=True)
            usable = missing & ~np.ma.getmaskarray(elevation) & np.isfinite(elevation.data)
            count = np.count_nonzero(usable)
            if count:
                block[usable] = elevation.data[usable]
                dataset.write(block, 1, window=window)
                added += count
    return path, added


def output_path(plan, root):
    return root / plan.province / f"{plan.product.code}_DEM.tif"


def existing_result(plan, root):
    path = output_path(plan, root)
    if not path.is_file():
        return None
    try:
        with rasterio.open(path) as dataset:
            tags = dataset.tags()
            coverage = float(tags["valid_coverage"])
            if tags.get("product") == plan.product.code and coverage == 1:
                return path, coverage
    except (OSError, KeyError, ValueError, rasterio.errors.RasterioError):
        return None
    return None


def compose(plan, root, grid, get_scene, stop, progress, clip_mosaic=True):
    folder = root / plan.province
    folder.mkdir(parents=True, exist_ok=True)
    output = output_path(plan, root)
    used = []
    with tempfile.TemporaryDirectory(prefix=".mosaic-", dir=folder) as temporary:
        staging = Path(temporary) / "dem.tif"
        require_space(folder, grid.storage + RESERVE)
        with rasterio.open(
            staging, "w+", driver="GTiff", crs=grid.crs, transform=grid.transform, width=grid.width,
            height=grid.height, count=1, dtype="float32", nodata=NODATA, tiled=True,
            blockxsize=TILE_SIZE, blockysize=TILE_SIZE, compress="deflate", predictor=3,
            BIGTIFF="YES", SPARSE_OK="TRUE",
        ) as dataset:
            total = valid = 0
            progress(0, len(plan.candidates), "计算省界网格")
            for window in windows_for(grid, grid.boundary):
                check_cancel(stop)
                total += np.count_nonzero(mask_for(dataset, window, grid.boundary))
            for i, candidate in enumerate(plan.candidates):
                if valid >= total:
                    break
                check_cancel(stop)
                require_space(folder, RESERVE)
                progress(i, len(plan.candidates), candidate.scene.name)
                path, added = fill_candidate(
                    dataset, grid, candidate.overlap, lambda: get_scene(candidate.scene), stop,
                )
                if added:
                    used.append((candidate.scene, path))
                    valid += added
            percent = valid / total if total else 0
            dataset.update_tags(product=plan.product.code, valid_coverage=f"{percent:.8f}",
                                selection="newest-valid-first" if not plan.product.collection else plan.period)
        check_cancel(stop)
        if not valid:
            raise ValueError(f"{plan.province} 未得到有效 DEM 像元。")
        partial = "_partial" if valid < total else ""
        if clip_mosaic:
            output = output.with_stem(f"{output.stem}{partial}")
        else:
            output = folder / f"{plan.product.code}_scenes{partial}.csv"
            staging = Path(temporary) / "scenes.csv"
            with staging.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("优先顺序", "产品", "采集时间或版本", "瓦片路径"))
                for order, (scene, path) in enumerate(used, 1):
                    stamp = scene.acquired.isoformat() if not plan.product.collection else plan.period
                    writer.writerow((order, plan.product.code, stamp, str(path.relative_to(folder))))
        staging.replace(output)
    return output, percent
