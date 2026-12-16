"""第七轮 R5-02：下载依赖与指数注册表/矿山模板一致性审计（前后对照）。

基线（06cc4c1）jobs.INDEX_BANDS 仅 8 项；本脚本以静态快照复算基线计划，
并与当前工作树修复后的 build_asset_plan 对照，输出 docs/e2e/round7_dependency_audit.json。
只读，不改业务数据。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import templates  # noqa: E402
from backend.downloader import jobs  # noqa: E402
from backend.indices import registry  # noqa: E402

# 06cc4c1 基线映射快照（仅用于前后对照，不参与运行逻辑）
BASELINE_INDEX_BANDS = {
    "ndvi": ("red", "nir"),
    "fvc": ("red", "nir"),
    "ndmi": ("nir", "swir1"),
    "ndre": ("nir", "re"),
    "ndwi": ("green", "nir"),
    "rsei": ("red", "nir", "green", "swir1"),
    "evi": ("red", "nir", "blue"),
    "lst": ("st",),
}


def baseline_required(indices, quality_kind="scl"):
    out = []
    for i in indices or []:
        for b in BASELINE_INDEX_BANDS.get(str(i).lower(), ()):
            if b not in out:
                out.append(b)
    if quality_kind not in out:
        out.append(quality_kind)
    return out


def main():
    idx_rows = []
    baseline_map = {k: list(v) for k, v in BASELINE_INDEX_BANDS.items()}
    for name in registry.ORDER:
        needs = list(registry.needs_for(name))
        base = baseline_map.get(name.lower())
        fixed = list(jobs._bands_for_index(name))
        idx_rows.append({
            "index": name,
            "registry_needs": needs,
            "baseline_jobs": base,
            "baseline_missing_bands": (sorted(set(needs) - set(base)) if base is not None
                                       else sorted(needs)),
            "baseline_registered": base is not None,
            "fixed_jobs": fixed,
            "fixed_matches_registry": fixed == needs,
        })
    alias_rows = []
    for alias in ("NDWI_McFeeters", "NDWI_NIR", "AWEIsh", "MSAVI", "TCW"):
        alias_rows.append({"alias": alias, "search_entry": registry.search_entry(alias),
                           "fixed_bands": list(jobs._bands_for_index(alias))})

    tpl_rows = []
    for tid in templates.BUILTIN_ORDER:
        spec = templates.BUILTIN_SPECS[tid]
        req = list(spec.get("required_indices") or [])
        opt = list(spec.get("optional_indices") or [])
        all_idx = req + [x for x in opt if x not in req]
        for source, q, v in (("sentinel", "scl", "L2A"), ("landsat", "qa", "L2SP")):
            prod = {"source": source, "product_id": tid, "bounds": [0, 0, 1, 1]}
            base_bands = baseline_required(req, q) if source == "sentinel" else baseline_required(req, "qa")
            fixed_plan = jobs.build_asset_plan(req, prod, cached={}, version=v,
                                               quality_kind=q, dest_root=ROOT)
            exp = set()
            for i in req:
                exp |= set(registry.needs_for(i))
            if source == "sentinel":
                exp.add("scl")
            else:
                exp.discard("scl")
                exp.add("qa")
            miss_bands = sorted(exp - set(base_bands))
            tpl_rows.append({
                "template": tid,
                "source": source,
                "required_indices": req,
                "optional_indices": opt,
                "baseline_necessary": base_bands,
                "baseline_missing_bands": miss_bands,
                "fixed_necessary": fixed_plan["necessary"],
                "fixed_matches_registry_union": set(fixed_plan["necessary"]) == exp,
                "all_indices_have_dependency": all(jobs._bands_for_index(i) for i in all_idx),
                "missing_dependency_indices": [i for i in all_idx
                                               if not jobs._bands_for_index(i)],
            })

    bsi_rows = []
    for source, q, v in (("sentinel", "scl", "L2A"), ("landsat", "qa", "L2SP")):
        prod = {"source": source, "product_id": "demo", "bounds": [0, 0, 1, 1]}
        for combo in (["BSI"], ["NDVI", "FVC", "BSI"]):
            base = baseline_required(combo, q if source == "sentinel" else "qa")
            fixed = jobs.build_asset_plan(combo, prod, cached={}, version=v,
                                          quality_kind=q, dest_root=ROOT)
            bsi_rows.append({
                "source": source, "indices": combo,
                "baseline_necessary": base,
                "fixed_necessary": fixed["necessary"],
                "fixed_need_download": fixed["need_download"],
                "baseline_missing_bsi_bands": sorted({"blue", "swir1"} - set(base)),
            })

    out = {
        "schema": "rs-system-round7-dependency-audit-v1",
        "baseline_commit": "06cc4c1",
        "baseline_index_bands": baseline_map,
        "fixed_index_bands": {k: list(v) for k, v in jobs.INDEX_BANDS.items()},
        "registry_indices": idx_rows,
        "aliases": alias_rows,
        "templates": tpl_rows,
        "bsi_plans": bsi_rows,
        "summary": {
            "registry_total": len(idx_rows),
            "baseline_registered": sum(1 for r in idx_rows if r["baseline_registered"]),
            "baseline_missing_or_wrong": sum(1 for r in idx_rows if r["baseline_missing_bands"]),
            "fixed_all_match_registry": all(r["fixed_matches_registry"] for r in idx_rows),
            "templates_with_baseline_missing_bands": sorted(
                {r["template"] for r in tpl_rows if r["baseline_missing_bands"]}),
            "templates_fixed_all_consistent": all(
                r["fixed_matches_registry_union"] and r["all_indices_have_dependency"]
                for r in tpl_rows),
        },
    }
    path = os.path.join(ROOT, "docs", "e2e", "round7_dependency_audit.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out["summary"], ensure_ascii=False))
    print("written", path)


if __name__ == "__main__":
    main()
