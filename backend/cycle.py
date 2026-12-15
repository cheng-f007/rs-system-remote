"""周期计算（V2.0 / M09-01）

纯函数模块：给定周期配置、业务时区与基准时间，算下一次执行时间、未来 N 次预览、
期次键与停机漏跑期次。调度器 scheduler.py 与接口层共用本模块，避免口径漂移。

支持周期：
  daily / 3day / weekly / monthly / quarterly / yearly / custom(每 N 天)
业务时区缺省 Asia/Shanghai（UTC+8）。monthly/quarterly/yearly 的“日”超出当月天数时
取该月最后一天（2 月 28/29），但原设定日不丢：下个月仍按原设定日计算（不永久降级）。
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone

CYCLES = ("interval", "daily", "3day", "weekly", "monthly", "quarterly",
          "yearly", "custom")

_FALLBACK_TZ = {
    "Asia/Shanghai": timezone(timedelta(hours=8)),
    "Asia/Chongqing": timezone(timedelta(hours=8)),
    "Asia/Tokyo": timezone(timedelta(hours=9)),
    "UTC": timezone.utc,
    "Etc/UTC": timezone.utc,
}

DEFAULT_TZ = "Asia/Shanghai"
_ANCHOR_3DAY = date(2000, 1, 1)


def get_tz(name: str | None = None):
    """取业务时区对象（tzdata 缺失时回退固定偏移表，不因 ZoneInfo 不可用而崩）。"""
    key = str(name or DEFAULT_TZ).strip() or DEFAULT_TZ
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(key)
    except Exception:
        return _FALLBACK_TZ.get(key, _FALLBACK_TZ[DEFAULT_TZ])


def _hour_minute(spec: dict) -> tuple[int, int]:
    """执行时刻：支持 cycle_time='HH:MM'，或 hour/minute 字段。"""
    ct = spec.get("cycle_time")
    if isinstance(ct, str) and ":" in ct:
        try:
            h, m = ct.split(":", 1)
            h, m = int(h), int(m)
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h, m
        except Exception:
            pass
    h = int(spec.get("hour", 2))
    m = int(spec.get("minute", 0))
    h = min(max(h, 0), 23)
    m = min(max(m, 0), 59)
    return h, m


def _clamp_day(year: int, month: int, day: int) -> int:
    """把 day 夹到当月合法范围（28/29/30/31），原设定日由调用方保留。"""
    dim = calendar.monthrange(year, month)[1]
    return min(max(int(day), 1), dim)


def _cycle_of(spec: dict) -> str:
    c = str(spec.get("cycle") or "interval").strip().lower()
    if c in ("day", "daily"):
        return "daily"
    if c in ("3d", "3day", "third_day"):
        return "3day"
    if c in ("week", "weekly"):
        return "weekly"
    if c in ("month", "monthly"):
        return "monthly"
    if c in ("quarter", "quarterly"):
        return "quarterly"
    if c in ("year", "yearly", "annual"):
        return "yearly"
    if c in ("custom", "interval_days"):
        return "custom"
    if c == "interval":
        return "interval"
    return "interval"


def _candidate_after(prev: datetime, spec: dict, tz) -> datetime:
    """返回严格晚于 prev 的下一个周期节点（带时区）。"""
    cyc = _cycle_of(spec)
    h, m = _hour_minute(spec)
    t = time(hour=h, minute=m)

    if cyc == "daily":
        d = prev.astimezone(tz).date()
        cand = datetime.combine(d, t, tzinfo=tz)
        if cand <= prev:
            cand = datetime.combine(d + timedelta(days=1), t, tzinfo=tz)
        return cand

    if cyc == "3day":
        local_date = prev.astimezone(tz).date()
        delta = (local_date - _ANCHOR_3DAY).days
        k = delta // 3
        cand_date = _ANCHOR_3DAY + timedelta(days=k * 3)
        cand = datetime.combine(cand_date, t, tzinfo=tz)
        if cand <= prev:
            cand = datetime.combine(cand_date + timedelta(days=3), t, tzinfo=tz)
        return cand

    if cyc == "weekly":
        wd = int(spec.get("weekday", spec.get("cycle_weekday", 0))) % 7  # 0=周一
        local_date = prev.astimezone(tz).date()
        monday = local_date - timedelta(days=local_date.weekday())
        cand_date = monday + timedelta(days=wd)
        cand = datetime.combine(cand_date, t, tzinfo=tz)
        if cand <= prev:
            cand = datetime.combine(cand_date + timedelta(days=7), t, tzinfo=tz)
        return cand

    if cyc == "monthly":
        day = int(spec.get("day", spec.get("cycle_day", 1)))
        lp = prev.astimezone(tz)
        y, mo = lp.year, lp.month
        for _ in range(2):          # 本月的节点若已过，看下个月
            cand = datetime(y, mo, _clamp_day(y, mo, day), h, m, tzinfo=tz)
            if cand > prev:
                return cand
            mo += 1
            if mo > 12:
                mo = 1
                y += 1
        return cand

    if cyc == "quarterly":
        day = int(spec.get("day", spec.get("cycle_day", 1)))
        # 季度首月：1/4/7/10；允许 quarter_month 指定季内第几个月的同一天
        qm = int(spec.get("quarter_month", 1))
        qm = min(max(qm, 1), 3)
        lp = prev.astimezone(tz)
        y = lp.year
        q = (lp.month - 1) // 3          # 0..3
        for _ in range(3):
            mo = q * 3 + qm
            cand = datetime(y, mo, _clamp_day(y, mo, day), h, m, tzinfo=tz)
            if cand > prev:
                return cand
            q += 1
            if q > 3:
                q = 0
                y += 1
        return cand

    if cyc == "yearly":
        month = int(spec.get("month", spec.get("cycle_month", 1)))
        month = min(max(month, 1), 12)
        day = int(spec.get("day", spec.get("cycle_day", 1)))
        lp = prev.astimezone(tz)
        y = lp.year
        for _ in range(2):
            cand = datetime(y, month, _clamp_day(y, month, day), h, m, tzinfo=tz)
            if cand > prev:
                return cand
            y += 1
        return cand

    if cyc == "custom":
        n = int(spec.get("interval_days", spec.get("days_interval", 1)) or 1)
        n = max(n, 1)
        anchor_s = spec.get("anchor")
        if anchor_s:
            try:
                if isinstance(anchor_s, (int, float)):
                    a = datetime.fromtimestamp(float(anchor_s), tz).date()
                else:
                    a = datetime.fromisoformat(str(anchor_s)[:10]).date()
            except Exception:
                a = prev.astimezone(tz).date()
        else:
            a = prev.astimezone(tz).date()
        local_date = prev.astimezone(tz).date()
        # 从 anchor 向前/向后找最近节点，直到候选 > prev
        k = max((local_date - a).days, 0) // n
        cand_date = a + timedelta(days=k * n)
        cand = datetime.combine(cand_date, t, tzinfo=tz)
        while cand <= prev:
            k += 1
            cand = datetime.combine(a + timedelta(days=k * n), t, tzinfo=tz)
        return cand

    # interval（旧行为）：由 interval_hours 决定，由 scheduler 处理
    raise ValueError("interval 周期由 interval_hours 计算，不适用 _candidate_after")


def next_run_ts(spec: dict, after_ts: float | None = None,
                tz_name: str | None = None) -> float:
    """下一次执行时间（epoch 秒）。after_ts 缺省为当前时间。"""
    tz = get_tz(tz_name or spec.get("tz") or DEFAULT_TZ)
    after = (datetime.fromtimestamp(after_ts, tz) if after_ts is not None
             else datetime.now(tz))
    if _cycle_of(spec) == "interval":
        hours = float(spec.get("interval_hours") or 24)
        return (after_ts if after_ts is not None else after.timestamp()) + max(hours, 1) * 3600
    nxt = _candidate_after(after, spec, tz)
    return nxt.timestamp()


def preview_next(spec: dict, n: int = 3, after_ts: float | None = None,
                 tz_name: str | None = None) -> list[dict]:
    """未来 n 次执行时间预览（含业务时区 ISO 串与 epoch）。"""
    tz = get_tz(tz_name or spec.get("tz") or DEFAULT_TZ)
    n = max(int(n or 1), 1)
    out = []
    ts = None
    for _ in range(n):
        if _cycle_of(spec) == "interval":
            if ts is None:
                base = after_ts if after_ts is not None else datetime.now(tz).timestamp()
                ts = base + max(float(spec.get("interval_hours") or 24), 1) * 3600
            else:
                ts = ts + max(float(spec.get("interval_hours") or 24), 1) * 3600
        else:
            nxt = next_run_ts(spec, ts if ts is not None else after_ts, tz_name)
            ts = nxt
        dt = datetime.fromtimestamp(ts, tz)
        out.append({"ts": ts, "iso": dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "date": dt.strftime("%Y-%m-%d"),
                    "period": period_key(ts, _cycle_of(spec), tz_name)})
    return out


def period_key(ts: float, cycle: str = "monthly",
               tz_name: str | None = None) -> str:
    """时间戳所属业务期次键（用于执行去重标识与期次归档）。"""
    tz = get_tz(tz_name or DEFAULT_TZ)
    dt = datetime.fromtimestamp(ts, tz)
    cyc = str(cycle or "monthly").lower()
    if cyc in ("yearly", "year", "annual"):
        return f"{dt.year}"
    if cyc in ("quarterly", "quarter"):
        q = (dt.month - 1) // 3 + 1
        return f"{dt.year}-Q{q}"
    if cyc in ("monthly", "month"):
        return f"{dt.year}-{dt.month:02d}"
    if cyc in ("weekly", "week"):
        iso = dt.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    if cyc in ("3day", "3d"):
        d = dt.date()
        k = (d - _ANCHOR_3DAY).days // 3
        return f"{dt.year}-3D{k:03d}"
    return dt.strftime("%Y-%m-%d")


def missed_runs(spec: dict, last_scheduled_ts: float | None,
                now_ts: float | None = None, tz_name: str | None = None,
                max_catchup: int = 3) -> list[dict]:
    """停机/暂停期间漏跑的到期节点。

    返回 last_scheduled_ts 之后、<= now 的全部到期节点（按时间升序，最多 max_catchup 个；
    若实际漏跑更多，最后一个元素带 truncated=True 表示被截断）。
    """
    if last_scheduled_ts is None:
        return []
    tz = get_tz(tz_name or spec.get("tz") or DEFAULT_TZ)
    now_ts = now_ts if now_ts is not None else datetime.now(tz).timestamp()
    cyc = _cycle_of(spec)
    out = []
    ts = float(last_scheduled_ts)
    guard = 0
    while guard < 2000:
        guard += 1
        if cyc == "interval":
            ts = ts + max(float(spec.get("interval_hours") or 24), 1) * 3600
        else:
            ts = next_run_ts(spec, ts, tz_name)
        if ts > now_ts:
            break
        if len(out) >= max(max_catchup, 1):
            if out:
                out[-1]["truncated"] = True
            break
        dt = datetime.fromtimestamp(ts, tz)
        out.append({"ts": ts, "iso": dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "period": period_key(ts, cyc, tz_name), "truncated": False})
    return out
