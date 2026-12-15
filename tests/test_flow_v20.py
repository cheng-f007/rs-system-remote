# -*- coding: utf-8 -*-
"""M09-02/03/04 自动化流程引擎测试（V2.0）。

覆盖：执行标识（同快照去重、主动重算新编号关联前批）；八步全链路（检索->优选->下载->
质量复核->预处理指数->统计->图斑->待复核报告）步骤输入/输出/耗时/状态/失败原因/重试次数/
继续条件；断点恢复（已成功步骤不重跑，下载完成后重启只补一次计算）；按失败步骤重试；
取消；缺测发布说明不造假值；候选替换；磁盘/并发预算暂停与恢复；
跳过不计成功；任务记录导出与项目进度视图。
"""
import csv
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import flow as F  # noqa: E402
from backend import flow_reports as FR  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(F, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(FR, "REPORTS_PATH", str(tmp_path / "report_versions.json"))
    return tmp_path


def _ok_adapters(**over):
    calls = []
    defaults = {
        "search": lambda ctx: {"candidates": [
            {"id": "P1", "name": "S2A_20261101", "date": "2026-11-01", "cloud": 5},
            {"id": "P2", "name": "S2A_20261111", "date": "2026-11-11", "cloud": 8}]},
        "select": lambda ctx: {"product": {"id": "P1", "name": "S2A_20261101",
                                           "date": "2026-11-01"},
                               "alternatives": [], "rejected": []},
        "download": lambda ctx: {"scene_id": "scene-1", "cached": False},
        "quality": lambda ctx: {"passed": True, "cloud": 5},
        "process": lambda ctx: {"results": [{"index": "NDVI", "tif": "/out/ndvi.tif",
                                             "scene_id": "scene-1"}], "ok": 1, "failed": 0},
        "stats": lambda ctx: {"zones": [], "areas": {"monitoring_km2": 3.2}},
        "patches": lambda ctx: {"patches": []},
        "report": lambda ctx: {"report_id": "r_x", "version": 1, "status": "draft"},
    }

    def wrap(key, fn):
        def w(ctx):
            calls.append(key)
            return fn(ctx)
        return w
    # budget 不在默认注入里：未显式覆盖时使用真实预算适配器（磁盘/并发）

    ad = {k: wrap(k, fn) for k, fn in defaults.items()}
    ad.update(over)
    return ad, calls


TEMPLATE = {"id": "veg_restoration", "version": 1, "spec_hash": "abc123", "indices": ["NDVI"]}
CFG = {"bbox": [116.3, 39.9, 116.32, 39.92], "days": 30, "source": "sentinel",
       "max_cloud": 20, "min_coverage": 80, "indices": ["NDVI"]}


def _mk(**kw):
    params = dict(project_id="P1", period="2026-11", template=TEMPLATE,
                  cycle="monthly", boundary_version=2, params={"NDVI": {}},
                  config=CFG, policy={"min_free_bytes": 0})
    params.update(kw)
    return F.create_run(**params)


# ---------- 执行标识 ----------
def test_execution_id_stable_and_sensitive(store):
    a = F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=2,
                            template=TEMPLATE, product_ids=["B", "A"],
                            params={"NDVI": {"x": 1}})
    b = F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=2,
                            template=TEMPLATE, product_ids=["A", "B"],
                            params={"NDVI": {"x": 1}})
    assert a == b and a.startswith("ex_")
    # 模板版本 / 边界版本 / 参数 / 期次 变化 -> 标识变化
    assert a != F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=3,
                                    template=TEMPLATE, product_ids=["A", "B"],
                                    params={"NDVI": {"x": 1}})
    t2 = dict(TEMPLATE, version=2)
    assert a != F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=2,
                                    template=t2, product_ids=["A", "B"],
                                    params={"NDVI": {"x": 1}})
    assert a != F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=2,
                                    template=TEMPLATE, product_ids=["A", "B"],
                                    params={"NDVI": {"x": 2}})
    t3 = dict(TEMPLATE, spec_hash="diff")
    assert a != F.make_execution_id("P1", "2026-11", cycle="monthly", boundary_version=2,
                                    template=t3, product_ids=["A", "B"],
                                    params={"NDVI": {"x": 1}})
    assert a != F.make_execution_id("P1", "2026-12", cycle="monthly", boundary_version=2,
                                    template=TEMPLATE, product_ids=["A", "B"],
                                    params={"NDVI": {"x": 1}})


# ---------- 八步全链路 ----------
def test_full_flow_success_records_every_step(store):
    ad, calls = _ok_adapters()
    run = _mk()
    assert run["status"] == "pending" and len(run["steps"]) == 8
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "success"
    assert out["summary"]["success"] == 8 and out["summary"]["failed"] == 0
    assert calls == ["search", "select", "download", "quality", "process",
                     "stats", "patches", "report"]
    for st in out["steps"]:
        assert st["status"] == "success"
        assert st["attempts"] == 1
        assert st["started_at"] and st["finished_at"] and st["duration_s"] is not None
        assert st["continue_if"]
        assert st["outputs"] is not None
        assert "inputs" in st
        if st["step"] == "search":
            assert st["inputs"]["bbox"] == CFG["bbox"]
        if st["step"] == "process":
            assert st["inputs"]["indices"] == ["NDVI"]
        if st["step"] == "download":
            assert st["inputs"]["product_id"] == "P1"
    assert out["started_at"] and out["finished_at"]
    assert out["execution_id"].startswith("ex_")

    # 已成功运行再次 run_flow 不重复执行
    ad2, calls2 = _ok_adapters()
    again = F.run_flow(run["run_id"], ad2)
    assert calls2 == [] and again["status"] == "success"


def test_idempotent_duplicate_and_force_recompute(store):
    ad, calls = _ok_adapters()
    r1 = _mk()
    F.run_flow(r1["run_id"], ad)
    assert r1 and F.get_run(r1["run_id"])["status"] == "success"

    # 同一执行标识再次创建 -> 直接标重复跳过，不执行
    r2 = _mk()
    assert r2["status"] == "skipped_duplicate"
    assert r2["duplicate_of"] == r1["run_id"]
    assert all(s["status"] == "skipped" for s in r2["steps"])
    ad2, calls2 = _ok_adapters()
    F.run_flow(r2["run_id"], ad2)
    assert calls2 == []
    # 主动重算：新运行编号 + 关联前一批次
    r3 = _mk(force=True)
    assert r3["run_id"] != r1["run_id"]
    assert r3["previous_run_id"] == r1["run_id"] and r3["parent_run_id"] == r1["run_id"]
    assert r3["status"] == "pending"
    ad3, calls3 = _ok_adapters()
    out3 = F.run_flow(r3["run_id"], ad3)
    assert out3["status"] == "success" and len(calls3) == 8


# ---------- 断点恢复与幂等 ----------
def test_resume_only_runs_remaining_steps_after_restart(store):
    state = {"process_fail": True}
    calls = []

    def process(ctx):
        calls.append("process")
        if state["process_fail"]:
            return {"error": "内存不足"}
        return {"results": [{"index": "NDVI", "tif": "/o/x.tif"}], "ok": 1, "failed": 0}

    def probe(name, fn):
        def w(ctx):
            calls.append(name)
            return fn(ctx)
        return w

    ad, _ = _ok_adapters(
        search=probe("search", lambda c: {"candidates": [{"id": "P1", "date": "2026-11-11"}]}),
        select=probe("select", lambda c: {"product": {"id": "P1", "name": "S"}, "alternatives": []}),
        download=probe("download", lambda c: {"scene_id": "scene-1", "cached": False}),
        quality=probe("quality", lambda c: {"passed": True}),
        process=process,
        stats=probe("stats", lambda c: {"zones": []}),
        patches=probe("patches", lambda c: {"patches": []}),
        report=probe("report", lambda c: {"report_id": "r1"}),
    )
    run = _mk()
    out1 = F.run_flow(run["run_id"], ad)
    assert out1["status"] == "failed"
    proc = [s for s in out1["steps"] if s["step"] == "process"][0]
    assert proc["status"] == "failed" and "内存不足" in proc["error"]
    assert proc["attempts"] == 1
    # 下游步骤保持 pending 等待恢复
    nxt = [s for s in out1["steps"] if s["step"] == "stats"][0]
    assert nxt["status"] == "pending"
    assert calls == ["search", "select", "download", "quality", "process"]

    # 模拟重启后恢复：search/select/download/quality 不再跑，只补 process 及之后
    calls.clear()
    state["process_fail"] = False
    out2 = F.resume_run(run["run_id"], ad)
    assert out2["status"] == "success"
    assert calls == ["process", "stats", "patches", "report"]     # download 不重复
    dl = [s for s in out2["steps"] if s["step"] == "download"][0]
    assert dl["attempts"] == 1                                     # 未重复尝试
    p2 = [s for s in out2["steps"] if s["step"] == "process"][0]
    assert p2["attempts"] == 2                                     # 失败后重试 1 次
    # 再 resume 已成功 -> 无操作
    calls.clear()
    out3 = F.resume_run(run["run_id"], ad)
    assert calls == [] and out3["status"] == "success"


def test_retry_run_logs_and_retries_failed_step_only(store):
    flag = {"fail": True}
    calls = []

    def process(ctx):
        calls.append("process")
        return {"error": "临时失败"} if flag["fail"] else {"results": [{"index": "NDVI"}], "ok": 1}

    ad, _ = _ok_adapters(process=process)
    run = _mk()
    F.run_flow(run["run_id"], ad)
    assert F.get_run(run["run_id"])["status"] == "failed"
    calls.clear()
    flag["fail"] = False
    out = F.retry_run(run["run_id"], ad)
    assert out["status"] == "success"
    assert calls == ["process"]
    assert out["retries"][-1]["kind"] == "retry_failed"
    assert out["retries"][-1]["steps"] == ["process"]
    # 无失败步骤时重试为空操作
    r2 = F.retry_run(run["run_id"], ad)
    assert len(r2["retries"]) == 1 and r2["status"] == "success"


# ---------- 取消 ----------
def test_cancel_marks_pending_steps_cancelled(store):
    ad, calls = _ok_adapters()
    run = _mk()
    c = F.cancel_run(run["run_id"])
    assert c["status"] == "cancelled"
    assert all(s["status"] == "cancelled" for s in c["steps"])
    # 取消后 run_flow 不再执行
    ad2, calls2 = _ok_adapters()
    F.run_flow(run["run_id"], ad2)
    assert calls2 == []


def test_cancel_during_run_stops_downstream(store):
    run = _mk()
    seen = []

    def search(ctx):
        seen.append("search")
        F.cancel_run(ctx["run"]["run_id"])    # 运行中被取消
        return {"candidates": [{"id": "P1", "date": "2026-11-01"}]}

    ad, _ = _ok_adapters(search=search)
    out = F.run_flow(run["run_id"], ad)
    assert seen == ["search"]
    assert out["status"] == "cancelled"
    sts = {s["step"]: s["status"] for s in out["steps"]}
    assert sts["search"] == "success"
    assert sts["select"] == "cancelled" and sts["report"] == "cancelled"


# ---------- 缺测 ----------
def test_missing_publishes_reason_without_fake_values(store):
    ad, calls = _ok_adapters(search=lambda ctx: {
        "missing": True, "reason": "近 30 天窗口无满足云量阈值的影像",
        "searched": 0, "window": {"days": 30}})
    run = _mk()
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "missing"
    assert out["missing"]["reason"].startswith("近 30 天窗口无满足云量")
    assert out["missing"]["step"] == "search"
    assert "不生成" in out["missing"]["note"]
    ss = {s["step"]: s for s in out["steps"]}
    assert ss["search"]["status"] == "missing"
    # 下游步骤全部 skipped(blocked_by=missing)，没有任何成功步骤会产出指数值
    for name in ("select", "download", "quality", "process", "stats", "patches", "report"):
        assert ss[name]["status"] == "skipped"
        assert ss[name].get("blocked_by") == "missing"
        assert "缺测" in ss[name]["note"]
    assert out["summary"]["success"] == 0
    assert calls == []      # 只调用了 search

    # 缺测后补上新影像 -> resume 清空缺测并继续
    ad2, calls2 = _ok_adapters()
    out2 = F.resume_run(run["run_id"], ad2)
    assert out2["status"] == "success" and out2["missing"] is None
    assert calls2 == ["search", "select", "download", "quality", "process",
                      "stats", "patches", "report"]


# ---------- 候选替换 ----------
def test_candidate_replace_on_download_failure(store):
    dl_calls = []

    def download(ctx):
        prod = (ctx["outputs"].get("select") or {}).get("product") or {}
        dl_calls.append(prod.get("id"))
        if prod.get("id") == "P1":
            return {"error": "下载失败：通道超时"}
        return {"scene_id": "scene-2", "cached": False}

    ad, _ = _ok_adapters(
        select=lambda ctx: {"product": {"id": "P1", "name": "S1", "date": "2026-11-11"},
                            "alternatives": [{"id": "P2", "name": "S2", "date": "2026-11-01"}],
                            "rejected": []},
        download=download)
    run = _mk(policy={"candidate_replace": True, "max_replace": 3})
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "success"
    assert dl_calls == ["P1", "P2"]
    assert out["replace_count"] == 1
    sel = [s for s in out["steps"] if s["step"] == "select"][0]
    assert "候选替换" in sel["note"]
    dl = [s for s in out["steps"] if s["step"] == "download"][0]
    assert dl["outputs"]["scene_id"] == "scene-2"

    # 不允许替换时直接失败
    run2 = _mk(period="2026-12", policy={"candidate_replace": False})
    ad2, _ = _ok_adapters(download=lambda ctx: {"error": "下载失败"})
    out2 = F.run_flow(run2["run_id"], ad2)
    assert out2["status"] == "failed"


# ---------- 预算 ----------
def test_disk_budget_pauses_and_resumes(store):
    ad, calls = _ok_adapters()
    run = _mk(policy={"min_free_bytes": 10 ** 18})     # 远超剩余磁盘
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "paused"
    assert "磁盘" in out["notes"] and "保留现有成果" in out["notes"]
    assert calls == []                                   # 预算不足不启动任何步骤
    assert all(s["status"] == "pending" for s in out["steps"])

    # 预算恢复后 resume
    ad2, calls2 = _ok_adapters(budget=lambda ctx: {"ok": True})
    out2 = F.resume_run(run["run_id"], ad2)
    assert out2["status"] == "success" and len(calls2) == 8


def test_concurrency_budget_blocks_second_run(store):
    # 造一个运行中的 run
    other = _mk(period="2026-10")
    rec = F.get_run(other["run_id"])
    rec["status"] = "running"
    F._write_run(rec)
    ad, calls = _ok_adapters()
    run = _mk(period="2026-11", policy={"max_concurrent": 1})
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "paused" and "并发" in out["notes"]
    assert calls == []


# ---------- 跳过不计成功 ----------
def test_skipped_step_not_counted_as_success(store):
    ad, _ = _ok_adapters(stats=lambda ctx: {"skip": True, "reason": "未配置分区统计执行器"})
    run = _mk()
    out = F.run_flow(run["run_id"], ad)
    assert out["status"] == "partial"          # 不是 success
    assert out["summary"]["success"] == 7 and out["summary"]["skipped"] == 1
    st = [s for s in out["steps"] if s["step"] == "stats"][0]
    assert st["status"] == "skipped" and "未配置" in st["note"]


# ---------- 导出与项目视图 ----------
def test_export_runs_and_project_status(store, tmp_path):
    # 一条成功、一条失败
    ad, _ = _ok_adapters()
    r1 = _mk(period="2026-11")
    F.run_flow(r1["run_id"], ad)
    ad2, _ = _ok_adapters(process=lambda ctx: {"error": "场景缺波段"})
    r2 = _mk(period="2026-12")
    F.run_flow(r2["run_id"], ad2)
    # 待复核报告计数（report 步骤调用了 create_draft 的话，这里用默认 report adapter 才有）
    FR.create_draft("P1", "2026-11", {"indices": {}, "params": {}, "patches": [], "areas": {}})

    rows = F.run_rows(r1["run_id"])
    assert len(rows) == 8 and rows[0]["step"] == "search"
    assert rows[0]["run_status"] == "success" and rows[0]["step_status"] == "success"

    out = F.export_runs(project_id="P1", out_dir=str(tmp_path / "exp"))
    assert os.path.getsize(out["csv"]) > 0 and os.path.getsize(out["json"]) > 0
    assert out["runs"] == 2 and out["rows"] == 16
    with open(out["csv"], encoding="utf-8-sig", newline="") as f:
        crows = list(csv.DictReader(f))
    assert len(crows) == 16
    assert {r["run_status"] for r in crows} == {"success", "failed"}

    st = F.project_flow_status("P1")
    assert st["runs_total"] == 2
    assert st["latest"]["period"] == "2026-12"
    assert st["pending_review"] == 1
    assert any(a["status"] == "failed" for a in st["anomalies"])
    assert st["counts"]["success"] == 1 and st["counts"]["failed"] == 1


def test_create_run_validation(store):
    with pytest.raises(F.FlowError):
        F.create_run("", "2026-11")
    with pytest.raises(F.FlowError):
        F.create_run("P1", "")
    with pytest.raises(F.FlowError):
        F.get_run("run_nope")
