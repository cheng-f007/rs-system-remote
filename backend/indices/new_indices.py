"""V1.4 新增指数与公式变体入口。

六个新指数：NDMI / MSAVI2 / NDRE / AWEI / NDBSI / WET。
三个公式变体独立入口：EVI2 / MNDWI / IBI_ASI（M04-02 文件隔离）。

设计约束：
- 所有输入均为已定标反射率（B/G/R/N/RE/S1/S2），无效像元 NaN，真实 0 保留。
- 统一复用 utils._safe_div / normalized_diff，不静默把 NoData 当 0。
- AWEI 禁止裁切到 [-1,1]；MSAVI2 记录浮点舍入容差；NDRE 记录波段与分辨率；
  WET 复用 rsei.TC_WETNESS，未知传感器严格报错（禁止套用其他系数）。
"""
import numpy as np

from . import ndvi_fvc, registry, urban, water_soil
from .common import emit
from .rsei import TC_WETNESS, TC_WETNESS_REF
from .utils import _safe_div, normalized_diff

# MSAVI2 根号内浮点舍入容差：disc ∈ [-TOL, 0) 视为 0，disc < -TOL 判无效。
MSAVI2_ROUNDING_TOL = 1e-6

# NDRE 常用传感器波段/分辨率说明（B8A 为窄近红外 20m，B05 为红边 20m）
NDRE_BAND_NOTES = {
    "sentinel": {"nir2": "B8A 窄近红外 20m（NDRE 首选，与红边同分辨率）",
                 "nir": "B8 宽近红外 10m（B8A 缺失时回退，跨分辨率由网格对齐重采样）",
                 "re": "B05 红边 20m"},
    "landsat": {"nir": "B5 30m（Landsat 无专用红边，RE 需外部提供）",
                "re": "无原生红边波段"},
}

# WET 系数顺序 (B, G, R, N, S1, S2)，与 rsei.TC_WETNESS 完全一致
WET_BAND_ORDER = ("blue", "green", "red", "nir", "swir1", "swir2")


# ---------------- 纯数组公式（可独立测试） ----------------
def ndmi_arr(nir: np.ndarray, swir1: np.ndarray) -> np.ndarray:
    """NDMI = (N - S1) / (N + S1)；N=0.6,S1=0.2 时必须为 0.5。"""
    return normalized_diff(nir, swir1).astype(np.float32)


def msavi2_arr(nir: np.ndarray, red: np.ndarray,
               tol: float = MSAVI2_ROUNDING_TOL) -> np.ndarray:
    """MSAVI2 = (2N+1 - sqrt((2N+1)^2 - 8(N-R))) / 2。

    根号内明显为负（disc < -tol）置 NaN；[-tol, 0) 视为浮点舍入误差钳到 0。
    """
    n = np.asarray(nir, dtype=np.float64)
    r = np.asarray(red, dtype=np.float64)
    t = 2.0 * n + 1.0
    disc = t * t - 8.0 * (n - r)
    bad = disc < -tol
    disc = np.where((disc < 0.0) & ~bad, 0.0, disc)
    with np.errstate(invalid="ignore"):
        out = (t - np.sqrt(disc)) / 2.0
    out = np.where(bad | ~np.isfinite(out), np.nan, out)
    return out.astype(np.float32)


def ndre_arr(nir: np.ndarray, re: np.ndarray) -> np.ndarray:
    """NDRE = (N - RE) / (N + RE)。"""
    return normalized_diff(nir, re).astype(np.float32)


def awei_shadow_arr(b, g, n, s1, s2) -> np.ndarray:
    """阴影型 AWEIsh = B + 2.5G - 1.5(N+S1) - 0.25S2（不裁切）。"""
    return (b + 2.5 * g - 1.5 * (n + s1) - 0.25 * s2).astype(np.float32)


def awei_nonshadow_arr(g, n, s1, s2) -> np.ndarray:
    """非阴影型 AWEInsh = 4(G-S1) - (0.25N + 2.75S2)（不裁切）。"""
    return (4.0 * (g - s1) - (0.25 * n + 2.75 * s2)).astype(np.float32)


def si_arr(s1, r, n, b) -> np.ndarray:
    """裸土指数 SI = (S1+R-N-B) / (S1+R+N+B)。"""
    return normalized_diff(s1 + r, n + b)


def ndbsi_arr(b, g, r, n, s1) -> np.ndarray:
    """NDBSI = (SI + IBI) / 2；IBI 与 rsei._ndbsi 内部 Xu2008 口径逐像元一致。"""
    si = normalized_diff(s1 + r, n + b)
    with np.errstate(invalid="ignore", divide="ignore"):
        a1 = 2 * s1 / (s1 + n)
        a2 = n / (n + r)
        a3 = g / (g + s1)
    ibi = _safe_div(a1, a2 + a3, (a2 + a3) < 1e-6)
    out = (si + ibi) / 2.0
    out = np.where(np.isfinite(out), out, np.nan)
    return out.astype(np.float32)


def wet_arr(b, g, r, n, s1, s2, source: str) -> np.ndarray:
    """WET = [B,G,R,N,S1,S2] · TC_WETNESS[source]。

    未知传感器严格抛错：禁止静默套用 landsat/sentinel 任一现有系数。
    """
    if source not in TC_WETNESS:
        raise KeyError(
            f"未知传感器 {source!r}，无 WET/缨帽湿度系数；"
            f"已知传感器：{', '.join(sorted(TC_WETNESS))}。"
            "禁止套用其他传感器系数，请确认场景数据源。")
    c = TC_WETNESS[source]
    out = (c[0] * b + c[1] * g + c[2] * r +
           c[3] * n + c[4] * s1 + c[5] * s2)
    return np.where(np.isfinite(out), out, np.nan).astype(np.float32)


def evi2_arr(nir: np.ndarray, red: np.ndarray, L: float = 1.0) -> np.ndarray:
    """EVI2 = 2.5(N-R)/(N+2.4R+L)，免蓝波段。"""
    den = nir + 2.4 * red + L
    with np.errstate(invalid="ignore", divide="ignore"):
        out = 2.5 * (nir - red) / den
    bad = (np.abs(den) < 1e-6) | ~np.isfinite(out)
    out = np.where(bad, np.nan, out)
    return out.astype(np.float32)


# ---------------- Runner（供 pipeline.RUNNERS 注册） ----------------
def run_ndmi(ctx, save: bool = True) -> dict:
    arr = ndmi_arr(ctx.refl("nir"), ctx.refl("swir1"))
    return emit(ctx, "NDMI", arr, save=save,
                extra={"formula": "(NIR - SWIR1) / (NIR + SWIR1)",
                       "note": "与 NDWI(G-NIR)/MNDWI(G-SWIR1) 独立命名："
                               "NDMI 反映植被/地表水分，非水体提取"})


def run_msavi2(ctx, save: bool = True) -> dict:
    arr = msavi2_arr(ctx.refl("nir"), ctx.refl("red"))
    return emit(ctx, "MSAVI2", arr, save=save,
                extra={"formula": "(2N+1-sqrt((2N+1)^2-8(N-R)))/2",
                       "rounding_tol": MSAVI2_ROUNDING_TOL,
                       "note": f"根号内 < -{MSAVI2_ROUNDING_TOL:g} 置 NoData；"
                               f"[-{MSAVI2_ROUNDING_TOL:g},0) 按浮点舍入钳 0"})


def _has_band(ctx, key: str) -> bool:
    """判断上下文是否具备某逻辑波段。

    真实 SceneCtx.paths 是 {波段: 文件路径}；测试替身可能是波段名集合。
    两类都支持，避免因容器类型不同而误判回退。
    """
    paths = getattr(ctx, "paths", None)
    if paths is None:
        return False
    if isinstance(paths, dict):
        return bool(paths.get(key))
    try:
        return key in paths
    except TypeError:
        return False


def run_ndre(ctx, save: bool = True) -> dict:
    # 近红外优先取 B8A（逻辑波段 nir2，20m，与红边同分辨率）；缺失时回退 B8（nir）。
    # 回退必须显式写入结果 extra，不能静默：两者光谱响应不同，NDRE 数值不可互换。
    n_key = "nir2" if _has_band(ctx, "nir2") else "nir"
    nir, re = ctx.refl(n_key), ctx.refl("re")
    notes = NDRE_BAND_NOTES.get(ctx.source, NDRE_BAND_NOTES["sentinel"])
    fallback = "" if n_key == "nir2" else (
        "；本景无 B8A（nir2），已回退使用宽近红外 B8（nir），与红边跨分辨率对齐")
    return emit(ctx, "NDRE", ndre_arr(nir, re), save=save,
                extra={"formula": "(N - RE) / (N + RE)",
                       "bands_used": {"N": n_key, "RE": "re"},
                       "band_resolution": notes,
                       "nir_fallback": n_key != "nir2",
                       "note": "推荐 N=B8A(20m)/RE=B05(20m)" + fallback +
                               "；实际波段与分辨率见 band_resolution"})


def _awei_base(ctx, formula: str, save: bool = True) -> dict:
    """按指定口径（shadow / non_shadow）计算 AWEI；不裁切到 [-1,1]。"""
    formula = str(formula or "shadow").lower()
    b, g = ctx.refl("blue"), ctx.refl("green")
    n, s1, s2 = ctx.refl("nir"), ctx.refl("swir1"), ctx.refl("swir2")
    if formula == "non_shadow":
        arr = awei_nonshadow_arr(g, n, s1, s2)
        formula_note = "非阴影型 AWEInsh = 4(G-S1) - (0.25N + 2.75S2)"
    else:
        formula_note_extra = ""
        if formula != "shadow":
            formula_note_extra = f"；未知口径 {formula} 已回退阴影型"
        arr = awei_shadow_arr(b, g, n, s1, s2)
        formula_note = "阴影型 AWEIsh = B + 2.5G - 1.5(N+S1) - 0.25S2" + formula_note_extra
    return emit(ctx, "AWEI", arr, save=save,
                extra={"formula": formula_note, "formula_id": formula,
                       "note": "按 Feyisa 2014 原始线性组合输出，未裁切到 [-1,1]"
                               "（裁切会破坏阴影/非阴影的区分度）"})


def run_awei(ctx, save: bool = True) -> dict:
    """AWEI 阴影型入口；若参数选非阴影型则自动改挂独立入口 AWEI_NSH。"""
    p = ctx.p("AWEI")
    formula = str(p.get("formula", "shadow") or "shadow").lower()
    if formula == "non_shadow":
        registry.ensure_variant_spec("AWEI", p)
        return _reemit(ctx, "AWEI_NSH", _awei_base(ctx, "non_shadow", save=False), save)
    return _awei_base(ctx, formula, save=save)


def run_awei_nsh(ctx, save: bool = True) -> dict:
    """AWEI 非阴影型独立入口（AWEI_NSH）：强制 non_shadow 并独立目录/导出。"""
    registry.ensure_variant_spec("AWEI", {"formula": "non_shadow"})
    return _reemit(ctx, "AWEI_NSH", _awei_base(ctx, "non_shadow", save=False), save)


def run_ndbsi(ctx, save: bool = True) -> dict:
    b, g = ctx.refl("blue"), ctx.refl("green")
    r, n, s1 = ctx.refl("red"), ctx.refl("nir"), ctx.refl("swir1")
    return emit(ctx, "NDBSI", ndbsi_arr(b, g, r, n, s1), save=save,
                extra={"formula": "(SI+IBI)/2；SI=(S1+R-N-B)/(S1+R+N+B)",
                       "ibi_formula": "Xu 2008 比值式（与 rsei._ndbsi 内部口径一致）",
                       "note": "逐像元与 RSEI 干度分量相同，便于单独制图/统计"})


def run_wet(ctx, save: bool = True) -> dict:
    bands = [ctx.refl(k) for k in WET_BAND_ORDER]
    arr = wet_arr(*bands, ctx.source)
    c = TC_WETNESS[ctx.source]
    return emit(ctx, "WET", arr, save=save,
                extra={"formula": "[B,G,R,N,S1,S2] · TC_WETNESS",
                       "band_order": list(WET_BAND_ORDER),
                       "coefficients": list(c),
                       "coeff_reference": TC_WETNESS_REF[ctx.source],
                       "sensor": ctx.source,
                       "note": f"复用 RSEI 缨帽湿度系数（{TC_WETNESS_REF[ctx.source]}）；"
                               "未知传感器直接报错，不套用其他系数"})


# ---------------- 公式变体独立入口（M04-02） ----------------
def run_evi2(ctx, save: bool = True) -> dict:
    """EVI 两波段变体：免蓝波段，输出到独立 EVI2 文件/统计。"""
    arr = evi2_arr(ctx.refl("nir"), ctx.refl("red"), 1.0)
    return emit(ctx, "EVI2", arr, save=save,
                extra={"formula": "EVI2 = 2.5(N-R)/(N+2.4R+1.0)",
                       "variant_of": "EVI", "formula_id": "evi2",
                       "note": "两波段免蓝；与 EVI 三波段式数值不等价，独立成图"})


def run_mndwi(ctx, save: bool = True) -> dict:
    """NDWI 的 SWIR1 变体：输出到独立 MNDWI 文件/统计。"""
    arr = normalized_diff(ctx.refl("green"), ctx.refl("swir1")).astype(np.float32)
    return emit(ctx, "MNDWI", arr, save=save,
                extra={"formula": "MNDWI = (GREEN - SWIR1) / (GREEN + SWIR1)",
                       "variant_of": "NDWI", "formula_id": "mndwi",
                       "note": "Xu 2006 改进式，抑制建筑/裸土噪声；与 NDWI 独立成图"})


def run_ibi_asi(ctx, save: bool = True) -> dict:
    """IBI 的 ASI-v1 变体：归一化式，输出到独立 IBI_ASI 文件/统计。"""
    g, r = ctx.refl("green"), ctx.refl("red")
    n, s1 = ctx.refl("nir"), ctx.refl("swir1")
    ibi, denom_pct, saturation_pct = urban._ibi_asi_v1(g, r, n, s1, 0.5)
    extra = {"formula": "ASI v1 归一化式 (NDBI-(SAVI+MNDWI)/2)/(NDBI+(SAVI+MNDWI)/2)",
             "variant_of": "IBI", "formula_id": "asi_v1",
             "denominator_nodata_pct": round(denom_pct, 2),
             "saturation_pct": round(saturation_pct, 2),
             "note": "分母趋零像元已置 NoData；仅适合水体占比低的纯城市建成区"}
    if denom_pct > 0.5:
        warn = (f"ASI-v1 口径下 {denom_pct:.1f}% 像元分母趋零已置 NoData——"
                "多水体/尾矿库场景不适用，请改用默认 Xu 2008 比值式")
        extra["warning"] = warn
        extra.setdefault("notes", []).append(warn)
    return emit(ctx, "IBI_ASI", ibi, save=save, extra=extra)


def _reemit(ctx, out_name: str, base_info: dict, save: bool) -> dict:
    """把基础 runner 的结果改挂到变体入口名下（文件/图例/统计隔离）。"""
    extra = dict(base_info.get("extra") or {})
    extra.setdefault("base_formula_entry", base_info.get("index"))
    if not save:
        return {"scene_id": ctx.scene["scene_id"], "index": out_name,
                "stats": base_info["stats"], "arr": base_info["arr"],
                "extra": extra}
    return emit(ctx, out_name, base_info["arr"], extra=extra)


def _run_variant(ctx, base_index: str, base_runner, save: bool) -> dict:
    """默认公式走原入口（零回归）；非默认公式改挂独立变体入口。"""
    name = registry.output_name(base_index, ctx.p(base_index))
    if name == base_index:
        return base_runner(ctx, save=save)
    registry.ensure_variant_spec(base_index, ctx.p(base_index))
    return _reemit(ctx, name, base_runner(ctx, save=False), save)


def run_evi_variant(ctx, save: bool = True) -> dict:
    return _run_variant(ctx, "EVI", ndvi_fvc.run_evi, save)


def run_ndwi_variant(ctx, save: bool = True) -> dict:
    return _run_variant(ctx, "NDWI", water_soil.run_ndwi, save)


def run_ibi_variant(ctx, save: bool = True) -> dict:
    return _run_variant(ctx, "IBI", urban.run_ibi, save)
