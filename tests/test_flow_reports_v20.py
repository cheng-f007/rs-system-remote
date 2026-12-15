# -*- coding: utf-8 -*-
"""M09-05 报告两版（待复核/确认）测试（V2.0）。

覆盖：待复核版生成、确认版生成、两版关联（parent/supersedes/superseded_by）、
变更日志、同一期重跑生成独立版本、禁止覆盖确认成果、两版差异定位
（图斑、指数、参数、面积）、持久化。持久化路径重定向 tmp_path。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import flow_reports as R  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "REPORTS_PATH", str(tmp_path / "report_versions.json"))
    return tmp_path


def _payload(ndvi_mean=0.42, patches=None, param_c=20.0, area=12.5):
    return {
        "indices": {
            "NDVI": {"mean": ndvi_mean, "p98": 0.81, "area_km2": 5.2},
            "FVC": {"mean": 0.55, "p98": 0.90, "area_km2": 5.2},
        },
        "params": {"cloud_max": param_c, "template": "veg_restoration@v1"},
        "patches": patches if patches is not None else [
            {"patch_id": "P1", "rule": "new_mining", "area_m2": 1200.0,
             "review_status": "pending"},
            {"patch_id": "P2", "rule": "bare_soil", "area_m2": 800.0,
             "review_status": "pending"},
        ],
        "areas": {"monitoring_km2": area, "valid_km2": area * 0.92},
        "notes": "",
    }


def test_draft_then_confirm_first_version(store):
    d = R.create_draft("P1", "2026-11", _payload(), run_id="run-1",
                       template={"id": "veg_restoration", "version": 1,
                                 "spec_hash": "abc"})
    assert d["status"] == "draft" and d["version"] == 1
    assert d["parent_id"] is None and d["is_confirmed"] is False
    assert d["created_by_run"] == "run-1"
    assert d["change_log"][0]["event"] == "created"
    assert d["title"].endswith("（待复核 v1）")

    c = R.confirm(d["report_id"], reviewer="张三", note="复核通过")
    assert c["status"] == "confirmed" and c["is_confirmed"] is True
    assert c["confirmed_at"] and c["confirmed_by"] == "张三"
    assert c["change_log"][-1]["event"] == "confirmed"
    assert "确认版" in c["title"]
    # 已确认不可重复确认/覆盖
    with pytest.raises(R.ReportError, match="已确认"):
        R.confirm(d["report_id"])


def test_rerun_creates_independent_version_without_touching_confirmed(store):
    d1 = R.create_draft("P1", "2026-11", _payload())
    c1 = R.confirm(d1["report_id"], reviewer="张三")
    snap_before = json.dumps(c1, ensure_ascii=False, sort_keys=True)

    # 同一期重跑：独立版本，parent 指向确认版，确认版原样不动
    d2 = R.create_draft("P1", "2026-11", _payload(ndvi_mean=0.50))
    assert d2["report_id"] != d1["report_id"]
    assert d2["version"] == 2 and d2["status"] == "draft"
    assert d2["parent_id"] == c1["report_id"] and d2["parent_version"] == 1
    old = R.get_report(d1["report_id"])
    assert json.dumps(old, ensure_ascii=False, sort_keys=True) == snap_before
    assert old["status"] == "confirmed" and old["superseded_by"] is None
    # 新草案的 change_log 已带与上一确认版的差异
    diff = d2["change_log"][0]["diff"]
    assert "NDVI" in diff["indices"]["changed"]
    assert diff["indices"]["changed"]["NDVI"]["mean"]["delta"] == pytest.approx(0.08)
    assert "NDVI" in d2["change_log"][0]["summary"] or "指数变化" in d2["change_log"][0]["summary"]

    # 确认新草案 -> 旧确认版被标记 superseded_by（记录保留，不删除）
    c2 = R.confirm(d2["report_id"], reviewer="李四", note="修正后确认")
    assert c2["status"] == "confirmed" and c2["supersedes"] == c1["report_id"]
    assert c2["version"] == 2
    old2 = R.get_report(d1["report_id"])
    assert old2["superseded_by"] == c2["report_id"]
    assert old2["payload"]["indices"]["NDVI"]["mean"] == 0.42   # 旧版数据未被覆盖
    assert any(e["event"] == "superseded" for e in old2["change_log"])
    # 最新确认版
    assert R.latest_confirmed("P1", "2026-11")["report_id"] == c2["report_id"]


def test_diff_reports_locates_indices_params_patches_areas(store):
    a = R.create_draft("P1", "2026-11", _payload(ndvi_mean=0.42, param_c=20.0, area=12.5))
    R.confirm(a["report_id"])
    b_payload = _payload(
        ndvi_mean=0.38, param_c=15.0, area=12.5,
        patches=[
            {"patch_id": "P1", "rule": "new_mining", "area_m2": 1500.0,
             "review_status": "confirmed"},          # 面积与状态变更
            {"patch_id": "P3", "rule": "water", "area_m2": 300.0,
             "review_status": "pending"},            # 新增图斑
        ])                                               # P2 消失
    b_payload["indices"]["NDMI"] = {"mean": 0.12}         # 新增指数
    b = R.create_draft("P1", "2026-11", b_payload)
    d = R.diff_reports(a["report_id"], b["report_id"])
    assert d["same_period"] is True
    # 指数
    assert d["indices"]["changed"]["NDVI"]["mean"] == {
        "a": 0.42, "b": 0.38, "delta": pytest.approx(-0.04)}
    assert d["indices"]["added"] == ["NDMI"]
    # 参数
    assert d["params"]["changed"]["cloud_max"] == {"a": 20.0, "b": 15.0}
    # 图斑：P2 移除、P3 新增、P1 面积与状态变更；面积差 = (1500+300)-(1200+800) = -200
    assert [p["patch_id"] for p in d["patches"]["added"]] == ["P3"]
    assert [p["patch_id"] for p in d["patches"]["removed"]] == ["P2"]
    ch = {p["patch_id"]: p["fields"] for p in d["patches"]["changed"]}
    assert ch["P1"]["area_m2"] == {"a": 1200.0, "b": 1500.0}
    assert ch["P1"]["review_status"] == {"a": "pending", "b": "confirmed"}
    assert d["patches"]["area_delta_m2"] == pytest.approx(-200.0)
    # 面积指标无变化
    assert d["areas"]["changed"] == {}
    assert d["a"]["version"] == 1 and d["b"]["version"] == 2
    assert "图斑" in d["summary"]

    # 面积指标变化也能定位
    c = R.create_draft("P1", "2026-11", _payload(area=13.0))
    d2 = R.diff_reports(a["report_id"], c["report_id"])
    assert d2["areas"]["changed"]["monitoring_km2"]["delta"] == pytest.approx(0.5)


def test_list_reports_filters_and_persist(store):
    a = R.create_draft("P1", "2026-11", _payload())
    R.confirm(a["report_id"])
    R.create_draft("P1", "2026-11", _payload())
    R.create_draft("P2", "2026-11", _payload())
    assert len(R.list_reports(project_id="P1", period="2026-11")) == 2
    assert len(R.list_reports(project_id="P1", status="confirmed")) == 1
    assert len(R.list_reports(project_id="P2")) == 1
    assert R.latest_confirmed("P1", "2026-11")["report_id"] == a["report_id"]
    assert R.latest_confirmed("P1", "2099-01") is None
    with open(store / "report_versions.json", encoding="utf-8") as f:
        raw = json.load(f)
    assert a["report_id"] in raw["reports"]


def test_invalid_inputs_rejected(store):
    with pytest.raises(R.ReportError):
        R.create_draft("", "2026-11", _payload())
    with pytest.raises(R.ReportError):
        R.create_draft("P1", "", _payload())
    with pytest.raises(R.ReportError):
        R.create_draft("P1", "2026-11", "not-a-dict")
    with pytest.raises(R.ReportError):
        R.get_report("r_nope")
    with pytest.raises(R.ReportError):
        R.confirm("r_nope")
