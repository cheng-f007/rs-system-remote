# -*- coding: utf-8 -*-
"""生成同一矿区三期合成成果样包并逐文件打开校验、核对结果对应关系。

用途：复验整改交付材料。使用隔离临时状态目录（不触碰 data/ 真实项目与历史），
通过真实流程引擎/指数管线/分区统计/图斑/复垦/报告/制图/归档接口生成样包：

    三期合成场景（2025-01/02/03，同一矿区、植被逐步恢复）
      → 项目 + 矿界 + 分区
      → flow 运行（search/select/download 使用本地已登记场景；quality 按 SCL 实测；
        process 走 run_indices 独立运行目录与校验发布；stats 分区统计+复垦摘要；
        patches 共同网格变化图斑；report 待复核草稿）
      → 报告确认 → Word/PDF 导出 → 专题图/对比图 PNG/PDF → GIS 打包 → 归档 zip
      → 复垦评价（前/后/当前 + 对照区 + 三期序列 + 趋势）
      → 逐文件打开校验（rasterio/PIL/PDF 结构/docx/zip/json/csv/sqlite-gpkg）
      → 结果相互对应断言（指数均值、分区统计、图斑计数、复垦趋势、报告/归档引用）

运行：
    python tools/build_review_sample_pack.py --out docs/e2e/sample_pack_20261215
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
import xml.etree.ElementTree as ET
from datetime import date

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TR_ORIGIN = (116.3000, 39.9400, 0.0002, 0.0002)  # west, north, xres, yres


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path, base):
    try:
        return os.path.relpath(path, base).replace("\\", "/")
    except ValueError:
        return path.replace("\\", "/")


def _write_band(path, arr, dtype="float32", crs="EPSG:4326", tr=None):
    import rasterio
    from rasterio.transform import from_origin
    h, w = arr.shape
    tr = tr or from_origin(*TR_ORIGIN)
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h,
                       count=1, dtype=dtype, crs=crs, transform=tr) as ds:
        ds.write(arr.astype(dtype), 1)
    return path


def _dn(rho):
    return (rho * 10000 + 1000).astype("float32")


def _make_scene(scene_dir, sid, veg_frac, date_str):
    """合成哨兵场景：左裸土右植被（按 veg_frac 从右侧扩展），含 SCL 质量波段。"""
    root = os.path.join(scene_dir, f"bands_{sid}")
    os.makedirs(root, exist_ok=True)
    h = w = 16
    soil = {"blue": 0.10, "green": 0.16, "red": 0.32, "nir": 0.14,
            "swir1": 0.44, "swir2": 0.28}
    veg = {"blue": 0.06, "green": 0.14, "red": 0.06, "nir": 0.66,
           "swir1": 0.12, "swir2": 0.16}
    refl = {k: np.full((h, w), v, "float32") for k, v in soil.items()}
    ncol = int(round(w * veg_frac))
    scl = np.full((h, w), 5, "uint8")       # 5=裸土
    if ncol > 0:
        for k in soil:
            refl[k][:, w - ncol:] = veg[k]
        scl[:, w - ncol:] = 4               # 4=植被
    bands = {}
    for k, arr in refl.items():
        p = os.path.join(root, f"{k}.tif")
        _write_band(p, _dn(arr))
        bands[k] = p
    scl_path = os.path.join(root, "scl.tif")
    _write_band(scl_path, scl, dtype="uint8")
    bands["scl"] = scl_path
    return {"scene_id": sid, "name": sid, "product_id": sid, "source": "sentinel",
            "date": date_str, "cloud": 0.0, "root": root, "bands": bands,
            "has_thermal": False}


def _poly(x1=116.3000, x2=116.3032):
    return {"type": "Polygon", "coordinates": [[
        [x1, 39.9368], [x2, 39.9368], [x2, 39.9400], [x1, 39.9400],
        [x1, 39.9368]]]}


def _docx_text(path):
    """解析 docx（OOXML zip）正文文本、段落数与表格数，不依赖 python-docx。"""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    paras = []
    for p in root.iter(ns + "p"):
        texts = [t.text or "" for t in p.iter(ns + "t")]
        if texts:
            paras.append("".join(texts))
    tbls = list(root.iter(ns + "tbl"))
    return "\n".join(paras), len(paras), len(tbls)


def _open_check_file(path):
    """逐扩展名打开校验，返回 {opened, method, detail}。"""
    ext = os.path.splitext(path)[1].lower()
    info = {"opened": False, "method": "", "detail": {}}
    try:
        if ext in (".tif", ".tiff"):
            import rasterio
            with rasterio.open(path) as ds:
                arr = ds.read(1)
                fin = arr[np.isfinite(arr)] if arr.dtype.kind == "f" else arr
                info["method"] = "rasterio.open+read(1)"
                info["detail"] = {
                    "width": int(ds.width), "height": int(ds.height),
                    "count": int(ds.count), "dtype": ds.dtypes[0],
                    "crs": str(ds.crs), "finite_pixels": int(fin.size),
                    "min": (float(np.nanmin(fin)) if fin.size else None),
                    "max": (float(np.nanmax(fin)) if fin.size else None),
                }
            info["opened"] = True
        elif ext == ".png":
            from PIL import Image
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                info["detail"] = {"size": list(im.size), "mode": im.mode}
            info["method"] = "PIL.Image.verify+open"
            info["opened"] = True
        elif ext == ".pdf":
            with open(path, "rb") as f:
                b = f.read()
            ok = b[:5] == b"%PDF-" and b"%%EOF" in b[-2048:] and len(b) > 800
            info["method"] = "PDF 头/尾结构校验"
            info["detail"] = {"bytes": len(b), "header": b[:8].decode("latin1")}
            info["opened"] = bool(ok)
        elif ext == ".docx":
            text, n_par, n_tbl = _docx_text(path)
            info["method"] = "OOXML zip+document.xml 解析"
            info["detail"] = {"paragraphs": n_par, "tables": n_tbl,
                              "text_head": text[:200]}
            info["opened"] = bool(text.strip())
        elif ext == ".zip":
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
                names = z.namelist()
                man = None
                if "manifest.json" in names:
                    man = json.loads(z.read("manifest.json").decode("utf-8"))
            info["method"] = "zipfile.testzip+manifest 解析"
            info["detail"] = {"entries": len(names), "bad_member": bad,
                              "has_manifest": man is not None,
                              "sample": names[:6]}
            info["opened"] = bad is None and len(names) > 0
        elif ext == ".json":
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            info["method"] = "json.load"
            info["detail"] = {"type": type(d).__name__,
                              "keys": (list(d)[:8] if isinstance(d, dict) else None),
                              "len": (len(d) if isinstance(d, (list, dict)) else None)}
            info["opened"] = True
        elif ext == ".csv":
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            info["method"] = "csv.reader(utf-8-sig)"
            info["detail"] = {"rows": len(rows),
                              "header": rows[0][:8] if rows else []}
            info["opened"] = len(rows) >= 1
        elif ext == ".gpkg":
            con = sqlite3.connect(path)
            try:
                cur = con.cursor()
                tabs = [r[0] for r in cur.execute(
                    "SELECT table_name FROM gpkg_contents").fetchall()]
                counts = {}
                for t in tabs:
                    counts[t] = int(cur.execute(
                        f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
            finally:
                con.close()
            info["method"] = "sqlite3 查询 gpkg_contents+要素计数"
            info["detail"] = {"layers": tabs, "feature_counts": counts}
            info["opened"] = bool(tabs)
        elif ext == ".md":
            with open(path, encoding="utf-8") as f:
                text = f.read()
            info["method"] = "utf-8 文本读取"
            info["detail"] = {"chars": len(text)}
            info["opened"] = True
        else:
            info["method"] = "字节读取"
            with open(path, "rb") as f:
                info["detail"] = {"bytes": len(f.read())}
            info["opened"] = True
    except Exception as e:  # noqa: BLE001
        info["error"] = f"{type(e).__name__}: {e}"
        info["opened"] = False
    return info


def build(out_dir, clean=False):
    from rasterio.transform import from_origin

    out_dir = os.path.abspath(out_dir)
    if os.path.isdir(out_dir) and os.listdir(out_dir):
        if not clean:
            raise SystemExit(f"输出目录非空：{out_dir}（如需重建加 --clean）")
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)

    state = os.path.join(out_dir, "_state")
    scene_dir = os.path.join(out_dir, "02_scenes")
    results = os.path.join(out_dir, "03_results")
    exports = os.path.join(out_dir, "04_exports")
    verif = os.path.join(out_dir, "05_verification")
    for d in (state, scene_dir, results, exports, verif):
        os.makedirs(d, exist_ok=True)

    # 延迟导入，避免 import 时触发真实数据路径
    from backend import app as appmod
    from backend import config as cfg
    from backend import flow as F
    from backend import flow_reports as FR
    from backend import mine_patches as MP
    from backend import projects as projects_mod
    from backend import templates as T
    from backend.indices import pipeline, utils as iutils

    saved = {}

    def patch(obj, attr, value):
        saved[(obj, attr)] = getattr(obj, attr)
        setattr(obj, attr, value)

    try:
        patch(cfg, "SCENES_PATH", os.path.join(state, "scenes.json"))
        patch(projects_mod, "PROJECTS_PATH", os.path.join(state, "projects.json"))
        patch(F, "FLOW_RUNS_PATH", os.path.join(state, "flow_runs.json"))
        patch(FR, "REPORTS_PATH", os.path.join(state, "reports.json"))
        patch(MP, "REVIEWS_PATH", os.path.join(state, "patch_reviews.json"))
        patch(T, "TEMPLATES_PATH", os.path.join(state, "templates.json"))
        patch(T, "TVDI_BASELINES_PATH", os.path.join(state, "tvdi.json"))
        patch(pipeline, "get_results_root", lambda: results)
        patch(iutils, "get_results_root", lambda: results)
        patch(cfg, "get_results_root", lambda: results)
        patch(appmod, "get_results_root", lambda: results)

        # 1) 合成场景（同一矿区三期 + 对照区）
        scenes = [
            _make_scene(scene_dir, "SAMPLE_P1", 0.25, "2025-01-10"),
            _make_scene(scene_dir, "SAMPLE_P2", 0.50, "2025-02-10"),
            _make_scene(scene_dir, "SAMPLE_P3", 0.75, "2025-03-10"),
            _make_scene(scene_dir, "SAMPLE_CTRL", 1.00, "2025-03-10"),
        ]
        cfg.save_scenes(scenes)

        # 2) 项目 + 矿界 + 分区
        proj = projects_mod.create_project({
            "name": "复验样包矿", "number": "SAMPLE-2025-01", "mineral": "煤",
            "mining_method": "露天", "timezone": "Asia/Shanghai",
            "default_source": "sentinel", "template": "veg_restoration"})
        pid = proj["project_id"]
        projects_mod.add_boundary(pid, "monitoring", _poly(), name="矿区监测范围",
                                  effective_date="2025-01-01")
        zone = projects_mod.add_zone(pid, "pit", _poly(), name="一号采坑")
        zid = zone["zone_id"]

        # 3) 三期流程运行（quality/process/stats/patches/report 走真实适配器）
        def fake_io(scene_id, date_str):
            return {
                "search": lambda ctx: {"candidates": [
                    {"id": scene_id, "name": scene_id, "date": date_str,
                     "cloud": 0.0}]},
                "select": lambda ctx: {
                    "product": {"product_id": scene_id, "name": scene_id,
                                "date": date_str, "source": "sentinel"},
                    "alternatives": [], "rejected": []},
                "download": lambda ctx: {
                    "scene_id": scene_id, "cached": True,
                    "skipped_reason": "样包使用本地已登记合成场景",
                    "downloads": {"requests": 0, "added_files": 0,
                                  "added_bytes": 0, "cached": True}},
            }

        periods = [("2025-01", "SAMPLE_P1", "2025-01-10", "2025-01-01", "2025-01-31"),
                   ("2025-02", "SAMPLE_P2", "2025-02-10", "2025-02-01", "2025-02-28"),
                   ("2025-03", "SAMPLE_P3", "2025-03-10", "2025-03-01", "2025-03-31")]
        runs = []
        run_flows = {}
        for idx, (period, sid, date_str, wstart, wend) in enumerate(periods):
            cfg_run = {
                "bbox": [116.3000, 39.9368, 116.3032, 39.9400],
                "clip": None, "indices": ["NDVI", "FVC", "BSI"],
                "params": {"NDVI": {}, "BSI": {},
                           "FVC": {"endmember": "fixed", "soil": 0.05,
                                   "veg": 0.85}},
                "gopts": {"mask": "none"},
                "source": "sentinel", "max_cloud": 30, "min_coverage": 60,
                "min_effective_pct": 70,
                "period": period, "cycle": "monthly",
                "period_window": {"period": period, "start": wstart,
                                  "end": wend, "tz": "Asia/Shanghai"},
                "template_id": "veg_restoration",
            }
            tpl = {"id": "veg_restoration", "version": 1, "spec_hash": "sample-snap",
                   "name": "植被恢复"}
            run = F.create_run(pid, period, template=tpl, cycle="monthly",
                               params=cfg_run["params"], config=cfg_run,
                               policy={"min_free_bytes": 0, "max_concurrent": 4},
                               force=bool(idx))
            out = F.run_flow(run["run_id"], fake_io(sid, date_str))
            out = F.get_run(run["run_id"])
            runs.append({"run_id": run["run_id"], "period": period,
                         "scene_id": sid, "status": out["status"],
                         "steps": {s["step"]: s["status"] for s in out["steps"]}})
            run_flows[period] = out

        # 4) 报告确认 + 导出 Word/PDF（最近一期运行生成的待复核草稿）
        from fastapi.testclient import TestClient
        c = TestClient(appmod.app)
        last = run_flows["2025-03"]
        rep_step = next(s for s in last["steps"] if s["step"] == "report")
        rid = rep_step["outputs"]["report_id"]
        r = c.post(f"/api/reports/{rid}/confirm",
                   json={"reviewer": "样包验收员", "note": "三期样包确认版"})
        if r.status_code != 200:
            raise RuntimeError(f"报告确认失败：{r.status_code} {r.text}")
        rep = c.post("/api/reporting/report", json={"report_id": rid})
        if rep.status_code != 200:
            raise RuntimeError(f"报告导出失败：{rep.status_code} {rep.text}")
        rep_d = rep.json()

        # 5) 专题图（单期）+ 多期对比图
        map1 = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-03", "index": "NDVI",
            "zone_id": zid, "kind": "single", "paper": "A4",
            "orientation": "landscape", "title": "复验样包 NDVI 单期图"})
        if map1.status_code != 200:
            raise RuntimeError(f"单期出图失败：{map1.status_code} {map1.text}")
        map1_d = map1.json()
        map2 = c.post("/api/reporting/map", json={
            "project_id": pid, "period": "2025-03", "base_period": "2025-01",
            "index": "NDVI", "kind": "compare", "paper": "A3",
            "orientation": "landscape", "title": "复验样包 NDVI 对比图"})
        if map2.status_code != 200:
            raise RuntimeError(f"对比出图失败：{map2.status_code} {map2.text}")
        map2_d = map2.json()

        # 6) 复垦评价（前/后/当前 + 对照区 + 三期序列 + 趋势）
        rec_body = {
            "parcel_id": "R-SAMPLE-01", "name": "一号采坑东帮复垦区",
            "implementation_date": "2025-01-15",
            "indices": ["FVC", "BSI"],
            "options": {"mask": "none",
                        "params": {"FVC": {"endmember": "fixed",
                                           "soil": 0.05, "veg": 0.85}}},
            "before": {"scene_id": "SAMPLE_P1", "date": "2025-01-10"},
            "after": {"scene_id": "SAMPLE_P2", "date": "2025-02-10"},
            "current": {"scene_id": "SAMPLE_P3", "date": "2025-03-10"},
            "control": {"scene_id": "SAMPLE_CTRL", "date": "2025-03-10",
                        "geojson": _poly(116.3016, 116.3032)},
            "series": [
                {"scene_id": "SAMPLE_P1", "date": "2025-01-10"},
                {"scene_id": "SAMPLE_P2", "date": "2025-02-10"},
                {"scene_id": "SAMPLE_P3", "date": "2025-03-10"},
            ],
        }
        rr = c.post("/api/mining/v15/reclamation/evaluate", json=rec_body)
        if rr.status_code != 200:
            raise RuntimeError(f"复垦评价失败：{rr.status_code} {rr.text}")
        rec_d = rr.json()

        # 7) GIS 打包 + 归档
        gb = c.post("/api/reporting/gis-bundle", json={
            "project_id": pid, "period": "2025-03",
            "bundle_name": "复验样包_GIS成果"})
        if gb.status_code != 200:
            raise RuntimeError(f"GIS 打包失败：{gb.status_code} {gb.text}")
        gb_d = gb.json()

        pat_flow = run_flows["2025-03"]
        pat_step = next(s for s in pat_flow["steps"] if s["step"] == "patches")
        pat_out = pat_step["outputs"]
        stats_step = next(s for s in pat_flow["steps"] if s["step"] == "stats")
        stats_out = stats_step["outputs"]
        arch_items = [
            {"id": "map_ndvi_single", "category": "08专题地图",
             "src": map1_d["png"]},
            {"id": "map_ndvi_compare", "category": "08专题地图",
             "src": map2_d["png"]},
            {"id": "zone_stats", "category": "05监测分区统计",
             "src": stats_out["files"]["csv"]},
            {"id": "patches_csv", "category": "07变化图斑",
             "src": pat_out["files"]["csv"]},
        ]
        arc = c.post(f"/api/reports/{rid}/archive", json={
            "meta": {"project": pid, "period": "2025-03",
                     "scene": "SAMPLE_P3", "note": "三期样包归档"},
            "items": arch_items})
        if arc.status_code != 200:
            raise RuntimeError(f"归档失败：{arc.status_code} {arc.text}")
        arc_d = arc.json()

        # 8) 归集关键交付件到 04_exports
        def export_copy(src, name):
            dst = os.path.join(exports, name)
            shutil.copy2(src, dst)
            return dst

        exp_files = {
            "report_docx": export_copy(rep_d["docx"], "监测报告_2025-03_确认版.docx"),
            "report_pdf": export_copy(rep_d["pdf"], "监测报告_2025-03_确认版.pdf"),
            "map_single_png": export_copy(map1_d["png"], "专题图_NDVI_2025-03.png"),
            "map_single_pdf": export_copy(map1_d["pdf"], "专题图_NDVI_2025-03.pdf"),
            "map_compare_png": export_copy(map2_d["png"],
                                           "对比图_NDVI_2025-01_2025-03.png"),
            "map_compare_pdf": export_copy(map2_d["pdf"],
                                           "对比图_NDVI_2025-01_2025-03.pdf"),
            "gis_bundle": export_copy(gb_d["zip"], "GIS成果包_2025-03.zip"),
            "archive": export_copy(arc_d["zip"], "归档包_2025-03.zip"),
            "zone_stats_csv": export_copy(stats_out["files"]["csv"],
                                          "分区统计_2025-03.csv"),
            "zone_stats_json": export_copy(stats_out["files"]["json"],
                                           "分区统计_2025-03.json"),
            "patches_json": export_copy(pat_out["files"]["json"],
                                        "变化图斑_2025-03.json"),
            "patches_csv": export_copy(pat_out["files"]["csv"],
                                       "变化图斑_2025-03.csv"),
        }
        if pat_out["files"].get("gpkg") and os.path.isfile(pat_out["files"]["gpkg"]):
            exp_files["patches_gpkg"] = export_copy(pat_out["files"]["gpkg"],
                                                    "变化图斑_2025-03.gpkg")
        rec_json = os.path.join(exports, "复垦评价_2025-03.json")
        with open(rec_json, "w", encoding="utf-8") as f:
            json.dump(rec_d, f, ensure_ascii=False, indent=2)
        exp_files["reclamation_json"] = rec_json

        # 9) 打开校验
        open_rows = []
        all_files = []
        for base in (scene_dir, results, exports):
            for dp, _dn, fns in os.walk(base):
                for fn in fns:
                    all_files.append(os.path.join(dp, fn))
        for p in sorted(all_files):
            chk = _open_check_file(p)
            open_rows.append({"path": _rel(p, out_dir), "bytes": os.path.getsize(p),
                              "sha256": _sha256(p), **chk})
        failed_open = [r for r in open_rows if not r["opened"]]

        # 10) 结果相互对应断言
        checks = []

        def chk(name, ok, expected=None, actual=None):
            checks.append({"name": name, "passed": bool(ok),
                           "expected": expected, "actual": actual})

        # 10.1 三期指数成果相互独立、统计均值随植被恢复单调上升
        fvc_means = {}
        ndvi_ok = True
        version_dirs = {}
        for r in runs:
            fl = run_flows[r["period"]]
            ps = next(s for s in fl["steps"] if s["step"] == "process")
            res_rows = ps["outputs"]["results"]
            for row in res_rows:
                if not os.path.isfile(row["tif"]):
                    ndvi_ok = False
                if not row.get("version_dir") or not os.path.isdir(row["version_dir"]):
                    ndvi_ok = False
                version_dirs.setdefault(r["period"], set()).add(row.get("version_dir"))
            chk(f"{r['period']}_process_results", len(res_rows) == 3,
                "3 个指数", len(res_rows))
            # 读取 FVC tif 均值
            import rasterio
            fvc_row = next(x for x in res_rows if x["index"] == "FVC")
            with rasterio.open(fvc_row["tif"]) as ds:
                arr = ds.read(1).astype("float64")
                fvc_means[r["period"]] = float(np.nanmean(arr))
        chk("indices_version_dirs_exist", ndvi_ok, True, ndvi_ok)
        chk("independent_version_dirs_per_period",
            all(len(v) == 3 for v in version_dirs.values()),
            "每期 3 个独立版本目录",
            {k: len(v) for k, v in version_dirs.items()})
        chk("fvc_mean_increases_with_recovery",
            fvc_means["2025-01"] < fvc_means["2025-02"] < fvc_means["2025-03"],
            "P1 < P2 < P3", fvc_means)

        # 10.2 分区统计 JSON / CSV 记录一致
        zj = json.load(open(exp_files["zone_stats_json"], encoding="utf-8"))
        with open(exp_files["zone_stats_csv"], encoding="utf-8-sig", newline="") as f:
            zrows = list(csv.DictReader(f))
        z_records = ((zj.get("report") or {}).get("records")
                     if isinstance(zj, dict) else None) or (
            zj.get("records") if isinstance(zj, dict) else zj)
        n_json = len(z_records) if z_records is not None else 0
        chk("zone_stats_csv_matches_json", len(zrows) == n_json and n_json >= 1,
            {"json_records": n_json}, {"csv_rows": len(zrows)})
        chk("zone_stats_zone_id_present",
            any(zid in str(v) for v in (zrows[0].values() if zrows else [])),
            zid, zrows[0].get("zone_id") if zrows else None)

        # 10.3 图斑计数与规则子项、GPKG/CSV 一致
        pj = json.load(open(exp_files["patches_json"], encoding="utf-8"))
        patches_list = pj.get("patches") if isinstance(pj, dict) else pj
        p_count = len(patches_list or [])
        sub = pat_out.get("sub_status") or []
        sub_sum = sum(int(x.get("count") or 0) for x in sub)
        chk("patches_count_matches_rule_substatus",
            p_count == pat_out.get("count") == sub_sum and p_count >= 1,
            {"count": pat_out.get("count"), "sub_sum": sub_sum}, p_count)
        with open(exp_files["patches_csv"], encoding="utf-8-sig", newline="") as f:
            prows = list(csv.DictReader(f))
        chk("patches_csv_matches_json", len(prows) == p_count,
            p_count, len(prows))
        gpkg_counts = None
        if "patches_gpkg" in exp_files:
            con = sqlite3.connect(exp_files["patches_gpkg"])
            try:
                layer = con.execute(
                    "SELECT table_name FROM gpkg_contents LIMIT 1").fetchone()[0]
                gpkg_counts = int(con.execute(
                    f'SELECT COUNT(*) FROM "{layer}"').fetchone()[0])
            finally:
                con.close()
            chk("patches_gpkg_matches_json", gpkg_counts == p_count,
                p_count, gpkg_counts)
        chk("patches_previous_run_linked",
            pat_out.get("previous_run_id") == runs[1]["run_id"],
            runs[1]["run_id"], pat_out.get("previous_run_id"))

        # 10.4 复垦评价：前/后/当前 + 对照 + 序列 + 趋势一致
        inds = rec_d.get("indicators") or {}
        tr = rec_d.get("trend") or {}
        curve = tr.get("trend_curve") or []
        vals = [x.get("value") for x in curve]
        chk("reclamation_fvc_increment",
            inds.get("fvc_increment", {}).get("computed") is True
            and (inds["fvc_increment"].get("value") or 0) > 0,
            ">0", inds.get("fvc_increment", {}).get("value"))
        chk("reclamation_control_used",
            inds.get("relative_recovery_level", {}).get("computed") is True
            and inds["relative_recovery_level"].get("detail", {}).get("control_mean")
            is not None,
            "control_mean/ratio 非空",
            inds.get("relative_recovery_level", {}).get("detail"))
        chk("reclamation_series_stability",
            inds.get("recovery_stability", {}).get("computed") is True
            and inds["recovery_stability"].get("detail", {}).get(
                "valid_observations") == 3,
            3, inds.get("recovery_stability", {}).get("detail"))
        chk("reclamation_trend_three_points",
            len(curve) == 3 and all(v is not None for v in vals)
            and vals == sorted(vals),
            "3 期且单调不减", vals)
        chk("reclamation_trend_table_and_map",
            bool(tr.get("stats_table")) and bool(tr.get("change_grade_map")),
            "stats_table/change_grade_map 非空",
            {"table": len(tr.get("stats_table") or []),
             "map": len(tr.get("change_grade_map") or [])})

        # 10.5 报告/制图/归档相互对应
        full_text, _n_par, _n_tbl = _docx_text(exp_files["report_docx"])
        chk("report_docx_contains_project_and_period",
            "复验样包矿" in full_text and "监测报告" in full_text
            and "2025-03" in full_text,
            "含矿名/监测报告/期间", {"chars": len(full_text)})
        rec_api = c.get(f"/api/reports/{rid}")
        rec_obj = rec_api.json() if rec_api.status_code == 200 else {}
        chk("report_confirmed_and_artifacts",
            rec_obj.get("status") == "confirmed"
            and bool(rec_obj.get("artifacts", {}).get("docx"))
            and bool(rec_obj.get("artifacts", {}).get("pdf")),
            "confirmed + artifacts.docx/pdf",
            {"status": rec_obj.get("status"),
             "artifacts": sorted((rec_obj.get("artifacts") or {}).keys())})
        chk("map_single_links_and_run",
            map1_d.get("run_ids") == [runs[2]["run_id"]]
            and map1_d.get("periods") == ["2025-03"]
            and bool(map1_d.get("png_url")) and bool(map1_d.get("pdf_url")),
            {"run": runs[2]["run_id"], "periods": ["2025-03"]},
            {"run_ids": map1_d.get("run_ids"), "periods": map1_d.get("periods")})
        chk("map_compare_two_runs",
            set(map2_d.get("run_ids") or []) == {runs[0]["run_id"], runs[2]["run_id"]}
            and map2_d.get("periods") == ["2025-01", "2025-03"],
            "两期运行与期间",
            {"run_ids": map2_d.get("run_ids"), "periods": map2_d.get("periods")})
        with zipfile.ZipFile(exp_files["gis_bundle"]) as z:
            gnames = z.namelist()
        chk("gis_bundle_contains_tif_and_manifest",
            "manifest.json" in gnames and any(n.endswith(".tif") for n in gnames),
            True, {"entries": len(gnames)})
        with zipfile.ZipFile(exp_files["archive"]) as z:
            anames = z.namelist()
            aman = json.loads(z.read("manifest.json").decode("utf-8"))
        chk("archive_contains_report_maps_stats",
            any("10监测报告" in n for n in anames)
            and any("08专题地图" in n for n in anames)
            and any("05监测分区统计" in n for n in anames)
            and any("07变化图斑" in n for n in anames),
            "4 类目录齐全", anames[:20])
        aman_meta = aman.get("meta") if isinstance(aman.get("meta"), dict) else aman
        chk("archive_manifest_matches_project_period",
            str(aman_meta.get("project")) == str(pid)
            and str(aman_meta.get("period")) == "2025-03",
            {"project": pid, "period": "2025-03"},
            {"project": aman_meta.get("project"),
             "period": aman_meta.get("period")})

        # 11) 写出清单与打开记录
        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "project": {"project_id": pid, "name": proj.get("name"),
                        "zone_id": zid, "zone_name": zone.get("name")},
            "periods": [r["period"] for r in runs],
            "scenes": [{"scene_id": s["scene_id"], "date": s["date"]}
                       for s in scenes],
            "runs": runs,
            "report_id": rid,
            "files": [{"path": r["path"], "bytes": r["bytes"],
                       "sha256": r["sha256"], "opened": r["opened"],
                       "method": r["method"]} for r in open_rows],
            "open_check": {
                "total": len(open_rows),
                "opened": len(open_rows) - len(failed_open),
                "failed": len(failed_open),
                "failed_files": [r["path"] for r in failed_open],
                "by_type": {},
            },
            "consistency_checks": checks,
            "ok": (not failed_open) and all(x["passed"] for x in checks),
        }
        by_type = {}
        for r in open_rows:
            ext = os.path.splitext(r["path"])[1].lower() or "(none)"
            t = by_type.setdefault(ext, {"total": 0, "opened": 0})
            t["total"] += 1
            t["opened"] += 1 if r["opened"] else 0
        manifest["open_check"]["by_type"] = by_type
        with open(os.path.join(out_dir, "00_manifest.json"), "w",
                  encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        with open(os.path.join(verif, "open_check.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"open_check": manifest["open_check"],
                       "checks": checks, "files": open_rows},
                      f, ensure_ascii=False, indent=2)
        lines = ["# 三期样包打开与一致性校验记录", "",
                 f"- 生成时间：{manifest['generated_at']}",
                 f"- 项目：{proj.get('name')}（{pid}），分区：{zone.get('name')}（{zid}）",
                 f"- 期次：{'、'.join(manifest['periods'])}",
                 "- 运行编号："]
        for r in runs:
            lines.append(f"  - {r['period']}：`{r['run_id']}`（{r['status']}）")
        lines += ["", "## 逐文件打开", "",
                  f"- 文件总数 {len(open_rows)}，可打开 {manifest['open_check']['opened']}，"
                  f"失败 {len(failed_open)}",
                  "", "| 类型 | 总数 | 可打开 |", "|---|---|---|"]
        for ext, t in sorted(by_type.items()):
            lines.append(f"| {ext} | {t['total']} | {t['opened']} |")
        lines += ["", "## 结果对应关系", "", "| 校验项 | 结果 | 预期 | 实际 |",
                  "|---|---|---|---|"]
        for x in checks:
            lines.append(f"| {x['name']} | {'通过' if x['passed'] else '失败'} | "
                         f"{json.dumps(x['expected'], ensure_ascii=False)} | "
                         f"{json.dumps(x['actual'], ensure_ascii=False)[:200]} |")
        lines += ["", "## 关键交付件", ""]
        for k, p in exp_files.items():
            lines.append(f"- {k}：`{_rel(p, out_dir)}`（{os.path.getsize(p)} 字节）")
        if failed_open:
            lines += ["", "## 打开失败文件", ""]
            for r in failed_open:
                lines.append(f"- `{r['path']}`：{r.get('error') or r.get('method')}")
        with open(os.path.join(out_dir, "00_README.md"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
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
                      "seconds": round(time.time() - t0, 2)},
                     ensure_ascii=False))
    return 0 if m["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
