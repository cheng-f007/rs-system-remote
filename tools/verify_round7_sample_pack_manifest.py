# -*- coding: utf-8 -*-
"""第七轮：历史样包清单复核（只读，不修改任何样包）。

对 docs/e2e 下全部历史样包（sample_pack_20261215、sample_pack_round2..round6）
逐个核对 00_manifest.json 中登记文件的字节数/SHA-256，确认历史样包在第七轮
整改期间保持原样未被覆盖；同时记录缺日期图斑只读追溯证据的引用关系。

输出：docs/e2e/round7_sample_pack_manifest.json

用法：python tools/verify_round7_sample_pack_manifest.py [out_json]
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def audit_pack(pack_dir):
    mpath = os.path.join(pack_dir, "00_manifest.json")
    with open(mpath, "r", encoding="utf-8-sig") as f:
        man = json.load(f)
    files = man.get("files") or []
    mismatches = []
    missing = []
    total_bytes = 0
    for ent in files:
        rel = ent.get("path")
        if not rel:
            continue
        fp = os.path.join(pack_dir, *rel.replace("\\", "/").split("/"))
        if not os.path.exists(fp):
            missing.append(rel)
            continue
        size = os.path.getsize(fp)
        total_bytes += size
        if ent.get("bytes") is not None and int(ent["bytes"]) != size:
            mismatches.append({"path": rel, "kind": "bytes", "expected": ent.get("bytes"), "actual": size})
        if ent.get("sha256"):
            got = _sha256_file(fp)
            if got.lower() != str(ent["sha256"]).lower():
                mismatches.append({"path": rel, "kind": "sha256", "expected": ent.get("sha256"), "actual": got})
    # 清单之外的实际文件（记录，不视为不一致）
    listed = {str(e.get("path", "")).replace("\\", "/") for e in files}
    actual = []
    for dirpath, _dirs, names in os.walk(pack_dir):
        for n in names:
            rel = os.path.relpath(os.path.join(dirpath, n), pack_dir).replace("\\", "/")
            actual.append(rel)
    extra = sorted(r for r in actual if r not in listed and r != "00_manifest.json")
    return {
        "pack": os.path.relpath(pack_dir, ROOT).replace("\\", "/"),
        "manifest_generated_at": man.get("generated_at"),
        "manifest_ok_flag": man.get("ok"),
        "manifest_sha256": _sha256_file(mpath),
        "manifest_bytes": os.path.getsize(mpath),
        "manifest_files": len(files),
        "actual_file_count": len(actual),
        "actual_total_bytes": total_bytes,
        "missing": missing,
        "mismatches": mismatches,
        "unlisted_files": extra[:50],
        "unlisted_count": len(extra),
        "unchanged": (not missing and not mismatches),
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out_path = argv[0] if argv else os.path.join(ROOT, "docs", "e2e", "round7_sample_pack_manifest.json")
    packs = sorted(glob.glob(os.path.join(ROOT, "docs", "e2e", "sample_pack_*")))
    packs = [p for p in packs if os.path.isdir(p)]
    entries = [audit_pack(p) for p in packs]
    trace_path = os.path.join(ROOT, "docs", "e2e", "round7_old_patch_trace.json")
    trace = {}
    if os.path.exists(trace_path):
        with open(trace_path, "r", encoding="utf-8") as f:
            t = json.load(f)
        trace = {
            "schema": t.get("schema"),
            "total_scanned_samples": t.get("total_scanned_samples"),
            "missing_date_count": len(t.get("missing_date_patches") or []),
            "missing_date_patches": [
                {k: p.get(k) for k in ("file", "sha256", "patch_id", "rule", "area_m2", "centroid_lon", "centroid_lat", "date")}
                for p in (t.get("missing_date_patches") or [])
            ],
            "later_round2_reference_count": len(t.get("later_round2_reference") or []),
            "note": "旧样包两处缺日期图斑仅只读追溯，详见 round7_old_patch_trace.json；历史样包未修改，人工核对待验收人确认。",
        }
    out = {
        "schema": "rs-system-round7-sample-pack-manifest-v1",
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "purpose": "第七轮：历史样包（6 个）清单与完整性复核（只读），证明整改未覆盖历史样包；unlisted_files 为样包自带的 00_README.md、05_verification/open_check.json 与 _state 状态文件，不在清单登记范围内",
        "pack_count": len(entries),
        "all_unchanged": all(e["unchanged"] for e in entries),
        "packs": entries,
        "old_patch_date_trace": trace,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    summary = {
        "pack_count": len(entries),
        "all_unchanged": out["all_unchanged"],
        "packs": [{k: e[k] for k in ("pack", "manifest_files", "actual_file_count", "unchanged", "unlisted_count")} for e in entries],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if out["all_unchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
