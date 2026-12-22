import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile

from rasterio.shutil import copy as copy_raster
from requests.exceptions import ChunkedEncodingError, ConnectionError, HTTPError, SSLError, Timeout

from src.catalog import check_cancel


GIB = 1024 ** 3
RESERVE = 512 * 1024 ** 2
CHUNK = 4 * 1024 ** 2
TIFF_HEADERS = {b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"}


class InsufficientSpace(Exception):
    pass


class SceneUnavailable(Exception):
    pass


class IncompleteDownload(Exception):
    pass


def size_text(size):
    if size >= GIB:
        return f"{size / GIB:,.2f} GiB"
    return f"{size / 1024 ** 2:,.1f} MiB"


def available(path):
    path = Path(path).resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    if not path.is_dir():
        raise ValueError(f"输出路径不是目录：{path}")
    return shutil.disk_usage(path).free


def require_space(path, needed):
    if available(path) < needed:
        raise InsufficientSpace(f"磁盘空间不足，至少需要 {size_text(needed)}。")


def completed(path):
    if not path.is_file():
        return False
    with path.open("rb") as file:
        return file.read(4) in TIFF_HEADERS and path.stat().st_size > 8


def pending_jobs(plans, root, skip_existing=True):
    jobs = (
        (scene, scene.output(plan.directory(root)))
        for plan in plans for scene in plan.scenes
    )
    return [
        (scene, destination)
        for scene, destination in jobs
        if not skip_existing or not completed(destination)
    ]


def estimate(jobs):
    sizes = [scene.zip_bytes or GIB for scene, _ in jobs]
    transfer = sum(sizes)
    peak = 2 * transfer + max(sizes) + RESERVE if sizes else 0
    missing_sizes = sum(not scene.zip_bytes for scene, _ in jobs)
    return transfer, peak, missing_sizes


def fetch_dem(scene, destination, session, stop, notify, retry_notice=None):
    delays = (3, 10)
    for attempt in range(len(delays) + 1):
        try:
            return fetch_once(scene, destination, session, stop, notify)
        except (Timeout, ConnectionError, ChunkedEncodingError, IncompleteDownload, HTTPError) as error:
            if isinstance(error, SSLError) or (
                isinstance(error, HTTPError) and error.response.status_code not in {408, 429, 500, 502, 503, 504}
            ):
                raise
            check_cancel(stop)
            if attempt == len(delays):
                raise SceneUnavailable(f"3 次下载尝试后仍失败：{error}") from error
            delay = delays[attempt]
            if retry_notice:
                retry_notice(attempt + 2, delay)
            stop.wait(delay)
            check_cancel(stop)


def fetch_once(scene, destination, session, stop, notify):
    check_cancel(stop)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".asf-", dir=destination.parent) as temp:
        archive = Path(temp) / "scene.zip"
        staging = Path(temp) / "dem.tif"
        with session.get(scene.url, stream=True, timeout=(15, 90)) as response:
            response.raise_for_status()
            if "text/html" in response.headers.get("Content-Type", "").lower():
                raise ValueError("数据服务返回了登录网页，请检查 Earthdata 数据授权。")
            length = int(response.headers.get("Content-Length") or 0)
            require_space(temp, (length or scene.zip_bytes) + RESERVE)
            received = 0
            with archive.open("wb") as file:
                for chunk in response.iter_content(CHUNK):
                    check_cancel(stop)
                    require_space(temp, len(chunk) + RESERVE)
                    file.write(chunk)
                    received += len(chunk)
                    notify(received, length or scene.zip_bytes)
            if length and received != length:
                raise IncompleteDownload("ZIP 下载未传输完整。")

        check_cancel(stop)
        is_hgt = bool(scene.product.collection)
        suffix = ".hgt" if is_hgt else ".dem.tif"
        extracted = Path(temp) / f"{scene.name}.hgt" if is_hgt else staging
        with ZipFile(archive) as package:
            entries = [
                entry for entry in package.infolist()
                if not entry.is_dir() and entry.filename.lower().endswith(suffix)
            ]
            if len(entries) != 1:
                raise ValueError(f"ZIP 内应有且仅有一个 {suffix} 文件。")
            entry = entries[0]
            require_space(temp, entry.file_size + RESERVE)
            with package.open(entry) as source, extracted.open("wb") as target:
                while chunk := source.read(CHUNK):
                    check_cancel(stop)
                    require_space(temp, len(chunk) + RESERVE)
                    target.write(chunk)
        if extracted.stat().st_size != entry.file_size:
            raise ValueError("解压后的文件大小无效。")
        if is_hgt:
            require_space(temp, 2 * entry.file_size + RESERVE)
            copy_raster(extracted, staging, driver="GTiff", compress="deflate", tiled=True)
        if not completed(staging):
            raise ValueError("解压后的 DEM 文件大小或 TIFF 文件头无效。")
        check_cancel(stop)
        staging.replace(destination)
