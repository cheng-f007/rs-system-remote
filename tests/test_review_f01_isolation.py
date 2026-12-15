# -*- coding: utf-8 -*-
"""F01 复验整改回归：实际指数计算接入独立运行目录 + 校验发布。

覆盖复验报告 F01：
1. 同场景不同参数并发：各自独立 stage/run/final 目录，互不覆盖；
2. 重算失败（计算异常 / 发布校验失败）：旧成果与旧运行摘要保持不变；
3. 模拟断电残留 stage 与 .new- 半成品目录：recover_interrupted 清理后旧记录
   verify_run 仍通过且摘要不变；
4. 这些用例在旧实现（共享结果目录 + 异常 rmtree 共享目录）下均会失败。
"""
import os
import threading

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

from backend import config as cfg
from backend import history
from backend.indices import pipeline, utils as iutils


def _write_band(path, arr, transform, crs="EPSG:32650"):
    h, w = arr.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h,
                       count=1, dtype="float32", crs=crs,
                       transform=transform) as ds:
        ds.write(arr.astype("float32"), 1)


def _make_scene(tmp_path, sid="S_F01", name="S_F01"):
    root = tmp_path / "bands"
    root.mkdir(parents=True, exist_ok=True)
    h = w = 16
    px = 10.0
    tr = from_origin(500000.0, 4200200.0, px, px)
    x = np.linspace(0, 1, w, dtype="float32")[None, :].repeat(h, 0)
    # Sentinel-2 L2A DN：ρ = (DN - 1000) / 10000
    red = ((0.10 + 0.20 * x) * 10000 + 1000).astype("float32")
    nir = ((0.55 - 0.25 * x) * 10000 + 1000).astype("float32")
    green = ((0.12 + 0.05 * x) * 10000 + 1000).astype("float32")
    blue = ((0.08 + 0.02 * x) * 10000 + 1000).astype("float32")
    bands = {}
    for k, arr in (("red", red), ("nir", nir), ("green", green), ("blue", blue)):
        p = str(root / f"{k}.tif")
        _write_band(p, arr, tr)
        bands[k] = p
    return {
        "scene_id": sid, "name": name, "source": "sentinel",
        "date": "2025-01-15", "cloud": 0.0, "root": str(root),
        "bands": bands, "has_thermal": False,
    }


@pytest.fixture
def iso_env(tmp_path, monkeypatch):
    scene = _make_scene(tmp_path)
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(cfg, "SCENES_PATH", str(tmp_path / "scenes.json"))
    cfg.save_scenes([scene])
    monkeypatch.setattr(pipeline, "get_results_root", lambda: str(results))
    monkeypatch.setattr(iutils, "get_results_root", lambda: str(results))
    return {"scene": scene, "results": results, "tmp": tmp_path}


def _run_savi(sid, l_value, gopts=None):
    return pipeline.run_indices(
        [sid], ["SAVI"], params={"SAVI": {"l": float(l_value)}},
        gopts=gopts or {"mask": "none"}, project_id="P_F01")


def test_f01_same_scene_different_params_concurrent_dirs(iso_env):
    """同场景不同参数并发：不同参数落到不同运行与发布目录，互不覆盖。"""
    sid = iso_env["scene"]["scene_id"]
    out = {}
    errs = []

    def worker(lv):
        try:
            res = _run_savi(sid, lv)
            out[lv] = res
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=worker, args=(v,)) for v in (0.1, 0.9)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs, errs
    assert set(out) == {0.1, 0.9}
    ok_rows = {}
    for lv, rows in out.items():
        good = [r for r in rows if r.get("tif") and not r.get("error")]
        assert len(good) == 1, rows
        ok_rows[lv] = good[0]
    a, b = ok_rows[0.1], ok_rows[0.9]
    assert a["run_id"] == b["run_id"] or a["version_dir"] != b["version_dir"]
    assert a["version_dir"] != b["version_dir"], "不同参数不得共用不可变运行目录"
    assert a["out_dir"] != b["out_dir"], "不同参数不得共用发布目录"
    for r in (a, b):
        assert os.path.isfile(r["tif"]), r
        assert os.path.isfile(os.path.join(r["version_dir"], "SAVI.tif"))
        vr = history.verify_run(r["version_dir"])
        assert vr["ok"], vr
        assert r.get("manifest_digest")
    # 两份发布目录同时存在（旧实现共用 results/<scene>/SAVI 会互相覆盖）
    assert os.path.isdir(a["out_dir"]) and os.path.isdir(b["out_dir"])
    # 两套参数结果确实不同（l=0.1 与 l=0.9）
    with rasterio.open(a["tif"]) as ds_a, rasterio.open(b["tif"]) as ds_b:
        va = ds_a.read(1)
        vb = ds_b.read(1)
    assert not np.allclose(va, vb, equal_nan=True)


def test_f01_failed_recompute_keeps_old_digest(iso_env, monkeypatch):
    """重算失败（计算异常）：旧发布成果与旧运行目录摘要不变，只清本次临时区。"""
    sid = iso_env["scene"]["scene_id"]
    first = [r for r in _run_savi(sid, 0.5) if r.get("tif")][0]
    old_digest = first["manifest_digest"]
    old_dir = first["version_dir"]
    old_tif = first["tif"]
    with open(old_tif, "rb") as _f:
        old_bytes = _f.read()

    # 1) 计算器抛异常
    orig = pipeline.RUNNERS["SAVI"]

    def boom(ctx, save=True):
        raise RuntimeError("模拟计算中断")

    monkeypatch.setitem(pipeline.RUNNERS, "SAVI", boom)
    with pytest.raises(RuntimeError):
        _run_savi(sid, 0.5)
    monkeypatch.setitem(pipeline.RUNNERS, "SAVI", orig)

    assert os.path.isfile(old_tif)
    with open(old_tif, "rb") as _f:
        assert _f.read() == old_bytes
    vr = history.verify_run(old_dir)
    assert vr["ok"] and vr["digest"] == old_digest
    # 无残留临时区
    stage_root = iso_env["results"] / "__stage__"
    leftovers = []
    if stage_root.is_dir():
        for _r, _d, fs in os.walk(stage_root):
            leftovers.extend(fs)
    assert not leftovers, leftovers

    # 2) 发布前校验失败（例如产物损坏/缺失），旧成果仍不变
    def bad_validator(stage):
        raise RuntimeError("模拟校验失败")

    monkeypatch.setattr(pipeline, "_index_validator", bad_validator)
    with pytest.raises(RuntimeError):
        _run_savi(sid, 0.5)
    monkeypatch.undo()
    with open(old_tif, "rb") as _f:
        assert _f.read() == old_bytes
    vr2 = history.verify_run(old_dir)
    assert vr2["ok"] and vr2["digest"] == old_digest


def test_f01_power_loss_recovery_preserves_history(iso_env):
    """模拟断电遗留 stage 与 .new- 半成品：恢复清扫后旧记录摘要不变。"""
    sid = iso_env["scene"]["scene_id"]
    first = [r for r in _run_savi(sid, 0.5) if r.get("tif")][0]
    root = str(iso_env["results"])
    old_dir = first["version_dir"]
    old_digest = first["manifest_digest"]

    # 构造断电残留：一个未提交的临时区 + 一个半成品发布目录
    leftover_stage = os.path.join(root, history.STAGE_TAG, "P_X", "run_crash", sid, "SAVI")
    os.makedirs(leftover_stage, exist_ok=True)
    with open(os.path.join(leftover_stage, "SAVI.tif"), "wb") as f:
        f.write(b"partial")
    final_dir = first["out_dir"]
    tmp_view = final_dir + ".new-run_crash"
    os.makedirs(tmp_view, exist_ok=True)
    with open(os.path.join(tmp_view, "SAVI.tif"), "wb") as f:
        f.write(b"half-published")

    rep = history.recover_interrupted(root)
    assert rep["stages_removed"] >= 1
    assert rep["tmp_views_removed"] >= 1
    assert not os.path.exists(leftover_stage)
    assert not os.path.exists(tmp_view)
    # 已发布成果与历史运行记录不受影响
    assert os.path.isfile(first["tif"])
    vr = history.verify_run(old_dir)
    assert vr["ok"] and vr["digest"] == old_digest
    # 恢复后可以继续重算并成功发布，旧运行目录仍可校验
    again = [r for r in _run_savi(sid, 0.5) if r.get("tif")][0]
    assert again["version_dir"] != old_dir
    assert history.verify_run(old_dir)["ok"]
    assert history.verify_run(again["version_dir"])["ok"]
