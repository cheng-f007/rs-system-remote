"""M02 智能选景 V1.3 测试：初筛去重、两步质量、可配置评分、排序、组合覆盖、日期校验。

评分用固定候选集验证「改权重可复算」「相同输入排序稳定」。
所有持久化路径重定向到 tmp_path，避免污染 data/ 与跨测试串扰。
"""
import os
import sys
from datetime import date

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import selection  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(selection, "CONFIG_PATH", str(tmp_path / "scoring.json"))
    monkeypatch.setattr(selection, "OVERRIDE_PATH", str(tmp_path / "overrides.json"))
    yield


def _quality(eff, union, verified=True):
    return {"effective_pct": eff, "cloud_shadow_union_pct": union,
            "cloud_pct": union, "verified": verified}


def _cand(pid, d, eff, union, assets=("red", "nir"), verified=True, cov=100):
    return {"product_id": pid, "name": pid, "date": d, "source": "sentinel",
            "coverage": cov, "quality": _quality(eff, union, verified),
            "confirmed_assets": list(assets)}


CTX = {"topic": "ndvi", "target_date": "2026-06-15", "local_today": "2026-12-15",
       "date_tolerance_days": 30, "phenology_window_days": 45}


# ---------- M02-01 去重 / 分页 / 初筛 ----------
def test_dedup_same_product_two_channels_once():
    items = [
        {"id": "S2A", "source": "sentinel", "name": "S2"},
        {"id": "S2A", "source": "planet", "name": "S2"},
        {"id": "LC09", "source": "landsat", "name": "LC"},
    ]
    out = selection.dedup_products(items)
    assert len(out) == 2
    assert out[0]["sources"] == ["sentinel", "planet"]
    assert out[1]["sources"] == ["landsat"]


def test_pagination_has_more():
    items = [{"id": i} for i in range(25)]
    p1 = selection.paginate(items, page=1, page_size=20)
    p2 = selection.paginate(items, page=2, page_size=20)
    assert len(p1["items"]) == 20 and p1["has_more"] is True
    assert len(p2["items"]) == 5 and p2["has_more"] is False


def test_prescreen_rejects_high_cloud_and_low_coverage():
    cfg = selection.load_scoring_config()
    cfg["min_coverage"] = 80
    items = [_cand("A", "2026-06-15", 90, 5), _cand("B", "2026-06-15", 90, 5, cov=50)]
    items[0]["max_cloud"] = 100
    items[1]["max_cloud"] = 5
    items[1]["cloud"] = 40
    kept, rejected = selection.prescreen(items, cfg)
    assert len(kept) == 1 and kept[0]["product_id"] == "A"
    assert len(rejected) == 1 and "云量" in rejected[0][1]


# ---------- M02-02 两步质量 & 未知不填零云 ----------
def test_whole_scene_low_cloud_but_mine_cloudy_ranks_lower():
    # 整景云量都低，但 A 矿内多云（union=70），B 矿内少云（union=10）
    a = _cand("A", "2026-06-15", 30, 70)
    b = _cand("B", "2026-06-20", 88, 10)
    a["cloud"] = 5
    b["cloud"] = 8
    ranked = selection.rank_candidates([a, b], selection.load_scoring_config(), CTX)
    assert ranked[0]["product_id"] == "B", "矿内多云的候选必须降排名"


def test_no_quality_band_unknown_not_zero():
    q = selection._unknown_quality("无质量波段")
    assert q["cloud_pct"] is None and q["effective_pct"] is None
    assert q["verified"] is False and q["estimate"] is True
    est = selection.quality_from_metadata({"cloud": 12})
    assert est["cloud_pct"] == 12 and est["source"] == "metadata-estimate"


def test_mine_boundary_quality_on_synthetic_scl(tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    p = str(tmp_path / "scl.tif")
    data = np.full((10, 10), 4, dtype="uint8")   # 4=not vegetated 有效
    data[0:4, :] = 8                              # 8=高云 40%
    data[4:6, :] = 9                              # 9=云影 20%
    with rasterio.open(p, "w", driver="GTiff", height=10, width=10, count=1,
                       dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(0, 1, 0.1, 0.1)) as dst:
        dst.write(data, 1)
    # 覆盖整个栅格（像素中心判定），10×10 全部落入矿界
    gj = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
    q = selection.mine_boundary_quality(p, gj, kind="scl")
    assert q["verified"] is True
    assert q["cloud_pct"] == 40.0 and q["shadow_pct"] == 20.0
    assert q["cloud_shadow_union_pct"] == 60.0
    assert q["effective_pct"] == 40.0


# ---------- M02-03 权重可复算 / 稳定排序 / 人工调整历史 ----------
def test_weight_change_recomputes_ranking():
    # X：质量高、日期略差（4 天）；Y：质量低、日期精准
    x = _cand("X", "2026-06-11", 95, 5, assets=("red", "nir", "swir1"))
    y = _cand("Y", "2026-06-15", 75, 25, assets=("red", "nir", "swir1"))
    cfg = selection.save_scoring_config({"weights": {"effective": 35, "cloud": 25, "date": 15,
                                                     "season": 10, "completeness": 10}})
    r1 = selection.rank_candidates([x, y], cfg, CTX)
    cfg2 = selection.save_scoring_config({"weights": {"date": 60, "effective": 5, "cloud": 5,
                                                      "season": 10, "completeness": 10}})
    r2 = selection.rank_candidates([x, y], cfg2, CTX)
    assert r1[0]["product_id"] == "X", "均衡权重下高质量候选应领先"
    assert r2[0]["product_id"] == "Y", "提高日期权重后精准日期候选应反超"


def test_stable_order_same_input():
    cands = [_cand("P3", "2026-06-15", 80, 10), _cand("P1", "2026-06-15", 80, 10),
             _cand("P2", "2026-06-15", 80, 10)]
    r1 = selection.rank_candidates(cands, selection.load_scoring_config(), CTX)
    r2 = selection.rank_candidates(list(reversed(cands)), selection.load_scoring_config(), CTX)
    assert [r["product_id"] for r in r1] == [r["product_id"] for r in r2] == ["P1", "P2", "P3"]


def test_all_unknown_no_score_and_known_weight_ratio():
    c = _cand("U", "2026-06-15", None, None, verified=False)
    c["quality"] = selection._unknown_quality("全未知")
    c["confirmed_assets"] = []          # 资产已核实为空 → 完整度=0（已知），仍可评分
    ctx = {**CTX, "target_date": None}  # 日期项未知
    r = selection.score_candidate(c, selection.load_scoring_config(), ctx)
    assert r["total"] is not None and r["known_weight_ratio"] > 0
    # 真正全未知：无日期、无质量、无资产清单、无观测记录 → 不评分
    c2 = {"product_id": "U2", "quality": selection._unknown_quality("全未知"),
          "confirmed_assets": None}
    r2 = selection.score_candidate(c2, selection.load_scoring_config(), ctx)
    assert r2["total"] is None and r2["known_weight_ratio"] == 0
    assert any("不可替代波段" in x for x in r2["reject_reasons"])


def test_manual_override_history():
    selection.apply_manual_override("B", "人工指定为主候选", rank=1)
    selection.apply_manual_override("B", "调整备选顺序", rank=2)
    hist = selection.override_history("B")
    assert len(hist) == 2 and hist[-1]["rank"] == 2
    assert len(selection.list_overrides()) == 1


# ---------- M02-04 指定周期 / 跨年同期 / 组合覆盖 ----------
def test_period_to_window_cross_year_leap():
    w = selection.period_to_window({"kind": "cross_year", "date": "2024-02-29"},
                                   "2026-12-15")
    assert w["target"] == "2023-02-28"
    m = selection.period_to_window({"kind": "month", "year": 2026, "month": 12}, "2026-12-15")
    assert m["start"] == "2026-12-01" and m["end"] == "2026-12-31"
    s = selection.period_to_window({"kind": "season", "season": "winter", "year": 2026},
                                   "2026-12-15")
    assert s["start"] == "2026-12-01"


def test_combine_tiles_union_no_double_count():
    a = {"product_id": "A", "date": "2026-06-10", "footprint": {
        "type": "Polygon", "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]]}}
    b = {"product_id": "B", "date": "2026-06-12", "footprint": {
        "type": "Polygon", "coordinates": [[[1, 1], [3, 1], [3, 3], [1, 3], [1, 1]]]}}
    out = selection.combine_tiles([a, b])
    assert out["union_area_km2"] > 0
    # 并集面积小于两景面积之和（不重复计重叠区）
    from backend.coverage import geodesic_area_km2
    assert out["union_area_km2"] < geodesic_area_km2(a["footprint"]) + geodesic_area_km2(b["footprint"])
    assert out["date_span"] == ["2026-06-10", "2026-06-12"]


# ---------- M02-05 统一日期时间校验 ----------
def test_archive_window_rejects_future_and_accepts_leap():
    with pytest.raises(ValueError, match="本地今天"):
        selection.validate_archive_window("2026-12-01", "2026-12-20", "2026-12-15")
    d1, d2 = selection.validate_archive_window("2024-02-28", "2024-03-01", "2026-12-15")
    assert (d2 - d1).days == 2   # 跨闰日正确


def test_future_plan_saved_with_window():
    p = selection.validate_future_plan("2026-12-20", "2027-01-05", "2026-12-15", window_days=30)
    assert p["executable"] is False and p["start"] == "2026-12-20"
    with pytest.raises(ValueError, match="时限窗口"):
        selection.validate_future_plan("2026-12-20", "2027-03-01", "2026-12-15", window_days=30)


def test_cyclic_doy_cross_year():
    assert selection.cyclic_doy_distance(date(2026, 1, 1), date(2025, 12, 31)) == 1
