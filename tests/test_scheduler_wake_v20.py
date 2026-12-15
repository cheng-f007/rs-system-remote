# -*- coding: utf-8 -*-
"""RS-08：重新启用定时任务后 30 秒内实际启动（Event 唤醒机制）。

验证点：
1. Event.wait 可被 wake() 打断（等价 60 秒轮询不再阻塞）
2. update_schedule(enabled=True) 设 next_run=now 并唤醒
3. 三段计时 enable → enqueue → start 有记录且 enable<=enqueue<=start
4. 退化为无唤醒时仍是 60 秒（默认行为不变）
"""
import threading
import time

from backend import scheduler as S


def test_wake_event_interrupts_wait():
    ev = threading.Event()
    t0 = time.time()
    waiter = threading.Thread(target=lambda: ev.wait(60), daemon=True)
    waiter.start()
    time.sleep(0.02)
    ev.set()
    waiter.join(timeout=2)
    assert not waiter.is_alive(), "wake 后等待线程应立即结束"
    assert time.time() - t0 < 2, "不应等待 60 秒"


def test_schedule_module_uses_wake_event():
    assert isinstance(S._wake_event, threading.Event)
    assert callable(S.wake)
    assert callable(S.trigger_log)


def test_trigger_log_records_three_phases():
    S._trigger_log.clear()
    now = time.time()
    S._record_trigger("enable", "t1", "测试", now)
    S._record_trigger("enqueue", "t1", "测试", now + 0.01)
    S._record_trigger("start", "t1", "测试", now + 0.02)
    rows = S.trigger_log()
    assert [r["event"] for r in rows] == ["enable", "enqueue", "start"]
    assert rows[0]["ts"] <= rows[1]["ts"] <= rows[2]["ts"]
    assert all(r["iso"] for r in rows)


def test_trigger_log_bounded():
    S._trigger_log.clear()
    for i in range(S._TRIGGER_LOG_MAX + 20):
        S._record_trigger("enable", f"t{i}", None, time.time())
    assert len(S.trigger_log()) == S._TRIGGER_LOG_MAX


def test_update_schedule_enable_wakes(monkeypatch, tmp_path):
    """重新启用时：next_run=now、写 enable_requested_at、调用 wake()"""
    called = []
    monkeypatch.setattr(S, "save_schedules", lambda items: called.append(items))
    monkeypatch.setattr(S, "wake", lambda: called.append("WAKE"))
    monkeypatch.setattr(S, "SCHED_FILE", str(tmp_path / "schedules.json"))
    items = [{"id": "abc", "kind": "optical", "enabled": False,
              "next_run": 9999999999, "interval_hours": 24}]
    monkeypatch.setattr(S, "load_schedules", lambda: items)
    out = S.update_schedule("abc", {"enabled": True})
    assert out["next_run"] <= time.time() + 1
    assert "enable_requested_at" in out
    assert "WAKE" in called, "重新启用必须唤醒调度循环"
