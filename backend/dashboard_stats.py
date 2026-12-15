# -*- coding: utf-8 -*-
"""看板统计：统一口径的成功率与业务时区日统计（RS-12）。

问题背景
--------
原前端实现有两处偏差：
1. "今日新增"用 `new Date().toISOString().slice(0,10)`（UTC 日期）——
   北京时间 00:30 会被算到前一天（UTC 仍是 16:30），与用户认知不符；
2. 成功率用 `done/total`，把"取消/中断"也算进分子之外但仍在分母，
   且未区分终态与非终态，导致口径不一致。

本模块统一定义：
- 终态 = done / failed / cancelled / interrupted
- 非终态 = running / cancelling / pending（不进成功率分母）
- 成功率 = done / 终态数 × 100（取消、中断不计成功，也不从分母剔除）
- 日统计按业务时区（默认 UTC+8 北京时间），窗口与保留上限显式返回
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

TERMINAL = ("done", "failed", "cancelled", "interrupted")
NON_TERMINAL = ("running", "cancelling", "pending")
DEFAULT_TZ_OFFSET = 8          # 北京时间
DEFAULT_TREND_DAYS = 7
DEFAULT_MAX_DAYS = 400         # 趋势保留上限（超出部分不再统计，显式提示）


def _parse_created(value) -> datetime | None:
    """解析 created_at，兼容 'YYYY-MM-DD HH:MM:SS' 与 ISO 格式。"""
    if not value:
        return None
    s = str(value).strip()
    # 带时区的 ISO 必须先解析，否则 strptime 截取会丢掉 +08:00/Z 后缀，
    # 导致 business_day 的时区换算失效（UTC 16:30 会被误判为当日 16:30）。
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt
    except (ValueError, TypeError):
        pass
    s_naive = s.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s_naive[:19] if len(s_naive) >= 19 else s_naive, fmt)
        except ValueError:
            continue
    return None


def business_day(value, tz_offset: int = DEFAULT_TZ_OFFSET) -> str | None:
    """把时间戳按业务时区转为 'YYYY-MM-DD'。

     naive 字符串（如 history.json 的 '2026-12-14 14:45:26'）视为业务时区本地时间，
     直接取日期；带时区的 ISO 字符串先换算到业务时区再取日期。
    """
    dt = _parse_created(value)
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone(timedelta(hours=tz_offset)))
    return dt.strftime("%Y-%m-%d")


def compute_summary(items: list[dict], *, now: datetime | None = None,
                    tz_offset: int = DEFAULT_TZ_OFFSET,
                    trend_days: int = DEFAULT_TREND_DAYS,
                    max_days: int = DEFAULT_MAX_DAYS) -> dict:
    """按统一口径计算看板 KPI。

    参数：
        items: history 条目列表（含 status / created_at）
        now: 评价时刻（可注入做确定性测试）；naive 视为业务时区本地时间
        tz_offset: 业务时区相对 UTC 的小时偏移，默认 8（北京时间）
        trend_days: 趋势天数（默认近 7 日，含今日）
        max_days: 趋势保留上限

    返回：
        total / terminal / counts / success_rate / today_count / trend /
        timezone / window / truncated
    """
    now = now or datetime.now()
    counts = Counter(str(i.get("status") or "unknown") for i in items)
    terminal = sum(counts[s] for s in TERMINAL)
    done = counts["done"]
    success_rate = round(done / terminal * 100, 2) if terminal else 0.0

    today_str = now.strftime("%Y-%m-%d")
    today_count = 0
    day_counter: Counter[str] = Counter()
    for it in items:
        d = business_day(it.get("created_at"), tz_offset)
        if d:
            day_counter[d] += 1
            if d == today_str:
                today_count += 1

    trend = []
    for back in range(trend_days - 1, -1, -1):
        d = (now - timedelta(days=back)).strftime("%Y-%m-%d")
        trend.append({"date": d, "count": day_counter.get(d, 0)})

    return {
        "total": len(items),
        "terminal": terminal,
        "counts": {s: counts[s] for s in (*TERMINAL, *NON_TERMINAL)},
        "success_rate": success_rate,
        "today_count": today_count,
        "trend": trend,
        "timezone": f"UTC{tz_offset:+d}",
        "window": {"days": trend_days, "start": trend[0]["date"], "end": today_str},
        "truncated": len(day_counter) > max_days,
    }


# 供 app.py 直接使用的便捷封装
def dashboard_payload(history_items: list[dict], **kwargs) -> dict:
    """返回可序列化字典，字段命名与前端对齐。"""
    s = compute_summary(history_items, **kwargs)
    return {
        "kpi": {
            "history_total": s["total"],
            "terminal": s["terminal"],
            "success_rate": s["success_rate"],
            "today_count": s["today_count"],
            "counts": s["counts"],
        },
        "trend": s["trend"],
        "meta": {"timezone": s["timezone"], "window": s["window"],
                 "truncated": s["truncated"]},
    }
