# -*- coding: utf-8 -*-
"""IBI 双口径并行对比验证（真实场景 / 不改生产实现）。

背景
----
本地 run_ibi 采用 Xu 2008 比值式；awesome-spectral-indices v1 目录对同一篇
Xu 2008 文献给出的是三指数归一化组合式。两者数值上并不等价，须用真实影像
判定差异幅度与空间一致性，再决定是否替换生产口径。

本脚本只读真实场景，用 SceneCtx 完成定标/大气校正，在同一批有效像元上并行
计算两种口径，输出：
  1) 逐场景统计量（均值/标准差/分位/值域/异常值占比）
  2) 逐像元一致性（Pearson/Spearman、平均绝对差、符号一致率）
  3) 分级一致性（按 registry 的 [0,2] 截断分 5 级，交叉表 + Kappa）
  4) 建筑热点重合度（两种口径各自 Top 10% 的 IoU）

用法
----
  python tools/verify_ibi_dual.py                # 全部 8 景，中心 2048² 窗口
  python tools/verify_ibi_dual.py --window 1024  # 指定窗口边长
  python tools/verify_ibi_dual.py --limit 3      # 只跑前 3 景（快速自检）

说明：本脚本不改变任何生产代码与结果，仅用于口径选型取证。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.indices import pipeline as P  # noqa: E402
from backend.indices.utils import _safe_div  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SCENES_JSON = os.path.join(DATA_DIR, "scenes.json")


def ibi_local(g: np.ndarray, r: np.ndarray, n: np.ndarray, s1: np.ndarray) -> np.ndarray:
    """本地口径：Xu 2008 比值式（与 backend/indices/urban.py::run_ibi 一致）"""
    with np.errstate(invalid="ignore", divide="ignore"):
        a1 = 2 * s1 / (s1 + n)
        a2 = n / (n + r)
        a3 = g / (g + s1)
    out = _safe_div(a1, a2 + a3, (a2 + a3) < 1e-6)
    return np.clip(out, 0.0, 2.0)


def ibi_v1(g: np.ndarray, r: np.ndarray, n: np.ndarray, s1: np.ndarray,
           L: float = 0.5) -> np.ndarray:
    """ASI v1 口径：(NDBI - (SAVI + MNDWI)/2) / (NDBI + (SAVI + MNDWI)/2)

    其中 SAVI=(N-R)(1+L)/(N+R+L)，MNDWI=(G-S1)/(G+S1)，NDBI=(S1-N)/(S1+N)。
    """
    ndbi = _safe_div(s1 - n, s1 + n)
    savi = _safe_div((n - r) * (1 + L), n + r + L)
    mndwi = _safe_div(g - s1, g + s1)
    mid = (savi + mndwi) / 2.0
    with np.errstate(invalid="ignore", divide="ignore"):
        out = _safe_div(ndbi - mid, ndbi + mid,
                        np.abs(ndbi + mid) < 1e-6)
    return out


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return float("nan")
    x, y = a[m], b[m]
    sx, sy = x.std(), y.std()
    if sx < 1e-12 or sy < 1e-12:
        return float("nan")
    return float(np.corrcoef(x, y)[0, 1])


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return float("nan")

    def rank(v: np.ndarray) -> np.ndarray:
        order = np.argsort(v)
        ranks = np.empty(len(v), np.float64)
        ranks[order] = np.arange(len(v), dtype=np.float64)
        return ranks

    return _pearson(rank(a[m]), rank(b[m]))


def _kappa(a: np.ndarray, b: np.ndarray, k: int = 5) -> float:
    """分级 Kappa（一致率扣除随机一致）"""
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 10:
        return float("nan")
    la = np.clip((a[m] / 2.0 * k).astype(int), 0, k - 1)
    lb = np.clip((b[m] / 2.0 * k).astype(int), 0, k - 1)
    cm = np.zeros((k, k), np.int64)
    for i, j in zip(la, lb):
        cm[i, j] += 1
    n = cm.sum()
    po = np.trace(cm) / n
    pe = (cm.sum(1) / n) @ (cm.sum(0) / n)
    return float((po - pe) / (1 - pe)) if pe < 1 - 1e-12 else 1.0


def _stats(a: np.ndarray) -> dict:
    v = a[np.isfinite(a)]
    if v.size == 0:
        return {"n": 0}
    return {
        "n": int(v.size),
        "mean": round(float(v.mean()), 5),
        "std": round(float(v.std()), 5),
        "p05": round(float(np.percentile(v, 5)), 5),
        "p50": round(float(np.percentile(v, 50)), 5),
        "p95": round(float(np.percentile(v, 95)), 5),
        "min": round(float(v.min()), 5),
        "max": round(float(v.max()), 5),
        "gt2_pct": round(float((v > 2).mean() * 100), 3),
        "lt0_pct": round(float((v < 0).mean() * 100), 3),
    }


def _center_bbox(scene: dict, side: int) -> list[float]:
    """返回 WGS84 经纬度的中心窗口 bbox（pipeline 的 bbox 约定为 EPSG:4326）"""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window
    with rasterio.open(scene["bands"]["red"]) as src:
        w = min(side, src.width)
        h = min(side, src.height)
        x0, y0 = (src.width - w) // 2, (src.height - h) // 2
        bounds = src.window_bounds(Window(x0, y0, w, h))
    w, s, e, n = transform_bounds(src.crs, "EPSG:4326", *bounds)
    return [round(v, 6) for v in (w, s, e, n)]


def run_one(scene: dict, side: int) -> dict:
    sid = scene["scene_id"]
    bbox = _center_bbox(scene, side)
    ctx = P._prepare(scene, bbox, registry_clean(), None)
    g, r = ctx.refl("green"), ctx.refl("red")
    n, s1 = ctx.refl("nir"), ctx.refl("swir1")
    valid = np.isfinite(g) & np.isfinite(r) & np.isfinite(n) & np.isfinite(s1)

    a = ibi_local(g, r, n, s1)
    b = ibi_v1(g, r, n, s1)

    m = valid & np.isfinite(a) & np.isfinite(b)
    # v1 式存在分母趋零的数值爆炸，统计时同时报告截断前后
    b_clip = np.clip(b, 0.0, 2.0)

    # 建筑热点重合度：各自 Top 10%
    def top_mask(x: np.ndarray) -> np.ndarray:
        t = np.zeros_like(x, bool)
        vv = x[m]
        if vv.size:
            th = np.percentile(vv, 90)
            t[m] = x[m] >= th
        return t

    ta, tb = top_mask(a), top_mask(b_clip)
    inter = int((ta & tb).sum())
    union = int((ta | tb).sum())

    return {
        "scene_id": sid,
        "source": scene.get("source"),
        "date": scene.get("date"),
        "window_bbox": bbox,
        "valid_px": int(m.sum()),
        "local": _stats(a[m]),
        "v1_raw": _stats(b[m]),
        "v1_clipped": _stats(b_clip[m]),
        "agreement": {
            "pearson": round(_pearson(a[m], b[m]), 5),
            "spearman": round(_spearman(a[m], b[m]), 5),
            "sign_agree_pct": round(float((np.sign(a[m]) == np.sign(b[m])).mean() * 100), 3),
            "mean_abs_diff": round(float(np.mean(np.abs(a[m] - b[m]))), 5),
            "median_abs_diff": round(float(np.median(np.abs(a[m] - b[m]))), 5),
            "within_0_1_pct": round(float((np.abs(a[m] - b[m]) <= 0.1).mean() * 100), 3),
            "top10_iou": round(inter / union, 5) if union else None,
            "kappa_5class": round(_kappa(a, b_clip), 5),
        },
    }


def registry_clean() -> dict:
    from backend.indices import registry
    return registry.clean_global(None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", type=int, default=2048, help="中心窗口边长（像元）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 景（0=全部）")
    ap.add_argument("--out", default="", help="结果 JSON 输出路径")
    args = ap.parse_args()

    scenes = json.load(open(SCENES_JSON, encoding="utf-8"))
    scenes = [s for s in scenes if {"green", "red", "nir", "swir1"} <= set(s.get("bands") or {})]
    if args.limit:
        scenes = scenes[: args.limit]
    if not scenes:
        print("没有可用于 IBI 对比的场景")
        return

    results = []
    for s in scenes:
        print(f"[验证] {s['scene_id'][:52]} ...", flush=True)
        results.append(run_one(s, args.window))

    # 汇总
    def agg(field: str) -> dict:
        vals = [r["agreement"][field] for r in results
                if r["agreement"].get(field) is not None and np.isfinite(r["agreement"][field])]
        return {"mean": round(float(np.mean(vals)), 5),
                "min": round(float(np.min(vals)), 5),
                "max": round(float(np.max(vals)), 5)} if vals else {}

    summary = {
        "scenes": len(results),
        "window_side": args.window,
        "pearson": agg("pearson"),
        "spearman": agg("spearman"),
        "mean_abs_diff": agg("mean_abs_diff"),
        "top10_iou": agg("top10_iou"),
        "kappa_5class": agg("kappa_5class"),
        "sign_agree_pct": agg("sign_agree_pct"),
    }
    payload = {"summary": summary, "per_scene": results}
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    print("\n=== 汇总 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"\n明细已写入 {args.out}")


if __name__ == "__main__":
    main()
