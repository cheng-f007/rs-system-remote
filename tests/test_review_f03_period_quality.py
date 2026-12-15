# -*- coding: utf-8 -*-
"""F03 复验整改回归：按项目期间检索 + 矿内质量排序。

覆盖复验报告 F03：
1. 检索使用项目期次窗口（period_window），不再按运行当天回溯；
2. 扩窗受 policy.max_expand_days 上限约束并记录实际偏移天数；
3. 优选按矿内质量（真实 SCL 按矿界统计）排序：两景整景云量/日期相同但矿内
   质量反转时，矿内清晰者胜出；未知质量单列，不得排到已核实候选之前；
4. 成像日期按项目期间校验：期外拒绝并记录理由；跨年边界样本正确拒绝；
   扩窗命中标注 period_expanded。
"""
import os
import sys

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import flow as flow_mod  # noqa: E402
from backend import scheduler as sched  # noqa: E402
from backend import selection as sel  # noqa: E402


def _run(period="2025-01", indices=("NDVI",), clip_gj=None, max_cloud=80,
         min_coverage=80, policy=None, extra_cfg=None):
    cfg = {
        "bbox": [116.30, 39.90, 116.34, 39.94],
        "clip": {"geojson": clip_gj, "bbox": [116.30, 39.90, 116.34, 39.94]},
        "indices": list(indices),
        "period_window": {"period": period, "cycle": "monthly",
                          "tz": "Asia/Shanghai",
                          "start": f"{period}-01",
                          "end": f"{period}-28" if period != "2025-01"
                          else "2025-01-31"},
        "max_cloud": max_cloud, "min_coverage": min_coverage,
        "cycle": "monthly", "timezone": "Asia/Shanghai",
    }
    cfg.update(extra_cfg or {})
    return {"run_id": "r_f03", "project_id": "P", "period": period,
            "cycle": "monthly", "config": cfg, "params": {},
            "policy": {"candidate_replace": True, "max_expand_days": 0,
                       **(policy or {})}}


def _search_out(cands, window=None, base=None):
    win = window or {"period": "2025-01", "start": "2025-01-01",
                     "end": "2025-01-31", "base_start": "2025-01-01",
                     "base_end": "2025-01-31", "expanded": False,
                     "offset_days": 0, "max_expand_days": 0}
    return {"outputs": {"search": {"candidates": cands, "window": win}}}


def test_f03_search_uses_period_window(monkeypatch):
    seen = []

    def fake_search(item):
        seen.append(dict(item))
        if item.get("start") == "2024-12-22":
            return [{"id": "P1", "name": "S2_20250110", "date": "2025-01-10",
                     "cloud": 5, "bounds": None, "footprint": None}]
        return []

    monkeypatch.setattr(sched, "_search", fake_search)
    run = _run(policy={"max_expand_days": 10})
    out = flow_mod._adapter_search({"run": run, "outputs": {}})
    assert seen[0]["start"] == "2025-01-01" and seen[0]["end"] == "2025-01-31"
    # 基础窗口无候选 -> 按上限 ±10 天扩窗一次并记录偏移
    assert len(seen) == 2
    assert seen[1]["start"] == "2024-12-22" and seen[1]["end"] == "2025-02-10"
    assert out["expanded"] is True and out["candidates"]
    assert out["window"]["expanded"] is True
    assert out["window"]["offset_days"] == 10
    assert out["window"]["start"] == "2024-12-22"
    assert out["window"]["end"] == "2025-02-10"
    assert out["window"]["max_expand_days"] == 10
    # 未申请扩窗时只检索期次窗口，不得越界
    run0 = _run(policy={"max_expand_days": 0})
    seen.clear()
    out0 = flow_mod._adapter_search({"run": run0, "outputs": {}})
    assert out0["missing"] and len(seen) == 1 and seen[0]["start"] == "2025-01-01"
    assert out0["window"]["offset_days"] == 0


def _cand(pid, date="2025-01-15", cloud=5, coverage=98, verified=True,
          effective=90, union=5, with_quality=True):
    q = ({"verified": True, "effective_pct": effective,
          "cloud_shadow_union_pct": union} if verified else {})
    row = {"product_id": pid, "id": pid, "name": pid, "date": date,
           "cloud": cloud, "coverage": coverage, "source": "sentinel",
           "confirmed_assets": ["red", "nir"]}
    if with_quality:
        row["quality"] = q
    return row


def test_f03_select_mine_quality_reversal_unknown_and_cross_year():
    """矿内质量排序：整景云量反转 + 未知质量单列 + 跨年期外拒绝。"""
    cands = [
        _cand("A", cloud=5, effective=40, union=70),     # 整景少云但矿内多云
        _cand("B", cloud=60, effective=88, union=8),     # 整景多云但矿内清晰
        _cand("C", cloud=3, with_quality=False),         # 质量未知
        _cand("D_OUT", date="2024-12-31", effective=99, union=0),  # 跨年/期外
    ]
    run = _run()
    out = flow_mod._adapter_select({"run": run, **_search_out(cands)})
    assert out.get("product"), out
    assert out["product"]["product_id"] == "B", "应按矿内质量而非整景云量/日期排序"
    verified_ids = [x["product_id"] for x in out["ranked_verified"]]
    unknown_ids = [x["product_id"] for x in out["unknown_quality"]]
    assert verified_ids[0] == "B" and "A" in verified_ids
    assert "C" in unknown_ids and "C" not in verified_ids
    # 未知质量不得排在已核实候选之前（单列且候选列表区分）
    assert out["alternatives"][0]["product_id"] == "A"
    assert any(x["product_id"] == "C" for x in out["alternatives"][1:])
    # 期外影像被拒绝并记录理由
    rej = {x["product_id"]: x for x in out["rejected"]}
    assert "D_OUT" in rej
    assert any("成像日期" in r and "2024-12-31" in r for r in rej["D_OUT"]["reasons"])
    # 候选排序/拒绝/实际影像日期均记录
    assert out["target_date"] == "2025-01-16"
    assert all(x.get("date") for x in out["ranked_verified"])


def test_f03_select_uses_real_scl_mine_quality(tmp_path):
    """真实 SCL 波段按矿界统计：整景云量低但矿界内有云者被矿内清晰者反超。"""
    h = w = 20
    tr = from_origin(116.30, 39.94, 0.0002, 0.0002)   # 约 20m
    gj = {"type": "Polygon", "coordinates": [[
        [116.30, 39.9360], [116.304, 39.9360],
        [116.304, 39.94], [116.30, 39.94], [116.30, 39.9360]]]}
    folder = tmp_path / "scl"
    folder.mkdir()

    def write_scl(name, val):
        p = str(folder / f"{name}.tif")
        with rasterio.open(p, "w", driver="GTiff", width=w, height=h, count=1,
                           dtype="uint8", crs="EPSG:4326", transform=tr) as ds:
            ds.write(np.full((h, w), val, np.uint8), 1)
        return p

    cloudy = write_scl("cloudy", 9)      # 云影
    clear = write_scl("clear", 4)        # 植被（有效）
    cands = [
        {"product_id": "CLOUDY", "name": "CLOUDY", "date": "2025-01-15",
         "cloud": 2, "coverage": 98, "source": "sentinel",
         "confirmed_assets": ["red", "nir"], "scl_path": cloudy},
        {"product_id": "CLEAR", "name": "CLEAR", "date": "2025-01-15",
         "cloud": 35, "coverage": 98, "source": "sentinel",
         "confirmed_assets": ["red", "nir"], "scl_path": clear},
    ]
    run = _run(clip_gj=gj, max_cloud=50)
    out = flow_mod._adapter_select({"run": run, **_search_out(cands)})
    assert out["product"]["product_id"] == "CLEAR", (
        "矿内实测清晰者应胜过整景云量更低但矿内被云覆盖者")
    q_cloudy = next(x for x in out["ranked_verified"] + out.get("unknown_quality", [])
                    if x["product_id"] == "CLOUDY")["quality"]
    q_clear = next(x for x in out["ranked_verified"] + out.get("unknown_quality", [])
                   if x["product_id"] == "CLEAR")["quality"]
    assert q_clear.get("verified") is True and q_cloudy.get("verified") is True
    assert q_clear["effective_pct"] > 95 and q_cloudy["effective_pct"] < 5
    assert q_cloudy["source"] == "scl" and "inside_pixels" in q_cloudy


def test_f03_expanded_hit_marked_and_out_of_window_rejected():
    """扩窗窗口内的影像可入选但标注 period_expanded；仍超出检索窗口的拒绝。"""
    base = {"period": "2025-01", "start": "2025-01-01", "end": "2025-01-31"}
    win = {"period": "2025-01", "base_start": "2025-01-01",
           "base_end": "2025-01-31", "start": "2024-12-22",
           "end": "2025-02-10", "expanded": True, "offset_days": 10,
           "max_expand_days": 10}
    cands = [
        _cand("IN_BASE", date="2025-01-20"),
        _cand("IN_EXPANDED", date="2024-12-28"),
        _cand("OUT", date="2024-12-01"),
    ]
    run = _run(policy={"max_expand_days": 10})
    out = flow_mod._adapter_select({"run": run, **_search_out(cands, win, base)})
    ids = [x["product_id"] for x in out["ranked_verified"] + out.get("unknown_quality", [])]
    assert "IN_BASE" in ids and "IN_EXPANDED" in ids
    exp = next(x for x in out["ranked_verified"] + out.get("unknown_quality", [])
               if x["product_id"] == "IN_EXPANDED")
    assert exp.get("period_expanded") is True and exp.get("period_note")
    rej = {x["product_id"]: x for x in out["rejected"]}
    assert "OUT" in rej
    assert any("不在检索窗口" in r for r in rej["OUT"]["reasons"])


def test_f03_coverage_and_cloud_hard_reject_recorded():
    cands = [
        _cand("LOW_COV", coverage=50),
        _cand("HIGH_CLOUD", cloud=95),
        _cand("OK", coverage=99, cloud=10),
    ]
    run = _run(max_cloud=50, min_coverage=80)
    out = flow_mod._adapter_select({"run": run, **_search_out(cands)})
    assert out["product"]["product_id"] == "OK"
    rej = {x["product_id"]: x["reasons"] for x in out["rejected"]}
    assert any("覆盖度" in r for r in rej["LOW_COV"])
    assert any("云量" in r for r in rej["HIGH_CLOUD"])
