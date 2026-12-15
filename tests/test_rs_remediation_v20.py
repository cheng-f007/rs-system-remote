# -*- coding: utf-8 -*-
"""RS-02 / RS-05 / RS-09 整改回归测试（任务书第 13 章）。

RS-02：基础清单声明 pyproj、启动前预检、基础版/含模型版两条安装路径。
RS-05：跨期输入服务端统一校验（去重/缺景/同景/同日不同景），返回缺失列表。
RS-09：近似重跑分别存原范围/实际几何/栅格化面积，approx 透传 stats.json 与历史。
"""
import json
import os
import subprocess
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from backend import app as appmod
from backend import buildings as buildings_mod
from backend import preflight
from backend import projects as projects_mod
from backend.indices import geom as aoi_geom
from backend.indices import pipeline as pipeline_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_SQUARE = {"type": "Polygon", "coordinates": [[
    [116.30, 39.90], [116.32, 39.90], [116.32, 39.92], [116.30, 39.92],
    [116.30, 39.90]]]}
# 带孔多边形：原范围面积必须明显小于外包矩形面积
_HOLE = {"type": "Polygon",
         "coordinates": [_SQUARE["coordinates"][0],
                         [[116.305, 39.905], [116.315, 39.905],
                          [116.315, 39.915], [116.305, 39.915],
                          [116.305, 39.905]]]}


# ======================= RS-02：依赖与启动预检 =======================
def test_base_requirements_declare_projection_libs():
    txt = open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8").read()  # noqa: SIM115
    assert "pyproj>=3.6,<4" in txt
    assert "shapely>=2.0,<3" in txt
    # 模型扩展不能混入基础清单，否则基础版安装会被 400MB 模型依赖拖累
    assert "segment-geospatial" not in txt


def test_preflight_reports_base_ready_and_optional_models():
    rep = preflight.check_imports()
    names = [x["module"] for x in rep["required"]]
    for must in ("numpy", "rasterio", "pyproj", "shapely", "fastapi"):
        assert must in names
    assert rep["ok"] is True
    assert "依赖预检通过" in preflight.format_report(rep)
    # 可选模型依赖缺失不得判整体失败
    assert all("module" in x and "ok" in x for x in rep["optional"])


def test_preflight_blocks_startup_with_chinese_hint(monkeypatch):
    real = preflight._try

    def fake(name):
        if name == "pyproj":
            return {"module": "pyproj", "ok": False, "version": None,
                    "error": "ModuleNotFoundError: No module named 'pyproj'",
                    "hint": 'pip install "pyproj>=3.6,<4"'}
        return real(name)

    monkeypatch.setattr(preflight, "_try", fake)
    rep = preflight.check_imports()
    assert rep["ok"] is False and rep["missing"] == ["pyproj"]
    with pytest.raises(RuntimeError) as ei:
        preflight.assert_ready(rep)
    msg = str(ei.value)
    assert "缺少必需依赖 pyproj" in msg and "pip install" in msg


def test_base_install_imports_app_and_lists_indices_without_model_deps():
    """基础版：屏蔽模型依赖（samgeo/torch/lightgbm）仍可导入主应用并读取指数列表。"""
    code = (
        "import sys\n"
        "class _Block:\n"
        "    def find_module(self, name, path=None):\n"
        "        return self if name.split('.')[0] in ('samgeo','segment_geospatial','torch','lightgbm') else None\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in ('samgeo','segment_geospatial','torch','lightgbm'):\n"
        "            raise ModuleNotFoundError('blocked: ' + name, name=name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Block())\n"
        "import backend.app as A\n"
        "from backend.indices import registry\n"
        "names = [s['name'] if isinstance(s, dict) and 'name' in s else s for s in registry.SPECS]\n"
        "print('OK', len(list(registry.SPECS)), hasattr(A, 'app'))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stderr[-2000:]
    assert "OK" in p.stdout and "True" in p.stdout


def test_model_profile_manifest_and_buildings_capabilities():
    """含模型版：扩展清单声明 samgeo；投影（pyproj 测地面积）与建筑几何能力可用。"""
    ext = open(os.path.join(ROOT, "requirements-buildings.txt"),
               encoding="utf-8").read()
    assert "segment-geospatial[samgeo]" in ext
    # 模型依赖缺失时给出可操作诊断，而不是误报「未安装」以外的原因
    diag = buildings_mod.diagnose_sam(
        importer=lambda name: (_ for _ in ()).throw(
            ModuleNotFoundError("No module named 'samgeo'", name="samgeo")))
    assert diag["available"] is False and diag["kind"] == "not_installed"
    assert "pip install" in diag["reason"]
    # 投影与建筑几何（pyproj 测地面积 + 矩形度）可用
    from shapely.geometry import box
    g = box(109.0, 38.0, 109.001, 38.001)
    m = buildings_mod._geom_metrics(g, geographic=True, unit_factor=1.0)
    assert m["area_m2"] > 5e3 and 0.0 < m["rect"] <= 1.0
    # 模块级不再硬绑定 pyproj 导入（改为惰性），保证导入期健壮
    src = open(os.path.join(ROOT, "backend", "buildings.py"), encoding="utf-8").read()
    head = src.split("def _crs_of", 1)[0]
    assert "from pyproj import Geod, Transformer" not in head


# ======================= RS-05：跨期输入校验 =======================
def _fake_scenes(monkeypatch):
    data = {
        "A": {"scene_id": "A", "date": "2023-06-01", "name": "A景"},
        "B": {"scene_id": "B", "date": "2024-06-01", "name": "B景"},
        "C": {"scene_id": "C", "date": "2023-06-01", "name": "C景(同日不同景)"},
        "N": {"scene_id": "N", "date": "", "name": "无日期景"},
    }
    monkeypatch.setattr(appmod, "get_scene", lambda sid: data.get(sid))
    return data


@pytest.fixture()
def client():
    return TestClient(appmod.app)


def test_diff_rejects_same_scene_with_chinese_reason(client):
    r = client.post("/api/diff", json={"scene_a": "X", "scene_b": "X",
                                       "index": "NDVI"})
    assert r.status_code == 400
    assert "不同" in r.json()["detail"]


def test_diff_rejects_missing_scene_with_missing_list(client, monkeypatch):
    _fake_scenes(monkeypatch)
    r = client.post("/api/diff", json={"scene_a": "A", "scene_b": "ZZZ",
                                       "index": "NDVI"})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "missing_scenes"
    assert body["missing"] == ["ZZZ"]
    assert "ZZZ" in body["detail"] and "不存在" in body["detail"]


def test_diff_rejects_same_date_different_scene(client, monkeypatch):
    """RS-05 口径：同日不同景属于同一时相，不能作为两期对比。"""
    _fake_scenes(monkeypatch)
    r = client.post("/api/diff", json={"scene_a": "A", "scene_b": "C",
                                       "index": "NDVI"})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "same_date" and body["same_date"] is True
    assert body["dates"] == ["2023-06-01"]
    assert "同一观测日" in body["detail"] and "同日不同景" in body["detail"]
    assert body["scenes_by_date"]["2023-06-01"] == ["A", "C"]


def test_diff_rejects_undated_scene(client, monkeypatch):
    _fake_scenes(monkeypatch)
    r = client.post("/api/diff", json={"scene_a": "A", "scene_b": "N",
                                       "index": "NDVI"})
    assert r.status_code == 400 and r.json()["code"] == "missing_date"
    assert r.json()["undated"] == ["N"]


def test_diff_valid_pair_still_produces_result(client, monkeypatch):
    _fake_scenes(monkeypatch)
    prof = {"transform": from_origin(500000, 4420000, 10, 10),
            "crs": "EPSG:32649", "width": 5, "height": 5}
    monkeypatch.setattr(appmod, "diff_pair", lambda *a, **k: (
        np.zeros((5, 5), np.float32), prof, {"mode": "none", "applied": False}))
    captured = {}

    def fake_save(pseudo, name, arr, profile, extra=None, **kw):
        captured["extra"] = extra
        return {"ok": True, "index": name}

    monkeypatch.setattr(appmod, "save_result", fake_save)
    r = client.post("/api/diff", json={"scene_a": "A", "scene_b": "B",
                                       "index": "NDVI"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert captured["extra"]["scene_a"] == "A"
    assert captured["extra"]["scene_b"] == "B"


def test_timeseries_validates_dedupe_missing_and_dates(client, monkeypatch):
    _fake_scenes(monkeypatch)
    # 单景（旧回归断言保留「至少」）
    r = client.post("/api/timeseries", json={"scene_ids": ["X"], "index": "NDVI"})
    assert r.status_code == 400 and "至少" in r.json()["detail"]
    # 重复同一景去重后不足 2 个时相
    r = client.post("/api/timeseries", json={"scene_ids": ["A", "A"],
                                             "index": "NDVI"})
    assert r.status_code == 400 and r.json()["code"] == "single_scene"
    # 缺景返回缺失列表（不生成部分结论）
    r = client.post("/api/timeseries", json={"scene_ids": ["A", "B", "ZZZ"],
                                             "index": "NDVI"})
    assert r.status_code == 400
    assert r.json()["code"] == "missing_scenes"
    assert r.json()["missing"] == ["ZZZ"]
    # 同日不同景 → 同一时相，拒绝
    r = client.post("/api/timeseries", json={"scene_ids": ["A", "C"],
                                             "index": "NDVI"})
    assert r.status_code == 400 and r.json()["code"] == "same_date"


def test_timeseries_valid_pair_returns_series(client, monkeypatch):
    _fake_scenes(monkeypatch)
    arr = np.full((4, 4), 0.5, np.float32)
    prof = {"width": 4, "height": 4, "_total_px": 16, "_cloud_pct": 0.0,
            "_downsampled": False}
    monkeypatch.setattr(appmod, "compute_array",
                        lambda *a, **k: (arr.copy(), dict(prof)))
    r = client.post("/api/timeseries", json={"scene_ids": ["B", "A"],
                                             "index": "NDVI"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [x["scene_id"] for x in out] == ["A", "B"]   # 按日期升序
    assert all(x["stats"]["mean"] == 0.5 for x in out)


def test_mining_and_eco_cross_period_share_same_validation(client, monkeypatch):
    _fake_scenes(monkeypatch)
    for route, body in (
        ("/api/mining/tailings-series", {"scene_ids": ["A", "C"]}),
        ("/api/mining/dump-change", {"scene_a": "A", "scene_b": "A"}),
        ("/api/eco/transition", {"scene_ids": ["A", "ZZZ"]}),
        ("/api/eco/farmland", {"scene_ids": ["A", "C"]}),
        ("/api/eco/water", {"scene_ids": ["A"]}),
        ("/api/eco/fragmentation", {"scene_ids": ["A", "C"]}),
        ("/api/eco/growth", {"scene_ids": ["A", "C"]}),
    ):
        r = client.post(route, json=body)
        assert r.status_code == 400, (route, r.status_code, r.text)
        assert r.json().get("code") in ("same_date", "missing_scenes",
                                        "single_scene")


# ======================= RS-09：近似重跑三种面积 =======================
def test_rect_clip_stores_three_areas_and_matches_independent_calc():
    orig = aoi_geom.polygon_area_km2(_HOLE)       # 原带孔多边形面积（扣孔）
    bbox = aoi_geom.bbox_of(_HOLE)
    ctx = appmod._rect_clip(bbox, "采坑（矩形近似）", orig)
    assert ctx["approx"] is True
    assert ctx["area_original_km2"] == orig
    assert ctx["area_geometry_km2"] > orig          # 矩形面积必然大于带孔多边形
    assert ctx["area_km2"] == ctx["area_geometry_km2"]   # 不再沿用原多边形面积
    # 与独立算法（pyproj 测地面积）一致
    indep = projects_mod.geodesic_area_km2(ctx["geojson"])
    assert abs(indep - ctx["area_geometry_km2"]) / indep < 0.005
    # 与首次裁剪同一算法（parse_aoi 的球面口径）一致
    parsed = aoi_geom.parse_aoi(json.dumps(ctx["geojson"]).encode("utf-8"),
                                "rect.geojson")
    assert parsed["area_km2"] == pytest.approx(ctx["area_geometry_km2"], abs=0.01)


def test_annotate_writes_approx_and_three_areas_into_stats(tmp_path):
    "RS-09：近似标识与三种面积必须落进 stats.json（前端/导出据此标注）。"
    orig = aoi_geom.polygon_area_km2(_HOLE)
    ctx = appmod._rect_clip(aoi_geom.bbox_of(_HOLE), "采坑（矩形近似）", orig)
    d = tmp_path / "NDVI"
    d.mkdir()
    tif = d / "NDVI.tif"
    tif.write_bytes(b"")
    (d / "stats.json").write_text(json.dumps({"index": "NDVI"}), encoding="utf-8")

    class _Ctx:
        mask_pct = None
        opts = {}
        max_px = None
        profile = {"width": 10, "height": 10}
        clip = ctx
        inside = np.ones((10, 10), bool)
        total_px = 60
        cloud_errors = []
        pp_bands = {}
        full_scene = False

        def pp_summary(self):
            return {"applied": False}

    info = {"tif": str(tif), "pixel_area_km2": 0.0009,
            "stats": {"valid_pct": 90.0}}
    pipeline_mod._annotate(info, _Ctx())
    saved = json.loads((d / "stats.json").read_text(encoding="utf-8"))
    clip = saved["clip"]
    assert clip["approx"] is True
    assert clip["area_original_km2"] == orig
    assert clip["area_geometry_km2"] == ctx["area_geometry_km2"]
    assert clip["area_rasterized_km2"] == round(60 * 0.0009, 3)
    assert clip["raster_area_km2"] == clip["area_rasterized_km2"]
    # 三种面积可区分：原范围 < 实际几何（矩形）
    assert clip["area_original_km2"] < clip["area_geometry_km2"]


def test_rerun_history_approximate_clip_passes_flag_and_areas(monkeypatch):
    """近似重跑：新历史记录写 approx 与新面积，返回说明区分原范围与矩形面积。"""
    orig = aoi_geom.polygon_area_km2(_HOLE)
    bbox = aoi_geom.bbox_of(_HOLE)
    monkeypatch.setattr(appmod, "get_scene", lambda sid: {"scene_id": sid})
    captured = {}

    def fake_create(kind, payload, fn, *args):
        captured["payload"] = payload
        captured["clip_ctx"] = args[-2]
        return "T1"

    monkeypatch.setattr(appmod, "create_task", fake_create)
    monkeypatch.setattr(appmod.hist, "add", lambda *a, **k: "H-NEW")
    entry = {"id": "H1", "kind": "process",
             "params": {"indices": ["NDVI"], "scene_ids": ["S1"],
                        "options": {},
                        "clip": {"name": "采坑", "area_km2": orig,
                                 "bbox": bbox, "temp": True}}}
    out = appmod._rerun_process(entry)
    assert out["ok"] is True and out["approx"] is True
    clip = out["clip"]
    assert clip["area_original_km2"] == orig
    assert clip["area_geometry_km2"] > orig
    assert clip["approx"] is True
    assert "原范围面积" in out["note"] and "矩形几何面积" in out["note"]
    # 新历史记录不沿用原多边形面积作为主面积
    p_clip = captured["payload"]["clip"]
    assert p_clip["approx"] is True
    assert p_clip["area_km2"] == clip["area_geometry_km2"]
    assert p_clip["area_original_km2"] == orig
    assert captured["payload"]["clip_aoi"]["approx"] is True
