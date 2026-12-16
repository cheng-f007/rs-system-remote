# -*- coding: utf-8 -*-
"""二轮核验整改样包：四期乱序 + N01~N05 证据 + 报告第3节补正，从页面/接口跑通。

隔离临时状态目录，绝不触碰生产 data/。四期按乱序创建（01、03、04，最后补跑 02），
证明补跑 2 月的对比基期取 1 月而非更晚的 3/4 月（N01）。记录各期基准、边界、影像、
图斑复核、确认面积与整批归档对照。复用 build_review_sample_pack 的场景/打开校验工具。

    python tools/build_round2_four_period_pack.py --out docs/e2e/sample_pack_round2_20261216 --clean
"""
import argparse
import csv
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import zipfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.build_review_sample_pack import (  # noqa: E402
    _make_scene, _poly, _open_check_file, _docx_text, _rel, _sha256)

# 四期（乱序执行顺序在 build 里定义）
PERIODS = {
    "2025-01": ("SAMPLE_P1", "2025-01-10", 0.25, "2025-01-01", "2025-01-31"),
    "2025-02": ("SAMPLE_P2", "2025-02-10", 0.50, "2025-02-01", "2025-02-28"),
    "2025-03": ("SAMPLE_P3", "2025-03-10", 0.75, "2025-03-01", "2025-03-31"),
    "2025-04": ("SAMPLE_P4", "2025-04-10", 0.9375, "2025-04-01", "2025-04-30"),
}
# 故意乱序：先 01、03、04，最后补跑 02（N01 关键）
EXEC_ORDER = ["2025-01", "2025-03", "2025-04", "2025-02"]


def build(out_dir, clean=False):
    out_dir = os.path.abspath(out_dir)
    if os.path.isdir(out_dir) and os.listdir(out_dir):
        if not clean:
            raise SystemExit(f"输出目录非空：{out_dir}（如需重建加 --clean）")
        shutil.rmtree(out_dir)
    dirs = {k: os.path.join(out_dir, k) for k in
            ("_state", "02_scenes", "03_results", "04_exports", "05_verification")}
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)

    from backend import app as appmod, config as cfg, flow as F
    from backend import flow_reports as FR, mine_patches as MP, reporting as RPT
    from backend import projects as projects_mod, templates as T
    from backend.indices import pipeline, utils as iutils

    saved = {}

    def patch(obj, attr, value):
        saved[(obj, attr)] = getattr(obj, attr)
        setattr(obj, attr, value)

    try:
        patch(cfg, "SCENES_PATH", os.path.join(dirs["_state"], "scenes.json"))
        patch(projects_mod, "PROJECTS_PATH", os.path.join(dirs["_state"], "projects.json"))
        patch(F, "FLOW_RUNS_PATH", os.path.join(dirs["_state"], "flow_runs.json"))
        patch(FR, "REPORTS_PATH", os.path.join(dirs["_state"], "reports.json"))
        patch(MP, "REVIEWS_PATH", os.path.join(dirs["_state"], "patch_reviews.json"))
        patch(T, "TEMPLATES_PATH", os.path.join(dirs["_state"], "templates.json"))
        patch(T, "TVDI_BASELINES_PATH", os.path.join(dirs["_state"], "tvdi.json"))
        for m in (pipeline, iutils, cfg, appmod):
            patch(m, "get_results_root", lambda: dirs["03_results"])

        # 1) 四期合成场景 + 对照区
        scenes = [_make_scene(dirs["02_scenes"], sid, frac, date)
                  for sid, date, frac, _, _ in
                  [(PERIODS[p][0], PERIODS[p][1], PERIODS[p][2], "", "") for p in PERIODS]]
        scenes.append(_make_scene(dirs["02_scenes"], "SAMPLE_CTRL", 1.00, "2025-04-10"))
        cfg.save_scenes(scenes)

        # 2) 项目 + 边界（2025-01-01 生效，四期均有效）+ 分区
        proj = projects_mod.create_project({
            "name": "二轮四期样包矿", "number": "SAMPLE-ROUND2-2026",
            "mineral": "煤", "mining_method": "露天", "timezone": "Asia/Shanghai",
            "default_source": "sentinel", "template": "veg_restoration",
            "params": {"FVC": {"endmember": "fixed", "soil": 0.05, "veg": 0.85}}})
        pid = proj["project_id"]
        boundary = projects_mod.add_boundary(
            pid, "monitoring", _poly(), name="矿区监测范围", effective_date="2025-01-01")
        zone = projects_mod.add_zone(pid, "pit", _poly(), name="一号采坑")
        zid = zone["zone_id"]

        def fake_io(scene_id, date_str):
            return {
                "search": lambda ctx: {"candidates": [
                    {"id": scene_id, "name": scene_id, "date": date_str, "cloud": 0.0}]},
                "select": lambda ctx: {"product": {
                    "product_id": scene_id, "name": scene_id, "date": date_str,
                    "source": "sentinel"}, "alternatives": [], "rejected": []},
                "download": lambda ctx: {"scene_id": scene_id, "cached": True,
                    "skipped_reason": "样包使用本地已登记合成场景",
                    "downloads": {"requests": 0, "added_files": 0,
                                  "added_bytes": 0, "cached": True}},
            }

        # 3) 四期乱序流程运行：quality/process/stats/patches/report 走真实适配器
        runs, run_flows, baselines = [], {}, {}
        for period in EXEC_ORDER:
            sid, date_str, _, wstart, wend = PERIODS[period]
            cfg_run = {
                "bbox": [116.3000, 39.9368, 116.3032, 39.9400], "clip": None,
                "indices": ["NDVI", "FVC", "BSI"],
                "params": {"NDVI": {}, "BSI": {},
                           "FVC": {"endmember": "fixed", "soil": 0.05, "veg": 0.85}},
                "gopts": {"mask": "none"}, "source": "sentinel",
                "max_cloud": 30, "min_coverage": 60, "min_effective_pct": 70,
                "period": period, "cycle": "monthly",
                "period_window": {"period": period, "start": wstart, "end": wend,
                                  "tz": "Asia/Shanghai"},
                "template_id": "veg_restoration",
                "boundary_id": boundary["boundary_id"],
                "boundary_version": boundary["version"],
            }
            tpl = {"id": "veg_restoration", "version": 1,
                   "spec_hash": "round2-snap", "name": "植被恢复"}
            run = F.create_run(pid, period, template=tpl, cycle="monthly",
                               params=cfg_run["params"], config=cfg_run,
                               boundary_version=boundary["version"], force=True)
            F.run_flow(run["run_id"], fake_io(sid, date_str))
            out = F.get_run(run["run_id"])
            pstep = next(s for s in out["steps"] if s["step"] == "patches")
            prov = (pstep.get("outputs") or {}).get("baseline_provenance") or {}
            if not prov:
                # 首期无上一期：patches 步骤 skipped（outputs 不落盘），按同口径重建基准记录
                proc_rows = next(s for s in out["steps"]
                                 if s["step"] == "process")["outputs"].get("results") or []
                prov = F._baseline_provenance(out, None, proc_rows, None)
            baselines[period] = prov
            runs.append({"run_id": run["run_id"], "period": period, "scene_id": sid,
                         "status": out["status"],
                         "baseline_run_id": prov.get("baseline_run_id"),
                         "baseline_period": prov.get("baseline_period"),
                         "steps": {s["step"]: s["status"] for s in out["steps"]}})
            run_flows[period] = out

        from fastapi.testclient import TestClient
        c = TestClient(appmod.app)

        # 4) N05：在 2025-02 复核一个图斑；2025-04 应保持独立待复核
        feb_out = run_flows["2025-02"]
        feb_patches = next(s for s in feb_out["steps"]
                           if s["step"] == "patches")["outputs"]["patches"]
        reviewed_id = None
        reviewed_area = None
        if feb_patches:
            reviewed_id = feb_patches[0]["patch_id"]
            rv = c.post("/api/mining/v15/patches/review", json={
                "project": pid, "patches": feb_patches, "patch_id": reviewed_id,
                "action": "confirmed", "reason": "样包现场核查确认（仅2月）",
                "reviewer": "二轮样包验收员"})
            if rv.status_code != 200:
                raise RuntimeError(f"图斑复核失败：{rv.text}")
            reviewed_area = rv.json().get("confirmed")
        apr_patches = next(s for s in run_flows["2025-04"]["steps"]
                           if s["step"] == "patches")["outputs"]["patches"]
        apr_pending = all(p.get("review_status") == "pending" and p.get("date")
                          for p in apr_patches) if apr_patches else True

        # 5) 报告确认 + 导出（最近一期 2025-04，验证第3节补正）
        last = run_flows["2025-04"]
        rid = next(s for s in last["steps"] if s["step"] == "report")["outputs"]["report_id"]
        r = c.post(f"/api/reports/{rid}/confirm",
                   json={"reviewer": "二轮样包验收员", "note": "四期样包确认版"})
        if r.status_code != 200:
            raise RuntimeError(f"报告确认失败：{r.text}")
        rep = c.post("/api/reporting/report", json={"report_id": rid})
        if rep.status_code != 200:
            raise RuntimeError(f"报告导出失败：{rep.text}")
        rep_d = rep.json()

        # 6) 制图（单期 + 对比）+ 复垦 + GIS + 整批归档
        map1 = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-04", "index": "NDVI", "zone_id": zid,
            "kind": "single", "paper": "A4", "orientation": "landscape",
            "title": "二轮样包 NDVI 单期图"})
        map2 = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-04", "base_period": "2025-01",
            "index": "NDVI", "kind": "compare", "paper": "A3",
            "orientation": "landscape", "title": "二轮样包 NDVI 对比图"})
        if map1.status_code != 200 or map2.status_code != 200:
            raise RuntimeError(f"出图失败：{map1.text} / {map2.text}")
        map1_d, map2_d = map1.json(), map2.json()

        rec_body = {
            "scope": "zone", "parcel_id": "R-ROUND2-01", "project_id": pid, "zone_id": zid,
            "name": "一号采坑东帮复垦区", "implementation_date": "2025-01-15",
            "indices": ["FVC", "BSI"],
            "options": {"mask": "none"},
            "before": {"scene_id": "SAMPLE_P1", "date": "2025-01-10"},
            "after": {"scene_id": "SAMPLE_P2", "date": "2025-02-10"},
            "current": {"scene_id": "SAMPLE_P4", "date": "2025-04-10"},
            "control": {"scene_id": "SAMPLE_CTRL", "date": "2025-04-10",
                        "geojson": _poly(116.3016, 116.3032)},
            "series": [{"scene_id": PERIODS[p][0], "date": PERIODS[p][1]}
                       for p in ("2025-01", "2025-02", "2025-03", "2025-04")],
        }
        rr = c.post("/api/mining/v15/reclamation/evaluate", json=rec_body)
        if rr.status_code != 200:
            raise RuntimeError(f"复垦评价失败：{rr.text}")
        rec_d = rr.json()

        gb = c.post("/api/reporting/gis-bundle", json={
            "project_id": pid, "period": "2025-04", "bundle_name": "二轮样包_GIS成果"})
        if gb.status_code != 200:
            raise RuntimeError(f"GIS 打包失败：{gb.text}")
        gb_d = gb.json()

        apr_flow = run_flows["2025-04"]
        pat_out = next(s for s in apr_flow["steps"]
                       if s["step"] == "patches")["outputs"]
        stats_out = next(s for s in apr_flow["steps"]
                         if s["step"] == "stats")["outputs"]
        apr_results = [x for x in next(s for s in apr_flow["steps"]
                                       if s["step"] == "process")["outputs"]
                       .get("results") or [] if x.get("tif")]

        # 7) 归集关键交付件（先把复垦 JSON、统计 Excel 落盘，再整批归档，保证归档内含全部成果）
        exports = dirs["04_exports"]

        def ec(src, name):
            dst = os.path.join(exports, name)
            shutil.copy2(src, dst)
            return dst

        exp = {
            "report_docx": ec(rep_d["docx"], "监测报告_2025-04_确认版.docx"),
            "report_pdf": ec(rep_d["pdf"], "监测报告_2025-04_确认版.pdf"),
            "map_single_png": ec(map1_d["png"], "专题图_NDVI_2025-04.png"),
            "map_single_pdf": ec(map1_d["pdf"], "专题图_NDVI_2025-04.pdf"),
            "map_compare_png": ec(map2_d["png"], "对比图_NDVI_2025-01_2025-04.png"),
            "map_compare_pdf": ec(map2_d["pdf"], "对比图_NDVI_2025-01_2025-04.pdf"),
            "gis_bundle": ec(gb_d["zip"], "GIS成果包_2025-04.zip"),
            "zone_stats_csv": ec(stats_out["files"]["csv"], "分区统计_2025-04.csv"),
            "zone_stats_json": ec(stats_out["files"]["json"], "分区统计_2025-04.json"),
            "patches_json": ec(pat_out["files"]["json"], "变化图斑_2025-04.json"),
            "patches_csv": ec(pat_out["files"]["csv"], "变化图斑_2025-04.csv"),
        }
        if pat_out["files"].get("gpkg") and os.path.isfile(pat_out["files"]["gpkg"]):
            exp["patches_gpkg"] = ec(pat_out["files"]["gpkg"], "变化图斑_2025-04.gpkg")
        rec_json = os.path.join(exports, "复垦评价_2025-04.json")
        with open(rec_json, "w", encoding="utf-8") as f:
            json.dump(rec_d, f, ensure_ascii=False, indent=2)
        exp["reclamation_json"] = rec_json
        ps_obj = rec_d.get("params_snapshot") or {}
        ps_ver = ps_obj.get("version") or "noversion"
        snap_json = os.path.join(exports, f"参数快照_{ps_ver}.json")
        with open(snap_json, "w", encoding="utf-8") as f:
            json.dump(ps_obj, f, ensure_ascii=False, indent=2)
        exp["params_snapshot_json"] = snap_json
        # 复垦评价报告（同一参数快照版本、同一 FVC 数值进入 Word/PDF）
        rec_rep = c.post("/api/reporting/report", json={
            "project_id": pid, "params_snapshot": ps_obj,
            "report": {
                "title": "复垦评价报告_2025-04",
                "project": {"name": proj.get("name"), "period": "2025-01→2025-04",
                            "batch_id": ps_ver},
                "overview": f"复垦评价（参数快照版本 {ps_ver}，端元方法 {ps_obj.get('method_label') or '-'}）",
                "data_inventory": [], "methods": [], "quality": {},
                "thematic_results": [], "zoning_stats": [], "cross_period_stats": [],
                "reclamation": rec_d, "params_snapshot": ps_obj, "patches": [],
                "limitations": ["遥感结果仅作线索，未经现场核查不得宣称成因或治理验收"],
                "review_opinion": "", "attachment_index": [],
            }})
        if rec_rep.status_code != 200:
            raise RuntimeError(f"复垦评价报告导出失败：{rec_rep.text}")
        rec_rep_d = rec_rep.json()
        exp["reclamation_report_docx"] = ec(rec_rep_d["docx"], "复垦评价报告_2025-04.docx")
        exp["reclamation_report_pdf"] = ec(rec_rep_d["pdf"], "复垦评价报告_2025-04.pdf")
        # 统计 Excel（报告第 3 节：整批归档补 Excel；用 reporting.export_table 真实生成 xlsx）
        with open(stats_out["files"]["csv"], encoding="utf-8-sig") as f:
            zrows = list(csv.DictReader(f))
        zone_xlsx = os.path.join(exports, "分区统计_2025-04.xlsx")
        RPT.export_table(zone_xlsx, rows=zrows, sheet="分区统计")
        exp["zone_stats_xlsx"] = zone_xlsx

        # 整批归档：按 11 类目录归档完整交付（报告/地图/统计/图斑/复垦/指数TIF/GIS包）
        arch_items = [
            {"id": "report_docx", "category": "10监测报告", "src": rep_d["docx"]},
            {"id": "report_pdf", "category": "10监测报告", "src": rep_d["pdf"]},
            {"id": "map_single", "category": "08专题地图", "src": map1_d["png"]},
            {"id": "map_compare", "category": "08专题地图", "src": map2_d["png"]},
            {"id": "zone_stats_csv", "category": "05监测分区统计",
             "src": stats_out["files"]["csv"]},
            {"id": "zone_stats_xlsx", "category": "05监测分区统计", "src": zone_xlsx},
            {"id": "patches_csv", "category": "07变化图斑", "src": pat_out["files"]["csv"]},
            {"id": "patches_json", "category": "07变化图斑", "src": pat_out["files"]["json"]},
            {"id": "reclamation_json", "category": "06多期变化分析", "src": rec_json},
            {"id": "params_snapshot", "category": "11数据质量及处理记录", "src": snap_json},
            {"id": "reclamation_report_docx", "category": "10监测报告",
             "src": exp["reclamation_report_docx"]},
            {"id": "reclamation_report_pdf", "category": "10监测报告",
             "src": exp["reclamation_report_pdf"]},
            {"id": "gis_bundle", "category": "11数据质量及处理记录", "src": gb_d["zip"]},
        ]
        if pat_out["files"].get("gpkg") and os.path.isfile(pat_out["files"]["gpkg"]):
            arch_items.append({"id": "patches_gpkg", "category": "07变化图斑",
                               "src": pat_out["files"]["gpkg"]})
        for res_row in apr_results:
            arch_items.append({"id": f"raster_{res_row['index']}",
                               "category": "03遥感指数成果", "src": res_row["tif"]})
        arc = c.post("/api/reporting/archive", json={
            "meta": {"project": pid, "period": "2025-04", "scene": "SAMPLE_P4",
                     "params_version": ps_ver,
                     "params_snapshot": ps_obj,
                     "note": "二轮四期整批归档（含报告/地图/统计/图斑/复垦/参数快照/指数TIF/Excel/GIS包）"},
            "items": arch_items})
        if arc.status_code != 200:
            raise RuntimeError(f"整批归档失败：{arc.text}")
        arc_d = arc.json()
        exp["archive"] = ec(arc_d["zip"], "整批归档_2025-04.zip")

        # 各期基准/边界/影像/图斑复核对照表
        compare = {"project": pid, "boundary": {
            "boundary_id": boundary["boundary_id"], "version": boundary["version"],
            "effective_date": boundary["effective_date"]}, "periods": []}
        for r in runs:
            compare["periods"].append({
                "period": r["period"], "run_id": r["run_id"], "status": r["status"],
                "scene_id": r["scene_id"], "baseline": baselines.get(r["period"]),
                "review_confirmed_area": reviewed_area if r["period"] == "2025-02" else None,
            })
        cmp_json = os.path.join(exports, "各期基准边界影像图斑归档对照.json")
        with open(cmp_json, "w", encoding="utf-8") as f:
            json.dump(compare, f, ensure_ascii=False, indent=2)
        exp["period_compare"] = cmp_json

        # 8) 逐文件打开校验
        open_rows, all_files = [], []
        for base in (dirs["02_scenes"], dirs["03_results"], dirs["04_exports"]):
            for dp, _dn, fns in os.walk(base):
                for fn in fns:
                    all_files.append(os.path.join(dp, fn))
        for p in sorted(all_files):
            chk = _open_check_file(p)
            open_rows.append({"path": _rel(p, out_dir), "bytes": os.path.getsize(p),
                              "sha256": _sha256(p), **chk})
        failed_open = [r for r in open_rows if not r["opened"]]

        # 9) N01~N05 + 第3节一致性断言
        checks = []

        def chk(name, ok, expected=None, actual=None):
            checks.append({"name": name, "passed": bool(ok),
                           "expected": expected, "actual": actual})

        run_by_period = {r["period"]: r for r in runs}
        # N01：补跑 2 月的基期必须是 1 月（乱序创建 01/03/04 后再建 02）
        chk("n01_backfill_baseline_is_january",
            run_by_period["2025-02"]["baseline_period"] == "2025-01",
            "2025-01", run_by_period["2025-02"]["baseline_period"])
        # 其余各期的基准严格早于本期
        earlier_ok = True
        for r in runs:
            b = r["baseline_period"]
            if b and b >= r["period"]:
                earlier_ok = False
        chk("n01_all_baselines_strictly_earlier", earlier_ok, "全部早于本期", True)
        # N02：四期边界均为当期有效版本（无回溯标记）；每期目标边界即该有效版本，
        # 有基准的期次其基准也必须是同一有效版本
        bnd_ok = True
        for p in PERIODS:
            prov = baselines.get(p) or {}
            if prov.get("target_boundary_version") != boundary["version"]:
                bnd_ok = False
            if prov.get("target_boundary_retrospective"):
                bnd_ok = False
            if prov.get("baseline_run_id"):
                if prov.get("baseline_boundary_version") != boundary["version"]:
                    bnd_ok = False
                if prov.get("baseline_boundary_retrospective"):
                    bnd_ok = False
        chk("n02_boundary_effective_all_periods", bnd_ok,
            boundary["version"], "consistent")
        # N02 补充：各期实际成像日记录完整（provenance 非空）
        dates_ok = all((baselines.get(p) or {}).get("target_imaging_dates")
                       for p in PERIODS)
        chk("n02_imaging_dates_recorded", dates_ok, "四期均有成像日",
            {p: (baselines.get(p) or {}).get("target_imaging_dates") for p in PERIODS})
        # N03：所有成果指数带版本目录与摘要
        fvc_ok = True
        fvc_means = {}
        for r in runs:
            fl = run_flows[r["period"]]
            res_rows = next(s for s in fl["steps"] if s["step"] == "process")["outputs"]["results"]
            fvc_ok &= all(x.get("version_dir") and x.get("manifest_digest") for x in res_rows)
            fvc_row = next(x for x in res_rows if x["index"] == "FVC")
            import rasterio
            with rasterio.open(fvc_row["tif"]) as ds:
                fvc_means[r["period"]] = float(np.nanmean(ds.read(1).astype("float64")))
        chk("n03_all_results_have_manifest", fvc_ok, True, fvc_ok)
        chk("fvc_mean_monotonic_across_four_periods",
            all(fvc_means[a] < fvc_means[b] for a, b in
                zip(("2025-01", "2025-02", "2025-03"), ("2025-02", "2025-03", "2025-04"))),
            "四期单调不减", fvc_means)
        # N05：2月确认、4月独立待复核且有日期
        chk("n05_feb_reviewed", bool(reviewed_id), "有复核图斑", reviewed_id)
        chk("n05_april_patches_independent_pending", apr_pending,
            "4月全部待复核且有日期", apr_pending)
        # 第3节：报告 batch/v1 状态、清单去重、参数可读
        full_text, _, _ = _docx_text(exp["report_docx"])
        rec_obj = c.get(f"/api/reports/{rid}").json()
        composed = c.post("/api/reporting/report", json={"report_id": rid}).json() if False else None
        chk("report_confirmed_status", rec_obj.get("status") == "confirmed",
            "confirmed", rec_obj.get("status"))
        chk("report_no_pending_in_confirmed_text",
            "待复核" not in full_text, "确认版不含待复核", "待复核" in full_text)
        chk("report_contains_batch_id", run_by_period["2025-04"]["run_id"] in full_text,
            run_by_period["2025-04"]["run_id"], "in docx")
        # V06：直接读取导出 JSON 核对项目、地块与分区映射（不以请求项目号替代输出值）
        with open(exp["reclamation_json"], encoding="utf-8") as _f:
            rec_file = json.load(_f)
        zmap = rec_file.get("zone_mapping") or {}
        chk("reclamation_has_project_and_parcel",
            rec_file.get("project") == pid and bool(rec_file.get("parcel_id"))
            and rec_file.get("parcel_id") == "R-ROUND2-01"
            and zmap.get("project") == pid and zmap.get("zone_id") == zid
            and any(z.get("zone_id") == zid for z in (zmap.get("zones") or [])),
            {"project": pid, "parcel_id": "R-ROUND2-01", "zone_id": zid},
            {"project": rec_file.get("project"), "parcel_id": rec_file.get("parcel_id"),
             "zone_mapping": {k: zmap.get(k) for k in ("project", "parcel_id", "zone_id",
                                                        "zone_name", "mapped")}})
        # 归档含报告 Word+PDF / 地图 / 统计 / 图斑 / 指数TIF / 复垦JSON / Excel / GIS包
        with zipfile.ZipFile(exp["archive"]) as z:
            anames = z.namelist()
            aman = json.loads(z.read("manifest.json").decode("utf-8"))
            pdf_name = next((n for n in anames
                             if n.lower().endswith(".pdf") and "报告" in n), None)
            pdf_bytes = z.read(pdf_name) if pdf_name else b""
            docx_name = next((n for n in anames
                              if n.lower().endswith(".docx") and "报告" in n), None)
            docx_bytes = z.read(docx_name) if docx_name else b""
            arc_rec_name = next((n for n in anames
                                 if n.endswith(".json") and "复垦" in n
                                 and not n.endswith("manifest.json")), None)
            arc_rec = json.loads(z.read(arc_rec_name).decode("utf-8")) if arc_rec_name else {}
        need_cats = ("10监测报告", "08专题地图", "05监测分区统计", "07变化图斑",
                     "03遥感指数成果", "06多期变化分析")
        chk("archive_full_delivery_categories",
            all(any(cat in n for n in anames) for cat in need_cats),
            list(need_cats), anames[:30])
        need_exts = (".tif", ".gpkg", ".json", ".xlsx", ".pdf", ".docx")
        chk("archive_delivery_file_types",
            all(any(n.lower().endswith(e) for n in anames) for e in need_exts),
            list(need_exts), anames[:60])
        # V07：归档内确认版 PDF/Word 与导出件字节一致，复垦 JSON 项目/分区一致
        with open(exp["report_pdf"], "rb") as _f:
            exp_pdf_bytes = _f.read()
        with open(exp["report_docx"], "rb") as _f:
            exp_docx_bytes = _f.read()
        pdf_ok = bool(pdf_bytes) and pdf_bytes == exp_pdf_bytes
        docx_ok = bool(docx_bytes) and docx_bytes == exp_docx_bytes
        chk("archive_confirmed_pdf_matches_export", pdf_ok,
            _sha256(exp["report_pdf"]), {"name": pdf_name,
                                         "sha256": hashlib.sha256(pdf_bytes).hexdigest()})
        chk("archive_confirmed_docx_matches_export", docx_ok,
            _sha256(exp["report_docx"]), {"name": docx_name,
                                          "sha256": hashlib.sha256(docx_bytes).hexdigest()})
        chk("archive_reclamation_json_matches_export",
            arc_rec.get("project") == pid and arc_rec.get("parcel_id") == "R-ROUND2-01"
            and (arc_rec.get("zone_mapping") or {}).get("zone_id") == zid,
            {"project": pid, "zone_id": zid},
            {"project": arc_rec.get("project"),
             "zone_id": (arc_rec.get("zone_mapping") or {}).get("zone_id")})
        # R4-02 收尾：参数快照贯通复垦 JSON / 报告 / 归档
        _ps = rec_file.get("params_snapshot") or {}
        _ps_ver = _ps.get("version")
        _rec_scope = rec_file.get("scope") or {}
        chk("reclamation_explicit_scope",
            _rec_scope.get("mode") == "zone" and _rec_scope.get("compat_source") == "explicit"
            and _rec_scope.get("requested_scope") == "zone" and _rec_scope.get("zone_id") == zid,
            {"mode": "zone", "compat_source": "explicit", "zone_id": zid},
            {k: _rec_scope.get(k) for k in ("mode", "compat_source", "requested_scope", "zone_id")})
        _fvc_cfg = ((_ps.get("indices") or {}).get("FVC") or {})
        _resolved = _ps.get("resolved_endmembers") or {}
        chk("reclamation_params_snapshot",
            bool(_ps_ver) and _ps.get("method") == "fixed"
            and _fvc_cfg.get("soil") == 0.05 and _fvc_cfg.get("veg") == 0.85
            and all(abs(float((_resolved.get(k) or {}).get("soil") or -1) - 0.05) < 1e-6
                    and abs(float((_resolved.get(k) or {}).get("veg") or -1) - 0.85) < 1e-6
                    for k in ("before", "current")),
            {"version": _ps_ver, "method": "fixed", "soil": 0.05, "veg": 0.85},
            {"version": _ps_ver, "method": _ps.get("method"),
             "indices_FVC": _fvc_cfg,
             "resolved": {k: _resolved.get(k) for k in ("before", "current")}})
        _fvc_val = rec_file.get("indicators", {}).get("fvc_increment", {}).get("value")
        rec_rep_text, _, _ = _docx_text(exp["reclamation_report_docx"])
        chk("report_contains_params_snapshot_and_fvc_value",
            bool(_ps_ver) and _ps_ver in rec_rep_text
            and (_ps.get("method_label") or "固定端元") in rec_rep_text
            and str(_fvc_val) in rec_rep_text
            and _ps_ver in full_text,
            {"version": _ps_ver, "value": _fvc_val},
            {"version_in_report": bool(_ps_ver and _ps_ver in rec_rep_text),
             "method_in_report": bool((_ps.get("method_label") or "x") in rec_rep_text),
             "value_in_report": bool(str(_fvc_val) in rec_rep_text),
             "version_in_main_report": bool(_ps_ver in full_text)})
        with zipfile.ZipFile(exp["archive"]) as _z2:
            _snap_names = [n for n in _z2.namelist() if "参数快照_" + str(_ps_ver) + ".json" in n]
            _arc_snap = json.loads(_z2.read(_snap_names[0]).decode("utf-8")) if _snap_names else {}
        chk("archive_params_snapshot_matches_reclamation",
            bool(_snap_names) and _arc_snap.get("version") == _ps_ver
            and arc_rec.get("params_snapshot", {}).get("version") == _ps_ver
            and arc_rec.get("indicators", {}).get("fvc_increment", {}).get("value") == _fvc_val
            and aman.get("meta", {}).get("params_version") == _ps_ver,
            {"version": _ps_ver, "fvc_increment": _fvc_val},
            {"snapshot_version": _arc_snap.get("version"),
             "archive_rec_version": arc_rec.get("params_snapshot", {}).get("version"),
             "manifest_params_version": aman.get("meta", {}).get("params_version"),
             "fvc_increment": arc_rec.get("indicators", {}).get("fvc_increment", {}).get("value")})
        aman_meta = aman.get("meta") if isinstance(aman.get("meta"), dict) else aman
        chk("archive_manifest_matches_project_period",
            str(aman_meta.get("project")) == pid and str(aman_meta.get("period")) == "2025-04"
            and aman_meta.get("archive_mode") == "full_batch",
            {"project": pid, "period": "2025-04", "archive_mode": "full_batch"},
            {"project": aman_meta.get("project"), "period": aman_meta.get("period"),
             "archive_mode": aman_meta.get("archive_mode")})

        # 10) 清单
        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": "round2_four_period_out_of_order",
            "project": {"project_id": pid, "name": proj.get("name"), "zone_id": zid},
            "execution_order": EXEC_ORDER,
            "periods": [r["period"] for r in runs],
            "runs": runs,
            "baselines": baselines,
            "patch_review": {"confirmed_patch_id": reviewed_id,
                             "feb_confirmed_area": reviewed_area,
                             "april_all_pending_with_date": apr_pending},
            "report_id": rid,
            "files": [{"path": r["path"], "bytes": r["bytes"],
                       "sha256": r["sha256"], "opened": r["opened"]}
                      for r in open_rows],
            "open_check": {"total": len(open_rows),
                           "opened": len(open_rows) - len(failed_open),
                           "failed": len(failed_open),
                           "failed_files": [r["path"] for r in failed_open]},
            "consistency_checks": checks,
            "ok": (not failed_open) and all(x["passed"] for x in checks),
        }
        with open(os.path.join(out_dir, "00_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        with open(os.path.join(dirs["05_verification"], "open_check.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"open_check": manifest["open_check"], "checks": checks,
                       "files": open_rows}, f, ensure_ascii=False, indent=2)
        readme = ["# 二轮四期乱序样包（N01~N05 整改证据）", "",
                  f"- 生成时间：{manifest['generated_at']}",
                  f"- 项目：{proj.get('name')}（{pid}）",
                  f"- 创建顺序：{' → '.join(EXEC_ORDER)}（02 为补跑）",
                  "- 各期运行与基准："]
        for r in runs:
            readme.append(f"  - {r['period']}：{r['run_id']}，基准={r['baseline_period']}"
                          f"（{r['baseline_run_id']}），{r['status']}")
        readme += ["", f"- 文件 {len(open_rows)}，可打开 {manifest['open_check']['opened']}，"
                  f"失败 {len(failed_open)}", "- 一致性断言："]
        for x in checks:
            readme.append(f"  - [{'通过' if x['passed'] else '失败'}] {x['name']}")
        with open(os.path.join(out_dir, "00_README.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(readme) + "\n")
        return manifest
    finally:
        for (obj, attr), val in saved.items():
            setattr(obj, attr, val)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--clean", action="store_true")
    args = ap.parse_args(argv)
    t0 = time.time()
    m = build(args.out, clean=args.clean)
    print(json.dumps({"ok": m["ok"], "out": os.path.abspath(args.out),
                      "files": len(m["files"]),
                      "open_failed": m["open_check"]["failed"],
                      "checks_failed": [c["name"] for c in m["consistency_checks"]
                                        if not c["passed"]],
                      "seconds": round(time.time() - t0, 2)}, ensure_ascii=False))
    return 0 if m["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
