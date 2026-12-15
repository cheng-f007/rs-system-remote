# -*- coding: utf-8 -*-
"""M09-01/02 调度集成测试（V2.0）。

覆盖：周期调度字段与下次时间预览、暂停/恢复/手动触发（30 秒口径记录）、
到期执行后按周期推进 next_run 并记录漏跑补跑、项目级模板快照全链路
（相同快照自动/手动同执行标识去重、边界带孔几何与版本原样传入 clip、
模板阈值/参数/公式写入配置）、相关路由。
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import scheduler as sched  # noqa: E402
from backend import cycle as cycle_mod  # noqa: E402
from backend import flow as flow_mod  # noqa: E402
from backend import flow_reports as flow_reports_mod  # noqa: E402
from backend import projects as projects_mod  # noqa: E402

TZ8 = timezone(timedelta(hours=8))


@pytest.fixture
def sched_store(tmp_path, monkeypatch):
    monkeypatch.setattr(sched, "SCHED_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setattr(flow_mod, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(flow_reports_mod, "REPORTS_PATH",
                        str(tmp_path / "reports.json"))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH",
                        str(tmp_path / "projects.json"))
    # 防止测试中误启动真实调度线程
    monkeypatch.setattr(sched, "_started", True)
    return tmp_path


# ---------- 周期字段 / 预览 / 暂停恢复 / 手动触发 ----------
def test_add_schedule_cycle_fields_and_preview(sched_store):
    it = sched.add_schedule({
        "name": "月度植被", "kind": "optical", "bbox": [116.3, 39.9, 116.32, 39.92],
        "cycle": "monthly", "cycle_day": 31, "cycle_time": "02:00",
        "tz": "Asia/Shanghai", "source": "sentinel",
    })
    assert it["cycle"] == "monthly" and it["cycle_day"] == 31
    assert it["tz"] == "Asia/Shanghai" and it["cycle_time"] == "02:00"
    assert it["catchup"] is True and it["max_catchup"] == 3

    pv = sched.preview_schedule(it["id"], n=3)
    assert len(pv["next"]) == 3
    dates = [x["date"] for x in pv["next"]]
    assert dates == sorted(dates)
    # 月度 31 日：非 31 天的月份回退到当月最后一天
    for x in pv["next"]:
        d = datetime.strptime(x["date"], "%Y-%m-%d")
        assert d.day == min(31, [31, 29 if (d.year % 4 == 0) else 28, 31, 30, 31, 30,
                                 31, 31, 30, 31, 30, 31][d.month - 1])
    assert pv["cycle"] == "monthly"

    # 改周期字段 -> 自动重算 next_run
    before = it["next_run"]
    up = sched.update_schedule(it["id"], {"cycle": "daily", "cycle_time": "03:30"})
    assert up["cycle"] == "daily"
    assert up["next_run"] != before and up["next_run"] > time.time() - 5

    # 未知任务预览返回 None
    assert sched.preview_schedule("nope") is None


def test_pause_resume_trigger_and_wake(sched_store):
    it = sched.add_schedule({"name": "任务A", "kind": "optical",
                             "bbox": [116.3, 39.9, 116.32, 39.92],
                             "cycle": "daily", "cycle_time": "02:00"})
    sid = it["id"]
    p = sched.pause_schedule(sid)
    assert p["enabled"] is False and p["paused"] is True and p["paused_at"]

    t0 = time.time()
    r = sched.resume_schedule(sid)
    assert r["enabled"] is True and r["paused"] is False
    # RS-08：恢复/重新启用后立即到期，由循环/唤醒在 30 秒内启动
    assert r["next_run"] <= time.time() and r["enable_requested_at"] >= t0 - 1
    assert sched._wake_event.is_set()

    # 手动触发：即使暂停也立即到期，并标记 trigger_once
    sched.pause_schedule(sid)
    tr = sched.trigger_schedule(sid)
    assert tr["trigger_once"] is True and tr["next_run"] <= time.time()
    assert sched.trigger_schedule("nope") is None


def test_run_due_advances_by_cycle_and_records_missed(sched_store, monkeypatch):
    monkeypatch.setattr(sched, "_run_schedule", lambda item: "执行完成")
    it = sched.add_schedule({"name": "日更", "kind": "optical",
                             "bbox": [116.3, 39.9, 116.32, 39.92],
                             "cycle": "daily", "cycle_time": "02:00",
                             "catchup": True, "max_catchup": 30})
    # 把下次执行时间拨回 5 天前，模拟停机 5 天后的补跑
    items = sched.load_schedules()
    items[0]["next_run"] = time.time() - 5 * 86400
    items[0]["enabled"] = True
    sched.save_schedules(items)
    scheduled = items[0]["next_run"]
    expected = cycle_mod.missed_runs(items[0], scheduled, time.time(), max_catchup=30)
    assert len(expected) >= 4

    sched._run_due(dict(items[0]))
    after = sched.load_schedules()[0]
    assert after["last_run"] and after["last_result"].startswith("执行完成")
    assert after["next_run"] > time.time()          # 按周期推进到未来
    assert after["missed_count"] == len(expected)
    assert after["missed_periods"] == [m["period"] for m in expected]
    assert "补跑" in after["last_result"]
    assert after["trigger_once"] is False
    assert after["last_period"] == cycle_mod.period_key(scheduled, "daily",
                                                        "Asia/Shanghai")


def test_run_due_interval_legacy_behaviour(sched_store, monkeypatch):
    monkeypatch.setattr(sched, "_run_schedule", lambda item: "ok")
    it = sched.add_schedule({"name": "旧间隔任务", "kind": "optical",
                             "bbox": [116.3, 39.9, 116.32, 39.92],
                             "interval_hours": 6})
    assert it["cycle"] == "interval"
    sched._run_due(dict(it))
    after = sched.load_schedules()[0]
    assert after["next_run"] > time.time() + 5 * 3600
    assert after["next_run"] <= time.time() + 6 * 3600 + 5


# ---------- 项目级模板快照全链路 ----------
def _fake_adapters(monkeypatch, calls=None):
    calls = calls if calls is not None else []
    ad = {
        "search": lambda ctx: (calls.append("search") or {
            "candidates": [{"id": "P1", "name": "S2A_20261111",
                            "date": "2026-11-11", "cloud": 5}]}),
        "select": lambda ctx: (calls.append("select") or {
            "product": {"id": "P1", "name": "S2A_20261111", "date": "2026-11-11"},
            "alternatives": [], "rejected": []}),
        "download": lambda ctx: (calls.append("download") or {
            "scene_id": "scene-1", "cached": False}),
        "quality": lambda ctx: (calls.append("quality") or {"passed": True}),
        "process": lambda ctx: (calls.append("process") or {
            "results": [{"index": "NDVI", "tif": "/o/ndvi.tif"}], "ok": 1, "failed": 0}),
        "stats": lambda ctx: (calls.append("stats") or {"zones": []}),
        "patches": lambda ctx: (calls.append("patches") or {"patches": []}),
        "report": lambda ctx: (calls.append("report") or {"report_id": "r1"}),
    }
    for k, fn in ad.items():
        monkeypatch.setitem(flow_mod.DEFAULT_ADAPTERS, k, fn)
    return calls


def _mk_project_with_hole():
    p = projects_mod.create_project({"name": "带孔矿", "number": "M09-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai"})
    # 外环 + 内环（带孔边界）：最终输出必须仍带孔
    ring = [[116.30, 39.90], [116.34, 39.90], [116.34, 39.94],
            [116.30, 39.94], [116.30, 39.90]]
    hole = [[116.315, 39.915], [116.325, 39.915], [116.325, 39.925],
            [116.315, 39.925], [116.315, 39.915]]
    gj = {"type": "Polygon", "coordinates": [ring, hole]}
    b = projects_mod.add_boundary(p["project_id"], "monitoring", gj, name="监测范围")
    return p, b


def test_project_flow_uses_template_snapshot_boundary_and_params(sched_store, monkeypatch):
    calls = _fake_adapters(monkeypatch)
    p, b = _mk_project_with_hole()
    item = {"id": "sid-1", "name": "月度植被恢复", "kind": "project",
            "project_id": p["project_id"], "template": {"id": "veg_restoration"},
            "cycle": "monthly", "tz": "Asia/Shanghai", "source": "sentinel",
            "flow_policy": {"candidate_replace": True}}
    msg = sched._run_project_flow(item)
    assert "项目级流程" in msg and "全部成功" in msg
    assert calls == ["search", "select", "download", "quality", "process",
                     "stats", "patches", "report"]

    runs = flow_mod.list_runs(project_id=p["project_id"])
    assert len(runs) == 1
    run = flow_mod.get_run(runs[0]["run_id"])
    # 模板快照：版本/指纹/指数/阈值/参数均落到运行配置，不空传
    assert run["template"]["id"] == "veg_restoration"
    assert run["template"]["version"] == 1 and run["template"]["spec_hash"]
    cfg = run["config"]
    assert cfg["indices"] == ["NDVI", "FVC", "SAVI", "NDMI"]
    assert cfg["max_cloud"] == 20.0 and cfg["min_coverage"] == 85.0
    assert cfg["params"]["FVC"] == {}            # 模板未覆盖该指数参数，空 dict 也不为 None
    assert cfg["bbox"] == b["bbox"]
    # 带孔边界原样传入 clip（保留孔洞），并记录边界版本
    assert (json.loads(json.dumps(cfg["clip"]["geojson"]))
            == json.loads(json.dumps(b["geojson"])))
    assert len(cfg["clip"]["geojson"]["coordinates"]) == 2
    assert cfg["clip"]["boundary_version"] == b["version"] == 1
    assert run["boundary_version"] == 1
    # 执行标识可复算
    assert run["execution_id"] == flow_mod.make_execution_id(
        p["project_id"], run["period"], cycle="monthly", boundary_version=1,
        template=run["template"], params=run["params"])

    # 同一快照再次执行（自动重跑 / 相同快照手动任务）-> 同执行标识，重复跳过
    calls.clear()
    msg2 = sched._run_project_flow(item)
    assert "已有成功运行" in msg2 and calls == []


def test_project_flow_template_formula_and_extra_entries(sched_store, monkeypatch):
    """尾矿库模板：AWEI 阴影/非阴影双公式同批进入配置；Landsat 缺红边 NDRE 不适用。"""
    _fake_adapters(monkeypatch)
    p, b = _mk_project_with_hole()
    item = {"id": "sid-2", "kind": "project", "project_id": p["project_id"],
            "template": {"id": "tailings_water"}, "cycle": "monthly",
            "source": "sentinel"}
    msg = sched._run_project_flow(item)
    assert "项目级流程" in msg
    run = flow_mod.list_runs(project_id=p["project_id"])[0]
    cfg = run["config"]
    assert "AWEI" in cfg["indices"] and "AWEI_NSH" in cfg["indices"]
    assert cfg["params"]["AWEI"].get("formula") == "shadow"
    assert cfg["params"]["AWEI_NSH"].get("formula") == "non_shadow"
    assert cfg["params"]["NDWI"].get("formula") == "mndwi"


def test_project_flow_missing_boundary_reports_reason(sched_store, monkeypatch):
    _fake_adapters(monkeypatch)
    p = projects_mod.create_project({"name": "无边界矿", "number": "M09-02",
                                     "mineral": "煤"})
    msg = sched._run_project_flow({
        "kind": "project", "project_id": p["project_id"],
        "template": {"id": "veg_restoration"}, "cycle": "monthly"})
    assert "缺少边界" in msg or "bbox" in msg


# ---------- 路由 ----------
def test_m09_routes_schedules_flow_reports(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend import app as appmod
    monkeypatch.setattr(sched, "SCHED_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setattr(sched, "_started", True)
    monkeypatch.setattr(flow_mod, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(flow_reports_mod, "REPORTS_PATH",
                        str(tmp_path / "reports.json"))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH",
                        str(tmp_path / "projects.json"))
    monkeypatch.setattr(appmod, "get_results_root", lambda: str(tmp_path / "results"))
    c = TestClient(appmod.app)

    # 周期预览（不落盘）
    pv = c.post("/api/schedules/preview", json={
        "cycle": "monthly", "cycle_day": 31, "cycle_time": "02:00",
        "tz": "Asia/Shanghai", "n": 3}).json()
    assert len(pv["next"]) == 3
    assert all("iso" in x and "period" in x for x in pv["next"])

    # 创建周期任务（daily）
    r = c.post("/api/schedules", json={
        "name": "M09 日更", "kind": "optical",
        "bbox": [116.3, 39.9, 116.32, 39.92],
        "cycle": "daily", "cycle_time": "03:00", "tz": "Asia/Shanghai",
        "catchup": True})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert r.json()["cycle"] == "daily"

    # 非法周期拒绝
    bad = c.post("/api/schedules", json={
        "name": "坏周期", "kind": "optical",
        "bbox": [116.3, 39.9, 116.32, 39.92], "cycle": "hourly"})
    assert bad.status_code == 422

    # 单个任务预览 / 暂停 / 恢复 / 手动触发
    one = c.get(f"/api/schedules/{sid}/preview?n=2").json()
    assert len(one["next"]) == 2
    assert c.post(f"/api/schedules/{sid}/pause").json()["paused"] is True
    res = c.post(f"/api/schedules/{sid}/resume").json()
    assert res["enabled"] is True and res["paused"] is False
    tr = c.post(f"/api/schedules/{sid}/trigger").json()
    assert tr["ok"] is True and tr["schedule"]["trigger_once"] is True
    assert c.get("/api/schedules/nope/preview").status_code == 404
    assert c.post("/api/schedules/nope/trigger").status_code == 404

    # 项目级调度：校验模板与项目字段
    badp = c.post("/api/schedules", json={"name": "项目任务", "kind": "project",
                                          "project_id": "P1"})
    assert badp.status_code == 400
    badt = c.post("/api/schedules", json={
        "name": "项目任务", "kind": "project", "project_id": "P1",
        "template": {"id": "no_such_template"}})
    assert badt.status_code == 400

    # 运行记录：手工创建（不执行 -> 保持 pending）、查询、行、取消
    run = c.post("/api/flow/runs", json={
        "project_id": "P1", "period": "2026-11",
        "template": {"id": "veg_restoration", "version": 1, "spec_hash": "h1"},
        "config": {"bbox": [116.3, 39.9, 116.32, 39.92], "indices": ["NDVI"]},
        "run": False}).json()
    rid = run["run_id"]
    assert run["status"] == "pending" and len(run["steps"]) == 8
    assert c.get(f"/api/flow/runs/{rid}").json()["summary"]["total"] == 8
    rows = c.get(f"/api/flow/runs/{rid}/rows").json()
    assert len(rows["rows"]) == 8
    assert c.get("/api/flow/runs").json()["count"] >= 1
    canceled = c.post(f"/api/flow/runs/{rid}/cancel").json()
    assert canceled["status"] == "cancelled"
    assert c.get("/api/flow/runs/run_nope").status_code == 404

    # 报告两版：draft -> confirm -> diff
    d = c.post("/api/reports/drafts", json={
        "project_id": "P1", "period": "2026-11",
        "payload": {"indices": {"NDVI": {"mean": 0.4}},
                    "params": {"cloud_max": 20},
                    "patches": [{"patch_id": "A", "area_m2": 100.0}],
                    "areas": {"monitoring_km2": 1.0}}}).json()
    assert d["status"] == "draft" and d["version"] == 1
    conf = c.post(f"/api/reports/{d['report_id']}/confirm",
                  json={"reviewer": "张三", "note": "通过"}).json()
    assert conf["status"] == "confirmed"
    # 重复确认拒绝
    assert c.post(f"/api/reports/{d['report_id']}/confirm", json={}).status_code == 400
    d2 = c.post("/api/reports/drafts", json={
        "project_id": "P1", "period": "2026-11",
        "payload": {"indices": {"NDVI": {"mean": 0.5}},
                    "params": {"cloud_max": 20},
                    "patches": [{"patch_id": "A", "area_m2": 100.0}],
                    "areas": {"monitoring_km2": 1.0}}}).json()
    assert d2["version"] == 2 and d2["parent_id"] == d["report_id"]
    diff = c.get("/api/reports/diff", params={"a": d["report_id"],
                                               "b": d2["report_id"]}).json()
    assert diff["indices"]["changed"]["NDVI"]["mean"]["delta"] == pytest.approx(0.1)
    assert c.get(f"/api/reports/{d['report_id']}").json()["status"] == "confirmed"
    assert c.get("/api/reports/r_nope").status_code == 404
    lst = c.get("/api/reports", params={"project_id": "P1"}).json()
    assert lst["count"] == 2
