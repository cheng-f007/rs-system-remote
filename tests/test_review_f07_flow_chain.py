# -*- coding: utf-8 -*-
"""F07 复验整改回归：全链路按子项汇总状态，统计/图斑/复垦/报告/制图/复核/归档接通。

覆盖复验报告 F07：
1. 必选步骤缺失（无上一期图斑对比基准）不得报成功：整条运行标 partial，步骤标 skipped；
2. 有上一期成果时：共同网格对比提取图斑、导出文件、报告自动生成待复核草稿；
3. 图斑复核落盘：重复提取/重启后复核状态与轨迹保留（4 态与版本轨迹不丢）；
4. 报告草稿 → 确认不可重复确认 → 由报告版本导出 Word/PDF 并归档；
5. 子项状态 sub_status 逐项列出（图斑规则计数、分区统计逐区）。
"""
import json
import os
import sys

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


def _make_scene(tmp_path, sid, change=False):
    root = tmp_path / f"bands_{sid}"
    root.mkdir(parents=True, exist_ok=True)
    h = w = 16
    # 右半植被，左半裸土；change=True 时右半北侧新增裸土（NDVI↓ BSI↑）
    refl = {}
    for k, val in (("blue", 0.10), ("green", 0.16), ("red", 0.30),
                   ("nir", 0.14), ("swir1", 0.42), ("swir2", 0.28)):
        refl[k] = np.full((h, w), val, "float32")
    veg = {"blue": 0.07, "green": 0.14, "red": 0.08, "nir": 0.60,
           "swir1": 0.14, "swir2": 0.18}
    for k, val in veg.items():
        refl[k][:, 8:] = val
    if change:
        for k in ("blue", "green", "red", "nir", "swir1", "swir2"):
            refl[k][2:8, 9:15] = {"blue": 0.10, "green": 0.16, "red": 0.30,
                                  "nir": 0.14, "swir1": 0.42, "swir2": 0.28}[k]
    bands = {}
    for k, arr in refl.items():
        p = str(root / f"{k}.tif")
        _write_band(p, _dn(arr))
        bands[k] = p
    return {"scene_id": sid, "name": sid, "source": "sentinel",
            "date": "2025-02-10" if change else "2025-01-10",
            "cloud": 0.0, "root": str(root), "bands": bands,
            "has_thermal": False}


def _poly():
    return {"type": "Polygon", "coordinates": [[
        [116.3000, 39.9368], [116.3032, 39.9368],
        [116.3032, 39.9400], [116.3000, 39.9400],
        [116.3000, 39.9368]]]}


@pytest.fixture
def f07_env(tmp_path, monkeypatch):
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
    s1 = _make_scene(tmp_path, "F07_BEFORE", change=False)
    s2 = _make_scene(tmp_path, "F07_AFTER", change=True)
    cfg.save_scenes([s1, s2])
    p = projects_mod.create_project({"name": "F07 矿", "number": "F07-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai",
                                     "default_source": "sentinel"})
    projects_mod.add_boundary(p["project_id"], "monitoring", _poly(),
                              name="矿区边界", effective_date="2025-01-01")
    z = projects_mod.add_zone(p["project_id"], "pit", _poly(), name="采坑")
    return {"tmp": tmp_path, "project": p, "zone": z, "scenes": (s1, s2),
            "results": results}


def _fake_io(scene_id):
    def search(ctx):
        return {"candidates": [{"id": scene_id, "name": scene_id,
                                "date": "2025-01-10", "cloud": 0}]}

    def select(ctx):
        return {"product": {"product_id": scene_id, "name": scene_id,
                            "date": "2025-01-10", "source": "sentinel"},
                "alternatives": [], "rejected": []}

    def download(ctx):
        return {"scene_id": scene_id, "cached": True}

    def quality(ctx):
        return {"passed": True, "verified": True}
    return {"search": search, "select": select, "download": download,
            "quality": quality}


def _mk_run(env, period, scene_id, force=False):
    p = env["project"]["project_id"]
    cfg_run = {
        "bbox": [116.3000, 39.9368, 116.3032, 39.9400],
        "clip": None, "indices": ["NDVI", "FVC", "BSI"],
        "params": {"NDVI": {}, "FVC": {}, "BSI": {}},
        "gopts": {"mask": "none"}, "source": "sentinel",
        "max_cloud": 30, "min_coverage": 60,
        "period": period, "cycle": "monthly",
        "period_window": {"period": period, "start": "2025-01-01",
                          "end": "2025-01-31", "tz": "Asia/Shanghai"},
        "template_id": "veg_restoration",
    }
    tpl = {"id": "veg_restoration", "version": 1, "spec_hash": "snap",
           "name": "植被恢复"}
    run = F.create_run(p, period, template=tpl, cycle="monthly",
                       params=cfg_run["params"], config=cfg_run,
                       policy={"min_free_bytes": 0, "max_concurrent": 4},
                       force=force)
    return run


def test_f07_full_chain_status_substatus_patches_reports(f07_env):
    env = f07_env
    pid = env["project"]["project_id"]
    # 第 1 期：无上一期，图斑步骤 skip（不得报成功）→ 整条 partial
    r1 = _mk_run(env, "2025-01", "F07_BEFORE")
    out1 = F.run_flow(r1["run_id"], _fake_io("F07_BEFORE"))
    st1 = {s["step"]: s for s in out1["steps"]}
    assert st1["process"]["status"] == "success"
    assert st1["stats"]["status"] == "success", st1["stats"]
    assert st1["patches"]["status"] == "skipped"
    assert "无上一期" in (st1["patches"].get("note") or "") or \
        "上一期" in (st1["patches"].get("note") or "")
    assert st1["report"]["status"] == "success"
    assert out1["status"] == "partial"
    # 子项状态：分区统计逐区 + 指数逐项
    stats_out = st1["stats"]["outputs"]
    assert stats_out["zones_source"] == "project_zones"
    assert stats_out["zone_count"] == 1 and stats_out["record_count"] >= 1
    assert stats_out["sub_status"] and stats_out["sub_status"][0]["status"] == "ok"
    assert os.path.isfile(stats_out["files"]["json"])
    assert os.path.isfile(stats_out["files"]["csv"])
    proc_out = st1["process"]["outputs"]
    assert proc_out["ok"] == 3 and proc_out["failed"] == 0
    assert {x["index"] for x in proc_out["sub_status"]} == {"NDVI", "FVC", "BSI"}
    for row in proc_out["results"]:
        assert os.path.isfile(row["tif"])
        assert row.get("version_dir") and row.get("manifest_digest")
    rep1 = st1["report"]["outputs"]
    assert rep1["report_id"] and rep1["status"] == "draft"

    # 第 2 期：有上一期成果 → 图斑提取成功、导出、报告草稿
    r2 = _mk_run(env, "2025-02", "F07_AFTER", force=True)
    out2 = F.run_flow(r2["run_id"], _fake_io("F07_AFTER"))
    st2 = {s["step"]: s for s in out2["steps"]}
    assert st2["patches"]["status"] == "success", st2["patches"]
    pat_out = st2["patches"]["outputs"]
    assert pat_out["count"] >= 1, pat_out
    assert pat_out["previous_run_id"] == r1["run_id"]
    assert pat_out["sub_status"], pat_out
    assert sum(x["count"] for x in pat_out["sub_status"]) == pat_out["count"]
    assert os.path.isfile(pat_out["files"]["json"])
    assert any(os.path.isfile(v) for v in pat_out["files"].values()
               if isinstance(v, str))
    # 必选步骤全部成功 → success
    assert st2["report"]["status"] == "success"
    assert out2["status"] == "success", out2
    # 复垦摘要随分区统计生成（有上一期 FVC 时进入复垦评价）
    rec = st2["stats"]["outputs"].get("reclamation") or []
    assert rec and rec[0].get("parcel_id") == env["zone"]["zone_id"]
    assert rec[0].get("indicators", {}).get("fvc_increment", {}).get("value") is not None

    # 报告草稿 → 确认 → 导出文件 → 归档
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    rid = st2["report"]["outputs"]["report_id"]
    r = c.get(f"/api/reports/{rid}")
    assert r.status_code == 200 and r.json()["status"] == "draft"
    r = c.post(f"/api/reports/{rid}/confirm", json={"reviewer": "验收员",
                                                   "note": "F07 复核确认"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed"
    assert r.json()["confirmed_by"] == "验收员"
    # 确认版禁止重复确认/覆盖
    r_again = c.post(f"/api/reports/{rid}/confirm", json={"reviewer": "x"})
    assert r_again.status_code == 400
    rep = c.post("/api/reporting/report", json={"report_id": rid})
    assert rep.status_code == 200, rep.text
    d = rep.json()
    assert os.path.getsize(d["docx"]) > 0 and os.path.getsize(d["pdf"]) > 0
    assert d.get("docx_url") and d.get("pdf_url")
    # 从 Word 文件可读回文本（docx 为 zip，含 document.xml）
    import zipfile
    with zipfile.ZipFile(d["docx"]) as z:
        assert "word/document.xml" in z.namelist()
    arc = c.post(f"/api/reports/{rid}/archive", json={"meta": {}})
    assert arc.status_code == 200, arc.text
    az = arc.json()
    assert os.path.getsize(az["zip"]) > 0 and az.get("download_url")
    with zipfile.ZipFile(az["zip"]) as z:
        names = z.namelist()
        assert any("10监测报告" in n for n in names), names
        assert "manifest.json" in names


def test_f07_patch_review_persists_across_recompute_and_reload(f07_env):
    env = f07_env
    r2 = _mk_run(env, "2025-02", "F07_AFTER")
    # 先准备上一期成果
    r1 = _mk_run(env, "2025-01", "F07_BEFORE")
    F.run_flow(r1["run_id"], _fake_io("F07_BEFORE"))
    F.run_flow(r2["run_id"], _fake_io("F07_AFTER"))
    run2 = F.get_run(r2["run_id"])
    pat_step = next(s for s in run2["steps"] if s["step"] == "patches")
    patches = pat_step["outputs"]["patches"]
    assert patches
    pid = patches[0]["patch_id"]

    # 通过真实接口复核（确认），项目号随请求带上
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    r = c.post("/api/mining/v15/patches/review", json={
        "project": env["project"]["project_id"],
        "patches": patches, "patch_id": pid, "action": "confirmed",
        "reason": "现场核查确认新增采掘", "reviewer": "核查员甲"})
    assert r.status_code == 200, r.text
    body = r.json()
    q = next(x for x in body["patches"] if x["patch_id"] == pid)
    assert q["review_status"] == "confirmed"
    assert q["review_history"] and q["review_history"][-1]["reviewer"] == "核查员甲"
    # 落盘文件存在
    assert os.path.isfile(MP.REVIEWS_PATH)
    stored = MP.get_review(pid, env["project"]["project_id"])
    assert stored and stored["review_status"] == "confirmed"

    # 模拟刷新/重启（重新从文件读取）后重复提取：合并已持久化复核状态
    MP._load_reviews_unlocked.__globals__.pop("_cache", None)
    merged = MP.merge_stored_reviews(patches)
    m = next(x for x in merged if x["patch_id"] == pid)
    assert m["review_status"] == "confirmed"
    assert m["review_label"] == "确认"
    assert m["review_reason"] == "现场核查确认新增采掘"
    assert len(m["review_history"]) == len(q["review_history"])
    # 再次执行图斑适配器（同一运行输出的重新提取）仍带上复核状态
    ctx = {"run": run2, "outputs": {"process": pat_step["outputs"]}}
    # 重新检测需要 process 结果（真实 tif 路径），从运行记录中取
    proc_step = next(s for s in run2["steps"] if s["step"] == "process")
    ctx["outputs"]["process"] = proc_step["outputs"]
    again = F._adapter_patches(ctx)
    assert again.get("count", 0) >= 1, again
    found = [x for x in again["patches"] if x["patch_id"] == pid]
    assert found and found[0]["review_status"] == "confirmed"

    # 驳回同样保留轨迹且排除在确认面积外
    r2r = c.post("/api/mining/v15/patches/review", json={
        "project": env["project"]["project_id"],
        "patches": merged, "patch_id": pid, "action": "rejected",
        "reason": "误判，实为阴影", "reviewer": "核查员乙"})
    assert r2r.status_code == 200, r2r.text
    q2 = next(x for x in r2r.json()["patches"] if x["patch_id"] == pid)
    assert q2["review_status"] == "rejected"
    assert len(q2["review_history"]) >= 2
    assert q2["review_history"][-2]["to"] == "confirmed"
    assert q2["review_history"][-1]["to"] == "rejected"
    # 复核轨迹保留且被驳回图斑不计入确认面积
    conf = r2r.json()["confirmed"]
    assert conf["counts"]["rejected"] >= 1 and conf["counts"]["confirmed"] == 0
    assert conf["rejected_excluded_area"] > 0
    assert conf["confirmed_area"] == 0
