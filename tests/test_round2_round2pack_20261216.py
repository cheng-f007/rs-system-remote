# -*- coding: utf-8 -*-
"""二轮整改回归测试（N01~N05 四期乱序样包、报告第3节补正、页面接口序列化）。

不触碰生产 data/：四期样包在 tmp_path 内独立生成；报告/接口测试用最小合成记录。
"""
import json


def test_four_period_out_of_order_pack_builds_and_passes_checks(tmp_path):
    from tools.build_round2_four_period_pack import build

    out = tmp_path / "pack"
    m = build(str(out), clean=True)
    assert m["ok"] is True, [c for c in m["consistency_checks"] if not c["passed"]]
    assert m["open_check"]["failed"] == 0
    runs = {r["period"]: r for r in m["runs"]}
    # N01：02 为最后补跑，基期必须是 2025-01 而非更晚的 03/04
    assert runs["2025-02"]["baseline_period"] == "2025-01"
    # N01：全部基期严格早于本期
    for r in m["runs"]:
        if r["baseline_period"]:
            assert r["baseline_period"] < r["period"]
    # N02：四期边界均为当期有效版本且成像日已记录
    for p in ("2025-01", "2025-02", "2025-03", "2025-04"):
        prov = m["baselines"][p]
        assert prov["target_boundary_version"] == 1
        assert prov["target_boundary_retrospective"] is False
        assert prov["target_imaging_dates"]
    # N05：2月图斑可复核，4月图斑独立待复核且有日期
    assert m["patch_review"]["confirmed_patch_id"]
    assert m["patch_review"]["april_all_pending_with_date"] is True
    names = {c["name"]: c["passed"] for c in m["consistency_checks"]}
    assert names["archive_full_delivery_categories"] is True
    assert names["report_no_pending_in_confirmed_text"] is True
    assert names["report_contains_batch_id"] is True


def test_jsonable_profile_converts_crs_and_affine():
    from rasterio.crs import CRS
    from rasterio.transform import from_origin
    from backend import app as appmod

    prof = {"crs": CRS.from_epsg(4326), "transform": from_origin(116.3, 39.94, 0.0002, 0.0002),
            "width": 16, "height": 16}
    out = appmod._jsonable_profile(prof)
    assert isinstance(out["crs"], str) and "4326" in out["crs"]
    assert isinstance(out["transform"], list) and len(out["transform"]) == 6
    json.dumps(out, ensure_ascii=False)


def test_confirmed_report_overview_has_no_pending_wording(monkeypatch):
    from backend import app as appmod, projects as projects_mod

    monkeypatch.setattr(projects_mod, "get_project",
                        lambda pid: {"name": "测试矿", "number": "T-1"})
    rec = {
        "report_id": "r_test", "project_id": "P_test", "period": "2025-04",
        "version": 1, "status": "confirmed", "confirmed_by": "验收员",
        "created_by_run": "run_20261216_x", "template": {"id": "veg_restoration"},
        "payload": {"notes": "自动运行 run_20261216_x 生成待复核版（期次 2025-04）",
                    "indices": {"NDVI": {"scene_id": "S1", "run_id": "run_20261216_x"},
                                "FVC": {"scene_id": "S1", "run_id": "run_20261216_x"}},
                    "params": {"NDVI": {}, "FVC": {"endmember": "fixed", "soil": 0.05}},
                    "patches": []},
    }
    rep = appmod._compose_report_from_record(rec)
    text = json.dumps(rep, ensure_ascii=False)
    assert "待复核" not in text
    assert rep["project"]["batch_id"] == "run_20261216_x"
    assert rep["project"]["status"] == "已确认"
    assert len(rep["data_inventory"]) == 1
    assert sorted(rep["data_inventory"][0]["indices"]) == ["FVC", "NDVI"]
    assert any("NDVI：默认参数" == m for m in rep["methods"])
    assert any(m.startswith("FVC：endmember=fixed") for m in rep["methods"])
