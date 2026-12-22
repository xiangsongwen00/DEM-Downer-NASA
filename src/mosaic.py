import csv
import json
import math
import shutil
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, bounds, from_bounds
from shapely import prepare
from shapely.geometry import box

from src.catalog import Cancelled, check_cancel
from src.downloads import RESERVE, InsufficientSpace, SceneUnavailable, require_space


TILE_SIZE = 512
NODATA = -32768.0
OUTPUT_CRS = "EPSG:4326"
RTC_ARCSECONDS = 0.4
MOSAIC_VERSION = "wgs84-native-nodata-v1"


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


def make_grid(plan):
    step = (plan.product.arcseconds or RTC_ARCSECONDS) / 3600
    offset = 0.5  # Put pixel centers on the geographic grid, as with SRTM postings.
    boundary = plan.geometry
    left, bottom, right, top = boundary.bounds
    x0, y0 = math.floor(left / step + offset), math.floor(bottom / step + offset)
    x1, y1 = math.ceil(right / step + offset), math.ceil(top / step + offset)
    transform = from_origin((x0 - offset) * step, (y1 - offset) * step, step, step)
    return Grid(OUTPUT_CRS, transform, x1 - x0, y1 - y0, boundary)


def windows_for(grid, polygon, remaining=None):
    window = from_bounds(*polygon.bounds, transform=grid.transform)
    row0 = max(0, math.floor(window.row_off / TILE_SIZE) * TILE_SIZE)
    col0 = max(0, math.floor(window.col_off / TILE_SIZE) * TILE_SIZE)
    row1 = min(grid.height, math.ceil(window.row_off + window.height))
    col1 = min(grid.width, math.ceil(window.col_off + window.width))
    prepare(polygon)
    for row in range(row0, row1, TILE_SIZE):
        for col in range(col0, col1, TILE_SIZE):
            if remaining is not None and (row, col) not in remaining:
                continue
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


def fill_candidate(dataset, grid, polygon, get_scene, stop, remaining, on_fill):
    with ExitStack() as resources:
        warped = None
        for window in windows_for(grid, polygon, remaining):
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
                    height=grid.height, dtype="float32", src_nodata=source.nodata,
                    nodata=NODATA, resampling=Resampling.nearest,
                ))
            elevation = warped.read(1, window=window, masked=True)
            values = elevation.data
            # Keep valid below-sea-level elevations, excluding fill codes and
            # values outside the physical elevation range of these Earth DEMs.
            usable = (missing & ~np.ma.getmaskarray(elevation) & np.isfinite(values)
                      & (values >= -12000) & (values <= 10000) & (values != -9999))
            count = int(np.count_nonzero(usable))
            if count:
                block[usable] = elevation.data[usable]
                dataset.write(block, 1, window=window)
                key = (int(window.row_off), int(window.col_off))
                remaining[key] -= count
                if not remaining[key]:
                    del remaining[key]
                on_fill(path, count)


def plan_signature(plan):
    digest = sha256(plan.geometry.wkb)
    for item in plan.candidates:
        scene = item.scene
        digest.update(f"{scene.name}|{scene.acquired.isoformat()}|{scene.url}\n".encode("utf-8"))
        digest.update(item.overlap.wkb)
    return digest.hexdigest()


def take_checkpoint(marker, spare, signature, count):
    if not marker.is_file():
        return None
    claimed = spare / "checkpoint.json"
    try:
        marker.rename(claimed)
        state = json.loads(claimed.read_text(encoding="utf-8"))
        if state["signature"] != signature:
            claimed.rename(marker)
            return None
        directory = (marker.parent / state["directory"]).resolve()
        if (directory.parent != marker.parent.resolve() or not directory.name.startswith(".mosaic-")
                or not (directory / "dem.tif").is_file() or not 0 <= state["next"] <= count):
            return None
        with rasterio.open(directory / "dem.tif") as dataset:
            if dataset.tags().get("checkpoint") != signature:
                return None
        return directory, state
    except (OSError, ValueError, KeyError, rasterio.errors.RasterioError):
        return None


def output_path(plan, root):
    return plan.directory(root) / f"{plan.product.code}_DEM_4326.tif"


def existing_result(plan, root):
    path = output_path(plan, root)
    if not path.is_file():
        path = path.with_stem(f"{path.stem}_partial")
        if not path.is_file():
            return None
    try:
        with rasterio.open(path) as dataset:
            tags = dataset.tags()
            coverage = float(tags["valid_coverage"])
            can_reuse = (tags.get("unavailable_scenes", "0") == "0"
                         and ((coverage == 1 and not path.stem.endswith("_partial"))
                              or tags.get("plan_signature") == plan_signature(plan)))
            if (dataset.crs and dataset.crs.to_epsg() == 4326
                    and tags.get("mosaic_version") == MOSAIC_VERSION
                    and tags.get("product") == plan.product.code and can_reuse):
                return path, coverage
    except (OSError, KeyError, ValueError, rasterio.errors.RasterioError):
        return None
    return None


def compose(plan, root, grid, get_scene, stop, progress, clip_mosaic=True, resume=True):
    folder = plan.directory(root)
    folder.mkdir(parents=True, exist_ok=True)
    output = output_path(plan, root)
    used = {}
    unavailable = 0
    signature = plan_signature(plan)
    checkpoint_signature = f"{MOSAIC_VERSION}:{signature}:{int(clip_mosaic)}"
    marker = folder / f".{plan.product.code}-mosaic-resume.json"
    spare = Path(tempfile.mkdtemp(prefix=".mosaic-", dir=folder))
    working = spare
    keep = False
    cursor = valid = total = 0
    remaining = {}
    try:
        checkpoint = take_checkpoint(marker, spare, checkpoint_signature, len(plan.candidates)) if resume else None
        if checkpoint:
            working, state = checkpoint
            cursor, valid, total = state["next"], state["valid"], state["total"]
            remaining = {(row, col): pixels for row, col, pixels in state["remaining"]}
            used = {int(i): folder / path for i, path in state["used"].items()}
        staging = working / "dem.tif"
        require_space(folder, max(0, grid.storage - (staging.stat().st_size if checkpoint else 0)) + RESERVE)
        dataset_options = dict(
            driver="GTiff", crs=grid.crs, transform=grid.transform, width=grid.width,
            height=grid.height, count=1, dtype="float32", nodata=NODATA, tiled=True,
            blockxsize=TILE_SIZE, blockysize=TILE_SIZE, compress="deflate", predictor=3,
            BIGTIFF="IF_SAFER", SPARSE_OK=not clip_mosaic,
        )
        with (rasterio.open(staging, "r+") if checkpoint else rasterio.open(staging, "w+", **dataset_options)) as dataset:
            if not checkpoint:
                progress(0, len(plan.candidates), "计算裁剪范围网格")
                for window in windows_for(grid, grid.boundary):
                    check_cancel(stop)
                    pixels = int(np.count_nonzero(mask_for(dataset, window, grid.boundary)))
                    if pixels:
                        remaining[(int(window.row_off), int(window.col_off))] = pixels
                        total += pixels
            for i in range(cursor, len(plan.candidates)):
                if valid >= total:
                    break
                cursor = i
                check_cancel(stop)
                require_space(folder, RESERVE)
                candidate = plan.candidates[i]
                progress(i, len(plan.candidates), candidate.scene.name)

                def on_fill(path, count):
                    nonlocal valid
                    used[i] = path
                    valid += count

                try:
                    fill_candidate(
                        dataset, grid, candidate.overlap, lambda: get_scene(candidate.scene),
                        stop, remaining, on_fill,
                    )
                except SceneUnavailable:
                    unavailable += 1
                cursor = i + 1
            percent = valid / total if total else 0
            dataset.update_tags(product=plan.product.code, mosaic_version=MOSAIC_VERSION,
                                valid_coverage=f"{percent:.8f}",
                                unavailable_scenes=unavailable,
                                plan_signature=signature,
                                selection="newest-valid-first" if not plan.product.collection else plan.period)
        check_cancel(stop)
        if not valid:
            raise ValueError(f"{plan.name} 未得到有效 DEM 像元。")
        partial = "_partial" if valid < total or unavailable else ""
        if clip_mosaic:
            output = output.with_stem(f"{output.stem}{partial}")
        else:
            output = folder / f"{plan.product.code}_scenes{partial}.csv"
            staging = working / "scenes.csv"
            with staging.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("优先顺序", "产品", "采集时间或版本", "瓦片路径"))
                for order, (i, path) in enumerate(used.items(), 1):
                    scene = plan.candidates[i].scene
                    stamp = scene.acquired.isoformat() if not plan.product.collection else plan.period
                    writer.writerow((order, plan.product.code, stamp, str(path.relative_to(folder))))
        staging.replace(output)
        return output, percent
    except (Cancelled, InsufficientSpace):
        if resume and not unavailable and (valid or cursor) and (working / "dem.tif").is_file():
            with rasterio.open(working / "dem.tif", "r+") as dataset:
                dataset.update_tags(checkpoint=checkpoint_signature)
            pending = working / "checkpoint.json"
            pending.write_text(json.dumps({
                "signature": checkpoint_signature, "directory": working.name, "next": cursor,
                "valid": valid, "total": total,
                "remaining": [[row, col, count] for (row, col), count in remaining.items()],
                "used": {i: str(path.relative_to(folder)) for i, path in used.items()},
            }), encoding="utf-8")
            pending.replace(marker)
            keep = True
        raise
    finally:
        for directory in {spare, working}:
            if (not keep or directory != working) and directory.resolve().parent == folder.resolve():
                shutil.rmtree(directory)
