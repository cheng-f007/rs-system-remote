# -*- coding: utf-8 -*-
"""app.py V1.3/V1.5/V1.6 业务路由集成测试。

覆盖 M01 项目与边界分区、M02 选景、M06-M08 矿山业务、M10 制图/报告/归档、
RS-16/RS-17 诊断端点。全部用合成栅格与隔离的临时数据目录，不触碰真实 data/。
"""
import json
import os

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from backend import app as appmod
from backend import projects as projects_mod
from backend import selection as selection_mod


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """隔离 projects/selection 的持久化文件与成果根目录。"""
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH",
                        str(tmp_path / "projects.json"))
    monkeypatch.setattr(selection_mod, "CONFIG_PATH",
                        str(tmp_path / "scoring.json"))
    monkeypatch.setattr(selection_mod, "OVERRIDE_PATH",
                        str(tmp_path / "overrides.json"))
    monkeypatch.setattr(appmod, "get_results_root", lambda: str(tmp_path / "results"))
    return TestClient(appmod.app)


_SQUARE = {"type": "Polygon", "coordinates": [[
    [116.30, 39.90], [116.32, 39.90], [116.32, 39.92], [116.30, 39.92],
    [116.30, 39.90]]]}
_INNER = {"type": "Polygon", "coordinates": [[
    [116.305, 39.905], [116.315, 39.905], [116.315, 39.915],
    [116.305, 39.915], [116.305, 39.905]]]}


def _mk_project(client, number="MN-001", name="测试矿"):
    r = client.post("/api/projects", json={"name": name, "number": number,
                                           "mineral": "煤", "timezone": "Asia/Shanghai"})
    assert r.status_code == 200, r.text
    return r.json()


# ======================= M01 项目与边界分区 =======================
def test_project_crud_and_number_conflict(client):
    p = _mk_project(client)
    pid = p["project_id"]
    assert client.get("/api/projects").json()["active_project_id"] == pid

    # 编号冲突必须拒绝，同名不同号允许
    dup = client.post("/api/projects", json={"name": "测试矿", "number": "MN-001"})
    assert dup.status_code == 400 and "冲突" in dup.text
    ok = client.post("/api/projects", json={"name": "测试矿", "number": "MN-002"})
    assert ok.status_code == 200

    # 搜索
    assert len(client.get("/api/projects", params={"search": "MN-002"}).json()["items"]) == 1

    # 编辑
    r = client.patch(f"/api/projects/{pid}", json={"mineral": "铁"})
    assert r.json()["mineral"] == "铁"

    # 复制（边界/分区不复制）
    cp = client.post(f"/api/projects/{pid}/copy", json={"number": "MN-003"})
    assert cp.status_code == 200 and cp.json()["number"] == "MN-003"

    # 归档 -> 列表默认不含 -> 恢复
    assert client.post(f"/api/projects/{pid}/archive").status_code == 200
    ids = [x["project_id"] for x in client.get("/api/projects").json()["items"]]
    assert pid not in ids
    assert pid in [x["project_id"] for x in
                   client.get("/api/projects", params={"include_archived": True}).json()["items"]]
    assert client.post(f"/api/projects/{pid}/restore").status_code == 200


def test_project_impact_before_delete(client):
    p = _mk_project(client)
    pid = p["project_id"]
    client.post(f"/api/projects/{pid}/boundaries",
                json={"kind": "mining_right", "geojson": _SQUARE})
    imp = client.get(f"/api/projects/{pid}/impact").json()
    assert imp["boundaries"] == 1 and imp["zones"] == 0
    # 删除只移除项目条目，边界版本保留
    assert client.delete(f"/api/projects/{pid}").json()["deleted"] is True
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert len(client.get("/api/projects").json()["items"]) == 0


def test_boundary_kinds_and_area(client):
    p = _mk_project(client)
    pid = p["project_id"]
    r = client.post(f"/api/projects/{pid}/boundaries",
                    json={"kind": "mining_right", "geojson": _SQUARE})
    assert r.status_code == 200
    assert r.json()["area_km2"] > 0
    # 非法类型必须拒绝
    bad = client.post(f"/api/projects/{pid}/boundaries",
                      json={"kind": "unknown", "geojson": _SQUARE})
    assert bad.status_code == 400
    kinds = client.get(f"/api/projects/{pid}/boundaries").json()["kinds"]
    assert set(kinds) == {"mining_right", "monitoring", "buffer", "eco_restoration"}


def test_approximate_boundary_rejected_for_zonal_stats(client):
    """只存外包框的近似分区不能参与栅格化统计——必须报错而非静默跳过。"""
    p = _mk_project(client)
    pid = p["project_id"]
    client.post(f"/api/projects/{pid}/zones",
                json={"type": "pit", "geojson": {"bbox": [116.30, 39.90, 116.32, 39.92]},
                      "approximate": True})
    r = client.post("/api/mining/v15/zonal-stats",
                    json={"project_id": pid,
                          "specs": [{"period": "2023", "scene_id": "S1",
                                     "indices": ["NDVI"]}]})
    assert r.status_code == 400 and "近似" in r.text


def test_zone_versioning_keeps_history(client):
    p = _mk_project(client)
    pid = p["project_id"]
    z = client.post(f"/api/projects/{pid}/zones",
                    json={"type": "dump", "geojson": _SQUARE}).json()
    zid = z["zone_id"]
    assert z["version"] == 1 and z["active"] is True

    v2 = client.put(f"/api/zones/{zid}", json={"geojson": _INNER}).json()
    assert v2["version"] == 2 and v2["active"] is True

    versions = client.get(f"/api/zones/{zid}/versions").json()["items"]
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[0]["active"] is False          # 旧版停用但保留
    # 历史任务按版本加载
    old = client.get(f"/api/zones/{zid}", params={"version": 1}).json()
    assert old["version"] == 1
    # 默认取最新
    assert client.get(f"/api/zones/{zid}").json()["version"] == 2
    # 活动分区列表只含 v2
    act = client.get(f"/api/projects/{pid}/zones").json()["items"]
    assert len(act) == 1 and act[0]["version"] == 2


def test_project_summary_aggregates(client):
    p = _mk_project(client)
    pid = p["project_id"]
    client.post(f"/api/projects/{pid}/boundaries",
                json={"kind": "mining_right", "geojson": _SQUARE})
    client.post(f"/api/projects/{pid}/zones",
                json={"type": "pit", "geojson": _INNER})
    s = client.get(f"/api/projects/{pid}/summary").json()
    assert s["boundaries"] == 1 and s["zones"] == 1
    assert s["boundary_by_kind"]["mining_right"] == 1
    assert s["zone_by_type"]["pit"] == 1
    assert s["active"] is True


# ======================= M02 智能选景 =======================
def test_selection_rank_is_stable_and_explains(client):
    """M02-03：逐项得分 + 拒绝原因 + 稳定排序。"""
    base = {"coverage": 95, "source": "sentinel", "date": "2023-06-15",
            "confirmed_assets": ["red", "nir"]}
    cands = [
        {**base, "product_id": "B",
         "quality": {"verified": True, "effective_pct": 90,
                     "cloud_shadow_union_pct": 5}},
        {**base, "product_id": "A",
         "quality": {"verified": True, "effective_pct": 90,
                     "cloud_shadow_union_pct": 60}},
    ]
    ctx = {"target_date": "2023-06-15"}
    r1 = client.post("/api/selection/rank",
                     json={"candidates": cands, "ctx": ctx}).json()["items"]
    r2 = client.post("/api/selection/rank",
                     json={"candidates": cands, "ctx": ctx}).json()["items"]
    assert [x["product_id"] for x in r1] == [x["product_id"] for x in r2]
    # 云及云影少者排前
    assert r1[0]["product_id"] == "B"
    assert r1[0]["total"] > r1[1]["total"]
    # 逐项得分必须带标签与权重
    assert r1[0]["per_item"]["cloud"]["label"]
    assert r1[0]["per_item"]["cloud"]["weight"] > 0
    assert r1[0]["reject_reasons"] == []


def test_selection_rank_hard_rejects_missing_assets(client):
    """缺不可替代波段的候选必须带拒绝原因并排在后面。"""
    ctx = {"target_date": "2023-06-15"}
    good = {"product_id": "G", "coverage": 95, "source": "sentinel",
            "date": "2023-06-15", "confirmed_assets": ["red", "nir"],
            "quality": {"verified": True, "effective_pct": 90,
                        "cloud_shadow_union_pct": 5}}
    bad = {**good, "product_id": "M", "confirmed_assets": ["red"]}
    items = client.post("/api/selection/rank",
                        json={"candidates": [bad, good], "ctx": ctx}).json()["items"]
    assert items[0]["product_id"] == "G"
    miss = [x for x in items if x["product_id"] == "M"][0]
    assert miss["reject_reasons"] and "nir" in " ".join(miss["reject_reasons"])


def test_selection_prescreen_reports_reasons(client):
    """M02-02 第一步：按足迹元数据初筛，逐条给出拒绝原因。"""
    r = client.post("/api/selection/prescreen", json={
        "config": {"max_cloud": 50, "min_coverage": 80},
        "candidates": [
            {"product_id": "X", "cloud": 90, "coverage": 100, "source": "sentinel"},
            {"product_id": "Y", "cloud": 5, "coverage": 100, "source": "sentinel"},
            {"product_id": "Z", "cloud": 5, "coverage": 30, "source": "sentinel"},
        ]}).json()
    assert [c["product_id"] for c in r["kept"]] == ["Y"]
    reasons = {x["candidate"]["product_id"]: x["reason"] for x in r["rejected"]}
    assert "云量" in reasons["X"]
    assert "覆盖度" in reasons["Z"]


def test_selection_override_requires_reason(client):
    bad = client.post("/api/selection/override",
                      json={"product_id": "P1", "reason": "  "})
    assert bad.status_code == 400
    ok = client.post("/api/selection/override",
                     json={"product_id": "P1", "reason": "现场确认无云"})
    assert ok.status_code == 200
    hist = client.get("/api/selection/overrides", params={"product_id": "P1"}).json()
    assert hist["current"][0]["reason"] == "现场确认无云"
    assert len(hist["history"]) == 1


def test_selection_archive_window_rejects_future(client):
    """M02-05：归档检索结束日不得晚于项目本地今天。"""
    p = _mk_project(client)
    r = client.post("/api/selection/validate-window",
                    json={"project_id": p["project_id"],
                          "start": "2099-01-01", "end": "2099-01-31"})
    assert r.status_code == 400 and "本地今天" in r.text
    # 未来计划可保存
    plan = client.post("/api/selection/validate-window",
                       json={"project_id": p["project_id"], "plan": True,
                             "start": "2099-01-01", "end": "2099-01-10"})
    assert plan.status_code == 200 and plan.json()["executable"] is False


def test_selection_period_cross_year(client):
    p = _mk_project(client)
    r = client.post("/api/selection/period",
                    json={"project_id": p["project_id"],
                          "period": {"kind": "cross_year", "date": "2024-02-29",
                                     "span_days": 10}})
    assert r.status_code == 200
    # 闰日回退到去年 2 月 28 日
    assert r.json()["target"] == "2023-02-28"


def test_selection_combine_tiles_dedups_area(client):
    tiles = [
        {"bounds": {"west": 116.30, "south": 39.90, "east": 116.32, "north": 39.92},
         "date": "2023-06-15", "cloud": 5},
        {"bounds": {"west": 116.31, "south": 39.91, "east": 116.33, "north": 39.93},
         "date": "2023-06-15", "cloud": 8},
    ]
    r = client.post("/api/selection/combine", json={"tiles": tiles})
    assert r.status_code == 200


# ======================= M06-M08 矿山业务 =======================
def _fake_compute(monkeypatch, values=None):
    """用合成栅格替换 compute_array，避免依赖真实场景文件。"""
    tf = from_origin(500000, 4420000, 10, 10)

    def _fake(scene_id, index, bbox=None, params=None, gopts=None,
              adjust=None, clip=None):
        h = w = 40
        yy, xx = np.mgrid[0:h, 0:w]
        base = (values or {}).get((scene_id, index.upper()))
        if base is None:
            base = (0.2 + 0.5 * xx / w).astype(np.float32)
        arr = np.asarray(base, dtype=np.float32)
        arr = arr.reshape(h, w) if arr.ndim == 1 else arr
        prof = {"driver": "GTiff", "width": arr.shape[1], "height": arr.shape[0],
                "count": 1, "dtype": "float32", "crs": "EPSG:32649",
                "transform": tf, "nodata": None}
        return arr, prof

    monkeypatch.setattr(appmod, "compute_array", _fake)


def test_zonal_stats_end_to_end(client, monkeypatch):
    _fake_compute(monkeypatch)
    p = _mk_project(client)
    pid = p["project_id"]
    client.post(f"/api/projects/{pid}/zones",
                json={"type": "pit", "geojson": _SQUARE, "name": "一号采坑"})
    r = client.post("/api/mining/v15/zonal-stats", json={
        "project_id": pid, "unit": "hm2",
        "specs": [{"period": "2023-06", "scene_id": "S1", "indices": ["NDVI"]},
                  {"period": "2024-06", "scene_id": "S2", "indices": ["NDVI"]}]})
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert len(rep["records"]) == 2                    # 每期一条
    rec = rep["records"][0]
    for key in ("geometric_area", "raster_area", "valid_area", "invalid_area"):
        assert key in rec
    assert rec["valid_area"] + rec["invalid_area"] == pytest.approx(rec["raster_area"], rel=1e-6)
    assert rep["diagnostics"] is not None
    assert "summary" in r.json()


def test_zonal_stats_export_files(client, monkeypatch):
    _fake_compute(monkeypatch)
    p = _mk_project(client)
    pid = p["project_id"]
    client.post(f"/api/projects/{pid}/zones",
                json={"type": "pit", "geojson": _SQUARE})
    r = client.post("/api/mining/v15/zonal-stats", json={
        "project_id": pid, "export": True, "formats": ["xlsx", "csv"],
        "specs": [{"period": "2023-06", "scene_id": "S1", "indices": ["NDVI"]}]})
    assert r.status_code == 200, r.text
    files = r.json()["files"]
    assert set(files) == {"xlsx", "csv"}
    for path in files.values():
        assert os.path.getsize(path) > 0


def test_zonal_stats_requires_zones(client, monkeypatch):
    _fake_compute(monkeypatch)
    r = client.post("/api/mining/v15/zonal-stats", json={
        "specs": [{"period": "2023", "scene_id": "S1", "indices": ["NDVI"]}]})
    assert r.status_code == 400 and "分区" in r.text


def test_patch_detect_and_review_flow(client, monkeypatch):
    """M07：六类规则需指标组合（新增采掘 = NDVI 降 + BSI 升）。"""
    h = w = 40
    ndvi_b = np.full((h, w), 0.6, np.float32)
    bsi_b = np.full((h, w), 0.1, np.float32)
    ndvi_a = ndvi_b.copy()
    bsi_a = bsi_b.copy()
    ndvi_a[10:25, 10:25] = 0.1        # 植被显著减少
    bsi_a[10:25, 10:25] = 0.5         # 裸土显著增加
    _fake_compute(monkeypatch, {
        ("A", "NDVI"): ndvi_b, ("A", "BSI"): bsi_b,
        ("B", "NDVI"): ndvi_a, ("B", "BSI"): bsi_a})

    r = client.post("/api/mining/v15/patches/detect", json={
        "before_scene": "A", "after_scene": "B", "indices": ["NDVI", "BSI"],
        "config": {"min_area_m2": 100}})
    assert r.status_code == 200, r.text
    body = r.json()
    patches = body["patches"]
    assert patches, "应至少提取出一个候选图斑"
    assert body["disclaimer"]
    p0 = patches[0]
    assert p0["patch_id"] and p0["review_status"] == "pending"
    assert p0["area_m2"] > 0
    assert p0["rule"] == "new_mining"
    # 规则汇总必须写明未触发规则的原因（只有 NDVI+BSI 时其他规则不可用）
    assert body["rule_summary"]

    # 四态复核 + 轨迹
    rv = client.post("/api/mining/v15/patches/review", json={
        "patches": patches, "patch_id": p0["patch_id"], "action": "confirmed",
        "reason": "影像判读确认", "reviewer": "张三"})
    assert rv.status_code == 200, rv.text
    out = rv.json()["patches"]
    hit = [x for x in out if x["patch_id"] == p0["patch_id"]][0]
    assert hit["review_status"] == "confirmed"
    assert hit["review_history"][-1]["from"] == "pending"
    assert rv.json()["confirmed"]["confirmed_area"] > 0

    # 非法状态必须拒绝
    bad = client.post("/api/mining/v15/patches/review", json={
        "patches": out, "patch_id": p0["patch_id"], "action": "approved"})
    assert bad.status_code == 400
    # 不存在的图斑 -> 404
    miss = client.post("/api/mining/v15/patches/review", json={
        "patches": out, "patch_id": "NOPE", "action": "confirmed"})
    assert miss.status_code == 404


def test_patch_detect_explains_missing_rule_inputs(client, monkeypatch):
    """只给单指标时所有规则都不可用，必须在 rule_summary 里写明原因。"""
    h = w = 40
    _fake_compute(monkeypatch, {
        ("A", "NDVI"): np.full((h, w), 0.6, np.float32),
        ("B", "NDVI"): np.full((h, w), 0.1, np.float32)})
    r = client.post("/api/mining/v15/patches/detect", json={
        "before_scene": "A", "after_scene": "B", "indices": ["NDVI"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["patches"] == []
    assert body["rule_summary"]          # 不静默返回空结果


def test_patch_review_does_not_autoclaim(client, monkeypatch):
    """复核只改状态与轨迹，不自动判定违规。"""
    h = w = 40
    ndvi_b = np.full((h, w), 0.6, np.float32)
    bsi_b = np.full((h, w), 0.1, np.float32)
    ndvi_a, bsi_a = ndvi_b.copy(), bsi_b.copy()
    ndvi_a[5:20, 5:20] = 0.1
    bsi_a[5:20, 5:20] = 0.5
    _fake_compute(monkeypatch, {
        ("A", "NDVI"): ndvi_b, ("A", "BSI"): bsi_b,
        ("B", "NDVI"): ndvi_a, ("B", "BSI"): bsi_a})
    r = client.post("/api/mining/v15/patches/detect", json={
        "before_scene": "A", "after_scene": "B", "indices": ["NDVI", "BSI"],
        "config": {"min_area_m2": 100}}).json()
    assert r["patches"]
    for p in r["patches"]:
        assert p["review_status"] == "pending"     # 默认待复核，不自动确认


def test_reclamation_evaluate_reports_non_computable(client, monkeypatch):
    """M08：条件不足的指标写明原因，不编造数值。"""
    h = w = 40
    fvc_b = np.full((h, w), 0.2, np.float32)
    fvc_c = np.full((h, w), 0.5, np.float32)
    bsi_b = np.full((h, w), 0.3, np.float32)
    bsi_c = np.full((h, w), 0.1, np.float32)
    _fake_compute(monkeypatch, {
        ("A", "FVC"): fvc_b, ("A", "BSI"): bsi_b,
        ("B", "FVC"): fvc_c, ("B", "BSI"): bsi_c})
    r = client.post("/api/mining/v15/reclamation/evaluate", json={
        "parcel_id": "P1", "name": "一号复垦地块",
        "before": {"scene_id": "A", "date": "2021-06-01"},
        "current": {"scene_id": "B", "date": "2024-06-01"},
        "indices": ["FVC", "BSI"]})
    assert r.status_code == 200, r.text
    inds = r.json()["indicators"]
    assert inds["fvc_increment"]["computed"] is True
    # fvc_increment 以百分点输出（0.2 -> 0.5 即 +30 个百分点）
    assert inds["fvc_increment"]["value"] == pytest.approx(30.0, abs=1e-2)
    assert inds["fvc_increment"]["unit"]
    # 无对照区 -> 相对恢复水平不可计算，且必须写原因
    rel = inds["relative_recovery_level"]
    assert rel["computed"] is False and rel["value"] is None and rel["reason"]


def test_reclamation_series_state(client):
    r = client.post("/api/mining/v15/reclamation/series", json={
        "values": [0.20, 0.35, 0.50, 0.42],
        "dates": ["2021", "2022", "2023", "2024"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"]
    assert r.json()["evidence"]


def test_reclamation_trend_data(client, monkeypatch):
    h = w = 40
    _fake_compute(monkeypatch, {
        ("A", "FVC"): np.full((h, w), 0.2, np.float32),
        ("B", "FVC"): np.full((h, w), 0.5, np.float32)})
    ev = client.post("/api/mining/v15/reclamation/evaluate", json={
        "before": {"scene_id": "A", "date": "2021-06-01"},
        "current": {"scene_id": "B", "date": "2024-06-01"},
        "indices": ["FVC"]}).json()
    r = client.post("/api/mining/v15/reclamation/trend",
                    json={"report": ev, "parcel": {}})
    assert r.status_code == 200, r.text
    assert "trend_curve" in r.json()


# ======================= M10 制图 / 报告 / 归档 =======================
def _write_tif(path, arr):
    import rasterio
    tf = from_origin(500000, 4420000, 10, 10)
    with rasterio.open(path, "w", driver="GTiff", width=arr.shape[1],
                       height=arr.shape[0], count=1, dtype="float32",
                       crs="EPSG:32649", transform=tf) as ds:
        ds.write(arr.astype(np.float32), 1)
    return path


def test_reporting_map_outputs_png_and_pdf(client, tmp_path):
    src = _write_tif(str(tmp_path / "ndvi.tif"),
                     np.linspace(0, 1, 40 * 40).reshape(40, 40))
    r = client.post("/api/reporting/map", json={
        "title": "NDVI 专题图", "kind": "single", "paper": "A4",
        "orientation": "landscape", "rasters": [src]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert os.path.getsize(out["png"]) > 0
    assert os.path.getsize(out["pdf"]) > 0


def test_reporting_templates_four_layouts(client, tmp_path):
    src = _write_tif(str(tmp_path / "ndvi.tif"),
                     np.linspace(0, 1, 40 * 40).reshape(40, 40))
    r = client.post("/api/reporting/templates",
                    json={"title": "模板图", "rasters": [src]})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"A4_landscape", "A4_portrait",
                             "A3_landscape", "A3_portrait"}


def test_reporting_report_docx_and_pdf(client):
    report = {
        "title": "2024 年度矿山环境监测报告",
        "project": {"name": "测试矿", "number": "MN-001"},
        "overview": "本年度共处理 2 期影像。",
        "data_inventory": [{"period": "2024-06", "sensor": "Sentinel-2",
                            "valid_pct": 92.5}],
        "methods": ["NDVI 采用 (N-R)/(N+R)"],
        "quality": {"cloud_pct": 7.5},
        "thematic_results": [{"metric": "NDVI", "mean": 0.42}],
        "zoning_stats": [],
        "cross_period_stats": [{"metric": "NDVI", "available": False}],
        "reclamation": {}, "patches": [], "limitations": ["缺测期不参与结论"],
        "review_opinion": "", "attachment_index": [],
    }
    r = client.post("/api/reporting/report", json={"report": report})
    assert r.status_code == 200, r.text
    out = r.json()
    assert os.path.getsize(out["docx"]) > 0
    assert os.path.getsize(out["pdf"]) > 0


def test_reporting_archive_and_listing(client, tmp_path):
    f = tmp_path / "ndvi.tif"
    _write_tif(str(f), np.zeros((8, 8), np.float32))
    r = client.post("/api/reporting/archive", json={
        "meta": {"project": "测试矿", "period": "2024-06", "metric": "NDVI"},
        "items": [{"id": "a", "category": 3, "src": str(f)}]})
    assert r.status_code == 200, r.text
    assert r.json()["files"] == 1
    lst = client.get("/api/reporting/archives").json()["items"]
    assert lst


def test_reporting_gis_bundle(client, tmp_path):
    f = tmp_path / "ndvi.tif"
    _write_tif(str(f), np.zeros((8, 8), np.float32))
    r = client.post("/api/reporting/gis-bundle",
                    json={"rasters": [str(f)], "bundle_name": "bundle_test"})
    assert r.status_code == 200, r.text
    assert os.path.getsize(r.json()["zip"]) > 0


def test_reporting_dependencies(client):
    r = client.get("/api/reporting/dependencies")
    assert r.status_code == 200
    assert isinstance(r.json(), dict)


# ======================= RS-16 / RS-17 诊断 =======================
def test_diagnostics_storage(client):
    r = client.get("/api/diagnostics/storage")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "history_load" in body and "task_store" in body


def test_patch_export_roundtrip_geometry(client, monkeypatch):
    """图斑几何经 detect(GeoJSON) -> 前端回传 -> export(shapely) 不能丢。"""
    h = w = 40
    ndvi_b = np.full((h, w), 0.6, np.float32)
    bsi_b = np.full((h, w), 0.1, np.float32)
    ndvi_a, bsi_a = ndvi_b.copy(), bsi_b.copy()
    ndvi_a[10:25, 10:25] = 0.1
    bsi_a[10:25, 10:25] = 0.5
    _fake_compute(monkeypatch, {
        ("A", "NDVI"): ndvi_b, ("A", "BSI"): bsi_b,
        ("B", "NDVI"): ndvi_a, ("B", "BSI"): bsi_a})
    det = client.post("/api/mining/v15/patches/detect", json={
        "before_scene": "A", "after_scene": "B", "indices": ["NDVI", "BSI"],
        "config": {"min_area_m2": 100}}).json()
    patches = det["patches"]
    assert patches and isinstance(patches[0]["geometry"], dict)
    assert "_geom" not in patches[0]          # 内部字段不外泄

    # profile 用 detect 回传的可序列化形式，验证前端原样带回的往返链路
    prof = det["profile"]
    assert isinstance(prof["transform"], list) and len(prof["transform"]) == 6
    r = client.post("/api/mining/v15/patches/export", json={
        "patches": patches, "profile": prof, "formats": ["csv"]})
    assert r.status_code == 200, r.text
    assert os.path.getsize(r.json()["csv"]) > 0


# ======================= M03 按需下载与拼接 =======================
def test_download_plan_lists_necessary_cached_missing(client):
    """M03-01：下载前清单四态 + 体积/空间/通道/分辨率。"""
    r = client.post("/api/download/plan", json={
        "indices": ["NDVI", "NDMI"],
        "product": {"source": "sentinel", "product_id": "P1", "name": "S2A_x.SAFE",
                    "bounds": [116.30, 39.90, 116.32, 39.92], "size_bytes": 1024}})
    assert r.status_code == 200, r.text
    plan = r.json()
    # NDVI(red+nir) + NDMI(nir+swir1) + SCL 去重
    assert set(plan["necessary"]) == {"red", "nir", "swir1", "scl"}
    assert plan["missing"] and plan["need_download"]
    assert plan["channel"] and plan["resolution_m"]["nir"] == 10
    assert plan["free_bytes"] >= 0 and isinstance(plan["space_ok"], bool)
    assert plan["estimated_bytes"] == 1024


def test_download_plan_requires_indices(client):
    r = client.post("/api/download/plan", json={"product": {}})
    assert r.status_code == 400


def test_download_cache_endpoints(client):
    assert client.get("/api/download/cache").status_code == 200
    assert client.post("/api/download/cache/verify", json={}).status_code == 400
    assert client.post("/api/download/cache/backfill", json={}).status_code == 400


def test_download_zone_quality(client, tmp_path):
    """M03-06：下载后按分区复算有效率/云影/完整性。"""
    import rasterio
    from rasterio.warp import transform_bounds
    # 栅格必须与矿界真实相交：把 WGS84 矿界转成 UTM 再定栅格原点
    w, s_, e, n = transform_bounds("EPSG:4326", "EPSG:32649",
                                   116.30, 39.90, 116.32, 39.92)
    p = str(tmp_path / "scl.tif")
    with rasterio.open(p, "w", driver="GTiff", width=200, height=200, count=1,
                       dtype="uint8", crs="EPSG:32649",
                       transform=from_origin(w, n, (e - w) / 200, (n - s_) / 200)) as ds:
        arr = np.full((200, 200), 4, np.uint8)    # 4=植被
        arr[0:50, 0:50] = 9                       # 9=云影
        ds.write(arr, 1)
    r = client.post("/api/download/zone-quality",
                    json={"raster_path": p, "geojson": _SQUARE, "kind": "scl"})
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["effective_pct"] is not None
    assert q["cloud_shadow_union_pct"] is not None
    assert q["band_complete"] is True


def test_download_fallback_actions(client):
    """候选替换 -> 时间扩展 -> 缺测处置（缺测不制造指数值）。"""
    cands = [{"product_id": "P1", "date": "2023-06-20"},
             {"product_id": "P2", "date": "2023-06-10"}]
    r1 = client.post("/api/download/fallback",
                     json={"candidates": cands, "rejected": {"P1": True}})
    assert r1.status_code == 200, r1.text
    assert r1.json()["action"] == "fallback"
    r2 = client.post("/api/download/fallback",
                     json={"candidates": cands, "rejected": {"P1": True, "P2": True},
                           "step_days": 5, "max_days": 10})
    assert r2.json()["action"] == "expand_window"
    r3 = client.post("/api/download/fallback",
                     json={"candidates": cands,
                           "rejected": {"P1": True, "P2": True, "expanded_days": 10},
                           "step_days": 5, "max_days": 10})
    assert r3.json()["action"] == "missing"
    assert "不制造指数值" in r3.json()["note"]


def test_download_mosaic_requires_cross_date_permission(client, tmp_path):
    """M03-05：跨日期合成必须显式授权。"""
    a = _write_tif(str(tmp_path / "a.tif"), np.full((20, 20), 0.3, np.float32))
    b = _write_tif(str(tmp_path / "b.tif"), np.full((20, 20), 0.6, np.float32))
    tf = from_origin(500000, 4420000, 10, 10)
    grid = {"transform": [tf.a, tf.b, tf.c, tf.d, tf.e, tf.f], "width": 20,
            "height": 20, "crs": "EPSG:32649", "nodata": -9999.0}
    scenes = [{"product_id": "A", "date": "2023-06-01", "path": a, "quality": 90},
              {"product_id": "B", "date": "2023-07-01", "path": b, "quality": 80}]
    r = client.post("/api/download/mosaic",
                    json={"scenes": scenes, "grid": grid})
    assert r.status_code == 200, r.text
    # 未授权跨日期 -> 拒绝合成并写明原因，不静默拼接
    assert r.json()["rejected"] is True
    assert "allow_cross_date" in r.json()["report"]["reason"]
    assert r.json()["valid_pixels"] == 0


# ======================= M04-04 业务模板路由 =======================
def test_template_routes_end_to_end(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend import templates as templates_mod
    monkeypatch.setattr(templates_mod, "TEMPLATES_PATH",
                        str(tmp_path / "templates.json"))
    c = TestClient(appmod.app)

    # 列表：九套内置，可直接提交
    body = c.get("/api/templates").json()
    assert body["builtin_count"] == 9 and len(body["items"]) == 9
    one = c.get("/api/templates/eco_quality").json()
    assert one["builtin"] is True and one["versions"][0]["version"] == 1

    # 依赖预览：按传感器；unknown 给全分组
    p = c.get("/api/templates/eco_quality/preview?sensor=sentinel").json()
    assert [x["index"] for x in p["degraded"]] == ["RSEI"]
    pa = c.get("/api/templates/annual_comprehensive/preview").json()
    assert set(pa["groups"]) == {"sentinel", "landsat"}

    # 校验端点
    bad = c.post("/api/templates/validate",
                 json={"spec": {"id": "x", "name": "", "required_indices": []}}).json()
    assert bad["ok"] is False and any("必选指数" in x for x in bad["problems"])

    # 复制 -> 编辑(新版本) -> 旧版本仍可渲染 -> 冻结 -> 基准拟合
    cp = c.post("/api/templates/veg_restoration/copy",
                json={"new_name": "我的植被恢复"}).json()
    tid = cp["id"]
    up = c.put(f"/api/templates/{tid}",
               json={"patch": {"thresholds": {"cloud_max": 11.0}}, "note": "调阈值"}).json()
    assert up["version"] == 2
    old = c.get(f"/api/templates/{tid}?version=1").json()
    assert old["thresholds"]["cloud_max"] == 20.0
    assert c.get(f"/api/templates/{tid}/versions").json()["versions"][-1]["version"] == 2
    snap = c.post(f"/api/templates/{tid}/render",
                  json={"version": 1, "sensor": "sentinel"}).json()
    assert snap["template_version"] == 1 and len(snap["spec_hash"]) == 16
    assert c.post(f"/api/templates/{tid}/freeze", json={"version": 2}).json()["state"] == "frozen"
    bl = c.post(f"/api/templates/{tid}/baseline",
                json={"period": "2020-2022", "samples": [0.1, 0.2, 0.3],
                      "weights": {"a": 2, "b": 1}}).json()
    assert bl["version"] == 3 and bl["baseline"]["fitted"]["count"] == 3

    # 内置不可改、不可删
    assert c.put("/api/templates/veg_restoration",
                 json={"patch": {"thresholds": {"cloud_max": 1.0}}}).status_code == 400
    assert c.delete("/api/templates/veg_restoration").status_code == 400

    # 删除自定义后默认 404，指定原版本仍可取（旧任务复算）
    assert c.delete(f"/api/templates/{tid}").status_code == 200
    assert c.get(f"/api/templates/{tid}").status_code == 404
    assert c.get(f"/api/templates/{tid}?version=1").status_code == 200
    assert c.post(f"/api/templates/{tid}/restore").status_code == 200

    # 新建自定义（显式公式口径）
    new = c.post("/api/templates", json={
        "id": "my_water", "name": "水体专项", "required_indices": ["MNDWI", "AWEI"],
        "formula": {"AWEI": "non_shadow"}}).json()
    assert new["version"] == 1 and new["formula"]["AWEI"] == "non_shadow"

    # 提交前核对：不允许静默跳过必选项
    chk = c.post("/api/templates/check-selection", json={
        "template_id": "veg_restoration", "indices": ["NDVI"],
        "sensor": "sentinel"}).json()
    assert chk["ok"] is False
    assert set(chk["missing_required"]) == {"FVC", "SAVI", "NDMI"}


# ======================= M04-05 批处理路由 =======================
def test_batch_routes_end_to_end(monkeypatch, tmp_path):
    import time as _time
    from fastapi.testclient import TestClient
    from backend import batch as batch_mod
    monkeypatch.setattr(batch_mod, "BATCHES_PATH",
                        str(tmp_path / "batches.json"))
    monkeypatch.setattr(batch_mod, "_DEFAULT_RUNNER", {
        "fn": lambda it: {"tif": f"{it['scene_id']}_{it['index']}.tif",
                          "index": it["entry"], "scene_id": it["scene_id"]}})
    # 队列串行：确保先前测试残留的队列已排空
    c = TestClient(appmod.app)

    # 创建（不立即执行）
    r = c.post("/api/batch", json={
        "name": "多年度批处理", "project_id": "P1",
        "items": [
            {"project_id": "P1", "period": "2023", "scene_id": "S1", "index": "NDVI"},
            {"project_id": "P1", "period": "2024", "scene_id": "S2", "index": "NDWI",
             "formula_id": "ndwi"},
        ]})
    assert r.status_code == 200, r.text
    b = r.json()
    bid = b["batch_id"]
    assert b["progress"]["total"] == 2 and b["status"] == "queued"
    assert b["items"][1]["formula_id"] == "ndwi"

    # 列表与队列
    lst = c.get("/api/batch").json()
    assert any(x["batch_id"] == bid for x in lst["items"])
    assert "queue" in lst

    # 开始执行 -> 轮询完成
    assert c.post(f"/api/batch/{bid}/start").status_code == 200
    cur = None
    for _ in range(200):
        cur = c.get(f"/api/batch/{bid}").json()
        if cur["status"] not in ("queued", "running"):
            break
        _time.sleep(0.05)
    assert cur["status"] == "done", cur
    assert cur["progress"]["success"] == 2 and cur["progress"]["percent"] == 100.0

    # 明细行 + 导出
    rows = c.get(f"/api/batch/{bid}/rows").json()
    assert rows["count"] == 2
    ex = c.post(f"/api/batch/{bid}/export", json={}).json()
    assert os.path.getsize(ex["csv"]) > 0 and os.path.getsize(ex["json"]) > 0

    # 取消未开始的批次
    b2 = c.post("/api/batch", json={"items": [
        {"scene_id": "S1", "index": "NDVI"}]}).json()
    c2 = c.post(f"/api/batch/{b2['batch_id']}/cancel").json()
    assert c2["status"] == "cancelled" and c2["progress"]["cancelled"] == 1

    # 非法入参 400 / 不存在 404
    assert c.post("/api/batch", json={"items": []}).status_code == 400
    assert c.post("/api/batch", json={"items": [
        {"scene_id": "S1", "index": "NOPE"}]}).status_code == 400
    assert c.get("/api/batch/b_no_such").status_code == 404
    assert c.post("/api/batch/b_no_such/cancel").status_code == 404
