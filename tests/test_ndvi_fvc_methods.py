# -*- coding: utf-8 -*-
"""NDVI/FVC/SAVI 方法层回归：对标 Awesome Spectral Indices 标准公式后的实现修正。

锁定三处真实缺陷：
1. FVC 双告警互相覆盖（P95<0.55 与 soil<0.03 同时成立时只留一条）
2. FVC 端元间隔约束基于抬升前的 soil，导致均一场景被过度拉伸
3. SAVI 裸除无除零保护，与其余归一化差指数不一致
"""
import numpy as np
import pytest

from backend.indices import ndvi_fvc as M


def test_fvc_keeps_both_warnings_when_conditions_coincide():
    """P95<0.55 且 P5<0.03 同时成立时，两条告警都必须保留。"""
    # 低 NDVI 场景：P5<0.03 且 P95<0.55，两个条件同时触发
    ndvi = np.linspace(-0.05, 0.40, 1000).astype(np.float32)
    p = {"endmember": "auto"}
    M.fvc_array(ndvi, p)
    warns = p.get("_endmember_warnings", [])
    assert len(warns) == 2, f"应保留两条告警，实际：{warns}"
    assert any("缺乏纯植被端元" in w for w in warns)
    assert any("裸土端元" in w for w in warns)


def test_fvc_interval_uses_raised_soil():
    """soil 抬升到 0.03 后，veg 间隔约束必须基于抬升后的 soil。

    构造场景：P98 较低（0.10），抬升前 soil=-0.10 → 旧逻辑 veg=max(0.10,0.05)=0.10，
    抬升后 soil=0.03 → 实际间隔仅 0.07（<0.15）。修复后 veg 应≥0.18。
    """
    ndvi = np.concatenate([
        np.full(700, -0.10, np.float32),   # 大量阴影/水体残留 → P5=-0.10
        np.full(300, 0.10, np.float32),    # P98≈0.10
    ])
    p = {"endmember": "auto"}
    fvc, soil, veg = M.fvc_array(ndvi, p)
    assert soil >= 0.03, "soil 应抬升到物理下限"
    assert veg - soil >= 0.15 - 1e-6, f"端元间隔应≥0.15，实际 {veg - soil:.3f}"
    assert np.all(np.isfinite(fvc)), "FVC 应全部有效"


def test_fvc_fixed_and_percentile_modes_no_warning_key():
    """fixed / percentile 模式不应写入 auto 专属的告警键。"""
    ndvi = np.linspace(0.05, 0.80, 500).astype(np.float32)
    for mode, extra in (("fixed", {"soil": 0.05, "veg": 0.80}),
                        ("percentile", {})):
        p = {"endmember": mode, **extra}
        fvc, soil, veg = M.fvc_array(ndvi, p)
        assert veg > soil
        assert "_endmember_warnings" not in p
        assert "_endmember_warning" not in p


class _VecCtx:
    """最小上下文：只需 refl/p/scene/total_px。"""
    def __init__(self, bands):
        self._bands = bands
        self.scene = {"scene_id": "vec"}
        self.total_px = bands["red"].size

    def refl(self, k):
        return self._bands[k]

    def p(self, name):
        return {}

    @property
    def profile(self):
        return {"width": self._bands["red"].shape[0],
                "height": self._bands["red"].shape[1]}

    full_scene = False
    inside = None


def test_savi_standard_formula():
    """SAVI = (1+L)(NIR-RED)/(NIR+RED+L)，对标 spyndex 标准式。"""
    red = np.array([[0.10, 0.20], [0.15, 0.05]], np.float32)
    nir = np.array([[0.50, 0.40], [0.45, 0.55]], np.float32)
    ctx = _VecCtx({"red": red, "nir": nir})
    out = M.run_savi(ctx, save=False)
    arr = out["arr"]
    L = 0.5
    expected = (1 + L) * (nir - red) / (nir + red + L)
    np.testing.assert_allclose(arr, expected, rtol=1e-5, atol=1e-5)
    assert out["extra"]["l"] == L


def test_savi_invalid_denominator_is_nan_no_warning():
    """分母非有限像元应为 NaN，且不抛 RuntimeWarning。"""
    red = np.array([[0.10, np.nan], [np.inf, 0.05]], np.float32)
    nir = np.array([[np.nan, 0.40], [0.45, 0.55]], np.float32)
    ctx = _VecCtx({"red": red, "nir": nir})
    with np.errstate(all="raise"):
        out = M.run_savi(ctx, save=False)
    arr = out["arr"]
    assert np.isnan(arr[0, 0]) and np.isnan(arr[1, 0]) and np.isnan(arr[0, 1])
    assert np.isfinite(arr[1, 1])


def test_savi_zero_denominator_guard():
    """nir+red+L==0 时（L=0）应置 NaN 而非产生 inf。"""
    red = np.array([[0.0, 0.10]], np.float32)
    nir = np.array([[0.0, 0.50]], np.float32)
    ctx = _VecCtx({"red": red, "nir": nir})
    ctx.p = lambda name: {"l": 0.0}
    out = M.run_savi(ctx, save=False)
    assert np.isnan(out["arr"][0, 0])
    assert np.isfinite(out["arr"][0, 1])


def test_fvc_no_valid_pixels_raises():
    ndvi = np.full(100, np.nan, np.float32)
    with pytest.raises(RuntimeError, match="无有效像元"):
        M.fvc_array(ndvi, {"endmember": "auto"})
