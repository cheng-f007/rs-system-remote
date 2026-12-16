"""智能选景：候选初筛、两步质量、可配置评分、排序、组合覆盖（V1.3 / M02）

纯函数为主，便于离线用固定候选集验证。质量比例来自「真实矿界内」统计
（见 mine_boundary_quality），无质量波段时返回未知（None），绝不填 0 云。
评分口径：
  Score = 100 × Σ(已知权重 × 归一化得分) / Σ(已知权重)
  全未知 → 不评分（None）；已知权重占比随结果返回。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import date, timedelta

from .config import DATA_DIR

CONFIG_PATH = os.path.join(DATA_DIR, "scoring_config.json")
OVERRIDE_PATH = os.path.join(DATA_DIR, "selection_overrides.json")
_LOCK = threading.RLock()

# 初始权重（可现场标定）；顺序即展示顺序
DEFAULT_WEIGHTS = {
    "effective": 35.0,      # 有效率：矿区目标像元为分母，未覆盖计无效
    "cloud": 25.0,          # 云及云影：1 − 并集占比
    "date": 15.0,           # 日期匹配：max(0, 1 − 天数/容许天数)
    "season": 10.0,         # 季相一致：跨年循环年积日距离 + 物候窗口
    "completeness": 10.0,   # 数据完整：已确认必需资产/所需资产
    "observation": 5.0,     # 观测条件：太阳高度/观测角满足比例，缺记录未知
}
ITEM_LABELS = {
    "effective": "有效率", "cloud": "云及云影", "date": "日期匹配",
    "season": "季相一致", "completeness": "数据完整", "observation": "观测条件",
}
# 不可替代波段（专题 -> 必需资产），缺失则排除该专题（硬条件）
TOPIC_REQUIRED = {
    "ndvi": ("red", "nir"), "fvc": ("red", "nir"),
    "ndmi": ("nir", "swir1"), "ndwi": ("green", "nir"),
    "rsei": ("red", "nir", "green", "swir1"),
}
# SCL 类别（Sentinel-2）：0 无效、7/8 云、9 云影、10/11 雪冰
SCL_NODATA = {0, 1}
SCL_CLOUD = {7, 8}
SCL_SHADOW = {9}
SCL_SNOW = {10, 11}


# ---------------- 配置持久化 ----------------
def _load_json(path: dict, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_scoring_config() -> dict:
    cfg = _load_json(CONFIG_PATH, {})
    weights = dict(DEFAULT_WEIGHTS)
    if isinstance(cfg.get("weights"), dict):
        for k, v in cfg["weights"].items():
            if k in weights:
                try:
                    weights[k] = max(0.0, float(v))
                except (TypeError, ValueError):
                    pass
    cfg["weights"] = weights
    cfg.setdefault("topic", "ndvi")
    cfg.setdefault("date_tolerance_days", 30)
    cfg.setdefault("phenology_window_days", 45)
    cfg.setdefault("min_coverage", 80.0)
    return cfg


def save_scoring_config(patch: dict) -> dict:
    with _LOCK:
        cfg = load_scoring_config()
        if isinstance(patch.get("weights"), dict):
            w = dict(cfg["weights"])
            for k, v in patch["weights"].items():
                if k in w:
                    w[k] = max(0.0, float(v))
            cfg["weights"] = w
        for k in ("topic", "date_tolerance_days", "phenology_window_days",
                  "min_coverage", "target_date"):
            if k in patch and patch[k] is not None:
                cfg[k] = patch[k]
        _save_json(CONFIG_PATH, cfg)
    return cfg


# ---------------- 日期 / 季相工具 ----------------
def parse_day(value: str | date, label: str = "日期") -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except Exception:
        raise ValueError(f"{label}格式不正确（应为 YYYY-MM-DD）：{value}")


def day_of_year(d: date) -> int:
    return d.timetuple().tm_yday


def cyclic_doy_distance(a: date, b: date) -> int:
    """跨年循环年积日距离（0~182），2 月 29 日按 366 天年归一化。"""
    da, db = day_of_year(a), day_of_year(b)
    cycle = 366 if _is_leap(a.year) or _is_leap(b.year) else 365
    diff = abs(da - db)
    return min(diff, cycle - diff)


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def validate_archive_window(start, end, local_today, max_span_days=366 * 5):
    """归档检索：起止日均包含；不得晚于项目本地今天；跨闰日/跨年由 date 统一解析。"""
    d1, d2, today = parse_day(start, "开始日期"), parse_day(end, "结束日期"), parse_day(local_today, "本地今天")
    if d1 > d2:
        raise ValueError(f"开始日期（{d1}）不能晚于结束日期（{d2}）")
    if d2 > today:
        raise ValueError(f"归档检索结束日期（{d2}）晚于项目本地今天（{today}），不允许")
    if (d2 - d1).days > max_span_days:
        raise ValueError(f"时间跨度超过 {max_span_days} 天，请缩小范围")
    return d1, d2


def validate_future_plan(start, end, local_today, window_days=30):
    """未来计划：可保存（结束日晚于今天也允许），但计划长度受执行窗口约束。"""
    d1, d2, today = parse_day(start, "开始日期"), parse_day(end, "结束日期"), parse_day(local_today, "本地今天")
    if d1 > d2:
        raise ValueError(f"开始日期（{d1}）不能晚于结束日期（{d2}）")
    if d2 < today:
        raise ValueError(f"计划结束日期（{d2}）早于本地今天（{today}），请改用归档检索")
    if (d2 - d1).days > window_days:
        raise ValueError(f"计划跨度超过执行时限窗口 {window_days} 天")
    return {"start": d1.isoformat(), "end": d2.isoformat(),
            "executable": d1 <= today <= d2, "local_today": today.isoformat()}


def period_to_window(period: dict, local_today, historical: list | None = None) -> dict:
    """指定日/月/季/年/跨年同期 -> 检索窗口 + 目标日 + 参考历史。

    period.kind ∈ day/month/season/year/cross_year；cross_year 自动回退到去年同日。
    """
    today = parse_day(local_today, "本地今天")
    kind = str(period.get("kind") or "year").lower()
    if kind == "day":
        d = parse_day(period.get("date"), "指定日")
        return {"start": d.isoformat(), "end": d.isoformat(),
                "target": d.isoformat(), "kind": kind}
    if kind == "month":
        y, m = int(period.get("year", today.year)), int(period.get("month", today.month))
        d1 = date(y, m, 1)
        d2 = date(y + (m == 12), (m % 12) + 1, 1) - timedelta(days=1)
        return {"start": d1.isoformat(), "end": d2.isoformat(),
                "target": d1.isoformat(), "kind": kind}
    if kind == "season":
        seasons = {"spring": (3, 1), "summer": (6, 1), "autumn": (9, 1), "winter": (12, 1)}
        key = str(period.get("season", "spring")).lower()
        sm, sd = seasons.get(key, seasons["spring"])
        y = int(period.get("year", today.year))
        d1 = date(y, sm, sd)
        em, ey = (sm + 3, y) if sm <= 9 else (sm - 9, y + 1)
        d2 = date(ey, em, 1) - timedelta(days=1)
        return {"start": d1.isoformat(), "end": d2.isoformat(),
                "target": d1.isoformat(), "kind": kind}
    if kind == "cross_year":
        d = parse_day(period.get("date"), "同期基准日")
        try:
            target = d.replace(year=d.year - 1)
        except ValueError:            # 2 月 29 日回退到 2 月 28 日
            target = date(d.year - 1, 2, 28)
        span = int(period.get("span_days", 15))
        return {"start": (target - timedelta(days=span)).isoformat(),
                "end": (target + timedelta(days=span)).isoformat(),
                "target": target.isoformat(), "kind": kind}
    y = int(period.get("year", today.year))
    return {"start": date(y, 1, 1).isoformat(), "end": date(y, 12, 31).isoformat(),
            "target": date(y, 6, 1).isoformat(), "kind": kind}


# ---------------- 初筛（两步质量之第一步：足迹元数据） ----------------
def dedup_products(items: list) -> list:
    """同一产品两通道只列一次，来源合并为列表；顺序稳定（按首次出现）。"""
    seen = {}
    out = []
    for it in items:
        key = str(it.get("product_id") or it.get("id") or it.get("name") or "").strip()
        if not key:
            continue
        if key in seen:
            src = it.get("source")
            if src and src not in seen[key]["sources"]:
                seen[key]["sources"].append(src)
        else:
            row = dict(it)
            row["sources"] = [it["source"]] if it.get("source") else []
            row.setdefault("product_id", key)
            seen[key] = row
            out.append(row)
    return out


def prescreen(candidates: list, cfg: dict | None = None) -> tuple[list, list]:
    """按足迹元数据初筛（云量/覆盖度/级别/传感器/日期），返回 (保留, [(候选,拒绝原因)])。"""
    cfg = cfg or load_scoring_config()
    kept, rejected = [], []
    for it in candidates:
        reasons = []
        cloud = it.get("cloud")
        if cloud is not None and float(cloud) > float(it.get("max_cloud", cfg.get("max_cloud", 100))):
            reasons.append(f"整景云量 {cloud}% 超限")
        cov = it.get("coverage")
        if cov is not None and float(cov) + 1e-6 < float(it.get("min_coverage", cfg["min_coverage"])):
            reasons.append(f"足迹覆盖度 {cov}% 低于 {cfg['min_coverage']}%")
        want_sensor = it.get("sensor") or cfg.get("sensor")
        if want_sensor and it.get("source") and want_sensor != it.get("source"):
            reasons.append(f"传感器不符（{it.get('source')}≠{want_sensor}）")
        want_level = it.get("level") or cfg.get("level")
        if want_level and it.get("product_level") and want_level != it.get("product_level"):
            reasons.append(f"级别不符（{it.get('product_level')}≠{want_level}）")
        if reasons:
            rejected.append((it, "；".join(reasons)))
        else:
            kept.append(it)
    return kept, rejected


def paginate(items: list, page: int = 1, page_size: int = 20) -> dict:
    """分页；has_more=True 表示上游被截断可继续获取。"""
    page, page_size = max(1, int(page)), max(1, int(page_size))
    start = (page - 1) * page_size
    chunk = items[start:start + page_size]
    return {"items": chunk, "page": page, "page_size": page_size,
            "total": len(items), "has_more": start + page_size < len(items)}


# ---------------- 第二步：真实矿界内的质量比例 ----------------
def mine_boundary_quality(raster_path: str, geojson: dict, kind: str = "scl",
                          geojson_crs: str = "EPSG:4326") -> dict:
    """在真实矿界内统计覆盖/云/云影/雪/无效/有效比例。

    kind='scl' 用 Sentinel-2 SCL 类别；'qa' 用 Landsat QA_PIXEL 位标志。
    返回比例均为矿界内目标像元占比（%）；无法读取或无质量波段时 source=None、
    比例=None（未知），绝不把未知填成 0 云。
    """
    try:
        import numpy as np
        import rasterio
        from rasterio.warp import transform_geom
        from .indices import geom as aoi_geom
        with rasterio.open(raster_path) as src:
            data = src.read(1)
            crs = src.crs
            # mask_for_grid 的契约是「输入 WGS84 经纬度，内部负责转到栅格 CRS」。
            # 这里若先把几何转成栅格 CRS 再传进去，会被二次投影而报
            # 「PROJ: utm: Invalid latitude」。因此只把非 4326 的输入归一到 4326。
            if geojson_crs and geojson_crs.upper() not in ("EPSG:4326", "4326"):
                gj = transform_geom(geojson_crs, "EPSG:4326", geojson)
            else:
                gj = geojson
            mask = aoi_geom.mask_for_grid(gj, src.transform, data.shape, crs=crs)
        inside = int(mask.sum())
        if inside == 0:
            raise ValueError("质量波段与矿界无交集")
        if kind == "scl":
            v = data[mask]
            invalid = np.isin(v, list(SCL_NODATA))
            cloud = np.isin(v, list(SCL_CLOUD))
            shadow = np.isin(v, list(SCL_SHADOW))
            snow = np.isin(v, list(SCL_SNOW))
            valid = ~(invalid | cloud | shadow | snow)
        elif kind == "qa":
            # R4-03：Landsat Collection 2 QA_PIXEL 位定义（USGS LSDS-1330），与
            # indices.utils.build_cloud_mask 保持一致：
            # bit0=Fill, bit1=Dilated Cloud, bit2=Cirrus, bit3=Cloud, bit4=Cloud Shadow,
            # bit5=Snow, bit6=Clear。旧实现把 bit3-4 当作 2 位云置信、bit5-6 当作云影
            # 置信，导致 Clear 位(bit6=1) 被误判为云影，晴空像元(21824)统计成 100% 云影、
            # 有效率 0%，真实 Landsat 场景质量复核被整体拒绝。
            v = data[mask].astype("uint16")
            invalid = (v & (1 << 0)) != 0                       # Fill
            cloud = (((v >> 1) & 1) != 0) | (((v >> 2) & 1) != 0) | (((v >> 3) & 1) != 0)
            shadow = ((v >> 4) & 1) != 0                        # 云影
            snow = ((v >> 5) & 1) != 0                          # 雪/冰
            valid = ~(invalid | cloud | shadow | snow)
        else:
            return _unknown_quality(f"未知质量波段类型：{kind}")
        pct = lambda m: round(float(m.sum()) / inside * 100, 2)
        union_pct = pct(cloud | shadow)
        return {
            "effective_pct": pct(valid), "valid_pct": pct(valid),
            "cloud_pct": pct(cloud), "shadow_pct": pct(shadow),
            "cloud_shadow_union_pct": union_pct, "snow_pct": pct(snow),
            "invalid_pct": pct(invalid), "inside_pixels": inside,
            "source": kind, "verified": True,
        }
    except Exception as e:
        return _unknown_quality(f"质量波段不可用：{type(e).__name__}: {e}")


def _unknown_quality(reason: str) -> dict:
    keys = ("effective_pct", "valid_pct", "cloud_pct", "shadow_pct",
            "cloud_shadow_union_pct", "snow_pct", "invalid_pct")
    out = {k: None for k in keys}
    out.update({"inside_pixels": 0, "source": None, "verified": False,
                "estimate": True, "reason": reason})
    return out


def quality_from_metadata(metadata: dict) -> dict:
    """无质量波段时的「预估及来源」：用整景元数据估算，标注 estimate。"""
    cloud = metadata.get("cloud")
    out = _unknown_quality("无质量波段，使用整景元数据预估（非矿界实测）")
    if cloud is not None:
        out["cloud_pct"] = round(float(cloud), 2)
        out["cloud_shadow_union_pct"] = round(float(cloud), 2)  # 预估：云影不可分
        out["source"] = "metadata-estimate"
    out["estimate"] = True
    return out


# ---------------- 评分（可配置权重、未知剔除、全未知不评分） ----------------
def _item_values(candidate: dict, ctx: dict) -> dict:
    """逐项归一化得分 [0,1]；未知项 value=None。"""
    q = candidate.get("quality") or {}
    target = ctx.get("target_date") or ctx.get("config", {}).get("target_date")
    tol_days = float(ctx.get("date_tolerance_days") or
                     ctx.get("config", {}).get("date_tolerance_days") or 30)
    window = float(ctx.get("phenology_window_days") or
                   ctx.get("config", {}).get("phenology_window_days") or 45)

    # 有效率：矿区目标像元为分母（quality 已是矿界内比例）
    effective = q.get("effective_pct")
    v_eff = max(0.0, min(1.0, float(effective) / 100.0)) if effective is not None else None

    # 云及云影：1 − 并集占比
    union = q.get("cloud_shadow_union_pct")
    if union is not None:
        v_cloud = max(0.0, min(1.0, 1.0 - float(union) / 100.0))
    elif q.get("cloud_pct") is not None:
        v_cloud = max(0.0, min(1.0, 1.0 - float(q["cloud_pct"]) / 100.0))
    else:
        v_cloud = None

    # 日期匹配：max(0, 1 − 天数/容许天数)
    v_date, v_season, dev = None, None, None
    if candidate.get("date") and target:
        cd, td = parse_day(candidate["date"], "候选日期"), parse_day(target, "目标日期")
        dev = abs((cd - td).days)
        v_date = max(0.0, 1.0 - dev / tol_days) if tol_days > 0 else (1.0 if dev == 0 else 0.0)
        dist = cyclic_doy_distance(cd, td)
        v_season = max(0.0, 1.0 - dist / window) if window > 0 else (1.0 if dist == 0 else 0.0)

    # 数据完整：已确认必需资产 / 所需资产（专题必需波段缺失会被硬条件排除）
    need = list(ctx.get("required_assets") or
                TOPIC_REQUIRED.get(ctx.get("topic") or ctx.get("config", {}).get("topic", "ndvi"),
                                   TOPIC_REQUIRED["ndvi"]))
    assets_info = candidate.get("confirmed_assets")
    if assets_info is None:      # 未提供资产清单 → 数据完整度未知（不填 0）
        v_complete = None
    else:
        confirmed = [a for a in assets_info if a in need]
        v_complete = min(1.0, len(set(confirmed)) / len(set(need))) if need else None

    # 观测条件：满足比例；缺记录未知
    obs = candidate.get("observation") or {}
    ratio = obs.get("ok_ratio") if isinstance(obs, dict) else None
    v_obs = max(0.0, min(1.0, float(ratio))) if ratio is not None else None

    return {"effective": v_eff, "cloud": v_cloud, "date": v_date,
            "season": v_season, "completeness": v_complete, "observation": v_obs,
            "_deviation": dev}


def hard_reject(candidate: dict, ctx: dict) -> list[str]:
    """硬条件：缺不可替代波段、关键质量未知（只允许试下载）、覆盖不足等。"""
    reasons = []
    topic = ctx.get("topic") or ctx.get("config", {}).get("topic", "ndvi")
    need = TOPIC_REQUIRED.get(topic, ())
    confirmed = set(candidate.get("confirmed_assets") or [])
    missing = [a for a in need if a not in confirmed]
    if missing:
        reasons.append(f"缺不可替代波段 {missing}，专题 {topic} 不可用")
    q = candidate.get("quality") or {}
    if not q.get("verified") and ctx.get("strict_quality", True):
        reasons.append("关键质量未知，仅可试下载，不自动签发完整成果")
    cov = candidate.get("coverage")
    min_cov = ctx.get("min_coverage") or ctx.get("config", {}).get("min_coverage", 80)
    if cov is not None and float(cov) + 1e-6 < float(min_cov):
        reasons.append(f"矿界覆盖度 {cov}% 低于 {min_cov}%")
    return reasons


def score_candidate(candidate: dict, config: dict | None = None,
                    ctx: dict | None = None) -> dict:
    """对单个候选评分，返回逐项得分、总分、已知权重占比、拒绝原因。"""
    cfg = config or load_scoring_config()
    ctx = dict(ctx or {})
    ctx.setdefault("config", cfg)
    weights = {k: float(cfg["weights"].get(k, 0)) for k in DEFAULT_WEIGHTS}
    vals = _item_values(candidate, ctx)
    per_item = {}
    num = den = 0.0
    for k, w in weights.items():
        v = vals.get(k)
        known = v is not None
        per_item[k] = {"label": ITEM_LABELS[k], "weight": w,
                       "value": round(v, 4) if known else None,
                       "known": known, "score": round(w * v, 2) if known else None}
        if known:
            num += w * v
            den += w
    total = round(100.0 * num / den, 2) if den > 0 else None
    total_weight = sum(weights.values())
    reject = hard_reject(candidate, ctx)
    return {"product_id": candidate.get("product_id") or candidate.get("id"),
            "name": candidate.get("name"), "source": candidate.get("source"),
            "sources": candidate.get("sources", []),
            "date": candidate.get("date"),
            "per_item": per_item, "total": total,
            "known_weight": round(den, 2), "known_weight_ratio": round(den / total_weight, 4) if total_weight else 0.0,
            "reject_reasons": reject,
            "quality_verified": bool((candidate.get("quality") or {}).get("verified")),
            "time_deviation": vals.get("_deviation"),
            "coverage": candidate.get("coverage")}


def rank_candidates(candidates: list, config: dict | None = None,
                    ctx: dict | None = None) -> list[dict]:
    """排序：硬条件通过→质量已核实→总分→有效率→时间偏差→产品编号；稳定。"""
    cfg = config or load_scoring_config()
    scored = [score_candidate(c, cfg, ctx) for c in candidates]
    def key(r):
        hard = 0 if not r["reject_reasons"] else 1
        verified = 0 if r["quality_verified"] else 1
        total = r["total"] if r["total"] is not None else -1.0
        eff = (r["per_item"]["effective"]["value"] or 0.0)
        dev = r["time_deviation"] if r["time_deviation"] is not None else 10 ** 6
        return (hard, verified, -total, -eff, dev, str(r["product_id"]))
    scored.sort(key=key)   # Python sorted 稳定，key 全确定 → 相同输入顺序稳定
    return scored


# ---------------- 人工指定 / 备选顺序（带历史） ----------------
def apply_manual_override(product_id: str, reason: str, rank: int | None = None,
                          operator: str = "user") -> dict:
    with _LOCK:
        state = _load_json(OVERRIDE_PATH, {"overrides": [], "history": []})
        entry = {"product_id": product_id, "reason": reason, "rank": rank,
                 "operator": operator, "ts": date.today().isoformat()}
        state["overrides"] = [o for o in state.get("overrides", [])
                              if o.get("product_id") != product_id] + [entry]
        state.setdefault("history", []).append(entry)
        _save_json(OVERRIDE_PATH, state)
    return entry


def override_history(product_id: str | None = None) -> list:
    state = _load_json(OVERRIDE_PATH, {"overrides": [], "history": []})
    hist = state.get("history", [])
    return [h for h in hist if product_id is None or h.get("product_id") == product_id]


def list_overrides() -> list:
    return _load_json(OVERRIDE_PATH, {"overrides": []}).get("overrides", [])


# ---------------- 多景组合覆盖（并集不重复计面积） ----------------
def combine_tiles(tiles: list) -> dict:
    """跨瓦片多景组合：几何并集（不重复计面积）+ 各景贡献 + 实际日期跨度。"""
    from shapely.geometry import shape, mapping
    from shapely.ops import unary_union
    from .projects import geodesic_area_km2
    polys = []
    for t in tiles:
        gj = t.get("footprint") or (t.get("bounds") and _bounds_geojson(t["bounds"]))
        if not gj:
            continue
        try:
            polys.append(shape(gj))
        except Exception:
            continue
    if not polys:
        return {"members": [], "union_geojson": None, "union_area_km2": 0.0,
                "date_span": None, "contributions": []}
    union = unary_union(polys)
    d = mapping(union)
    gj = {"type": d["type"], "coordinates": d["coordinates"]}
    dates = sorted(str(t.get("date")) for t in tiles if t.get("date"))
    return {"members": [t.get("product_id") or t.get("id") for t in tiles],
            "union_geojson": gj, "union_area_km2": geodesic_area_km2(gj),
            "date_span": [dates[0], dates[-1]] if dates else None,
            "contributions": [{"product_id": t.get("product_id") or t.get("id"),
                               "date": t.get("date"), "source": t.get("source")}
                              for t in tiles]}


def _bounds_geojson(bounds: dict) -> dict:
    return {"type": "Polygon", "coordinates": [[
        [bounds["west"], bounds["south"]], [bounds["east"], bounds["south"]],
        [bounds["east"], bounds["north"]], [bounds["west"], bounds["north"]],
        [bounds["west"], bounds["south"]]]]}
