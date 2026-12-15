"""项目、永久边界与分区的持久化层（V1.3 / M01）

设计要点（与 config.py 的 JSON 原子落盘风格一致）：
- 单一 JSON 文件 data/projects.json，读-改-写在同一把 RLock 内完成，避免竞态；
- 所有几何以 WGS84 经纬度存储；面积用测地算法（pyproj.Geod），正确处理多面/孔洞；
- 边界与分区「版本追加、不覆盖」：旧任务引用 <id>@<version> 永远可加载；
- 项目号唯一（同名不同号允许），切换仅改变 active_project_id，数据按 project_id 隔离；
- 不落任何凭据；删除项目只把项目移入 deleted，边界/分区版本保留供历史引用。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import date, datetime

from . import config

PROJECTS_PATH = os.path.join(config.DATA_DIR, "projects.json")
_LOCK = threading.RLock()

BOUNDARY_KINDS = ("mining_right", "monitoring", "buffer", "eco_restoration")
ZONE_TYPES = ("pit", "dump", "industrial_square", "tailings", "road",
              "reclaimed", "to_reclaim", "control", "custom")
_BOUNDARY_LABEL = {
    "mining_right": "矿权范围", "monitoring": "监测范围",
    "buffer": "外围缓冲区", "eco_restoration": "生态修复责任范围",
}
_PROJECT_FIELDS = ("name", "number", "mineral", "mining_method", "crs",
                   "timezone", "cycle", "default_source", "template",
                   "params", "output_dir")


# ---------------- 通用 JSON 读写 ----------------
def _empty() -> dict:
    return {"version": 1, "active_project_id": None, "projects": [],
            "archived": [], "deleted": [], "boundaries": [], "zones": []}


def _load_unlocked() -> dict:
    if not os.path.exists(PROJECTS_PATH):
        return _empty()
    try:
        with open(PROJECTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _empty()
        base = _empty()
        base.update(data)
        return base
    except Exception:
        return _empty()


def _save_unlocked(data: dict) -> None:
    tmp = PROJECTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PROJECTS_PATH)


def _mutate(fn):
    """原子读-改-写：fn(data) 返回 True 表示需要落盘。"""
    with _LOCK:
        data = _load_unlocked()
        changed = fn(data)
        if changed:
            _save_unlocked(data)
        return data


class ProjectError(ValueError):
    """项目/边界/分区的领域错误（供 API 直接转 400）"""


# ---------------- 几何：校验 / 面积 / 缓冲 ----------------
def _geod():
    from pyproj import Geod
    return Geod(ellps="WGS84")


def _utm_epsg(lon: float, lat: float) -> int:
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def _xform(geom, transformer):
    """pyproj Transformer -> shapely 2.x transform 的 Nx2 适配包装。"""
    import numpy as np
    from shapely import transform
    def _fn(coords):
        x, y = transformer.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])
    return transform(geom, _fn)


def _clean_geom(geom):
    from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
    from shapely import make_valid
    if geom is None or geom.is_empty:
        raise ProjectError("边界几何为空")
    if not geom.is_valid:
        try:
            geom = make_valid(geom)
        except Exception:
            geom = geom.buffer(0)
    polys = []
    if isinstance(geom, Polygon):
        polys = [geom]
    elif isinstance(geom, (MultiPolygon, GeometryCollection)):
        for g in geom.geoms:
            if isinstance(g, Polygon):
                polys.append(g)
    if not polys:
        raise ProjectError("边界必须是面要素（Polygon/MultiPolygon），不接受点或线")
    from shapely.geometry import MultiPolygon as MP
    return polys[0] if len(polys) == 1 else MP(polys)


def geodesic_area_km2(geojson: dict) -> float:
    """WGS84 几何的测地面积（km²），正确处理多面与内部孔洞。

    pyproj 按环的绕向判定孔洞，而 GeoJSON 常出现外环与孔洞同向的情况，
    直接 geometry_area_perimeter 会把孔洞加上去。这里显式「外环面积 − 各孔洞面积」，
    与 indices.geom._area_km2 的口径一致，不依赖绕向。
    """
    from shapely.geometry import shape, Polygon, MultiPolygon, LineString
    geom = _clean_geom(shape(geojson))
    geod = _geod()
    def _ring_area(ring):
        return abs(float(geod.geometry_area_perimeter(LineString(ring.coords))[0]))
    polys = geom.geoms if isinstance(geom, MultiPolygon) else [geom]
    total = 0.0
    for p in polys:
        if not isinstance(p, Polygon):
            continue
        total += _ring_area(p.exterior) - sum(_ring_area(r) for r in p.interiors)
    return round(total / 1e6, 4)


def bbox_of(geojson: dict) -> list:
    from shapely.geometry import shape
    return [round(v, 8) for v in _clean_geom(shape(geojson)).bounds]


def normalize_geojson(geojson: dict, crs: str | None = None) -> dict:
    """校验坐标依据并归一化几何为 WGS84。

    - crs 非 WGS84 时必须显式给定（如 EPSG:4490 / EPSG:32649），否则报错，
      绝不猜测坐标系后直接算面积；
    - 经纬度超出合法范围视为投影坐标误传，同样要求显式 CRS。
    """
    from shapely.geometry import shape, mapping
    if not isinstance(geojson, dict) or not geojson.get("type"):
        raise ProjectError("GeoJSON 结构不合法")
    try:
        geom = shape(geojson)
    except Exception as e:
        raise ProjectError(f"GeoJSON 几何解析失败：{e}")
    src = (crs or geojson.get("crs") or "").strip()
    if src and src.upper() not in ("EPSG:4326", "WGS84", "OGC:CRS84"):
        try:
            from pyproj import Transformer
            tr = Transformer.from_crs(src, "EPSG:4326", always_xy=True)
            geom = _xform(geom, tr)
        except Exception as e:
            raise ProjectError(f"坐标转换失败（CRS={src}）：{e}")
    else:
        xs = [c[0] for c in (
            geom.exterior.coords if hasattr(geom, "exterior") else
            [p for g in geom.geoms for p in g.exterior.coords])]
        ys = [c[1] for c in (
            geom.exterior.coords if hasattr(geom, "exterior") else
            [p for g in geom.geoms for p in g.exterior.coords])]
        if xs and (min(xs) < -180.5 or max(xs) > 180.5 or
                   min(ys) < -90.5 or max(ys) > 90.5):
            raise ProjectError(
                "坐标超出经纬度范围：若这是投影坐标，必须显式指定 CRS，"
                "系统不会猜测坐标系后直接计算")
    geom = _clean_geom(geom)
    d = mapping(geom)
    return {"type": d["type"], "coordinates": d["coordinates"]}


def buffer_geojson(geojson: dict, distance_m: float) -> dict:
    """在局部 UTM 投影下按米缓冲，结果回到 WGS84（等距局部投影，面积另用测地）。"""
    from shapely.geometry import shape, mapping
    from pyproj import Transformer
    geom = _clean_geom(shape(geojson))
    c = geom.centroid
    epsg = _utm_epsg(c.x, c.y)
    to_utm = Transformer.from_crs("EPSG:4326", epsg, always_xy=True)
    back = Transformer.from_crs(epsg, "EPSG:4326", always_xy=True)
    buffered = _xform(_xform(geom, to_utm).buffer(float(distance_m)), back)
    d = mapping(_clean_geom(buffered))
    return {"type": d["type"], "coordinates": d["coordinates"]}


def parse_boundary_file(data: bytes, filename: str, crs: str | None = None) -> dict:
    """解析 SHP/ZIP/GeoJSON/KML/KMZ 为 WGS84 几何。

    缺 CRS 的 SHP 必须显式传 crs，否则抛错要求指定（禁止猜测）。
    KML/KMZ/GeoJSON 复用 indices.geom（只读调用，坐标已要求 WGS84）。
    """
    name = filename or "boundary"
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if not data:
        raise ProjectError("文件为空")
    # 注意：KMZ 虽是 ZIP（PK 开头），但必须走 aoi_geom 解析 KML；普通 .zip 走 SHP 分支。
    # 因此不能仅凭 PK magic 判定，先按扩展名分流。
    if ext in ("kml", "kmz", "geojson", "json") or (
            ext not in ("zip", "shp") and data.lstrip()[:1] in (b"{", b"<")):
        from .indices import geom as aoi_geom
        try:
            parsed = aoi_geom.parse_aoi(data, name)
        except ValueError as e:
            raise ProjectError(str(e))
        gj = parsed["geojson"]
        return {"geojson": gj, "bbox": parsed["bbox"],
                "area_km2": parsed["area_km2"], "vertices": parsed["vertices"],
                "parts": parsed["parts"], "crs": "EPSG:4326"}
    if ext in ("shp", "zip"):
        import io
        import zipfile
        import tempfile
        if ext == "zip":
            try:
                z = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise ProjectError("ZIP 损坏或不是有效压缩包")
            shps = [n for n in z.namelist() if n.lower().endswith(".shp")]
            if not shps:
                raise ProjectError("ZIP 中没有 .shp 文件")
            # geopandas 需文件路径：解到临时目录（用后即删，不落在 data/）
            with tempfile.TemporaryDirectory() as td:
                z.extractall(td)
                shp = os.path.join(td, shps[0])
                return _read_shp(shp, crs)
        raise ProjectError(
            "仅上传 .shp 缺少配套 .dbf/.shx/.prj；请打包为 ZIP 上传"
            f"（已收到 {len(data)} 字节）")
    raise ProjectError(f"不支持的边界文件类型：.{ext}（支持 SHP/ZIP/GeoJSON/KML/KMZ）")


def _read_shp(shp: str, crs: str | None) -> dict:
    import geopandas as gpd
    try:
        gdf = gpd.read_file(shp)
    except Exception as e:
        raise ProjectError(f"SHP 读取失败：{e}")
    if gdf.crs is None and not crs:
        raise ProjectError("SHP 缺少 .prj（无坐标依据），请显式指定 CRS，系统不会猜测")
    if crs:
        try:
            gdf = gdf.set_crs(crs, allow_override=True)
        except Exception as e:
            raise ProjectError(f"指定的 CRS 不合法（{crs}）：{e}")
    gdf = gdf.to_crs("EPSG:4326")
    geoms = [g for g in gdf.geometry if g is not None and not g.is_empty]
    if not geoms:
        raise ProjectError("SHP 中没有有效面要素")
    from shapely.geometry import MultiPolygon, mapping
    from shapely.ops import unary_union
    geom = _clean_geom(unary_union(geoms))
    d = mapping(geom)
    gj = {"type": d["type"], "coordinates": d["coordinates"]}
    return {"geojson": gj, "bbox": bbox_of(gj),
            "area_km2": geodesic_area_km2(gj),
            "vertices": sum(len(g.exterior.coords) for g in (
                geom.geoms if isinstance(geom, MultiPolygon) else [geom])),
            "parts": len(geom.geoms) if isinstance(geom, MultiPolygon) else 1,
            "crs": str(crs or gdf.crs)}


# ---------------- 项目 CRUD ----------------
def _next_project_id() -> str:
    return "P" + uuid.uuid4().hex[:10]


def list_projects(include_archived: bool = False, search: str = "") -> list:
    with _LOCK:
        data = _load_unlocked()
        rows = list(data["projects"])
        if include_archived:
            rows += list(data.get("archived") or [])
        if search:
            kw = str(search).strip().lower()
            rows = [p for p in rows if kw in " ".join(
                str(p.get(k) or "") for k in ("name", "number", "mineral")).lower()]
        return [dict(p) for p in rows]


def find_by_number(number: str) -> dict | None:
    num = str(number or "").strip()
    with _LOCK:
        for p in _load_unlocked()["projects"]:
            if str(p.get("number") or "").strip() == num:
                return dict(p)
    return None


def create_project(fields: dict) -> dict:
    name = str(fields.get("name") or "").strip()
    number = str(fields.get("number") or "").strip()
    if not name or not number:
        raise ProjectError("矿名与编号必填")
    project = {k: copy.deepcopy(fields.get(k)) for k in _PROJECT_FIELDS}
    project.update({"name": name, "number": number,
                    "project_id": _next_project_id(),
                    "archived": False, "created": datetime.now().isoformat(timespec="seconds"),
                    "updated": datetime.now().isoformat(timespec="seconds")})
    with _LOCK:
        def fn(data):
            if any(str(p.get("number") or "").strip() == number
                   for p in data["projects"] + data.get("archived", [])):
                raise ProjectError(f"项目编号冲突：{number} 已存在（同名不同号允许，编号必须唯一）")
            data["projects"].append(project)
            if not data.get("active_project_id"):
                data["active_project_id"] = project["project_id"]
            return True
        _mutate(fn)
    return dict(project)


def get_project(project_id: str) -> dict | None:
    with _LOCK:
        data = _load_unlocked()
        for p in data["projects"] + data.get("archived", []):
            if p.get("project_id") == project_id:
                return dict(p)
    return None


def update_project(project_id: str, patch: dict) -> dict:
    with _LOCK:
        def fn(data):
            for p in data["projects"] + data.get("archived", []):
                if p.get("project_id") != project_id:
                    continue
                new_number = str(patch.get("number", p.get("number")) or "").strip()
                if patch.get("number") and any(
                        q.get("project_id") != project_id and
                        str(q.get("number") or "").strip() == new_number
                        for q in data["projects"] + data.get("archived", [])):
                    raise ProjectError(f"项目编号冲突：{new_number} 已存在")
                for k in _PROJECT_FIELDS:
                    if k in patch:
                        p[k] = copy.deepcopy(patch[k])
                p["number"] = new_number
                p["updated"] = datetime.now().isoformat(timespec="seconds")
                return True
            raise ProjectError(f"项目不存在：{project_id}")
        _mutate(fn)
    return get_project(project_id)


def copy_project(project_id: str, new_number: str, new_name: str | None = None) -> dict:
    """复制项目配置（边界/分区不复制，避免历史串用）。"""
    src = get_project(project_id)
    if not src:
        raise ProjectError(f"项目不存在：{project_id}")
    fields = {k: copy.deepcopy(src.get(k)) for k in _PROJECT_FIELDS}
    fields["number"] = str(new_number or "").strip()
    fields["name"] = new_name or f"{src.get('name')}（副本）"
    return create_project(fields)


def archive_project(project_id: str, restore: bool = False) -> dict:
    with _LOCK:
        def fn(data):
            src = "archived" if restore else "projects"
            dst = "projects" if restore else "archived"
            for i, p in enumerate(data[src]):
                if p.get("project_id") == project_id:
                    item = data[src].pop(i)
                    item["archived"] = not restore
                    data[dst].append(item)
                    if not restore and data.get("active_project_id") == project_id:
                        data["active_project_id"] = (
                            data["projects"][0]["project_id"] if data["projects"] else None)
                    return True
            raise ProjectError(f"项目不在{'归档' if restore else '活动'}列表中：{project_id}")
        _mutate(fn)
    return get_project(project_id)


def restore_project(project_id: str) -> dict:
    return archive_project(project_id, restore=True)


def delete_project(project_id: str) -> dict:
    """删除项目本身，但保留其边界/分区版本（历史任务仍可加载）。"""
    with _LOCK:
        def fn(data):
            for bucket in ("projects", "archived"):
                for i, p in enumerate(data[bucket]):
                    if p.get("project_id") == project_id:
                        item = data[bucket].pop(i)
                        item["deleted"] = True
                        data.setdefault("deleted", []).append(item)
                        if data.get("active_project_id") == project_id:
                            data["active_project_id"] = (
                                data["projects"][0]["project_id"] if data["projects"] else None)
                        return True
            raise ProjectError(f"项目不存在：{project_id}")
        _mutate(fn)
    return {"project_id": project_id, "deleted": True,
            "note": "边界/分区版本已保留，历史任务仍可引用"}


def project_impact(project_id: str) -> dict:
    """删除/归档前的列表影响：统计会受影响的对象（不修改数据）。"""
    with _LOCK:
        data = _load_unlocked()
    boundaries = [b for b in data["boundaries"] if b.get("project_id") == project_id]
    zones = [z for z in data["zones"] if z.get("project_id") == project_id]
    return {"project_id": project_id,
            "boundaries": len(boundaries), "zones": len(zones),
            "zone_versions": sum(1 for z in zones),
            "note": "归档保留全部版本；删除仅移除项目条目，边界/分区版本保留供历史引用"}


def switch_project(project_id: str) -> dict:
    p = get_project(project_id)
    if not p or p.get("archived"):
        raise ProjectError(f"项目不存在或已归档：{project_id}")
    with _LOCK:
        _mutate(lambda data: (data.update(active_project_id=project_id), True)[1])
    return p


def active_project_id() -> str | None:
    with _LOCK:
        return _load_unlocked().get("active_project_id")


def get_active_project() -> dict | None:
    pid = active_project_id()
    return get_project(pid) if pid else None


# ---------------- 永久边界 ----------------
def add_boundary(project_id: str, kind: str, geojson: dict,
                 name: str | None = None, buffer_m: float | None = None,
                 effective_date: str | None = None,
                 approximate: bool = False, crs: str | None = None) -> dict:
    if kind not in BOUNDARY_KINDS:
        raise ProjectError(f"边界类型须为 {BOUNDARY_KINDS} 之一：{kind}")
    if not get_project(project_id):
        raise ProjectError(f"项目不存在：{project_id}")
    if approximate:
        # 旧版只有外包框：存 bbox，不存完整几何，标记 approximate
        if not isinstance(geojson, dict) or not isinstance(geojson.get("bbox"), (list, tuple)):
            raise ProjectError("近似边界需提供 bbox")
        bbox = [float(v) for v in geojson["bbox"]]
        if len(bbox) != 4 or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            raise ProjectError("bbox 须为 [minLon, minLat, maxLon, maxLat]")
        rec = {"geojson": None, "bbox": bbox,
               "area_km2": geodesic_area_km2(_bbox_geojson(bbox))}
    else:
        gj = normalize_geojson(geojson, crs)
        rec = {"geojson": gj, "bbox": bbox_of(gj), "area_km2": geodesic_area_km2(gj)}
    item = {"boundary_id": "B" + uuid.uuid4().hex[:10], "project_id": project_id,
            "kind": kind, "name": name or _BOUNDARY_LABEL[kind],
            "version": 1, "effective_date": effective_date or date.today().isoformat(),
            "approximate": bool(approximate), "buffer_m": buffer_m,
            "crs": crs or "EPSG:4326", "created": datetime.now().isoformat(timespec="seconds"),
            **rec}
    with _LOCK:
        _mutate(lambda data: (data["boundaries"].append(item), True)[1])
    return dict(item)


def _bbox_geojson(bbox: list) -> dict:
    x1, y1, x2, y2 = bbox
    return {"type": "Polygon", "coordinates": [[
        [x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]]]}


def list_boundaries(project_id: str, kind: str | None = None) -> list:
    with _LOCK:
        rows = [dict(b) for b in _load_unlocked()["boundaries"]
                if b.get("project_id") == project_id]
    return [b for b in rows if kind is None or b.get("kind") == kind]


def get_boundary(boundary_id: str) -> dict | None:
    with _LOCK:
        for b in _load_unlocked()["boundaries"]:
            if b.get("boundary_id") == boundary_id:
                return dict(b)
    return None


def boundary_for_comparison(boundary_id: str, strict: bool = True) -> dict:
    """严格对比要求完整几何；旧版仅有外包框时提示补传（不猜测内部形状）。"""
    b = get_boundary(boundary_id)
    if not b:
        raise ProjectError(f"边界不存在：{boundary_id}")
    if b.get("approximate") and strict:
        raise ProjectError("该边界为旧版近似记录（仅外包框），严格对比需重新上传完整边界")
    return b


# ---------------- 分区（稳定区号 + 版本） ----------------
def add_zone(project_id: str, zone_type: str, geojson: dict,
             name: str | None = None, effective_date: str | None = None,
             approximate: bool = False, crs: str | None = None) -> dict:
    if zone_type not in ZONE_TYPES:
        raise ProjectError(f"分区类型须为 {ZONE_TYPES} 之一：{zone_type}")
    if not get_project(project_id):
        raise ProjectError(f"项目不存在：{project_id}")
    if approximate:
        bbox = [float(v) for v in (geojson.get("bbox") or [])]
        if len(bbox) != 4:
            raise ProjectError("近似分区需提供 bbox")
        rec = {"geojson": None, "bbox": bbox,
               "area_km2": geodesic_area_km2(_bbox_geojson(bbox))}
    else:
        gj = normalize_geojson(geojson, crs)
        rec = {"geojson": gj, "bbox": bbox_of(gj), "area_km2": geodesic_area_km2(gj)}
    item = {"zone_id": "Z" + uuid.uuid4().hex[:10], "project_id": project_id,
            "type": zone_type, "name": name or zone_type,
            "version": 1, "effective_date": effective_date or date.today().isoformat(),
            "approximate": bool(approximate), "active": True,
            "created": datetime.now().isoformat(timespec="seconds"), **rec}
    with _LOCK:
        _mutate(lambda data: (data["zones"].append(item), True)[1])
    return dict(item)


def update_zone_boundary(zone_id: str, geojson: dict,
                         effective_date: str | None = None,
                         crs: str | None = None) -> dict:
    """更新分区边界：追加新版本并把旧版 active 置 False（旧任务仍按版本可加载）。"""
    gj = normalize_geojson(geojson, crs)
    with _LOCK:
        def fn(data):
            rows = [z for z in data["zones"] if z.get("zone_id") == zone_id]
            if not rows:
                raise ProjectError(f"分区不存在：{zone_id}")
            latest = max(int(z.get("version") or 1) for z in rows)
            for z in rows:
                z["active"] = False
            item = {**copy.deepcopy(rows[0]), "version": latest + 1, "active": True,
                    "effective_date": effective_date or date.today().isoformat(),
                    "geojson": gj, "bbox": bbox_of(gj),
                    "area_km2": geodesic_area_km2(gj),
                    "created": datetime.now().isoformat(timespec="seconds")}
            data["zones"].append(item)
            return True
        _mutate(fn)
    return get_zone_version(zone_id)


def get_zone_version(zone_id: str, version: int | None = None) -> dict | None:
    """默认取最新版本；给定版本则取历史版本（旧任务按 version 加载）。"""
    with _LOCK:
        rows = [dict(z) for z in _load_unlocked()["zones"]
                if z.get("zone_id") == zone_id]
    if not rows:
        return None
    if version is None:
        rows.sort(key=lambda z: int(z.get("version") or 1))
        return rows[-1]
    for z in rows:
        if int(z.get("version") or 1) == int(version):
            return z
    return None


def list_zones(project_id: str, active_only: bool = True) -> list:
    with _LOCK:
        rows = [dict(z) for z in _load_unlocked()["zones"]
                if z.get("project_id") == project_id]
    if active_only:
        rows = [z for z in rows if z.get("active")]
    return rows


def list_zone_versions(zone_id: str) -> list:
    with _LOCK:
        rows = [dict(z) for z in _load_unlocked()["zones"]
                if z.get("zone_id") == zone_id]
    return sorted(rows, key=lambda z: int(z.get("version") or 1))


# ---------------- 项目首页聚合（M01-05） ----------------
def project_summary(project_id: str) -> dict:
    """聚合边界/分区/场景/任务统计；tasks/scenes 通过只读注入避免跨专家耦合。"""
    p = get_project(project_id)
    if not p:
        raise ProjectError(f"项目不存在：{project_id}")
    boundaries = list_boundaries(project_id)
    zones = list_zones(project_id)
    by_kind = {k: sum(1 for b in boundaries if b.get("kind") == k) for k in BOUNDARY_KINDS}
    by_type = {t: sum(1 for z in zones if z.get("type") == t) for t in ZONE_TYPES}
    approx = sum(1 for b in boundaries + zones if b.get("approximate"))
    # 场景/任务按 project_id 前缀过滤（task payload / scene name 标记项目）
    try:
        scenes = [s for s in config.load_scenes()
                  if (s.get("project_id") == project_id or
                      str(s.get("scene_id", "")).startswith(project_id + "_"))]
    except Exception:
        scenes = []
    out = {"project": p, "boundaries": len(boundaries), "boundary_by_kind": by_kind,
           "zones": len(zones), "zone_by_type": by_type,
           "approximate_count": approx, "scenes": len(scenes),
           "active": active_project_id() == project_id}
    try:
        from . import task_store
        tasks = [t for t in task_store.all_tasks()
                 if str((t.get("payload") or {}).get("project_id")) == project_id]
        out["tasks"] = len(tasks)
        out["tasks_by_status"] = {}
        for t in tasks:
            st = t.get("status") or "unknown"
            out["tasks_by_status"][st] = out["tasks_by_status"].get(st, 0) + 1
    except Exception:
        out["tasks"] = 0
        out["tasks_by_status"] = {}
    return out


def local_today(project_id: str) -> date:
    """按项目时区返回「本地今天」；zoneinfo 缺失时回退系统日期。"""
    p = get_project(project_id) or {}
    tz = str(p.get("timezone") or "Asia/Shanghai")
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz)).date()
    except Exception:
        return date.today()
