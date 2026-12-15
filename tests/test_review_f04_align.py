# -*- coding: utf-8 -*-
"""F04 复验整改回归：跨期入口对齐网格并计算共同有效区。

覆盖复验报告 F04：
1. mining.dump_change 两期 30m 原点偏移（同形状/同投影/同分辨率）：不得按数组
   下标相减造成虚假扩张/复垦；应对齐到共同网格并只在共同有效区统计；
2. 无重叠/无法对齐时明确阻断（不返回虚假结果）；
3. 跨期入口（复垦评价）各期统一对齐到同一网格。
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
from backend import mining  # noqa: E402
from backend.indices import pipeline, utils as iutils  # noqa: E402


def _dn(rho):
    """哨兵 L2A DN 编码：ρ = (DN - 1000) / 10000"""
    return (np.asarray(rho, dtype="float32") * 10000 + 1000).astype("float32")


def _write(path, arr, tr):
    h, w = arr.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1,
                       dtype="float32", crs="EPSG:32650", transform=tr) as ds:
        ds.write(arr, 1)


def _pattern_bands(h=20, w=20, split=10):
    """左半高裸土（BSI 高、NDVI 低），右半植被（BSI 低、NDVI 高）。"""
    red = np.full((h, w), 0.15, "float32")
    nir = np.full((h, w), 0.50, "float32")
    swir1 = np.full((h, w), 0.15, "float32")
    blue = np.full((h, w), 0.20, "float32")
    red[:, :split] = 0.40
    nir[:, :split] = 0.10
    swir1[:, :split] = 0.55
    blue[:, :split] = 0.10
    return {"red": red, "nir": nir, "swir1": swir1, "blue": blue,
            "green": 0.5 * (red + nir)}


def _mk_scene(tmp_path, sid, origin_x, bands=None, date="2025-01-10"):
    root = tmp_path / sid
    root.mkdir(parents=True, exist_ok=True)
    tr = from_origin(origin_x, 4200300.0, 10.0, 10.0)
    b = bands or _pattern_bands()
    paths = {}
    for k, arr in b.items():
        p = str(root / f"{k}.tif")
        _write(p, _dn(arr), tr)
        paths[k] = p
    return {"scene_id": sid, "name": sid, "source": "sentinel", "date": date,
            "cloud": 0.0, "root": str(root), "bands": paths, "has_thermal": False}


@pytest.fixture
def scene_env(tmp_path, monkeypatch):
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(cfg, "SCENES_PATH", str(tmp_path / "scenes.json"))
    monkeypatch.setattr(pipeline, "get_results_root", lambda: str(results))
    monkeypatch.setattr(iutils, "get_results_root", lambda: str(results))
    monkeypatch.setattr(mining, "get_results_root", lambda: str(results))
    return tmp_path


def test_f04_dump_change_aligns_offset_grids_no_false_expansion(scene_env):
    """同地表、两期原点相差 30m：对齐后变化为 0，有效区仅共同覆盖部分。"""
    a = _mk_scene(scene_env, "SA", 500000.0, date="2025-01-10")
    # B 为同一地表向东偏移 30m：cols 0..6 对应 A cols 3..9 的高裸土区
    bb = _pattern_bands(split=7)
    b = _mk_scene(scene_env, "SB", 500030.0, bands=bb, date="2025-03-10")
    cfg.save_scenes([a, b])

    out = mining.dump_change("SA", "SB", None, None, th=0.03, cross_check=True)
    assert out.get("aligned") is True
    # 重叠区域 = A 的 20 行 × 17 列（cols 3..19）= 340 像元
    assert out["total_pixels"] == 17 * 20
    assert out["valid_pixels"] == 17 * 20
    assert out["valid_pct"] == 100.0
    exp = out["classes"][0]
    rec = out["classes"][2]
    assert exp["pixels"] == 0 and exp["area_km2"] == 0.0, "不得出现虚假扩张"
    assert rec["pixels"] == 0 and rec["area_km2"] == 0.0, "不得出现虚假复垦"
    assert out["classes"][1]["pixels"] == 17 * 20
    # 网格记录对齐后的尺寸与仿射原点（A 起点 + 30m）
    assert out["grid"]["height"] == 20 and out["grid"]["width"] == 17
    assert pytest.approx(out["grid"]["transform"][2], abs=1e-6) == 500030.0


def test_f04_dump_change_blocks_non_overlapping_or_unreferenced(scene_env):
    """无法对齐（无交集 / 缺地理参考）时明确阻断，不输出虚假结果。"""
    a = _mk_scene(scene_env, "SA2", 500000.0)
    far = _mk_scene(scene_env, "SB_FAR", 600000.0, date="2025-03-10")
    cfg.save_scenes([a, far])
    with pytest.raises(RuntimeError):
        mining.dump_change("SA2", "SB_FAR", None, None)

    # 缺 transform：直接模拟 compute_array 返回无地理参考剖面
    orig = mining.compute_array

    def fake_compute(scene_id, index, bbox=None, params=None, gopts=None,
                     adjust=None, clip=None):
        arr = np.zeros((5, 5), "float32")
        return arr, {"height": 5, "width": 5, "crs": "EPSG:32650"}

    mining.compute_array = fake_compute
    try:
        with pytest.raises(RuntimeError) as ei:
            mining.dump_change("X", "Y", None, None)
        assert "对齐" in str(ei.value)
    finally:
        mining.compute_array = orig


def test_f04_reclamation_periods_aligned_to_same_grid(scene_env, monkeypatch):
    """复垦评价多期（原点偏移 30m）统一对齐到同一网格后计算，不错位。"""
    from fastapi.testclient import TestClient
    from backend import app as appmod
    a = _mk_scene(scene_env, "RA", 500000.0, date="2025-01-10")
    b = _mk_scene(scene_env, "RB", 500030.0, date="2025-03-10")
    cfg.save_scenes([a, b])
    captured = {}

    def fake_recl(parcel, profile, config=None):
        captured["parcel"] = parcel
        captured["profile"] = profile
        return {"ok": True}

    monkeypatch.setattr(appmod.mining, "v15_reclamation", fake_recl)
    c = TestClient(appmod.app)
    r = c.post("/api/mining/v15/reclamation/evaluate", json={
        "parcel_id": "P1", "name": "地块1",
        "implementation_date": "2025-02-01",
        "indices": ["FVC", "BSI"],
        "before": {"scene_id": "RA", "date": "2025-01-10"},
        "current": {"scene_id": "RB", "date": "2025-03-10"},
    })
    assert r.status_code == 200, r.text
    parcel = captured["parcel"]
    before = parcel["before"]["arrays"]
    current = parcel["current"]["arrays"]
    for k in ("FVC", "BSI"):
        assert before[k].shape == current[k].shape, "各期必须对齐到同一网格形状"
    # 网格来自统一标准网格（宽度取交集/对齐后同一宽度），不是各期各自 20 列
    prof = captured["profile"]
    h, w = prof["height"], prof["width"]
    assert before["BSI"].shape == (h, w) and current["BSI"].shape == (h, w)
    # 统一网格以首期（A）为基准：原点为 500000，而不是后期 B 的 500030
    t = prof["transform"]
    cx = float(t.c) if not isinstance(t, (list, tuple)) else float(t[2])
    assert cx == pytest.approx(500000.0, abs=1e-6)
    # B 期左缘超出 A 网格的 3 列在共同网格上为无覆盖（NaN），不是自身 20 列全幅
    assert np.isnan(current["BSI"][:, :2]).all()
