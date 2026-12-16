# -*- coding: utf-8 -*-
"""第三轮（V2.2 独立复验）整改：生产历史只读排查 + 样包对照审计。

只读打开 data/ 与 docs/e2e 样包，不写入、不清空、不重算任何历史记录；
输出 docs/e2e/round3_prod_audit.json 作为 V01~V07 影响范围证据。

    python tools/audit_round3_20261216.py
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_json(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scan_production(data_dir: str) -> dict:
    out = {"data_dir": data_dir, "read_only": True}
    fr = _read_json(os.path.join(data_dir, "flow_runs.json"))
    runs = []
    if isinstance(fr, dict):
        runs = list((fr.get("runs") or {}).values()) if isinstance(fr.get("runs"), dict) else []
    elif isinstance(fr, list):
        runs = fr
    out["flow_runs_file"] = os.path.isfile(os.path.join(data_dir, "flow_runs.json"))
    out["run_count"] = len(runs)

    # V01：同项目同期多次运行且存在已确认报告
    by_pp = {}
    for r in runs:
        if not isinstance(r, dict):
            continue
        by_pp.setdefault((r.get("project_id"), r.get("period")), []).append(r)
    multi = [{"project": k[0], "period": k[1], "runs": len(v),
              "statuses": [x.get("status") for x in v]} for k, v in by_pp.items()
             if len(v) > 1]
    out["v01_same_period_multi_runs"] = multi

    rep = _read_json(os.path.join(data_dir, "report_versions.json"))
    reports = []
    if isinstance(rep, dict) and isinstance(rep.get("reports"), dict):
        reports = list(rep["reports"].values())
    elif isinstance(rep, list):
        reports = rep
    out["report_file"] = os.path.isfile(os.path.join(data_dir, "report_versions.json"))
    out["report_count"] = len(reports)
    out["confirmed_report_count"] = sum(1 for x in reports if x.get("status") == "confirmed")
    # V04/V05：已确认报告里下载链接是否绑定 run_id、运行号是否存在
    unbond = []
    for x in reports:
        if x.get("status") != "confirmed":
            continue
        for idx, row in ((x.get("payload") or {}).get("indices") or {}).items():
            if isinstance(row, dict) and row.get("download_url"):
                if "run_id=" not in str(row.get("download_url")):
                    unbond.append({"report_id": x.get("report_id"), "index": idx,
                                   "download_url": row.get("download_url")})
    out["v04_confirmed_links_without_run_id"] = unbond

    # V02：运行记录中的替补消耗/候选轨迹
    repl = [{"run_id": r.get("run_id"), "replace_count": int(r.get("replace_count") or 0),
             "policy": r.get("policy")} for r in runs if isinstance(r, dict)
            and int(r.get("replace_count") or 0) > 0]
    out["v02_runs_with_replacements"] = repl

    # V03：场景库波段文件存在性/可读性（只读）
    scenes = _read_json(os.path.join(data_dir, "scenes.json")) or []
    if isinstance(scenes, dict):
        scenes = scenes.get("scenes") or []
    band_bad = []
    for s in scenes:
        if not isinstance(s, dict):
            continue
        bands = s.get("bands") or {}
        missing, unreadable = [], []
        for b, p in bands.items():
            if not p or not os.path.isfile(p) or os.path.getsize(p) <= 0:
                missing.append(b)
                continue
            try:
                import rasterio
                with rasterio.open(p) as ds:
                    if int(ds.width) <= 0 or int(ds.height) <= 0:
                        unreadable.append(b)
            except Exception as e:
                unreadable.append(f"{b}:{type(e).__name__}")
        if missing or unreadable:
            band_bad.append({"scene_id": s.get("scene_id"), "missing": missing,
                             "unreadable": unreadable})
    out["scene_count"] = len(scenes)
    out["v03_scenes_band_problems"] = band_bad

    # 旧指数历史（非流程运行）：out_dirs 是否仍在
    hist = _read_json(os.path.join(data_dir, "history.json")) or []
    miss_out = []
    for h in hist if isinstance(hist, list) else []:
        res = (h.get("result") or {}) if isinstance(h, dict) else {}
        dirs = res.get("out_dirs") if isinstance(res, dict) else None
        if isinstance(dirs, dict):
            for sc, p in dirs.items():
                paths = p if isinstance(p, list) else [p]
                for pp in paths:
                    if pp and not os.path.exists(str(pp)):
                        miss_out.append({"history_id": h.get("id"), "scene": sc, "path": pp})
    out["history_count"] = len(hist) if isinstance(hist, list) else 0
    out["history_missing_out_dirs"] = miss_out[:50]
    out["history_missing_out_dirs_count"] = len(miss_out)

    # 生产目录中的复垦 JSON / 整批归档 / 报告版本文件
    found = {"reclamation_json": [], "batch_zip": [], "archive_zip": []}
    skip = {"downloads", "models", "backups", "_import_tmp", "uploads", "cache"}
    for dp, dns, fns in os.walk(data_dir):
        depth = os.path.relpath(dp, data_dir).count(os.sep)
        if depth == 0:
            dns[:] = [d for d in dns if d not in skip]
        if depth > 4:
            dns[:] = []
            continue
        for fn in fns:
            low = fn.lower()
            if fn.startswith("复垦") and low.endswith(".json"):
                found["reclamation_json"].append(os.path.join(dp, fn))
            elif fn.startswith("整批") and low.endswith(".zip"):
                found["batch_zip"].append(os.path.join(dp, fn))
            elif fn.endswith(".zip") and "archive" in dp.replace("\\", "/"):
                found["archive_zip"].append(os.path.join(dp, fn))
    out["production_files"] = {k: len(v) for k, v in found.items()}
    out["production_files_detail"] = found
    # V06/V07：若存在生产复垦 JSON / 整批归档，只读核对
    v06 = []
    for p in found["reclamation_json"]:
        try:
            with open(p, "r", encoding="utf-8-sig") as f:
                rec = json.load(f)
            v06.append({"path": p, "project": rec.get("project"),
                        "parcel_id": rec.get("parcel_id"),
                        "zone_mapping": rec.get("zone_mapping")})
        except Exception as e:
            v06.append({"path": p, "error": str(e)})
    out["v06_production_reclamation"] = v06
    v07 = []
    for p in found["batch_zip"] + found["archive_zip"]:
        try:
            with zipfile.ZipFile(p) as z:
                names = z.namelist()
            v07.append({"path": p, "has_pdf": any(n.lower().endswith(".pdf") for n in names),
                        "files": len(names)})
        except Exception as e:
            v07.append({"path": p, "error": str(e)})
    out["v07_production_archives"] = v07
    return out


def _scan_pack(pack_dir: str) -> dict:
    out = {"path": pack_dir, "exists": os.path.isdir(pack_dir)}
    if not out["exists"]:
        return out
    man = _read_json(os.path.join(pack_dir, "00_manifest.json")) or {}
    out["ok"] = man.get("ok")
    out["checks_total"] = len(man.get("consistency_checks") or [])
    out["checks_failed"] = [c.get("name") for c in (man.get("consistency_checks") or [])
                            if not c.get("passed")]
    ex = os.path.join(pack_dir, "04_exports")
    recs = sorted(glob.glob(os.path.join(ex, "复垦*.json")))
    if recs:
        rec = _read_json(recs[0]) or {}
        out["reclamation_project"] = rec.get("project")
        out["reclamation_parcel_id"] = rec.get("parcel_id")
        out["reclamation_zone_mapping"] = rec.get("zone_mapping")
    zips = sorted(glob.glob(os.path.join(ex, "整批*.zip")))
    if zips:
        pdfs = sorted(glob.glob(os.path.join(ex, "监测报告*.pdf")))
        with zipfile.ZipFile(zips[0]) as z:
            names = z.namelist()
            zpdfs = [n for n in names if n.lower().endswith(".pdf")]
            if pdfs and zpdfs:
                with open(pdfs[0], "rb") as f:
                    exp_bytes = f.read()
                arc_bytes = z.read(zpdfs[0])
                out["batch_pdf_matches_export"] = _sha256_bytes(exp_bytes) == _sha256_bytes(arc_bytes)
                out["batch_pdf_sha256"] = _sha256_bytes(arc_bytes)
            else:
                out["batch_pdf_matches_export"] = False
            out["batch_has_report_pdf"] = bool(zpdfs)
            out["batch_files"] = len(names)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "data"))
    ap.add_argument("--packs", default=os.path.join(ROOT, "docs", "e2e"))
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "e2e",
                                                  "round3_prod_audit.json"))
    args = ap.parse_args(argv)
    prod = _scan_production(os.path.abspath(args.data))
    packs = []
    for name in ("sample_pack_20261215", "sample_pack_round2_20261216",
                 "sample_pack_round3_20261216"):
        p = os.path.join(os.path.abspath(args.packs), name)
        if os.path.isdir(p):
            packs.append(_scan_pack(p))
    findings = []
    if prod["v01_same_period_multi_runs"]:
        findings.append("V01: 生产存在同项目同期多次运行，需按批准状态核对基期")
    if prod["v04_confirmed_links_without_run_id"]:
        findings.append("V04: 生产已确认报告存在未绑定 run_id 的下载链接")
    if prod["v02_runs_with_replacements"]:
        findings.append("V02: 生产流程运行存在替补消耗记录，需核对候选是否重复")
    if prod["v03_scenes_band_problems"]:
        findings.append("V03: 生产场景库存在波段缺失/不可读")
    if prod["v06_production_reclamation"]:
        findings.append("V06: 生产目录存在复垦 JSON，需核对 project/zone_mapping")
    if prod["v07_production_archives"]:
        findings.append("V07: 生产目录存在整批/归档 zip，需核对是否含确认报告 PDF")
    pending = []
    if not prod["flow_runs_file"]:
        pending.append("生产 data/ 无 flow_runs.json：V01/V02 无流程运行历史可核（非样本推定）")
    if not prod["report_file"]:
        pending.append("生产 data/ 无 report_versions.json：V04/V05 无确认报告记录可核")
    if not prod["production_files"]["batch_zip"] and not prod["production_files"]["archive_zip"]:
        pending.append("生产 data/ 无整批/归档 zip：V07 仅能核对样包，生产尚无归档原件")
    if prod["history_missing_out_dirs_count"]:
        pending.append(f"旧指数历史 {prod['history_missing_out_dirs_count']} 条 out_dirs 路径不存在"
                       "（历史清理/迁移遗留，只读记录，未重算）")
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": "round3_v22_production_readonly_audit",
        "production": prod,
        "sample_packs": packs,
        "findings": findings,
        "pending_verification": pending,
        "note": "仅只读排查；未清空历史、未批量重算；样包结果不得替代生产核查或整体签收",
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({"run_count": prod["run_count"],
                      "report_count": prod["report_count"],
                      "scene_count": prod["scene_count"],
                      "findings": findings, "pending": pending},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
