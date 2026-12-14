"""城市/热环境指数：NDBI 不透水面、IBI 建筑用地、UTFVI 城市热岛强度

补的是矿区复垦区常被问到的一类问题：植被恢复了，但地表温度与硬化面积
是否同步改善。三者都与已有 NDBI/NDVI/LST 共用同一批波段，不需要新数据源。

参考：
- NDBI  Zha et al. 2003
- IBI   Xu H. 2008（比值式，非归一化差；归一化差会压低建筑/裸土对比度）
- UTFVI Guha et al. 2020（按景均温归一，无量纲）
"""
import numpy as np

from .common import emit
from .utils import _safe_div, normalized_diff


def run_ndbi(ctx, save: bool = True) -> dict:
    """NDBI = (SWIR1 - NIR) / (SWIR1 + NIR)：值越高硬化/建成区越强"""
    nir, swir1 = ctx.refl("nir"), ctx.refl("swir1")
    arr = np.clip(normalized_diff(swir1, nir), -1, 1).astype(np.float32)
    return emit(ctx, "NDBI", arr, save=save,
                extra={"note": "值越大不透水面/建成区越强；-1~1，0 附近为过渡带"})


def _ibi_xu2008(g, r, n, s1):
    """Xu 2008 原始比值式（本地默认口径）"""
    with np.errstate(invalid="ignore", divide="ignore"):
        a1 = 2 * s1 / (s1 + n)
        a2 = n / (n + r)
        a3 = g / (g + s1)
    return _safe_div(a1, a2 + a3, (a2 + a3) < 1e-6)


def _ibi_asi_v1(g, r, n, s1, L=0.5):
    """ASI v1 三指数归一化式 + 分母趋零保护

    IBI = (NDBI − (SAVI+MNDWI)/2) / (NDBI + (SAVI+MNDWI)/2)

    ⚠ 该式分母在矿区水体/尾矿库场景会系统性趋零（MNDWI 为负抵消 NDBI 为正），
    产生 ±1e5 级的数值爆炸（已用 8 景真实影像验证，见《IBI双口径并行对比验证报告》）。
    保护措施：
      1. |分母|<1e-2 的像元置 NaN（分母 <0.01 即放大 100 倍，结果不可信）；
      2. 统计超上界(>2)饱和比例——饱和说明该场景两口径区分度已丧失。
    两项异常占比都回传，由 run_ibi 写入结果卡显式告警，避免把爆炸/饱和值
    当作有效成果。该口径仅建议在水体占比低的纯城市建成区使用。
    """
    DEN_MIN = 1e-2
    ndbi = _safe_div(s1 - n, s1 + n)
    savi = _safe_div((n - r) * (1 + L), n + r + L)
    mndwi = _safe_div(g - s1, g + s1)
    mid = (savi + mndwi) / 2.0
    den = ndbi + mid
    finite = np.isfinite(den)
    bad = ~finite | (np.abs(den) < DEN_MIN)
    with np.errstate(invalid="ignore", divide="ignore"):
        raw = (ndbi - mid) / den
    # 饱和比例：分母有效像元中原始值超出 [0,2] 的占比
    ok = finite & np.isfinite(raw)
    saturation_pct = float((np.abs(raw[ok]) > 2.0).mean() * 100) if ok.any() else 0.0
    raw[bad | ~np.isfinite(raw)] = np.nan
    out = np.clip(raw, 0.0, 2.0).astype(np.float32)
    denom_pct = float(bad.mean() * 100)
    return out, denom_pct, saturation_pct


def run_ibi(ctx, save: bool = True) -> dict:
    """IBI 建筑用地指数：默认 Xu 2008 比值式，可选 ASI-v1 归一化式。

    默认式值域稳定、适合矿区；ASI-v1 式在矿区水体场景分母趋零，需显式告警。
    """
    p = ctx.p("IBI")
    formula = str(p.get("formula", "xu2008") or "xu2008").lower()
    g, r = ctx.refl("green"), ctx.refl("red")
    n, s1 = ctx.refl("nir"), ctx.refl("swir1")

    extra: dict = {}
    if formula == "asi_v1":
        L = float(p.get("l", 0.5))
        ibi, denom_pct, saturation_pct = _ibi_asi_v1(g, r, n, s1, L)
        formula_note = "ASI v1 归一化式 (NDBI−(SAVI+MNDWI)/2)/(NDBI+(SAVI+MNDWI)/2)"
        extra.update({"formula": formula_note, "l": L,
                      "denominator_nodata_pct": round(denom_pct, 2),
                      "saturation_pct": round(saturation_pct, 2),
                      "note": "ASI-v1 口径，仅适合水体占比低的纯城市建成区；"
                              "分母趋零像元已置 NoData"})
        warn = None
        if denom_pct > 0.5:
            warn = (f"ASI-v1 口径下 {denom_pct:.1f}% 像元分母趋零"
                    "（|NDBI+(SAVI+MNDWI)/2|<0.01）已置 NoData——"
                    "该场景（多水体/尾矿库）不适用此口径，请改用默认 Xu 2008 比值式")
        elif saturation_pct > 20:
            warn = (f"ASI-v1 口径下 {saturation_pct:.1f}% 有效像元超出 [0,2] 被截断，"
                    "结果已丧失区分度；该场景不适用此口径，请改用默认 Xu 2008 比值式")
        if warn:
            extra["warning"] = warn
            extra.setdefault("notes", []).append(warn)
    else:
        ibi = _ibi_xu2008(g, r, n, s1)
        if formula != "xu2008":
            extra["notes"] = [f"未知口径 {formula}，已回退默认 Xu 2008 比值式"]
        extra.update({"formula": "Xu 2008 比值式",
                      "note": "值越大建筑用地越集中；0 附近为植被/水体"})

    ibi = ibi.astype(np.float32)
    v = ibi[np.isfinite(ibi)]
    clipped = float((v > 2.0).mean() * 100) if v.size else 0.0
    out = np.clip(ibi, 0.0, 2.0)
    out[~np.isfinite(ibi)] = np.nan
    extra["clipped_pct"] = round(clipped, 2)
    if clipped > 0.5 and "warning" not in extra:
        extra["warning"] = (f"{clipped:.1f}% 的像元超过 2.0 被截断，"
                            "该区域建筑极密集，建议结合 NDBI 判读")
    return emit(ctx, "IBI", out, save=save, extra=extra)


def run_utfvi(ctx, save: bool = True) -> dict:
    """UTFVI = (LST - LST_mean) / LST：城市热岛强度（无量纲）

    LST 用开尔文。按本景有效像元均温归一，因此**不同景的 UTFVI 不能直接比大小**
    （各自的 LST_mean 不同）——跨期对比应改用 LST 距平或固定基准均温。
    """
    lst = ctx.st()
    if not np.isfinite(lst).any():
        raise ctx.st_nodata_error()
    v = lst[np.isfinite(lst)]
    mean_k = float(v.mean())
    if mean_k <= 0:
        raise RuntimeError(f"地表温度均值异常（{mean_k:.2f} K），无法计算 UTFVI")
    arr = ((lst - mean_k) / lst).astype(np.float32)
    extra = {
        "lst_mean_k": round(mean_k, 2),
        "note": "值越大热岛效应越强；经验分级：<0 优 / 0–0.005 良 / "
                "0.005–0.01 中 / 0.01–0.015 较差 / 0.015–0.02 差 / >0.02 极差",
        "cross_scene_caveat": "按本景均温归一，跨景数值不可直接比较",
    }
    return emit(ctx, "UTFVI", arr, save=save, extra=extra)
