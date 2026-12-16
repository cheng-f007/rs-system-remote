# -*- coding: utf-8 -*-
"""二轮核验受影响运行编号筛查（只读，绝不修改/清空历史）。

扫描生产 data/ 与既有样包 _state/ 的运行记录、边界、图斑复核与缓存：
- 基期晚于目标期（N01）；
- 未来边界被套用（N02）；
- 摘要/校验异常（N03）；
- 图斑缺日期或跨期继承确认（N05）。

每条命中给出运行编号与证据；无可信摘要的运行登记为“待核验”，不做批量重算。
输出 JSON 到 --out（默认 docs/e2e/round2_affected_audit.json）。
"""
import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _iter_run_sources():
    paths = [os.path.join(ROOT, "data", "flow_runs.json")]
    paths += sorted(glob.glob(os.path.join(
        ROOT, "docs", "e2e", "sample_pack_*", "_state", "flow_runs.json")))
    for p in paths:
        if os.path.isfile(p):
            yield p, _load(p) or {}


def _period_end(period, cycle="monthly"):
    try:
        from backend import flow_config as fc
        return str(fc.period_window(period, cycle)["end"])[:10]
    except Exception:
        return str(period or "")


def audit():
    report = {"generated_by": "tools/audit_round2_20261216.py",
              "sources": [], "findings": [], "pending_verification": [],
              "note": "只读筛查；命中项是疑似受影响运行，需人工复核后按批准流程重算，禁止批量清空/重算。"}

    def add(cat, run_id, source, detail, credible=True):
        rec = {"category": cat, "run_id": run_id, "source": source, "detail": detail}
        (report["findings"] if credible else report["pending_verification"]).append(rec)

    # 全部运行号清单（跨源去重展示）
    all_runs = []
    for source, data in _iter_run_sources():
        report["sources"].append(source)
        runs = data.get("runs", {}) if isinstance(data, dict) else {}
        rows = list(runs.values()) if isinstance(runs, dict) else []
        for r in rows:
            rid = r.get("run_id")
            period = r.get("period")
            cycle = r.get("cycle") or "monthly"
            r_end = _period_end(period, cycle)
            all_runs.append((rid, source))
            # N01：记录里声明的 previous_run_id 若晚于本期
            prev_id = r.get("previous_run_id")
            prev = runs.get(prev_id) if prev_id else None
            if prev:
                p_end = _period_end(prev.get("period"), prev.get("cycle") or "monthly")
                if p_end >= r_end:
                    add("基期晚于目标期", rid, source,
                        {"target": period, "target_end": r_end,
                         "baseline": prev.get("period"), "baseline_end": p_end,
                         "baseline_run_id": prev_id})
            # N02：配置里使用了未来生效边界
            cfg = r.get("config") or {}
            clip = cfg.get("clip") or {}
            eff = str(clip.get("effective_date") or "")[:10]
            if eff and eff > r_end and not clip.get("retrospective"):
                add("未来边界被套用", rid, source,
                    {"period": period, "period_end": r_end, "effective_date": eff})
            if clip.get("retrospective"):
                add("边界回溯口径（须报告单列）", rid, source,
                    {"period": period, "note": clip.get("calculation_note")})
            # N03：成果摘要缺失/校验字段异常 → 待核验
            proc = None
            for st in r.get("steps") or []:
                if st.get("step") == "process" and st.get("status") == "success":
                    proc = st.get("outputs") or {}
            results = (proc or {}).get("results") or []
            bad = [x for x in results
                   if not x.get("manifest_digest") or not x.get("version_dir")]
            if bad:
                add("成果摘要异常", rid, source,
                    {"period": period, "bad_results": len(bad),
                     "indices": [x.get("index") for x in bad[:5]]})
            # 无可信摘要：整条运行缺 process 成功成果
            if r.get("status") in ("success", "partial") and not any(
                    x.get("tif") for x in results):
                add("无可信摘要，待核验", rid, source,
                    {"period": period, "status": r.get("status")}, credible=False)

    # N05：扫描图斑 JSON —— 缺日期 / 空日期 / 复核确认无事件要素
    for p in glob.glob(os.path.join(ROOT, "docs", "e2e", "sample_pack_*", "03_results",
                                    "mining", "flow", "*", "patches", "patches_*.json")):
        d = _load(p) or {}
        src = os.path.relpath(p, ROOT)
        rid = os.path.basename(os.path.dirname(os.path.dirname(p)))
        for x in d.get("patches") or []:
            if not x.get("date"):
                add("图斑缺日期（须人工核对归属）", rid, src,
                    {"patch_id": x.get("patch_id"),
                     "tracking_id": x.get("tracking_id"),
                     "review_status": x.get("review_status"),
                     "period_file": os.path.basename(p)}, credible=False)
            if x.get("review_status") in ("confirmed", "rejected", "field_check") and \
                    not (x.get("before_period") and x.get("after_period")):
                add("跨期继承确认（缺事件要素）", rid, src,
                    {"patch_id": x.get("patch_id"),
                     "review_status": x.get("review_status")})

    report["run_count"] = len(set(rid for rid, _ in all_runs))
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        ROOT, "docs", "e2e", "round2_affected_audit.json"))
    args = ap.parse_args()
    rep = audit()
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print(json.dumps({
        "run_count": rep["run_count"],
        "sources": rep["sources"],
        "findings": len(rep["findings"]),
        "pending_verification": len(rep["pending_verification"]),
        "out": os.path.relpath(args.out, ROOT),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
