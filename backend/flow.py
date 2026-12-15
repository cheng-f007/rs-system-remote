"""自动化监测流程引擎（V2.0 / M09-02、M09-03、M09-04）

把「检索 -> 优选 -> 下载 -> 质量复核 -> 预处理/裁剪/指数 -> 分区统计 -> 图斑 -> 待复核报告」
串成带步骤状态的运行记录：

- 执行标识（execution_id）= 项目 + 周期 + 期次 + 边界版本 + 模板版本/指纹 + 产品版本 + 参数；
  同一标识已有成功运行则跳过（幂等），主动重算生成新运行编号并关联前一批次；
- 每步记录 输入/输出/耗时/状态/失败原因/重试次数/继续条件；支持断点恢复（已成功步骤不重跑）、
  失败步骤重试、取消（未执行步骤置 cancelled）、跳过重复产品（已缓存直接复用）；
- 候选替换 / 最大时间扩展 / 缺测处置（发布缺测说明，不生成虚假值）/ 并发与磁盘预算
  （预算不足暂停新写入，保留现有成果）；
- 执行器（adapters）可注入：默认实现复用 scheduler._search 与 run_indices 主链路，
  可选步骤（质量复核/统计/图斑/报告）按配置与可用性执行或显式跳过（跳过不计成功）。
"""
from __future__ import annotations

import csv
import copy
import hashlib
import json
import os
import shutil
import threading
import time
from datetime import datetime

from . import config

FLOW_RUNS_PATH = os.path.join(config.DATA_DIR, "flow_runs.json")
_LOCK = threading.RLock()

STEPS = [
    ("search", "检索"),
    ("select", "优选"),
    ("download", "下载"),
    ("quality", "质量复核"),
    ("process", "预处理与指数"),
    ("stats", "分区统计"),
    ("patches", "图斑提取"),
    ("report", "待复核报告"),
]
STEP_TITLES = dict(STEPS)

RUN_STATUS_LABEL = {
    "pending": "待执行", "running": "执行中", "paused": "预算暂停",
    "success": "全部成功", "partial": "部分完成（含跳过）", "failed": "执行失败",
    "cancelled": "已取消", "missing": "缺测", "skipped_duplicate": "重复跳过",
}

STEP_STATUSES = ("pending", "running", "success", "failed", "skipped",
                 "cancelled", "missing")


class FlowError(ValueError):
    """流程运行记录参数或状态错误。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_run_id() -> str:
    return "run_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + os.urandom(2).hex()


# ---------------- 存储 ----------------
def _empty() -> dict:
    return {"version": 1, "runs": {}}


def _load_unlocked() -> dict:
    if not os.path.exists(FLOW_RUNS_PATH):
        return _empty()
    try:
        with open(FLOW_RUNS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("runs"), dict):
            return _empty()
        base = _empty()
        base.update(data)
        return base
    except Exception:
        return _empty()


def _save_unlocked(data: dict) -> None:
    os.makedirs(os.path.dirname(FLOW_RUNS_PATH) or ".", exist_ok=True)
    tmp = FLOW_RUNS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FLOW_RUNS_PATH)


def _write_run(run: dict) -> None:
    """写回运行记录；若期间被 cancel_run 改过，保留取消标志与已标 cancelled 的步骤。"""
    with _LOCK:
        store = _load_unlocked()
        old = store["runs"].get(run["run_id"])
        if old:
            if old.get("cancel_requested"):
                run["cancel_requested"] = True
            old_steps = {s["step"]: s for s in old.get("steps") or []}
            for st in run.get("steps") or []:
                os_ = old_steps.get(st["step"])
                if os_ and os_.get("status") == "cancelled" and st.get("status") == "pending":
                    st["status"] = "cancelled"
                    st["finished_at"] = os_.get("finished_at") or _now()
                    st["note"] = os_.get("note") or "运行已取消"
        store["runs"][run["run_id"]] = run
        _save_unlocked(store)


# ---------------- 执行标识 ----------------
def make_execution_id(project_id: str, period: str, *, cycle: str = "monthly",
                      boundary_version=None, template: dict | None = None,
                      product_ids=None, params: dict | None = None) -> str:
    """同一项目+周期+期次+边界版本+模板版本/指纹+输入产品版本+参数 -> 执行标识。"""
    tpl = template or {}
    raw = json.dumps({
        "project_id": project_id,
        "cycle": cycle,
        "period": period,
        "boundary_version": boundary_version,
        "template_id": tpl.get("id"),
        "template_version": tpl.get("version"),
        "spec_hash": tpl.get("spec_hash"),
        "product_ids": sorted(str(x) for x in (product_ids or [])),
        "params": params or {},
    }, ensure_ascii=False, sort_keys=True, default=str)
    return "ex_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _find_success_by_exec(execution_id: str, exclude: str | None = None) -> dict | None:
    with _LOCK:
        store = _load_unlocked()
    cands = [r for r in store["runs"].values()
             if r.get("execution_id") == execution_id
             and r.get("status") == "success" and r["run_id"] != exclude]
    if not cands:
        return None
    cands.sort(key=lambda r: (int(r.get("seq") or 0), r.get("finished_at") or "",
                              r["run_id"]))
    return cands[-1]


def _find_latest_by_exec(execution_id: str) -> dict | None:
    with _LOCK:
        store = _load_unlocked()
    cands = [r for r in store["runs"].values()
             if r.get("execution_id") == execution_id
             and r.get("status") != "skipped_duplicate"]
    if not cands:
        return None
    cands.sort(key=lambda r: (int(r.get("seq") or 0), r.get("created_at") or "",
                              r["run_id"]))
    return cands[-1]


# ---------------- 创建 / 查询 ----------------
def _new_steps() -> list:
    return [{
        "step": name, "title": STEP_TITLES[name],
        "status": "pending",
        "inputs": None, "outputs": None,
        "started_at": None, "finished_at": None, "duration_s": None,
        "attempts": 0, "error": "", "note": "",
        "continue_if": "上一步成功且本步无错误；失败/取消则停在此步等待恢复",
    } for name, _ in STEPS]


DEFAULT_POLICY = {
    "candidate_replace": True,       # 候选不合格/下载失败时替换下一候选
    "max_replace": 3,
    "max_expand_days": 0,            # 最大时间扩展天数（0 = 不扩展）
    "on_missing": "publish_missing",  # 缺测处置：发布缺测说明，不生成虚假值
    "max_concurrent": 0,             # 0 = 不限制
    "min_free_bytes": 0,             # 磁盘最低剩余字节；不足暂停新写入
}


def create_run(project_id: str, period: str, template: dict | None = None, *,
               cycle: str = "monthly", boundary_version=None,
               product_ids=None, params: dict | None = None,
               trigger: str = "schedule", config: dict | None = None,
               policy: dict | None = None, force: bool = False,
               parent_run_id: str | None = None,
               run_id: str | None = None) -> dict:
    """建立运行记录。同一执行标识已有成功运行时直接标记 skipped_duplicate（幂等）。

    force=True：主动重算，生成新运行编号并关联前一批次（previous_run_id / parent_run_id）。
    """
    if not str(project_id or "").strip():
        raise FlowError("project_id 不能为空")
    if not str(period or "").strip():
        raise FlowError("period 不能为空")
    tpl = copy.deepcopy(template) if isinstance(template, dict) else {}
    pol = dict(DEFAULT_POLICY, **(policy or {}))
    cfg = copy.deepcopy(config or {})
    ex_id = make_execution_id(project_id, period, cycle=cycle,
                              boundary_version=boundary_version, template=tpl,
                              product_ids=product_ids, params=params)
    rid = run_id or _new_run_id()
    now = _now()
    rec = {
        "run_id": rid,
        "execution_id": ex_id,
        "project_id": project_id,
        "period": str(period),
        "cycle": cycle,
        "boundary_version": boundary_version,
        "template": tpl,
        "trigger": trigger,
        "force": bool(force),
        "parent_run_id": parent_run_id,
        "previous_run_id": None,
        "params": copy.deepcopy(params or {}),
        "product_ids": list(product_ids or []),
        "config": cfg,
        "policy": pol,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "finished_at": None,
        "cancel_requested": False,
        "missing": None,
        "budget": None,
        "notes": "",
        "duplicate_of": None,
        "retries": [],
        "steps": _new_steps(),
    }
    with _LOCK:
        store = _load_unlocked()
        seq = int(store.get("seq") or 0) + 1
        store["seq"] = seq
        rec["seq"] = seq
        if not force:
            prev = _find_success_by_exec(ex_id, exclude=rid)
            if prev:
                rec["status"] = "skipped_duplicate"
                rec["duplicate_of"] = prev["run_id"]
                rec["notes"] = f"同一执行标识已有成功运行 {prev['run_id']}，跳过重复执行"
                for st in rec["steps"]:
                    st["status"] = "skipped"
                    st["note"] = "重复执行标识，整条运行跳过"
        else:
            prev = _find_latest_by_exec(ex_id)
            if prev:
                rec["previous_run_id"] = prev["run_id"]
                rec["parent_run_id"] = rec["parent_run_id"] or prev["run_id"]
        store["runs"][rid] = rec
        _save_unlocked(store)
    return _view(rec)


def get_run(run_id: str) -> dict:
    with _LOCK:
        store = _load_unlocked()
    r = store["runs"].get(str(run_id))
    if not r:
        raise FlowError(f"运行记录不存在：{run_id}")
    return r


def step_summary(run: dict) -> dict:
    steps = run.get("steps") or []
    sts = [s.get("status") for s in steps]
    out = {k: sts.count(k) for k in STEP_STATUSES}
    out["total"] = len(steps)
    out["missing"] = bool(run.get("missing"))
    out["duration_s"] = round(sum(float(s.get("duration_s") or 0) for s in steps), 3)
    return out


def _view(run: dict) -> dict:
    out = copy.deepcopy(run)
    out["status_label"] = RUN_STATUS_LABEL.get(run.get("status"), run.get("status"))
    out["summary"] = step_summary(run)
    return out


def get_run_view(run_id: str) -> dict:
    """带 status_label / summary 的运行记录视图。"""
    return _view(get_run(run_id))


def list_runs(project_id: str | None = None, status: str | None = None,
              period: str | None = None) -> list:
    with _LOCK:
        store = _load_unlocked()
    rows = list(store["runs"].values())
    if project_id:
        rows = [r for r in rows if r.get("project_id") == project_id]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    if period:
        rows = [r for r in rows if r.get("period") == period]
    rows.sort(key=lambda r: (int(r.get("seq") or 0), r.get("created_at") or "",
                             r["run_id"]), reverse=True)
    return [_view(r) for r in rows]


# ---------------- 默认执行器 ----------------
def _adapter_budget(ctx: dict) -> dict:
    run = ctx["run"]
    pol = run.get("policy") or {}
    # 磁盘预算：不足则暂停新写入、保留现有成果
    min_free = int(pol.get("min_free_bytes") or 0)
    if min_free > 0:
        try:
            free = shutil.disk_usage(os.path.abspath(config.RESULTS_DIR)).free
        except Exception:
            free = None
        if free is not None and free < min_free:
            return {"ok": False, "reason": (
                f"磁盘剩余 {free / 1e9:.2f} GB 低于预算 {min_free / 1e9:.2f} GB，"
                "暂停新写入并保留现有成果")}
    # 并发预算：运行中数量达上限则排队等待
    max_conc = int(pol.get("max_concurrent") or 0)
    if max_conc > 0:
        running = [r for r in list_runs()
                   if r.get("status") == "running" and r["run_id"] != run["run_id"]]
        if len(running) >= max_conc:
            return {"ok": False, "reason": (
                f"并发已达上限 {max_conc}（当前运行中 {len(running)} 个），"
                "本次排队暂停，释放后可恢复")}
    return {"ok": True, "reason": ""}


def _adapter_search(ctx: dict) -> dict:
    """默认检索：复用 scheduler._search；0 候选时按 policy 扩展一次时间窗。"""
    run = ctx["run"]
    cfg = run.get("config") or {}
    pol = run.get("policy") or {}
    if not cfg.get("bbox"):
        return {"skip": False, "error": "配置缺少 bbox，无法检索"}
    from . import scheduler as sched
    days = float(cfg.get("days") or 30)
    base_item = {
        "source": cfg.get("source") or "sentinel",
        "bbox": cfg["bbox"], "days": int(days),
        "max_cloud": float(cfg.get("max_cloud", 20)),
        "min_coverage": float(cfg.get("min_coverage", 100)),
        "limit": int(cfg.get("limit", 10)),
    }
    items = sched._search(base_item)
    expanded = False
    expand = int(pol.get("max_expand_days") or 0)
    if not items and expand > 0:
        base_item["days"] = int(days) + expand
        items = sched._search(base_item)
        expanded = True
    if not items:
        return {"missing": True,
                "reason": f"近 {base_item['days']} 天窗口无满足云量/覆盖度阈值的影像",
                "searched": 0, "window": {"days": base_item["days"], "expanded": expanded}}
    return {"candidates": items, "expanded": expanded,
            "window": {"days": base_item["days"]}}


def _adapter_select(ctx: dict) -> dict:
    out = ctx["outputs"].get("search") or {}
    cands = list(out.get("candidates") or [])
    if not cands:
        return {"missing": True, "reason": "无候选影像可优选"}
    cands.sort(key=lambda c: c.get("date") or "", reverse=True)
    return {"product": cands[0], "alternatives": cands[1:3],
            "rejected": []}


def _adapter_download(ctx: dict) -> dict:
    """默认下载：已缓存/已注册产品直接跳过重复下载；否则真实执行 DownloadJob。"""
    run = ctx["run"]
    cfg = run.get("config") or {}
    sel = ctx["outputs"].get("select") or {}
    product = sel.get("product") or {}
    if not product:
        return {"missing": True, "reason": "优选阶段无可用产品"}
    pid = product.get("id") or product.get("product_id")
    pname = product.get("name")
    from .config import load_scenes
    for s in load_scenes():
        if (s.get("scene_id") == pid or s.get("product_id") == pid
                or (pname and s.get("name") == pname)):
            return {"cached": True, "scene_id": s.get("scene_id"),
                    "note": "产品已在场景库（已缓存），跳过重复下载"}
    from .downloader import jobs
    from .config import get_default_format
    source = cfg.get("source") or "sentinel"
    fmt = cfg.get("format") or get_default_format(source)
    args = {"fmt": fmt}
    if source == "landsat":
        args["product_name"] = pname
    if cfg.get("need_red_edge"):
        args["need_red_edge"] = True
    job = jobs.DownloadJob(source, args, pid)
    job.run()
    if job.state != "done":
        return {"error": job.error or f"下载失败（{job.state}）"}
    res = job.result or {}
    sid = res.get("scene_id") if isinstance(res, dict) else None
    return {"scene_id": sid or pname, "cached": False}


def _adapter_quality(ctx: dict) -> dict:
    """默认质量复核：对场景库中场景的云量/覆盖度做阈值复核；无元数据时显式跳过。"""
    run = ctx["run"]
    cfg = run.get("config") or {}
    dl = ctx["outputs"].get("download") or {}
    sid = dl.get("scene_id")
    scene = None
    from .config import load_scenes
    for s in load_scenes():
        if s.get("scene_id") == sid or s.get("name") == sid:
            scene = s
            break
    if scene is None:
        return {"skip": True, "reason": "场景库中无该场景元数据，质量复核无法执行"}
    cloud = scene.get("cloud")
    if cloud is None:
        return {"skip": True, "reason": "场景无云量元数据，质量复核跳过"}
    max_cloud = float(cfg.get("max_cloud", 20))
    ok = float(cloud) <= max_cloud
    if not ok:
        return {"error": f"质量复核未通过：云量 {cloud}% 超过阈值 {max_cloud}%"}
    return {"passed": True, "cloud": cloud, "max_cloud": max_cloud}


def _adapter_process(ctx: dict) -> dict:
    """默认计算：复用 run_indices，带模板参数快照与裁剪上下文（不空传）。"""
    run = ctx["run"]
    cfg = run.get("config") or {}
    dl = ctx["outputs"].get("download") or {}
    sid = dl.get("scene_id")
    if not sid:
        return {"error": "缺少场景（下载步骤未给出 scene_id）"}
    indices = list(cfg.get("indices") or [])
    if not indices:
        tpl = run.get("template") or {}
        indices = list(tpl.get("indices") or [])
    if not indices:
        return {"skip": True, "reason": "未配置待计算指数"}
    from .indices.pipeline import run_indices
    params = run.get("params") or cfg.get("params") or {}
    res = run_indices([sid], indices, cfg.get("bbox"), cfg.get("gopts"),
                      params, cfg.get("clip"), False, None)
    out = []
    for r in res or []:
        if isinstance(r, dict):
            out.append({k: r.get(k) for k in
                        ("index", "scene_id", "tif", "out_dir", "preview",
                         "class_preview", "error") if k in r})
    ok = [r for r in out if not r.get("error")]
    if not out:
        return {"error": "计算无返回"}
    if not ok:
        return {"error": "; ".join(str(r.get("error")) for r in out[:3]),
                "failed": len(out)}
    return {"results": out, "ok": len(ok), "failed": len(out) - len(ok)}


def _adapter_report(ctx: dict) -> dict:
    """默认生成待复核报告：汇总本次运行输出到 flow_reports.create_draft。"""
    run = ctx["run"]
    from . import flow_reports
    proc = ctx["outputs"].get("process") or {}
    indices = {}
    for r in proc.get("results") or []:
        if r.get("index"):
            indices[r["index"]] = {"tif": r.get("tif"), "scene_id": r.get("scene_id")}
    payload = {
        "indices": indices,
        "params": run.get("params") or {},
        "patches": (ctx["outputs"].get("patches") or {}).get("patches") or [],
        "areas": (ctx["outputs"].get("stats") or {}).get("areas") or {},
    }
    rep = flow_reports.create_draft(
        run["project_id"], run["period"], payload,
        run_id=run["run_id"], template=run.get("template"),
        note=f"自动运行 {run['run_id']} 生成待复核版")
    return {"report_id": rep["report_id"], "version": rep["version"],
            "status": rep["status"]}


DEFAULT_ADAPTERS = {
    "budget": _adapter_budget,
    "search": _adapter_search,
    "select": _adapter_select,
    "download": _adapter_download,
    "quality": _adapter_quality,
    "process": _adapter_process,
    "report": _adapter_report,
}


def _build_adapters(overrides: dict | None) -> dict:
    ad = dict(DEFAULT_ADAPTERS)
    if overrides:
        ad.update(overrides)
    return ad


# ---------------- 执行 ----------------
def _final_status(run: dict) -> str:
    sts = [s.get("status") for s in (run.get("steps") or [])]
    if run.get("cancel_requested") and "cancelled" in sts:
        return "cancelled"
    if run.get("missing"):
        return "missing"
    if "failed" in sts:
        return "failed"
    if "cancelled" in sts:
        return "cancelled"
    if "running" in sts or "pending" in sts:
        return "running"
    if "skipped" in sts:
        return "partial"
    return "success" if sts else "pending"


def _mark_downstream(run: dict, from_step: str, reason: str,
                     blocked_by: str) -> None:
    """从 from_step 之后的所有 pending 步骤标记为 skipped（缺测/取消等）。"""
    seen = False
    for st in run.get("steps") or []:
        if st["step"] == from_step:
            seen = True
            continue
        if seen and st["status"] == "pending":
            st["status"] = "skipped"
            st["note"] = reason
            st["blocked_by"] = blocked_by
            st["finished_at"] = _now()


def run_flow(run_id: str, adapters: dict | None = None) -> dict:
    """执行（或继续）一条运行记录。幂等：已终态成功/重复跳过直接返回。"""
    run = get_run(run_id)
    if run.get("status") in ("success", "skipped_duplicate") and not run.get("force"):
        return _view(run)
    if run.get("status") == "cancelled":
        return _view(run)
    ad = _build_adapters(adapters)

    # 幂等：创建时若尚未去重（force 除外），这里再核一次
    if run.get("status") == "pending" and not run.get("force"):
        dup = _find_success_by_exec(run["execution_id"], exclude=run_id)
        if dup:
            run["status"] = "skipped_duplicate"
            run["duplicate_of"] = dup["run_id"]
            run["notes"] = f"同一执行标识已有成功运行 {dup['run_id']}，跳过重复执行"
            for st in run["steps"]:
                if st["status"] == "pending":
                    st["status"] = "skipped"
                    st["note"] = "重复执行标识，整条运行跳过"
            run["updated_at"] = _now()
            _write_run(run)
            return _view(run)

    # 预算检查（磁盘/并发）：不足则暂停，保留现有成果，待恢复
    if run.get("status") in ("pending", "paused"):
        try:
            b = ad["budget"]({"run": run}) or {"ok": True, "reason": ""}
        except Exception as e:
            b = {"ok": True, "reason": "", "budget_error": str(e)}
        run["budget"] = b
        if not b.get("ok", True):
            run["status"] = "paused"
            run["notes"] = b.get("reason") or "预算不足，暂停新写入"
            run["updated_at"] = _now()
            _write_run(run)
            return _view(run)

    run["status"] = "running"
    run["started_at"] = run.get("started_at") or _now()
    run["updated_at"] = run["started_at"]
    _write_run(run)

    ctx = {
        "run": run,
        "project_id": run["project_id"],
        "period": run["period"],
        "template": run.get("template") or {},
        "config": run.get("config") or {},
        "params": run.get("params") or {},
        "outputs": {},
    }
    # 断点恢复：把已成功步骤的 outputs 还原进上下文
    for st in run["steps"]:
        if st.get("status") == "success" and st.get("outputs") is not None:
            ctx["outputs"][st["step"]] = st["outputs"]

    stopped = False
    replaced = int(run.get("replace_count") or 0)
    for st in run["steps"]:
        name = st["step"]
        if st.get("status") in ("success", "skipped", "cancelled", "missing"):
            continue
        if run.get("cancel_requested"):
            if st.get("status") == "pending":
                st["status"] = "cancelled"
                st["finished_at"] = _now()
                st["note"] = st.get("note") or "运行已取消"
            continue
        st["status"] = "running"
        st["started_at"] = _now()
        st["attempts"] = int(st.get("attempts") or 0) + 1
        st["error"] = ""
        st["inputs"] = _step_inputs(name, ctx)
        run["updated_at"] = st["started_at"]
        _write_run(run)
        t0 = time.time()
        try:
            fn = ad.get(name)
            out = fn(ctx) if fn else {"skip": True, "reason": "未配置该步骤执行器"}
            if out is None:
                out = {}
            if not isinstance(out, dict):
                out = {"outputs": out}
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        st["duration_s"] = round(time.time() - t0, 3)
        st["finished_at"] = _now()
        ctx["outputs"][name] = out

        if out.get("missing"):
            # 缺测处置：发布缺测说明，不生成虚假值
            reason = str(out.get("reason") or "无合格影像")
            st["status"] = "missing"
            st["note"] = reason
            st["outputs"] = {k: out[k] for k in ("reason", "searched", "window")
                             if k in out}
            run["missing"] = {
                "step": name, "reason": reason,
                "note": "缺测：发布缺测说明，不生成指数值",
                **{k: out[k] for k in ("searched", "window") if k in out},
            }
            _mark_downstream(run, name, f"缺测（{name}）：无合格影像，不生成虚假值",
                             "missing")
            stopped = True
        elif out.get("error"):
            st["status"] = "failed"
            st["error"] = str(out.get("error"))
            st["outputs"] = None
            # 候选替换：下载/质量失败且 policy 允许 -> 换下一候选重试本次步骤
            if name in ("download", "quality") and _try_replace(run, ctx, ad):
                replaced += 1
                st["status"] = "pending"
                st["note"] = f"候选替换第 {replaced} 次"
                st["error"] = ""
                stopped = False
                run["replace_count"] = replaced
                # 重新从该步骤开始（回退到本步骤）
                return _rebind_and_rerun(run, adapters)
            stopped = True
        elif out.get("skip"):
            st["status"] = "skipped"
            st["note"] = str(out.get("reason") or "按配置跳过")
            st["outputs"] = None
            if out.get("continue") is False:
                _mark_downstream(run, name, f"前序步骤 {name} 跳过且不允许继续",
                                 "skipped")
                stopped = True
        else:
            st["status"] = "success"
            st["outputs"] = out
        run["updated_at"] = st["finished_at"]
        _write_run(run)
        if stopped:
            break

    run["status"] = _final_status(run)
    if run["status"] in ("success", "partial", "failed", "cancelled", "missing"):
        run["finished_at"] = _now()
    run["updated_at"] = _now()
    _write_run(run)
    return _view(run)


def _step_inputs(name: str, ctx: dict) -> dict:
    """记录本步骤的关键输入（便于追溯：每一步的输入输出都在记录里）。"""
    outs = ctx.get("outputs") or {}
    if name == "search":
        cfg = ctx.get("config") or {}
        return {"bbox": cfg.get("bbox"), "days": cfg.get("days"),
                "max_cloud": cfg.get("max_cloud"),
                "min_coverage": cfg.get("min_coverage"),
                "source": cfg.get("source")}
    if name == "select":
        return {"candidates": len((outs.get("search") or {}).get("candidates") or [])}
    if name == "download":
        p = (outs.get("select") or {}).get("product") or {}
        return {"product_id": p.get("id") or p.get("product_id"),
                "name": p.get("name"), "date": p.get("date")}
    if name == "quality":
        return {"scene_id": (outs.get("download") or {}).get("scene_id")}
    if name == "process":
        cfg = ctx.get("config") or {}
        return {"scene_id": (outs.get("download") or {}).get("scene_id"),
                "indices": cfg.get("indices"),
                "bbox": cfg.get("bbox"), "clip": bool(cfg.get("clip")),
                "params": ctx.get("params")}
    if name == "report":
        return {"project_id": ctx.get("project_id"), "period": ctx.get("period")}
    if name in ("stats", "patches"):
        return {"scene_id": (outs.get("download") or {}).get("scene_id"),
                "results": len((outs.get("process") or {}).get("results") or [])}
    return {}


def _try_replace(run: dict, ctx: dict, ad: dict) -> bool:
    """候选替换：把 select 的 alternatives 头部换为新候选，清空本步及下游输出。"""
    pol = run.get("policy") or {}
    if not pol.get("candidate_replace", True):
        return False
    used = int(run.get("replace_count") or 0)
    if used >= int(pol.get("max_replace") or 3):
        return False
    sel = ctx["outputs"].get("select") or {}
    alts = list(sel.get("alternatives") or [])
    if not alts:
        return False
    new_prod = alts.pop(0)
    sel["product"] = new_prod
    sel["alternatives"] = alts
    sel["replaced"] = int(sel.get("replaced") or 0) + 1
    # 把 select 步骤的输出写回（下游重跑时以新候选为准）
    for st in run["steps"]:
        if st["step"] == "select":
            st["outputs"] = copy.deepcopy(sel)
            st["note"] = f"候选替换：改用 {new_prod.get('name') or new_prod.get('id')}"
        elif st["step"] == "download":
            st["status"] = "pending"
            st["outputs"] = None
    ctx["outputs"]["select"] = sel
    return True


def _rebind_and_rerun(run: dict, adapters):
    """候选替换后从当前运行记录重新驱动一遍（已成功步骤仍跳过）。"""
    run["status"] = "pending"
    run["missing"] = None
    _write_run(run)
    return run_flow(run["run_id"], adapters)


def resume_run(run_id: str, adapters: dict | None = None) -> dict:
    """断点恢复：跳过已成功步骤，从失败/缺测/待执行处继续（幂等，可多次调用）。"""
    run = get_run(run_id)
    if run.get("status") in ("success", "skipped_duplicate", "cancelled"):
        return _view(run)
    if run.get("status") == "missing":
        # 缺测恢复：缺测步骤与因缺测被阻塞的后续步骤回到 pending
        for st in run["steps"]:
            if st.get("status") == "missing":
                st["status"] = "pending"
                st["note"] = ""
                st["error"] = ""
            elif (st.get("status") == "skipped"
                  and st.get("blocked_by") == "missing"):
                st["status"] = "pending"
                st["note"] = ""
                st["blocked_by"] = None
                st["finished_at"] = None
        run["missing"] = None
        run["finished_at"] = None
    if run.get("status") == "paused":
        run["finished_at"] = None
    run["status"] = "pending"
    run["cancel_requested"] = False
    run["updated_at"] = _now()
    _write_run(run)
    return run_flow(run_id, adapters)


def retry_run(run_id: str, adapters: dict | None = None) -> dict:
    """按失败步骤重试：仅当存在 failed 步骤时生效，记录重试日志。"""
    run = get_run(run_id)
    failed = [s["step"] for s in run["steps"] if s.get("status") == "failed"]
    if not failed:
        return _view(run)
    run["retries"] = list(run.get("retries") or [])
    run["retries"].append({"at": _now(), "kind": "retry_failed", "steps": failed})
    run["updated_at"] = _now()
    _write_run(run)
    return resume_run(run_id, adapters)


def cancel_run(run_id: str) -> dict:
    """取消运行：未执行步骤置 cancelled，执行中步骤结束后不再推进。"""
    with _LOCK:
        store = _load_unlocked()
        run = store["runs"].get(str(run_id))
        if not run:
            raise FlowError(f"运行记录不存在：{run_id}")
        run["cancel_requested"] = True
        now = _now()
        for st in run["steps"]:
            if st.get("status") == "pending":
                st["status"] = "cancelled"
                st["finished_at"] = now
                st["note"] = st.get("note") or "运行已取消"
        run["status"] = "cancelled"
        run["finished_at"] = run.get("finished_at") or now
        run["updated_at"] = now
        _save_unlocked(store)
    return _view(run)


# ---------------- 导出与项目视图 ----------------
_ROW_FIELDS = ("run_id", "project_id", "period", "run_status", "trigger", "step",
               "step_status", "attempts", "started_at", "finished_at",
               "duration_s", "error", "note")


def run_rows(run_or_id) -> list:
    run = get_run(run_or_id) if isinstance(run_or_id, str) else run_or_id
    rows = []
    for st in run.get("steps") or []:
        rows.append({
            "run_id": run.get("run_id"),
            "project_id": run.get("project_id"),
            "period": run.get("period"),
            "run_status": run.get("status"),
            "trigger": run.get("trigger"),
            "step": st.get("step"),
            "step_status": st.get("status"),
            "attempts": st.get("attempts", 0),
            "started_at": st.get("started_at") or "",
            "finished_at": st.get("finished_at") or "",
            "duration_s": st.get("duration_s") if st.get("duration_s") is not None else "",
            "error": st.get("error") or "",
            "note": st.get("note") or "",
        })
    return rows


def export_runs(project_id: str | None = None, out_dir: str | None = None) -> dict:
    """导出任务记录（逐步骤扁平 CSV + 运行 JSON），返回路径。"""
    runs = list_runs(project_id=project_id)
    out_dir = out_dir or os.path.join(config.RESULTS_DIR, "flow_runs")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = project_id or "all"
    csv_path = os.path.join(out_dir, f"flow_runs_{tag}_{stamp}.csv")
    json_path = os.path.join(out_dir, f"flow_runs_{tag}_{stamp}.json")
    rows = []
    for r in runs:
        rows.extend(run_rows(r))
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(_ROW_FIELDS))
        w.writeheader()
        for row in rows:
            w.writerow(row)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"project_id": project_id, "exported_at": _now(),
                   "count": len(runs), "runs": runs}, f, ensure_ascii=False, indent=2)
    return {"csv": csv_path, "json": json_path, "rows": len(rows), "runs": len(runs)}


def project_flow_status(project_id: str) -> dict:
    """按项目显示进度、待复核与异常（M09-04）。"""
    runs = list_runs(project_id=project_id)
    latest = runs[0] if runs else None
    pending_review = 0
    try:
        from . import flow_reports
        pending_review = len(flow_reports.list_reports(
            project_id=project_id, status="draft"))
    except Exception:
        pass
    anomalies = [
        {"run_id": r["run_id"], "period": r["period"], "status": r["status"],
         "notes": r.get("notes") or (r.get("missing") or {}).get("reason") or ""}
        for r in runs
        if r.get("status") in ("failed", "missing", "paused", "cancelled")
    ]
    counts = {}
    for r in runs:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        "project_id": project_id,
        "runs_total": len(runs),
        "counts": counts,
        "latest": (None if not latest else {
            "run_id": latest["run_id"], "period": latest["period"],
            "status": latest["status"], "status_label": latest["status_label"],
            "progress": _progress(latest), "summary": latest["summary"]}),
        "pending_review": pending_review,
        "anomalies": anomalies,
    }


def _progress(run: dict) -> dict:
    steps = run.get("steps") or []
    total = len(steps)
    done = sum(1 for s in steps if s.get("status") in
               ("success", "failed", "skipped", "cancelled", "missing"))
    return {"total": total, "done": done,
            "percent": round(done * 100.0 / total, 1) if total else 0.0,
            "current_step": next((s["step"] for s in steps
                                  if s.get("status") in ("running", "pending")), None)}
