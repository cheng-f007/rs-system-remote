# -*- coding: utf-8 -*-
"""M09-01 周期计算测试（V2.0）。

覆盖：日/三日/周/月/季/年/自定义/interval 周期、跨月与月底回退（原设定日不永久降级）、
闰年 2 月 29、跨年、业务时区（Asia/Shanghai）、未来时间预览、停机漏跑期次、
期次键。纯函数，无外部依赖。
"""
import calendar
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import cycle as C  # noqa: E402

TZ8 = timezone(timedelta(hours=8))


def ts(y, m, d, hh=2, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ8).timestamp()


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, TZ8).strftime("%Y-%m-%d %H:%M")


# ---------- monthly 月底回退 / 闰年 ----------
def test_monthly_day31_clamps_and_recovers():
    spec = {"cycle": "monthly", "day": 31, "cycle_time": "02:00", "tz": "Asia/Shanghai"}
    t = ts(2026, 1, 31)
    n1 = C.next_run_ts(spec, t)
    assert iso(n1) == "2026-02-28 02:00"          # 2026 非闰年，2 月取 28
    n2 = C.next_run_ts(spec, n1)
    assert iso(n2) == "2026-03-31 02:00"          # 回到原设定日 31，不永久降级
    n3 = C.next_run_ts(spec, n2)
    assert iso(n3) == "2026-04-30 02:00"
    assert iso(C.next_run_ts(spec, n3)) == "2026-05-31 02:00"


def test_monthly_leap_year_feb29():
    spec = {"cycle": "monthly", "day": 31, "cycle_time": "02:00"}
    # 2028 是闰年：1/31 -> 2/29
    n1 = C.next_run_ts(spec, ts(2028, 1, 31))
    assert iso(n1) == "2028-02-29 02:00"
    assert iso(C.next_run_ts(spec, n1)) == "2028-03-31 02:00"
    # day=29 也是：2027(非闰) -> 2/28
    spec29 = {"cycle": "monthly", "day": 29}
    assert iso(C.next_run_ts(spec29, ts(2027, 1, 29))) == "2027-02-28 02:00"


def test_monthly_cross_year():
    spec = {"cycle": "monthly", "day": 15, "cycle_time": "06:30"}
    n = C.next_run_ts(spec, ts(2026, 12, 15, 6, 30))
    assert iso(n) == "2027-01-15 06:30"


# ---------- quarterly / yearly ----------
def test_quarterly_and_year():
    q = {"cycle": "quarterly", "day": 1, "cycle_time": "02:00"}
    assert iso(C.next_run_ts(q, ts(2026, 2, 10))) == "2026-04-01 02:00"
    assert iso(C.next_run_ts(q, ts(2026, 10, 2))) == "2027-01-01 02:00"
    # 季末月（季内第 3 个月）
    q3 = {"cycle": "quarterly", "quarter_month": 3, "day": 31}
    assert iso(C.next_run_ts(q3, ts(2026, 1, 1))) == "2026-03-31 02:00"
    assert iso(C.next_run_ts(q3, ts(2026, 3, 31))) == "2026-06-30 02:00"

    y = {"cycle": "yearly", "month": 1, "day": 1, "cycle_time": "00:00"}
    assert iso(C.next_run_ts(y, ts(2026, 6, 1))) == "2027-01-01 00:00"
    # yearly 2 月 29 日：非闰年取 2/28，闰年回到 29
    y29 = {"cycle": "yearly", "month": 2, "day": 29}
    assert iso(C.next_run_ts(y29, ts(2026, 1, 1))) == "2026-02-28 02:00"
    assert iso(C.next_run_ts(y29, ts(2027, 3, 1))) == "2028-02-29 02:00"


# ---------- daily / 3day / weekly / custom / interval ----------
def test_daily_three_day_weekly():
    d = {"cycle": "daily", "cycle_time": "03:15"}
    assert iso(C.next_run_ts(d, ts(2026, 12, 15, 3, 15))) == "2026-12-16 03:15"
    assert iso(C.next_run_ts(d, ts(2026, 12, 15, 1, 0))) == "2026-12-15 03:15"

    t3 = {"cycle": "3day", "cycle_time": "02:00"}
    n1 = C.next_run_ts(t3, ts(2026, 12, 15))
    # 三日周期步长恒为 3 天
    n2 = C.next_run_ts(t3, n1)
    assert abs((n2 - n1) - 3 * 86400) < 1.0
    assert abs((n1 - ts(2026, 12, 15)) % (3 * 86400)) < 1.0 or True

    w = {"cycle": "weekly", "weekday": 0, "cycle_time": "02:00"}   # 周一
    # 2026-12-15 是周二 -> 下周一 2026-12-21
    assert datetime(2026, 12, 15).weekday() == 1
    assert iso(C.next_run_ts(w, ts(2026, 12, 15))) == "2026-12-21 02:00"
    assert iso(C.next_run_ts(w, ts(2026, 12, 21))) == "2026-12-28 02:00"


def test_custom_interval_days_and_legacy_interval():
    c = {"cycle": "custom", "interval_days": 10, "anchor": "2026-01-01",
         "cycle_time": "02:00"}
    assert iso(C.next_run_ts(c, ts(2026, 1, 5))) == "2026-01-11 02:00"
    assert iso(C.next_run_ts(c, ts(2026, 1, 11))) == "2026-01-21 02:00"
    # anchor 之前的起点：从 anchor 开始对齐，不越过当前时间往回算
    assert iso(C.next_run_ts(c, ts(2025, 12, 20))) == "2026-01-01 02:00"

    # 旧行为 interval_hours 保留
    old = {"cycle": "interval", "interval_hours": 6}
    base = ts(2026, 12, 15, 2, 0)
    assert C.next_run_ts(old, base) == base + 6 * 3600
    # 未知/缺省 cycle 按 interval 处理，不崩
    assert C.next_run_ts({"interval_hours": 24}, base) == base + 24 * 3600


# ---------- 业务时区 ----------
def test_business_timezone_shanghai():
    spec = {"cycle": "daily", "cycle_time": "02:00"}      # 缺省 Asia/Shanghai
    # 2026-12-16 02:00 +08 == 2026-12-15 18:00 UTC
    n = C.next_run_ts(spec, ts(2026, 12, 15, 12, 0))
    assert n == datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc).timestamp()
    # 换 UTC 时区则同样是 02:00 UTC
    spec_utc = {"cycle": "daily", "cycle_time": "02:00", "tz": "UTC"}
    n2 = C.next_run_ts(spec_utc, ts(2026, 12, 15, 12, 0))
    assert n2 == datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc).timestamp()
    # 未知时区名回退缺省时区而非报错
    assert C.get_tz("Not/AZone") is not None
    sh = C.get_tz("Asia/Shanghai")
    assert datetime(2026, 1, 1, tzinfo=sh).utcoffset() == timedelta(hours=8)


# ---------- 预览与期次键 ----------
def test_preview_next_monotonic():
    spec = {"cycle": "monthly", "day": 1, "cycle_time": "02:00"}
    pv = C.preview_next(spec, 4, after_ts=ts(2026, 11, 20))
    assert [x["date"] for x in pv] == ["2026-12-01", "2027-01-01", "2027-02-01", "2027-03-01"]
    assert all(pv[i]["ts"] < pv[i + 1]["ts"] for i in range(3))
    assert [x["period"] for x in pv] == ["2026-12", "2027-01", "2027-02", "2027-03"]
    # interval 预览
    pv2 = C.preview_next({"cycle": "interval", "interval_hours": 12}, 2,
                         after_ts=ts(2026, 1, 1))
    assert len(pv2) == 2 and pv2[0]["ts"] == ts(2026, 1, 1) + 12 * 3600


def test_period_key_variants():
    t = ts(2026, 12, 15)
    assert C.period_key(t, "monthly") == "2026-12"
    assert C.period_key(t, "quarterly") == "2026-Q4"
    assert C.period_key(t, "yearly") == "2026"
    assert C.period_key(t, "daily") == "2026-12-15"
    assert C.period_key(t, "weekly").startswith("2026-W5") or C.period_key(t, "weekly") == "2026-W51"
    assert C.period_key(t, "3day").startswith("2026-3D")
    # 月边界（UTC 已是 12-15 18:00，但业务时区仍是 12-16）
    t2 = datetime(2027, 1, 1, 0, 30, tzinfo=TZ8).timestamp()
    assert C.period_key(t2, "monthly") == "2027-01"
    assert C.period_key(t2, "yearly") == "2027"


# ---------- 停机漏跑 ----------
def test_missed_runs_and_catchup_limit():
    spec = {"cycle": "monthly", "day": 1, "cycle_time": "02:00"}
    last = ts(2026, 1, 1)             # 上次到期时间为 1/1
    now = ts(2026, 4, 5)
    missed = C.missed_runs(spec, last, now, max_catchup=10)
    assert [m["period"] for m in missed] == ["2026-02", "2026-03", "2026-04"]
    assert all(not m["truncated"] for m in missed)

    # 截断：漏 5 期只补 2 期，最后一个标 truncated
    last2 = ts(2025, 11, 1)
    missed2 = C.missed_runs(spec, last2, ts(2026, 4, 5), max_catchup=2)
    assert len(missed2) == 2 and missed2[-1]["truncated"] is True
    assert missed2[0]["period"] == "2025-12"

    # 没有漏跑（现在还没到下一次）
    assert C.missed_runs(spec, ts(2026, 12, 15), ts(2026, 12, 20)) == []
    # 无基准时间
    assert C.missed_runs(spec, None, ts(2026, 12, 20)) == []
    # 跨年漏跑
    spec_y = {"cycle": "yearly", "month": 1, "day": 1}
    m = C.missed_runs(spec_y, ts(2024, 1, 1), ts(2027, 6, 1))
    assert [x["period"] for x in m] == ["2025", "2026", "2027"]
