"""任务状态轻量持久层：SQLite + WAL，避免重启后任务完全丢失。

设计原则：
- 任务函数与参数（闭包）不可序列化，故只持久化可 JSON 化的状态快照；
- 重启时把 running/cancelling 标记为 interrupted，不自动重跑（避免重启风暴）；
- 内存中 _tasks 仍是唯一热路径，DB 只做同步镜像，失败不影响主流程。
"""
import contextlib
import json
import os
import sqlite3
import threading
import time

from .config import DATA_DIR

DB_PATH = os.path.join(DATA_DIR, "tasks.sqlite3")
_lock = threading.RLock()

_FIELDS = ("task_id", "kind", "payload", "status", "progress", "message",
           "result", "error", "created", "updated")

# RS-16：高频写库耗时统计（累计毫秒 / 次数 / 单次最大），供看板与诊断读取。
_write_stats = {"writes": 0, "total_ms": 0.0, "max_ms": 0.0}
_write_stats_lock = threading.Lock()


def _record_write(elapsed_ms: float, writes: int = 1) -> None:
    with _write_stats_lock:
        _write_stats["writes"] += writes
        _write_stats["total_ms"] += elapsed_ms
        if elapsed_ms > _write_stats["max_ms"]:
            _write_stats["max_ms"] = elapsed_ms


def write_stats() -> dict:
    """返回高频写库耗时快照（不修改内部状态）。"""
    with _write_stats_lock:
        snap = dict(_write_stats)
    snap["avg_ms"] = round(snap["total_ms"] / snap["writes"], 4) if snap["writes"] else 0.0
    snap["total_ms"] = round(snap["total_ms"], 3)
    snap["max_ms"] = round(snap["max_ms"], 3)
    return snap


def reset_write_stats() -> None:
    with _write_stats_lock:
        _write_stats["writes"] = 0
        _write_stats["total_ms"] = 0.0
        _write_stats["max_ms"] = 0.0


def _connect() -> sqlite3.Connection:
    """建立裸连接（保留旧签名，兼容外部直接调用）。请用 _managed() 处理事务。"""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@contextlib.contextmanager
def _managed():
    """受控连接上下文：成功提交 / 异常回滚 / 无论成败都关闭连接。

    sqlite3 的连接上下文管理器只负责提交或回滚，并不会关闭连接；高频读写时
    会累积文件句柄。这里显式管理生命周期，确保打开与关闭一一对应。
    """
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with _lock:
        with _managed() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    kind TEXT, payload TEXT, status TEXT,
                    progress REAL, message TEXT, result TEXT, error TEXT,
                    created REAL, updated REAL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")


def _dump(v) -> str | None:
    if v is None:
        return None
    return json.dumps(v, ensure_ascii=False, default=str)


_UPSERT_SQL = """
    INSERT INTO tasks (task_id, kind, payload, status, progress,
                       message, result, error, created, updated)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(task_id) DO UPDATE SET
        kind=excluded.kind, payload=excluded.payload,
        status=excluded.status, progress=excluded.progress,
        message=excluded.message, result=excluded.result,
        error=excluded.error, created=excluded.created,
        updated=excluded.updated
"""


def _task_values(task: dict) -> tuple:
    return (task.get("task_id"), task.get("kind"), _dump(task.get("payload")),
            task.get("status"), float(task.get("progress") or 0),
            task.get("message") or "", _dump(task.get("result")),
            task.get("error"), float(task.get("created") or time.time()),
            time.time())


def upsert(task: dict) -> bool:
    """写入任务镜像，返回是否成功落盘。

    调用方（如链式任务领取）需要据此判断内存标记是否已可靠持久化；
    单纯的任务运行不依赖返回值，写库失败仍不能影响主流程。
    """
    with _lock:
        t0 = time.perf_counter()
        try:
            with _managed() as conn:
                conn.execute(_UPSERT_SQL, _task_values(task))
            return True
        except Exception:
            return False  # 持久化失败不能影响任务运行，但需让调用方知晓
        finally:
            _record_write((time.perf_counter() - t0) * 1000.0)


def upsert_many(tasks: list) -> bool:
    """RS-16：批量写入复用单个受控连接与单事务，返回是否全部落盘成功。

    相比逐条 upsert，避免每条记录都建立/关闭一次连接；任一记录失败时整批回滚。
    """
    tasks = list(tasks or [])
    if not tasks:
        return True
    with _lock:
        t0 = time.perf_counter()
        try:
            with _managed() as conn:
                conn.executemany(_UPSERT_SQL, [_task_values(t) for t in tasks])
            return True
        except Exception:
            return False
        finally:
            _record_write((time.perf_counter() - t0) * 1000.0, writes=len(tasks))


def _row_to_dict(row) -> dict:
    d = dict(row)
    for k in ("payload", "result"):
        v = d.get(k)
        if v:
            try:
                d[k] = json.loads(v)
            except Exception:
                d[k] = None
        else:
            d[k] = None
    d.pop("updated", None)
    return d


def get(task_id: str) -> dict | None:
    with _lock:
        try:
            with _managed() as conn:
                row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                   (task_id,)).fetchone()
            return _row_to_dict(row) if row else None
        except Exception:
            return None


def all_tasks() -> list:
    with _lock:
        try:
            with _managed() as conn:
                rows = conn.execute("SELECT * FROM tasks ORDER BY created DESC").fetchall()
            return [_row_to_dict(r) for r in rows]
        except Exception:
            return []


def recover_interrupted() -> list:
    """启动时一次性把未完成 tasks 标为 interrupted，返回可展示的快照列表"""
    with _lock:
        t0 = time.perf_counter()
        try:
            with _managed() as conn:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status IN ('running','cancelling')"
                ).fetchall()
                for r in rows:
                    conn.execute(
                        "UPDATE tasks SET status='interrupted', error=?, updated=? "
                        "WHERE task_id=?",
                        ("服务重启导致任务中断，请在历史记录中重跑（不会自动重跑）",
                         time.time(), r["task_id"]))
            out = []
            for r in rows:
                d = _row_to_dict(r)
                d["status"] = "interrupted"
                d["error"] = "服务重启导致任务中断，请在历史记录中重跑（不会自动重跑）"
                out.append(d)
            return out
        except Exception:
            return []
        finally:
            _record_write((time.perf_counter() - t0) * 1000.0)


def delete(task_id: str) -> None:
    with _lock:
        t0 = time.perf_counter()
        try:
            with _managed() as conn:
                conn.execute("DELETE FROM tasks WHERE task_id=?", (task_id,))
        except Exception:
            pass
        finally:
            _record_write((time.perf_counter() - t0) * 1000.0)


def prune(max_keep: int = 200, max_age_s: float = 24 * 3600) -> None:
    with _lock:
        t0 = time.perf_counter()
        try:
            now = time.time()
            with _managed() as conn:
                conn.execute(
                    "DELETE FROM tasks WHERE status IN "
                    "('done','failed','cancelled','interrupted') AND created < ?",
                    (now - max_age_s,))
                conn.execute("""
                    DELETE FROM tasks WHERE task_id IN (
                        SELECT task_id FROM tasks WHERE status IN
                        ('done','failed','cancelled','interrupted')
                        ORDER BY created DESC LIMIT -1 OFFSET ?
                    )
                """, (max_keep,))
        except Exception:
            pass
        finally:
            _record_write((time.perf_counter() - t0) * 1000.0)
