"""M06 分区统计与导出（矿山业务 V1.5）

职责：
- M06-01 按项目/分区/期间/指数/公式批量统计 min/max/mean/median/std/P2/P25/P75/P98
  与分级面积占比；支持区号/区名/地类筛选；空区保留记录并给出原因。
- M06-02 几何面积/栅格面积/有效·无效面积/共同有效面积/有效率，支持 m²/hm²/km²。
  面积一律走 rasterio transform（投影米制）或 pyproj.Geod 测地面积（地理经纬度），
  **严禁把经纬度差直接当米**。验收：100 个 10m 像元 = 1 hm²；孔洞不计；分级合计=有效面积。
- M06-03 独立统计 + 互斥汇总；重叠/越界/空区/重复编号诊断；总面积按并集去重。
- M06-04 导出 XLSX/CSV/Shapefile/GeoPackage，保留分区主键/单位/期间/有效像元/质量/批次，
  中文长字段与 SHP 短字段映射，四种格式读回一致。

本模块只依赖 numpy / rasterio / shapely / pyproj / geopandas(pyogrio) / 标准库；
不导入 backend.app，便于独立测试与复用。
"""
from __future__ import annotations

import csv
import hashlib
import math
import os
import zipfile
from xml.sax.saxutils import escape as _xml_escape

import numpy as np
from pyproj import CRS, Geod, Transformer
from rasterio import features as rfeatures
from shapely.geometry import box as _shapely_box
from shapely.ops import unary_union

# 面积单位换算系数（1 m² -> 目标单位）
AREA_UNITS = {"m2": 1.0, "hm2": 1e-4, "km2": 1e-6}
STAT_KEYS = ["min", "max", "mean", "median", "std", "p2", "p25", "p75", "p98"]

# 中文长字段 -> SHP 短字段（SHP dbf 字段名 <= 10 字符，且需 ASCII）
FIELD_MAP = {
    "project": "PROJECT", "zone_id": "ZONE_ID", "zone_name": "ZONE_NAME",
    "land_type": "LAND_TYPE", "period": "PERIOD", "index": "IDX",
    "formula": "FORMULA", "unit": "UNIT", "batch": "BATCH",
    "valid_pixels": "VALID_PX", "total_pixels": "TOTAL_PX",
    "invalid_pixels": "INVALID_PX", "valid_area": "VALID_AREA",
    "invalid_area": "INVALID_A", "geometric_area": "GEOM_AREA",
    "raster_area": "RAST_AREA", "common_valid_area": "COMMON_A",
    "valid_rate_pct": "VALID_RT", "quality": "QUALITY",
    "grade_sum_area": "GRADE_AREA", "empty_reason": "EMPTY_RSN",
    "min": "STAT_MIN", "max": "STAT_MAX", "mean": "STAT_MEAN",
    "median": "STAT_MED", "std": "STAT_STD", "p2": "STAT_P2",
    "p25": "STAT_P25", "p75": "STAT_P75", "p98": "STAT_P98",
    "grade_levels": "GRADE_LV",
}


def convert_area(m2: float, unit: str = "m2") -> float:
    """m² -> 指定单位的数值。"""
    if unit not in AREA_UNITS:
        raise ValueError(f"未知面积单位 {unit}，可选 {list(AREA_UNITS)}")
    return float(m2) * AREA_UNITS[unit]


def _crs_obj(crs):
    if crs is None:
        return None
    try:
        return crs if isinstance(crs, CRS) else CRS.from_user_input(crs)
    except Exception:
        return None


def _transform_corners(t) -> list[tuple[float, float]]:
    """单元格 (0,0) 的四个角（用 rasterio transform 映射，含旋转项 b/d）。返回 (x, y)。"""
    return [tuple(t @ (c, r)) for c, r in ((0, 0), (1, 0), (1, 1), (0, 1))]


def pixel_area_m2(profile: dict) -> float:
    """单个像元的实地面积（m²）。

    投影坐标（米）用 rasterio transform 的 |a*e|；非米投影按线性单位换算到米；
    地理坐标（经纬度）用 pyproj.Geod 椭球测地面积——绝不把度差当作米。
    """
    t = profile["transform"]
    crs = _crs_obj(profile.get("crs"))
    if crs is not None and crs.is_geographic:
        corners = _transform_corners(t)
        if crs.to_epsg() == 4326:
            ll = corners
        else:
            tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
            ll = [tr.transform(x, y) for x, y in corners]
        geod = Geod(ellps="WGS84")
        area_m2, _ = geod.polygon_area_perimeter(
            [p[0] for p in ll], [p[1] for p in ll])
        return abs(float(area_m2))
    a = abs(float(t.a))
    e = abs(float(t.e))
    factor = 1.0
    if crs is not None and crs.is_projected:
        try:
            factor = float(crs.axis_info[0].unit_conversion_factor)
        except (IndexError, TypeError, ValueError):
            factor = 1.0
    return a * e * factor * factor


def geometry_area_m2(geom, crs=None) -> float:
    """shapely 几何的实地面积（m²）；地理坐标走测地面积，孔洞自动扣减。"""
    if geom is None or getattr(geom, "is_empty", True):
        return 0.0
    crs = _crs_obj(crs)
    if crs is not None and crs.is_geographic:
        geod = Geod(ellps="WGS84")

        def ring_area_signed(ring):
            xs = [p[0] for p in ring.coords]
            ys = [p[1] for p in ring.coords]
            a, _ = geod.polygon_area_perimeter(xs, ys)
            return float(a)

        total = 0.0
        polys = list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]
        for poly in polys:
            if poly.geom_type != "Polygon":
                continue
            ring = poly.exterior
            if crs.to_epsg() != 4326:
                tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
                xy = [tr.transform(x, y) for x, y in ring.coords]
                xs, ys = [p[0] for p in xy], [p[1] for p in xy]
                a, _ = geod.polygon_area_perimeter(xs, ys)
                total += abs(float(a))
            else:
                total += abs(ring_area_signed(ring))
            for hole in poly.interiors:
                if crs.to_epsg() != 4326:
                    tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
                    xy = [tr.transform(x, y) for x, y in hole.coords]
                    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
                    a, _ = geod.polygon_area_perimeter(xs, ys)
                    total -= abs(float(a))
                else:
                    total -= abs(ring_area_signed(hole))
        return max(total, 0.0)
    factor = 1.0
    if crs is not None and crs.is_projected:
        try:
            factor = float(crs.axis_info[0].unit_conversion_factor)
        except (IndexError, TypeError, ValueError):
            factor = 1.0
    return float(geom.area) * factor * factor


def raster_extent(profile: dict):
    """栅格外包矩形 (minx, miny, maxx, maxy)。"""
    t = profile["transform"]
    h = int(profile["height"])
    w = int(profile["width"])
    xs = [t @ (0, 0), t @ (w, 0), t @ (w, h), t @ (0, h)]
    return (min(p[0] for p in xs), min(p[1] for p in xs),
            max(p[0] for p in xs), max(p[1] for p in xs))


def zone_geometry(zone: dict):
    """从分区定义取 shapely 几何：优先 geometry，其次 bbox=(x1,y1,x2,y2)。"""
    g = zone.get("geometry")
    if g is not None and not getattr(g, "is_empty", True):
        return g
    if zone.get("bbox"):
        x1, y1, x2, y2 = zone["bbox"]
        return _shapely_box(x1, y1, x2, y2)
    return None


def projected_zone(zone: dict, profile: dict) -> dict:
    """D02：把分区几何统一投影到成果栅格 CRS，返回带投影几何的分区副本。

    坐标统一是分区统计/图斑/导出的共同前置。规则：
    - 分区声明 crs 且与成果 CRS 不同 → 投影（失败抛 ValueError，绝不静默为 0）；
    - 未声明 crs → 视为已在成果坐标系（历史行为零回归），在副本上标注
      ``crs_inferred``，便于诊断「缺坐标系却被当作正常零结果」；
    - 同坐标系（含 EPSG:4326 成果网格）→ 原样复制，孔洞/多部件保持。
    """
    out = dict(zone)
    g = zone_geometry(zone)
    if g is None or getattr(g, "is_empty", True):
        return out
    raster_crs = _crs_obj(profile.get("crs"))
    crs_text = zone.get("crs") or zone.get("geometry_crs")
    src_crs = _crs_obj(crs_text)
    if crs_text and src_crs is None:
        # 显式写了 crs 却无法识别：不得静默当同坐标系（否则投影失败被显示为正常零结果）
        raise ValueError(
            f"分区 {zone.get('zone_id', '')} 声明的坐标系 {crs_text!r} 无法识别，"
            "请改用 EPSG:4326 / EPSG:326XX 等标准写法")
    if src_crs is None:
        out["crs_inferred"] = (raster_crs.to_string() if raster_crs else None)
        out["geometry"] = g
        return out
    if raster_crs is None or src_crs.equals(raster_crs):
        out["crs_inferred"] = None
        out["geometry"] = g
        return out
    try:
        from shapely.ops import transform as _shapely_transform
        tr = Transformer.from_crs(src_crs, raster_crs, always_xy=True)
        g2 = _shapely_transform(lambda x, y, z=None: tr.transform(x, y), g)
        if g2 is None or getattr(g2, "is_empty", True):
            raise ValueError("投影后几何为空")
        out["geometry"] = g2
        out["crs_inferred"] = None
        out["_projected_from"] = src_crs.to_string()
        # 幂等：投影后改标成果 CRS，避免下游 rasterize_zone/诊断再次投影回源坐标系
        out["crs"] = raster_crs.to_string()
        return out
    except Exception as e:
        raise ValueError(
            f"分区 {zone.get('zone_id', '')} 坐标系 {src_crs.to_string()} "
            f"投影到成果坐标系 {raster_crs.to_string()} 失败：{e}；"
            "请核对分区 crs 与成果 crs，勿按零结果判读") from e


def _projected_zones(zones: list, profile: dict) -> list:
    return [projected_zone(z, profile) for z in (zones or [])]


def rasterize_zone(zone: dict, profile: dict, all_touched: bool = False) -> np.ndarray:
    """把单个分区烧录成布尔掩膜（True=区内像元）。孔洞保持 False。"""
    shape = (int(profile["height"]), int(profile["width"]))
    zone = projected_zone(zone, profile)   # D02：坐标统一（失败显式抛错）
    g = zone_geometry(zone)
    if g is None:
        return np.zeros(shape, bool)
    geoms = list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
    geoms = [x for x in geoms if x.geom_type == "Polygon" and not x.is_empty]
    if not geoms:
        return np.zeros(shape, bool)
    burned = rfeatures.rasterize(
        ((x, 1) for x in geoms), out_shape=shape, transform=profile["transform"],
        fill=0, dtype=np.uint8, all_touched=all_touched)
    return burned.astype(bool)


def filter_zones(zones: list[dict], *, zone_id=None, zone_name=None,
                 land_type=None) -> tuple[list[dict], list[dict]]:
    """按区号/区名/地类筛选。返回 (命中, 被过滤)。三者均 None 时全部命中。"""
    hit, dropped = [], []
    for z in zones:
        ok = True
        if zone_id is not None and str(z.get("zone_id")) != str(zone_id):
            ok = False
        if zone_name is not None and zone_name not in str(z.get("zone_name", "")):
            ok = False
        if land_type is not None and z.get("land_type") != land_type:
            ok = False
        (hit if ok else dropped).append(z)
    return hit, dropped


def array_stats(values: np.ndarray) -> dict:
    """有限值统计量；空数组各键返回 None。std 用总体标准差 ddof=0。"""
    out = {k: None for k in STAT_KEYS}
    out["count"] = 0
    v = np.asarray(values, float).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return out
    p2, p25, p75, p98 = np.percentile(v, [2, 25, 75, 98])
    out.update({
        "min": round(float(v.min()), 6), "max": round(float(v.max()), 6),
        "mean": round(float(v.mean()), 6), "median": round(float(np.median(v)), 6),
        "std": round(float(v.std(ddof=0)), 6),
        "p2": round(float(p2), 6), "p25": round(float(p25), 6),
        "p75": round(float(p75), 6), "p98": round(float(p98), 6),
        "count": int(v.size),
    })
    return out


def grade_areas(values: np.ndarray, breaks: list[float] | None) -> list[dict]:
    """分级面积占比。breaks=None 时不分级返回空列表；分级面积合计==有效面积。"""
    if not breaks:
        return []
    v = np.asarray(values, float).ravel()
    v = v[np.isfinite(v)]
    if v.size == 0:
        return []
    idx = np.digitize(v, [float(b) for b in breaks])
    rows = []
    for i in range(len(breaks) + 1):
        n = int((idx == i).sum())
        rows.append({"level": i, "pixels": n, "pct": round(n / v.size * 100, 4)})
    return rows


def diagnose_zones(zones: list[dict], profile: dict, unit: str = "m2",
                   *, nodata_mask: np.ndarray | None = None) -> dict:
    """M06-03 诊断：重复编号/空几何/越界/两两重叠面积；并按几何并集去重重算总面积。

    越界判据：分区几何完全不与栅格外包矩形相交。
    空区判据：几何为空，或区内没有任何有效像元（若给出 nodata_mask）。
    """
    extent = raster_extent(profile)
    raster_box = _shapely_box(*extent)
    zones = _projected_zones(zones, profile)  # D02：诊断与统计同坐标系
    seen: dict[str, int] = {}
    duplicates: list[str] = []
    empty: list[str] = []
    out_of_bounds: list[str] = []
    for z in zones:
        zid = str(z.get("zone_id", ""))
        seen[zid] = seen.get(zid, 0) + 1
        if seen[zid] == 2:
            duplicates.append(zid)
        g = zone_geometry(z)
        if g is None or g.is_empty:
            empty.append(zid)
            continue
        if not g.intersects(raster_box):
            out_of_bounds.append(zid)
        if nodata_mask is not None and not rasterize_zone(z, profile).any():
            empty.append(zid)

    geoms = [zone_geometry(z) for z in zones]
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    overlaps = []
    for i in range(len(geoms)):
        for j in range(i + 1, len(geoms)):
            inter = geoms[i].intersection(geoms[j])
            if not inter.is_empty and inter.area > 0:
                overlaps.append({
                    "a": str(zones[i].get("zone_id", "")),
                    "b": str(zones[j].get("zone_id", "")),
                    "overlap_area": round(convert_area(
                        geometry_area_m2(inter, profile.get("crs")), unit), 6),
                })
    union_geom = unary_union(geoms) if geoms else None
    union_m2 = geometry_area_m2(union_geom, profile.get("crs")) if union_geom else 0.0
    sum_m2 = sum(geometry_area_m2(g, profile.get("crs")) for g in geoms)
    return {
        "duplicate_ids": duplicates,
        "empty_zones": empty,
        "out_of_bounds": out_of_bounds,
        "overlaps": overlaps,
        "sum_area": round(convert_area(sum_m2, unit), 6),
        "union_area": round(convert_area(union_m2, unit), 6),
        "deducted_overlap_area": round(convert_area(sum_m2 - union_m2, unit), 6),
        "unit": unit,
    }


def zonal_stats(arrays: dict[tuple, np.ndarray] | np.ndarray, profile: dict,
                zones: list[dict], *, breaks: list[float] | None = None,
                unit: str = "m2", project: str = "", batch: str = "",
                stats_meta: dict | None = None, common_valid: np.ndarray | None = None,
                all_touched: bool = False) -> dict:
    """M06-01/02 分区统计主入口。

    arrays: 2D ndarray（单期单指数）或 {(period, index): 2D ndarray}。
    stats_meta: {(period, index): {"formula","quality",...}}，可选。
    common_valid: 跨期共同有效掩膜（True=各期均有效）；给出时统计共同有效面积。

    返回 {"records": [...], "diagnostics": {...}, "unit": unit}。
    每个 (分区, 期间, 指数) 一条记录；无有效像元的分区保留记录并写明 empty_reason。
    """
    if isinstance(arrays, np.ndarray):
        arrays = {("single", "single"): arrays}
        stats_meta = stats_meta or {("single", "single"): {}}
    px_m2 = pixel_area_m2(profile)
    meta = stats_meta or {}
    records: list[dict] = []
    zones = _projected_zones(zones, profile)  # D02：统计口径统一到成果 CRS
    for (period, index), arr in arrays.items():
        arr = np.asarray(arr, float)
        if arr.shape != (int(profile["height"]), int(profile["width"])):
            raise ValueError(f"数组形状 {arr.shape} 与 profile 不一致")
        finite = np.isfinite(arr)
        m = meta.get((period, index), {}) or {}
        formula = m.get("formula", "")
        quality = m.get("quality", "ok")
        for z in zones:
            zmask = rasterize_zone(z, profile, all_touched=all_touched)
            in_zone = int(zmask.sum())
            valid = zmask & finite
            n_valid = int(valid.sum())
            n_invalid = in_zone - n_valid
            g = zone_geometry(z)
            geom_m2 = geometry_area_m2(g, profile.get("crs"))
            rast_m2 = in_zone * px_m2
            valid_m2 = n_valid * px_m2
            invalid_m2 = n_invalid * px_m2
            common_m2 = None
            if common_valid is not None:
                common_m2 = int((zmask & np.asarray(common_valid, bool) & finite).sum()) * px_m2
            vals = arr[valid]
            st = array_stats(vals)
            grades = grade_areas(vals, breaks)
            grade_px = sum(x["pixels"] for x in grades)
            rec = {
                "project": project, "zone_id": str(z.get("zone_id", "")),
                "zone_name": z.get("zone_name", ""),
                "land_type": z.get("land_type", ""),
                "period": str(period), "index": str(index),
                "formula": formula, "unit": unit, "batch": batch,
                "valid_pixels": n_valid, "total_pixels": in_zone,
                "invalid_pixels": n_invalid,
                "geometric_area": round(convert_area(geom_m2, unit), 6),
                "raster_area": round(convert_area(rast_m2, unit), 6),
                "valid_area": round(convert_area(valid_m2, unit), 6),
                "invalid_area": round(convert_area(invalid_m2, unit), 6),
                "common_valid_area": (round(convert_area(common_m2, unit), 6)
                                      if common_m2 is not None else None),
                "valid_rate_pct": round(n_valid / in_zone * 100, 4) if in_zone else 0.0,
                "quality": quality,
                "grade_sum_area": round(convert_area(grade_px * px_m2, unit), 6),
                "grade_levels": "|".join(str(x["level"]) for x in grades),
                "empty_reason": None,
            }
            rec.update(st)
            if n_valid == 0:
                rec["empty_reason"] = (
                    "分区几何为空" if g is None or g.is_empty else
                    "分区范围内无有效像元（云掩膜/NoData/越出栅格）")
                rec["grade_levels"] = ""
            records.append(rec)

    nodata_mask = None
    if arrays:
        first = next(iter(arrays.values()))
        nodata_mask = ~np.isfinite(np.asarray(first, float))
    diag = diagnose_zones(zones, profile, unit, nodata_mask=nodata_mask)
    return {"records": records, "diagnostics": diag, "unit": unit}


def summarize_zones(report: dict, *, mode: str = "exclusive") -> dict:
    """M06-03 汇总：独立统计(independent，直接累加) 或 互斥汇总(exclusive，并集去重)。

    相对变化在基期为零时返回 None（不输出无穷/假百分比）；覆盖率变化用百分点。
    """
    if mode not in ("exclusive", "independent"):
        raise ValueError("mode 只能是 exclusive 或 independent")
    diag = report["diagnostics"]
    unit = report["unit"]
    area_key = "union_area" if mode == "exclusive" else "sum_area"
    total = diag[area_key]
    valid_area = round(sum(r["valid_area"] for r in report["records"]
                           if r.get("valid_area") is not None), 6)
    coverages = [r["valid_rate_pct"] for r in report["records"] if r.get("valid_pixels", 0) or r["valid_rate_pct"]]
    summary = {
        "mode": mode, "unit": unit, "total_area": total,
        "valid_area_sum": valid_area,
        "avg_valid_rate_pct": round(float(np.mean(coverages)), 4) if coverages else None,
        "n_zones": len({r["zone_id"] for r in report["records"]}),
        "n_records": len(report["records"]),
        "overlap_pairs": len(diag["overlaps"]),
    }
    return summary


def relative_change(base: float | None, cur: float | None) -> float | None:
    """相对变化率(%)；基期为零/缺失时返回 None（覆盖率变化请改用百分点差值）。"""
    if base is None or cur is None or abs(float(base)) < 1e-12:
        return None
    return round((float(cur) - float(base)) / float(base) * 100, 4)


def coverage_delta_pct_points(base: float | None, cur: float | None) -> float | None:
    """覆盖率变化用百分点（不是相对百分比）。入参是百分数如 30.0 与 35.0 -> 5.0。"""
    if base is None or cur is None:
        return None
    return round(float(cur) - float(base), 4)


# ---------------- M06-04 导出 ----------------

def flatten_records(report: dict) -> tuple[list[str], list[list]]:
    """把统计记录摊平成表格（表头 + 行），供四种格式共用，保证读回一致。"""
    header = ["project", "zone_id", "zone_name", "land_type", "period", "index",
              "formula", "unit", "batch", "valid_pixels", "total_pixels",
              "invalid_pixels", "valid_area", "invalid_area", "geometric_area",
              "raster_area", "common_valid_area", "valid_rate_pct", "quality",
              "grade_sum_area", "grade_levels", *(["min", "max", "mean", "median",
                                                    "std", "p2", "p25", "p75", "p98"]),
              "empty_reason"]
    rows = [[r.get(k) for k in header] for r in report["records"]]
    return header, rows


def _col_letter(n: int) -> str:
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def write_xlsx(path: str, header: list[str], rows: list[list],
               sheet: str = "分区统计") -> str:
    """纯标准库写最小 XLSX（inlineStr + 数值单元格），无需 openpyxl。"""
    def cell(ref, val):
        if val is None:
            return ""
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return f'<c r="{ref}"><v>{val}</v></c>'
        text = _xml_escape(str(val))
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'

    all_rows = [header] + rows
    sheet_rows = []
    for ri, row in enumerate(all_rows, 1):
        cells = "".join(cell(f"{_col_letter(ci)}{ri}", v) for ci, v in enumerate(row, 1))
        sheet_rows.append(f'<row r="{ri}">{cells}</row>')
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{_xml_escape(sheet[:31])}" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>'),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>' + "".join(sheet_rows) + '</sheetData></worksheet>'),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in parts.items():
            zf.writestr(name, content)
    return path


def read_xlsx(path: str) -> tuple[list[str], list[list]]:
    """读回上面写出的 XLSX；返回 (表头, 数据行)。用于四格式一致性核验。"""
    import xml.etree.ElementTree as ET
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
    out = []
    for row in root.iter(ns + "row"):
        vals = []
        for c in row.findall(ns + "c"):
            t = c.get("t")
            if t == "inlineStr":
                node = c.find(ns + "is/" + ns + "t")
                vals.append(node.text if node is not None and node.text is not None else "")
            else:
                v = c.find(ns + "v")
                if v is None or v.text is None:
                    vals.append(None)
                else:
                    raw = v.text
                    vals.append(float(raw) if ("." in raw or "e" in raw.lower()) else int(raw))
        out.append(vals)
    if not out:
        return [], []
    return [str(x) for x in out[0]], out[1:]


def write_csv(path: str, header: list[str], rows: list[list]) -> str:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows([["" if v is None else v for v in r] for r in rows])
    return path


def read_csv(path: str) -> tuple[list[str], list[list]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = list(csv.reader(f))
    if not rd:
        return [], []
    return rd[0], rd[1:]


def _records_to_gdf(report: dict, zones: list[dict], profile: dict):
    import geopandas as gpd
    header, rows = flatten_records(report)
    by_id = {str(z.get("zone_id", "")): zone_geometry(projected_zone(z, profile))
             for z in zones}
    geoms = [by_id.get(str(r[header.index("zone_id")])) for r in rows]
    short = [FIELD_MAP.get(h, h[:10]) for h in header]
    # 短字段名去重（避免截断后撞名）
    seen = {}
    uniq = []
    for s in short:
        seen[s] = seen.get(s, 0) + 1
        uniq.append(s if seen[s] == 1 else f"{s[:8]}_{seen[s]}")
    data = {name: [r[i] for r in rows] for i, name in enumerate(uniq)}
    return gpd.GeoDataFrame(data, geometry=geoms, crs=profile.get("crs"))


def write_vector(path: str, report: dict, zones: list[dict], profile: dict,
                 *, driver: str | None = None) -> str:
    """写 SHP / GPKG。driver 缺省按扩展名推断；保留 CRS。"""
    gdf = _records_to_gdf(report, zones, profile)
    drv = driver or ("GPKG" if path.lower().endswith(".gpkg") else "ESRI Shapefile")
    gdf.to_file(path, driver=drv)
    return path


def read_vector(path: str) -> list[dict]:
    """读回 SHP/GPKG 的属性表（不依赖 fiona，走 geopandas+pyogrio）。"""
    import geopandas as gpd
    gdf = gpd.read_file(path)
    return gdf.drop(columns=[gdf.geometry.name], errors="ignore").to_dict("records")


def export_zone_report(report: dict, zones: list[dict], profile: dict,
                       out_dir: str, basename: str = "zone_stats",
                       formats: tuple[str, ...] = ("xlsx", "csv", "shp", "gpkg")) -> dict:
    """M06-04 一键导出四种格式；返回 {格式: 路径}。"""
    os.makedirs(out_dir, exist_ok=True)
    header, rows = flatten_records(report)
    paths = {}
    if "xlsx" in formats:
        paths["xlsx"] = write_xlsx(os.path.join(out_dir, basename + ".xlsx"), header, rows)
    if "csv" in formats:
        paths["csv"] = write_csv(os.path.join(out_dir, basename + ".csv"), header, rows)
    if "shp" in formats:
        paths["shp"] = write_vector(os.path.join(out_dir, basename + ".shp"),
                                    report, zones, profile, driver="ESRI Shapefile")
    if "gpkg" in formats:
        paths["gpkg"] = write_vector(os.path.join(out_dir, basename + ".gpkg"),
                                     report, zones, profile, driver="GPKG")
    return paths


def stable_id(*parts) -> str:
    """稳定编号：对组成要素做 SHA1 截短，跨进程/跨语言稳定。"""
    raw = "|".join(str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
