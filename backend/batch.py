"""批处理编排（V1.4 / M04-05）

- 批对象包含多条子项，每条子项按「项目 / 期间 / 场景 / 指数 / 公式」记录状态
  （pending -> running -> success / failed / skipped / cancelled），含重试次数、耗时与错误原因；
- 支持多年度、多项目排队：单后台工作线程按 FIFO 串行消费批次队列；
- 支持取消（未执行项置 cancelled，不再发起新项）、失败子项重试（只重跑 failed 项，
  成功项及其已发布产物不动）、全部导出（CSV + JSON）；
- 逐项执行由 runner 注入：默认 runner 复用 indices.pipeline.run_indices（单景单指数），
  测试可传确定性 runner。
- 持久化 data/batches.json（原子落盘）。
"""
from __future__ import annotations

import copy
import csv
import json
import logging
import os
import queue
import threading
import time
from datetime import datetime

LOG = logging.getLogger("rs-system.batch")

from . import config
from .indices import registry

BATCHES_PATH = os.path.join(config.DATA_DIR, "batches.json")
_LOCK = threading.RLock()

ITEM_STATUSES = ("pending", "running", "success", "failed", "skipped", "cancelled")
BATCH_STATUS_LABEL = {
    "queued": "排队中", "running": "执行中", "done": "全部成功",
    "partial_success": "部分成功", "failed": "全部失败",
    "cancelled": "已取消", "skipped": "全部跳过",
}


class BatchError(ValueError):
    """批处理参数或状态错误。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_batch_id() -> str:
    return "b_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + os.urandom(2).hex()


# ---------------- 存储 ----------------
def _empty_store() -> dict:
    return {"version": 1, "batches": {}}


def _load_unlocked() -> dict:
    if not os.path.exists(BATCHES_PATH):
        return _empty_store()
    try:
        with open(BATCHES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("batches"), dict):
            return _empty_store()
        base = _empty_store()
        base.update(data)
        return base
    except Exception:
        return _empty_store()


def _save_unlocked(store: dict) -> None:
    """D03：原子落盘。独立临时文件 + 有限重试，规避 Windows 文件占用。

    占用根因：固定 ``batches.json.tmp`` 被并发写者/杀毒索引短暂占用，
    ``os.replace(tmp, BATCHES_PATH)`` 抛 WinError 5 / PermissionError。
    修复：每次写独立临时文件（PID+线程+随机），仅对占用类错误有限重试；
    永久失败清理临时文件并抛出**原始异常**，旧 batches.json 保持完整。
    """
    import random
    os.makedirs(os.path.dirname(BATCHES_PATH) or ".", exist_ok=True)
    payload = json.dumps(store, ensure_ascii=False, indent=2)
    retries = max(0, int(os.environ.get("RS_BATCH_SAVE_RETRIES", "4")))
    delay = 0.05
    last_exc = None
    for attempt in range(retries + 1):
        tmp = (f"{BATCHES_PATH}.{os.getpid()}.{threading.get_ident()}."
               f"{time.time_ns()}.{random.randint(0, 9999)}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, BATCHES_PATH)
            return
        except (PermissionError, OSError) as e:
            # 仅占用类错误重试；其余（如磁盘满）立即保留原始错误
            locked = isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32, 33)
            last_exc = e
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            if not locked or attempt >= retries:
                break
            time.sleep(delay * (2 ** attempt))
    LOG.error("批处理状态保存失败（已重试 %d 次），旧记录保持不变：%s",
              retries, last_exc)
    # 保留原始异常类型与信息，不包装、不吞掉
    raise last_exc


# ---------------- 子项规范化 ----------------
def _resolve_index(name: str) -> str | None:
    s = str(name or "").strip()
    if not s:
        return None
    if s in registry.SPECS:
        return s
    up = s.upper()
    if up in registry.SPECS:
        return up
    return registry.search_entry(up) or registry.search_entry(s)


def _norm_formula_id(index: str, params: dict) -> str:
    fk = params.get("formula")
    if fk:
        return str(fk)
    spec = registry.SPECS.get(index) or {}
    return str(spec.get("formula_id") or "")


def _norm_item(raw: dict, seq: int) -> dict:
    if not isinstance(raw, dict):
        raise BatchError(f"第 {seq} 条子项不是对象")
    idx = _resolve_index(raw.get("index") or raw.get("index_name") or "")
    if not idx:
        raise BatchError(f"第 {seq} 条子项指数非法：{raw.get('index')!r}")
    params = dict(raw.get("params") or {})
    if raw.get("formula_id") and "formula" not in params:
        params["formula"] = raw["formula_id"]
    try:
        entry = registry.output_name(idx, params)
    except Exception:
        entry = idx
    return {
        "item_id": raw.get("item_id") or f"i_{seq:04d}",
        "project_id": raw.get("project_id"),
        "period": raw.get("period"),
        "scene_id": (str(raw.get("scene_id")).strip()
                     if raw.get("scene_id") is not None else None),
        "index": idx,
        "formula_id": _norm_formula_id(idx, params),
        "entry": entry,
        "params": params,
        "status": "pending",
        "error": "",
        "attempts": 0,
        "started_at": None,
        "finished_at": None,
        "duration_s": None,
        "result": None,
    }


def expand_items(projects=None, periods=None, indices=None, *,
                 scenes_by_period=None, formula=None, params=None) -> list:
    """按 项目 × 期间 × 场景 × 指数 展开子项（支持多年度、多项目）。

    periods 元素可为 "2023" / "2023-06" / {"period": "2023-06", "scenes": [...]}；
    scenes_by_period: {"2023-06": [{"scene_id": "S1"}, "S2"]}。
    """
    projs = projects or [None]
    pers = periods or [None]
    out = []
    for p in projs:
        pid = p.get("project_id") if isinstance(p, dict) else p
        for per in pers:
            if isinstance(per, dict):
                per_id = per.get("period")
                sc = per.get("scenes")
            else:
                per_id = str(per) if per is not None else None
                sc = None
            if not sc and scenes_by_period:
                sc = scenes_by_period.get(per_id)
            sc = sc or [None]
            for s in sc:
                sid = s.get("scene_id") if isinstance(s, dict) else s
                for idx in indices or []:
                    item = {"project_id": pid, "period": per_id,
                            "scene_id": sid, "index": idx}
                    p2 = dict((params or {}).get(idx) or {})
                    fk = (formula or {}).get(idx)
                    if fk:
                        p2["formula"] = fk
                    if p2:
                        item["params"] = p2
                    out.append(item)
    return out


# ---------------- 状态与进度 ----------------
def batch_progress(batch: dict) -> dict:
    items = batch.get("items") or []
    counts = {k: 0 for k in ITEM_STATUSES}
    for it in items:
        st = it.get("status")
        if st in counts:
            counts[st] += 1
    total = len(items)
    done = counts["success"] + counts["failed"] + counts["skipped"] + counts["cancelled"]
    return {
        "total": total,
        "pending": counts["pending"],
        "running": counts["running"],
        "success": counts["success"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "cancelled": counts["cancelled"],
        "done": done,
        "remaining": total - done,
        "percent": round(done * 100.0 / total, 1) if total else 0.0,
    }


def _recompute_status(batch: dict) -> str:
    sts = [it.get("status") for it in (batch.get("items") or [])]
    if "pending" in sts or "running" in sts:
        return "running" if ("running" in sts or batch.get("started_at")) else "queued"
    if batch.get("cancel_requested") and "cancelled" in sts:
        return "cancelled"
    succ, fail, skip = sts.count("success"), sts.count("failed"), sts.count("skipped")
    if fail and succ:
        return "partial_success"
    if fail:
        return "failed"
    if succ:
        return "done"
    if skip:
        return "skipped"
    return "failed"


def _decorate(batch: dict) -> dict:
    out = copy.deepcopy(batch)
    out["progress"] = batch_progress(batch)
    out["status_label"] = BATCH_STATUS_LABEL.get(batch.get("status"), batch.get("status"))
    return out


# ---------------- 创建 / 查询 ----------------
def create_batch(items=None, *, name: str = "", project_id: str | None = None,
                 meta: dict | None = None, template: dict | None = None,
                 projects=None, periods=None, indices=None,
                 scenes_by_period=None, formula=None, params=None) -> dict:
    """创建批对象（初始全部 pending）。items 与 (projects/periods/indices) 二选一。"""
    if items is None:
        if not indices:
            raise BatchError("批处理至少指定一个指数（indices）")
        items = expand_items(projects, periods, indices,
                             scenes_by_period=scenes_by_period,
                             formula=formula, params=params)
    if not isinstance(items, (list, tuple)) or not items:
        raise BatchError("批处理子项不能为空")
    norm = [_norm_item(it, i + 1) for i, it in enumerate(items)]
    # item_id 去重
    seen = set()
    for it in norm:
        base = it["item_id"]
        k = base
        n = 2
        while k in seen:
            k = f"{base}_{n}"
            n += 1
        it["item_id"] = k
        seen.add(k)
    bid = _new_batch_id()
    now = _now()
    batch = {
        "batch_id": bid,
        "name": name or f"批处理 {now}",
        "project_id": project_id,
        "template": copy.deepcopy(template),
        "meta": copy.deepcopy(meta or {}),
        "status": "queued",
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "finished_at": None,
        "cancel_requested": False,
        "in_queue": False,
        "retries": [],
        "items": norm,
    }
    with _LOCK:
        store = _load_unlocked()
        store["batches"][bid] = batch
        _save_unlocked(store)
    return _decorate(batch)


def get_batch(batch_id: str) -> dict:
    with _LOCK:
        store = _load_unlocked()
    b = store["batches"].get(str(batch_id))
    if not b:
        raise BatchError(f"批处理不存在：{batch_id}")
    return b


def batch_view(batch_id: str) -> dict:
    """带 progress / status_label 的批对象视图。"""
    return _decorate(get_batch(batch_id))


def list_batches(project_id: str | None = None,
                 status: str | None = None) -> list:
    with _LOCK:
        store = _load_unlocked()
    items = sorted(store["batches"].values(),
                   key=lambda x: (x.get("created_at") or "", x.get("batch_id") or ""),
                   reverse=True)
    if project_id:
        items = [b for b in items if b.get("project_id") == project_id]
    if status:
        items = [b for b in items if b.get("status") == status]
    return [_decorate(b) for b in items]


def queue_status() -> list:
    """当前执行队列中的批（in_queue=True 或 running），用于多项目排队可见。"""
    with _LOCK:
        store = _load_unlocked()
    rows = []
    for b in store["batches"].values():
        if b.get("in_queue") or b.get("status") == "running":
            rows.append({"batch_id": b["batch_id"], "name": b.get("name"),
                         "project_id": b.get("project_id"),
                         "status": b.get("status"),
                         "in_queue": bool(b.get("in_queue")),
                         "progress": batch_progress(b)})
    rows.sort(key=lambda x: x.get("batch_id") or "")
    return rows


# ---------------- 执行 ----------------
_DEFAULT_RUNNER = {"fn": None}


def set_runner(fn) -> None:
    """注入默认单项执行器：fn(item) -> dict（含 error 视为失败）。"""
    _DEFAULT_RUNNER["fn"] = fn


def _builtin_runner(item: dict) -> dict:
    """默认单项执行器：单景单指数同步计算，复用 run_indices 主链路。"""
    from .indices.pipeline import run_indices
    idx = item["index"]
    res = run_indices([item["scene_id"]], [idx],
                      params={idx: item.get("params") or {}})
    if not isinstance(res, list) or not res:
        return {"error": "计算无返回"}
    r = res[0]
    if r.get("error"):
        return {"error": str(r.get("error"))}
    return r


_RESULT_KEYS = ("tif", "out_dir", "preview", "class_preview", "index", "scene_id",
                "stats_path", "hist_id")


def _trim_result(out: dict) -> dict:
    return {k: out[k] for k in _RESULT_KEYS if k in out and
            isinstance(out[k], (str, int, float, bool, type(None)))}


def _write_batch(batch: dict) -> None:
    """写回批对象；若期间被 cancel_batch 改过，保留取消标志与已标 cancelled 的子项。"""
    with _LOCK:
        store = _load_unlocked()
        old = store["batches"].get(batch["batch_id"])
        if old:
            if old.get("cancel_requested"):
                batch["cancel_requested"] = True
            old_items = {it["item_id"]: it for it in old.get("items") or []}
            for it in batch.get("items") or []:
                oi = old_items.get(it["item_id"])
                if (oi and oi.get("status") == "cancelled"
                        and it.get("status") == "pending"):
                    it["status"] = "cancelled"
                    it["finished_at"] = oi.get("finished_at") or _now()
                    it["error"] = oi.get("error") or "批次已取消"
        store["batches"][batch["batch_id"]] = batch
        _save_unlocked(store)


def run_batch_sync(batch_id: str, runner=None) -> dict:
    """同步执行批次中所有 pending 项（供后台 worker、重试与测试直接调用）。"""
    runner = runner or _DEFAULT_RUNNER["fn"] or _builtin_runner
    batch = get_batch(batch_id)
    if batch.get("cancel_requested"):
        now = _now()
        for it in batch["items"]:
            if it.get("status") == "pending":
                it["status"] = "cancelled"
                it["finished_at"] = now
                it["error"] = it.get("error") or "批次已取消"
        batch["status"] = "cancelled"
        batch["in_queue"] = False
        batch["finished_at"] = batch.get("finished_at") or now
        _write_batch(batch)
        return _decorate(batch)
    batch["status"] = "running"
    batch["started_at"] = batch.get("started_at") or _now()
    batch["updated_at"] = _now()
    _write_batch(batch)

    for item in batch["items"]:
        if item.get("status") != "pending":
            continue
        if batch.get("cancel_requested"):
            item["status"] = "cancelled"
            item["finished_at"] = _now()
            continue
        item["status"] = "running"
        item["started_at"] = _now()
        item["attempts"] = int(item.get("attempts") or 0) + 1
        item["error"] = ""
        batch["updated_at"] = item["started_at"]
        _write_batch(batch)
        t0 = time.time()
        try:
            out = runner(item)
            if not isinstance(out, dict):
                out = {"error": f"执行器返回格式非法：{type(out).__name__}"}
            if out.get("error"):
                item["status"] = "failed"
                item["error"] = str(out.get("error"))
                item["result"] = None
            else:
                item["status"] = "success"
                item["error"] = ""
                item["result"] = _trim_result(out)
                if out.get("index"):
                    # 记录实际产出入口（公式变体可能落到独立入口名）
                    item["entry"] = str(out.get("index"))
        except Exception as e:      # 执行器异常一律记为该子项失败，不中断批次
            item["status"] = "failed"
            item["error"] = f"{type(e).__name__}: {e}"
            item["result"] = None
        item["finished_at"] = _now()
        item["duration_s"] = round(time.time() - t0, 3)
        batch["updated_at"] = item["finished_at"]
        _write_batch(batch)

    batch["status"] = _recompute_status(batch)
    batch["in_queue"] = False
    if batch["status"] in ("done", "partial_success", "failed", "cancelled", "skipped"):
        batch["finished_at"] = _now()
    batch["updated_at"] = _now()
    _write_batch(batch)
    return _decorate(batch)


_QUEUE: "queue.Queue" = queue.Queue()
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = {"v": False}
_EXEC_ORDER: list = []


def _worker_loop() -> None:
    while True:
        batch_id, runner = _QUEUE.get()
        try:
            _EXEC_ORDER.append(batch_id)
            run_batch_sync(batch_id, runner)
        except Exception as e:
            # 不静默吞掉异常：记录批次号与异常日志，并把卡在 running/queued 的批次
            # 明确标为 failed，避免 wait_batch 一直等待到超时（队列超时根因防护）。
            LOG.exception("批处理后背执行异常：batch_id=%s error=%s", batch_id, e)
            try:
                b = get_batch(batch_id)
                if b.get("status") in ("queued", "running"):
                    b["status"] = "failed"
                    b["in_queue"] = False
                    b["error"] = f"工作线程异常：{type(e).__name__}: {e}"
                    b["finished_at"] = _now()
                    b["updated_at"] = b["finished_at"]
                    _write_batch(b)
            except Exception:
                LOG.exception("标记失败批次时再次异常：batch_id=%s", batch_id)
        finally:
            _QUEUE.task_done()


def exec_order() -> list:
    """后台队列的实际执行顺序（测试与诊断用）。"""
    return list(_EXEC_ORDER)


def _ensure_worker() -> None:
    with _WORKER_LOCK:
        if _WORKER_STARTED["v"]:
            return
        t = threading.Thread(target=_worker_loop, name="rs-batch-worker", daemon=True)
        t.start()
        _WORKER_STARTED["v"] = True


def enqueue_batch(batch_id: str, runner=None) -> dict:
    """把批对象放入后台队列（多批 FIFO 串行，实现多项目排队）。"""
    batch = get_batch(batch_id)
    if batch.get("in_queue"):
        return _decorate(batch)
    batch["in_queue"] = True
    batch["cancel_requested"] = False
    batch["status"] = "queued"
    batch["updated_at"] = _now()
    _write_batch(batch)
    _ensure_worker()
    _QUEUE.put((batch["batch_id"], runner))
    return _decorate(batch)


def wait_batch(batch_id: str, timeout: float = 30.0) -> dict:
    """等待批对象退出 queued/running（测试与同步调用用）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        b = get_batch(batch_id)
        if b.get("status") not in ("queued", "running"):
            return _decorate(b)
        time.sleep(0.02)
    raise BatchError(f"等待批处理超时：{batch_id}")


# ---------------- 取消 / 重试 ----------------
def cancel_batch(batch_id: str) -> dict:
    """取消批：未执行项置 cancelled，执行中的项结束后不再推进。"""
    with _LOCK:
        store = _load_unlocked()
        batch = store["batches"].get(str(batch_id))
        if not batch:
            raise BatchError(f"批处理不存在：{batch_id}")
        batch["cancel_requested"] = True
        now = _now()
        for it in batch["items"]:
            if it.get("status") == "pending":
                it["status"] = "cancelled"
                it["finished_at"] = now
                it["error"] = "批次已取消"
        batch["status"] = _recompute_status(batch)
        if batch["status"] == "cancelled":
            batch["finished_at"] = batch.get("finished_at") or now
        batch["updated_at"] = now
        _save_unlocked(store)
    return _decorate(batch)


def retry_failed(batch_id: str, *, run: bool = False, runner=None) -> dict:
    """重试失败子项：只把 failed 项重置为 pending，成功项不重跑、不覆盖已发布文件。"""
    with _LOCK:
        store = _load_unlocked()
        batch = store["batches"].get(str(batch_id))
        if not batch:
            raise BatchError(f"批处理不存在：{batch_id}")
        retried = []
        for it in batch["items"]:
            if it.get("status") == "failed":
                it["status"] = "pending"
                it["error"] = ""
                it["started_at"] = None
                it["finished_at"] = None
                it["duration_s"] = None
                retried.append(it["item_id"])
        if not retried:
            out = _decorate(batch)
            out["requeued_count"] = 0
            return out
        now = _now()
        batch["cancel_requested"] = False
        batch["retries"].append({"at": now, "item_ids": retried, "count": len(retried)})
        batch["status"] = "queued"
        batch["finished_at"] = None
        batch["updated_at"] = now
        _save_unlocked(store)
    out = _decorate(get_batch(batch_id))
    out["requeued_count"] = len(retried)
    if run:
        out = enqueue_batch(batch_id, runner)
        out["requeued_count"] = len(retried)
    return out


# ---------------- 导出 ----------------
_ROW_FIELDS = ("batch_id", "batch_name", "project_id", "period", "scene_id",
               "index", "formula_id", "entry", "status", "error", "attempts",
               "started_at", "finished_at", "duration_s", "tif")


def batch_rows(batch_or_id) -> list:
    batch = get_batch(batch_or_id) if isinstance(batch_or_id, str) else batch_or_id
    rows = []
    for it in batch.get("items") or []:
        res = it.get("result") or {}
        rows.append({
            "batch_id": batch.get("batch_id"),
            "batch_name": batch.get("name"),
            "project_id": it.get("project_id") or "",
            "period": it.get("period") or "",
            "scene_id": it.get("scene_id") or "",
            "index": it.get("index") or "",
            "formula_id": it.get("formula_id") or "",
            "entry": it.get("entry") or "",
            "status": it.get("status") or "",
            "error": it.get("error") or "",
            "attempts": it.get("attempts", 0),
            "started_at": it.get("started_at") or "",
            "finished_at": it.get("finished_at") or "",
            "duration_s": it.get("duration_s") if it.get("duration_s") is not None else "",
            "tif": res.get("tif") or "",
        })
    return rows


def export_batch(batch_id: str, out_dir: str | None = None) -> dict:
    """导出批处理全部子项状态（CSV UTF-8 BOM + JSON），返回文件路径。"""
    batch = get_batch(batch_id)
    out_dir = out_dir or os.path.join(config.RESULTS_DIR, "batches")
    os.makedirs(out_dir, exist_ok=True)
    rows = batch_rows(batch)
    csv_path = os.path.join(out_dir, f"{batch['batch_id']}.csv")
    json_path = os.path.join(out_dir, f"{batch['batch_id']}.json")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(_ROW_FIELDS))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    payload = {
        "batch_id": batch["batch_id"], "name": batch.get("name"),
        "project_id": batch.get("project_id"),
        "status": batch.get("status"),
        "status_label": BATCH_STATUS_LABEL.get(batch.get("status")),
        "created_at": batch.get("created_at"),
        "finished_at": batch.get("finished_at"),
        "progress": batch_progress(batch),
        "retries": batch.get("retries") or [],
        "rows": rows,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return {"batch_id": batch["batch_id"], "csv": csv_path, "json": json_path,
            "rows": len(rows), "progress": batch_progress(batch)}
