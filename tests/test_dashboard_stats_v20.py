# -*- coding: utf-8 -*-
"""RS-12：看板成功率分母与业务时区日统计。

验收点（任务书原文）：
- 用四种终态及北京时间 00:30、07:59、08:00 测试
- 取消和中断不计作成功
- 当日新增与七日趋势一致
"""
from datetime import datetime

from backend.dashboard_stats import (business_day, compute_summary,
                                     dashboard_payload)


def test_business_timezone_beijing_boundary():
    """北京时间 00:30 与 07:59 应算当日，不能按 UTC 归到前一天。"""
    assert business_day("2026-12-15 00:30:00", 8) == "2026-12-15"
    assert business_day("2026-12-15 07:59:00", 8) == "2026-12-15"
    assert business_day("2026-12-15 08:00:00", 8) == "2026-12-15"


def test_business_timezone_utc_conversion():
    """带时区的 ISO 时间先换算到业务时区：UTC 16:30 → 北京次日 00:30。"""
    assert business_day("2026-12-14T16:30:00+00:00", 8) == "2026-12-15"
    assert business_day("2026-12-15T00:30:00+08:00", 8) == "2026-12-15"


def test_success_rate_four_terminal_states():
    """四种终态：done 算成功；failed/cancelled/interrupted 都不算。"""
    items = [
        {"status": "done", "created_at": "2026-12-15 00:30:00"},
        {"status": "failed", "created_at": "2026-12-15 07:59:00"},
        {"status": "cancelled", "created_at": "2026-12-15 08:00:00"},
        {"status": "interrupted", "created_at": "2026-12-14 23:59:00"},
    ]
    s = compute_summary(items, now=datetime(2026, 12, 15, 10, 0), tz_offset=8)
    assert s["terminal"] == 4
    assert s["counts"]["done"] == 1
    assert s["success_rate"] == 25.0, "只有 done 计成功，分母为全部四种终态"


def test_non_terminal_not_in_denominator():
    """running/cancelling/pending 不进成功率分母。"""
    items = [
        {"status": "done", "created_at": "2026-12-15 09:00:00"},
        {"status": "running", "created_at": "2026-12-15 09:01:00"},
        {"status": "cancelling", "created_at": "2026-12-15 09:02:00"},
    ]
    s = compute_summary(items, now=datetime(2026, 12, 15, 10, 0))
    assert s["terminal"] == 1
    assert s["success_rate"] == 100.0
    assert s["counts"]["running"] == 1


def test_today_count_and_trend_consistency():
    """00:30 与 07:59 都计今日；7 日趋势合计包含今日计数。"""
    items = [
        {"status": "done", "created_at": "2026-12-15 00:30:00"},
        {"status": "done", "created_at": "2026-12-15 07:59:00"},
        {"status": "failed", "created_at": "2026-12-14 23:59:00"},
    ]
    s = compute_summary(items, now=datetime(2026, 12, 15, 8, 0), tz_offset=8)
    assert s["today_count"] == 2
    assert len(s["trend"]) == 7
    assert s["trend"][-1] == {"date": "2026-12-15", "count": 2}
    assert s["trend"][-2] == {"date": "2026-12-14", "count": 1}
    assert s["window"]["end"] == "2026-12-15"


def test_empty_history_no_division():
    s = compute_summary([], now=datetime(2026, 12, 15, 8, 0))
    assert s["total"] == 0
    assert s["success_rate"] == 0.0
    assert all(d["count"] == 0 for d in s["trend"])


def test_payload_shape():
    items = [{"status": "done", "created_at": "2026-12-15 08:00:00"}]
    p = dashboard_payload(items, now=datetime(2026, 12, 15, 9, 0))
    assert p["kpi"]["success_rate"] == 100.0
    assert p["kpi"]["today_count"] == 1
    assert p["meta"]["timezone"] == "UTC+8"
    assert p["meta"]["window"]["end"] == "2026-12-15"
