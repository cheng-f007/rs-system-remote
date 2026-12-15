# -*- coding: utf-8 -*-
"""M04-05 批处理编排测试（V1.4）。

覆盖：按期间/场景/指数/公式记录状态；混合成功失败计数；取消；
失败子项重试（只重跑失败项、成功项不覆盖）；多项目排队（后台 FIFO 串行）；
全部导出（CSV+JSON）；非法入参拒绝；持久化。
持久化与导出目录重定向 tmp_path。
"""
import csv
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import batch as B  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(B, "BATCHES_PATH", str(tmp_path / "batches.json"))
    return tmp_path


def _mk(items=None, **kw):
    return B.create_batch(items=items, **kw)


# ---------- 创建与维度记录 ----------
def test_create_batch_records_dimensions_and_formula_entry(store):
    b = _mk(name="2023-2024 年度", project_id="P1", items=[
        {"project_id": "P1", "period": "2023", "scene_id": "S1", "index": "NDVI"},
        {"project_id": "P1", "period": "2024", "scene_id": "S2", "index": "NDWI",
         "formula_id": "ndwi"},
        {"project_id": "P1", "period": "2024", "scene_id": "S2", "index": "AWEI",
         "params": {"formula": "non_shadow"}},
    ])
    assert b["batch_id"].startswith("b_")
    assert b["status"] == "queued"
    assert b["progress"]["total"] == 3 and b["progress"]["pending"] == 3
    it0, it1, it2 = b["items"]
    assert (it0["period"], it0["scene_id"], it0["index"], it0["formula_id"]) == \
        ("2023", "S1", "NDVI", "")
    assert it1["formula_id"] == "ndwi" and it1["entry"] == "NDWI_NIR"
    assert it2["formula_id"] == "non_shadow" and it2["entry"] == "AWEI_NSH"
    assert all(it["status"] == "pending" and it["attempts"] == 0 for it in b["items"])
    # 落盘可重载
    with open(store / "batches.json", encoding="utf-8") as f:
        raw = json.load(f)
    assert b["batch_id"] in raw["batches"]
    assert B.get_batch(b["batch_id"])["name"] == "2023-2024 年度"


def test_expand_items_multi_year_multi_project(store):
    items = B.expand_items(
        projects=["P1", "P2"],
        periods=["2022", "2023"],
        indices=["NDVI", "NDMI"],
        formula={"NDWI": "ndwi"},
        scenes_by_period={"2022": [{"scene_id": "S22"}], "2023": [{"scene_id": "S23"}]})
    # 2 项目 x 2 年 x 1 场景 x 2 指数 = 8
    assert len(items) == 8
    keys = {(x["project_id"], x["period"], x["scene_id"], x["index"]) for x in items}
    assert ("P2", "2023", "S23", "NDMI") in keys
    b = B.create_batch(projects=["P1"], periods=["2023"], indices=["NDVI"],
                       scenes_by_period={"2023": ["S1"]})
    assert b["items"][0]["scene_id"] == "S1" and b["items"][0]["index"] == "NDVI"
    # 不支持直接给 indices 但没场景时 scene_id 为空（由执行器报错），但至少能建
    b2 = B.create_batch(indices=["NDVI"])
    assert b2["items"][0]["scene_id"] is None


def test_invalid_requests_rejected(store):
    with pytest.raises(B.BatchError):
        _mk(items=[])
    with pytest.raises(B.BatchError):
        _mk(items=[{"scene_id": "S1", "index": "NOT_AN_INDEX"}])
    with pytest.raises(B.BatchError):
        B.create_batch(indices=[])
    with pytest.raises(B.BatchError):
        B.get_batch("b_not_exist")


# ---------- 混合成功失败 / 进度 ----------
def test_mixed_results_progress_and_partial_success(store):
    b = _mk(items=[
        {"scene_id": "S1", "index": "NDVI"},
        {"scene_id": "S2", "index": "NDVI"},
        {"scene_id": "S3", "index": "NDMI"},
    ])
    calls = []

    def runner(it):
        calls.append(it["item_id"])
        if it["scene_id"] == "S2":
            return {"error": "缺 nir 波段"}
        return {"tif": f"/out/{it['scene_id']}_{it['index']}.tif",
                "index": it["index"], "scene_id": it["scene_id"]}

    out = B.run_batch_sync(b["batch_id"], runner)
    assert out["status"] == "partial_success"
    assert out["status_label"] == "部分成功"
    pr = out["progress"]
    assert pr["total"] == 3 and pr["success"] == 2 and pr["failed"] == 1
    assert pr["percent"] == 100.0 and pr["remaining"] == 0
    assert len(calls) == 3
    s2 = [it for it in out["items"] if it["scene_id"] == "S2"][0]
    assert s2["status"] == "failed" and "nir" in s2["error"]
    assert s2["attempts"] == 1 and s2["duration_s"] is not None
    ok = [it for it in out["items"] if it["status"] == "success"][0]
    assert ok["result"]["tif"].endswith(".tif")

    # 全部成功 -> done；全部失败 -> failed
    b2 = _mk(items=[{"scene_id": "S1", "index": "NDVI"}])
    assert B.run_batch_sync(b2["batch_id"], lambda it: {"tif": "x.tif"})["status"] == "done"
    b3 = _mk(items=[{"scene_id": "S1", "index": "NDVI"}])
    assert B.run_batch_sync(b3["batch_id"], lambda it: {"error": "boom"})["status"] == "failed"

    # 执行器抛异常也只记该子项失败，不中断批次
    b4 = _mk(items=[{"scene_id": "S1", "index": "NDVI"},
                    {"scene_id": "S2", "index": "NDVI"}])

    def boom(it):
        if it["scene_id"] == "S1":
            raise RuntimeError("磁盘满")
        return {"tif": "y.tif"}

    out4 = B.run_batch_sync(b4["batch_id"], boom)
    assert out4["status"] == "partial_success"
    f = [it for it in out4["items"] if it["status"] == "failed"][0]
    assert "磁盘满" in f["error"]


# ---------- 取消 ----------
def test_cancel_marks_pending_cancelled_and_stops(store):
    b = _mk(items=[{"scene_id": f"S{i}", "index": "NDVI"} for i in range(3)])
    c = B.cancel_batch(b["batch_id"])
    assert c["status"] == "cancelled"
    assert c["progress"]["cancelled"] == 3 and c["progress"]["pending"] == 0
    assert all(it["status"] == "cancelled" for it in c["items"])
    calls = []
    out = B.run_batch_sync(b["batch_id"], lambda it: calls.append(1) or {"tif": "x"})
    assert calls == [] and out["status"] == "cancelled"


def test_cancel_mid_run_keeps_finished_and_skips_rest(store):
    b = _mk(items=[{"scene_id": f"S{i}", "index": "NDVI"} for i in range(3)])
    seen = []

    def runner(it):
        seen.append(it["scene_id"])
        if len(seen) == 1:
            B.cancel_batch(b["batch_id"])      # 模拟运行中被用户取消
        return {"tif": f"{it['scene_id']}.tif"}

    out = B.run_batch_sync(b["batch_id"], runner)
    assert len(seen) == 1                     # 后续项不再发起
    assert out["status"] == "cancelled"
    sts = [it["status"] for it in out["items"]]
    assert sts == ["success", "cancelled", "cancelled"]


# ---------- 失败子项重试 ----------
def test_retry_only_failed_items_and_keeps_success(store):
    b = _mk(items=[
        {"scene_id": "S1", "index": "NDVI"},
        {"scene_id": "S2", "index": "NDVI"},
        {"scene_id": "S1", "index": "NDMI"},
    ])
    calls = {"n": 0}

    def runner(it):
        calls["n"] += 1
        if it["scene_id"] == "S2":
            return {"error": "云量过高"}
        return {"tif": f"/pub/{it['scene_id']}_{it['index']}.tif"}

    first = B.run_batch_sync(b["batch_id"], runner)
    assert first["status"] == "partial_success"
    ok_before = {it["item_id"]: it["result"]["tif"] for it in first["items"]
                 if it["status"] == "success"}
    calls["n"] = 0

    # 重试（不立即执行）：只有 failed 项回到 pending
    r = B.retry_failed(b["batch_id"], run=False)
    assert r["requeued_count"] == 1
    sts = {it["item_id"]: it["status"] for it in r["items"]}
    assert sorted(sts.values()) == ["pending", "success", "success"]
    assert r["retries"][-1]["count"] == 1

    # 重跑：成功项不再执行（不覆盖已发布文件），只跑失败项
    out = B.run_batch_sync(b["batch_id"], lambda it: {"tif": f"/pub2/{it['scene_id']}.tif"})
    assert calls["n"] == 0
    assert out["status"] == "done"
    assert out["progress"]["success"] == 3
    s2 = [it for it in out["items"] if it["scene_id"] == "S2"][0]
    assert s2["status"] == "success" and s2["attempts"] == 2
    assert s2["result"]["tif"] == "/pub2/S2.tif"
    # 原有成功项的产物路径未被覆盖
    for it in out["items"]:
        if it["item_id"] in ok_before:
            assert it["result"]["tif"] == ok_before[it["item_id"]]
            assert it["attempts"] == 1

    # 无失败项时重试为空操作
    r2 = B.retry_failed(b["batch_id"])
    assert r2["requeued_count"] == 0 and r2["status"] == "done"


def test_retry_run_flag_requeues_for_background(store):
    b = _mk(items=[{"scene_id": "S1", "index": "NDVI"}])
    B.run_batch_sync(b["batch_id"], lambda it: {"error": "临时失败"})
    r = B.retry_failed(b["batch_id"], run=True,
                       runner=lambda it: {"tif": "retry.tif"})
    assert r["requeued_count"] == 1
    out = B.wait_batch(b["batch_id"], timeout=10)
    assert out["status"] == "done"
    assert out["items"][0]["result"]["tif"] == "retry.tif"


# ---------- 多项目排队（后台 FIFO 串行） ----------
def test_queue_two_batches_fifo_serial(store):
    b1 = _mk(name="项目A", project_id="PA",
             items=[{"project_id": "PA", "scene_id": "A1", "index": "NDVI"},
                    {"project_id": "PA", "scene_id": "A2", "index": "NDVI"}])
    b2 = _mk(name="项目B", project_id="PB",
             items=[{"project_id": "PB", "scene_id": "B1", "index": "NDMI"}])
    order = []

    def slow_runner(it):
        order.append(it["scene_id"])
        time.sleep(0.03)
        return {"tif": f"{it['scene_id']}.tif"}

    B.enqueue_batch(b1["batch_id"], slow_runner)
    B.enqueue_batch(b2["batch_id"], slow_runner)
    o1 = B.wait_batch(b1["batch_id"], timeout=15)
    o2 = B.wait_batch(b2["batch_id"], timeout=15)
    assert o1["status"] == "done" and o2["status"] == "done"
    # 串行 FIFO：批次 1 的两项全部完成后才轮到批次 2
    assert order == ["A1", "A2", "B1"]
    assert B.exec_order().index(b1["batch_id"]) < B.exec_order().index(b2["batch_id"])
    # 按项目筛选
    assert [x["batch_id"] for x in B.list_batches(project_id="PB")] == [b2["batch_id"]]


# ---------- 导出 ----------
def test_export_batch_csv_and_json(store, tmp_path):
    b = _mk(name="导出测试", project_id="P1", items=[
        {"project_id": "P1", "period": "2023", "scene_id": "S1", "index": "NDVI"},
        {"project_id": "P1", "period": "2024", "scene_id": "S2", "index": "NDWI",
         "formula_id": "ndwi"},
    ])

    def runner(it):
        if it["scene_id"] == "S2":
            return {"error": "缺 swir1"}
        return {"tif": "/o/S1.tif"}

    B.run_batch_sync(b["batch_id"], runner)
    out = B.export_batch(b["batch_id"], out_dir=str(tmp_path / "exp"))
    assert os.path.getsize(out["csv"]) > 0 and os.path.getsize(out["json"]) > 0
    assert out["rows"] == 2
    with open(out["csv"], "rb") as f:
        raw = f.read()
    assert raw.startswith(b"\xef\xbb\xbf")          # UTF-8 BOM，Excel 可直接打开
    with open(out["csv"], encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    r1 = [r for r in rows if r["scene_id"] == "S2"][0]
    assert r1["index"] == "NDWI" and r1["formula_id"] == "ndwi"
    assert r1["entry"] == "NDWI_NIR" and r1["status"] == "failed"
    assert "swir1" in r1["error"] and r1["period"] == "2024"
    with open(out["json"], encoding="utf-8") as f:
        j = json.load(f)
    assert j["progress"]["failed"] == 1 and len(j["rows"]) == 2
    assert j["status"] == "partial_success"
    # 行接口与导出字段一致
    assert [r["item_id"] if "item_id" in r else r["scene_id"]
            for r in B.batch_rows(b["batch_id"])] == ["S1", "S2"]
