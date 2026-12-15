"""监测报告两版管理（V2.0 / M09-05）

- create_draft：每次运行生成独立的「待复核」版本（同项目同期限版本号递增），
  记录与上一版的关联（parent_id）及自上一版起的变更摘要；
- confirm：复核通过后生成「确认版」，保留两版关联、时间与变更日志；
  确认版不可再被修改/重复确认（禁止覆盖确认成果），新确认版只把旧确认版标 superseded_by；
- diff_reports：按指数、参数、图斑（含面积）与面积指标逐项对比两版，定位差异；
- 存储 data/report_versions.json（原子落盘）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from datetime import datetime

from . import config

REPORTS_PATH = os.path.join(config.DATA_DIR, "report_versions.json")
_LOCK = threading.RLock()


class ReportError(ValueError):
    """报告版本状态或参数错误。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_id() -> str:
    return "r_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + os.urandom(2).hex()


def _empty() -> dict:
    return {"version": 1, "reports": {}}


def _load_unlocked() -> dict:
    if not os.path.exists(REPORTS_PATH):
        return _empty()
    try:
        with open(REPORTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("reports"), dict):
            return _empty()
        base = _empty()
        base.update(data)
        return base
    except Exception:
        return _empty()


def _save_unlocked(data: dict) -> None:
    os.makedirs(os.path.dirname(REPORTS_PATH) or ".", exist_ok=True)
    tmp = REPORTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REPORTS_PATH)


# ---------------- 差异计算 ----------------
def _num_delta(a, b):
    if (isinstance(a, (int, float)) and isinstance(b, (int, float))
            and not isinstance(a, bool) and not isinstance(b, bool)):
        return round(float(b) - float(a), 6)
    return None


def diff_payload(a: dict | None, b: dict | None) -> dict:
    """对比两份报告载荷：指数值、参数、图斑与面积。"""
    a = a or {}
    b = b or {}
    out = {
        "indices": {"changed": {}, "added": [], "removed": []},
        "params": {"changed": {}, "added": {}, "removed": {}},
        "patches": {"added": [], "removed": [], "changed": [], "area_delta_m2": 0.0},
        "areas": {"changed": {}},
    }
    ai = a.get("indices") or {}
    bi = b.get("indices") or {}
    for k in sorted(set(ai) | set(bi)):
        if k not in ai:
            out["indices"]["added"].append(k)
            continue
        if k not in bi:
            out["indices"]["removed"].append(k)
            continue
        ab = ai[k] if isinstance(ai[k], dict) else {"value": ai[k]}
        bb = bi[k] if isinstance(bi[k], dict) else {"value": bi[k]}
        ch = {}
        for m in sorted(set(ab) | set(bb)):
            va, vb = ab.get(m), bb.get(m)
            if va != vb:
                ch[m] = {"a": va, "b": vb, "delta": _num_delta(va, vb)}
        if ch:
            out["indices"]["changed"][k] = ch

    ap = a.get("params") or {}
    bp = b.get("params") or {}
    for k in sorted(set(ap) | set(bp)):
        if k not in ap:
            out["params"]["added"][k] = bp[k]
        elif k not in bp:
            out["params"]["removed"][k] = ap[k]
        elif ap[k] != bp[k]:
            out["params"]["changed"][k] = {"a": ap[k], "b": bp[k]}

    def _pmap(lst):
        return {p.get("patch_id"): p for p in (lst or []) if isinstance(p, dict)}

    apm, bpm = _pmap(a.get("patches")), _pmap(b.get("patches"))
    for pid in sorted(set(bpm) - set(apm)):
        p = bpm[pid]
        out["patches"]["added"].append(
            {"patch_id": pid, "rule": p.get("rule"), "area_m2": p.get("area_m2")})
    for pid in sorted(set(apm) - set(bpm)):
        p = apm[pid]
        out["patches"]["removed"].append(
            {"patch_id": pid, "rule": p.get("rule"), "area_m2": p.get("area_m2")})
    for pid in sorted(set(apm) & set(bpm)):
        pa, pb = apm[pid], bpm[pid]
        keys = ("area_m2", "rule", "review_status", "status")
        ch = {k: {"a": pa.get(k), "b": pb.get(k)} for k in keys
              if pa.get(k) != pb.get(k)}
        if ch:
            out["patches"]["changed"].append({"patch_id": pid, "fields": ch})
    try:
        sa = sum(float(p.get("area_m2") or 0) for p in apm.values())
        sb = sum(float(p.get("area_m2") or 0) for p in bpm.values())
        out["patches"]["area_delta_m2"] = round(sb - sa, 3)
    except Exception:
        out["patches"]["area_delta_m2"] = 0.0

    aa = a.get("areas") or {}
    ba = b.get("areas") or {}
    for k in sorted(set(aa) | set(ba)):
        if aa.get(k) != ba.get(k):
            out["areas"]["changed"][k] = {
                "a": aa.get(k), "b": ba.get(k), "delta": _num_delta(aa.get(k), ba.get(k))}
    return out


def diff_summary(diff: dict) -> str:
    """差异摘要（一句话，供变更日志与界面展示）。"""
    parts = []
    ic = diff.get("indices", {})
    if ic.get("changed"):
        parts.append("指数变化 " + "、".join(sorted(ic["changed"])))
    if ic.get("added") or ic.get("removed"):
        parts.append("指数增减：+" + ",".join(ic["added"] or []) +
                     " -" + ",".join(ic["removed"] or []))
    pc = diff.get("params", {})
    if pc.get("changed") or pc.get("added") or pc.get("removed"):
        parts.append("参数变化 " + str(len(pc.get("changed") or {})) +
                     " 项")
    pt = diff.get("patches", {})
    if pt.get("added") or pt.get("removed") or pt.get("changed"):
        parts.append(f"图斑 +{len(pt.get('added') or [])} / "
                     f"-{len(pt.get('removed') or [])} / "
                     f"~{len(pt.get('changed') or [])}，"
                     f"面积差 {pt.get('area_delta_m2', 0):+.1f} m²")
    if diff.get("areas", {}).get("changed"):
        parts.append("面积指标变化 " + "、".join(sorted(diff["areas"]["changed"])))
    return "；".join(parts) if parts else "无变化"


# ---------------- 业务 ----------------
def _decorate(rec: dict) -> dict:
    out = copy.deepcopy(rec)
    out["is_confirmed"] = rec.get("status") == "confirmed"
    return out


def get_report(report_id: str) -> dict:
    with _LOCK:
        store = _load_unlocked()
    rec = store["reports"].get(str(report_id))
    if not rec:
        raise ReportError(f"报告不存在：{report_id}")
    return _decorate(rec)


def list_reports(project_id: str | None = None, period: str | None = None,
                 status: str | None = None) -> list:
    with _LOCK:
        store = _load_unlocked()
    rows = [copy.deepcopy(r) for r in store["reports"].values()]
    if project_id:
        rows = [r for r in rows if r.get("project_id") == project_id]
    if period:
        rows = [r for r in rows if r.get("period") == period]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    rows.sort(key=lambda r: (r.get("period") or "", r.get("version") or 0))
    return [_decorate(r) for r in rows]


def create_draft(project_id: str, period: str, payload: dict, *,
                 run_id: str | None = None, template: dict | None = None,
                 note: str = "") -> dict:
    """生成新的待复核版本（独立 report_id 与递增 version，永不覆盖已有版本）。"""
    if not str(project_id or "").strip():
        raise ReportError("project_id 不能为空")
    if not str(period or "").strip():
        raise ReportError("period 不能为空")
    if not isinstance(payload, dict):
        raise ReportError("payload 必须是对象")
    with _LOCK:
        store = _load_unlocked()
        same = [r for r in store["reports"].values()
                if r.get("project_id") == project_id and r.get("period") == period]
        same.sort(key=lambda r: int(r.get("version") or 0))
        latest_confirmed = next((r for r in reversed(same)
                                 if r.get("status") == "confirmed"), None)
        parent = latest_confirmed or (same[-1] if same else None)
        version = (max((int(r.get("version") or 0) for r in same), default=0)) + 1
        rid = _new_id()
        diff = diff_payload(parent.get("payload") if parent else None, payload)
        rec = {
            "report_id": rid,
            "project_id": project_id,
            "period": str(period),
            "version": version,
            "status": "draft",
            "title": f"{project_id} · {period} 监测报告（待复核 v{version}）",
            "created_at": _now(),
            "confirmed_at": None,
            "confirmed_by": None,
            "created_by_run": run_id,
            "template": copy.deepcopy(template),
            "parent_id": parent.get("report_id") if parent else None,
            "parent_version": parent.get("version") if parent else None,
            "supersedes": None,
            "superseded_by": None,
            "payload": copy.deepcopy(payload),
            "change_log": [{
                "event": "created", "at": _now(), "by": "auto",
                "note": note or ("待复核版生成" if not parent else "重新运行生成新版本"),
                "parent_id": parent.get("report_id") if parent else None,
                "diff": diff,
                "summary": diff_summary(diff),
            }],
        }
        store["reports"][rid] = rec
        _save_unlocked(store)
    return _decorate(rec)


def confirm(report_id: str, *, reviewer: str = "", note: str = "") -> dict:
    """复核确认：draft -> confirmed。确认版不可再次确认/修改（禁止覆盖确认成果）。"""
    with _LOCK:
        store = _load_unlocked()
        rec = store["reports"].get(str(report_id))
        if not rec:
            raise ReportError(f"报告不存在：{report_id}")
        if rec.get("status") == "confirmed":
            raise ReportError("报告已确认，不可重复确认或修改（禁止覆盖确认成果）")
        if rec.get("status") != "draft":
            raise ReportError(f"报告状态非法：{rec.get('status')}")
        same = [r for r in store["reports"].values()
                if r.get("project_id") == rec.get("project_id")
                and r.get("period") == rec.get("period")
                and r.get("report_id") != report_id]
        prev = next((r for r in sorted(same, key=lambda x: int(x.get("version") or 0),
                                       reverse=True)
                     if r.get("status") == "confirmed"), None)
        diff = diff_payload(prev.get("payload") if prev else None, rec.get("payload"))
        now = _now()
        rec["status"] = "confirmed"
        rec["confirmed_at"] = now
        rec["confirmed_by"] = reviewer or ""
        rec["title"] = f"{rec.get('project_id')} · {rec.get('period')} 监测报告（确认版 v{rec.get('version')}）"
        if prev:
            rec["supersedes"] = prev["report_id"]
            rec["change_log"].append({
                "event": "confirmed", "at": now, "by": reviewer or "",
                "note": note or "复核确认",
                "diff": diff, "summary": diff_summary(diff),
                "supersedes": prev["report_id"],
            })
            if not prev.get("superseded_by"):
                prev["superseded_by"] = report_id
                prev["change_log"].append({
                    "event": "superseded", "at": now, "by": reviewer or "",
                    "note": f"被确认版 v{rec.get('version')} 取代（原记录保留）",
                    "superseded_by": report_id,
                })
        else:
            rec["change_log"].append({
                "event": "confirmed", "at": now, "by": reviewer or "",
                "note": note or "复核确认（首版）", "diff": diff,
                "summary": diff_summary(diff),
            })
        _save_unlocked(store)
    return _decorate(rec)


def diff_reports(a_id: str, b_id: str) -> dict:
    """对比两版报告：图斑、指数、参数与面积差异。"""
    a = get_report(a_id)
    b = get_report(b_id)
    d = diff_payload(a.get("payload"), b.get("payload"))
    d["a"] = {"report_id": a["report_id"], "version": a.get("version"),
              "status": a.get("status"), "period": a.get("period")}
    d["b"] = {"report_id": b["report_id"], "version": b.get("version"),
              "status": b.get("status"), "period": b.get("period")}
    d["same_period"] = (a.get("project_id") == b.get("project_id")
                        and a.get("period") == b.get("period"))
    d["summary"] = diff_summary(d)
    return d


def latest_confirmed(project_id: str, period: str) -> dict | None:
    rows = [r for r in list_reports(project_id=project_id, period=period,
                                    status="confirmed")]
    if not rows:
        return None
    rows.sort(key=lambda r: int(r.get("version") or 0))
    return rows[-1]


def attach_artifacts(report_id: str, files: dict) -> dict:
    """把由报告版本导出的实际文件（docx/pdf/png/zip）登记到报告记录。"""
    with _LOCK:
        store = _load_unlocked()
        rec = store["reports"].get(str(report_id))
        if not rec:
            raise ReportError(f"报告不存在：{report_id}")
        arts = dict(rec.get("artifacts") or {})
        arts.update({k: v for k, v in (files or {}).items() if v})
        rec["artifacts"] = arts
        rec["updated_at"] = _now()
        _save_unlocked(store)
    return _decorate(rec)
