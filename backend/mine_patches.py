"""M07 六类变化图斑（矿山业务 V1.5）

M07-01 六类候选规则：新增采掘 / 新增排土 / 复垦恢复 / 新增积水 / 植被退化 / 热异常。
阈值、最小面积、连续期数、邻域、适用分区、优先顺序全部可配置；保存命中依据、排除条件、
规则版本；未标定的新规则标记「试算」。

M07-02 共同有效区差值 -> 多指标判定 -> 噪声过滤 -> 连通域 -> 面积筛选 -> 矢量化 ->
几何修复，按分区切割/合并/拆分，记录过滤前后面积；孔洞与 NoData 不得错误填充。

M07-03 图斑属性：稳定编号/项目/分区/日期/质心/面积/前后期指数及差值/来源/规则/可信程度/
证据图/复核状态；点击可看前后对照；导出属性与地图一致，坐标含 CRS。

M07-04 四态复核：待复核/确认/驳回/需现场核查；修改类别、理由、现场资料、时间与版本；
驳回保留轨迹且排除在确认面积外。

合规红线：六类输出均为遥感线索，未经现场核查不得宣称成因或治理验收。
"""
from __future__ import annotations

import os
import hashlib
from datetime import datetime, timezone

import numpy as np
from pyproj import Transformer
from rasterio import features as rfeatures
from scipy import ndimage
from shapely.geometry import shape as _shapely_shape

from .mine_stats import (FIELD_MAP, convert_area, pixel_area_m2, rasterize_zone,
                         stable_id)

# 合规声明：任何对外输出都必须携带
CLAIM_DISCLAIMER = (
    "六类输出均为遥感线索，未经现场核查不得宣称成因或治理验收。")
REVIEW_STATES = ("pending", "confirmed", "rejected", "field_check")
REVIEW_LABELS = {"pending": "待复核", "confirmed": "确认",
                 "rejected": "驳回", "field_check": "需现场核查"}

RULE_LABELS = {
    "new_mining": "新增采掘", "new_dump": "新增排土", "reclamation": "复垦恢复",
    "new_water": "新增积水", "veg_degradation": "植被退化", "thermal_anomaly": "热异常",
}

DEFAULT_CONFIG = {
    "thresholds": {
        "ndvi_drop": 0.08, "ndvi_rise": 0.08,
        "bsi_rise": 0.06, "bsi_drop": 0.06,
        "fvc_drop": 0.06, "fvc_rise": 0.06,
        "water_th": 0.0, "temp_anomaly_k": 2.0,
        "degrade_step": 0.04,
    },
    "min_area_m2": 100.0,
    "consecutive_periods": 2,
    "connectivity": 8,             # 4 / 8 邻域
    "noise_kernel": 3,             # 形态学开运算窗口（奇数）
    "zone_ids": None,              # 适用分区（None=全部）
    "priority": ["new_mining", "new_dump", "reclamation", "new_water",
                 "veg_degradation", "thermal_anomaly"],
    "rule_version": "v1.5-trial-1",
    "calibrated_rules": [],        # 已用实地样本标定的规则；其余标「试算」
    "evidence": False,             # 是否生成前后对照 PNG
    "source": "",                  # 传感器/数据来源标签
    "unit": "m2",
}


def _merge_config(config: dict | None) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_CONFIG.items()}
    if config:
        for k, v in config.items():
            if k == "thresholds" and isinstance(v, dict):
                out["thresholds"].update(v)
            else:
                out[k] = v
    return out


def _common_valid(*arrays) -> np.ndarray:
    mask = np.ones(np.asarray(arrays[0]).shape, bool)
    for a in arrays:
        if a is None:
            continue
        mask &= np.isfinite(np.asarray(a, float))
    return mask


def _noise_filter(mask: np.ndarray, kernel: int) -> np.ndarray:
    """形态学开运算去椒盐噪声；kernel<=1 时不过滤。"""
    k = int(kernel)
    if k <= 1:
        return mask
    return ndimage.binary_opening(mask, structure=np.ones((k, k), bool))


def _components(mask: np.ndarray, connectivity: int):
    struct = ndimage.generate_binary_structure(2, 1 if connectivity == 4 else 2)
    lab, n = ndimage.label(mask, structure=struct)
    return lab, n


def _patch_geometry(pixels_mask: np.ndarray, profile: dict):
    """掩膜 -> 矢量化 + 几何修复。NoData/孔洞保持镂空，不做填充。"""
    geoms = [_shapely_shape(g) for g, v in rfeatures.shapes(
        pixels_mask.astype(np.uint8), mask=pixels_mask,
        transform=profile["transform"])]
    if not geoms:
        return None
    from shapely.ops import unary_union
    g = unary_union(geoms)
    repaired = g.buffer(0)          # 修复自相交/退化环，不填充内部孔洞
    return repaired if not repaired.is_empty else None


def _centroid_lonlat(geom, profile: dict):
    c = geom.centroid
    crs = _crs_obj(profile.get("crs"))
    x, y = float(c.x), float(c.y)
    if crs is not None and not crs.is_geographic:
        try:
            tr = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
            lon, lat = tr.transform(x, y)
            return x, y, round(float(lon), 7), round(float(lat), 7)
        except Exception:
            pass
    return x, y, (x if crs is not None and crs.is_geographic else None), (
        y if crs is not None and crs.is_geographic else None)


def _crs_obj(crs):
    if crs is None:
        return None
    try:
        from pyproj import CRS
        return crs if isinstance(crs, CRS) else CRS.from_user_input(crs)
    except Exception:
        return None


def _mean_on(mask: np.ndarray, arr: np.ndarray | None):
    if arr is None:
        return None
    v = np.asarray(arr, float)[mask]
    v = v[np.isfinite(v)]
    return round(float(v.mean()), 6) if v.size else None


def _confidence(rule: str, cfg: dict, area_m2: float, indicators_ok: int,
                indicators_total: int) -> tuple[str, bool]:
    trial = rule not in set(cfg["calibrated_rules"] or [])
    strong = indicators_ok == indicators_total and area_m2 >= 5 * cfg["min_area_m2"]
    mid = area_m2 >= 2 * cfg["min_area_m2"]
    level = "高" if strong else ("中" if mid else "低")
    note = "试算（阈值未经实地标定）" if trial else "已标定"
    return f"{level}·{note}", trial


def _rule_masks(before: dict, after: dict, series: dict | None, periods: list,
                cfg: dict, valid: np.ndarray) -> dict[str, np.ndarray]:
    """六类候选布尔掩膜；缺指标的规则返回全 False 并记录排除原因（见 detect 的 summary）。"""
    th = cfg["thresholds"]
    out = {}

    def diff(name):
        if name in before and name in after:
            return np.asarray(after[name], float) - np.asarray(before[name], float)
        return None

    d_ndvi, d_bsi, d_fvc = diff("NDVI"), diff("BSI"), diff("FVC")
    m = np.zeros(valid.shape, bool)

    # 新增采掘：NDVI 降 + BSI 升
    if d_ndvi is not None and d_bsi is not None:
        out["new_mining"] = valid & (d_ndvi < -th["ndvi_drop"]) & (d_bsi > th["bsi_rise"])
    else:
        out["new_mining"] = m.copy()
    # 新增排土：BSI 升 + FVC 降
    if d_bsi is not None and d_fvc is not None:
        out["new_dump"] = valid & (d_bsi > th["bsi_rise"]) & (d_fvc < -th["fvc_drop"])
    else:
        out["new_dump"] = m.copy()
    # 复垦恢复：NDVI/FVC 升 + BSI 降
    if d_ndvi is not None and d_fvc is not None and d_bsi is not None:
        out["reclamation"] = (valid & (d_ndvi > th["ndvi_rise"]) &
                              (d_fvc > th["fvc_rise"]) & (d_bsi < -th["bsi_drop"]))
    else:
        out["reclamation"] = m.copy()
    # 新增积水：非水转水（MNDWI 优先，NDWI 兜底）
    water_key = "MNDWI" if ("MNDWI" in before and "MNDWI" in after) else (
        "NDWI" if ("NDWI" in before and "NDWI" in after) else None)
    if water_key:
        wb = np.asarray(before[water_key], float)
        wa = np.asarray(after[water_key], float)
        out["new_water"] = valid & (wb <= th["water_th"]) & (wa > th["water_th"])
    else:
        out["new_water"] = m.copy()
    # 植被退化：多期同期连续下降（最后 consecutive+1 期每步降幅>=degrade_step）
    veg = None
    if series:
        veg = series.get("NDVI") or series.get("FVC")
    n_con = int(cfg["consecutive_periods"])
    if veg and len(veg) >= n_con + 1:
        arrs = [np.asarray(x, float) for x in veg[-(n_con + 1):]]
        deg = np.ones(valid.shape, bool)
        for a, b in zip(arrs[:-1], arrs[1:]):
            ok = np.isfinite(a) & np.isfinite(b)
            deg &= ok & ((a - b) >= th["degrade_step"])
        out["veg_degradation"] = valid & deg
    else:
        out["veg_degradation"] = m.copy()
    # 热异常：LST 相对同期基线偏高
    if "LST" in after:
        base = series.get("LST_BASELINE") if series else None
        if base is None and series and series.get("LST"):
            base = np.nanmean(np.dstack(series["LST"]), axis=2)
        if base is not None:
            out["thermal_anomaly"] = (valid & np.isfinite(np.asarray(base, float)) &
                                      (np.asarray(after["LST"], float) -
                                       np.asarray(base, float) > th["temp_anomaly_k"]))
        else:
            out["thermal_anomaly"] = m.copy()
    else:
        out["thermal_anomaly"] = m.copy()
    return out


def detect_changes(before: dict, after: dict, profile: dict, *,
                   series: dict | None = None, periods: list | None = None,
                   zones: list[dict] | None = None, config: dict | None = None,
                   project: str = "", batch: str = "", out_dir: str | None = None) -> dict:
    """M07-01/02/03 主入口：从两期（及多期序列）指数栅格提取六类候选图斑。

    before/after: {指数名: 2D ndarray}，如 {"NDVI": arr, "BSI": arr, "FVC": arr}。
    series: {"NDVI": [期1, 期2, ...], "LST_BASELINE": arr}，用于退化/热异常。
    periods: 与 series 对齐的期次标签（仅用于属性日期）。
    返回 {"patches", "rule_summary", "config", "disclaimer", "diagnostics"}。
    """
    cfg = _merge_config(config)
    periods = list(periods or [])
    n_con = int(cfg["consecutive_periods"])
    before, after = before or {}, after or {}
    first = next(iter(after.values()))
    shape = np.asarray(first).shape
    px_m2 = pixel_area_m2(profile)
    unit = cfg["unit"]
    shared = [np.asarray(after[k], float) for k in after]
    shared += [np.asarray(before[k], float) for k in before]
    valid = _common_valid(*shared)
    raw_masks = _rule_masks(before, after, series, periods, cfg, valid)

    # 适用分区筛选：仅保留指定分区内的候选
    zone_list = zones or []
    if cfg.get("zone_ids"):
        zone_list = [z for z in zone_list if str(z.get("zone_id")) in
                     {str(x) for x in cfg["zone_ids"]}]

    assigned = np.zeros(shape, bool)
    patches: list[dict] = []
    summary: dict[str, dict] = {}
    priority = [r for r in cfg["priority"] if r in RULE_LABELS]
    for rule in priority:
        cand = raw_masks.get(rule, np.zeros(shape, bool)) & ~assigned
        pre_px = int(cand.sum())
        pre_area = pre_px * px_m2
        filtered = _noise_filter(cand, cfg["noise_kernel"]) & valid
        lab, n = _components(filtered, cfg["connectivity"])
        excluded_noise = pre_px - int(filtered.sum())
        post_px, kept_px = 0, 0
        rule_patches: list[dict] = []
        # 按分区切割：逐分区取交集（无分区则整体当一区）
        scopes = []
        for z in zone_list:
            scopes.append((str(z.get("zone_id", "")), str(z.get("zone_name", "")),
                           rasterize_zone(z, profile)))
        if not scopes:
            scopes = [("", "", np.ones(shape, bool))]
        for zid, zname, zmask in scopes:
            for cid in range(1, n + 1):
                comp = (lab == cid) & zmask
                npx = int(comp.sum())
                if npx == 0:
                    continue
                post_px += npx
                area_m2 = npx * px_m2
                if area_m2 + 1e-9 < cfg["min_area_m2"]:
                    continue
                geom = _patch_geometry(comp, profile)
                if geom is None or geom.is_empty:
                    continue
                kept_px += npx
                assigned |= comp
                cx, cy, lon, lat = _centroid_lonlat(geom, profile)
                # N05：图斑是“单期事件”，绑定两期与规则版本；另给持续跟踪地物一个
                # 跨期稳定的 tracking_id。禁止用空日期+质心让不同期次共用编号。
                before_period = str(periods[0]) if periods else ""
                after_period = str(periods[-1]) if periods else ""
                date = after_period
                tracking_id = stable_id(project, rule, zid, round(cx, 3), round(cy, 3))
                event_id = stable_id(project, rule, zid, before_period, after_period,
                                     cfg["rule_version"], round(cx, 3), round(cy, 3))
                try:
                    geometry_fingerprint = hashlib.sha1(
                        json.dumps(_mapping(geom), sort_keys=True, default=str).encode("utf-8")
                    ).hexdigest()[:16]
                except Exception:
                    geometry_fingerprint = stable_id(round(cx, 5), round(cy, 5), npx)
                indicators = {
                    "NDVI": (_mean_on(comp, before.get("NDVI")),
                             _mean_on(comp, after.get("NDVI"))),
                    "BSI": (_mean_on(comp, before.get("BSI")),
                            _mean_on(comp, after.get("BSI"))),
                    "FVC": (_mean_on(comp, before.get("FVC")),
                            _mean_on(comp, after.get("FVC"))),
                    "MNDWI": (_mean_on(comp, before.get("MNDWI")),
                              _mean_on(comp, after.get("MNDWI"))),
                    "LST": (_mean_on(comp, before.get("LST")),
                            _mean_on(comp, after.get("LST"))),
                }
                diffs = {k: (round(b - a, 6) if (a is not None and b is not None)
                             else None) for k, (a, b) in indicators.items()}
                # 命中指标数（用于可信程度）
                total, ok = {"new_mining": 2, "new_dump": 2, "reclamation": 3,
                             "new_water": 2, "veg_degradation": n_con,
                             "thermal_anomaly": 1}.get(rule, 1), 0
                dv, db, df = diffs.get("NDVI"), diffs.get("BSI"), diffs.get("FVC")
                if rule == "new_mining":
                    ok = int(dv is not None and dv < 0) + int(db is not None and db > 0)
                elif rule == "new_dump":
                    ok = int(db is not None and db > 0) + int(df is not None and df < 0)
                elif rule == "reclamation":
                    ok = int(dv is not None and dv > 0) + int(df is not None and df > 0) + \
                        int(db is not None and db < 0)
                elif rule == "veg_degradation":
                    ok = n_con if diffs.get("NDVI") is not None or diffs.get("FVC") is not None else 0
                elif rule == "thermal_anomaly":
                    ok = int(diffs.get("LST") is not None and diffs.get("LST", 0) > 0)
                else:
                    ok = total
                conf, trial = _confidence(rule, cfg, area_m2, ok, max(total, 1))
                patch = {
                    "patch_id": event_id, "tracking_id": tracking_id,
                    "geometry_fingerprint": geometry_fingerprint,
                    "before_period": before_period, "after_period": after_period,
                    "project": project, "rule": rule, "rule_label": RULE_LABELS[rule],
                    "rule_version": cfg["rule_version"], "trial": trial,
                    "zone_id": zid, "zone_name": zname, "date": date,
                    "centroid_x": round(cx, 3), "centroid_y": round(cy, 3),
                    "centroid_lon": lon, "centroid_lat": lat,
                    "crs": str(_crs_obj(profile.get("crs")) or ""),
                    "area_m2": round(area_m2, 4),
                    "area": round(convert_area(area_m2, unit), 6), "unit": unit,
                    "pixels": npx, "before": indicators,
                    "diff": diffs, "source": cfg.get("source", "") or cfg.get("_source", ""),
                    "confidence": conf, "quality": "ok", "batch": batch,
                    "review_status": "pending", "review_history": [],
                    "evidence": {"before_png": None, "after_png": None},
                    "disclaimer": CLAIM_DISCLAIMER,
                    "_geom": geom,
                }
                rule_patches.append(patch)
                patches.append(patch)
        summary[rule] = {
            "label": RULE_LABELS[rule], "candidate_pixels": pre_px,
            "candidate_area": round(convert_area(pre_area, unit), 6),
            "noise_removed_pixels": excluded_noise,
            "after_filter_pixels": post_px,
            "kept_pixels": kept_px, "patches": len(rule_patches),
            "excluded_reasons": [],
            "hits": [{"patch_id": p["patch_id"], "rule": rule,
                      "evidence": {k: {"before": v[0], "after": v[1], "diff": p["diff"][k]}
                                   for k, v in p["before"].items() if v[0] is not None or v[1] is not None},
                      "excluded_conditions": [], "rule_version": cfg["rule_version"],
                      "trial": p["trial"]} for p in rule_patches],
        }
        if pre_px == 0:
            missing = {"new_mining": ["需 NDVI+BSI"], "new_dump": ["需 BSI+FVC"],
                       "reclamation": ["需 NDVI+FVC+BSI"],
                       "new_water": ["需 MNDWI 或 NDWI"],
                       "veg_degradation": [f"需连续 {n_con+1} 期 NDVI/FVC"],
                       "thermal_anomaly": ["需 LST 与同期基线"]}.get(rule, [])
            summary[rule]["excluded_reasons"] = missing or ["无满足阈值的像元"]
        if cfg.get("evidence") and rule_patches and out_dir:
            _make_evidence(rule_patches, before, after, profile, out_dir)

    return {
        "patches": patches, "rule_summary": summary,
        "config": {k: v for k, v in cfg.items()},
        "common_valid_pixels": int(valid.sum()),
        "unit": unit, "rule_version": cfg["rule_version"],
        "disclaimer": CLAIM_DISCLAIMER,
    }


def _make_evidence(patches: list[dict], before: dict, after: dict,
                   profile: dict, out_dir: str):
    """M07-03 前后对照证据图（PIL 拉伸拼接），路径写回 patch。"""
    from PIL import Image
    os.makedirs(out_dir, exist_ok=True)
    h, w = next(iter(after.values())).shape

    def to_img(arr):
        v = np.asarray(arr, float)
        ok = np.isfinite(v)
        out = np.zeros((h, w, 3), np.uint8)
        if ok.any():
            lo, hi = np.percentile(v[ok], [2, 98])
            if hi - lo < 1e-6:
                hi = lo + 1e-6
            g = np.clip((v - lo) / (hi - lo), 0, 1)
            g[~ok] = 0
            out = np.dstack([(g * 255).astype(np.uint8)] * 3)
        return out

    ndvi_b = before.get("NDVI")
    if ndvi_b is None and before:
        ndvi_b = next(iter(before.values()))
    ndvi_a = after.get("NDVI")
    if ndvi_a is None and after:
        ndvi_a = next(iter(after.values()))
    if ndvi_b is None or ndvi_a is None:
        return
    ib, ia = Image.fromarray(to_img(ndvi_b)), Image.fromarray(to_img(ndvi_a))
    canvas = Image.new("RGB", (ib.width * 2 + 8, ib.height), (235, 235, 235))
    canvas.paste(ib, (0, 0))
    canvas.paste(ia, (ib.width + 8, 0))
    path = os.path.join(out_dir, "evidence_compare.png")
    canvas.save(path)
    for p in patches:
        p["evidence"]["before_png"] = path
        p["evidence"]["after_png"] = path


def apply_review(patches: list[dict], patch_id: str, action: str, *,
                 category: str | None = None, reason: str = "",
                 field_evidence: str | None = None, reviewer: str = "") -> list[dict]:
    """M07-04 四态复核：返回更新后的 patches（不原改），追加复核轨迹与版本。"""
    if action not in REVIEW_STATES:
        raise ValueError(f"未知复核状态 {action}，可选 {REVIEW_STATES}")
    out = []
    found = False
    for p in patches:
        if p["patch_id"] != patch_id:
            out.append(p)
            continue
        found = True
        q = dict(p)
        hist = list(p.get("review_history", []))
        hist.append({
            "from": p["review_status"], "to": action,
            "category": category if category is not None else p.get("rule"),
            "reason": reason, "field_evidence": field_evidence,
            "reviewer": reviewer,
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "version": len(hist) + 2,
        })
        q["review_history"] = hist
        q["review_status"] = action
        q["review_label"] = REVIEW_LABELS[action]
        if category is not None:
            q["rule"] = category
            q["rule_label"] = RULE_LABELS.get(category, category)
        q["review_reason"] = reason
        if field_evidence is not None:
            q["field_evidence"] = field_evidence
        out.append(q)
    if not found:
        raise KeyError(f"图斑 {patch_id} 不存在")
    return out


def confirmed_area(patches: list[dict], unit: str = "m2") -> dict:
    """确认面积汇总；驳回图斑保留轨迹但排除在确认面积外。"""
    groups = {s: [p for p in patches if p["review_status"] == s] for s in REVIEW_STATES}
    return {
        "confirmed_area": round(sum(convert_area(p["area_m2"], unit)
                                    for p in groups["confirmed"]), 6),
        "counts": {s: len(v) for s, v in groups.items()},
        "rejected_excluded_area": round(sum(convert_area(p["area_m2"], unit)
                                            for p in groups["rejected"]), 6),
        "unit": unit, "disclaimer": CLAIM_DISCLAIMER,
    }


def export_patches(patches: list[dict], profile: dict, out_dir: str,
                   basename: str = "change_patches",
                   formats: tuple[str, ...] = ("gpkg", "shp", "csv")) -> dict:
    """M07-03 导出属性与地图一致、坐标含 CRS 的图斑（GPKG/SHP/CSV）。"""
    import csv as _csv
    import geopandas as gpd

    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    attrs = ["patch_id", "project", "rule", "rule_label", "rule_version", "zone_id",
             "zone_name", "date", "centroid_x", "centroid_y", "centroid_lon",
             "centroid_lat", "crs", "area_m2", "unit", "pixels", "review_status",
             "confidence", "quality", "batch", "disclaimer"]
    if "csv" in formats:
        p = os.path.join(out_dir, basename + ".csv")
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = _csv.writer(f)
            w.writerow(attrs)
            for x in patches:
                w.writerow([x.get(a) for a in attrs])
        paths["csv"] = p
    geo = [p.get("_geom") for p in patches]
    data = {FIELD_MAP.get(a, a[:10]): [x.get(a) for x in patches] for a in attrs}
    gdf = gpd.GeoDataFrame(data, geometry=geo, crs=profile.get("crs"))
    if "gpkg" in formats:
        paths["gpkg"] = gdf.to_file(os.path.join(out_dir, basename + ".gpkg"),
                                    driver="GPKG") or os.path.join(out_dir, basename + ".gpkg")
    if "shp" in formats:
        paths["shp"] = gdf.to_file(os.path.join(out_dir, basename + ".shp"),
                                   driver="ESRI Shapefile") or os.path.join(out_dir, basename + ".shp")
    return paths


# ---------------- 复核结果持久化（刷新/重启后保留） ----------------
import json as _json
from .config import DATA_DIR as _DATA_DIR  # noqa: E402
REVIEWS_PATH = os.path.join(_DATA_DIR, "patch_reviews.json")
_REVIEW_FIELDS = ("patch_id", "project", "rule", "rule_label", "review_status",
                  "review_label", "review_reason", "field_evidence",
                  "review_history", "reviewer", "category",
                  "tracking_id", "before_period", "after_period", "date",
                  "rule_version", "geometry_fingerprint", "updated")


def _load_reviews_unlocked() -> dict:
    if not os.path.exists(REVIEWS_PATH):
        return {}
    try:
        with open(REVIEWS_PATH, "r", encoding="utf-8") as f:
            data = _json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_reviews_unlocked(data: dict) -> None:
    os.makedirs(os.path.dirname(REVIEWS_PATH) or ".", exist_ok=True)
    tmp = REVIEWS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        _json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REVIEWS_PATH)


def persist_review(patch: dict) -> str:
    """把单个图斑的复核状态与轨迹落盘；返回存储键。"""
    pid = str(patch.get("patch_id") or "").strip()
    if not pid:
        return ""
    project = str(patch.get("project") or "")
    key = f"{project}|{pid}"
    rec = {k: patch.get(k) for k in _REVIEW_FIELDS if k in patch}
    rec["patch_id"] = pid
    rec["project"] = project
    rec["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(REVIEWS_PATH) or ".", exist_ok=True)
    with open(REVIEWS_PATH + ".lock", "a", encoding="utf-8"):
        pass
    data = _load_reviews_unlocked()
    data[key] = rec
    _save_reviews_unlocked(data)
    return key


def list_reviews(project: str | None = None) -> list:
    data = _load_reviews_unlocked()
    rows = [v for v in data.values()
            if project is None or str(v.get("project") or "") == str(project)]
    rows.sort(key=lambda r: (str(r.get("project") or ""), str(r.get("patch_id") or "")))
    return rows


def get_review(patch_id: str, project: str | None = None) -> dict | None:
    data = _load_reviews_unlocked()
    if project is not None:
        return data.get(f"{project}|{patch_id}")
    for v in data.values():
        if v.get("patch_id") == patch_id:
            return v
    return None


def merge_stored_reviews(patches: list[dict]) -> list[dict]:
    """把已持久化的复核结果合并回新提取的同编号图斑（刷新/重启后保留）。

    N05：复核绑定单期事件。仅当图斑与存储记录的“两期 + 规则版本 + 几何”完全一致
    才继承；旧记录缺事件字段或图斑缺出现日期时一律不继承，保持 pending 待人工核对，
    杜绝把上一期确认状态传播到新期次。历史记录不删除、不清空。
    """
    data = _load_reviews_unlocked()
    out = []
    for p in patches or []:
        item = dict(p)
        key = f"{p.get('project') or ''}|{p.get('patch_id')}"
        rec = data.get(key)
        if rec and rec.get("review_status"):
            event_ok = (_event_identity(p) == _event_identity(rec))
            date_ok = bool(p.get("date")) and bool(rec.get("date"))
            if event_ok and date_ok:
                item["review_status"] = rec["review_status"]
                item["review_label"] = rec.get("review_label") or REVIEW_LABELS.get(
                    rec["review_status"], rec["review_status"])
                item["review_history"] = rec.get("review_history") or []
                if rec.get("review_reason") is not None:
                    item["review_reason"] = rec.get("review_reason")
                if rec.get("rule"):
                    item["rule"] = rec["rule"]
                    item["rule_label"] = rec.get("rule_label") or RULE_LABELS.get(
                        rec["rule"], rec["rule"])
            else:
                item["review_inherit_blocked"] = (
                    "事件要素或出现日期不一致，未继承历史复核，保持待复核待人工核对")
        out.append(item)
    return out


def _event_identity(patch: dict) -> tuple:
    """单期事件的身份要素（项目+两期+规则版本+几何/编号）；缺字段用 None 占位。"""
    return (
        str(patch.get("project") or ""),
        str(patch.get("before_period") or "") or None,
        str(patch.get("after_period") or "") or None,
        str(patch.get("date") or "") or None,
        str(patch.get("rule_version") or "") or None,
        str(patch.get("geometry_fingerprint") or "") or None,
        str(patch.get("tracking_id") or "") or None,
    )
