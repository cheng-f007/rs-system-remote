# -*- coding: utf-8 -*-
"""F02 复验整改回归：手动与调度共用项目边界 + 模板快照生成器。

覆盖复验报告 F02：
1. 页面原始请求（只带 project_id/period/template{id}/cycle）经统一解析器创建运行；
2. 调度路径使用同一解析器：同一项目+期次+模板产生完全一致的模板快照、
   生效边界版本、期次窗口、指数/参数/阈值；
3. 按期次生效日期选择边界版本（不选未来生效边界）；
4. 缺边界 / 缺模板 / 未知模板在创建运行前 400 返回逐条可操作提示（problems）。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import flow as flow_mod  # noqa: E402
from backend import flow_config  # noqa: E402
from backend import flow_reports as flow_reports_mod  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import scheduler as sched  # noqa: E402


@pytest.fixture
def flow_env(tmp_path, monkeypatch):
    monkeypatch.setattr(sched, "SCHED_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setattr(sched, "_started", True)
    monkeypatch.setattr(flow_mod, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(flow_reports_mod, "REPORTS_PATH", str(tmp_path / "reports.json"))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH", str(tmp_path / "projects.json"))
    return tmp_path


def _poly(off=0.0):
    return {"type": "Polygon", "coordinates": [[
        [116.30 + off, 39.90], [116.34 + off, 39.90],
        [116.34 + off, 39.94], [116.30 + off, 39.94],
        [116.30 + off, 39.90]]]}


def _mk_project():
    p = projects_mod.create_project({"name": "F02 矿", "number": "F02-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai",
                                     "default_source": "sentinel"})
    b1 = projects_mod.add_boundary(p["project_id"], "monitoring", _poly(0.0),
                                   name="一期范围", effective_date="2025-01-01")
    b2 = projects_mod.add_boundary(p["project_id"], "monitoring", _poly(0.01),
                                   name="二期范围", effective_date="2025-03-01")
    return p, b1, b2


def test_f02_manual_raw_page_payload_uses_shared_resolver(flow_env, monkeypatch):
    from fastapi.testclient import TestClient
    from backend import app as appmod
    monkeypatch.setattr(appmod, "get_results_root", lambda: str(flow_env / "results"))
    p, b1, b2 = _mk_project()
    c = TestClient(appmod.app)

    # 页面原始载荷：不含 config / bbox / params，仅 project_id/period/template/cycle
    r = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-02",
        "template": {"id": "veg_restoration"}, "cycle": "monthly",
        "force": False, "run": False})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["status"] == "pending" and len(run["steps"]) == 8
    tpl = run["template"]
    assert tpl["id"] == "veg_restoration" and tpl["version"] == 1 and tpl["spec_hash"]
    cfg = run["config"]
    # 2025-02 应选中 2025-01-01 生效的一期边界，而不是 3 月才生效的二期
    assert json.loads(json.dumps(cfg["clip"]["geojson"])) == json.loads(json.dumps(b1["geojson"]))
    assert cfg["boundary_id"] == b1["boundary_id"]
    assert cfg["boundary_version"] == b1["version"]
    assert cfg["period_window"]["start"] == "2025-02-01"
    assert cfg["period_window"]["end"] == "2025-02-28"
    assert cfg["period_window"]["tz"] == "Asia/Shanghai"
    assert cfg["indices"] == ["NDVI", "FVC", "SAVI", "NDMI"]
    assert cfg["max_cloud"] == 20.0 and cfg["min_coverage"] == 85.0
    assert cfg["template_id"] == "veg_restoration"

    # 4 月期次切换到二期边界，模板快照指纹保持一致（同版本同 spec）
    r2 = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-04",
        "template": {"id": "veg_restoration"}, "cycle": "monthly", "run": False})
    assert r2.status_code == 200, r2.text
    run2 = r2.json()
    assert run2["config"]["boundary_id"] == b2["boundary_id"]
    assert json.loads(json.dumps(run2["config"]["clip"]["geojson"])) == json.loads(json.dumps(b2["geojson"]))
    assert run2["template"]["spec_hash"] == tpl["spec_hash"]


def test_f02_schedule_and_manual_share_snapshot_and_config(flow_env, monkeypatch):
    from fastapi.testclient import TestClient
    from backend import app as appmod
    monkeypatch.setattr(appmod, "get_results_root", lambda: str(flow_env / "results"))
    p, b1, _b2 = _mk_project()

    # 调度路径：捕获流程运行记录（适配器全部替换为假实现，仍走真实配置解析）
    calls = []
    fake = {
        "budget": lambda ctx: {"ok": True, "reason": ""},
        "search": lambda ctx: (calls.append("search") or {"candidates": []}),
        "select": lambda ctx: (calls.append("select") or {"product": {}}),
        "download": lambda ctx: (calls.append("download") or {"scene_id": "S"}),
        "quality": lambda ctx: (calls.append("quality") or {"passed": True}),
        "process": lambda ctx: (calls.append("process") or {"results": []}),
        "stats": lambda ctx: (calls.append("stats") or {"zones": []}),
        "patches": lambda ctx: (calls.append("patches") or {"patches": []}),
        "report": lambda ctx: (calls.append("report") or {"report_id": "r1"}),
    }
    for k, fn in fake.items():
        monkeypatch.setitem(flow_mod.DEFAULT_ADAPTERS, k, fn)
    item = {"id": "sid-f02", "kind": "project", "project_id": p["project_id"],
            "template": {"id": "veg_restoration"}, "cycle": "monthly",
            "tz": "Asia/Shanghai", "source": "sentinel",
            "last_period": "2025-02",
            "flow_policy": {"candidate_replace": True}}
    msg = sched._run_project_flow(item)
    assert "项目级流程" in msg and "全部成功" in msg
    sched_run = flow_mod.list_runs(project_id=p["project_id"])[0]

    c = TestClient(appmod.app)
    r = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-02",
        "template": {"id": "veg_restoration"}, "cycle": "monthly",
        "run": False})
    assert r.status_code == 200, r.text
    manual_run = r.json()

    assert sched_run["template"] == manual_run["template"]
    for key in ("bbox", "clip", "days", "source", "limit", "max_cloud",
                "min_coverage", "indices", "params", "gopts", "format",
                "period", "cycle", "timezone", "period_window",
                "boundary_id", "boundary_version", "template_id"):
        assert sched_run["config"][key] == manual_run["config"][key], key
    assert sched_run["execution_id"] == manual_run["execution_id"], (
        "手动与调度同项目同期次同模板必须得到同一执行标识")


def test_f02_missing_conditions_reported_before_create(flow_env):
    from fastapi.testclient import TestClient
    from backend import app as appmod
    c = TestClient(appmod.app)
    p = projects_mod.create_project({"name": "无边界", "number": "F02-02"})
    r = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-02",
        "template": {"id": "veg_restoration"}, "run": False})
    assert r.status_code == 400
    detail = r.json().get("detail")
    assert isinstance(detail, dict) and detail.get("problems")
    assert any("缺少边界" in x or "bbox" in x for x in detail["problems"])
    # 创建前拒绝：不得留下 pending 运行记录
    assert flow_mod.list_runs(project_id=p["project_id"]) == []

    r2 = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-02",
        "template": {"id": "no_such_tpl"}, "run": False})
    assert r2.status_code == 400
    assert r2.json()["detail"].get("problems")

    r3 = c.post("/api/flow/runs", json={
        "project_id": p["project_id"], "period": "2025-02", "run": False})
    assert r3.status_code == 400
    assert any("缺少监测模板" in x for x in r3.json()["detail"]["problems"])


def test_f02_flow_config_error_lists_all_problems(flow_env):
    p, _b1, _b2 = _mk_project()
    with pytest.raises(flow_config.FlowConfigError) as ei:
        flow_config.build_project_run_config(
            p["project_id"], "2025-02", {"id": "no_such"}, cycle="monthly")
    assert ei.value.problems and any("模板不可用" in x for x in ei.value.problems)
    # 期次窗口解析错误也明确提示格式
    with pytest.raises(flow_config.FlowConfigError) as ei2:
        flow_config.period_window("bad-period", "monthly")
    assert "期次格式" in str(ei2.value)
