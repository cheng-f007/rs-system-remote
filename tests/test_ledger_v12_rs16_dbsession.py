"""RS-16 数据库连接：显式关闭 / 事务提交回滚 / 批量复用 / 高频耗时统计"""
import sqlite3
import time

import pytest

from backend import task_store

_REAL_CONNECT = sqlite3.connect  # 在 monkeypatch 前捕获，避免递归


class _TrackingConn:
    """代理真实连接，统计 open/close 次数，验证一一对应。"""

    def __init__(self, *a, **k):
        self._real = _REAL_CONNECT(*a, **k)
        _Tracker["opened"] += 1

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __setattr__(self, name, value):
        if name == "_real":
            object.__setattr__(self, name, value)
        else:
            setattr(self._real, name, value)

    def close(self):
        _Tracker["closed"] += 1
        return self._real.close()


_Tracker = {"opened": 0, "closed": 0}


def _task(i):
    return {"task_id": f"t{i}", "kind": "process", "payload": {"n": i},
            "status": "done", "progress": 1.0, "message": "", "result": None,
            "error": None, "created": time.time()}


def test_managed_commits_on_success_and_closes(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    task_store.init_db()
    with task_store._managed() as conn:
        conn.execute("INSERT INTO tasks (task_id,status) VALUES (?,?)", ("ok", "done"))
    assert task_store.get("ok")["status"] == "done"


def test_managed_rolls_back_on_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    task_store.init_db()
    with pytest.raises(ValueError):
        with task_store._managed() as conn:
            conn.execute("INSERT INTO tasks (task_id,status) VALUES (?,?)", ("bad", "done"))
            raise ValueError("boom")
    assert task_store.get("bad") is None, "异常应回滚"


def test_1000_reads_writes_no_leak(tmp_path, monkeypatch):
    """重复 1000 次读写：连接打开/关闭一一对应，无未关闭告警"""
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    _Tracker.update(opened=0, closed=0)
    monkeypatch.setattr(task_store.sqlite3, "connect", _TrackingConn)
    task_store.init_db()
    base_open = _Tracker["opened"]
    base_close = _Tracker["closed"]

    task_store.reset_write_stats()
    for i in range(1000):
        assert task_store.upsert(_task(i))
        assert task_store.get(f"t{i}")["task_id"] == f"t{i}"
    assert _Tracker["opened"] - base_open >= 2000
    assert _Tracker["opened"] == _Tracker["closed"], (
        f"打开 {_Tracker['opened']} / 关闭 {_Tracker['closed']} 应相等")

    st = task_store.write_stats()
    assert st["writes"] >= 1000
    assert st["total_ms"] >= 0 and st["max_ms"] >= 0


def test_upsert_many_reuses_single_connection(tmp_path, monkeypatch):
    """批量更新复用受控连接：1000 条只开 1 次连接"""
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    _Tracker.update(opened=0, closed=0)
    monkeypatch.setattr(task_store.sqlite3, "connect", _TrackingConn)
    task_store.init_db()
    task_store.reset_write_stats()
    base_open = _Tracker["opened"]

    assert task_store.upsert_many([_task(i) for i in range(1000)])
    assert _Tracker["opened"] - base_open == 1, "批量应复用单连接"
    assert len(task_store.all_tasks()) == 1000
    assert task_store.write_stats()["writes"] == 1000


def test_upsert_many_rolls_back_on_bad_item(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    task_store.init_db()
    bad = _task(0)
    bad["progress"] = "not-a-float"
    assert task_store.upsert_many([_task(1), bad]) is False
    assert task_store.get("t1") is None, "整批应回滚"


def test_write_stats_average(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "DB_PATH", str(tmp_path / "tasks.sqlite3"))
    task_store.init_db()
    task_store.reset_write_stats()
    for i in range(3):
        task_store.upsert(_task(i))
    st = task_store.write_stats()
    assert st["writes"] == 3
    assert st["avg_ms"] >= 0
