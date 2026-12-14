# -*- coding: utf-8 -*-
"""IBI 双口径回归：默认 Xu2008 零回归 + 可选 ASI-v1 数值稳定性与告警。

关联：《IBI双口径并行对比验证报告-20261214.md》
设计原则：默认口径不变；v1 式作为可选口径，必须对分母趋零/饱和做保护并告警，
不得输出 ±1e5 级爆炸值当作有效成果。
"""
import numpy as np

from backend.indices import registry, urban


class _Ctx:
    """最小上下文：带四波段与参数。"""
    def __init__(self, params=None, size=48, water=False):
        n = size * size
        t = np.linspace(0.05, 0.5, n).reshape(size, size).astype(np.float32)
        self._bands = {
            "green": (0.08 + 0.10 * t).astype(np.float32),
            "red": (0.20 - 0.10 * t).astype(np.float32),
            "nir": (0.18 + 0.30 * t).astype(np.float32),
            "swir1": (0.32 - 0.12 * t).astype(np.float32),
        }
        if water:
            # 构造水体/尾矿库占比高的场景：MNDWI 大负值，抵消 NDBI
            self._bands["green"][:, :size // 2] = 0.03
            self._bands["swir1"][:, :size // 2] = 0.55
            self._bands["nir"][:, :size // 2] = 0.10
        self._params = params or {}
        self.scene = {"scene_id": "ibi-test"}
        self.total_px = n
        self.profile = {"width": size, "height": size}
        self.full_scene = False
        self.inside = None

    def refl(self, k):
        return self._bands[k]

    def p(self, name):
        return registry.clean_params(name, self._params.get(name))

    def st(self):
        raise RuntimeError("IBI 不需要热红外")


def test_registry_has_formula_param():
    spec = registry.SPECS["IBI"]
    assert "params" in spec and "formula" in spec["params"]
    assert spec["params"]["formula"]["default"] == "xu2008"
    assert set(spec["params"]["formula"]["options"]) == {"xu2008", "asi_v1"}


def test_default_is_xu2008_and_extra_marked():
    out = urban.run_ibi(_Ctx(), save=False)
    assert out["extra"]["formula"] == "Xu 2008 比值式"
    assert "warning" not in out["extra"]
    v = out["arr"][np.isfinite(out["arr"])]
    assert v.min() >= 0 and v.max() <= 2.0


def test_unknown_formula_falls_back():
    """非法口径在 clean_params 入口即回落到默认（分层校验，run_ibi 收到的是规范值）"""
    cleaned = registry.clean_params("IBI", {"formula": "bogus"})
    assert cleaned["formula"] == "xu2008"
    out = urban.run_ibi(_Ctx({"IBI": {"formula": "bogus"}}), save=False)
    assert out["extra"]["formula"] == "Xu 2008 比值式"


def test_asi_v1_output_bounded():
    out = urban.run_ibi(_Ctx({"IBI": {"formula": "asi_v1"}}), save=False)
    e = out["extra"]
    assert e["formula"].startswith("ASI v1")
    assert e["l"] == 0.5
    v = out["arr"][np.isfinite(out["arr"])]
    assert v.size > 0
    assert v.min() >= 0 and v.max() <= 2.0, "v1 口径绝不能输出 >2 的爆炸值"
    assert "denominator_nodata_pct" in e and "saturation_pct" in e


def test_asi_v1_warns_on_water_scene():
    """水体占比高场景必须触发告警（否则等于默许不可用口径）"""
    out = urban.run_ibi(_Ctx({"IBI": {"formula": "asi_v1"}}, water=True), save=False)
    e = out["extra"]
    assert "warning" in e, "水体场景应触发口径不适用告警"
    assert "Xu 2008" in e["warning"]
    assert e["notes"] and e["warning"] in e["notes"]
    assert e["denominator_nodata_pct"] > 0 or e["saturation_pct"] > 20


def test_asi_v1_l_param_cleaned():
    out = urban.run_ibi(_Ctx({"IBI": {"formula": "asi_v1", "l": 99}}), save=False)
    assert out["extra"]["l"] == 1.0, "L 超上界应钳制到 1.0"


def test_two_formulas_differ():
    """双口径确实给出不同结果（否则可选参数无意义）"""
    a = urban.run_ibi(_Ctx(), save=False)["arr"]
    b = urban.run_ibi(_Ctx({"IBI": {"formula": "asi_v1"}}), save=False)["arr"]
    m = np.isfinite(a) & np.isfinite(b)
    assert np.nanmean(np.abs(a[m] - b[m])) > 0.01


def test_param_docs_cover_new_keys():
    """新增参数必须在 param-docs.js 有说明（历史回归：文档覆盖测试）"""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "frontend", "param-docs.js"), encoding="utf-8") as f:
        txt = f.read()
    assert '"idx.IBI.formula"' in txt
    assert '"idx.IBI.l"' in txt
