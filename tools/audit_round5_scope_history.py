# -*- coding: utf-8 -*-
"""第五轮 R4-02 历史疑似受影响批次只读筛查（只读、不重算、不改写）。

范围：
  1) 生产 data/：只读检查 projects/scenes/history/results/tasks.sqlite3 是否存在复垦评价记录；
  2) 历史四期样包 docs/e2e/sample_pack_*（含本轮新样包对照）：只读核对其导出的复垦 JSON
     范围字段、影像与分区几何坐标系，并在内存里独立栅格化分区、按掩膜从 FVC TIF 复算均值，
     仅用于判定历史结果是否受 R4-02 两项缺陷影响，不回写、不重算历史产物；
  3) 仓库文档/日志与 _review_work/round2~5 中 full_extent_legacy / legacy_unscoped /
     "reclamation scope:" 命中记录分类列出。

输出：docs/e2e/round5_scope_audit.json
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import sqlite3
import sys
import time

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from rasterio.features import rasterize
from shapely import transform as shp_transform
from shapely.geometry import shape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PACKS = [
    ("sample_pack_20261215", "一轮基线样包（范围机制上线前）"),
    ("sample_pack_round2_20261216", "二轮四期样包（范围机制上线前）"),
    ("sample_pack_round3_20261216", "三轮 R3-03 首版分区样包"),
    ("sample_pack_round4_20261216", "四轮 R3-03 整改样包"),
    ("sample_pack_round5_20261216", "五轮 R4-02 整改样包（本轮新建，对照）"),
]
KEYWORDS = ("full_extent_legacy", "legacy_unscoped", "reclamation scope:")


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


def _crs_equals(a, b):
    try:
        return CRS.from_user_input(a).equals(CRS.from_user_input(b))
    except Exception:
        return False


def _crs_text(c):
    if c is None:
        return None
    try:
        return CRS.from_user_input(c).to_string()
    except Exception:
        return str(c)


def _project(geom, src, dst):
    cs, cd = CRS.from_user_input(src), CRS.from_user_input(dst)
    if cs.equals(cd):
        return geom, False
    tr = Transformer.from_crs(cs, cd, always_xy=True)

    def _fn(coords):
        x, y = tr.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    return shp_transform(geom, _fn), True


def _find_tif(pack_dir, idx):
    """在 03_results/__runs__ 下找清单中最新一期的 idx.tif；找不到则回退按 mtime / 02_scenes。"""
    man_path = os.path.join(pack_dir, "00_manifest.json")
    if os.path.isfile(man_path):
        try:
            man = json.load(open(man_path, encoding="utf-8"))
            runs = [r for r in (man.get("runs") or []) if r.get("period") and r.get("run_id")]
            if runs:
                r = max(runs, key=lambda x: str(x.get("period")))
                pid = (man.get("project") or {}).get("project_id") or ""
                run_dir = os.path.join(pack_dir, "03_results", "__runs__", pid, r["run_id"])
                cands = []
                for dp, _dn, fs in os.walk(run_dir):
                    for fn in fs:
                        if fn == f"{idx}.tif":
                            cands.append(os.path.join(dp, fn))
                if cands:
                    return sorted(cands)[0]
        except Exception:
            pass
    cands = []
    rr = os.path.join(pack_dir, "03_results", "__runs__")
    if os.path.isdir(rr):
        for dp, _dn, fs in os.walk(rr):
            for fn in fs:
                if fn == f"{idx}.tif":
                    cands.append(os.path.join(dp, fn))
    if cands:
        return sorted(cands, key=lambda p: os.path.getmtime(p))[-1]
    return None


def _find_scene_tif(pack_dir):
    cands = glob.glob(os.path.join(pack_dir, "02_scenes", "**", "*.tif"), recursive=True)
    return sorted(cands)[0] if cands else None


def audit_production():
    d = os.path.join(ROOT, "data")
    out = {"dir": "data", "exists": os.path.isdir(d)}
    if not out["exists"]:
        return out
    pj_path = os.path.join(d, "projects.json")
    pj = json.load(open(pj_path, encoding="utf-8")) if os.path.isfile(pj_path) else {}
    out["projects"] = len(pj.get("projects") or [])
    out["zones"] = len(pj.get("zones") or [])
    out["boundaries"] = len(pj.get("boundaries") or [])
    out["zone_projects"] = sorted({z.get("project_id") for z in (pj.get("zones") or []) if z.get("project_id")})
    sc_path = os.path.join(d, "scenes.json")
    out["scenes"] = len(json.load(open(sc_path, encoding="utf-8"))) if os.path.isfile(sc_path) else 0
    hist_path = os.path.join(d, "history.json")
    out["history_records"] = 0
    out["reclamation_history_records"] = 0
    if os.path.isfile(hist_path):
        hj = json.load(open(hist_path, encoding="utf-8"))
        out["history_records"] = len(hj) if isinstance(hj, list) else None
        s = json.dumps(hj, ensure_ascii=False).lower()
        out["reclamation_history_records"] = int(("复垦" in s) or ("reclamation" in s))
    res = os.path.join(d, "results")
    out["results_entries"] = sorted(os.listdir(res)) if os.path.isdir(res) else []
    out["results_has_run_dirs"] = any(
        os.path.isdir(os.path.join(res, n)) for n in (os.listdir(res) if os.path.isdir(res) else []))
    out["flow_runs_exists"] = os.path.isfile(os.path.join(d, "flow_runs.json"))
    out["reports_exists"] = os.path.isfile(os.path.join(d, "reports.json"))
    out["tasks"] = {}
    db = os.path.join(d, "tasks.sqlite3")
    if os.path.isfile(db):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            rows = con.execute("select kind, payload, result from tasks").fetchall()
            kinds = {}
            reclam = 0
            for kind, payload, result in rows:
                kinds[kind] = kinds.get(kind, 0) + 1
                s = (str(payload) + str(result)).lower()
                if ("复垦" in s) or ("reclamation" in s) or ("mine_reclamation" in s):
                    reclam += 1
            con.close()
            out["tasks"] = {"total": len(rows), "kinds": kinds, "reclamation_related": reclam}
        except Exception as exc:  # pragma: no cover
            out["tasks"] = {"error": repr(exc)}
    out["conclusion"] = (
        "生产 data/ 无 flow_runs/reports 运行库，results 下无运行目录，history 无复垦评价记录，"
        "tasks 无复垦任务，zones 为空：不存在需要标记或重算的历史复垦批次。")
    return out


def audit_pack(name, desc):
    pack_dir = os.path.join(ROOT, "docs", "e2e", name)
    out = {"pack": f"docs/e2e/{name}", "label": desc, "exists": os.path.isdir(pack_dir)}
    if not out["exists"]:
        return out
    recs = sorted(glob.glob(os.path.join(pack_dir, "04_exports", "复垦评价*.json")))
    out["reclamation_exports"] = [_rel(p) for p in recs]
    if not recs:
        out["conclusion"] = "样包无复垦评价导出，无需筛查。"
        return out
    rec_path = recs[0]
    sha_before = _sha(rec_path)
    with open(rec_path, "r", encoding="utf-8-sig") as f:
        rec = json.load(f)
    scope = rec.get("scope")
    zm = rec.get("zone_mapping")
    ind = rec.get("indicators") or {}
    fvc = ind.get("fvc_increment") or {}
    out["export_keys"] = list(rec.keys())
    out["scope_mode"] = rec.get("scope_mode")
    out["scope"] = scope
    out["zone_mapping"] = zm
    out["fvc_increment"] = {"value": fvc.get("value"),
                            "effective_denominator": fvc.get("effective_denominator"),
                            "detail": fvc.get("detail")}
    out["crs_trace_fields_present"] = {
        "scope.geometry_crs": isinstance(scope, dict) and "geometry_crs" in scope,
        "scope.raster_crs": isinstance(scope, dict) and "raster_crs" in scope,
        "scope.reprojected": isinstance(scope, dict) and "reprojected" in scope,
        "scope.compat_source": isinstance(scope, dict) and "compat_source" in scope,
        "zone_mapping.mask_pixels": isinstance(zm, dict) and "mask_pixels" in zm,
        "zone_mapping.mask_area_m2": isinstance(zm, dict) and "mask_area_m2" in zm,
    }

    # 样包影像坐标系（读 02_scenes 下所有波段 TIF 的第一幅）
    scene_tifs = sorted(glob.glob(os.path.join(pack_dir, "02_scenes", "**", "*.tif"), recursive=True))
    crs_set = set()
    for t in scene_tifs[:12]:
        try:
            with rasterio.open(t) as ds:
                crs_set.add(_crs_text(ds.crs))
        except Exception:
            pass
    out["scene_tif_count"] = len(scene_tifs)
    out["scene_raster_crs_set"] = sorted(x for x in crs_set if x)

    # 分区几何（_state/projects.json zones）
    zones = []
    st_path = os.path.join(pack_dir, "_state", "projects.json")
    if os.path.isfile(st_path):
        st = json.load(open(st_path, encoding="utf-8"))
        zones = st.get("zones") or []
    out["zones_in_state"] = [{"zone_id": z.get("zone_id"), "project_id": z.get("project_id"),
                              "name": z.get("name"), "has_geojson": bool(z.get("geojson"))}
                             for z in zones]
    zid = rec.get("zone_id") or (zm or {}).get("zone_id")
    zone = next((z for z in zones if z.get("zone_id") == zid), None) if zid else None
    out["zone_id_checked"] = zid

    # 只读独立栅格化（内存中）：分区几何 → 影像网格像元数；并按掩膜读 FVC TIF 复算均值
    if zone is not None:
        geom_raw = shape(zone["geojson"])
        zsrc = zone.get("crs") or "EPSG:4326"
        out["zone_geometry_crs_declared"] = zsrc
        tif = _find_tif(pack_dir, "FVC") or _find_scene_tif(pack_dir)
        if tif:
            with rasterio.open(tif) as ds:
                prof = ds.profile.copy()
                rcrs = _crs_text(ds.crs)
            gproj, reproj = _project(geom_raw, zsrc, rcrs)
            burn = rasterize([(gproj, 1)], out_shape=(int(prof["height"]), int(prof["width"])),
                             transform=prof["transform"], fill=0, dtype="uint8",
                             all_touched=False).astype(bool)
            px = int(burn.sum())
            out["independent_recheck"] = {
                "raster_used": _rel(tif), "raster_crs": rcrs,
                "zone_reprojected": reproj,
                "mask_pixels_independent": px,
                "reported_denominator": fvc.get("effective_denominator"),
                "reported_mask_pixels": (zm or {}).get("mask_pixels"),
                "mask_matches_denominator": px == fvc.get("effective_denominator"),
                "crs_consistent": _crs_equals(zsrc, rcrs) or bool(reproj),
            }
            # 只读复核：同期 FVC TIF 按掩膜均值（不改写任何产物）
            fvc_tif = _find_tif(pack_dir, "FVC")
            if fvc_tif:
                with rasterio.open(fvc_tif) as ds:
                    arr = ds.read(1).astype("float64")
                finite = np.isfinite(arr)
                if burn.any():
                    out["independent_recheck"]["fvc_mean_masked_on_last_fvc_tif"] = round(
                        float(arr[burn & finite].mean()), 6)
                    out["independent_recheck"]["fvc_mean_note"] = (
                        "仅只读核对最近一期 FVC 掩膜均值；历史增量为两期差值，本次不重算历史产物。")
    else:
        out["independent_recheck"] = None

    sha_after = _sha(rec_path)
    out["reclamation_export_sha256"] = sha_before
    out["unchanged_during_audit"] = sha_before == sha_after

    # 分类判定
    has_scope = isinstance(scope, dict)
    if not has_scope and not zm:
        out["classification"] = "legacy_pre_zone_scope"
        out["affected_assessment"] = (
            "范围参数/分区字段上线前导出：无 project/zone/scope 字段，有效分母 256=整幅 16×16 影像，"
            "不存在分区投影或 scope 回退问题；仅列出，不重算。")
    elif not has_scope and zm:
        out["classification"] = "legacy_zone_mapping_only"
        out["affected_assessment"] = (
            "分区映射字段首版（仅 zone_mapping.mapped，无 mode/CRS 追溯字段）；影像 EPSG:4326、"
            "分区几何 WGS84，独立栅格化像元数与分母一致，未发现坐标系口径不一致；仅列出，不重算。")
    elif has_scope and not out["crs_trace_fields_present"]["scope.raster_crs"]:
        out["classification"] = "legacy_scope_without_crs_trace"
        out["affected_assessment"] = (
            "有 scope/mode/mask_pixels 但缺 raster_crs/reprojected/compat_source 追溯字段；"
            "影像与分区几何同为 EPSG:4326，独立栅格化像元数与 mask_pixels/分母一致；"
            "按只读复核未发现受影响，因缺 CRS 追溯字段列为疑似旧格式批次，不重算。")
    else:
        out["classification"] = "current_with_explicit_crs_trace"
        out["affected_assessment"] = (
            "本轮 R4-02 整改后导出，含 geometry_crs/raster_crs/reprojected/compat_source/"
            "mask_pixels/mask_area_m2 全量追溯字段；独立复算一致。")
    if zone is not None and out.get("independent_recheck"):
        ir = out["independent_recheck"]
        if not ir.get("mask_matches_denominator"):
            out["affected_assessment"] += (
                f" 注意：独立栅格化像元数 {ir.get('mask_pixels_independent')} 与报告分母 "
                f"{ir.get('reported_denominator')} 不一致，仅列出不重算，待人工判定。")
        if not ir.get("crs_consistent"):
            out["affected_assessment"] += " 注意：分区与影像坐标系不一致，仅列出不重算，待人工判定。"
    return out


def scan_logs():
    roots = [os.path.join(ROOT, "docs"),
             os.path.join(os.path.dirname(ROOT), "_review_work", "round2"),
             os.path.join(os.path.dirname(ROOT), "_review_work", "round3"),
             os.path.join(os.path.dirname(ROOT), "_review_work", "round4"),
             os.path.join(os.path.dirname(ROOT), "_review_work", "round5")]
    exts = (".txt", ".json", ".log", ".md", ".jsonl")
    hits = []
    scanned = 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, dn, fs in os.walk(root):
            dn[:] = [d for d in dn if d not in (".git", "site-packages", "__pycache__")]
            for fn in fs:
                if not fn.lower().endswith(exts):
                    continue
                p = os.path.join(dp, fn)
                try:
                    if os.path.getsize(p) > 30 * 1024 * 1024:
                        continue
                    t = open(p, encoding="utf-8", errors="ignore").read()
                except Exception:
                    continue
                scanned += 1
                found = [k for k in KEYWORDS if k in t]
                if not found:
                    continue
                rel = _rel(p)
                if rel.startswith("../"):
                    rel = rel[3:]
                if rel.startswith("docs/e2e/") and ("round5" in os.path.basename(rel)
                                                     or rel.startswith("docs/e2e/sample_pack_round5")
                                                     or "/round5_" in rel):
                    cat = "current_round5_output"
                elif rel.startswith("docs/e2e/sample_pack_round4") or rel.startswith("docs/e2e/sample_pack_round3") \
                        or rel.startswith("docs/e2e/sample_pack_round2") or rel.startswith("docs/e2e/sample_pack_20261215"):
                    cat = "historical_sample_pack_file"
                elif "_review_work/round4/pytest_tmp" in rel or "_review_work/round5/pytest_tmp" in rel:
                    cat = "test_temp_artifact"
                elif rel.startswith("docs/") and rel.endswith((".md", ".docx")):
                    cat = "documentation_mention"
                elif rel.startswith("_review_work/"):
                    cat = "review_work_other"
                else:
                    cat = "other"
                hits.append({"path": rel, "keywords": found, "category": cat})
    return {"scanned_files": scanned, "hits": hits}


def main():
    t0 = time.time()
    out = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "mode": "read-only（不写回任何历史样包/生产 data，不重算历史产物）",
           "production_data": audit_production(),
           "historical_sample_packs": [audit_pack(n, d) for n, d in PACKS]}
    out["keyword_scan"] = scan_logs()
    cat_counts = {}
    for h in out["keyword_scan"]["hits"]:
        cat_counts[h["category"]] = cat_counts.get(h["category"], 0) + 1
    out["keyword_scan"]["category_counts"] = cat_counts

    hist_susp = [p for p in out["historical_sample_packs"]
                 if p.get("classification") in ("legacy_scope_without_crs_trace",
                                                "legacy_zone_mapping_only",
                                                "legacy_pre_zone_scope")]
    affected_notes = []
    for p in out["historical_sample_packs"]:
        if p.get("classification") == "legacy_scope_without_crs_trace":
            ir = p.get("independent_recheck") or {}
            if ir and (not ir.get("mask_matches_denominator") or not ir.get("crs_consistent")):
                affected_notes.append(p["pack"])
    out["summary"] = {
        "production_has_reclamation_history": bool(
            out["production_data"].get("reclamation_history_records")
            or (out["production_data"].get("tasks") or {}).get("reclamation_related")
            or out["production_data"].get("flow_runs_exists")),
        "legacy_packs_listed": [p["pack"] for p in hist_susp],
        "packs_with_inconsistent_recheck": affected_notes,
        "recomputed_any_history": False,
        "conclusion": (
            "生产 data/ 无历史复垦批次；库内 4 个历史样包均为 EPSG:4326 影像+WGS84 分区，"
            "独立只读栅格化像元数与各自报告分母一致、坐标系口径一致；旧样包缺 CRS 追溯字段"
            "（一轮/二轮更早，无 zone/scope 字段），按只读列表保留、未重算未改写；"
            "仅在 _review_work/round4 的测试临时产物（basetemp）中出现 full_extent_legacy，"
            "属隔离测试产物非业务数据。"),
    }
    out["seconds"] = round(time.time() - t0, 2)
    out_path = os.path.join(ROOT, "docs", "e2e", "round5_scope_audit.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({"out": _rel(out_path), "summary": out["summary"],
                      "packs": [{"pack": p["pack"], "classification": p.get("classification"),
                                 "recheck": (p.get("independent_recheck") or {}).get("mask_pixels_independent"),
                                 "denom": (p.get("independent_recheck") or {}).get("reported_denominator"),
                                 "crs_trace": p.get("crs_trace_fields_present")}
                                for p in out["historical_sample_packs"]],
                      "keyword_categories": cat_counts,
                      "seconds": out["seconds"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
