import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import asf_search as asf
from shapely import from_wkb, make_valid, prepare
from shapely.geometry import box, shape
from shapely.ops import unary_union

from src.products import PRODUCTS, Product


@dataclass(frozen=True)
class Area:
    name: str
    geometry: object
    subdirectory: Path | None = None


@dataclass(frozen=True)
class Scene:
    name: str
    url: str
    acquired: datetime
    zip_bytes: int
    product: Product = PRODUCTS[0]

    def output(self, directory):
        folder = self.product.code if self.product.collection else str(self.acquired.year)
        return directory / folder / f"{self.name}.dem.tif"


@dataclass(frozen=True)
class Candidate:
    scene: Scene
    overlap: object


@dataclass(frozen=True)
class Plan:
    name: str
    scenes: tuple[Scene, ...]
    coverage: float
    geometry: object
    candidates: tuple[Candidate, ...]
    product: Product
    subdirectory: Path | None = None

    def directory(self, root):
        return root / (self.subdirectory or self.name)

    @property
    def period(self):
        if not self.scenes:
            return "无结果"
        if self.product.collection:
            return f"v{self.product.version}"
        oldest, newest = self.scenes[-1].acquired.year, self.scenes[0].acquired.year
        return str(oldest) if oldest == newest else f"{oldest}–{newest}"


class Cancelled(Exception):
    pass


class ASFSession(asf.ASFSession):
    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", (15, 45))
        return super().request(method, url, **kwargs)

    def login_for(self, product, username, password):
        if not product.collection:
            self.auth_with_creds(username, password)
            return
        response = self.post("https://urs.earthdata.nasa.gov/api/users/find_or_create_token",
                             auth=(username, password), allow_redirects=False)
        response.raise_for_status()
        self.headers["Authorization"] = f"Bearer {response.json()['access_token']}"


def check_cancel(stop):
    if stop.is_set():
        raise Cancelled()


def load_provinces(path):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        crs = db.execute(
            "SELECT srs_id FROM gpkg_geometry_columns "
            "WHERE table_name = 'china_province' AND column_name = 'geom'"
        ).fetchone()
        if crs != (4326,):
            raise ValueError("边界文件须包含 EPSG:4326 的 china_province 图层。")
        rows = db.execute("SELECT name, geom FROM china_province").fetchall()

    provinces = {}
    for name, blob in rows:
        if not name or any(c in name for c in '\\/:*?"<>|') or name in (".", ".."):
            raise ValueError("省级图层包含无效名称。")
        if not blob or blob[:2] != b"GP":
            raise ValueError(f"{name} 缺少有效的 GeoPackage 几何。")
        envelope_size = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
        offset = 8 + envelope_size[(blob[3] >> 1) & 7]
        provinces.setdefault(name, []).append(make_valid(from_wkb(blob[offset:])))

    priority = {"四川省": 0, "重庆市": 1}
    result = [
        Area(name, unary_union(provinces[name]))
        for name in sorted(provinces, key=lambda name: (priority.get(name, 2), name))
    ]
    if not result or any(province.geometry.area <= 0 for province in result):
        raise ValueError("省级图层为空或包含面积为零的行政区。")
    return result


def parse_scene(properties):
    url = properties.get("url") or ""
    parts = urlsplit(url)
    filename = parts.path.rsplit("/", 1)[-1]
    match = re.fullmatch(r"([A-Za-z0-9_-]+_RT1)\.zip", filename, re.IGNORECASE)
    if parts.scheme != "https" or parts.hostname != "datapool.asf.alaska.edu" or not match:
        raise ValueError(f"ASF 未返回可识别的 RT1 ZIP 文件：{filename}")
    acquired = datetime.fromisoformat(properties["startTime"].replace("Z", "+00:00"))
    size = max(0, int(properties.get("bytes") or 0))
    return Scene(match[1], url, acquired, size)


def rtc_catalog(boundary, stop, session):
    for page in asf.search_generator(
        platform=asf.PLATFORM.ALOS,
        processingLevel=asf.PRODUCT_TYPE.RTC_HIGH_RES,
        intersectsWith=box(*boundary.bounds).wkt,
        session=session,
    ):
        check_cancel(stop)
        for product in page:
            yield parse_scene(product.properties), make_valid(shape(product.geometry))


def land_catalog(boundary, product, stop, session):
    params = {
        "short_name": product.collection, "version": product.version,
        "bounding_box": ",".join(map(str, boundary.bounds)), "page_size": 250,
        "provider": "LPCLOUD",
    }
    headers = {}
    while True:
        check_cancel(stop)
        response = session.get("https://cmr.earthdata.nasa.gov/search/granules.umm_json",
                               params=params, headers=headers)
        response.raise_for_status()
        items = response.json()["items"]
        for item in items:
            umm = item["umm"]
            tile = re.search(r"([NS])(\d{2})([EW])(\d{3})", umm["GranuleUR"], re.IGNORECASE)
            if tile is None:
                raise ValueError("NASA 目录返回了无法识别的地形瓦片编号。")
            north, lat, east, lon = tile.groups()
            lat = int(lat) * (-1 if north.upper() == "S" else 1)
            lon = int(lon) * (-1 if east.upper() == "W" else 1)
            url = next((
                link["URL"] for link in umm.get("RelatedUrls", [])
                if link.get("Type") == "GET DATA" and link["URL"].lower().endswith(".zip")
                and urlsplit(link["URL"]).hostname == "data.lpdaac.earthdatacloud.nasa.gov"
                and urlsplit(link["URL"]).scheme == "https"
            ), None)
            if not url:
                raise ValueError(f"NASA 未返回瓦片 {tile[0]} 的 HTTPS ZIP 链接。")
            size = next(iter(umm.get("DataGranule", {}).get("ArchiveAndDistributionInformation", [])), {})
            scale = {"KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}.get(size.get("SizeUnit"), 0)
            zip_bytes = int(size.get("SizeInBytes") or float(size.get("Size") or 0) * scale)
            scene = Scene(tile[0].upper(), url, datetime(2000, 2, 11, tzinfo=timezone.utc),
                          zip_bytes, product)
            yield scene, box(lon, lat, lon + 1, lat + 1)
        if len(items) < params["page_size"]:
            break
        cursor = response.headers.get("CMR-Search-After")
        if not cursor or cursor == headers.get("CMR-Search-After"):
            raise ValueError("NASA 目录分页异常，无法确认覆盖完整。")
        headers["CMR-Search-After"] = cursor


def search_area(area, stop, session, product=PRODUCTS[0]):
    boundary = area.geometry
    prepare(boundary)
    source = land_catalog(boundary, product, stop, session) if product.collection else rtc_catalog(
        boundary, stop, session
    )
    found = {}
    for scene, footprint in source:
        check_cancel(stop)
        if boundary.intersects(footprint):
            overlap = boundary.intersection(footprint)
            if overlap.area > 0:
                found[scene.name] = Candidate(scene, overlap)
    candidates = tuple(sorted(found.values(), key=lambda item: (
        item.scene.acquired, item.scene.name
    ), reverse=True))
    remaining = boundary
    selected = []
    for candidate in candidates:
        check_cancel(stop)
        if remaining.is_empty:
            break
        if remaining.intersects(candidate.overlap):
            uncovered = remaining.difference(candidate.overlap)
            if uncovered.area < remaining.area:
                selected.append(candidate.scene)
                remaining = uncovered
    coverage = 1 - remaining.area / boundary.area
    return Plan(area.name, tuple(selected), max(0, min(1.0, coverage)),
                boundary, candidates, product, area.subdirectory)
