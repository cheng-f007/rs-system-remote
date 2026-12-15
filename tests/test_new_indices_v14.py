# -*- coding: utf-8 -*-
"""V1.4 六新指数 + 公式变体隔离回归（M04-01/02/03 + RS-13/14）。

覆盖：每个公式的参考值、正常输入、极限输入、缺波段、NoData，
以及注册表/波段规划/公式隔离/参数说明契约。禁止假实现与跳过。
"""
import math

import numpy as np
import pytest

from backend.indices import new_indices as ni
from backend.indices import pipeline, rsei, registry


class _Ctx:
    """最小 runner 上下文：反射率波段 + 参数 + 场景元信息。"""

    def __init__(self, params=None, bands=None, source="sentinel", size=8):
        n = size * size
        t = np.linspace(0.05, 0.5, n).reshape(size, size).astype(np.float32)
        self._bands = bands or {
            "blue": (0.04 + 0.04 * t).astype(np.float32),
            "green": (0.08 + 0.10 * t).astype(np.float32),
            "red": (0.20 - 0.10 * t).astype(np.float32),
            "nir": (0.18 + 0.30 * t).astype(np.float32),
            "re": (0.19 + 0.26 * t).astype(np.float32),
            "swir1": (0.32 - 0.12 * t).astype(np.float32),
            "swir2": (0.28 - 0.10 * t).astype(np.float32),
        }
        self._params = params or {}
        self.source = source
        self.paths = set(self._bands)
        self.scene = {"scene_id": "v14-test"}
        self.total_px = n
        self.profile = {"width": size, "height": size}
        self.full_scene = False
        self.inside = None

    def refl(self, k):
        return self._bands[k]

    def p(self, name):
        return registry.clean_params(name, self._params.get(name))

    def st(self):
        raise RuntimeError("本测试不涉及热红外")


def _arr(x):
    return np.atleast_1d(np.asarray(x, dtype=np.float32))


def _one(x):
    return np.asarray(x).ravel()[0]


# ---------------- M04-01：参考值 ----------------
def test_ndmi_reference_value():
    assert np.isclose(_one(ni.ndmi_arr(_arr(0.6), _arr(0.2))), 0.5)
    # 真实 0 保留（N==S1 时差为 0，分母非 0）
    assert _one(ni.ndmi_arr(_arr(0.3), _arr(0.3))) == 0.0


def test_msavi2_reference_value_and_tolerance():
    n, r = 0.4, 0.1
    expect = (2 * n + 1 - math.sqrt((2 * n + 1) ** 2 - 8 * (n - r))) / 2
    assert np.isclose(_one(ni.msavi2_arr(_arr(n), _arr(r))), expect, atol=1e-6)
    # 根号内明显为负（R 为负反射率）→ NaN
    assert np.isnan(_one(ni.msavi2_arr(_arr(0.3), _arr(-0.5))))
    # N=0.5 时 (2N-1)^2=0，R=-1e-7 在容差内 → 钳 0 而非 NaN
    v = ni.msavi2_arr(_arr(0.5), _arr(-1e-7))
    assert np.isfinite(v)


def test_ndre_reference_value():
    assert np.isclose(_one(ni.ndre_arr(_arr(0.5), _arr(0.3))), 0.25)


def test_awei_both_forms_reference_and_no_clip():
    b, g, n, s1, s2 = 0.1, 0.2, 0.3, 0.4, 0.5
    sh = ni.awei_shadow_arr(_arr(b), _arr(g), _arr(n), _arr(s1), _arr(s2))
    ns = ni.awei_nonshadow_arr(_arr(g), _arr(n), _arr(s1), _arr(s2))
    assert np.isclose(_one(sh), b + 2.5 * g - 1.5 * (n + s1) - 0.25 * s2)
    assert np.isclose(_one(ns), 4 * (g - s1) - (0.25 * n + 2.75 * s2))
    assert _one(ns) < -1, "AWEInsh 必须允许超出 [-1,1]，禁止裁切"


def test_ndbsi_matches_rsei_internal_pixelwise():
    ctx = _Ctx()
    b, g, r = ctx.refl("blue"), ctx.refl("green"), ctx.refl("red")
    n, s1 = ctx.refl("nir"), ctx.refl("swir1")
    internal = rsei._ndbsi(ctx)
    standalone = ni.ndbsi_arr(b, g, r, n, s1)
    m = np.isfinite(internal) & np.isfinite(standalone)
    assert m.all()
    np.testing.assert_allclose(internal[m], standalone[m], atol=1e-6)


def test_wet_matches_rsei_coefficients_and_strict_source():
    ctx = _Ctx()
    bands = [ctx.refl(k) for k in ni.WET_BAND_ORDER]
    for source in ("sentinel", "landsat"):
        ctx.source = source
        np.testing.assert_allclose(ni.wet_arr(*bands, source), rsei._wetness(ctx),
                                   atol=1e-6)
    with pytest.raises(KeyError, match="未知传感器"):
        ni.wet_arr(*bands, "unknown-sensor")


# ---------------- 正常/极限/NoData/缺波段 ----------------
@pytest.mark.parametrize("fn,keys", [
    (ni.ndmi_arr, ("nir", "swir1")),
    (ni.ndre_arr, ("nir", "re")),
])
def test_normalized_indices_arrays(fn, keys):
    ctx = _Ctx()
    out = fn(ctx.refl(keys[0]), ctx.refl(keys[1]))
    assert out.shape == ctx.refl(keys[0]).shape
    assert np.isfinite(out).any()
    assert np.nanmin(out) >= -1 and np.nanmax(out) <= 1


def test_all_zero_division_safe_and_nodata_propagates():
    z = _arr(0.0)
    assert np.isnan(ni.ndmi_arr(z, z))
    assert np.isnan(ni.ndre_arr(z, z))
    # 输入中的 NaN 必须传播为 NaN（不静默填 0）
    x = _arr([0.5, np.nan, 0.3])
    y = _arr([0.2, 0.2, np.nan])
    out = ni.ndmi_arr(x, y)
    assert np.isnan(out).sum() == 2
    assert np.isclose(out[0], (0.5 - 0.2) / (0.5 + 0.2), atol=1e-6)


def test_awei_nodata_propagates():
    b = _arr([0.1, np.nan])
    g = _arr([0.2, 0.2])
    out = ni.awei_shadow_arr(b, g, _arr([0.3, 0.3]),
                             _arr([0.4, 0.4]), _arr([0.5, 0.5]))
    assert np.isnan(out[1]) and np.isfinite(out[0])


def test_missing_band_raises_keyerror():
    ctx = _Ctx()
    ctx._bands.pop("re")
    with pytest.raises(KeyError):
        ni.run_ndre(ctx, save=False)
    ctx2 = _Ctx()
    ctx2._bands.pop("swir2")
    with pytest.raises(KeyError):
        ni.run_awei(ctx2, save=False)


# ---------------- Runner 结果结构与 extra ----------------
@pytest.mark.parametrize("runner,name,extra_key", [
    (ni.run_ndmi, "NDMI", "formula"),
    (ni.run_msavi2, "MSAVI2", "rounding_tol"),
    (ni.run_ndre, "NDRE", "band_resolution"),
    (ni.run_ndbsi, "NDBSI", "ibi_formula"),
    (ni.run_wet, "WET", "coefficients"),
    (ni.run_evi2, "EVI2", "formula_id"),
    (ni.run_mndwi, "MNDWI", "formula_id"),
    (ni.run_ibi_asi, "IBI_ASI", "formula_id"),
])
def test_runner_returns_registered_entry_and_extra(runner, name, extra_key):
    out = runner(_Ctx(), save=False)
    assert out["index"] == name
    assert out["arr"].shape == (8, 8)
    assert extra_key in out["extra"]
    assert "stats" in out


def test_awei_runner_uses_explicit_formula():
    sh = ni.run_awei(_Ctx({"AWEI": {"formula": "shadow"}}), save=False)
    ns = ni.run_awei(_Ctx({"AWEI": {"formula": "non_shadow"}}), save=False)
    assert sh["extra"]["formula"].startswith("阴影型")
    assert ns["extra"]["formula"].startswith("非阴影型")
    assert "未裁切" in sh["extra"]["note"]


def test_wet_runner_records_band_order_and_ref():
    out = ni.run_wet(_Ctx(), save=False)
    assert list(out["extra"]["band_order"]) == list(ni.WET_BAND_ORDER)
    assert out["extra"]["sensor"] == "sentinel"
    assert "Shi" in out["extra"]["coeff_reference"]


# ---------------- 注册表与波段规划（M04-03 / RS-14） ----------------
NEW = ["NDMI", "MSAVI2", "NDRE", "AWEI", "NDBSI", "WET"]


def test_registry_has_at_least_18_entries_and_new_order():
    assert len(registry.SPECS) >= 18
    for name in NEW + ["EVI2", "MNDWI", "IBI_ASI"]:
        assert name in registry.SPECS and name in registry.ORDER


def test_all_business_names_searchable():
    payload = registry.specs_payload()
    aliases = payload["aliases"]
    for name in NEW + ["EVI2", "MNDWI", "IBI_ASI", "AWEIsh", "AWEInsh", "MSAVI"]:
        assert registry.search_entry(name) is not None, name
    assert "EVI2" in aliases and "MNDWI" in aliases


def test_evi2_needs_drop_blue_and_standard_evi_keeps_it():
    assert registry.needs_for("EVI", {"formula": "evi2"}) == ["red", "nir"]
    assert "blue" in registry.needs_for("EVI", {"formula": "evi"})
    # 两波段场景：EVI2 通过 check_scene；标准 EVI 因缺蓝被拒并有针对性提示
    scene = {"source": "sentinel", "bands": {"red": "r.tif", "nir": "n.tif"}}
    pipeline.check_scene(scene, "EVI2")
    with pytest.raises(RuntimeError, match="蓝"):
        pipeline.check_scene(scene, "EVI", {"EVI": {"formula": "evi"}})


def test_pipeline_runners_register_all_v14_entries():
    for name in NEW + ["EVI2", "MNDWI", "IBI_ASI", "EVI", "NDWI", "IBI"]:
        assert name in pipeline.RUNNERS and callable(pipeline.RUNNERS[name])


# ---------------- 公式变体隔离（M04-02） ----------------
def test_output_name_default_compat_and_variant_suffix():
    assert registry.output_name("EVI", {"formula": "evi"}) == "EVI"
    assert registry.output_name("EVI", {"formula": "evi2"}) == "EVI2"
    assert registry.output_name("NDWI") == "NDWI"           # 默认 mndwi 零回归
    assert registry.output_name("NDWI", {"formula": "ndwi"}) == "NDWI_NIR"
    assert registry.output_name("IBI", {"formula": "asi_v1"}) == "IBI_ASI"


def test_ensure_variant_spec_fills_runtime_entry():
    name = registry.ensure_variant_spec("NDWI", {"formula": "ndwi"})
    assert name == "NDWI_NIR"
    assert registry.SPECS[name]["needs"] == ["green", "nir"]
    assert registry.SPECS[name]["variant_of"] == "NDWI"


def test_variant_runner_separates_default_and_nondefault_output():
    # 默认公式：仍写基础入口名，零回归
    base = pipeline.RUNNERS["EVI"](_Ctx(), save=False)
    assert base["index"] == "EVI"
    # 非默认公式：改挂 EVI2 入口，文件/统计独立
    alt = pipeline.RUNNERS["EVI"](
        _Ctx({"EVI": {"formula": "evi2"}}), save=False)
    assert alt["index"] == "EVI2"
    direct = ni.run_evi2(_Ctx(), save=False)
    np.testing.assert_allclose(alt["arr"], direct["arr"], atol=1e-6, equal_nan=True)


def test_water_two_formulas_produce_independent_names():
    mndwi = pipeline.RUNNERS["MNDWI"](_Ctx(), save=False)
    ndwi = pipeline.RUNNERS["NDWI"](
        _Ctx({"NDWI": {"formula": "ndwi"}}), save=False)
    assert mndwi["index"] == "MNDWI"
    assert ndwi["index"] == "NDWI_NIR"
    m = np.isfinite(mndwi["arr"]) & np.isfinite(ndwi["arr"])
    assert not np.allclose(mndwi["arr"][m], ndwi["arr"][m])


# ---------------- 参数说明契约（M04-03） ----------------
def test_param_docs_cover_new_index_params():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "frontend", "param-docs.js"), encoding="utf-8") as f:
        txt = f.read()
    for name, spec in registry.SPECS.items():
        for key in (spec.get("params") or {}):
            assert f'"idx.{name}.{key}"' in txt, f"缺参数说明 idx.{name}.{key}"
    assert '"idx.AWEI.formula"' in txt
