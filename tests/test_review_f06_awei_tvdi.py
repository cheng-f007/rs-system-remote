# -*- coding: utf-8 -*-
"""F06 复验整改回归：AWEI_NSH 独立入口/独立导出 + 矿区干旱 TVDI 基准景冻结复用 + NDRE 红边。

覆盖复验报告 F06：
1. registry/templates/pipeline.RUNNERS 统一 AWEI 非阴影型公式标识 AWEI_NSH；
2. 同一场景分别计算阴影型 AWEI 与非阴影型 AWEI_NSH：输出目录独立、各自与手算一致；
3. 矿区干旱模板 TVDI 固定干湿边：未标定时运行前逐条提示（禁止静默切逐景）；
   选择基准景拟合→冻结→跨期运行复用到同一组干湿边；
4. NDRE 用含红边波段的 Sentinel-2 合成场景计算，结果与公式手算一致。
"""
import os
import sys

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import config as cfg  # noqa: E402
from backend import flow_config  # noqa: E402
from backend import flow as flow_mod  # noqa: E402
from backend import flow_reports as flow_reports_mod  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import templates as T  # noqa: E402
from backend.indices import new_indices as ni  # noqa: E402
from backend.indices import pipeline, registry, utils as iutils  # noqa: E402

TR = from_origin(500000.0, 4200200.0, 10.0, 10.0)


def _write_band(path, arr, tr=None, dtype="float32"):
    h, w = arr.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h,
                       count=1, dtype=dtype, crs="EPSG:32650",
                       transform=tr or TR) as ds:
        ds.write(arr.astype(dtype), 1)
    return path


def _dn(rho):
    return (rho * 10000 + 1000).astype("float32")


def _make_scene(tmp_path, sid="S_F06", with_re=True, thermal=False):
    root = tmp_path / f"bands_{sid}"
    root.mkdir(parents=True, exist_ok=True)
    h = w = 16
    x = np.linspace(0, 1, w, dtype="float32")[None, :].repeat(h, 0)
    refl = {
        "blue": 0.08 + 0.02 * x,
        "green": 0.14 + 0.06 * x,
        "red": 0.12 + 0.20 * x,
        "nir": 0.55 - 0.25 * x,
        "swir1": 0.30 - 0.08 * x,
        "swir2": 0.22 + 0.05 * x,
    }
    bands = {}
    for k, rho in refl.items():
        p = str(root / f"{k}.tif")
        _write_band(p, _dn(rho))
        bands[k] = p
    if with_re:
        p = str(root / "re.tif")
        _write_band(p, _dn(0.28 + 0.04 * x))
        bands["re"] = p
    scene = {"scene_id": sid, "name": sid, "source": "sentinel",
             "date": "2025-02-10", "cloud": 0.0, "root": str(root),
             "bands": bands, "has_thermal": thermal}
    return scene, refl


@pytest.fixture
def f06_env(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "SCENES_PATH", str(tmp_path / "scenes.json"))
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(pipeline, "get_results_root", lambda: str(results))
    monkeypatch.setattr(iutils, "get_results_root", lambda: str(results))
    monkeypatch.setattr(T, "TVDI_BASELINES_PATH", str(tmp_path / "tvdi_baselines.json"))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH", str(tmp_path / "projects.json"))
    monkeypatch.setattr(flow_mod, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(flow_reports_mod, "REPORTS_PATH", str(tmp_path / "reports.json"))
    return tmp_path


def test_f06_registry_templates_runner_agree_on_awei_nsh():
    spec = registry.SPECS.get("AWEI_NSH")
    assert spec is not None
    assert spec.get("variant_of") == "AWEI"
    assert spec.get("formula_id") == "non_shadow"
    assert registry.output_name("AWEI", {"formula": "non_shadow"}) == "AWEI_NSH"
    assert registry.SPECS["AWEI_NSH"]["needs"] == ["green", "nir", "swir1", "swir2"] or \
        set(registry.SPECS["AWEI_NSH"]["needs"]) >= {"green", "nir", "swir1", "swir2"}
    assert "AWEI_NSH" in pipeline.RUNNERS
    # 模板渲染：尾矿库（AWEI 公式）在统一标识下可解析
    tpl = T.render_template("veg_restoration")
    assert tpl.get("spec")


def test_f06_awei_shadow_and_nonshadow_independent_outputs_match_manual(f06_env):
    tmp = f06_env
    scene, refl = _make_scene(tmp, sid="S_F06_AWEI")
    cfg.save_scenes([scene])
    res = pipeline.run_indices(
        ["S_F06_AWEI"], ["AWEI", "AWEI_NSH"],
        params={"AWEI": {"formula": "shadow"},
                "AWEI_NSH": {"formula": "non_shadow"}},
        gopts={"mask": "none"}, project_id="P_F06")
    ok = {r["index"]: r for r in res if r.get("tif") and not r.get("error")}
    assert set(ok) == {"AWEI", "AWEI_NSH"}, res
    a, b = ok["AWEI"], ok["AWEI_NSH"]
    assert a["out_dir"] != b["out_dir"], "阴影型与非阴影型必须独立导出，不得共用目录"
    assert a["version_dir"] != b["version_dir"]

    # 手算：与纯公式函数逐像元一致（DN→反射率 (DN-1000)/10000）
    with rasterio.open(a["tif"]) as ds:
        got_shadow = ds.read(1)
    with rasterio.open(b["tif"]) as ds:
        got_ns = ds.read(1)
    exp_shadow = ni.awei_shadow_arr(
        refl["blue"], refl["green"], refl["nir"], refl["swir1"], refl["swir2"])
    exp_ns = ni.awei_nonshadow_arr(
        refl["green"], refl["nir"], refl["swir1"], refl["swir2"])
    np.testing.assert_allclose(got_shadow, exp_shadow, rtol=1e-4, atol=1e-4)
    np.testing.assert_allclose(got_ns, exp_ns, rtol=1e-4, atol=1e-4)
    assert not np.allclose(got_shadow, got_ns, equal_nan=True)

    # 公式标识统一：结果携带正确 formula_id
    assert str(a.get("formula_id") or (a.get("extra") or {}).get("formula_id")
               or a.get("formula") or "").startswith(("shadow", "阴影", "B + 2.5G"))
    ns_extra = b.get("extra") or {}
    fid = b.get("formula_id") or ns_extra.get("formula_id")
    if fid is not None:
        assert fid == "non_shadow"

    # 通过 AWEI 入口选 non_shadow 也自动改挂 AWEI_NSH，不写进 AWEI 目录
    res2 = pipeline.run_indices(
        ["S_F06_AWEI"], ["AWEI"], params={"AWEI": {"formula": "non_shadow"}},
        gopts={"mask": "none"}, project_id="P_F06")
    row = [r for r in res2 if r.get("tif") and not r.get("error")][0]
    assert row["index"] == "AWEI_NSH"
    assert row["out_dir"] != a["out_dir"]


def test_f06_ndre_with_red_edge_sentinel_scene_matches_formula(f06_env):
    tmp = f06_env
    scene, refl = _make_scene(tmp, sid="S_F06_RE", with_re=True)
    cfg.save_scenes([scene])
    res = pipeline.run_indices(
        ["S_F06_RE"], ["NDRE"], gopts={"mask": "none"}, project_id="P_F06")
    ok = [r for r in res if r.get("tif") and not r.get("error")]
    assert len(ok) == 1, res
    with rasterio.open(ok[0]["tif"]) as ds:
        got = ds.read(1)
    refl_re = (np.asarray(_dn(0.28 + 0.04 * np.linspace(0, 1, 16, dtype="float32")[None, :]
                             .repeat(16, 0))) - 1000) / 10000.0
    exp = ni.ndre_arr(refl["nir"].astype("float32"), refl_re.astype("float32"))
    np.testing.assert_allclose(got, exp, rtol=1e-4, atol=1e-4)


class _TvdiCtx:
    """合成 TVDI 上下文（与 test_tvdi_fixed_edges 同一构造口径，自包含避免跨测试依赖）。"""

    def __init__(self, seed=3, size=64):
        rng = np.random.default_rng(seed)
        n = size * size
        ndvi = np.linspace(0.05, 0.85, n).reshape(size, size).astype(np.float32)
        ndvi = ndvi + rng.normal(0, 0.01, ndvi.shape).astype(np.float32)
        self._bands = {
            "red": (0.20 - 0.10 * ndvi).astype(np.float32),
            "nir": (0.15 + 0.45 * ndvi).astype(np.float32),
        }
        self._lst = (315.0 - 25.0 * ndvi + rng.normal(0, 2.5, ndvi.shape)).astype(np.float32)
        self.source = "landsat"
        self.paths = {"red": "B4", "nir": "B5", "st": "ST_B10"}
        self._params = {}
        self.total_px = size * size
        self.scene = {"scene_id": "BASE_TVDI", "source": "landsat"}
        self.profile = {"width": size, "height": size}
        self.full_scene = False
        self.inside = None

    def p(self, name):
        return self._params

    def refl(self, name):
        return self._bands[name]

    def st(self):
        return self._lst


def _mk_landsat_project(monkeypatch):
    import json

    def _poly(off=0.0):
        return {"type": "Polygon", "coordinates": [[
            [116.30 + off, 39.90], [116.34 + off, 39.90],
            [116.34 + off, 39.94], [116.30 + off, 39.94],
            [116.30 + off, 39.90]]]}

    p = projects_mod.create_project({"name": "F06 干旱矿", "number": "F06-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai",
                                     "default_source": "landsat"})
    projects_mod.add_boundary(p["project_id"], "monitoring", _poly(),
                              name="矿区范围", effective_date="2025-01-01")
    return p


def test_f06_tvdi_baseline_fit_freeze_and_reuse_across_periods(f06_env, monkeypatch):
    tmp = f06_env
    p = _mk_landsat_project(monkeypatch)
    pid = p["project_id"]
    # 基准景：用合成 Landsat 热红外上下文驱动真实拟合逻辑
    monkeypatch.setattr(T.config, "get_scene",
                        lambda sid: {"scene_id": sid, "source": "landsat",
                                     "date": "2025-01-05"} if sid == "BASE_TVDI" else None)
    monkeypatch.setattr(pipeline, "_prepare", lambda *a, **k: _TvdiCtx())

    # 1) 未标定基准：运行前拒绝并给出可操作提示（禁止静默切 per_scene）
    with pytest.raises(flow_config.FlowConfigError) as ei:
        flow_config.build_project_run_config(
            pid, "2025-02", {"id": "mine_drought"}, cycle="monthly", source="landsat")
    msg = "；".join(ei.value.problems)
    assert "TVDI" in msg and "不会静默切换" in msg

    # 2) 选择基准景拟合干湿边 → 冻结写入模板基准
    fitted = T.fit_tvdi_baseline("BASE_TVDI")
    edge = fitted["edge_fixed"]
    assert len(edge["dry"]) == 2 and len(edge["wet"]) == 2 and len(edge["ndvi"]) == 2
    assert edge["dry"][0] + edge["dry"][1] * edge["ndvi"][1] > \
        edge["wet"][0] + edge["wet"][1] * edge["ndvi"][1]
    rec = T.set_tvdi_baseline("mine_drought", scene_id="BASE_TVDI",
                              note="F06 基准景冻结")
    assert rec["edge_fixed"] == edge
    stored = T.get_tvdi_baseline("mine_drought")
    assert stored == edge
    # 冻结后落盘可读
    assert os.path.isfile(tmp / "tvdi_baselines.json")

    # 3) 跨期复用：两个期间运行前解析都注入同一组冻结干湿边
    cfg_a = flow_config.build_project_run_config(
        pid, "2025-02", {"id": "mine_drought"}, cycle="monthly", source="landsat")
    cfg_b = flow_config.build_project_run_config(
        pid, "2025-03", {"id": "mine_drought"}, cycle="monthly", source="landsat")
    for r in (cfg_a, cfg_b):
        tv = r["config"]["params"]["TVDI"]
        assert tv.get("edge_mode") == "fixed"
        assert tv.get("edge_fixed") == edge
        assert "TVDI" in r["config"]["indices"]
    # 同一模板版本快照指纹一致、期次窗口不同
    assert cfg_a["template"]["spec_hash"] == cfg_b["template"]["spec_hash"]
    assert cfg_a["period_window"]["start"] == "2025-02-01"
    assert cfg_b["period_window"]["start"] == "2025-03-01"

    # 4) 基准景缺失/拟合失败不写入模板
    monkeypatch.setattr(T.config, "get_scene", lambda sid: None)
    with pytest.raises(T.TemplateError):
        T.fit_tvdi_baseline("NO_SUCH_SCENE")
