# -*- coding: utf-8 -*-
"""F08 复验整改回归：成果页从运行记录出图/报告/归档 + 复垦前/后/当前/对照区/序列趋势。

覆盖复验报告 F08：
1. 专题图从项目与运行记录选图层/期间/分区/版式（不再只传标题/空清单）：
   单期、多期对比、差值均可出图；缺图层/缺运行提前 400 中文提示；
2. 同名不同期间导出不覆盖（路径含期间且同名自动追加序号）；
3. 模板四版式独立目录不覆盖；成果可经真实下载链接获取（PNG/PDF/DOCX/ZIP）；
4. 报告可由报告版本或运行记录生成并回写附件；GIS 打包从运行记录收集成果；
5. 复垦评价接入复垦前/后/当前/对照区/年度序列，返回对照指标、稳定性与趋势。
"""
import os
import sys
import zipfile
import xml.etree.ElementTree as ET

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import app as appmod  # noqa: E402
from backend import config as cfg  # noqa: E402
from backend import flow as F  # noqa: E402
from backend import flow_reports as FR  # noqa: E402
from backend import mine_patches as MP  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import templates as T  # noqa: E402
from backend.indices import pipeline, utils as iutils  # noqa: E402

TR = from_origin(116.3000, 39.9400, 0.0002, 0.0002)


def _write_band(path, arr, dtype="float32"):
    h, w = arr.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h,
                       count=1, dtype=dtype, crs="EPSG:4326",
                       transform=TR) as ds:
        ds.write(arr.astype(dtype), 1)
    return path


def _dn(rho):
    return (rho * 10000 + 1000).astype("float32")


def _scene(tmp_path, sid, veg_frac=0.0, date="2025-01-10"):
    """按 veg_frac 生成植被/裸土混合场景（哨兵 DN）。"""
    root = tmp_path / f"bands_{sid}"
    root.mkdir(parents=True, exist_ok=True)
    h = w = 16
    soil = {"blue": 0.10, "green": 0.16, "red": 0.32, "nir": 0.14,
            "swir1": 0.44, "swir2": 0.28}
    veg = {"blue": 0.06, "green": 0.14, "red": 0.06, "nir": 0.66,
           "swir1": 0.12, "swir2": 0.16}
    refl = {k: np.full((h, w), v, "float32") for k, v in soil.items()}
    ncol = int(round(w * veg_frac))
    if ncol > 0:
        for k in soil:
            refl[k][:, w - ncol:] = veg[k]
    bands = {}
    for k, arr in refl.items():
        p = str(root / f"{k}.tif")
        _write_band(p, _dn(arr))
        bands[k] = p
    return {"scene_id": sid, "name": sid, "source": "sentinel", "date": date,
            "cloud": 0.0, "root": str(root), "bands": bands, "has_thermal": False}


def _poly(x1=116.3000, x2=116.3032):
    return {"type": "Polygon", "coordinates": [[
        [x1, 39.9368], [x2, 39.9368], [x2, 39.9400], [x1, 39.9400],
        [x1, 39.9368]]]}


@pytest.fixture
def f08_env(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "SCENES_PATH", str(tmp_path / "scenes.json"))
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(pipeline, "get_results_root", lambda: str(results))
    monkeypatch.setattr(iutils, "get_results_root", lambda: str(results))
    monkeypatch.setattr(cfg, "get_results_root", lambda: str(results))
    monkeypatch.setattr(appmod, "get_results_root", lambda: str(results))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH", str(tmp_path / "projects.json"))
    monkeypatch.setattr(F, "FLOW_RUNS_PATH", str(tmp_path / "flow_runs.json"))
    monkeypatch.setattr(FR, "REPORTS_PATH", str(tmp_path / "reports.json"))
    monkeypatch.setattr(MP, "REVIEWS_PATH", str(tmp_path / "patch_reviews.json"))
    monkeypatch.setattr(T, "TEMPLATES_PATH", str(tmp_path / "templates.json"))
    monkeypatch.setattr(T, "TVDI_BASELINES_PATH", str(tmp_path / "tvdi.json"))
    s1 = _scene(tmp_path, "F08_S1", veg_frac=0.25, date="2025-01-10")
    s2 = _scene(tmp_path, "F08_S2", veg_frac=0.75, date="2025-02-10")
    extra = [
        _scene(tmp_path, "F08_R_BEFORE", veg_frac=0.0, date="2024-06-10"),
        _scene(tmp_path, "F08_R_AFTER", veg_frac=0.5, date="2024-12-10"),
        _scene(tmp_path, "F08_R_CUR", veg_frac=0.9, date="2025-06-10"),
        _scene(tmp_path, "F08_R_CTRL", veg_frac=1.0, date="2025-06-10"),
    ]
    cfg.save_scenes([s1, s2] + extra)
    p = projects_mod.create_project({"name": "F08 矿", "number": "F08-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai",
                                     "default_source": "sentinel"})
    projects_mod.add_boundary(p["project_id"], "monitoring", _poly(),
                              name="矿区边界", effective_date="2025-01-01")
    z = projects_mod.add_zone(p["project_id"], "pit", _poly(), name="采坑")
    return {"tmp": tmp_path, "project": p, "zone": z, "results": results}


def _fake_io(scene_id):
    return {
        "search": lambda ctx: {"candidates": [{"id": scene_id, "name": scene_id,
                                               "date": "2025-01-10", "cloud": 0}]},
        "select": lambda ctx: {"product": {"product_id": scene_id, "name": scene_id,
                                           "date": "2025-01-10", "source": "sentinel"},
                               "alternatives": [], "rejected": []},
        "download": lambda ctx: {"scene_id": scene_id, "cached": True},
        "quality": lambda ctx: {"passed": True, "verified": True},
    }


def _mk_run(env, period, scene_id):
    cfg_run = {
        "bbox": [116.3000, 39.9368, 116.3032, 39.9400],
        "clip": None, "indices": ["NDVI", "FVC", "BSI"],
        "params": {"NDVI": {}, "FVC": {}, "BSI": {}},
        "gopts": {"mask": "none"}, "source": "sentinel",
        "max_cloud": 30, "min_coverage": 60, "period": period,
        "cycle": "monthly",
        "period_window": {"period": period, "start": "2025-01-01",
                          "end": "2025-02-28", "tz": "Asia/Shanghai"},
        "template_id": "veg_restoration",
    }
    tpl = {"id": "veg_restoration", "version": 1, "spec_hash": "snap",
           "name": "植被恢复"}
    return F.create_run(env["project"]["project_id"], period, template=tpl,
                        cycle="monthly", params=cfg_run["params"], config=cfg_run,
                        policy={"min_free_bytes": 0, "max_concurrent": 4})


@pytest.fixture
def two_runs(f08_env):
    env = f08_env
    r1 = _mk_run(env, "2025-01", "F08_S1")
    F.run_flow(r1["run_id"], _fake_io("F08_S1"))
    r2 = _mk_run(env, "2025-02", "F08_S2")
    F.run_flow(r2["run_id"], _fake_io("F08_S2"))
    env["r1"], env["r2"] = r1, r2
    return env


def test_f08_map_from_run_records_all_kinds_and_missing_layer(two_runs):
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    pid = two_runs["project"]["project_id"]
    zid = two_runs["zone"]["zone_id"]

    # 1) 页面原始载荷（项目+期次+图层+分区+版式），不传任何栅格路径
    payload = {"project_id": pid, "period": "2025-02", "index": "NDVI",
               "zone_id": zid, "kind": "single", "paper": "A4",
               "orientation": "landscape", "title": "F08 单期监测图"}
    r = c.post("/api/reporting/map", json=payload)
    assert r.status_code == 200, r.text
    d = r.json()
    assert os.path.getsize(d["png"]) > 0 and os.path.getsize(d["pdf"]) > 0
    with open(d["png"], "rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n"
    with open(d["pdf"], "rb") as f:
        assert f.read(4) == b"%PDF"
    assert d["run_ids"] == [two_runs["r2"]["run_id"]]
    assert d["periods"] == ["2025-02"]
    assert d.get("png_url") and d.get("pdf_url") and d.get("download_url")
    # 真实下载链接可取回同一文件字节
    dl = c.get(d["png_url"])
    assert dl.status_code == 200 and dl.content[:4] == b"\x89PNG"
    dl_pdf = c.get(d["pdf_url"])
    assert dl_pdf.status_code == 200 and dl_pdf.content[:4] == b"%PDF"

    # 2) 同名不同期间不覆盖：路径带期间且旧文件保留
    payload2 = dict(payload, period="2025-01", title="F08 单期监测图")
    r2 = c.post("/api/reporting/map", json=payload2)
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["png"] != d["png"] and d2["pdf"] != d["pdf"]
    assert os.path.isfile(d["png"]) and os.path.isfile(d2["png"])
    assert "2025-01" in os.path.basename(d2["png"])
    assert "2025-02" in os.path.basename(d["png"])

    # 3) 多期对比与差值：从两次运行记录取图层并对齐共同网格
    for kind in ("compare", "difference"):
        rk = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-02", "base_period": "2025-01",
            "index": "NDVI", "kind": kind, "paper": "A3",
            "orientation": "landscape", "title": f"F08 {kind} 图"})
        assert rk.status_code == 200, rk.text
        out = rk.json()
        assert os.path.getsize(out["png"]) > 0
        assert len(out["run_ids"]) == 2
        assert out["periods"] == ["2025-01", "2025-02"]

    # 3b) 六类制图逐类导出：分级/复垦/图斑底图同样从运行记录取图层
    for kind in ("classes", "reclamation", "patches"):
        rk = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-02", "index": "NDVI",
            "kind": kind, "paper": "A4", "orientation": "portrait",
            "title": f"F08 {kind} 图"})
        assert rk.status_code == 200, (kind, rk.text)
        out = rk.json()
        assert os.path.getsize(out["png"]) > 0 and os.path.getsize(out["pdf"]) > 0
        assert out["run_ids"] == [two_runs["r2"]["run_id"]]
        assert out["periods"] == ["2025-02"]

    # 4) 缺图层提前提示（中文 400，明确指出缺失图层）
    rm = c.post("/api/reporting/map", json={
        "project_id": pid, "period": "2025-02", "index": "NDRE",
        "kind": "single", "title": "缺图层"})
    assert rm.status_code == 400
    msg = str(rm.json().get("detail"))
    assert "缺少图层" in msg and "NDRE" in msg
    # 缺运行记录同样提前提示
    rp = c.post("/api/reporting/map", json={
        "project_id": pid, "period": "2025-09", "index": "NDVI", "kind": "single"})
    assert rp.status_code == 400 and "缺少图层" in str(rp.json().get("detail"))
    # 缺分区提前提示
    rz = c.post("/api/reporting/map", json={
        "project_id": pid, "period": "2025-02", "index": "NDVI",
        "zone_id": "Z_NOT_EXIST", "kind": "single"})
    assert rz.status_code == 400 and "缺少分区" in str(rz.json().get("detail"))
    # 对比缺基准期
    rb = c.post("/api/reporting/map", json={
        "project_id": pid, "period": "2025-02", "index": "NDVI",
        "kind": "difference"})
    assert rb.status_code == 400

    # 5) 四套版式独立目录导出，重复调用不覆盖
    p1 = {"project_id": pid, "period": "2025-02", "index": "NDVI",
          "title": "F08 四版式"}
    t1 = c.post("/api/reporting/templates", json=p1)
    t2 = c.post("/api/reporting/templates", json=p1)
    assert t1.status_code == 200 and t2.status_code == 200
    assert set(t1.json()) == {"A4_landscape", "A4_portrait",
                              "A3_landscape", "A3_portrait"}
    assert t1.json()["A4_landscape"]["png"] != t2.json()["A4_landscape"]["png"]
    assert os.path.getsize(t1.json()["A4_landscape"]["png"]) > 0
    # 模板缺图层也提前提示
    tm = c.post("/api/reporting/templates", json={"project_id": pid,
                                                  "period": "2025-02",
                                                  "index": "NDRE",
                                                  "title": "缺图层模板"})
    assert tm.status_code == 400 and "缺少图层" in str(tm.json().get("detail"))


def test_f08_report_gis_bundle_and_archive_from_runs(two_runs):
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    env = two_runs
    pid = env["project"]["project_id"]

    # 报告：页面只给项目/期次/标题，从运行记录与待复核报告生成
    payload = {"project_id": pid, "period": "2025-02",
               "report": {"title": "F08 监测报告"}}
    r1 = c.post("/api/reporting/report", json=payload)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert os.path.getsize(d1["docx"]) > 0 and os.path.getsize(d1["pdf"]) > 0
    with zipfile.ZipFile(d1["docx"]) as z:
        xml = z.read("word/document.xml").decode("utf-8")
        ET.fromstring(xml)             # 合法 XML 可被 Office 打开
        assert "监测报告" in xml
    assert d1.get("docx_url") and d1.get("pdf_url")
    assert c.get(d1["docx_url"]).status_code == 200
    assert c.get(d1["pdf_url"]).status_code == 200
    # 同名再次生成不覆盖（序号后缀）
    r2 = c.post("/api/reporting/report", json=payload)
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["docx"] != d1["docx"] and os.path.isfile(d1["docx"])

    # 报告版本导出并回写附件记录
    rows = FR.list_reports(project_id=pid, period="2025-02")
    assert rows
    rid = rows[-1]["report_id"]
    rv = c.post("/api/reporting/report", json={"report_id": rid})
    assert rv.status_code == 200, rv.text
    dv = rv.json()
    assert dv.get("report_id") == rid and os.path.getsize(dv["docx"]) > 0
    rec = c.get(f"/api/reports/{rid}").json()
    assert rec.get("artifacts", {}).get("docx") and rec["artifacts"].get("pdf")

    # GIS 打包：不传 rasters，从运行记录收集 GeoTIFF 与图斑/统计表
    rb = c.post("/api/reporting/gis-bundle", json={
        "project_id": pid, "period": "2025-02", "bundle_name": "F08包"})
    assert rb.status_code == 200, rb.text
    db = rb.json()
    assert os.path.getsize(db["zip"]) > 0 and db.get("download_url")
    assert c.get(db["download_url"]).status_code == 200
    with zipfile.ZipFile(db["zip"]) as z:
        names = z.namelist()
        assert "manifest.json" in names
        assert any(n.endswith(".tif") for n in names), names
        assert any("03遥感指数成果" in n for n in names)

    # 归档：同名同批归档不覆盖，zip 内含分类目录与清单
    items = [
        {"id": "map1", "category": "08专题地图", "src": d1["docx"]},
        {"id": "stats1", "category": "05监测分区统计",
         "src": str(env["results"] / "mining" / "flow" / env["r2"]["run_id"]
                    / "zone_stats_2025-02.csv")},
    ]
    meta = {"project": pid, "period": "2025-02", "metric": "NDVI"}
    a1 = c.post("/api/reporting/archive", json={"meta": meta, "items": items,
                                                "selective_ids": ["map1", "stats1"]})
    a2 = c.post("/api/reporting/archive", json={"meta": meta, "items": items})
    assert a1.status_code == 200 and a2.status_code == 200
    assert a1.json()["zip"] != a2.json()["zip"]
    assert a1.json().get("download_url")
    with zipfile.ZipFile(a1.json()["zip"]) as z:
        names = z.namelist()
        assert "manifest.json" in names
        assert any("10监测报告" == n.split("/")[0] or "08专题地图" in n
                   for n in names)
    # 选择性归档只含指定 id
    with zipfile.ZipFile(a1.json()["zip"]) as z:
        man = z.read("manifest.json").decode("utf-8")
        assert "map1" in man and "stats1" in man
    lst = c.get("/api/reporting/archives")
    assert lst.status_code == 200 and lst.json()["items"]


def test_f08_reclamation_full_periods_control_series_trend(f08_env):
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    # 对照区几何：取当前期右侧纯植被区（在矿界外/边界内均可，API 按几何掩膜）
    ctrl_geo = _poly(116.3012, 116.3032)
    body = {
        "parcel_id": "R-001", "name": "一号排土场东侧",
        "implementation_date": "2024-07-01",
        "indices": ["FVC", "BSI"],
        "options": {"mask": "none",
                    "params": {"FVC": {"endmember": "fixed",
                                       "soil": 0.05, "veg": 0.85}}},
        "before": {"scene_id": "F08_R_BEFORE", "date": "2024-06-10"},
        "after": {"scene_id": "F08_R_AFTER", "date": "2024-12-10"},
        "current": {"scene_id": "F08_R_CUR", "date": "2025-06-10"},
        "control": {"scene_id": "F08_R_CTRL", "date": "2025-06-10",
                    "geojson": ctrl_geo},
        "series": [
            {"scene_id": "F08_R_BEFORE", "date": "2024-06-10"},
            {"scene_id": "F08_R_AFTER", "date": "2024-12-10"},
            {"scene_id": "F08_R_CUR", "date": "2025-06-10"},
        ],
    }
    r = c.post("/api/mining/v15/reclamation/evaluate", json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    inds = d["indicators"]
    # 前/后/当前三期对齐：FVC 增量可计算且为正（植被恢复）
    inc = inds["fvc_increment"]
    assert inc["computed"] is True and inc["value"] is not None and inc["value"] > 0
    # 对照区接入：相对恢复水平可计算，并给出对照均值与比值
    rel = inds["relative_recovery_level"]
    assert rel["computed"] is True, rel
    assert rel["detail"].get("control_mean") is not None
    assert rel["detail"].get("ratio") is not None
    # 年度序列 ≥2 期：恢复稳定性可计算；有恢复后观测可判二次退化
    stab = inds["recovery_stability"]
    assert stab["computed"] is True
    assert stab["detail"].get("valid_observations") == 3
    sec = inds["secondary_degradation_area"]
    assert sec["computed"] is True
    # 趋势数据随评价返回
    tr = d.get("trend")
    assert tr and len(tr["trend_curve"]) == 3
    assert tr["trend_curve"][0]["period"] == "2024-06-10"
    assert all(x["value"] is not None and x["value"] >= tr["trend_curve"][0]["value"]
               for x in tr["trend_curve"])
    assert tr.get("change_grade_map") is not None
    assert len(tr.get("grade_stacks") or []) == 3

    # 页面趋势按钮载荷：report + parcel（含 before/current/series），返回趋势
    rt = c.post("/api/mining/v15/reclamation/trend",
                json={"report": d, "parcel": body})
    assert rt.status_code == 200, rt.text
    tr2 = rt.json()
    assert len(tr2["trend_curve"]) == 3 and tr2["stats_table"]
    assert len(tr2["change_grade_map"]) > 0

    # 缺对照区/缺序列：条件不足的指标明确标不可计算并写明原因（不编造数值）
    body2 = {k: v for k, v in body.items() if k not in ("control", "series")}
    r2 = c.post("/api/mining/v15/reclamation/evaluate", json=body2)
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["indicators"]["relative_recovery_level"]["computed"] is False
    assert "对照" in (d2["indicators"]["relative_recovery_level"].get("reason") or "")
    assert d2["indicators"]["recovery_stability"]["computed"] is False
    assert d2["indicators"]["recovery_stability"]["quality_label"] == "证据不足"


def test_f08_frontend_controls_and_payload_contract():
    import pathlib
    root = pathlib.Path(ROOT)
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (root / "frontend" / "v2.js").read_text(encoding="utf-8")
    # 复垦页补齐 前/后/当前/对照区/序列 控件与趋势输出
    for cid in ("v2-mr-before", "v2-mr-after", "v2-mr-current",
                "v2-mr-control", "v2-mr-control-geo", "v2-mr-series",
                "v2-mr-trend-out"):
        assert f'id="{cid}"' in html, f"复垦页缺少控件 {cid}"
    # 制图/报告页字段：项目/期次/运行号/图层/类型/基准期/分区/版式/方向/报告版本/下载链接区
    for cid in ("v2-mt-project", "v2-mt-period", "v2-mt-runid", "v2-mt-index",
                "v2-mt-maptype", "v2-mt-baseperiod", "v2-mt-zone",
                "v2-mt-paper", "v2-mt-orient", "v2-mt-reportid", "v2-mt-links"):
        assert f'id="{cid}"' in html, f"制图/报告页缺少控件 {cid}"
    # 前端发送真实字段（不是只传标题）并在完成后显示真实下载链接
    assert "project_id: proj" in js and "period: period" in js
    assert "index: layer" in js and "zone_id: zone" in js
    assert "base_period: basePeriod" in js
    assert "renderLinks" in js and "png_url" in js and "docx_url" in js
    assert "v2-mr-after" in js and "v2-mr-control" in js and "v2-mr-series" in js
    assert "trendTextView" in js and "d.trend" in js
    # 制图/报告执行前与失败后必须清空上次的下载链接与结果文本，避免旧链接冒充本次成果
    assert js.count('renderLinks("#v2-mt-links", []);') >= 2
    assert js.count('q("#v2-mt-out").textContent = "";') >= 2
    # 复垦指标为对象（恢复稳定性：达标占比/连续期数/波动）时必须转为可读文本，不得显示 [object Object]
    assert "function indicatorValueText" in js and "meet_ratio" in js
    assert "fmt(v.value)" not in js


def test_f08_archive_no_empty_success_and_collects_run_artifacts(two_runs):
    """归档必须归档真实成果：空清单/文件不存在不得报成功（真实页面操作发现的缺陷）。"""
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    env = two_runs
    pid = env["project"]["project_id"]
    arch_dir = env["results"] / "archives"
    before = set(os.listdir(arch_dir)) if arch_dir.is_dir() else set()

    # 1) 页面“整批归档”不传 items：按项目+期次自动收集该次运行的真实成果
    r = c.post("/api/reporting/archive", json={"meta": {"title": "整批归档"},
                                               "project_id": pid, "period": "2025-02"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["files"] >= 1
    assert c.get(d["download_url"]).status_code == 200
    with zipfile.ZipFile(d["zip"]) as z:
        names = z.namelist()
        assert len(names) == len(set(names)), names  # 同名文件按指数分子目录，不重复写入
        assert "manifest.json" in names
        assert any(n.startswith("03遥感指数成果/") and n.endswith(".tif") for n in names), names
        assert any(n.startswith("05监测分区统计/") for n in names), names
        man = z.read("manifest.json").decode("utf-8")
        assert env["r2"]["run_id"] in man

    # 2) 既无 items 也无项目/期次/运行号：明确拒绝，不得生成仅含清单的空归档
    r2 = c.post("/api/reporting/archive", json={"meta": {"title": "空清单"}})
    assert r2.status_code == 400 and "没有可归档的成果" in r2.json()["detail"]
    # 3) 期次无成果运行：沿用“缺少图层”提前提示
    r3 = c.post("/api/reporting/archive", json={"meta": {}, "project_id": pid,
                                                "period": "2099-01"})
    assert r3.status_code == 400 and "缺少图层" in r3.json()["detail"]
    # 4) 指定成果文件全部不存在：拒绝且不残留空 zip
    r4 = c.post("/api/reporting/archive", json={
        "meta": {"project": pid, "period": "2025-02"},
        "items": [{"id": "ghost", "category": "03遥感指数成果",
                   "src": str(env["tmp"] / "not_exists.tif")}]})
    assert r4.status_code == 400 and "均不存在" in r4.json()["detail"]
    after = set(os.listdir(arch_dir)) if arch_dir.is_dir() else set()
    assert len(after - before) == 1  # 仅第 1 步的成功归档留下 zip
