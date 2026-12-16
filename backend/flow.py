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
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime

from . import config

logger = logging.getLogger("rs-system.flow")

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


def _load_unlocked(strict: bool = False) -> dict:
    if not os.path.exists(FLOW_RUNS_PATH):
        return _empty()
    last_exc = None
    # Windows 下另一进程/杀软短暂占用会抛 PermissionError；读侧也做短退避并保留原始错误，
    # 避免把暂时读不到误判为空库后在写回时覆盖已有运行记录。
    for attempt in range(5):
        try:
            with open(FLOW_RUNS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("runs"), dict):
                return _empty()
            base = _empty()
            base.update(data)
            return base
        except (OSError, json.JSONDecodeError) as e:
            last_exc = e
            if attempt < 4:
                time.sleep(0.02 * (attempt + 1))
    logger.warning("flow_runs.json 读取失败（保留原始错误 %s: %s，路径 %s）",
                   type(last_exc).__name__, last_exc, FLOW_RUNS_PATH)
    if strict and last_exc is not None:
        raise last_exc
    return _empty()


def _replace_file(src: str, dst: str) -> None:
    """原子替换封装（独立函数便于故障注入测试与保留原始异常）。"""
    os.replace(src, dst)


def _flow_runs_replace_retries() -> int:
    try:
        return max(1, int(os.environ.get("RS_FLOW_RUNS_REPLACE_RETRIES", "12")))
    except (TypeError, ValueError):
        return 12


def _save_unlocked(data: dict) -> None:
    """原子写 flow_runs.json（R4-02 收尾）。

    根因排查（样包生成偶发失败）：旧实现固定使用 `<flow_runs>.tmp` 且直接 os.replace，
    Windows 上并发/短暂占用会抛 PermissionError(WinError 5/32)；固定临时名还会让并发行
    互相抢同一 .tmp。修复：
    1) 唯一临时文件名（同目录、pid+线程+uuid），写后 flush+fsync，避免半写与抢名；
    2) os.replace 短暂共享冲突按退避重试，每次重试记录**原始异常**（类型/winerror/消息），
       最终失败 re-raise 原始异常对象并保留 cause，不用笼统错误覆盖原始原因；
    3) 失败时清理残留临时文件，成功时如曾重试也留下告警日志供追溯。
    """
    os.makedirs(os.path.dirname(FLOW_RUNS_PATH) or ".", exist_ok=True)
    tmp = (f"{FLOW_RUNS_PATH}.{os.getpid()}.{threading.get_ident()}."
           f"{uuid.uuid4().hex[:8]}.tmp")
    first_error = None
    last_error = None
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        retries = _flow_runs_replace_retries()
        for attempt in range(retries):
            try:
                _replace_file(tmp, FLOW_RUNS_PATH)
                if first_error is not None:
                    logger.warning(
                        "flow_runs.json 替换在重试 %d 次后成功；原始错误已保留: %s: %s "
                        "(winerror=%s, tmp=%s)",
                        attempt, type(first_error).__name__, first_error,
                        getattr(first_error, "winerror", None), tmp)
                return
            except OSError as e:
                if first_error is None:
                    first_error = e
                last_error = e
                logger.warning(
                    "flow_runs.json 替换失败 attempt=%d/%d（保留原始错误 %s: %s, "
                    "winerror=%s, tmp=%s -> %s）",
                    attempt + 1, retries, type(e).__name__, e,
                    getattr(e, "winerror", None), tmp, FLOW_RUNS_PATH)
                if attempt + 1 < retries:
                    time.sleep(min(0.5, 0.03 * (2 ** min(attempt, 4))))
        logger.error("flow_runs.json 替换最终失败（重试 %d 次）；原始错误 %s: %s (winerror=%s)",
                     retries, type(last_error).__name__, last_error,
                     getattr(last_error, "winerror", None))
        if last_error is not None and first_error is not None and last_error is not first_error:
            try:
                last_error.add_note(
                    f"flow_runs 原子替换原始错误: {type(first_error).__name__}: {first_error}")
            except Exception:
                pass
        if last_error is not None:
            raise last_error
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _write_run(run: dict) -> None:
    """写回运行记录；若期间被 cancel_run 改过，保留取消标志与已标 cancelled 的步骤。"""
    with _LOCK:
        store = _load_unlocked(strict=True)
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


def _period_window(run: dict, cfg: dict) -> dict:
    """取运行配置的期次窗口；缺失时按运行期次/周期/时区即时解析。"""
    win = cfg.get("period_window")
    if isinstance(win, dict) and win.get("start") and win.get("end"):
        return dict(win)
    from . import flow_config
    return flow_config.period_window(
        run.get("period"), cfg.get("cycle") or run.get("cycle") or "monthly",
        cfg.get("timezone") or "Asia/Shanghai")


def _shift_day(day_s: str, delta: int) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(str(day_s)[:10]) + timedelta(days=delta)).isoformat()


def _adapter_search(ctx: dict) -> dict:
    """默认检索：按项目期次窗口（而非今天回溯）调用 scheduler._search。

    - 期次窗口来自 flow_config.period_window（手动与调度同一口径）；
    - 0 候选时按 policy.max_expand_days 向外扩展（有上限），记录实际偏移天数；
    - 覆盖度按项目边界实时计算，保留未知（None），不填 0。
    """
    run = ctx["run"]
    cfg = run.get("config") or {}
    pol = run.get("policy") or {}
    if not cfg.get("bbox"):
        return {"skip": False, "error": "配置缺少 bbox，无法检索"}
    from . import scheduler as sched
    from . import coverage as cov_mod
    win = _period_window(run, cfg)
    base_start, base_end = win["start"], win["end"]
    max_expand = max(0, int(pol.get("max_expand_days") or 0))

    def _search_window(s, e):
        item = {
            "source": cfg.get("source") or "sentinel",
            "bbox": cfg["bbox"], "days": int(cfg.get("days") or 30),
            "max_cloud": float(cfg.get("max_cloud", 20)),
            "min_coverage": float(cfg.get("min_coverage", 100)),
            "limit": int(cfg.get("limit", 10)),
            "start": s, "end": e,
        }
        return sched._search(item)

    offset = 0
    items = _search_window(base_start, base_end)
    expanded = False
    cur_start, cur_end = base_start, base_end
    if not items and max_expand > 0:
        offset = max_expand
        cur_start = _shift_day(base_start, -offset)
        cur_end = _shift_day(base_end, offset)
        items = _search_window(cur_start, cur_end)
        expanded = True
    window = {
        "period": win.get("period") or run.get("period"),
        "start": cur_start, "end": cur_end,
        "base_start": base_start, "base_end": base_end,
        "expanded": expanded, "offset_days": offset,
        "max_expand_days": max_expand,
    }
    if not items:
        return {"missing": True,
                "reason": (f"期次 {win.get('period') or run.get('period')} 窗口 "
                           f"{cur_start}~{cur_end} 内无满足云量/覆盖度阈值的影像"
                           + (f"（已扩窗 ±{offset} 天，上限 {max_expand} 天）"
                              if expanded else "")),
                "searched": 0, "window": window}
    out = []
    for it in items:
        row = dict(it)
        row.setdefault("product_id", row.get("id") or row.get("product_id"))
        row["coverage"] = cov_mod.coverage_pct(
            row.get("bounds"), cfg["bbox"], row.get("footprint"))
        out.append(row)
    return {"candidates": out, "expanded": expanded, "window": window,
            "searched": len(items)}


def _candidate_quality(cand: dict, clip_geojson, cfg: dict) -> dict:
    """候选的矿内质量：优先用真实质量波段按矿界统计；否则元数据预估（标注未知）。"""
    from . import selection as sel
    q = cand.get("quality")
    if isinstance(q, dict) and q:
        return dict(q)
    kind = None
    path = None
    for k, kd in (("scl_path", "scl"), ("qa_path", "qa"),
                  ("quality_path", "scl"), ("quality_raster", "scl")):
        if cand.get(k):
            path, kind = cand.get(k), kd
            break
    if not path:
        try:
            from .config import load_scenes
            key = cand.get("product_id") or cand.get("id") or cand.get("name")
            for sc in load_scenes():
                if (sc.get("scene_id") == key or sc.get("product_id") == key
                        or (cand.get("name") and sc.get("name") == cand.get("name"))):
                    bands = sc.get("bands") or {}
                    for b, kd in (("scl", "scl"), ("qa", "qa")):
                        if bands.get(b):
                            path, kind = bands[b], kd
                            break
                    if path:
                        break
        except Exception:
            path = None
    if path and clip_geojson:
        res = sel.mine_boundary_quality(path, clip_geojson, kind=kind or "scl")
        if res.get("verified"):
            return res
    return sel.quality_from_metadata(cand)


def _adapter_select(ctx: dict) -> dict:
    """默认优选：按项目期间校验成像日期 + 矿内质量排序。

    - 期外影像拒绝并记录理由；扩窗命中的影像标注 expanded 并保留；
    - 矿内质量已核实候选优先，质量未知候选单列（不排到已核实之前）；
    - 硬条件（缺波段/覆盖不足/云量超限）拒绝并逐条记录原因；
    - 无已核实候选时，允许元数据预估候选作为暂定（标注 unverified），
      交由质量复核/候选替换步骤验证，绝不声称已核实。
    """
    out = ctx["outputs"].get("search") or {}
    cands = list(out.get("candidates") or [])
    if not cands:
        return {"missing": True, "reason": "无候选影像可优选"}
    run = ctx["run"]
    cfg = run.get("config") or {}
    from . import selection as sel
    scfg = sel.load_scoring_config()
    win = out.get("window") or _period_window(run, cfg)
    w_start, w_end = win.get("start"), win.get("end")
    p_start = win.get("base_start") or w_start
    p_end = win.get("base_end") or w_end
    clip = cfg.get("clip") or {}
    clip_gj = clip.get("geojson")
    max_cloud = float(cfg.get("max_cloud", 20))
    min_cov = float(cfg.get("min_coverage", 80))
    from .downloader import jobs
    need_assets = jobs.required_bands(
        cfg.get("indices") or [], with_quality=False, quality_kind="scl")

    rejected = []
    eligible = []
    for c in cands:
        row = dict(c)
        row.setdefault("product_id", row.get("id") or row.get("product_id")
                       or row.get("name"))
        reasons = []
        d_s = str(row.get("date") or "")[:10]
        dd = None
        if d_s:
            try:
                from datetime import date as _date
                dd = _date.fromisoformat(d_s)
            except Exception:
                reasons.append(f"成像日期格式无法解析：{row.get('date')}")
        else:
            reasons.append("候选缺少成像日期，无法核对项目期间")
        if dd is not None and w_start and w_end:
            w1 = date_from = None
            try:
                from datetime import date as _date
                w1, w2 = _date.fromisoformat(w_start), _date.fromisoformat(w_end)
                p1, p2 = (_date.fromisoformat(p_start), _date.fromisoformat(p_end)) \
                    if (p_start and p_end) else (w1, w2)
            except Exception:
                w1 = w2 = p1 = p2 = None
            if w1 and (dd < w1 or dd > w2):
                reasons.append(f"成像日期 {d_s} 不在检索窗口 {w_start}~{w_end}")
            elif dd < p1 or dd > p2:
                row["period_expanded"] = True
                row["period_note"] = (f"成像日期 {d_s} 在期次窗口 {p_start}~{p_end} 之外，"
                                      f"属扩窗（偏移 {win.get('offset_days', 0)} 天）命中")
        cloud = row.get("cloud")
        if cloud is not None and float(cloud) > max_cloud:
            reasons.append(f"整景云量 {cloud}% 超过阈值 {max_cloud}%")
        if row.get("coverage") is None:
            from . import coverage as cov_mod
            row["coverage"] = cov_mod.coverage_pct(
                row.get("bounds"), cfg.get("bbox"), row.get("footprint"))
        if not row.get("confirmed_assets"):
            assets = row.get("assets")
            if assets is None and isinstance(row.get("bands"), (list, tuple)):
                assets = row["bands"]
            if assets is None and isinstance(row.get("bands"), dict):
                assets = list(row["bands"].keys())
            if assets is None:
                assets = list(need_assets)
            row["confirmed_assets"] = list(assets)
        row.setdefault("quality", _candidate_quality(row, clip_gj, cfg))
        if reasons:
            rejected.append({"product_id": row.get("product_id"),
                             "name": row.get("name"), "date": row.get("date"),
                             "reasons": reasons})
            continue
        eligible.append(row)

    # 目标日期：显式配置 > 期次窗口中点
    target = cfg.get("target_date")
    if not target and p_start and p_end:
        try:
            from datetime import date as _date
            d1, d2 = _date.fromisoformat(p_start), _date.fromisoformat(p_end)
            target = (d1 + (d2 - d1) / 2).isoformat()
        except Exception:
            target = p_end
    sctx = {"config": scfg, "topic": (cfg.get("topic") or "ndvi"),
            "target_date": target, "min_coverage": min_cov,
            "strict_quality": False}
    # 硬条件排除（缺波段/覆盖不足等）在 rank 后按 reject_reasons 分开
    scored = sel.rank_candidates(eligible, config=scfg, ctx=sctx)
    verified_ok, unknown_ok = [], []
    for r in scored:
        if r["reject_reasons"]:
            rejected.append({"product_id": r.get("product_id"),
                             "name": r.get("name"), "date": r.get("date"),
                             "reasons": list(r["reject_reasons"])})
        elif r.get("quality_verified"):
            verified_ok.append(r)
        else:
            unknown_ok.append(r)

    def _brief(r):
        p = next((c for c in eligible
                  if (c.get("product_id") or c.get("id")) == r.get("product_id")), {})
        item = dict(p)
        item.update({
            "product_id": r.get("product_id"), "name": r.get("name"),
            "date": r.get("date"), "score": r.get("total"),
            "quality_verified": r.get("quality_verified"),
            "quality_source": ((p.get("quality") or {}).get("source")),
            "reject_reasons": r.get("reject_reasons"),
            "time_deviation": r.get("time_deviation"),
        })
        return item

    ranked_verified = [_brief(r) for r in verified_ok]
    ranked_unknown = [_brief(r) for r in unknown_ok]
    if verified_ok:
        product = _brief(verified_ok[0])
        alternatives = ranked_verified[1:3] + ranked_unknown[:2]
        basis = "已验证矿内质量排序"
    elif unknown_ok:
        product = _brief(unknown_ok[0])
        product["provisional"] = True
        product["quality_note"] = "矿内质量未核实（仅元数据预估），需质量复核或候选替换验证"
        alternatives = ranked_unknown[1:3]
        basis = "无已核实候选，按元数据预估计暂选（未知质量单列）"
    else:
        detail = "；".join(
            f"{x.get('product_id')}: {'；'.join(x.get('reasons') or [])}"
            for x in rejected[:3])
        return {"missing": True, "searched": len(cands),
                "reason": "无满足条件的候选影像" + (f"（{detail}）" if detail else ""),
                "rejected": rejected, "window": win,
                "ranked_verified": ranked_verified,
                "ranked_unknown": ranked_unknown}
    return {
        "product": product,
        "alternatives": alternatives,
        "ranked": ranked_verified,
        "ranked_verified": ranked_verified,
        "unknown_quality": ranked_unknown,
        "rejected": rejected,
        "target_date": target,
        "window": win,
        "basis": basis,
    }


def _find_scene(sid=None, product_id=None, name=None):
    from .config import load_scenes
    for s in load_scenes():
        if sid and (s.get("scene_id") == sid or s.get("name") == sid):
            return s
        if product_id and (s.get("product_id") == product_id
                           or s.get("scene_id") == product_id):
            return s
        if name and (s.get("name") == name or s.get("scene_id") == name):
            return s
    return None


def _download_root() -> str:
    try:
        return config.get_download_root()
    except Exception:
        return os.path.join(config.DATA_DIR, "downloads")


def _dir_snapshot(root: str) -> dict:
    snap = {}
    if not root or not os.path.isdir(root):
        return snap
    for dp, _dn, fs in os.walk(root):
        for fn in fs:
            p = os.path.join(dp, fn)
            try:
                snap[p] = os.path.getsize(p)
            except OSError:
                pass
    return snap


def _scene_pid(scene: dict, product: dict):
    return (product.get("product_id") or product.get("id")
            or scene.get("product_id") or scene.get("scene_id"))


def _band_cache_key(scene: dict, product: dict, source: str, version: str,
                    bounds, band: str) -> str:
    from .downloader import jobs
    pid = _scene_pid(scene, product)
    res = jobs.RESOLUTION_M.get(source, {}).get(band, 30)
    return jobs.asset_key(source, pid, version, band, res, bounds)


def _cache_band_record(scene: dict, product: dict, source: str, version: str,
                       bounds, band: str, path: str, *,
                       trust: bool = False, pixel_verified: bool = False,
                       pixel_meta: dict | None = None) -> bool:
    """登记单个波段资产缓存记录（R3-01：可信摘要必须同时具备像元可读性证据）。"""
    from .downloader import jobs
    try:
        from .downloader.checksum import hash_file
    except Exception:
        hash_file = None
    if not path or not os.path.isfile(path):
        return False
    pid = _scene_pid(scene, product)
    res = jobs.RESOLUTION_M.get(source, {}).get(band, 30)
    key = jobs.asset_key(source, pid, version, band, res, bounds)
    old = jobs.cache_get(key) or {}
    old_sum = old.get("checksum")
    cur_sum = hash_file(path, "md5") if hash_file else None
    rec = {"key": key, "source": source, "product": pid,
           "version": version, "band": band, "resolution": res,
           "extent": bounds, "path": path,
           "bytes": os.path.getsize(path),
           "scene_id": scene.get("scene_id")}
    if trust and pixel_verified and cur_sum:
        rec["checksum"] = cur_sum
        rec["checksum_algo"] = "md5"
        rec["pixel_verified"] = True
        rec["pixel_verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if pixel_meta:
            rec["pixel_check"] = pixel_meta
    elif old_sum:
        # 保留旧可信摘要，绝不用当前（可能损坏）文件的新校验值覆盖可信依据
        rec["checksum"] = old_sum
        rec["checksum_algo"] = old.get("checksum_algo", "md5")
        rec["trusted_checksum"] = old_sum
        if old.get("pixel_verified") is True:
            rec["pixel_verified"] = True
            if old.get("pixel_verified_at"):
                rec["pixel_verified_at"] = old["pixel_verified_at"]
        if cur_sum and cur_sum != old_sum:
            rec["stale"] = True
            rec["stale_reason"] = "本地文件与可信摘要不符（等长改写/截断/损坏），保留原摘要待重取"
            rec["observed_checksum"] = cur_sum
            rec["pixel_verified"] = False
        elif old.get("stale") and not trust:
            rec["stale"] = True
            rec["stale_reason"] = old.get("stale_reason")
    else:
        # 无可信摘要可保留：只记观测值，绝不把未验证摘要写为可信
        rec["pixel_verified"] = False
        if cur_sum:
            rec["observed_checksum"] = cur_sum
        rec["stale"] = True
        rec["stale_reason"] = "尚未通过像元可读性校验，未登记可信摘要"
    jobs.cache_put(rec)
    return True


def _sync_scene_assets(scene: dict, product: dict, source: str, version: str,
                       bounds, *, trust: bool = False,
                       pixel_verified: bool = False,
                       pixel_meta: dict | None = None) -> int:
    """把场景已存在的波段文件写入资产缓存索引（含校验值），供差量补齐判定。

    N03 修复：先核对旧摘要再决定是否更新。对已有可信摘要的资产，若当前文件校验
    不通过（含等长改写、截断、损坏），保留旧摘要并标记 stale，绝不用当前文件的
    新校验值覆盖可信依据。

    R3-01：只有 trust=True 且 pixel_verified=True（调用方已通过分块像元可读性
    校验）时才把当前文件摘要写为可信并记录 pixel_verified；trust=False 时只保留
    旧可信摘要（若有）并记录 observed_checksum，未经验证的新文件不获得可信摘要。
    """
    bands = scene.get("bands") or {}
    n = 0
    for band, path in bands.items():
        try:
            meta = pixel_meta
            if isinstance(pixel_meta, dict) and isinstance(pixel_meta.get("bands"), list):
                meta = next((x for x in pixel_meta["bands"]
                             if isinstance(x, dict) and x.get("band") == band), None)
            if _cache_band_record(scene, product, source, version, bounds, band,
                                  path, trust=trust, pixel_verified=pixel_verified,
                                  pixel_meta=meta):
                n += 1
        except Exception:
            continue
    return n


PIXEL_CHECK_WINDOW = 1024


def _verify_band_pixels(path: str, window: int | None = None) -> dict:
    """R3-01：分块读取 GeoTIFF 像元，验证数据块可解码（单块处理控制内存）。"""
    import rasterio
    from rasterio.windows import Window
    win = int(window or PIXEL_CHECK_WINDOW)
    info = {"path": path, "window": win, "blocks": 0, "ok": False}
    try:
        with rasterio.open(path) as ds:
            w, h, cnt = int(ds.width), int(ds.height), int(ds.count)
            info.update({"width": w, "height": h, "count": cnt,
                         "dtype": str(ds.dtypes[0]) if ds.dtypes else ""})
            if w <= 0 or h <= 0 or cnt <= 0:
                info["error"] = "空尺寸"
                return info
            for row in range(0, h, win):
                wh = min(win, h - row)
                for col in range(0, w, win):
                    ww = min(win, w - col)
                    arr = ds.read(1, window=Window(col, row, ww, wh))
                    if arr.size == 0:
                        raise ValueError("读取到空块")
                    info["blocks"] += 1
            info["ok"] = True
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
    return info


def _check_scene_bands_detail(scene: dict, need_bands: list) -> dict:
    missing, unreadable, details = [], [], []
    bands = scene.get("bands") or {}
    for b in need_bands:
        p = bands.get(b)
        if not p or not os.path.isfile(p) or os.path.getsize(p) <= 0:
            missing.append(b)
            details.append({"band": b, "path": p, "ok": False,
                            "error": "文件缺失或为空"})
            continue
        r = _verify_band_pixels(p)
        r = {"band": b, **r}
        details.append(r)
        if not r.get("ok"):
            unreadable.append(f"{b}:{r.get('error') or '不可读'}")
    return {"missing": missing, "unreadable": unreadable, "bands": details}


def _check_scene_bands(scene: dict, need_bands: list) -> tuple[list, list]:
    """V03/R3-01：核对必要波段存在性、可读性与像元数据块可解码（分块读取）。"""
    d = _check_scene_bands_detail(scene, need_bands)
    return d["missing"], d["unreadable"]


def _verified_cache() -> dict:
    """读取缓存并对每个条目做文件/校验值核验；损坏或缺失标记 stale 需补齐。"""
    from .downloader import jobs
    out = {}
    for k, rec in (jobs.cache_all() or {}).items():
        r = dict(rec)
        try:
            v = jobs.cache_verify(k)
        except Exception as e:
            v = {"ok": False, "reason": str(e)}
        if not v.get("ok"):
            r["stale"] = True
            r["stale_reason"] = v.get("reason")
        out[k] = r
    return out


def _ensure_product_assets(ctx: dict, product: dict, cfg: dict) -> dict:
    """单一产品的资产计划 → 缓存核验 → 差量补齐 → 下载（记录新增文件/字节/请求）。"""
    from .downloader import jobs
    run = ctx["run"]
    indices = list(cfg.get("indices") or [])
    source = (cfg.get("source") or product.get("source") or "sentinel").lower()
    fmt = cfg.get("format") or "bands"
    version = "L2A" if source == "sentinel" else "L2"
    quality_kind = "scl" if source == "sentinel" else "qa"
    pid = product.get("product_id") or product.get("id") or product.get("name")
    pname = product.get("name")
    bounds = product.get("bounds") or cfg.get("bbox")
    prod = dict(product)
    prod.setdefault("product_id", pid)
    prod.setdefault("source", source)
    prod["bounds"] = bounds
    # D01：选景/下载计划/缓存补齐/计算共用同一份最终参数（含公式选择），
    # 公式变体波段（NDWI 原始 G-NIR、EVI2 免蓝、AWEInsh 免蓝）按 registry.needs_for 解析。
    final_params = run.get("params") or cfg.get("params") or {}
    need_re = bool(cfg.get("need_red_edge")) or jobs.needs_red_edge(indices, final_params)
    metrics = {"requests": 0, "added_files": 0, "added_bytes": 0,
               "added_paths": [], "cached": False, "need_red_edge": need_re}

    scene = _find_scene(product_id=pid, name=pname)
    if scene:
        _sync_scene_assets(scene, prod, source, version, bounds)
    plan = jobs.build_asset_plan(
        indices, prod, cached=_verified_cache(), version=version,
        quality_kind=quality_kind, dest_root=_download_root(), fmt=fmt,
        params=final_params)
    need_bands = jobs.required_bands(indices, with_quality=True,
                                     quality_kind=quality_kind, params=final_params)
    if need_re and "re" not in need_bands:
        need_bands.append("re")
    scene_missing = []
    if scene:
        bands = scene.get("bands") or {}
        scene_missing = [b for b in need_bands
                         if not bands.get(b) or not os.path.isfile(bands[b])
                         or os.path.getsize(bands[b]) <= 0]
    else:
        scene_missing = list(need_bands)

    if scene and not scene_missing and not plan.get("need_download"):
        # R3-01：缓存快路径也要确认必要波段已通过像元可读性校验；
        # 旧缓存/首次登记尚无 pixel_verified 标记时现场补做分块校验，
        # 通过后写入可信摘要与标记，失败则标 stale 触发重新获取。
        cache_now = _verified_cache()
        unverified = []
        for b in need_bands:
            rec_b = cache_now.get(_band_cache_key(scene, prod, source, version,
                                                  bounds, b)) or {}
            if not (rec_b.get("pixel_verified") is True and not rec_b.get("stale")):
                unverified.append(b)
        if unverified:
            px = _check_scene_bands_detail(scene, need_bands)
            if px["missing"] or px["unreadable"]:
                bad_bands = {x.get("band") for x in px["bands"]
                             if not x.get("ok")}
                for b in need_bands:
                    p = (scene.get("bands") or {}).get(b)
                    if not p or not os.path.isfile(p) or os.path.getsize(p) <= 0:
                        continue
                    meta = next((x for x in px["bands"] if x.get("band") == b), None)
                    _cache_band_record(scene, prod, source, version, bounds, b, p,
                                       trust=False, pixel_verified=False,
                                       pixel_meta=meta)
                    if b in bad_bands:
                        key = _band_cache_key(scene, prod, source, version, bounds, b)
                        rec_b = jobs.cache_get(key) or {}
                        rec_b["stale"] = True
                        rec_b["pixel_verified"] = False
                        rec_b["stale_reason"] = "像元可读性校验失败，禁止作为可信缓存"
                        jobs.cache_put(rec_b)
                plan = jobs.build_asset_plan(
                    indices, prod, cached=_verified_cache(), version=version,
                    quality_kind=quality_kind, dest_root=_download_root(), fmt=fmt)
                metrics["pixel_check"] = {
                    "source": "cache_first_register", "ok": False,
                    "missing": px["missing"], "unreadable": px["unreadable"],
                    "bands": px["bands"]}
            else:
                for b in need_bands:
                    p = (scene.get("bands") or {}).get(b)
                    meta = next((x for x in px["bands"] if x.get("band") == b), None)
                    _cache_band_record(scene, prod, source, version, bounds, b, p,
                                       trust=True, pixel_verified=True,
                                       pixel_meta=meta)
                plan = jobs.build_asset_plan(
                    indices, prod, cached=_verified_cache(), version=version,
                    quality_kind=quality_kind, dest_root=_download_root(), fmt=fmt)
                metrics["pixel_check"] = {
                    "source": "cache_first_register", "ok": True,
                    "bands": px["bands"]}
        if not plan.get("need_download"):
            metrics["cached"] = True
            metrics["download_completed"] = False
            metrics["verified_for_indices"] = True
            return {"ok": True, "scene_id": scene.get("scene_id"),
                    "scene": scene, "plan": plan, "downloads": metrics,
                    "skipped_reason": "资产已缓存且校验通过（无新增下载）"}

    root = _download_root()
    before = _dir_snapshot(root)
    args = {"fmt": fmt, "dest_root": root}
    if source == "landsat":
        args["product_name"] = pname
    if need_re:
        args["need_red_edge"] = True
    job = jobs.DownloadJob(source, args, str(pid))
    need_bytes = int(plan.get("estimated_bytes") or 0) if plan.get("need_download") else 0
    job.run(retry=2, space_required=need_bytes)
    metrics["requests"] = max(1, len([h for h in job.history
                                      if h.get("action") in ("success",)
                                      or str(h.get("action", "")).startswith("fail_attempt")]))
    if job.state != "done":
        return {"ok": False, "error": job.error or f"下载失败（{job.state}）",
                "plan": plan, "downloads": metrics,
                "product_id": pid}
    after = _dir_snapshot(root)
    changed = []
    for p, sz in after.items():
        if before.get(p) != sz:
            changed.append(p)
    metrics["added_files"] = len(changed)
    metrics["added_bytes"] = sum(max(0, after[p] - int(before.get(p) or 0))
                                 for p in changed)
    metrics["added_paths"] = changed[:200]
    res = job.result if isinstance(job.result, dict) else {}
    scene = _find_scene(sid=res.get("scene_id"), product_id=pid, name=pname or res.get("name"))
    if not scene:
        return {"ok": False, "error": "下载完成但未找到已登记场景",
                "plan": plan, "downloads": metrics, "product_id": pid}
    # V03/R3-01：下载任务返回 done 仅表示传输结束；发布/返回成功前必须重新核对
    # 必要波段是否齐全且像元数据块可解码（分块读取），并确认摘要已按新文件刷新。
    metrics["download_completed"] = True
    metrics["verified_for_indices"] = False
    px = _check_scene_bands_detail(scene, need_bands)
    missing_after, unreadable_after = px["missing"], px["unreadable"]
    metrics["pixel_check"] = {"source": "download", "ok": not (
        missing_after or unreadable_after), "bands": px["bands"]}
    if missing_after or unreadable_after:
        # 不把未核实的文件标为可信：不写 trust=True，保留/记录实际观测摘要待核
        _sync_scene_assets(scene, prod, source, version, bounds, trust=False)
        plan_bad = jobs.build_asset_plan(
            indices, prod, cached=_verified_cache(), version=version,
            quality_kind=quality_kind, dest_root=_download_root(), fmt=fmt)
        return {"ok": False,
                "error": (f"下载完成但必要波段不可用于本次指数计算："
                          f"缺失 {missing_after or '无'}；不可读 {unreadable_after or '无'}"),
                "scene_id": scene.get("scene_id"), "scene": scene,
                "plan": plan_bad, "downloads": metrics, "product_id": pid,
                "missing_bands": missing_after, "unreadable_bands": unreadable_after,
                "pixel_check": px["bands"]}
    # 必要波段全部存在且像元可读后，才允许把新来源校验值写入可信摘要
    _sync_scene_assets(scene, prod, source, version, bounds, trust=True,
                       pixel_verified=True,
                       pixel_meta={"window": PIXEL_CHECK_WINDOW, "bands": px["bands"]})
    plan_after = jobs.build_asset_plan(
        indices, prod, cached=_verified_cache(), version=version,
        quality_kind=quality_kind, dest_root=_download_root(), fmt=fmt)
    still = list(plan_after.get("need_download") or [])
    if still:
        return {"ok": False,
                "error": f"下载完成后资产核验仍存在待补齐项：{'、'.join(map(str, still))}",
                "scene_id": scene.get("scene_id"), "scene": scene,
                "plan": plan_after, "downloads": metrics, "product_id": pid,
                "missing_bands": still, "unreadable_bands": []}
    metrics["verified_for_indices"] = True
    return {"ok": True, "scene_id": scene.get("scene_id"), "scene": scene,
            "plan": plan_after, "downloads": metrics}


def _mosaic_products(ctx: dict, tiles: list, cfg: dict) -> dict:
    """多景统一网格拼接：逐景取资产 → coverage.mosaic_scenes → 登记合成场景。"""
    import numpy as np
    import rasterio
    from rasterio.transform import Affine
    from . import coverage as cov_mod
    run = ctx["run"]
    downloaded, reports, total = [], [], {"requests": 0, "added_files": 0,
                                          "added_bytes": 0, "added_paths": []}
    for t in tiles:
        if not isinstance(t, dict):
            continue
        r = _ensure_product_assets(ctx, t, cfg)
        if not r.get("ok"):
            reports.append({"product_id": t.get("id") or t.get("product_id"),
                            "error": r.get("error")})
            continue
        sc = r.get("scene") or {}
        d = r.get("downloads") or {}
        for k in ("requests", "added_files", "added_bytes"):
            total[k] += int(d.get(k) or 0)
        total["added_paths"].extend(d.get("added_paths") or [])
        downloaded.append({"product_id": t.get("id") or t.get("product_id"),
                           "date": sc.get("date") or t.get("date"),
                           "scene": sc, "quality": t.get("score", 0)})
    if len(downloaded) < 2:
        return {"ok": False, "error": "拼接需要至少 2 景可用影像",
                "tiles_report": reports, "downloads": total}
    first_scene = downloaded[0]["scene"]
    bands = {}
    for b in (first_scene.get("bands") or {}):
        tile_list = []
        for d in downloaded:
            p = (d["scene"].get("bands") or {}).get(b)
            if p and os.path.isfile(p):
                tile_list.append({"product_id": d["product_id"], "date": d["date"],
                                  "path": p, "quality": d["quality"]})
        if len(tile_list) >= 1:
            bands[b] = tile_list
    any_band = next(iter(bands.values()))
    with rasterio.open(any_band[0]["path"]) as ds:
        grid = {"transform": ds.transform, "width": ds.width, "height": ds.height,
                "crs": ds.crs, "nodata": -9999}
    out_dir = os.path.join(_download_root(), "mosaic",
                           f"MOSAIC_{run['run_id']}_{os.urandom(2).hex()}")
    os.makedirs(out_dir, exist_ok=True)
    out_bands, mosaic_reports = {}, []
    for b, tile_list in bands.items():
        res = cov_mod.mosaic_scenes(
            tile_list, grid,
            allow_cross_date=bool(cfg.get("allow_cross_date")),
            overlap_policy=cfg.get("overlap_policy", "best_quality"))
        arr = res.get("out_array")
        if arr is None:
            return {"ok": False, "error": (res.get("report") or {}).get("reason")
                    or "拼接被拒绝", "mosaic_report": res.get("report"),
                    "downloads": total}
        out_path = os.path.join(out_dir, f"{b}.tif")
        with rasterio.open(out_path, "w", driver="GTiff", width=grid["width"],
                           height=grid["height"], count=1, dtype="float32",
                           crs=grid["crs"], transform=grid["transform"],
                           nodata=-9999) as dst:
            dst.write(arr.astype("float32"), 1)
        out_bands[b] = out_path
        mosaic_reports.append({"band": b, "report": res.get("report")})
    sid = f"MOSAIC_{run['run_id']}"
    scene = {
        "scene_id": sid, "name": sid,
        "source": cfg.get("source") or first_scene.get("source") or "sentinel",
        "date": max(str(d.get("date") or "") for d in downloaded),
        "cloud": None, "root": out_dir, "bands": out_bands,
        "has_thermal": "st" in out_bands, "mosaic": True,
        "mosaic_members": [d["product_id"] for d in downloaded],
    }
    from .config import update_scenes
    update_scenes(lambda rows: [s for s in rows if s.get("scene_id") != sid] + [scene])
    return {"ok": True, "scene_id": sid, "scene": scene,
            "mosaic": mosaic_reports, "downloads": total,
            "members": scene["mosaic_members"], "plan": {"mosaic": True}}


def _replacement_policy(run: dict) -> tuple[bool, int]:
    """替补开关与剩余次数：run_flow 的质量/下载阶段与本适配器共用同一口径。"""
    pol = run.get("policy") or {}
    enabled = pol.get("candidate_replace", True) is not False
    max_n = int(pol.get("max_replace", 3) or 0)
    return enabled, max(0, max_n)


def _mark_candidates_consumed(run: dict, ctx: dict, sel: dict,
                              chosen: dict | None, consumed: int) -> None:
    """V02：把本次下载阶段已尝试/选中的候选同步回运行记录与 select 输出。

    下载与质检阶段共用同一替补额度：已用候选从 alternatives 移除、替换次数
    累加到 run.replace_count、select 步骤输出持久化落盘，随后质检失败或断点
    恢复时不会再次消耗同一候选。
    """
    if consumed <= 0:
        return
    alts = list(sel.get("alternatives") or [])
    sel["alternatives"] = alts[consumed:]
    if chosen:
        sel["product"] = chosen
    sel["replaced"] = int(sel.get("replaced") or 0) + consumed
    run["replace_count"] = int(run.get("replace_count") or 0) + consumed
    ctx.setdefault("outputs", {})["select"] = sel
    for st in run.get("steps") or []:
        if st.get("step") == "select":
            st["outputs"] = copy.deepcopy(sel)
            if chosen:
                st["note"] = ("候选替换：改用 "
                              f"{chosen.get('name') or chosen.get('id') or chosen.get('product_id')}")


def _adapter_download(ctx: dict) -> dict:
    """默认下载：资产计划 → 缓存核验 → 差量补齐 → 实际下载；失败按备选替补。

    - 已缓存且资产校验通过：不发起新请求（requests/added_files/added_bytes 均为 0）；
    - 缺波段/损坏/需红边：真实执行 DownloadJob，记录本次新增文件/字节/请求；
    - 主候选失败或质量不合格时按 select 的候选顺序替补（jobs.choose_fallback 语义）；
    - N04：替补开关/次数与 run_flow 一致；关闭或零次时只尝试主景；
    - 配置/候选声明多景拼接时走 coverage.mosaic_scenes 拼接并登记合成场景。
    """
    run = ctx["run"]
    cfg = run.get("config") or {}
    sel = ctx["outputs"].get("select") or {}
    product = sel.get("product") or {}
    if not product:
        return {"missing": True, "reason": "优选阶段无可用产品"}
    tiles = sel.get("tiles") or product.get("tiles") or cfg.get("mosaic_tiles")
    if tiles and (sel.get("mosaic") or cfg.get("mosaic") or product.get("tiles")):
        out = _mosaic_products(ctx, list(tiles), cfg)
        if out.get("ok"):
            out["cached"] = not bool((out.get("downloads") or {}).get("added_files"))
            return out
        return {"error": out.get("error") or "拼接失败", "mosaic_report": out}

    enabled, max_n = _replacement_policy(run)
    used = int(run.get("replace_count") or 0)
    budget = max(0, max_n - used) if enabled else 0
    cands = [product]
    if budget > 0:
        cands += [x for x in (sel.get("alternatives") or [])
                  if x and x is not product][:budget]
    rejected = {}
    tried = []
    for i, cand in enumerate(cands):
        pid = cand.get("product_id") or cand.get("id") or cand.get("name")
        out = _ensure_product_assets(ctx, cand, cfg)
        tried.append({"product_id": pid, "ok": bool(out.get("ok")),
                      "error": out.get("error")})
        if out.get("ok"):
            downloads = out.get("downloads") or {}
            # V02：替补成功后立即同步已用候选与剩余额度（下载/质检共用）
            if i > 0:
                _mark_candidates_consumed(run, ctx, sel, cand, i)
            used_after = used + i
            res = {
                "scene_id": out.get("scene_id"),
                "cached": bool(downloads.get("cached")),
                "plan": out.get("plan") or {},
                "downloads": downloads,
                "fallback_used": len(tried) > 1,
                "replacements": tried[:-1],
                "skipped_reason": out.get("skipped_reason") or "",
                "product_id": pid,
                "replacement_policy": {"enabled": enabled, "max": max_n,
                                       "used_before": used, "budget": budget,
                                       "used_after": used_after,
                                       "remaining": max(0, max_n - used_after),
                                       "selected_product_id": pid,
                                       "candidates_tried": [t.get("product_id") for t in tried]},
            }
            return res
        rejected[pid] = out.get("error") or "下载失败"
    # 全部候选失败：同步已消耗的替补次数，避免质检/恢复阶段重复尝试同一候选
    consumed = len(cands) - 1
    if consumed > 0:
        _mark_candidates_consumed(run, ctx, sel, None, consumed)
    # 全部候选失败：按 choose_fallback 给出明确处置（达上限记缺测不造值）
    from .downloader import jobs
    dec = jobs.choose_fallback(cands, rejected)
    if dec.get("action") == "fallback" and dec.get("candidate"):
        # 理论上不会到这里（已在循环内尝试），保留结构一致性
        return {"error": "备选调度异常：候选未执行", "fallback": dec}
    used_after = used + max(0, consumed)
    return {"error": "全部候选下载失败：" + "；".join(
        f"{k}: {v}" for k, v in list(rejected.items())[:3]),
        "fallback": dec, "tried": tried,
        "replacement_policy": {"enabled": enabled, "max": max_n,
                               "used_before": used, "budget": budget,
                               "used_after": used_after,
                               "remaining": max(0, max_n - used_after),
                               "selected_product_id": None,
                               "candidates_tried": [t.get("product_id") for t in tried]}}


def _adapter_quality(ctx: dict) -> dict:
    """矿区质检：按项目边界统计矿区有效/云影比例（不只看整景云量）。

    从场景的 SCL（哨兵）/QA（Landsat）质量波段按真实矿界统计；缺质量波段时
    退回整景元数据预估并标注 verified=False，绝不把未知填成 0 云；无法判定则报错。
    """
    run = ctx["run"]
    cfg = run.get("config") or {}
    dl = ctx["outputs"].get("download") or {}
    sid = dl.get("scene_id")
    scene = _find_scene(sid=sid) if sid else None
    if scene is None:
        return {"error": f"质量复核无法执行：场景库中无该场景（{sid}）"}
    from . import selection as sel
    clip = cfg.get("clip") or {}
    gj = clip.get("geojson") if isinstance(clip, dict) else clip
    if not gj and cfg.get("bbox"):
        x1, y1, x2, y2 = [float(v) for v in cfg["bbox"]]
        gj = {"type": "Polygon", "coordinates": [[
            [x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]]]}
    bands = scene.get("bands") or {}
    q = None
    kind = None
    path = None
    if bands.get("scl") and os.path.isfile(bands["scl"]):
        path, kind = bands["scl"], "scl"
    elif bands.get("qa") and os.path.isfile(bands["qa"]):
        path, kind = bands["qa"], "qa"
    if path and gj:
        q = sel.mine_boundary_quality(path, gj, kind=kind)
    if not (isinstance(q, dict) and q.get("verified")):
        q = sel.quality_from_metadata(scene)
    max_cloud = float(cfg.get("max_cloud", 20))
    min_eff = float(cfg.get("min_effective_pct", max(0.0, 100.0 - max_cloud)))
    if q.get("verified"):
        ok = (float(q.get("cloud_shadow_union_pct") or 0) <= max_cloud
              and float(q.get("effective_pct") or 0) >= min_eff)
        basis = f"矿区实测（{kind}）"
    else:
        cloud = q.get("cloud_pct")
        if cloud is None:
            return {"error": "矿区质量复核无法判定：场景缺质量波段（SCL/QA）与元数据云量",
                    "quality": q}
        ok = float(cloud) <= max_cloud
        basis = "整景元数据预估（矿内质量未实测）"
    if not ok:
        return {"error": (f"矿区质量复核未通过（{basis}）：矿界内云影 "
                          f"{q.get('cloud_shadow_union_pct')}%（阈值 {max_cloud}%），"
                          f"有效率 {q.get('effective_pct')}%（阈值 {min_eff}%）"),
                "quality": q}
    return {"passed": True, "verified": bool(q.get("verified")),
            "basis": basis, "quality": q,
            "thresholds": {"max_cloud": max_cloud, "min_effective_pct": min_eff}}


def _adapter_process(ctx: dict) -> dict:
    """默认计算：复用 run_indices（独立运行目录 + 校验发布 + 模板参数快照）。

    逐指数子项状态保留；任一必选指数失败时整步失败（不得报全部成功）。
    """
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
        return {"skip": True, "reason": "未配置待计算指数", "continue": False}
    from .indices.pipeline import run_indices
    params = run.get("params") or cfg.get("params") or {}
    res = run_indices([sid], indices, cfg.get("bbox"), cfg.get("gopts"),
                      params, cfg.get("clip"), False, None,
                      project_id=run.get("project_id"),
                      run_id=run.get("run_id"))
    out = []
    scene_row = _find_scene(sid=sid) or {}
    scene_date = str(scene_row.get("date") or scene_row.get("datetime") or "")[:10]
    for r in res or []:
        if isinstance(r, dict):
            keys = ("index", "scene_id", "scene_date", "tif", "out_dir", "preview",
                    "class_preview", "error", "stats", "run_id",
                    "version_dir", "manifest_digest", "params", "warnings",
                    "quality")
            row = {k: r.get(k) for k in keys if k in r}
            if not row.get("scene_date") and scene_date:
                row["scene_date"] = scene_date
            out.append(row)
    ok = [r for r in out if not r.get("error")]
    failed = [r for r in out if r.get("error")]
    if not out:
        return {"error": "计算无返回"}
    if failed:
        names = ", ".join(str(r.get("index") or r.get("scene_id")) for r in failed[:5])
        return {"error": f"必选指数计算失败 {len(failed)} 项（{names}）："
                         f"{failed[0].get('error')}",
                "ok": len(ok), "failed": len(failed),
                "failed_items": failed, "results": out,
                "sub_status": [{"index": r.get("index"),
                                "status": "failed" if r.get("error") else "success",
                                "error": r.get("error") or ""} for r in out]}
    return {"results": out, "ok": len(ok), "failed": 0,
            "sub_status": [{"index": r.get("index"), "status": "success",
                            "tif": r.get("tif"),
                            "run_id": r.get("run_id"),
                            "version_dir": r.get("version_dir")}
                           for r in ok]}


def _reproject_zones_to_profile(zones: list, profile: dict):
    """R4-03：把项目分区/边界几何（默认 EPSG:4326）投影到成果栅格 CRS 后再栅格化。

    v15_zone_statistics / v15_detect_changes 的 rasterize_zone 直接使用 profile 的
    transform（米制 UTM），传入 WGS84 经纬度几何会被烧成空掩膜：真矿区流程出现
    valid_pixels=0 的分区统计与 0 图斑。此处在不修改原始 zones 的前提下返回投影副本。
    """
    import numpy as np
    from shapely.geometry import shape as _shape
    rc = (profile or {}).get("crs")
    raster_crs_txt = (rc.to_string() if hasattr(rc, "to_string")
                      else (str(rc).strip() if rc else ""))
    info = {"raster_crs": raster_crs_txt or None, "total": len(zones or []),
            "reprojected": 0, "copied": 0, "errors": []}
    out = []
    if not raster_crs_txt:
        return [dict(z) for z in (zones or [])], info
    try:
        from pyproj import CRS as _CRS, Transformer as _Tr
        from shapely import transform as _shp_tr
        dst = _CRS.from_user_input(raster_crs_txt)
    except Exception as e:
        info["errors"].append(f"栅格 CRS 无法识别：{e}")
        return [dict(z) for z in (zones or [])], info
    for z in zones or []:
        zz = dict(z)
        g = z.get("geometry")
        if g is None and isinstance(z.get("geojson"), dict):
            g = _shape(z["geojson"])
        if g is None or getattr(g, "is_empty", True):
            out.append(zz)
            continue
        try:
            src = _CRS.from_user_input(z.get("crs") or "EPSG:4326")
            if not src.equals(dst):
                tr = _Tr.from_crs(src, dst, always_xy=True)

                def _fn(coords, _tr=tr):
                    x, y = _tr.transform(coords[:, 0], coords[:, 1])
                    return np.column_stack([x, y])

                g2 = _shp_tr(g, _fn)
                if g2 is not None and not g2.is_empty:
                    g = g2
                    info["reprojected"] += 1
            zz["geometry"] = g
            zz["crs"] = raster_crs_txt
            info["copied"] += 1
        except Exception as e:
            info["errors"].append(f"{z.get('zone_id')}: {type(e).__name__}: {e}")
            zz["geometry"] = g
        out.append(zz)
    return out, info


def _project_zone_rows(run: dict, cfg: dict):
    """取项目分区（带完整几何）；项目未配置分区时用监测边界作为单区并记录来源。"""
    from shapely.geometry import shape as _shape, box as _box
    zones = []
    try:
        from . import projects as projects_mod
        for z in projects_mod.list_zones(run["project_id"], active_only=True):
            gj = z.get("geojson")
            if not gj:
                continue
            zcrs = (z.get("crs") or (((gj.get("crs") or {}).get("properties") or {}).get("name")
                                      if isinstance(gj, dict) else None))
            zones.append({"zone_id": z.get("zone_id"),
                          "zone_name": z.get("name"),
                          "land_type": z.get("type"),
                          "version": z.get("version"),
                          "crs": zcrs or "EPSG:4326",
                          "geometry": _shape(gj)})
    except Exception:
        zones = []
    if zones:
        return zones, "project_zones"
    clip = cfg.get("clip") or {}
    gj = clip.get("geojson") if isinstance(clip, dict) else None
    if gj:
        zones.append({"zone_id": "boundary",
                      "zone_name": clip.get("name") or "监测范围",
                      "land_type": "监测范围", "crs": "EPSG:4326",
                      "geometry": _shape(gj)})
        return zones, "boundary"
    bbox = cfg.get("bbox")
    if bbox:
        zones.append({"zone_id": "boundary", "zone_name": "监测范围",
                      "land_type": "监测范围", "crs": "EPSG:4326",
                      "geometry": _box(*bbox)})
        return zones, "bbox"
    return [], "none"


def _read_tif_result(tif: str):
    import numpy as np
    import rasterio
    with rasterio.open(tif) as ds:
        arr = ds.read(1).astype("float32")
        if ds.nodata is not None:
            arr[arr == ds.nodata] = np.nan
        prof = {"transform": ds.transform, "height": ds.height,
                "width": ds.width, "crs": ds.crs}
    return arr, prof


def _align_arrays(arr_a, prof_a, arr_b, prof_b):
    """把 b 对齐到 a 网格并返回共同对齐后的 (a_crop, b_on_a, prof)。"""
    from .indices import pipeline
    if (arr_a.shape == arr_b.shape
            and tuple(prof_a["transform"])[:6] == tuple(prof_b["transform"])[:6]
            and prof_a.get("crs") == prof_b.get("crs")):
        return arr_a, arr_b, dict(prof_a)
    return pipeline._align_pair(arr_a, prof_a, arr_b, prof_b)


def _period_end(run: dict) -> str:
    """期次观测结束日（ISO 日期，便于跨期/乱序/跨年按时间比较）。

    以期次字符串为准（config.period_window 在部分旧记录里未随期次更新，不可靠）。
    """
    period = run.get("period")
    cycle = run.get("cycle") or "monthly"
    try:
        from . import flow_config as fc
        return str(fc.period_window(period, cycle)["end"])[:10]
    except Exception:
        pw = (run.get("config") or {}).get("period_window") or {}
        return str(pw.get("end") or period or "")


def _run_approved(run: dict) -> bool:
    """该运行的报告是否已复核确认（同期多版本以批准版本优先）。

    V01 修复：确认动作更新的是报告版本库（flow_reports），运行快照里的 report
    步骤输出仍停留在创建草稿时的 draft 状态。这里改为按「报告 ↔ 运行」关联
    （report_id / created_by_run / payload.run_id）查询实际批准状态；确认新版本后
    新版本同样为已批准，由调用方按运行序号优先选择，旧报告与下游已选基期保持可追溯。
    """
    rid = None
    for st in run.get("steps") or []:
        if st.get("step") != "report":
            continue
        o = st.get("outputs") or {}
        if isinstance(o, dict):
            if o.get("report_id"):
                rid = o.get("report_id")
            if o.get("is_confirmed") or o.get("status") == "confirmed":
                return True
    if run.get("approved"):
        return True
    try:
        from . import flow_reports as fr
        if rid:
            try:
                if fr.get_report(rid).get("status") == "confirmed":
                    return True
            except Exception:
                pass
        rows = fr.list_reports(project_id=run.get("project_id"), status="confirmed")
        for rec in rows:
            if str(rec.get("created_by_run") or "") == str(run.get("run_id") or ""):
                return True
            if str((rec.get("payload") or {}).get("run_id") or "") == str(run.get("run_id") or ""):
                return True
    except Exception:
        pass
    return False


def _params_sig(run: dict) -> str:
    """指数计算参数指纹（仅用于可比性判断，缺失参数视为可比）。"""
    p = run.get("params")
    if not isinstance(p, dict) or not p:
        return ""
    try:
        return json.dumps(p, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return repr(sorted(p.items()))


def _run_comparable(a: dict, b: dict) -> bool:
    """周期与指数参数可比的成果才能作为对比基期。"""
    if str(a.get("cycle") or "monthly") != str(b.get("cycle") or "monthly"):
        return False
    ta = a.get("template") or {}
    tb = b.get("template") or {}
    if ta.get("id") and tb.get("id") and str(ta.get("id")) != str(tb.get("id")):
        return False
    sa, sb = _params_sig(a), _params_sig(b)
    if sa and sb and sa != sb:
        return False
    return True


def _previous_run_with_results(run: dict):
    """选对比基期：仅更早、周期/参数可比、带有效成果的运行；按观测时间取最近一期。

    N01 修复：旧实现把候选按运行序号排序取最后一条，补跑历史月份时 3 月会被当成
    2 月的上一期。现在先严格筛掉不早于本期、周期或参数不可比的成果，再按观测结束日
    排序取最近的更早一期；同一期多次重算时以复核批准版本优先、其次运行序号。
    返回 (prev_run, prev_results)，无更早成果返回 (None, None) 以明确缺测。
    """
    rows = list_runs(project_id=run.get("project_id"))
    cur_end = _period_end(run)
    cands = []
    for r in rows:
        if r.get("run_id") == run.get("run_id") or r.get("period") == run.get("period"):
            continue
        if r.get("status") not in ("success", "partial"):
            continue
        if not _run_comparable(run, r):
            continue
        r_end = _period_end(r)
        if not r_end or not cur_end or r_end >= cur_end:
            continue
        proc = None
        for st in r.get("steps") or []:
            if st.get("step") == "process" and st.get("status") == "success":
                proc = st.get("outputs") or {}
        results = [x for x in (proc or {}).get("results") or []
                   if x.get("tif") and os.path.isfile(x.get("tif"))]
        if not results:
            continue
        cands.append((r, results))
    if not cands:
        return None, None
    # 观测时间最近 → 已批准版本优先 → 运行序号（同期多版本可复现）
    cands.sort(key=lambda x: (_period_end(x[0]),
                              1 if _run_approved(x[0]) else 0,
                              int(x[0].get("seq") or 0)))
    return cands[-1]


def _baseline_provenance(run: dict, prev: dict | None,
                         cur_results: list, prev_results: list | None) -> dict:
    """记录基期与目标期的运行号、实际成像日与边界版本（可审计）。"""
    cur_scenes = sorted({str(x.get("scene_date"))[:10] for x in cur_results
                         if x.get("scene_date")})
    prev_scenes = sorted({str(x.get("scene_date"))[:10] for x in (prev_results or [])
                          if x.get("scene_date")})
    return {
        "target_run_id": run.get("run_id"), "target_period": run.get("period"),
        "target_period_end": _period_end(run),
        "target_imaging_dates": cur_scenes,
        "target_boundary_version": (run.get("config") or {}).get("boundary_version"),
        "target_boundary_retrospective": bool(
            (run.get("config") or {}).get("boundary_retrospective")),
        "baseline_run_id": (prev or {}).get("run_id"),
        "baseline_period": (prev or {}).get("period"),
        "baseline_period_end": _period_end(prev) if prev else "",
        "baseline_imaging_dates": prev_scenes,
        "baseline_boundary_version": ((prev or {}).get("config") or {}).get("boundary_version"),
        "baseline_boundary_retrospective": bool(
            ((prev or {}).get("config") or {}).get("boundary_retrospective")),
    }


def _adapter_stats(ctx: dict) -> dict:
    """分区统计：读取本次计算成果，按项目分区（或边界）统计并导出表格。"""
    import numpy as np
    run = ctx["run"]
    cfg = run.get("config") or {}
    proc = ctx["outputs"].get("process") or {}
    results = [r for r in proc.get("results") or []
               if r.get("tif") and os.path.isfile(r.get("tif"))]
    if not results:
        return {"error": "预处理与指数步骤无成果，分区统计无法执行"}
    zones, zsrc = _project_zone_rows(run, cfg)
    if not zones:
        return {"error": "项目未配置分区且缺少边界，分区统计无法执行"}
    from . import mining
    from . import mine_stats as ms
    arrays, meta, prof0 = {}, {}, None
    prof_by_key = {}
    for r in results:
        idx = str(r.get("index"))
        arr, prof = _read_tif_result(r["tif"])
        key = (str(run["period"]), idx)
        arrays[key] = arr
        prof_by_key[key] = prof
        if prof0 is None:
            prof0 = prof
        meta[key] = {"formula": r.get("params") or {},
                     "scene_id": r.get("scene_id"),
                     "run_id": run["run_id"], "tif": r.get("tif"),
                     "quality": "ok"}
    # 同一期多指数统一到首指数网格
    from .indices.utils import align_to_grid
    order = list(arrays)
    first = order[0]
    for k in order[1:]:
        p = prof_by_key[k]
        if arrays[k].shape != arrays[first].shape or p["transform"] != prof0["transform"]:
            arrays[k] = align_to_grid(
                arrays[k], p["transform"], prof0["transform"],
                (int(prof0["height"]), int(prof0["width"])),
                fill=np.nan, resampling="bilinear")
    common = None
    if len(arrays) > 1:
        common = np.logical_and.reduce([np.isfinite(a) for a in arrays.values()])
    # R4-03：分区几何投影到成果栅格 CRS 后再栅格化统计（真矿区 UTM 网格）
    zones_grid, zones_proj = _reproject_zones_to_profile(zones, prof0)
    try:
        report = mining.v15_zone_statistics(
            arrays, prof0, zones_grid, unit="m2", project=run.get("project_id"),
            batch=run["run_id"], stats_meta=meta, common_valid=common,
            all_touched=False)
    except Exception as e:
        return {"error": f"分区统计失败：{type(e).__name__}: {e}"}
    summary = ms.summarize_zones(report, mode="exclusive")
    out_dir = os.path.join(config.get_results_root(), "mining", "flow",
                           run["run_id"])
    os.makedirs(out_dir, exist_ok=True)
    files = {}
    jp = os.path.join(out_dir, f"zone_stats_{run['period']}.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"report": report, "summary": summary},
                  f, ensure_ascii=False, indent=2, default=str)
    files["json"] = jp
    records = report.get("records") or []
    if records:
        cp = os.path.join(out_dir, f"zone_stats_{run['period']}.csv")
        keys = list(records[0].keys())
        with open(cp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(keys)
            for row in records:
                w.writerow([row.get(k) for k in keys])
        files["csv"] = cp
    # 复垦评价：有上一期成果时按分区生成评价摘要（缺对照/序列如实标注不可计算）
    reclam = []
    _params_snap = None
    try:
        from .params_snapshot import resolve_params_snapshot as _resolve_snap
        _params_snap, _ = _resolve_snap(
            run.get("project_id"),
            request_params=(run.get("params") or cfg.get("params") or {}),
            indices=["FVC", "BSI"], gopts=cfg.get("gopts") or {},
            project_params={}, source_label="flow_run")
    except Exception as _e:
        logger.warning("flow 复垦参数快照生成失败：%s", _e)
    try:
        prev, prev_results = _previous_run_with_results(run)
        if prev:
            cur_map = {str(r.get("index")): r for r in results}
            prev_map = {str(r.get("index")): r for r in prev_results}
            if "FVC" in cur_map and "FVC" in prev_map:
                need = [i for i in ("FVC", "BSI") if i in cur_map and i in prev_map]
                cur_arrs, prev_arrs = {}, {}
                ok_align = True
                for i in need:
                    ca, cp = _read_tif_result(cur_map[i]["tif"])
                    pa, pp = _read_tif_result(prev_map[i]["tif"])
                    ca2, pa2, p2 = _align_arrays(ca, cp, pa, pp)
                    if cur_arrs and ca2.shape != next(iter(cur_arrs.values())).shape:
                        ok_align = False
                        break
                    cur_arrs[i] = ca2
                    prev_arrs[i] = pa2
                    prof0 = p2
                if ok_align and "FVC" in cur_arrs:
                    for z in zones:
                        # R4-02：项目分区（WGS84）投影到成果网格坐标系后再做复垦掩膜与指标，导出记录同一口径
                        zg = z.get("geometry")
                        zg_proj, zg_reproj, zg_mask_px = zg, False, None
                        _rc = prof0.get("crs")
                        raster_crs_txt = (_rc.to_string() if hasattr(_rc, "to_string")
                                          else (str(_rc).strip() if _rc else ""))
                        if zg is not None and raster_crs_txt:
                            try:
                                from pyproj import CRS as _CRS, Transformer as _Tr
                                from shapely import transform as _shp_tr
                                _src = _CRS.from_user_input("EPSG:4326")
                                _dst = _CRS.from_user_input(raster_crs_txt)
                                if not _src.equals(_dst):
                                    _tr = _Tr.from_crs(_src, _dst, always_xy=True)

                                    def _fn(coords, _tr=_tr):
                                        x, y = _tr.transform(coords[:, 0], coords[:, 1])
                                        return np.column_stack([x, y])

                                    zg_proj = _shp_tr(zg, _fn)
                                    zg_reproj = True
                            except Exception:
                                zg_proj, zg_reproj = zg, False
                        if zg_proj is not None:
                            try:
                                zg_mask_px = int(ms.rasterize_zone({"geometry": zg_proj}, prof0).sum())
                            except Exception:
                                zg_mask_px = None
                        parcel = {
                            "parcel_id": z.get("zone_id"),
                            "project": run.get("project_id"),
                            "zone_id": z.get("zone_id"),
                            "name": z.get("zone_name"),
                            "before": {"date": prev.get("period"),
                                       "arrays": dict(prev_arrs)},
                            "current": {"date": run.get("period"),
                                        "arrays": dict(cur_arrs)},
                            "geometry": zg_proj,
                            "scope": {"mode": "zone", "zone_id": z.get("zone_id"),
                                      "geometry_source": "zone_geometry",
                                      "geometry_crs": "EPSG:4326" if zg is not None else None,
                                      "raster_crs": raster_crs_txt or None,
                                      "reprojected": bool(zg_reproj),
                                      "mask_pixels": zg_mask_px},
                        }
                        try:
                            rep = mining.v15_reclamation(parcel, prof0)
                            inds = rep.get("indicators") or {}
                            reclam.append({
                                "parcel_id": z.get("zone_id"),
                                "project": run.get("project_id"),
                                "zone_id": z.get("zone_id"),
                                "name": z.get("zone_name"),
                                "scope_mode": "zone",
                                "scope": {"mode": "zone", "zone_id": z.get("zone_id"),
                                          "geometry_source": "zone_geometry",
                                          "geometry_crs": "EPSG:4326" if zg is not None else None,
                                          "raster_crs": raster_crs_txt or None,
                                          "reprojected": bool(zg_reproj),
                                          "mask_pixels": zg_mask_px},
                                "before_period": prev.get("period"),
                                "current_period": run.get("period"),
                                "indicators": {k: {"value": v.get("value"),
                                                   "quality_label": v.get("quality_label"),
                                                   "reason": v.get("reason"),
                                                   "computed": v.get("computed")}
                                               for k, v in inds.items()},
                                "params_snapshot": _params_snap,
                                "params_version": (_params_snap or {}).get("version"),
                                "fvc_method": (_params_snap or {}).get("method"),
                                "status": rep.get("status"),
                            })
                        except Exception as e:
                            reclam.append({"parcel_id": z.get("zone_id"),
                                           "error": str(e)})
    except Exception as e:
        reclam.append({"error": f"复垦评价摘要生成失败：{e}"})
    from .config import load_scenes
    out = {
        "report": report, "summary": summary, "files": files,
        "zones_source": zsrc,
        "zones_projection": zones_proj,
        "zones": [{"zone_id": z.get("zone_id"),
                   "zone_name": z.get("zone_name")} for z in zones],
        "zone_count": len(zones), "record_count": len(records),
        "common_valid_pct": (round(float(common.mean()) * 100, 2)
                             if common is not None else 100.0),
        "params_snapshot": _params_snap,
        "reclamation": reclam,
        "sub_status": [{"zone_id": r.get("zone_id"),
                        "land_type": r.get("land_type"),
                        "status": "empty" if r.get("empty_reason") else "ok",
                        "effective_denominator": r.get("effective_denominator")}
                       for r in records],
    }
    return out


def _patches_jsonable(patches: list) -> list:
    from shapely.geometry import mapping as _mapping
    out = []
    for p in patches or []:
        item = dict(p)
        g = item.pop("_geom", None)
        if g is not None and item.get("geometry") is None:
            try:
                item["geometry"] = _mapping(g)
            except Exception:
                item["geometry"] = None
        out.append(item)
    return out


def _adapter_patches(ctx: dict) -> dict:
    """图斑提取：当前期 vs 上一期运行成果（共同网格/共同有效区），保存与导出。"""
    import numpy as np
    run = ctx["run"]
    cfg = run.get("config") or {}
    proc = ctx["outputs"].get("process") or {}
    cur_results = [r for r in proc.get("results") or []
                   if r.get("tif") and os.path.isfile(r.get("tif"))]
    if not cur_results:
        return {"error": "预处理与指数步骤无成果，图斑提取无法执行"}
    prev, prev_results = _previous_run_with_results(run)
    if not prev:
        return {"skip": True, "continue": True,
                "reason": "无更早可比期次成果（无上一期），图斑缺少对比基准（跳过不计成功）",
                "count": 0, "patches": [],
                "baseline_provenance": _baseline_provenance(run, None, cur_results, None)}
    cur_map = {str(r.get("index")): r for r in cur_results}
    prev_map = {str(r.get("index")): r for r in prev_results}
    common_idx = [i for i in cur_map if i in prev_map]
    if not common_idx:
        return {"skip": True, "continue": True,
                "reason": "与上一期运行无共同指数，图斑提取跳过（不计成功）",
                "count": 0, "patches": []}
    before, after, prof0 = {}, {}, None
    for idx in common_idx:
        ca, cp = _read_tif_result(cur_map[idx]["tif"])
        pa, pp = _read_tif_result(prev_map[idx]["tif"])
        ca2, pa2, p2 = _align_arrays(ca, cp, pa, pp)
        if prof0 is None:
            prof0 = p2
        elif ca2.shape != next(iter(after.values())).shape:
            from .indices.utils import align_to_grid
            ca2 = align_to_grid(ca2, p2["transform"], prof0["transform"],
                                (int(prof0["height"]), int(prof0["width"])),
                                fill=np.nan, resampling="bilinear")
            pa2 = align_to_grid(pa2, p2["transform"], prof0["transform"],
                                (int(prof0["height"]), int(prof0["width"])),
                                fill=np.nan, resampling="bilinear")
        after[idx] = ca2
        before[idx] = pa2
    zones, zsrc = _project_zone_rows(run, cfg)
    # R4-03：分区几何投影到图斑栅格 CRS；否则 WGS84 几何在 UTM 网格上被烧成空掩膜
    zones_grid, zones_proj = _reproject_zones_to_profile(zones, prof0)
    from . import mining
    from . import mine_patches
    out_dir = os.path.join(config.get_results_root(), "mining", "flow",
                           run["run_id"], "patches")
    os.makedirs(out_dir, exist_ok=True)
    # N05：把两期标签传给检测，使图斑带真实出现日期并绑定“项目+两期+规则版本+几何”，
    # 不再用空日期+取整质心生成跨期可复用的编号。
    periods = [str(prev.get("period") or ""), str(run.get("period") or "")]
    try:
        res = mining.v15_detect_changes(
            before, after, prof0, zones=zones_grid or None,
            config=cfg.get("patch_config"), project=run.get("project_id"),
            batch=run["run_id"], out_dir=out_dir, periods=periods)
    except Exception as e:
        return {"error": f"图斑提取失败：{type(e).__name__}: {e}"}
    patches = res.get("patches") or []
    # N05：新期图斑不得继承其它期次的复核。合并只在同一证据（项目+两期+规则版本+
    # 几何质心）完全一致时保留复核；空日期的旧结果须人工核对，绝不批量继承。
    try:
        patches = mine_patches.merge_stored_reviews(patches)
    except Exception:
        pass
    files = {}
    if patches:
        try:
            paths = mine_patches.export_patches(
                patches, prof0, out_dir,
                basename=f"patches_{str(run.get('period')).replace('/', '_')}",
                formats=("gpkg", "csv"))
            files.update(paths or {})
        except Exception:
            try:
                paths = mine_patches.export_patches(
                    patches, prof0, out_dir,
                    basename=f"patches_{str(run.get('period')).replace('/', '_')}",
                    formats=("csv",))
                files.update(paths or {})
            except Exception as e:
                files["export_error"] = str(e)
    jp = os.path.join(out_dir, f"patches_{str(run.get('period')).replace('/', '_')}.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"patches": _patches_jsonable(patches),
                   "rule_summary": res.get("rule_summary"),
                   "baseline_provenance": _baseline_provenance(run, prev, cur_results, prev_results),
                   "disclaimer": res.get("disclaimer")},
                  f, ensure_ascii=False, indent=2, default=str)
    files["json"] = jp
    t = prof0.get("transform")
    profile_out = {"height": prof0.get("height"), "width": prof0.get("width"),
                   "crs": str(prof0.get("crs") or ""),
                   "transform": [float(t.a), float(t.b), float(t.c),
                                 float(t.d), float(t.e), float(t.f)]}
    return {"patches": _patches_jsonable(patches), "count": len(patches),
            "files": files, "profile": profile_out, "zones_source": zsrc,
            "zones_projection": zones_proj,
            "previous_run_id": prev["run_id"], "previous_period": prev["period"],
            "baseline_provenance": _baseline_provenance(run, prev, cur_results, prev_results),
            "rule_summary": res.get("rule_summary"),
            "disclaimer": res.get("disclaimer"),
            "sub_status": [{"rule": k,
                            "count": int((v or {}).get("patches",
                                                       (v or {}).get("count", 0)) or 0),
                            "trial": (v or {}).get("trial"),
                            "excluded_reasons": (v or {}).get("excluded_reasons")}
                           for k, v in (res.get("rule_summary") or {}).items()]}


def _adapter_report(ctx: dict) -> dict:
    """默认生成待复核报告：汇总本次运行真实成果（路径/运行号/摘要/下载链接）。"""
    run = ctx["run"]
    from . import flow_reports
    proc = ctx["outputs"].get("process") or {}
    stats_out = ctx["outputs"].get("stats") or {}
    patches_out = ctx["outputs"].get("patches") or {}
    indices = {}
    for r in proc.get("results") or []:
        if not r.get("index"):
            continue
        idx = r["index"]
        scene = r.get("scene_id")
        ver_id = r.get("run_id") or run["run_id"]
        base_url = (f"/api/download-result/{scene}/{idx}?run_id={ver_id}"
                    if scene else None)
        # R3-02：原始/分类/预览分别独立下载，均绑定不可变运行版本与清单
        indices[idx] = {
            "index": idx,
            "tif": r.get("tif"), "scene_id": scene,
            "run_id": ver_id, "version_dir": r.get("version_dir"),
            "manifest_digest": r.get("manifest_digest"),
            "stats": r.get("stats"),
            "download_url": base_url,
            "download_urls": ({
                "original": base_url,
                "class": base_url + "&kind=class",
                "preview": base_url + "&kind=preview",
            } if base_url else None),
            "status": "failed" if r.get("error") else "success",
        }
    files = {}
    files.update(stats_out.get("files") or {})
    files.update(patches_out.get("files") or {})
    payload = {
        "indices": indices,
        "params": run.get("params") or {},
        "params_snapshot": stats_out.get("params_snapshot"),
        "patches": patches_out.get("patches") or [],
        "areas": stats_out.get("summary") or {},
        "zone_records": stats_out.get("report", {}).get("records") if isinstance(
            stats_out.get("report"), dict) else [],
        "reclamation": stats_out.get("reclamation") or [],
        "files": files,
        "run_id": run["run_id"],
        "baseline_provenance": patches_out.get("baseline_provenance"),
        "period_window": (run.get("config") or {}).get("period_window"),
        "template": run.get("template"),
        "notes": f"自动运行 {run['run_id']} 生成待复核版（期次 {run['period']}）",
    }
    rep = flow_reports.create_draft(
        run["project_id"], run["period"], payload,
        run_id=run["run_id"], template=run.get("template"),
        note=payload["notes"])
    return {"report_id": rep["report_id"], "version": rep["version"],
            "status": rep["status"], "files": files,
            "artifacts": len(indices) + len(patches_out.get("patches") or [])}


DEFAULT_ADAPTERS = {
    "budget": _adapter_budget,
    "search": _adapter_search,
    "select": _adapter_select,
    "download": _adapter_download,
    "quality": _adapter_quality,
    "process": _adapter_process,
    "stats": _adapter_stats,
    "patches": _adapter_patches,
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
                # V02：以下载/质检阶段已同步的 replace_count 为基数累加，
                # 避免覆盖下载阶段已消耗的替补次数
                replaced = int(run.get("replace_count") or 0) + 1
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
    enabled, max_n = _replacement_policy(run)
    if not enabled:
        return False
    used = int(run.get("replace_count") or 0)
    if used >= max_n:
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
