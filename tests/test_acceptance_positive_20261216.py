# -*- coding: utf-8 -*-
"""二轮核验 N01~N05 的正向/补充测试。

与 test_acceptance_20261216.py（核验方五项核心断言）配套，补齐核验报告"验收"栏列出的
边界场景：乱序/跨年/追加/同月重跑、边界生效当日/仅未来/显式回溯、缓存多形态损坏与
正常复用、替补允许一次、同一证据保留复核且不同期各自待复核。仅合成数据，下载由夹具模拟。
"""
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_f05_download_quality import f05_env, _run_ctx  # noqa: E402
from test_review_f07_flow_chain import (f07_env, _mk_run, _fake_io,  # noqa: E402
                                        appmod)
from backend import flow as f, flow_config as fc, mine_patches as mp  # noqa: E402
from backend.downloader import jobs  # noqa: E402


def _write_ndvi(path):
    with rasterio.open(path, "w", driver="GTiff", width=4, height=4, count=1,
                       dtype="float32", crs="EPSG:32649",
                       transform=from_origin(500000, 4100000, 30, 30)) as ds:
        ds.write(np.ones((4, 4), dtype="float32"), 1)


def _run_row(seq, period, tif, *, status="success", cycle="monthly",
             template=None, params=None):
    return dict(run_id=f"R{seq}", project_id="demo", seq=seq, period=period,
                cycle=cycle, template=template or {"id": "veg_restoration", "version": 1},
                params=params or {}, status=status,
                config={"period_window": fc.period_window(period)},
                steps=[dict(step="process", status="success",
                            outputs={"results": [{"index": "NDVI", "tif": str(tif),
                                                  "scene_date": period + "-15"}]})])


# ---------------- N01 ----------------
def test_n01_out_of_order_cross_year_and_rerun(tmp_path):
    tif = tmp_path / "NDVI.tif"
    _write_ndvi(tif)
    # 乱序 + 跨年：已有 2024-11、2025-01、2025-03；补跑 2025-02 应取 2025-01
    rows = [_run_row(1, "2024-11", tif), _run_row(2, "2025-01", tif),
            _run_row(3, "2025-03", tif)]
    with patch.object(f, "list_runs", return_value=rows):
        prev, res = f._previous_run_with_results(_run_row(9, "2025-02", tif))
    assert prev["period"] == "2025-01" and res

    # 同月重跑：同一期两条结果，取已批准版本（report confirmed），与序号无关
    a = _run_row(4, "2025-05", tif)
    b = _run_row(5, "2025-05", tif)
    b["steps"].append(dict(step="report", status="success",
                           outputs={"status": "confirmed", "is_confirmed": True}))
    with patch.object(f, "list_runs", return_value=[a, b]):
        prev2, _ = f._previous_run_with_results(_run_row(6, "2025-06", tif))
    assert prev2["run_id"] == "R5", prev2["run_id"]


def test_n01_incomparable_cycle_or_params_excluded(tmp_path):
    tif = tmp_path / "NDVI.tif"
    _write_ndvi(tif)
    cur = _run_row(9, "2025-06", tif, params={"NDVI": {}})  # monthly, 声明参数
    weekly = _run_row(1, "2025-05", tif, cycle="weekly", params={"NDVI": {}})
    other_params = _run_row(2, "2025-04", tif, params={"NDVI": {"v": 2}})
    with patch.object(f, "list_runs", return_value=[weekly, other_params]):
        prev, _ = f._previous_run_with_results(cur)
    assert prev is None  # 周期/参数不可比 → 明确缺测


def test_n01_provenance_records_dates_and_boundary(tmp_path):
    tif = tmp_path / "NDVI.tif"
    _write_ndvi(tif)
    prev = _run_row(1, "2025-01", tif)
    prev["config"]["boundary_version"] = 3
    cur = _run_row(2, "2025-02", tif)
    cur["config"]["boundary_version"] = 4
    prov = f._baseline_provenance(cur, prev, cur["steps"][0]["outputs"]["results"],
                                  prev["steps"][0]["outputs"]["results"])
    assert prov["baseline_run_id"] == "R1" and prov["target_run_id"] == "R2"
    assert prov["baseline_imaging_dates"] == ["2025-01-15"]
    assert prov["baseline_boundary_version"] == 3 and prov["target_boundary_version"] == 4


# ---------------- N02 ----------------
def _bnds():
    gj = {"type": "Polygon", "coordinates": [[[111., 37.01], [111.04, 37.01],
                                              [111.04, 37.04], [111., 37.04],
                                              [111., 37.01]]]}

    def mk(i, d, kind="monitoring"):
        return dict(boundary_id=str(i), version=i, kind=kind,
                    bbox=[111., 37.01, 111.04, 37.04], geojson=gj, effective_date=d)
    return [mk(1, "2025-01-01"), mk(2, "2025-03-01")]


def test_n02_effective_day_selects_current_version():
    with patch.object(fc.projects_mod, "list_boundaries", return_value=_bnds()):
        r = fc.resolve_boundary("demo", {}, "2025-03-01")  # 生效当日即生效
    assert r["clip"]["effective_date"] == "2025-03-01" and not r["retrospective"]


def test_n02_only_future_blocked_then_explicit_optin():
    future = [dict(boundary_id="9", version=9, kind="monitoring",
                   bbox=[111., 37.01, 111.04, 37.04],
                   geojson={"type": "Polygon", "coordinates": [[
                       [111., 37.01], [111.04, 37.01], [111.04, 37.04],
                       [111., 37.04], [111., 37.01]]]},
                   effective_date="2025-09-01")]
    with patch.object(fc.projects_mod, "list_boundaries", return_value=future):
        with pytest.raises(fc.FlowConfigError):
            fc.resolve_boundary("demo", {}, "2025-01-31")
        r = fc.resolve_boundary("demo", {}, "2025-01-31", allow_future=True)
    assert r["retrospective"] and r["clip"].get("calculation_note")
    assert "回溯" in r["notice"]


def test_n02_boundary_with_hole_preserved():
    gj = {"type": "Polygon", "coordinates": [
        [[111., 37.], [111.05, 37.], [111.05, 37.05], [111., 37.05], [111., 37.]],
        [[111.02, 37.02], [111.02, 37.03], [111.03, 37.03], [111.03, 37.02], [111.02, 37.02]]]}
    rows = [dict(boundary_id="1", version=1, kind="monitoring",
                 bbox=[111., 37., 111.05, 37.05], geojson=gj, effective_date="2025-01-01")]
    with patch.object(fc.projects_mod, "list_boundaries", return_value=rows):
        r = fc.resolve_boundary("demo", {}, "2025-02-28")
    assert len(r["clip"]["geojson"]["coordinates"]) == 2


# ---------------- N03 ----------------
def test_n03_cache_variants_and_normal_reuse(f05_env):
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI"])
    assert f._ensure_product_assets(ctx, prod, ctx["run"]["config"])["ok"]
    rec = next(v for k, v in jobs.cache_all().items() if v["band"] == "red")
    fpath = rec["path"]
    old = None
    with rasterio.open(fpath) as ds:
        old = float(ds.read(1)[0, 0])

    # 1) 缺失：删除文件后核验失败并补齐
    import os
    os.remove(fpath)
    assert not jobs.cache_verify(rec["key"])["ok"]
    r1 = f._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r1["ok"] and not r1["downloads"]["cached"]
    with rasterio.open(fpath) as ds:
        assert float(ds.read(1)[0, 0]) == pytest.approx(old)

    # 2) 截断：写入短内容后核验失败并补齐
    with open(fpath, "wb") as fh:
        fh.write(b"x")
    r2 = f._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r2["ok"] and not r2["downloads"]["cached"]

    # 3) 正常二次复用：不新增请求
    r3 = f._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r3["ok"] and r3["downloads"]["cached"] and r3["downloads"]["requests"] == 0

    # 4) 等长改写：核验阶段可信摘要不丢失（标 stale 并记录 observed_checksum），
    #    随后触发真实重取，像素恢复；重取成功后摘要以新来源为准更新。
    from backend import config as cfg
    scene = next(s for s in cfg.load_scenes() if "S2_P1" in str(s.get("scene_id")))
    with rasterio.open(fpath, "r+") as ds:
        arr = ds.read(1)
        arr[0, 0] = 0.91
        ds.write(arr, 1)
    f._sync_scene_assets(scene, prod, "sentinel", "L2A", prod["bounds"], trust=False)
    marked = jobs.cache_get(rec["key"])
    assert marked.get("stale") and marked.get("checksum") == marked.get("trusted_checksum")
    assert marked.get("observed_checksum") and marked["observed_checksum"] != marked["checksum"]
    r4 = f._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r4["ok"] and not r4["downloads"]["cached"]
    with rasterio.open(fpath) as ds:
        assert float(ds.read(1)[0, 0]) == pytest.approx(old)


# ---------------- N04 ----------------
def test_n04_replacement_budget_shared_and_limited(f05_env):
    ctx, prod = _run_ctx(["NDVI"])
    ctx["run"]["policy"] = {"candidate_replace": True, "max_replace": 1}
    ctx["run"]["replace_count"] = 0
    ctx["outputs"] = {"select": {"product": prod,
                                 "alternatives": [{"id": "B"}, {"id": "C"}]}}
    # 允许一次时至多新增一景：主景失败拉起 B 后即停（第三次调用不应发生）
    with patch.object(f, "_ensure_product_assets",
                      side_effect=[{"ok": False, "error": "main fail"},
                                   {"ok": True, "scene_id": "B"}]) as call:
        out = f._adapter_download(ctx)
    assert call.call_count == 2 and out.get("scene_id") == "B"
    assert out["fallback_used"] and out["replacement_policy"]["budget"] == 1
    # 已用满次数：预算归零，只尝试主景
    ctx["run"]["replace_count"] = 1
    with patch.object(f, "_ensure_product_assets",
                      side_effect=[{"ok": False, "error": "main fail"}]) as call:
        f._adapter_download(ctx)
    assert call.call_count == 1


# ---------------- N05 ----------------
def test_n05_same_evidence_keeps_review_new_period_pending(f07_env):
    from fastapi.testclient import TestClient
    client = TestClient(appmod.app)
    env = f07_env
    run1 = _mk_run(env, "2025-01", "F07_BEFORE", force=True)
    f.run_flow(run1["run_id"], _fake_io("F07_BEFORE"))

    # 2025-02 复核第一个图斑
    run2 = _mk_run(env, "2025-02", "F07_AFTER", force=True)
    f.run_flow(run2["run_id"], _fake_io("F07_AFTER"))
    cur = f.get_run(run2["run_id"])
    p2 = next(s for s in cur["steps"] if s["step"] == "patches")["outputs"]["patches"]
    assert p2
    first = p2[0]["patch_id"]
    r = client.post("/api/mining/v15/patches/review", json=dict(
        project=run2["project_id"], patches=p2, patch_id=first,
        action="confirmed", reason="仅 2 月复核", reviewer="测试"))
    assert r.status_code == 200

    # 同一期重算：同一证据仍保留复核
    run2b = _mk_run(env, "2025-02", "F07_AFTER", force=True)
    f.run_flow(run2b["run_id"], _fake_io("F07_AFTER"))
    cur2b = f.get_run(run2b["run_id"])
    p2b = next(s for s in cur2b["steps"] if s["step"] == "patches")["outputs"]["patches"]
    assert any(p["patch_id"] == first and p["review_status"] == "confirmed" for p in p2b)

    # 2025-03 以 2025-02 为基期（前后影像互换）→ 新期图斑独立、不继承
    run3 = _mk_run(env, "2025-03", "F07_BEFORE", force=True)
    f.run_flow(run3["run_id"], _fake_io("F07_BEFORE"))
    cur3 = f.get_run(run3["run_id"])
    p3 = next(s for s in cur3["steps"] if s["step"] == "patches")["outputs"]["patches"]
    assert p3
    assert all(p["date"] and p["patch_id"] != first and p["review_status"] == "pending"
               for p in p3)
