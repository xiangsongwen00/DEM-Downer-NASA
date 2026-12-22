import math
import re
from hashlib import sha256
from pathlib import Path

from pyogrio import list_layers
from pyogrio.raw import read
from rasterio.warp import transform_geom
from shapely import from_wkb, make_valid, normalize, union_all
from shapely.geometry import mapping, shape

from src.catalog import Area, check_cancel


VECTOR_SUFFIXES = {".kml", ".shp", ".geojson", ".json", ".gpkg", ".gdb"}


def vector_path(value):
    path = Path(value).resolve(strict=True)
    extension = path.suffix.lower()
    if extension not in VECTOR_SUFFIXES or (extension == ".gdb") != path.is_dir():
        raise ValueError("请选择 KML、SHP、GeoJSON、GeoPackage 文件或 .gdb 文件夹。")
    return path


def polygon_parts(geometry):
    if geometry is None or geometry.is_empty:
        return
    if geometry.geom_type == "Polygon":
        yield geometry
    elif geometry.geom_type in ("MultiPolygon", "GeometryCollection"):
        for part in geometry.geoms:
            yield from polygon_parts(part)


def polygon_layers(path):
    path = vector_path(path)
    found = []
    for name, kind in list_layers(path):
        if kind and "Polygon" in kind:
            found.append(name)
        elif kind and ("Unknown" in kind or "Geometry" in kind or "Surface" in kind):
            _, _, geometries, _ = read(path, layer=name, columns=[], force_2d=True)
            if geometries is not None and any(
                next(polygon_parts(from_wkb(wkb)), None) is not None for wkb in geometries
            ):
                found.append(name)
    return tuple(found)


def load_custom_area(path, layers, name, stop):
    path = vector_path(path)
    if not layers:
        raise ValueError("请至少选择一个面图层。")
    polygons = []
    for layer in layers:
        check_cancel(stop)
        meta, _, geometries, _ = read(path, layer=layer, columns=[], force_2d=True)
        crs = meta["crs"]
        if not crs or "undefined" in crs.lower():
            raise ValueError(f"图层「{layer}」缺少坐标系。请为数据定义正确坐标系后再导入。")
        layer_parts = []
        for wkb in geometries if geometries is not None else ():
            check_cancel(stop)
            for polygon in polygon_parts(from_wkb(wkb)):
                layer_parts.extend(polygon_parts(make_valid(polygon)))
        if not layer_parts:
            raise ValueError(f"图层「{layer}」没有有效的面。")
        # Reproject each layer before union so a package can mix projected CRSs.
        dissolved = union_all(layer_parts)
        if crs.upper() != "EPSG:4326":
            dissolved = shape(transform_geom(crs, "EPSG:4326", mapping(dissolved)))
        polygons.extend(polygon_parts(make_valid(dissolved)))

    check_cancel(stop)
    geometry = normalize(union_all(polygons))
    if geometry.is_empty or geometry.area <= 0 or not all(map(math.isfinite, geometry.bounds)):
        raise ValueError("选中的图层合并后没有有效的下载范围。")
    west, south, east, north = geometry.bounds
    if west < -180.000001 or east > 180.000001 or south < -90.000001 or north > 90.000001:
        raise ValueError("面坐标转换后超出 WGS84 经纬度范围，请检查源坐标系。")
    name = name.strip() or path.stem
    label = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)[:48].strip(" .") or "区域"
    fingerprint = sha256(geometry.wkb).hexdigest()[:12]
    return Area(name, geometry, Path("自定义区域") / f"{label}-{fingerprint}")
