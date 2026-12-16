# -*- coding: utf-8 -*-
"""第六轮 R4-02 收尾四期样包独立复核（只读）。

在四轮复核（tools/verify_round4_sample_pack.py）基础上，针对第六轮样包
docs/e2e/sample_pack_round6_20261216 独立核对：

1. 复垦评价导出显式使用 scope=zone（compat_source=explicit、requested_scope=zone），
   分区像元数/面积由独立投影 + 栅格化复算一致；
2. 参数快照贯通：项目 _state/projects.json 的 FVC 固定端元 0.05/0.85 落到导出
   params_snapshot（版本 ps-…、method=fixed、resolved_endmembers 实际端元）、
   zone_mapping.params_version 一致；
3. 独立复算：按固定端元 0.05/0.85 从样包 NDVI 栅格重算 FVC，基期/当前期均值差×100
   与导出 fvc_increment.value 一致（样例应为 67.3177，但不硬编码该数值，只比对一致性）；
4. 导出 参数快照_<ver>.json 与复垦评价 JSON 内快照一致；
5. 报告：主监测报告含参数版本，复垦评价报告（docx/pdf）含参数版本、端元方法标注与实测 FVC 值；
6. 整批归档 zip：manifest meta.params_version/params_snapshot 与导出复垦一致，
   归档内 参数快照_<ver>.json、复垦评价_2025-04.json、复垦评价报告 docx/pdf 字节与导出一致。

只读样包，不修改任何文件、不调用应用接口。

用法：python tools/verify_round6_sample_pack.py [pack_dir] [out_json]
默认：pack_dir=docs/e2e/sample_pack_round6_20261216
      out_json=docs/e2e/round6_sample_pack_check.json
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import sys
import zipfile

import numpy as np
import rasterio
from rasterio.features import rasterize
from shapely.geometry import shape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.verify_round4_sample_pack import verify as verify_round4  # noqa: E402
from tools.verify_round5_sample_pack import (  # noqa: E402
    _crs, _find_tif, _masked_mean, _pixel_area_m2, _project,
)


def _docx_text(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    xml = re.sub(r"</w:p>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    return (text.replace("&amp;", "&").replace("&lt;", "<")
                .replace("&gt;", ">").replace("&quot;", '"'))


def _sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def _sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(pack_dir):
    pack_dir = os.path.abspath(pack_dir)
    out = verify_round4(pack_dir)
    extra = {"pack": out.get("pack"), "checks": {}, "problems": []}

    def bad(msg):
        extra["problems"].append(msg)
        out["ok"] = False
        out.setdefault("problems", []).append("R6: " + msg)

    results_root = os.path.join(pack_dir, "03_results")
    exports = os.path.join(pack_dir, "04_exports")
    with open(os.path.join(pack_dir, "00_manifest.json"), "r", encoding="utf-8") as f:
        man = json.load(f)
    pid = man["project"]["project_id"]
    runs = {r["period"]: r for r in man.get("runs") or []}

    rec_files = sorted(glob.glob(os.path.join(exports, "复垦评价*.json")))
    if not rec_files:
        bad("缺少复垦评价导出 JSON")
        out["round6_pack_check"] = extra
        return out
    with open(rec_files[0], "r", encoding="utf-8-sig") as f:
        rec = json.load(f)
    scope = rec.get("scope") or {}
    zm = rec.get("zone_mapping") or {}
    ind = rec.get("indicators") or {}
    snap = rec.get("params_snapshot") or {}
    fv = ind.get("fvc_increment") or {}

    checks = {}

    # ---------- 1) 显式 scope=zone ----------
    scope_checks = {
        "mode_is_zone": scope.get("mode") == "zone",
        "compat_source_explicit": scope.get("compat_source") == "explicit",
        "requested_scope_zone": scope.get("requested_scope") == "zone",
        "not_legacy_inferred": scope.get("legacy_inferred") is False,
        "not_legacy_unscoped": scope.get("legacy_unscoped") is False,
        "zone_id_matches": bool(scope.get("zone_id")) and scope.get("zone_id") == rec.get("zone_id"),
    }
    for k, ok in scope_checks.items():
        if not ok:
            bad(f"导出范围标记不符：{k}（scope={json.dumps(scope, ensure_ascii=False)[:300]}）")
    checks["explicit_scope"] = {"scope": scope, "checks": scope_checks}

    # ---------- 2) 参数快照 ----------
    with open(os.path.join(pack_dir, "_state", "projects.json"), "r", encoding="utf-8") as f:
        st = json.load(f)
    proj = st.get("project") or next((p for p in (st.get("projects") or []) if p.get("project_id") == pid), {})
    proj_fvc = ((proj.get("params") or {}).get("FVC")) or {}
    fvc_params = ((snap.get("indices") or {}).get("FVC")) or {}
    resolved = snap.get("resolved_endmembers") or {}
    ver = snap.get("version") or ""
    snap_checks = {
        "version_format": bool(re.fullmatch(r"ps-[0-9a-f]{12}", str(ver))),
        "schema": snap.get("schema") == "rs-system-params-snapshot-v1",
        "method_fixed": snap.get("method") == "fixed",
        "label_has_endmembers": "0.05" in str(snap.get("method_label")) and "0.85" in str(snap.get("method_label")),
        "indices_fvc_fixed": (fvc_params.get("endmember") == "fixed"
                              and abs(float(fvc_params.get("soil", -1)) - 0.05) < 1e-9
                              and abs(float(fvc_params.get("veg", -1)) - 0.85) < 1e-9),
        "project_params_fixed": (proj_fvc.get("endmember") == "fixed"
                                 and float(proj_fvc.get("soil", -1)) == 0.05
                                 and float(proj_fvc.get("veg", -1)) == 0.85),
        "source_project": snap.get("source") == "project",
        "zone_mapping_version_match": zm.get("params_version") == ver,
        "rec_params_version_match": rec.get("params_version") == ver,
        "rec_fvc_method_fixed": rec.get("fvc_method") == "fixed",
        "resolved_before_current": all(
            k in resolved and resolved[k].get("method") == "fixed"
            and abs(float(resolved[k].get("soil", -1)) - 0.05) < 1e-9
            and abs(float(resolved[k].get("veg", -1)) - 0.85) < 1e-9
            and str(resolved[k].get("version") or "").startswith("fvc-em-")
            for k in ("before", "current")),
    }
    for k, ok in snap_checks.items():
        if not ok:
            bad(f"参数快照检查不符：{k}（version={ver}, method={snap.get('method')}, FVC={fvc_params}）")
    checks["params_snapshot"] = {
        "version": ver, "method": snap.get("method"), "method_label": snap.get("method_label"),
        "source": snap.get("source"), "indices_FVC": fvc_params,
        "project_params_FVC": proj_fvc,
        "resolved_before": resolved.get("before"), "resolved_current": resolved.get("current"),
        "checks": snap_checks,
    }

    # 导出 参数快照_<ver>.json 是否与复垦 JSON 一致
    snap_file = os.path.join(exports, f"参数快照_{ver}.json") if ver else None
    snap_file_ok = bool(snap_file and os.path.exists(snap_file))
    snap_file_same = False
    if snap_file_ok:
        with open(snap_file, "r", encoding="utf-8-sig") as f:
            snap_export = json.load(f)
        snap_file_same = (snap_export.get("version") == ver
                          and snap_export.get("indices") == snap.get("indices")
                          and snap_export.get("resolved_endmembers") == snap.get("resolved_endmembers"))
        if not snap_file_same:
            bad("导出 参数快照 JSON 与复垦评价内 params_snapshot 不一致")
    else:
        bad(f"缺少参数快照导出文件：{os.path.basename(snap_file) if snap_file else '无版本号'}")
    checks["params_snapshot_export"] = {
        "file": os.path.basename(snap_file) if snap_file else None,
        "exists": snap_file_ok, "matches_reclamation": snap_file_same,
    }

    # ---------- 3) 独立复算：分区像元/面积 + 固定端元 FVC ----------
    with open(os.path.join(pack_dir, "_state", "scenes.json"), "r", encoding="utf-8") as f:
        scenes = json.load(f)
    zones = [z for z in (st.get("zones") or []) if z.get("project_id") == pid]
    zone = next((z for z in zones if z.get("zone_id") == rec.get("zone_id")), None)
    per = fv.get("periods") or []
    period_by_date = {}
    for pname, r in runs.items():
        for s in scenes:
            if s.get("scene_id") == r.get("scene_id") and s.get("date"):
                period_by_date[s["date"]] = pname
    if zone is None:
        bad(f"projects.json 中找不到分区 {rec.get('zone_id')}")
    elif len(per) < 2:
        bad("fvc_increment 缺少基期/当前期日期")
    else:
        zsrc = zone.get("crs") or ((zone.get("geojson") or {}).get("crs") or {}).get("properties", {}).get("name") or "EPSG:4326"
        zgeom = shape(zone["geojson"])
        cur_period = period_by_date.get(per[1])
        bef_period = period_by_date.get(per[0])
        cur_tif = _find_tif(results_root, pid, runs[cur_period]["run_id"], "FVC") if cur_period else None
        bef_tif = _find_tif(results_root, pid, runs[bef_period]["run_id"], "FVC") if bef_period else None
        cur_ndvi = _find_tif(results_root, pid, runs[cur_period]["run_id"], "NDVI") if cur_period else None
        bef_ndvi = _find_tif(results_root, pid, runs[bef_period]["run_id"], "NDVI") if bef_period else None
        if not all([cur_tif, bef_tif, cur_ndvi, bef_ndvi]):
            bad(f"找不到 FVC/NDVI 栅格：{bef_tif}, {cur_tif}, {bef_ndvi}, {cur_ndvi}")
        else:
            with rasterio.open(cur_tif) as ds:
                prof = ds.profile.copy()
                rast_crs = ds.crs
            from pyproj import CRS
            rast_crs_txt = CRS.from_user_input(rast_crs).to_string()
            g_proj, reproj = _project(zgeom, zsrc, rast_crs_txt)
            burn = rasterize([(g_proj, 1)], out_shape=(int(prof["height"]), int(prof["width"])),
                             transform=prof["transform"], fill=0, dtype="uint8",
                             all_touched=False).astype(bool)
            px = int(burn.sum())
            px_area = _pixel_area_m2(prof)
            area = round(px * px_area, 4)
            ok_px = (px == scope.get("mask_pixels") == zm.get("mask_pixels")
                     == fv.get("effective_denominator"))
            ok_area = abs(area - float(scope.get("mask_area_m2") or -1)) <= 0.01
            if not ok_px:
                bad(f"独立栅格化像元数不一致：独立 {px}，导出 {scope.get('mask_pixels')}/{fv.get('effective_denominator')}")
            if not ok_area:
                bad(f"掩膜面积不一致：独立 {area}，导出 {scope.get('mask_area_m2')}")

            # 固定端元独立复算：FVC = clip((NDVI - soil)/(veg - soil), 0, 1)（0~1），增量×100
            soil, veg = float(fvc_params.get("soil", 0.05)), float(fvc_params.get("veg", 0.85))
            fvc_means = {}
            for label, ndvi_path in (("before", bef_ndvi), ("current", cur_ndvi)):
                with rasterio.open(ndvi_path) as ds:
                    nd = ds.read(1).astype("float64")
                f = np.clip((nd - soil) / (veg - soil), 0, 1)
                okm = burn & np.isfinite(nd)
                fvc_means[label] = round(float(f[okm].mean()), 6) if okm.any() else None
            inc_ind = round((fvc_means["current"] - fvc_means["before"]) * 100, 6)
            det = fv.get("detail") or {}
            ok_inc = (abs(float(fv.get("value") or 0) - inc_ind) <= 5e-4
                      and det.get("before_mean") is not None and det.get("current_mean") is not None
                      and abs(det["before_mean"] - fvc_means["before"]) <= 1e-5
                      and abs(det["current_mean"] - fvc_means["current"]) <= 1e-5)
            if not ok_inc:
                bad(f"固定端元独立复算不一致：独立 {fvc_means['before']}→{fvc_means['current']} 增量 {inc_ind}，"
                    f"导出 {det.get('before_mean')}→{det.get('current_mean')} 增量 {fv.get('value')}")
            # FVC 栅格均值与 NDVI 重算值互相印证
            fvc_bef_tif_mean, _ = _masked_mean(bef_tif, burn)
            fvc_cur_tif_mean, _ = _masked_mean(cur_tif, burn)
            ok_tif = (fvc_bef_tif_mean is not None and fvc_cur_tif_mean is not None
                      and abs(fvc_bef_tif_mean - fvc_means["before"]) <= 1e-5
                      and abs(fvc_cur_tif_mean - fvc_means["current"]) <= 1e-5)
            if not ok_tif:
                bad(f"FVC 栅格均值与固定端元独立复算不一致：栅格 {fvc_bef_tif_mean}→{fvc_cur_tif_mean}，"
                    f"独立 {fvc_means['before']}→{fvc_means['current']}")
            checks["independent_fvc"] = {
                "zone_id": rec.get("zone_id"),
                "geometry_source_crs": zsrc,
                "raster_crs_actual": rast_crs_txt,
                "reprojected_overall": reproj,
                "independent_mask_pixels": px,
                "export_mask_pixels": scope.get("mask_pixels"),
                "independent_mask_area_m2": area,
                "export_mask_area_m2": scope.get("mask_area_m2"),
                "fixed_endmember": {"soil": soil, "veg": veg},
                "fvc_before_tif": os.path.relpath(bef_tif, pack_dir).replace("\\", "/"),
                "fvc_current_tif": os.path.relpath(cur_tif, pack_dir).replace("\\", "/"),
                "ndvi_before_tif": os.path.relpath(bef_ndvi, pack_dir).replace("\\", "/"),
                "ndvi_current_tif": os.path.relpath(cur_ndvi, pack_dir).replace("\\", "/"),
                "independent_fvc_before_mean": fvc_means["before"],
                "independent_fvc_current_mean": fvc_means["current"],
                "independent_fvc_increment": inc_ind,
                "export_fvc_increment": fv.get("value"),
                "fvc_tif_before_mean": fvc_bef_tif_mean,
                "fvc_tif_current_mean": fvc_cur_tif_mean,
                "checks": {"mask_pixels_match": ok_px, "mask_area_match": ok_area,
                           "fixed_endmember_increment_match": ok_inc, "fvc_tif_match": ok_tif},
            }

    # ---------- 4) 报告贯通：主报告 + 复垦评价报告 ----------
    fvc_val = fv.get("value")
    label = str(snap.get("method_label") or "")
    main_rep = sorted(glob.glob(os.path.join(exports, "监测报告_*确认版.docx")))
    rec_rep = sorted(glob.glob(os.path.join(exports, "复垦评价报告_*.docx")))
    rec_pdf = sorted(glob.glob(os.path.join(exports, "复垦评价报告_*.pdf")))
    rep_checks = {
        "main_report_found": bool(main_rep),
        "main_report_has_version": bool(main_rep) and ver in _docx_text(main_rep[0]),
        "reclamation_report_found": bool(rec_rep),
        "reclamation_report_has_version": bool(rec_rep) and ver in _docx_text(rec_rep[0]),
        "reclamation_report_has_method_label": bool(rec_rep) and label in _docx_text(rec_rep[0]),
        "reclamation_report_has_value": bool(rec_rep) and fvc_val is not None and str(fvc_val) in _docx_text(rec_rep[0]),
        "reclamation_pdf_found": bool(rec_pdf) and os.path.getsize(rec_pdf[0]) > 1000,
    }
    for k, ok in rep_checks.items():
        if not ok:
            bad(f"报告贯通检查不符：{k}")
    checks["reports"] = {
        "main_report": os.path.basename(main_rep[0]) if main_rep else None,
        "reclamation_report_docx": os.path.basename(rec_rep[0]) if rec_rep else None,
        "reclamation_report_pdf": os.path.basename(rec_pdf[0]) if rec_pdf else None,
        "reclamation_report_pdf_bytes": os.path.getsize(rec_pdf[0]) if rec_pdf else 0,
        "expected_version": ver, "expected_method_label": label, "expected_fvc_value": fvc_val,
        "checks": rep_checks,
    }

    # ---------- 5) 整批归档 zip ----------
    zips = [p for p in sorted(glob.glob(os.path.join(exports, "整批归档_*.zip")))]
    arc_checks = {"archive_found": bool(zips)}
    if zips:
        zpath = zips[0]
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            man_name = next((n for n in names if n == "manifest.json" or n.endswith("/manifest.json")), None)
            aman = json.loads(z.read(man_name).decode("utf-8")) if man_name else {}
            meta = aman.get("meta") or {}
            p_snap = next((n for n in names if n.endswith(f"参数快照_{ver}.json")), None)
            p_rec = next((n for n in names if n.endswith("复垦评价_2025-04.json") or n.endswith(f"复垦评价_{ver}.json")), None)
            p_docx = next((n for n in names if n.endswith("复垦评价报告_2025-04.docx")), None)
            p_pdf = next((n for n in names if n.endswith("复垦评价报告_2025-04.pdf")), None)
            arc_checks.update({
                "zip": os.path.relpath(zpath, pack_dir).replace("\\", "/"),
                "entry_count": len(names),
                "manifest_found": man_name is not None,
                "meta_params_version": meta.get("params_version"),
                "meta_params_version_match": meta.get("params_version") == ver,
                "meta_snapshot_version_match": ((meta.get("params_snapshot") or {}).get("version") == ver),
                "snapshot_entry": p_snap,
                "reclamation_entry": p_rec,
                "reclamation_report_docx_entry": p_docx,
                "reclamation_report_pdf_entry": p_pdf,
            })
            if p_snap:
                s2 = json.loads(z.read(p_snap).decode("utf-8"))
                arc_checks["snapshot_entry_version_match"] = s2.get("version") == ver
                arc_checks["snapshot_entry_matches_export"] = (
                    s2 == json.load(open(snap_file, "r", encoding="utf-8-sig")) if snap_file_ok else False)
            if p_rec:
                r2 = json.loads(z.read(p_rec).decode("utf-8"))
                arc_checks["reclamation_entry_value"] = ((r2.get("indicators") or {}).get("fvc_increment") or {}).get("value")
                arc_checks["reclamation_entry_version_match"] = (r2.get("params_snapshot") or {}).get("version") == ver
                arc_checks["reclamation_entry_value_match"] = arc_checks["reclamation_entry_value"] == fvc_val
            if p_docx and rec_rep:
                arc_checks["reclamation_docx_bytes_equal"] = _sha256_bytes(z.read(p_docx)) == _sha256_file(rec_rep[0])
            if p_pdf and rec_pdf:
                arc_checks["reclamation_pdf_bytes_equal"] = _sha256_bytes(z.read(p_pdf)) == _sha256_file(rec_pdf[0])
            for k in ("meta_params_version_match", "meta_snapshot_version_match",
                      "snapshot_entry_version_match", "snapshot_entry_matches_export",
                      "reclamation_entry_version_match", "reclamation_entry_value_match",
                      "reclamation_docx_bytes_equal", "reclamation_pdf_bytes_equal"):
                if arc_checks.get(k) is not True:
                    bad(f"归档贯通检查不符：{k}（值为 {arc_checks.get(k)!r}）")
    else:
        bad("缺少整批归档 zip")
    checks["archive"] = arc_checks

    extra["checks"] = checks
    extra["ok"] = not extra["problems"]
    out["round6_pack_check"] = extra
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pack = argv[0] if argv else os.path.join(ROOT, "docs", "e2e", "sample_pack_round6_20261216")
    out_path = argv[1] if len(argv) > 1 else os.path.join(ROOT, "docs", "e2e", "round6_sample_pack_check.json")
    res = verify(pack)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    r6 = res.get("round6_pack_check") or {}
    ck = r6.get("checks") or {}
    summary = {
        "pack": res.get("pack"), "ok": res.get("ok"), "problems": res.get("problems"),
        "manifest_files": res.get("manifest_files"),
        "round4_ok": (res.get("reclamation_check") or {}).get("valid"),
        "round6_ok": r6.get("ok"),
        "params_version": (ck.get("params_snapshot") or {}).get("version"),
        "fvc_value": (ck.get("independent_fvc") or {}).get("export_fvc_increment"),
        "fvc_independent": (ck.get("independent_fvc") or {}).get("independent_fvc_increment"),
        "mask_pixels": (ck.get("independent_fvc") or {}).get("independent_mask_pixels"),
        "archive_meta_version": (ck.get("archive") or {}).get("meta_params_version"),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
