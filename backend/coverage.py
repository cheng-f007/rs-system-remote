"""检索结果空间覆盖度计算（/api/search 与定时任务共用）

优先用影像 footprint 多边形与边界矩形求交（shapely，精确到不规则景边缘）；
无 footprint 时退化为矩形近似。面积均在经纬度平面近似，AOI 尺寸远小于
景范围时纬度变形对比值影响可忽略。
"""

from __future__ import annotations

try:
    from shapely.geometry import shape as _shape, box as _box
    from shapely.ops import unary_union as _uunion  # noqa: F401  仅探测可用性
    _HAS_SHAPELY = True
except ImportError:                     # pragma: no cover - shapely 缺失时降级
    _HAS_SHAPELY = False


def _footprint_geom(footprint) -> object | None:
    """footprint -> shapely geometry；支持 GeoJSON geometry / ring 坐标"""
    if not _HAS_SHAPELY or not footprint:
        return None
    try:
        if isinstance(footprint, dict) and footprint.get("type"):
            return _shape(footprint)
        if isinstance(footprint, (list, tuple)):     # [[lon, lat], ...] 外环
            ring = [c for c in footprint if isinstance(c, (list, tuple))
                    and len(c) >= 2]
            if len(ring) >= 3:
                from shapely.geometry import Polygon
                return Polygon(ring)
    except Exception:
        return None
    return None


def coverage_pct(bounds: dict | None, bbox: list | tuple,
                 footprint=None) -> float | None:
    """影像对边界 bbox 的覆盖度（%）

    - 有 footprint 多边形：footprint ∩ bbox 面积 / bbox 面积
    - 否则按 bounds 矩形近似
    - 两者都没有：返回 None（不参与过滤，前端显示「未知」）
    """
    try:
        if not bbox or len(bbox) != 4:
            return None
        x1, y1, x2, y2 = [float(v) for v in bbox]
        if x2 <= x1 or y2 <= y1:
            return None
        area_aoi = (x2 - x1) * (y2 - y1)
        fp = _footprint_geom(footprint)
        if fp is not None:
            inter = fp.intersection(_box(x1, y1, x2, y2))
            if inter.is_empty:
                return 0.0
            return round(inter.area / area_aoi * 100, 1)
        if not bounds:
            return None
        bx1 = max(x1, float(bounds["west"]))
        by1 = max(y1, float(bounds["south"]))
        bx2 = min(x2, float(bounds["east"]))
        by2 = min(y2, float(bounds["north"]))
        if bx2 <= bx1 or by2 <= by1:
            return 0.0
        return round((bx2 - bx1) * (by2 - by1) / area_aoi * 100, 1)
    except Exception:
        return None


def filter_by_coverage(items: list, bbox: list | tuple,
                       min_coverage: float) -> tuple[list, int]:
    """按最低覆盖度过滤检索结果，返回 (保留列表, 剔除条数)

    coverage 为 None（影像无范围信息）时不剔除，由前端显示「未知」。
    """
    kept, removed = [], 0
    for it in items:
        cov = coverage_pct(it.get("bounds"), bbox, it.get("footprint"))
        it["coverage"] = cov
        if cov is None or cov + 1e-6 >= float(min_coverage):
            kept.append(it)
        else:
            removed += 1
    return kept, removed


# ======================= V1.3 / M03 扩展 =======================
# 几何输入一律 WGS84 经纬度；面积用等积投影或测地算法，孔洞/多面按真实几何计算。


def _geom(geojson):
    """GeoJSON dict / 坐标环 -> shapely 几何（含孔洞）；失败返回 None。"""
    if not _HAS_SHAPELY or not geojson:
        return None
    try:
        if isinstance(geojson, dict) and geojson.get("type"):
            return _shape(geojson)
        if isinstance(geojson, (list, tuple)):
            ring = [c for c in geojson if isinstance(c, (list, tuple)) and len(c) >= 2]
            if len(ring) >= 3:
                from shapely.geometry import Polygon
                return Polygon(ring)
    except Exception:
        return None
    return None


def geodesic_area_km2(geojson) -> float | None:
    """WGS84 几何的真实面积（km²，测地算法，正确处理多面与孔洞）。

    传给 pyproj.Geod 的坐标必须是经纬度（EPSG:4326）；不在经纬度平面算面积。
    """
    g = _geom(geojson)
    if g is None or g.is_empty:
        return None
    try:
        from shapely.geometry import Polygon, MultiPolygon, LineString
        from pyproj import Geod
        geod = Geod(ellps="WGS84")
        # 显式「外环面积 − 各孔洞面积」，与 indices.geom._area_km2 口径一致，
        # 不依赖环绕向（GeoJSON 中外环与孔洞常同向，直接算会把孔洞加上）。
        def _ring(ring):
            return abs(float(geod.geometry_area_perimeter(LineString(ring.coords))[0]))
        polys = g.geoms if isinstance(g, MultiPolygon) else [g]
        total = 0.0
        for p in polys:
            if isinstance(p, Polygon):
                total += _ring(p.exterior) - sum(_ring(r) for r in p.interiors)
        return round(total / 1e6, 4)
    except Exception:
        return None


def coverage_in_boundary(footprint, boundary_geojson) -> dict:
    """影像足迹对「真实矿界多边形」的覆盖统计（%）——考虑孔洞与多面。

    返回 {coverage_pct, boundary_area_km2, intersect_area_km2}；
    足迹或边界无效时对应值为 None（显示「未知」，不填 0）。
    """
    fp, aoi = _geom(footprint), _geom(boundary_geojson)
    if fp is None or aoi is None or aoi.is_empty:
        return {"coverage_pct": None, "boundary_area_km2": None,
                "intersect_area_km2": None}
    try:
        from shapely.geometry import mapping
        aoi_km2 = geodesic_area_km2(mapping(aoi)) or 0.0
        if aoi_km2 <= 0:
            return {"coverage_pct": None, "boundary_area_km2": 0.0,
                    "intersect_area_km2": 0.0}
        inter = fp.intersection(aoi)
        inter_km2 = geodesic_area_km2(mapping(inter)) if not inter.is_empty else 0.0
        return {"coverage_pct": round((inter_km2 or 0.0) / aoi_km2 * 100, 2),
                "boundary_area_km2": round(aoi_km2, 4),
                "intersect_area_km2": round(inter_km2 or 0.0, 4)}
    except Exception:
        return {"coverage_pct": None, "boundary_area_km2": None,
                "intersect_area_km2": None}


def mosaic_scenes(scenes: list, grid: dict, allow_cross_date: bool = False,
                  overlap_policy: str = "best_quality") -> dict:
    """多景统一网格拼接（不重复面积 / 空洞 NoData / 来源索引 / 报告）。

    scenes: [{product_id, date, path, quality (score 0-100), footprint}]
    grid:   {transform, width, height, crs, nodata}（来自首景或模板）
    overlap_policy: best_quality（同日高质量优先）/ latest
    跨日期合成须 allow_cross_date=True，否则拒绝并记录原因。
    返回 {out_array, source_index, report}；out_array 为 numpy 数组，
    report 含时间跨度、各景贡献、重叠像元数、空洞像元数。
    """
    import numpy as np
    if not scenes:
        return {"out_array": None, "source_index": [],
                "report": {"reason": "无输入景"}}
    dates = sorted(str(s.get("date")) for s in scenes if s.get("date"))
    if len(set(dates)) > 1 and not allow_cross_date:
        return {"out_array": None, "source_index": [],
                "report": {"reason": "跨日期合成需模板显式允许（allow_cross_date）",
                           "dates": dates}}
    width, height = int(grid["width"]), int(grid["height"])
    nodata = grid.get("nodata", -9999)
    out = np.full((height, width), nodata, dtype="float32")
    # 质量优先：按 (日期, quality) 排序，低质量先写，高质量覆盖重叠区
    def rank(s):
        q = float(s.get("quality") or 0)
        if overlap_policy == "latest":
            return (str(s.get("date") or ""), q)
        return (q, str(s.get("date") or ""))
    ordered = sorted(scenes, key=rank)
    source_index = []
    contrib = {}
    for s in ordered:
        try:
            import rasterio
            from rasterio.warp import reproject, Resampling
            with rasterio.open(s["path"]) as src:
                arr = src.read(1)
                if (src.height, src.width) != (height, width) or src.crs != grid.get("crs"):
                    tmp = np.full((height, width), nodata, dtype="float32")
                    reproject(rasterio.band(src, 1), tmp,
                              dst_transform=grid["transform"], dst_crs=grid["crs"],
                              src_transform=src.transform, src_crs=src.crs,
                              resampling=Resampling.nearest,
                              src_nodata=src.nodata if src.nodata is not None else nodata,
                              dst_nodata=nodata)
                    arr = tmp
                valid = arr != nodata
                newly = int((valid & (out == nodata)).sum())
                overlap = int((valid & (out != nodata)).sum())
            out[valid] = arr[valid]
            pid = s.get("product_id") or s.get("id") or s.get("path")
            contrib[pid] = contrib.get(pid, 0) + newly
            source_index.append({"product_id": pid, "date": s.get("date"),
                                 "path": s["path"], "new_pixels": newly,
                                 "overlap_pixels": overlap, "quality": s.get("quality")})
        except Exception as e:
            source_index.append({"product_id": s.get("product_id"), "path": s.get("path"),
                                 "error": f"{type(e).__name__}: {e}"})
    holes = int((out == nodata).sum())
    report = {"date_span": [dates[0], dates[-1]] if dates else None,
              "scene_count": len(scenes), "nodata_pixels": holes,
              "contributions": contrib,
              "overlap_policy": overlap_policy, "cross_date": len(set(dates)) > 1}
    return {"out_array": out, "source_index": source_index, "report": report}


def recompute_zone_quality(raster_path: str, geojson: dict,
                           kind: str = "scl") -> dict:
    """下载后按分区复算有效率/云影/波段完整性（复用选景的质量统计口径）。"""
    import os
    from .selection import mine_boundary_quality
    q = mine_boundary_quality(raster_path, geojson, kind=kind)
    band_ok = os.path.exists(raster_path)
    return {"effective_pct": q.get("effective_pct"),
            "cloud_shadow_union_pct": q.get("cloud_shadow_union_pct"),
            "invalid_pct": q.get("invalid_pct"),
            "band_complete": band_ok, "source": q.get("source"),
            "verified": q.get("verified"), "reason": q.get("reason")}

