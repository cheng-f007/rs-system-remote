# -*- coding: utf-8 -*-
"""第四轮四期样包独立复核：重算三项指数均值、核对定义域分区表、整批归档与报告。

只读 docs/e2e/sample_pack_round4_20261216，不修改任何样包内数据。
输出 docs/e2e/round4_sample_pack_check.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import zipfile

import numpy as np
import rasterio

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

EXPECTED = {
    "2025-01": {"NDVI": -0.085145, "FVC": 0.244792, "BSI": 0.240000},
    "2025-02": {"NDVI": 0.221014, "FVC": 0.489583, "BSI": -0.040000},
    "2025-03": {"NDVI": 0.527174, "FVC": 0.734375, "BSI": -0.320000},
    "2025-04": {"NDVI": 0.756793, "FVC": 0.917969, "BSI": -0.530000},
}


def _sha(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(pack_dir: str) -> dict:
    pack_dir = os.path.abspath(pack_dir)
    with open(os.path.join(pack_dir, "00_manifest.json"), "r", encoding="utf-8") as f:
        man = json.load(f)
    out = {"pack": os.path.relpath(pack_dir, ROOT).replace("\\", "/"),
           "generated_at": man.get("generated_at"), "ok": True, "problems": []}

    def bad(msg):
        out["ok"] = False
        out["problems"].append(msg)

    # 1) 清单文件存在性与 SHA-256
    files = man.get("files") or []
    file_bad = []
    for it in files:
        p = os.path.join(pack_dir, it["path"])
        if not os.path.isfile(p):
            file_bad.append({"path": it["path"], "reason": "missing"})
        elif _sha(p) != it.get("sha256"):
            file_bad.append({"path": it["path"], "reason": "sha256_mismatch"})
    out["manifest_files"] = len(files)
    out["manifest_mismatches"] = file_bad
    if file_bad:
        bad(f"清单文件不一致 {len(file_bad)} 项")
    out["open_check"] = man.get("open_check")
    if not (man.get("open_check") or {}).get("failed") == 0:
        bad("样包打开检查未全部通过")

    # 2) 重算三项指数：读取各运行不可变目录的主指数 TIF，对比分区表与期望值
    runs = {r["period"]: r for r in man.get("runs") or []}
    results_root = os.path.join(pack_dir, "03_results")
    runs_root = os.path.join(results_root, "__runs__")
    pid = man["project"]["project_id"]
    out["runs"] = []
    index_check = {}
    for period in ("2025-01", "2025-02", "2025-03", "2025-04"):
        r = runs.get(period)
        if not r:
            bad(f"缺少期间 {period} 运行")
            continue
        run_id = r["run_id"]
        run_dir = os.path.join(runs_root, pid, run_id)
        # 分区统计 JSON
        zone_json = os.path.join(results_root, "mining", "flow", run_id,
                                 f"zone_stats_{period}.json")
        zone_means = {}
        if os.path.isfile(zone_json):
            with open(zone_json, "r", encoding="utf-8") as f:
                zj = json.load(f)
            for rec in (zj.get("report") or {}).get("records") or []:
                zone_means[(rec.get("period"), rec.get("index"))] = rec.get("mean")
        per = {"period": period, "run_id": run_id, "status": r.get("status"),
               "indices": {}}
        for idx in ("NDVI", "FVC", "BSI"):
            cands = []
            for dp, _dn, fs in os.walk(run_dir):
                for fn in fs:
                    if fn == f"{idx}.tif" and os.path.basename(dp).split("@")[0] == idx:
                        cands.append(os.path.join(dp, fn))
            if not cands:
                bad(f"{period} 运行目录缺少 {idx}.tif")
                continue
            tif = cands[0]
            with rasterio.open(tif) as ds:
                arr = ds.read(1).astype("float64")
                finite = np.isfinite(arr)
                if "nodata" in ds.profile and ds.nodata is not None:
                    finite &= arr != ds.nodata
                mean = float(np.mean(arr[finite])) if finite.any() else None
                shape = [int(ds.width), int(ds.height)]
            zmean = zone_means.get((period, idx))
            exp = EXPECTED[period][idx]
            ok_val = (mean is not None and abs(round(mean, 6) - exp) <= 1e-6
                      and zmean is not None and abs(round(float(mean), 6) - float(zmean)) <= 5e-6)
            per["indices"][idx] = {
                "tif": os.path.relpath(tif, pack_dir).replace("\\", "/"),
                "shape": shape, "mean_recomputed": round(mean, 6) if mean is not None else None,
                "mean_zone_table": zmean, "mean_expected": exp, "match": ok_val,
            }
            if not ok_val:
                bad(f"{period} {idx} 均值不一致：重算 {mean} 分区表 {zmean} 期望 {exp}")
        out["runs"].append(per)
        index_check[period] = per["indices"]
    out["index_check"] = index_check

    # 3) 报告与整批归档
    exp_dir = os.path.join(pack_dir, "04_exports")
    exports = sorted(os.listdir(exp_dir)) if os.path.isdir(exp_dir) else []
    out["exports"] = exports
    pdfs = [n for n in exports if n.startswith("监测报告") and n.lower().endswith(".pdf")]
    docxs = [n for n in exports if n.startswith("监测报告") and n.lower().endswith(".docx")]
    zips = [n for n in exports if n.startswith("整批归档") and n.lower().endswith(".zip")]
    rec_jsons = [n for n in exports if n.startswith("复垦评价") and n.lower().endswith(".json")]
    rep_check = {"pdf": bool(pdfs), "docx": bool(docxs), "zip": bool(zips),
                 "reclamation_json": bool(rec_jsons)}
    if not all((pdfs, docxs, zips, rec_jsons)):
        bad("导出目录缺少报告 PDF/DOCX/整批归档/复垦 JSON 之一")
    if pdfs and docxs:
        pdf_p = os.path.join(exp_dir, pdfs[0])
        docx_p = os.path.join(exp_dir, docxs[0])
        rep_check.update({
            "pdf_bytes": os.path.getsize(pdf_p), "docx_bytes": os.path.getsize(docx_p),
            "pdf_header": open(pdf_p, "rb").read(5).decode("latin1"),
            "pdf_sha256": _sha(pdf_p), "docx_sha256": _sha(docx_p),
        })
        if not rep_check["pdf_header"].startswith("%PDF"):
            bad("监测报告 PDF 头标识异常")
    out["report_check"] = rep_check

    if zips:
        zp = os.path.join(exp_dir, zips[0])
        arc = {"path": os.path.relpath(zp, ROOT).replace("\\", "/"),
               "entries": [], "mismatches": []}
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
            for n in names:
                arc["entries"].append({"name": n, "bytes": z.getinfo(n).file_size})
            if "manifest.json" not in names:
                bad("整批归档缺少 manifest.json")
            else:
                am = json.loads(z.read("manifest.json").decode("utf-8"))
                meta_a = am.get("meta") if isinstance(am.get("meta"), dict) else {}
                archive_mode = am.get("archive_mode") or meta_a.get("archive_mode")
                proj_a = am.get("project_id") or meta_a.get("project")
                period_a = am.get("period") or meta_a.get("period")
                arc["archive_manifest"] = {
                    "project_id": proj_a, "period": period_a,
                    "archive_mode": archive_mode,
                    "report_id": am.get("report_id") or meta_a.get("report_id"),
                    "file_count": len(am.get("files") or [])}
                if archive_mode != "full_batch":
                    bad(f"整批归档 archive_mode={archive_mode} 非 full_batch")
                if proj_a != pid or period_a != "2025-04":
                    bad(f"整批归档清单项目/期间不符：{proj_a}/{period_a}")
                listed = {str(x.get("path") or x.get("rel") or ""): x
                          for x in (am.get("files") or am.get("items") or []
                                    if isinstance(am.get("files") or am.get("items"), list)
                                    else [])}
                # 逐项核对归档内容 SHA-256（清单条目如带 sha256）
                for n in names:
                    if n == "manifest.json":
                        continue
                    data = z.read(n)
                    item = listed.get(n)
                    if item and item.get("sha256") and hashlib.sha256(data).hexdigest() != item["sha256"]:
                        arc["mismatches"].append({"name": n, "reason": "sha256"})
            if pdfs and any(n.lower().endswith(".pdf") for n in names):
                pdf_bytes = open(os.path.join(exp_dir, pdfs[0]), "rb").read()
                same_pdf = [n for n in names
                            if n.lower().endswith(".pdf") and z.read(n) == pdf_bytes]
                arc["pdf_matches_export"] = bool(same_pdf)
                if not same_pdf:
                    bad("整批归档 PDF 与导出确认版 PDF 不一致")
            else:
                arc["pdf_matches_export"] = False
                bad("整批归档缺少确认版 PDF")
            if docxs and any(n.lower().endswith(".docx") for n in names):
                docx_bytes = open(os.path.join(exp_dir, docxs[0]), "rb").read()
                same_docx = [n for n in names
                             if n.lower().endswith(".docx") and z.read(n) == docx_bytes]
                arc["docx_matches_export"] = bool(same_docx)
                if not same_docx:
                    bad("整批归档 Word 与导出确认版 DOCX 不一致")
            if rec_jsons and any(n.endswith(".json") and "复垦" in n for n in names):
                rec_bytes = open(os.path.join(exp_dir, rec_jsons[0]), "rb").read()
                same_rec = [n for n in names
                            if n.endswith(".json") and "复垦" in n and z.read(n) == rec_bytes]
                arc["reclamation_matches_export"] = bool(same_rec)
            else:
                arc["reclamation_matches_export"] = False
            if rep_check.get("pdf_sha256"):
                arc["pdf_sha256"] = rep_check["pdf_sha256"]
            if rep_check.get("docx_sha256"):
                arc["docx_sha256"] = rep_check["docx_sha256"]
        if arc["mismatches"]:
            bad(f"整批归档清单摘要不符 {len(arc['mismatches'])} 项")
        out["archive_check"] = arc

    # 4) 复垦导出 JSON 项目/分区字段与范围
    if rec_jsons:
        with open(os.path.join(exp_dir, rec_jsons[0]), "r", encoding="utf-8-sig") as f:
            rec = json.load(f)
        out["reclamation_check"] = {
            "project": rec.get("project"), "parcel_id": rec.get("parcel_id"),
            "zone_mapping": rec.get("zone_mapping"),
            "scope_mode": rec.get("scope_mode"),
            "valid": (rec.get("project") == pid and bool(rec.get("parcel_id"))
                      and bool((rec.get("zone_mapping") or {}).get("mapped"))),
        }
        if not out["reclamation_check"]["valid"]:
            bad("复垦导出 JSON 项目/地块/分区映射字段不完整")
        if (rec.get("zone_mapping") or {}).get("mode") != "zone":
            bad("复垦导出范围模式不是按分区")

    out["consistency_checks"] = [
        {"name": c.get("name"), "passed": c.get("passed")}
        for c in (man.get("consistency_checks") or [])]
    out["failed_consistency_checks"] = [
        c.get("name") for c in (man.get("consistency_checks") or [])
        if not c.get("passed")]
    if out["failed_consistency_checks"]:
        bad("样包自身一致性断言存在失败项")
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pack = argv[0] if argv else os.path.join(
        ROOT, "docs", "e2e", "sample_pack_round4_20261216")
    out_path = argv[1] if len(argv) > 1 else os.path.join(
        ROOT, "docs", "e2e", "round4_sample_pack_check.json")
    res = verify(pack)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    summary = {k: res.get(k) for k in ("pack", "ok", "problems", "manifest_files")}
    summary["runs"] = [{ "period": r["period"], "run_id": r["run_id"],
                         "means": {k: v.get("mean_recomputed")
                                   for k, v in r["indices"].items()}}
                       for r in res.get("runs", [])]
    summary["report_check"] = res.get("report_check")
    summary["archive_ok"] = not (res.get("archive_check") or {}).get("mismatches")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
