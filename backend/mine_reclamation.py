"""M08 复垦评价（矿山业务 V1.5）

M08-01 地块档案：复垦前/后/当前期 + 外围自然植被对照区，记录实施时间与年度序列。
三期间时间顺序校验；对照不匹配或缺基准时列出不可计算指标。
M08-02 七项指标：FVC 增量、植被恢复面积、裸土减少面积（另报新增与净减少，转水体/建筑另列）、
生态质量变化（同模型 RSEI 差，不兼容禁止比）、相对恢复水平（对照为零不输出比值）、
恢复稳定性（有效期数占比+连续期数+波动，观测不足标证据不足）、二次退化面积（曾恢复且后续退化交集）。
每项含公式/期次/单位/有效分母/质量标签。
M08-03 地块与年度趋势曲线、等级面积堆叠图、变化分级图、统计表；疑似改善与已复核改善分列。
M08-04 恢复后再退化与持续改善识别，可配连续期数/最低覆盖率/同期窗口；缺测不得插补成达标。

合规：疑似改善与已复核改善分列，未经现场核查不得宣称治理验收。
"""
from __future__ import annotations

import numpy as np

from .mine_stats import convert_area, pixel_area_m2

M08_DISCLAIMER = (
    "疑似改善与已复核改善分列；未经现场核查不得宣称成因或治理验收。")
SEVEN_KEYS = ["fvc_increment", "vegetation_recovery_area", "bare_soil_reduction_area",
              "eco_quality_change", "relative_recovery_level", "recovery_stability",
              "secondary_degradation_area"]

DEFAULT_CONFIG = {
    "fvc_low": 0.20,          # 复垦前低覆盖阈值（输入 0~1）
    "fvc_recovery": 0.35,     # 恢复达标阈值
    "bsi_high": 0.30, "bsi_low": 0.10,
    "water_th": 0.0, "built_th": 0.0,
    "min_observations": 3,    # 稳定性最少有效观测
    "consecutive_periods": 2,
    "min_coverage": 0.6,      # 序列最低有效率
    "step": 0.03,             # 趋势单步升降阈值
    "band": 0.02,             # 稳定波动带
    "quality_warn_rate": 0.5, # 有效率低于此值标「受云影响」
    "unit": "m2",
}


def _merge_config(config):
    out = dict(DEFAULT_CONFIG)
    if config:
        out.update(config)
    return out


def _arrays(period: dict | None) -> dict:
    if not period:
        return {}
    arrs = period.get("arrays") or {}
    return arrs if isinstance(arrs, dict) else {}


def _get(period: dict | None, name: str):
    a = _arrays(period).get(name)
    return np.asarray(a, float) if a is not None else None


def _date(period: dict | None) -> str:
    return str((period or {}).get("date", ""))


def _mean(mask: np.ndarray, arr: np.ndarray | None):
    if arr is None:
        return None
    v = arr[mask]
    v = v[np.isfinite(v)]
    return round(float(v.mean()), 6) if v.size else None


def validate_parcel(parcel: dict) -> dict:
    """M08-01 档案校验：期间时间顺序、基准与对照可用性；列出不可计算指标。"""
    issues: list[str] = []
    non_computable: dict[str, str] = {}
    before, after, current = (parcel.get(k) for k in ("before", "after", "current"))
    dates = {"before": _date(before), "after": _date(after), "current": _date(current)}
    ordered = [d for d in dates.values() if d]
    if len(ordered) == 3 and ordered != sorted(ordered):
        issues.append("三期间时间顺序错误：须满足 before <= after <= current")
    elif len(ordered) < 3:
        issues.append("缺少复垦前/后/当前期中的某一期日期")

    if _get(before, "FVC") is None:
        non_computable["fvc_increment"] = "缺少复垦前 FVC 基准"
        non_computable["relative_recovery_level"] = "缺少基准期"
        non_computable["vegetation_recovery_area"] = "缺少复垦前 FVC 基准"
    if _get(current, "FVC") is None:
        for k in ("fvc_increment", "vegetation_recovery_area", "relative_recovery_level",
                  "recovery_stability", "secondary_degradation_area"):
            non_computable[k] = non_computable.get(k, "缺少当前期 FVC")
    if _get(before, "BSI") is None or _get(current, "BSI") is None:
        non_computable["bare_soil_reduction_area"] = "缺少前/当前期 BSI"
    ctrl = parcel.get("control")
    if ctrl is None or ctrl.get("matches") is False:
        non_computable["relative_recovery_level"] = (
            "外围对照区不匹配或缺失（需同期、同传感器、同分辨率的自然植被对照）")
        issues.append("对照区不匹配或缺失")
    rsei = parcel.get("rsei")
    if not rsei or not rsei.get("compatible"):
        non_computable["eco_quality_change"] = (
            "RSEI 模型/权重/归一化不一致或缺失，禁止跨期比较")
    series = parcel.get("series") or []
    if len([s for s in series if _get(s, "FVC") is not None]) < 2:
        non_computable["recovery_stability"] = non_computable.get(
            "recovery_stability", "年度序列有效观测不足 2 期")
        non_computable["secondary_degradation_area"] = non_computable.get(
            "secondary_degradation_area", "缺少恢复后连续观测，无法判定二次退化")
    return {
        "ok": len(issues) == 0, "issues": issues,
        "non_computable": non_computable, "dates": dates,
        "implementation_date": str(parcel.get("implementation_date", "")),
    }


def _quality_label(valid_rate: float, cfg: dict) -> str:
    return "受云影响" if valid_rate < cfg["quality_warn_rate"] else "可靠"


def compute_indicators(parcel: dict, profile: dict, config: dict | None = None) -> dict:
    """M08-02 七项指标。每项含公式/期次/单位/有效分母/质量标签。"""
    cfg = _merge_config(config)
    val = validate_parcel(parcel)
    nc = val["non_computable"]
    before, current = parcel.get("before"), parcel.get("current")
    fvc_b, fvc_c = _get(before, "FVC"), _get(current, "FVC")
    shape = (int(profile["height"]), int(profile["width"]))
    px_m2 = pixel_area_m2(profile)
    unit = cfg["unit"]
    #  parcel 掩膜（可选）
    zmask = np.ones(shape, bool)
    geom = parcel.get("geometry")
    if geom is not None:
        from rasterio import features as rfeatures
        from shapely.geometry import mapping
        zmask = rfeatures.rasterize(
            [(mapping(geom), 1)], out_shape=shape, transform=profile["transform"],
            fill=0, dtype=np.uint8).astype(bool)
    common = zmask.copy()
    for a in (fvc_b, fvc_c, _get(before, "BSI"), _get(current, "BSI")):
        if a is not None:
            common &= np.isfinite(a)

    def blank(key, label, formula, periods, out_unit, denom):
        return {"key": key, "label": label, "formula": formula, "periods": periods,
                "unit": out_unit, "effective_denominator": denom, "computed": False,
                "value": None, "quality_label": "不可计算",
                "reason": nc.get(key, "条件不足")}

    out: dict[str, dict] = {}
    n_valid = int((common & np.isfinite(fvc_b) & np.isfinite(fvc_c)).sum()) if (
        fvc_b is not None and fvc_c is not None) else 0
    q_label = _quality_label(n_valid / max(int(zmask.sum()), 1), cfg)

    # 1 FVC 增量：输入 0~1，差乘 100 得百分点（0.30->0.55 = +25 百分点）
    if "fvc_increment" in nc:
        out["fvc_increment"] = blank(
            "fvc_increment", "FVC 增量",
            "(当前期均值 − 基期均值) × 100（输入 0~1）", "基期→当前期", "百分点", n_valid)
    else:
        mb, mc = _mean(common, fvc_b), _mean(common, fvc_c)
        out["fvc_increment"] = {
            "key": "fvc_increment", "label": "FVC 增量",
            "formula": "(当前期均值 − 基期均值) × 100（输入 0~1）",
            "periods": [val["dates"]["before"], val["dates"]["current"]],
            "unit": "百分点", "effective_denominator": n_valid, "computed": True,
            "value": round((mc - mb) * 100, 4),
            "detail": {"before_mean": mb, "current_mean": mc},
            "quality_label": q_label, "reason": None}

    # 2 植被恢复面积：基期低覆盖 -> 当前达标；转水体/建筑另列
    if "vegetation_recovery_area" in nc:
        out["vegetation_recovery_area"] = blank(
            "vegetation_recovery_area", "植被恢复面积",
            "面积(基期FVC<低阈值 且 当前FVC>=恢复阈值)", "基期→当前期", unit, n_valid)
    else:
        rec = common & (fvc_b < cfg["fvc_low"]) & (fvc_c >= cfg["fvc_recovery"])
        water = _get(current, "MNDWI")
        built = _get(current, "NDBI")
        to_water = rec & (water > cfg["water_th"]) if water is not None else np.zeros(shape, bool)
        to_built = rec & (built > cfg["built_th"]) if built is not None else np.zeros(shape, bool)
        pure = rec & ~to_water & ~to_built
        out["vegetation_recovery_area"] = {
            "key": "vegetation_recovery_area", "label": "植被恢复面积",
            "formula": "面积(基期FVC<%.2f 且 当前FVC>=%.2f)，扣除转水体/建筑"
                       % (cfg["fvc_low"], cfg["fvc_recovery"]),
            "periods": [val["dates"]["before"], val["dates"]["current"]],
            "unit": unit, "effective_denominator": n_valid, "computed": True,
            "value": round(convert_area(int(pure.sum()) * px_m2, unit), 6),
            "detail": {
                "recovered_pixels": int(rec.sum()),
                "to_water_area": round(convert_area(int(to_water.sum()) * px_m2, unit), 6),
                "to_built_area": round(convert_area(int(to_built.sum()) * px_m2, unit), 6),
            },
            "quality_label": q_label, "reason": None}

    # 3 裸土减少面积：减少/新增/净减少；转水体/建筑另列
    if "bare_soil_reduction_area" in nc:
        out["bare_soil_reduction_area"] = blank(
            "bare_soil_reduction_area", "裸土减少面积",
            "面积(基期BSI>高 且 当前BSI<低)；另报新增与净减少",
            "基期→当前期", unit, int(common.sum()))
    else:
        b_b, b_c = _get(before, "BSI"), _get(current, "BSI")
        reduced = common & (b_b > cfg["bsi_high"]) & (b_c < cfg["bsi_low"])
        added = common & (b_b < cfg["bsi_low"]) & (b_c > cfg["bsi_high"])
        water = _get(current, "MNDWI")
        built = _get(current, "NDBI")
        converted = np.zeros(shape, bool)
        if water is not None:
            converted |= reduced & (water > cfg["water_th"])
        if built is not None:
            converted |= reduced & (built > cfg["built_th"])
        out["bare_soil_reduction_area"] = {
            "key": "bare_soil_reduction_area", "label": "裸土减少面积",
            "formula": "面积(基期BSI>%.2f且当前BSI<%.2f)；净减少=减少−新增；转水体/建筑另列"
                       % (cfg["bsi_high"], cfg["bsi_low"]),
            "periods": [val["dates"]["before"], val["dates"]["current"]],
            "unit": unit, "effective_denominator": int(common.sum()), "computed": True,
            "value": round(convert_area(int(reduced.sum()) * px_m2, unit), 6),
            "detail": {
                "new_bare_area": round(convert_area(int(added.sum()) * px_m2, unit), 6),
                "net_reduction_area": round(convert_area(
                    (int(reduced.sum()) - int(added.sum())) * px_m2, unit), 6),
                "to_water_or_built_area": round(convert_area(
                    int(converted.sum()) * px_m2, unit), 6),
            },
            "quality_label": _quality_label(
                int(common.sum()) / max(int(zmask.sum()), 1), cfg), "reason": None}

    # 4 生态质量变化：同模型 RSEI 差，不兼容禁止比
    if "eco_quality_change" in nc:
        out["eco_quality_change"] = blank(
            "eco_quality_change", "生态质量变化", "RSEI(当前) − RSEI(基期)（须同模型）",
            "基期→当前期", "RSEI差值", None)
    else:
        rb, rc = parcel["rsei"].get("before"), parcel["rsei"].get("current")
        if rb is None or rc is None:
            out["eco_quality_change"] = blank(
                "eco_quality_change", "生态质量变化", "RSEI 差（须同模型）",
                "基期→当前期", "RSEI差值", None)
        else:
            rb, rc = np.asarray(rb, float), np.asarray(rc, float)
            m = common & np.isfinite(rb) & np.isfinite(rc)
            out["eco_quality_change"] = {
                "key": "eco_quality_change", "label": "生态质量变化",
                "formula": "RSEI(当前) − RSEI(基期)（同模型/权重/归一化）",
                "periods": [val["dates"]["before"], val["dates"]["current"]],
                "unit": "RSEI差值", "effective_denominator": int(m.sum()),
                "computed": True, "value": _mean(m, rc - rb),
                "detail": {"model": parcel["rsei"].get("model", ""),
                           "weights_fingerprint": parcel["rsei"].get("weights", "")},
                "quality_label": _quality_label(int(m.sum()) / max(int(zmask.sum()), 1), cfg),
                "reason": None}

    # 5 相对恢复水平：与对照区差/比；对照为零不输出比值
    ctrl_fvc = _get(parcel.get("control"), "FVC")
    if "relative_recovery_level" in nc or ctrl_fvc is None:
        out["relative_recovery_level"] = blank(
            "relative_recovery_level", "相对恢复水平",
            "当前均值 − 对照均值；比值=当前/对照（对照为 0 不输出）",
            "当前期 vs 对照", "百分点/无量纲", n_valid)
    else:
        mc = _mean(common, fvc_c)
        cmask = np.isfinite(ctrl_fvc)
        control_mean = round(float(ctrl_fvc[cmask].mean()), 6) if cmask.any() else None
        ratio = None
        if control_mean is not None and abs(control_mean) > 1e-9:
            ratio = round(mc / control_mean, 4)
        out["relative_recovery_level"] = {
            "key": "relative_recovery_level", "label": "相对恢复水平",
            "formula": "当前均值 − 对照均值；比值=当前/对照（对照=0 不输出比值）",
            "periods": [val["dates"]["current"], "外围自然植被对照"],
            "unit": "差值(0~1)/比值", "effective_denominator": n_valid,
            "computed": True,
            "value": ((round(mc - control_mean, 6)
                       if (mc is not None and control_mean is not None) else None)),
            "detail": {"control_mean": control_mean, "ratio": ratio,
                       "ratio_reason": "对照均值为 0，不输出比值" if ratio is None else None},
            "quality_label": q_label, "reason": None}

    # 6 恢复稳定性：有效期数占比 + 连续期数 + 波动；观测不足标证据不足
    series = [s for s in (parcel.get("series") or []) if _get(s, "FVC") is not None]
    means = [_mean(np.ones(shape, bool), s["arrays"]["FVC"]) for s in series]
    valid_means = [v for v in means if v is not None]
    if "recovery_stability" in nc or len(valid_means) < cfg["min_observations"]:
        out["recovery_stability"] = blank(
            "recovery_stability", "恢复稳定性",
            "达标期数/有效期数 + 最长连续达标期数 + 波动(std)",
            "年度序列", "无量纲", len(valid_means))
        out["recovery_stability"]["quality_label"] = "证据不足"
        out["recovery_stability"]["reason"] = (
            "有效观测 %d 期 < 最低 %d 期，证据不足"
            % (len(valid_means), cfg["min_observations"]))
    else:
        meet = [v >= cfg["fvc_recovery"] for v in valid_means]
        longest = cur = 0
        for m in meet:
            cur = cur + 1 if m else 0
            longest = max(longest, cur)
        fluct = round(float(np.std(valid_means, ddof=0)), 6)
        out["recovery_stability"] = {
            "key": "recovery_stability", "label": "恢复稳定性",
            "formula": "达标期数/有效期数 + 最长连续达标期数 + 波动(std)",
            "periods": [_date(s) for s in series], "unit": "无量纲",
            "effective_denominator": len(valid_means), "computed": True,
            "value": {"meet_ratio": round(sum(meet) / len(meet), 4),
                      "longest_consecutive": longest, "fluctuation": fluct},
            "detail": {"valid_observations": len(valid_means),
                       "total_periods": len(series),
                       "meet_sequence": meet},
            "quality_label": "可靠", "reason": None}

    # 7 二次退化面积：曾恢复(达标) 且 后续退化 的交集；需恢复后观测
    if "secondary_degradation_area" in nc or len(series) < 2:
        out["secondary_degradation_area"] = blank(
            "secondary_degradation_area", "二次退化面积",
            "面积(曾FVC>=恢复阈值 且 后续期FVC回落<阈值)", "恢复后序列", unit, None)
    else:
        ever = np.zeros(shape, bool)
        degraded = np.zeros(shape, bool)
        has_recovered = False
        has_post = False
        for s in series:
            f = _get(s, "FVC")
            if f is None:
                continue            # 缺测不得插补成达标
            valid_f = common & np.isfinite(f)
            recovered_now = valid_f & (f >= cfg["fvc_recovery"])
            if has_recovered:
                has_post = True
                degraded |= ever & valid_f & (f < cfg["fvc_recovery"] - cfg["band"])
            ever |= recovered_now
            has_recovered = has_recovered or bool(recovered_now.any())
        if not has_post:
            out["secondary_degradation_area"] = blank(
                "secondary_degradation_area", "二次退化面积",
                "面积(曾恢复且后续退化)", "恢复后序列", unit, None)
            out["secondary_degradation_area"]["reason"] = (
                "缺少恢复后观测期，无法判定二次退化")
        else:
            m2 = int((degraded & common).sum()) * px_m2
            out["secondary_degradation_area"] = {
                "key": "secondary_degradation_area", "label": "二次退化面积",
                "formula": "面积(曾FVC>=%.2f 且 后续FVC<%.2f−波动带) 的交集"
                           % (cfg["fvc_recovery"], cfg["fvc_recovery"]),
                "periods": [_date(s) for s in series], "unit": unit,
                "effective_denominator": int(common.sum()), "computed": True,
                "value": round(convert_area(m2, unit), 6),
                "detail": {"degraded_pixels": int((degraded & common).sum())},
                "quality_label": _quality_label(
                    int(common.sum()) / max(int(zmask.sum()), 1), cfg), "reason": None}

    return {
        "parcel_id": parcel.get("parcel_id", ""),
        "project": parcel.get("project") or parcel.get("project_id", ""),
        "zone_id": parcel.get("zone_id") or parcel.get("parcel_id", ""),
        "scope": parcel.get("scope"),
        "scope_mode": (parcel.get("scope") or {}).get("mode")
        if isinstance(parcel.get("scope"), dict) else None,
        "validation": val, "indicators": out, "unit": unit,
        "disclaimer": M08_DISCLAIMER,
    }


def classify_series(values: list, dates: list | None = None, *, config: dict | None = None,
                    consecutive: int | None = None, min_coverage: float | None = None,
                    season_window: list[int] | None = None) -> dict:
    """M08-04 序列状态识别：持续改善 / 先升后降(二次退化) / 长期稳定 / 波动 / 证据不足。

    values 中的 None 视为缺测，**绝不插补成达标**。缺测比例超过 min_coverage 直接判不可判定。
    season_window: 允许的月份列表（同期窗口）；dates 为 ISO 日期时，窗口外观测不计入。
    """
    cfg = _merge_config(config)
    n_con = int(consecutive if consecutive is not None else cfg["consecutive_periods"])
    cov_min = float(min_coverage if min_coverage is not None else cfg["min_coverage"])
    step, band = cfg["step"], cfg["band"]
    dates = list(dates or [])
    chosen = []
    for i, v in enumerate(values):
        if season_window is not None and i < len(dates) and dates[i]:
            try:
                month = int(str(dates[i])[5:7])
                if month not in season_window:
                    chosen.append(None)
                    continue
            except ValueError:
                pass
        chosen.append(None if v is None else float(v))
    n = len(chosen)
    obs = [(i, v) for i, v in enumerate(chosen) if v is not None]
    evidence = [{"period": dates[i] if i < len(dates) else str(i),
                 "value": v, "note": "有效" if v is not None else "缺测（不插补）"}
                for i, v in enumerate(chosen)]
    coverage = round(len(obs) / n, 4) if n else 0.0
    base = {"coverage": coverage, "evidence": evidence,
            "consecutive_required": n_con, "season_window": season_window}
    if n == 0 or coverage < cov_min:
        return {**base, "status": "缺测不可判定",
                "note": "缺测率超过上限或不满足同期窗口，不得判为达标"}
    seq = [v for _, v in obs]
    if len(seq) < n_con + 1:
        return {**base, "status": "证据不足",
                "note": f"有效期数 {len(seq)} < 连续 {n_con}+1，证据不足"}

    diffs = [b - a for a, b in zip(seq[:-1], seq[1:])]
    # 最长连续上升段 / 下降段（以“转换次数”计）
    up = down = cur_up = cur_down = 0
    for d in diffs:
        if d > step:
            cur_up += 1
            cur_down = 0
            up = max(up, cur_up)
        elif d < -step:
            cur_down += 1
            cur_down = max(cur_down, 1)
            down = max(down, cur_down)
            cur_up = 0
        else:
            cur_up = cur_down = 0
    last = seq[-(n_con + 1):]
    last_diffs = [b - a for a, b in zip(last[:-1], last[1:])]
    if all(d > step for d in last_diffs):
        status = "持续改善"
        note = f"最近 {n_con}+1 期连续上升（每步 > {step}）"
    elif up >= n_con and down >= n_con and seq.index(max(seq)) < len(seq) - 1:
        status = "先升后降（疑似二次退化）"
        note = f"先连续上升 {up} 步、后连续下降 {down} 步，达峰后回落"
    elif max(last) - min(last) <= band and len(last) >= n_con + 1:
        status = "长期稳定"
        note = f"最近 {n_con}+1 期波动 <= {band}，判为稳定"
    elif down >= n_con:
        status = "持续退化"
        note = f"连续下降 {down} 步（每步 > {step}）"
    else:
        status = "波动"
        note = "无连续 %d 期单向变化，判为波动" % n_con
    return {**base, "status": status, "note": note,
            "longest_up_steps": up, "longest_down_steps": down,
            "fluctuation": round(float(np.std(seq, ddof=0)), 6)}


def trend_data(report: dict, parcel: dict | None = None, *, breaks: list[float] | None = None,
               max_map: int = 64) -> dict:
    """M08-03 图表数据：年度趋势曲线、等级面积堆叠图、变化分级图、统计表。

    疑似改善（本模块计算）与已复核改善（parcel["reviewed_periods"]）分列，不混为一谈。
    """
    parcel = parcel or {}
    series = parcel.get("series") or []
    inds = report["indicators"]
    trend_curve = []
    for s in series:
        f = _get(s, "FVC")
        v = _mean(np.ones(f.shape, bool), f) if f is not None else None
        trend_curve.append({"period": _date(s), "value": v,
                            "source": "疑似改善（遥感线索）"})
    reviewed = set(parcel.get("reviewed_periods") or [])
    reviewed_curve = [{"period": x["period"], "value": x["value"],
                       "source": "已复核改善（现场核查）"}
                      for x in trend_curve if x["period"] in reviewed]
    stacks = []
    brks = breaks or [0.2, 0.35, 0.5]
    for s in series:
        f = _get(s, "FVC")
        if f is None:
            stacks.append({"period": _date(s), "grades": []})
            continue
        v = f[np.isfinite(f)]
        idx = np.digitize(v, brks)
        stacks.append({"period": _date(s),
                       "grades": [{"level": i, "pixels": int((idx == i).sum())}
                                  for i in range(len(brks) + 1)]})
    change_map = None
    f_b, f_c = _get(parcel.get("before"), "FVC"), _get(parcel.get("current"), "FVC")
    if f_b is not None and f_c is not None:
        m = np.isfinite(f_b) & np.isfinite(f_c)
        d = np.zeros(f_b.shape, int)
        d[m] = np.digitize((f_c - f_b)[m], [-0.1, 0.0, 0.1]) - 2
        h, w = d.shape
        sy, sx = max(1, h // max_map), max(1, w // max_map)
        change_map = d[::sy, ::sx].tolist()
    table = [{"key": k, "label": v["label"], "value": v["value"],
              "unit": v["unit"], "quality": v["quality_label"],
              "computed": v["computed"]} for k, v in inds.items()]
    return {
        "parcel_id": report["parcel_id"], "trend_curve": trend_curve,
        "reviewed_curve": reviewed_curve, "grade_stacks": stacks,
        "change_grade_map": change_map, "stats_table": table,
        "disclaimer": M08_DISCLAIMER,
    }
