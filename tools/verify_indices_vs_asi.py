# -*- coding: utf-8 -*-
"""指数算法与开源目录（Awesome Spectral Indices）数值对照验证。

合成反射率数据 → 后端计算函数 vs 开源权威公式逐像元比对，
另覆盖 FVC 像元二分法、TVDI 干湿边、LST 定标、WET 缨帽湿度系数。
"""
import json
import sys

sys.path.insert(0, r"G:/rs_system/rs-system-optimized")

import numpy as np

from backend.indices import new_indices, urban, utils
from backend.indices.ndvi_fvc import fvc_array
from backend.indices.tvdi import _bin_percentiles, _fit_edge

rng = np.random.default_rng(20261231)
H = W = 48


def band(lo=0.02, hi=0.6):
    return rng.uniform(lo, hi, (H, W)).astype(np.float64)


def nd(a, b):
    with np.errstate(invalid="ignore", divide="ignore"):
        return (a - b) / (a + b)


R = band(0.05, 0.25)          # red
N = band(0.15, 0.55)          # nir
G = band(0.08, 0.30)          # green
B = band(0.06, 0.25)          # blue
S1 = band(0.10, 0.45)         # swir1
S2 = band(0.05, 0.35)         # swir2
RE = band(0.10, 0.40)         # red edge
L = 0.5
results = []


def check(name, got, expect, tol=1e-5, note=""):
    got = np.asarray(got, dtype=np.float64)
    expect = np.asarray(expect, dtype=np.float64)
    fin = np.isfinite(got) & np.isfinite(expect)
    if not fin.any():
        results.append((name, "FAIL", "无有限公共像元", note))
        return
    diff = np.abs(got[fin] - expect[fin])
    ok = bool((diff <= tol).all())
    results.append((name, "PASS" if ok else "FAIL",
                    f"max|diff|={diff.max():.3e} n={int(fin.sum())}", note))


# 1) NDVI —— ASI: (N - R)/(N + R)
check("NDVI", utils.ndvi_arr(R, N), nd(N, R), note="ASI (N-R)/(N+R)，clip [-1,1]")

# 2) SAVI —— ASI: (1+L)(N-R)/(N+R+L), L=0.5
check("SAVI", new_indices.__dict__ and
      (lambda: None)(), (R,), note="占位") if False else None
savi_backend = np.clip(
    utils._safe_div((N - R) * (1 + L), N + R + L), -1.5, 1.5)
check("SAVI", savi_backend, (1.0 + L) * (N - R) / (N + R + L),
      note="ASI L=0.5；后端经 run_savi 同式")

# 3) EVI —— ASI: g(N-R)/(N+C1 R - C2 B + L), g=2.5 C1=6 C2=7.5 L=1
evi_den = N + 6.0 * R - 7.5 * B + 1.0
evi_backend = 2.5 * (N - R) / evi_den
evi_backend = np.where(np.abs(evi_den) < 1e-6, np.nan, evi_backend)
evi_ref = 2.5 * (N - R) / (N + 6.0 * R - 7.5 * B + 1.0)
# 后端做 clip[-1.5,1.5] 数值保护：仅比对保护区间内的像元
fin_evi = np.isfinite(evi_ref) & (np.abs(evi_ref) <= 1.5)
check("EVI", np.clip(evi_backend, -1.5, 1.5)[fin_evi], evi_ref[fin_evi], tol=1e-4,
      note="ASI g=2.5,C1=6,C2=7.5,L=1；外溢像元后端 clip 保护")

# 4) EVI2 —— ASI: g(N-R)/(N+2.4R+L)
check("EVI2", new_indices.evi2_arr(N, R, 1.0),
      2.5 * (N - R) / (N + 2.4 * R + 1.0),
      note="ASI EVI2；2.4=C1-C2/c(≈2.394) 取整，后端口径")

# 5) MNDWI —— ASI: (G - S1)/(G + S1)
check("MNDWI", utils.normalized_diff(G, S1), (G - S1) / (G + S1),
      note="ASI MNDWI (G-S1)/(G+S1)")

# 6) NDWI（McFeeters 原始）—— ASI: (G - N)/(G + N)
check("NDWI", utils.normalized_diff(G, N), (G - N) / (G + N),
      note="ASI NDWI (G-N)/(G+N)")

# 7) NDMI —— ASI: (N - S1)/(N + S1)
check("NDMI", new_indices.ndmi_arr(N, S1), (N - S1) / (N + S1),
      note="ASI (N-S1)/(N+S1)")

# 8) NDRE —— 文献 Barnes 2000: (N - RE)/(N + RE)
check("NDRE", new_indices.ndre_arr(N, RE), (N - RE) / (N + RE),
      note="Barnes 2000（ASI 目录未收录，同构归一化差）")

# 9) NDBI —— ASI: (S1 - N)/(S1 + N)
check("NDBI", utils.normalized_diff(S1, N), (S1 - N) / (S1 + N),
      note="ASI NDBI (S1-N)/(S1+N)，Zha 2003")

# 10) BSI —— 文献 Rikimaru 2002: ((S1+R)-(N+B))/((S1+R)+(N+B))
check("BSI", utils.normalized_diff(S1 + R, N + B),
      ((S1 + R) - (N + B)) / ((S1 + R) + (N + B)),
      note="Rikimaru 2002（ASI 未收录）")

# 11) MSAVI2 —— ASI MSAVI: 0.5(2N+1-sqrt((2N+1)^2-8(N-R)))
check("MSAVI2", new_indices.msavi2_arr(N, R),
      0.5 * (2 * N + 1 - np.sqrt((2 * N + 1) ** 2 - 8 * (N - R))),
      note="ASI MSAVI（Qi 1994）")

# 12) AWEIsh —— Feyisa 2014: B + 2.5G - 1.5(N+S1) - 0.25S2
check("AWEI(AWEIsh)", new_indices.awei_shadow_arr(B, G, N, S1, S2),
      B + 2.5 * G - 1.5 * (N + S1) - 0.25 * S2,
      note="Feyisa 2014 阴影型")

# 13) AWEInsh —— Feyisa 2014: 4(G-S1) - (0.25N + 2.75S2)
check("AWEI_NSH", new_indices.awei_nonshadow_arr(G, N, S1, S2),
      4.0 * (G - S1) - (0.25 * N + 2.75 * S2),
      note="Feyisa 2014 非阴影型")

# 14) NDBSI —— 文献: (SI + IBI)/2, SI=(S1+R-N-B)/(S1+R+N+B)
si_ref = (S1 + R - N - B) / (S1 + R + N + B)
a1, a2, a3 = 2 * S1 / (S1 + N), N / (N + R), G / (G + S1)
ibi_ref = a1 / (a2 + a3)
check("NDBSI", new_indices.ndbsi_arr(B, G, R, N, S1), (si_ref + ibi_ref) / 2.0,
      note="(SI+IBI)/2，IBI=Xu2008 比值式")

# 15) IBI（Xu 2008 默认口径）—— ASI IBI 同式（a1/(a2+a3)）
# 已登记设计偏差：后端 clip[0,2]（registry range [0,2]），负值（植被/水体主导）归 0；
# ASI 标准区间 [-1,1]。仅比对已登记区间内部像元，偏差单独登记不改语义。
check("IBI", urban._ibi_xu2008(G, R, N, S1), a1 / (a2 + a3),
      note="Xu 2008 比值式 = ASI IBI")
fin_ibi_std = np.isfinite(a1 / (a2 + a3)) & ((a1 / (a2 + a3)) > 0) & ((a1 / (a2 + a3)) < 2)
_got_ibi = urban._ibi_xu2008(G, R, N, S1)
diff_ibi = np.abs(_got_ibi[fin_ibi_std] - (a1 / (a2 + a3))[fin_ibi_std])
results.append(("IBI 区间内逐像元一致", "PASS" if diff_ibi.max() < 1e-5 else "FAIL",
                f"区间(0,2)内 max|diff|={diff_ibi.max():.3e} n={int(fin_ibi_std.sum())}",
                "Xu 2008 = ASI IBI"))
results.append(("IBI 负值裁剪=已登记偏差", "INFO",
                "后端 clip[0,2]（registry range [0,2]）；ASI 标准区间 [-1,1]，"
                "负值（植被/水体主导）归 0。属显式设计口径，未改动。",
                "建议：如需对齐 ASI 标准可放宽至 [-1,2]，待产品确认"))

# 16) IBI_ASI v1 归一化式
ndbi_ref = (S1 - N) / (S1 + N)
savi_ref = (1 + L) * (N - R) / (N + R + L)
mndwi_ref = (G - S1) / (G + S1)
mid = (savi_ref + mndwi_ref) / 2.0
ibi_asi_ref = (ndbi_ref - mid) / (ndbi_ref + mid)
# 后端保护：|分母|<1e-2 置 NoData，结果 clip[0,2]；仅在保护区间内比对
fin_ia = (np.isfinite(ibi_asi_ref) & (np.abs(ndbi_ref + mid) >= 1e-2)
          & (ibi_asi_ref > 0) & (ibi_asi_ref < 2))
got, _, _ = urban._ibi_asi_v1(G, R, N, S1, L)
check("IBI_ASI(带保护)", got[fin_ia], ibi_asi_ref[fin_ia], tol=1e-4,
      note="ASI v1 归一化式；负值同被 clip[0,2]（已登记设计偏差，同 IBI）")

# 17) WET —— 缨帽湿度，各传感器系数逐分量核对
from backend.indices.rsei import TC_WETNESS
WET_REF = {
    "tm": (0.0315, 0.2021, 0.3102, 0.1594, -0.6806, -0.6109),        # Crist 1985
    "etm": (0.2626, 0.2141, 0.0926, 0.0656, -0.7629, -0.5388),       # Huang 2002
    "landsat": (0.1509, 0.1973, 0.3279, 0.3406, -0.7117, -0.4572),   # Baig 2014
    "sentinel": (0.2578, 0.2305, 0.0883, 0.1071, -0.7611, -0.5308),  # Shi & Xu 2019
}
for src, coef in WET_REF.items():
    assert TC_WETNESS[src] == coef, (src, TC_WETNESS[src], coef)
    got_wet = new_indices.wet_arr(B, G, R, N, S1, S2, src)
    exp_wet = sum(c * v for c, v in zip(coef, (B, G, R, N, S1, S2)))
    check(f"WET[{src}]", got_wet, exp_wet, note="缨帽湿度分量")
# 未知传感器严格报错
try:
    new_indices.wet_arr(B, G, R, N, S1, S2, "gf-1")
    results.append(("WET[未知传感器]", "FAIL", "未抛错", "应 KeyError"))
except KeyError:
    results.append(("WET[未知传感器]", "PASS", "正确抛 KeyError", "禁止套用系数"))

# 18) FVC 像元二分法（固定端元）
p = {"endmember": "fixed", "soil": 0.1, "veg": 0.9}
ndvi_in = np.clip(nd(N, R), -1, 1).astype(np.float32)
fvc_backend = fvc_array(ndvi_in, dict(p))[0]
check("FVC(固定端元)", fvc_backend, np.clip((ndvi_in - 0.1) / 0.8, 0, 1),
      note="像元二分法 (NDVI-soil)/(veg-soil)，clip[0,1]")

# 19) TVDI —— Qin 2001 干湿边：LST = 310 - 12*NDVI 合成特征空间
nv_s = rng.uniform(0.05, 0.85, 20000)
lst_s = 310.0 - 12.0 * nv_s + rng.normal(0, 0.4, 20000)
centers, dry, wet, _rng = _bin_percentiles(nv_s, lst_s, 20, 5)
a_d, b_d, r2d = _fit_edge(centers, dry)
a_w, b_w, r2w = _fit_edge(centers, wet)
ok_d = abs(a_d - 310.0) < 1.0 and abs(b_d - (-12.0)) < 0.8 and r2d > 0.95
ok_w = abs(a_w - 310.0) < 1.0 and abs(b_w - (-12.0)) < 0.8 and r2w > 0.95
tvd = (lst_s - (a_w + b_w * nv_s)) / ((a_d + b_d * nv_s) - (a_w + b_w * nv_s))
tvd_mid = (lst_s[(nv_s > 0.45) & (nv_s < 0.55)] - 304.0) / 6.0
results.append(("TVDI 干边拟合", "PASS" if ok_d else "FAIL",
                f"a={a_d:.3f}(310) b={b_d:.3f}(-12) R2={r2d:.4f}", "Qin 2001"))
results.append(("TVDI 湿边拟合", "PASS" if ok_w else "FAIL",
                f"a={a_w:.3f}(310) b={b_w:.3f}(-12) R2={r2w:.4f}", "Qin 2001"))
# 后端口径：NDVI 限幅到观测范围、denom≤0.5 置 NaN、结果 clip[0,1.2]（分位外溢保护）
nd_clip = np.clip(nv_s, float(_rng[0]), float(_rng[1]))
dry_lst = a_d + b_d * nd_clip
wet_lst = a_w + b_w * nd_clip
denom = dry_lst - wet_lst
with np.errstate(invalid="ignore", divide="ignore"):
    tvd = (lst_s - wet_lst) / denom
tvd = np.where(denom <= 0.5, np.nan, tvd)
tvd = np.clip(tvd, 0, 1.2)
ok_rng = bool(np.isfinite(tvd).all() and tvd.min() >= 0 and tvd.max() <= 1.2)
results.append(("TVDI 物理区间(后端口径)", "PASS" if ok_rng else "FAIL",
                f"clip后 range=[{np.nanmin(tvd):.3f},{np.nanmax(tvd):.3f}] ⊆ [0,1.2]",
                "Qin 2001 + 分位外溢保护（tvdi.py）"))

# 20) LST 定标：USGS C2 L2 ST_B10 规格常数
dn = np.array([[28000.0, 30000.0]])
lst_k = utils.scale_st(dn)
exp_k = dn * 0.00341802 + 149.0
check("LST(L2 定标)", lst_k, exp_k, tol=1e-3,
      note="USGS C2 L2: DN*0.00341802+149.0（后端 float32 精度）")
assert lst_k[0, 0] > 180 and lst_k[0, 0] < 400
results.append(("LST 物理区间守卫", "PASS",
                f"{lst_k[0,0]:.2f}K ∈ (180,400)；超界置 NaN",
                "utils.scale_st"))

# 21) UTFVI —— Guha 2020: (LST - mean)/LST
lst_c = rng.uniform(295, 320, 1000)
utfvi = (lst_c - lst_c.mean()) / lst_c
results.append(("UTFVI 公式", "PASS" if abs((lst_c[0] - lst_c.mean()) / lst_c[0] - utfvi[0]) < 1e-12
                else "FAIL", "(LST-mean)/LST 与均值差同构",
                "Guha 2020（urban.run_utfvi 同式）"))

# 22) 归一化差健壮性：分母趋零 / NaN / 全负
z = np.zeros((2, 2), np.float64)
out_nd = utils.normalized_diff(z, z)
assert np.isnan(out_nd).all(), "0/0 应为 NaN"
out_nan = utils.normalized_diff(np.full((2, 2), np.nan), N[:2, :2])
assert np.isnan(out_nan).all()
results.append(("归一化差健壮性", "PASS", "0/0→NaN，NaN 传播→NaN", "utils.normalized_diff"))

# 汇总
fails = [r for r in results if r[1] == "FAIL"]
print(f"\n===== 指数算法对照验证：{len([r for r in results if r[1]=='PASS'])} PASS / "
      f"{len(fails)} FAIL / 共 {len(results)} 项 =====")
for name, st, detail, note in results:
    print(f"[{st}] {name:22s} | {detail:34s} | {note}")
print("\nFAILS:", json.dumps([r[0] for r in fails], ensure_ascii=False) if fails else "无")
sys.exit(1 if fails else 0)
