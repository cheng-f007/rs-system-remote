"""矿山业务 V1.5（M06 分区统计 / M07 六类图斑 / M08 复垦评价）独立复算测试

全部用合成栅格：已知 10m 像元、已知分区几何，绕过 scene 下载，直接对
backend.mine_stats / mine_patches / mine_reclamation 做数值与行为验收。
"""
import os
import sys

import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Polygon, box

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import mining  # noqa: E402
from backend import mine_patches as mp  # noqa: E402
from backend import mine_reclamation as mr  # noqa: E402
from backend import mine_stats as ms  # noqa: E402


def profile(h=10, w=10, px=10.0, crs="EPSG:32650", x0=0.0, y0=100.0):
    return {"transform": from_origin(x0, y0, px, px),
            "height": h, "width": w, "crs": crs}


def zone(zid, xy, name=None, land_type="耕地", crs_box=None):
    return {"zone_id": zid, "zone_name": name or f"区{zid}",
            "land_type": land_type, "geometry": box(*xy)}


def const(h, w, v, px=10.0):
    return np.full((h, w), v, float)


# ============================ M06 ============================

def test_m0601_stats_all_quantiles_independent():
    p = profile()
    arr = np.arange(100, dtype=float).reshape(10, 10)
    arr[0, 0] = np.nan  # 1 个无效像元，仅 99 个参与
    zs = [zone("01", (0, 0, 100, 100))]
    rep = ms.zonal_stats(arr, p, zs, stats_meta={("single", "single"): {"formula": "NDVI"}})
    r = rep["records"][0]
    v = arr[np.isfinite(arr)]
    for k, val in [("min", v.min()), ("max", v.max()), ("mean", v.mean()),
                   ("median", np.median(v)), ("std", v.std(ddof=0)),
                   ("p2", np.percentile(v, 2)), ("p25", np.percentile(v, 25)),
                   ("p75", np.percentile(v, 75)), ("p98", np.percentile(v, 98))]:
        assert r[k] == pytest.approx(float(val), abs=1e-5), k
    assert r["formula"] == "NDVI" and r["valid_pixels"] == 99
    assert r["valid_area"] == pytest.approx(9900.0, abs=1e-6)  # 99 * 100 m²（默认单位 m2）


def test_m0601_stats_unit_and_filters_and_empty_record():
    p = profile()
    arr = const(10, 10, 0.5)
    zs = [zone("A", (0, 0, 50, 100), land_type="耕地"),
          zone("B", (50, 0, 100, 100), land_type="林地")]
    hit, dropped = ms.filter_zones(zs, land_type="林地")
    assert [z["zone_id"] for z in hit] == ["B"]
    assert [z["zone_id"] for z in dropped] == ["A"]
    rep = ms.zonal_stats(arr, p, hit, unit="hm2")
    assert rep["unit"] == "hm2"
    assert rep["records"][0]["valid_area"] == pytest.approx(0.5, abs=1e-9)
    # 空区（几何在栅格外）保留记录并写原因
    empty = [zone("E", (1000, 1000, 1100, 1100))]
    rep2 = ms.zonal_stats(arr, p, empty)
    assert rep2["records"][0]["empty_reason"]
    assert rep2["records"][0]["valid_pixels"] == 0


def test_m0602_pixel_area_100px_equals_1hm2():
    """100 个 10m 正方形像元 = 1 hm²。"""
    p = profile(h=10, w=10, px=10)
    assert ms.pixel_area_m2(p) == 100.0
    rep = ms.zonal_stats(const(10, 10, 1.0), p, [zone("A", (0, 0, 100, 100))], unit="hm2")
    assert rep["records"][0]["valid_area"] == pytest.approx(1.0, abs=1e-9)
    assert ms.convert_area(10000, "km2") == pytest.approx(0.01)


def test_m0602_hole_not_counted_and_grade_sum_equals_valid():
    """孔洞不计入；分级面积合计 == 有效面积。"""
    p = profile()
    poly = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)],
                   holes=[[(20, 20), (40, 20), (40, 40), (20, 40)]])
    z = {"zone_id": "H", "zone_name": "带孔区", "land_type": "林地", "geometry": poly}
    arr = const(10, 10, 0.5)
    rep = ms.zonal_stats(arr, p, [z], breaks=[0.0, 0.25, 0.75], unit="m2")
    r = rep["records"][0]
    assert r["total_pixels"] == 96          # 100 - 4 孔像元
    assert r["geometric_area"] == pytest.approx(9600.0, abs=1e-3)
    assert r["valid_area"] == pytest.approx(9600.0, abs=1e-6)
    assert r["grade_sum_area"] == pytest.approx(r["valid_area"], abs=1e-6)


def test_m0602_geographic_crs_uses_geodesic_not_degree_as_metre():
    """地理经纬度面积必须走测地面积，严禁把度差当米。"""
    p = profile(h=2, w=2, px=0.0001, crs="EPSG:4326", x0=0.0, y0=0.0)
    a = ms.pixel_area_m2(p)
    assert 100 < a < 200          # 纬度 0 处 0.0001° ≈ 11.13m，面积 ≈ 124 m²
    assert a != pytest.approx(0.0001 * 0.0001)  # 绝不是「度差当米」的 1e-8


def test_m0603_overlap_union_dedup_and_diagnostics():
    """两个 1hm² 分区重合 0.2hm² -> 并集 1.8hm²。"""
    p = profile(h=10, w=18, x0=0.0, y0=100.0)
    zs = [zone("1", (0, 0, 100, 100)), zone("2", (80, 0, 180, 100)),
          zone("2", (0, 0, 10, 10))]  # 重复编号
    d = ms.diagnose_zones(zs, p, unit="hm2")
    assert d["union_area"] == pytest.approx(1.8, abs=1e-9)
    assert d["sum_area"] == pytest.approx(2.01, abs=1e-9)
    assert d["deducted_overlap_area"] == pytest.approx(0.21, abs=1e-9)
    assert "2" in d["duplicate_ids"]
    assert len(d["overlaps"]) >= 1
    arr = const(10, 18, 0.5)
    rep = ms.zonal_stats(arr, p, zs, unit="hm2")
    ex = ms.summarize_zones(rep, mode="exclusive")
    ind = ms.summarize_zones(rep, mode="independent")
    assert ex["total_area"] == pytest.approx(1.8, abs=1e-9)
    assert ind["total_area"] > ex["total_area"]


def test_m0603_relative_change_zero_base_and_coverage_percentage_points():
    assert ms.relative_change(0.0, 1.0) is None
    assert ms.relative_change(None, 1.0) is None
    assert ms.relative_change(100.0, 150.0) == pytest.approx(50.0)
    assert ms.coverage_delta_pct_points(30.0, 35.0) == pytest.approx(5.0)


def test_m0604_four_formats_readback_consistent(tmp_path):
    p = profile()
    zs = [zone("A", (0, 0, 50, 100)), zone("B", (50, 0, 100, 100))]
    rep = ms.zonal_stats(const(10, 10, 0.5), p, zs, unit="hm2", batch="B12",
                         stats_meta={("single", "single"): {"formula": "NDVI"}})
    paths = ms.export_zone_report(rep, zs, p, str(tmp_path))
    assert set(paths) == {"xlsx", "csv", "shp", "gpkg"}
    for k, v in paths.items():
        assert os.path.exists(v), (k, v)
    hx, rx = ms.read_xlsx(paths["xlsx"])
    hc, rc = ms.read_csv(paths["csv"])

    def norm(rows, header):
        out = []
        for r in rows:
            d = dict(zip(header, r))
            out.append({k: d[k] for k in ("zone_id", "period", "unit", "valid_pixels", "batch")})
        return out

    nx, nc = norm(rx, hx), norm(rc, hc)
    # CSV 全部是字符串，XLSX 数值单元格读回为 int/float，统一按业务键的字符串口径核对
    nxs = [{k: ("" if v is None else str(v)) for k, v in row.items()} for row in nx]
    ncs = [{k: ("" if v is None else str(v)) for k, v in row.items()} for row in nc]
    assert nxs == ncs
    gpkg = ms.read_vector(paths["gpkg"])
    # GPKG 用 SHP 短字段映射：中文长字段 -> FIELD_MAP 短名；按映射后的键核对
    mapped = {ms.FIELD_MAP[k]: k for k in ("zone_id", "period", "unit", "valid_pixels", "batch")}
    assert [{mapped[k]: str(v) for k, v in row.items() if k in mapped} for row in gpkg] == [
        {k: str(v) for k, v in row.items()} for row in nx]
    assert ms.FIELD_MAP["valid_pixels"] == "VALID_PX"  # 中文长字段 SHP 短映射


# ============================ M07 ============================

def mining_scene(h=30, w=30, box_rc=(5, 5, 12, 12)):
    z = const(h, w, 0.0)
    b = {"NDVI": const(h, w, 0.5), "BSI": const(h, w, 0.1), "FVC": const(h, w, 0.4)}
    a = {"NDVI": const(h, w, 0.5), "BSI": const(h, w, 0.1), "FVC": const(h, w, 0.4)}
    r0, c0, r1, c1 = box_rc
    a["NDVI"][r0:r1, c0:c1] = 0.2      # NDVI -0.3
    a["BSI"][r0:r1, c0:c1] = 0.4       # BSI +0.3
    return b, a


def test_m0701_six_rules_and_metadata_calibration(tmp_path):
    p = profile(h=30, w=30)
    b, a = mining_scene()
    # 逐类触发
    a2 = {k: v.copy() for k, v in a.items()}

    def run(prio, before=b, after=a2, **cfg):
        c = {"priority": [prio], "min_area_m2": 100, **cfg}
        return mp.detect_changes(before, after, p, project="P", periods=["t0", "t1"],
                                 config=c, out_dir=str(tmp_path))

    # 新增采掘
    o = run("new_mining")
    assert len(o["patches"]) == 1
    patch = o["patches"][0]
    assert patch["rule"] == "new_mining" and patch["rule_version"]
    assert patch["trial"] is True and "试算" in patch["confidence"]
    assert patch["disclaimer"] == mp.CLAIM_DISCLAIMER
    hit = o["rule_summary"]["new_mining"]["hits"][0]
    assert set(hit["evidence"]) >= {"NDVI", "BSI"}
    # 阈值生效：抬高阈值后无命中
    o2 = run("new_mining", **{"thresholds": {"ndvi_drop": 1.0}})
    assert o2["rule_summary"]["new_mining"]["candidate_pixels"] == 0
    # 已标定规则不标试算
    o3 = run("new_mining", calibrated_rules=["new_mining"])
    assert o3["patches"][0]["trial"] is False

    # 新增排土（BSI升+FVC降）
    bb = {"NDVI": const(30, 30, 0.5), "BSI": const(30, 30, 0.1), "FVC": const(30, 30, 0.4)}
    aa = {k: v.copy() for k, v in bb.items()}
    aa["BSI"][6:12, 6:12] = 0.4
    aa["FVC"][6:12, 6:12] = 0.2
    assert {x["rule"] for x in run("new_dump", bb, aa)["patches"]} == {"new_dump"}
    # 复垦恢复
    aa2 = {k: v.copy() for k, v in bb.items()}
    aa2["NDVI"][6:12, 6:12] = 0.7
    aa2["FVC"][6:12, 6:12] = 0.6
    aa2["BSI"][6:12, 6:12] = -0.1
    assert {x["rule"] for x in run("reclamation", bb, aa2)["patches"]} == {"reclamation"}
    # 新增积水
    bw = {**bb, "MNDWI": const(30, 30, -0.2)}
    aw = {**aa, "MNDWI": const(30, 30, -0.2)}
    aw["MNDWI"][6:12, 6:12] = 0.3
    assert {x["rule"] for x in run("new_water", bw, aw)["patches"]} == {"new_water"}
    # 热异常
    bt = {**bb, "LST": const(30, 30, 300.0)}
    at = {**aa, "LST": const(30, 30, 300.0)}
    at["LST"][6:12, 6:12] = 304.0
    out = mp.detect_changes(
        bt, at, p, project="P", periods=["t0", "t1"],
        series={"LST_BASELINE": const(30, 30, 300.0)},
        config={"priority": ["thermal_anomaly"], "min_area_m2": 100})
    assert {x["rule"] for x in out["patches"]} == {"thermal_anomaly"}


def test_m0701_vegetation_degradation_multiperiod_and_missing_indices():
    p = profile(h=30, w=30)
    base = {"NDVI": const(30, 30, 0.5), "BSI": const(30, 30, 0.1), "FVC": const(30, 30, 0.4)}
    series = {"NDVI": [const(30, 30, v) for v in (0.55, 0.45, 0.35, 0.25)]}
    out = mp.detect_changes(base, base, p, series=series, periods=["a", "b", "c", "d"],
                            config={"priority": ["veg_degradation"], "min_area_m2": 100})
    assert {x["rule"] for x in out["patches"]} == {"veg_degradation"}
    # 缺指标的规则记录排除原因而不是崩溃
    out2 = mp.detect_changes({"NDVI": const(30, 30, 0.5)},
                             {"NDVI": const(30, 30, 0.5)}, p,
                             config={"priority": ["new_dump", "reclamation"]})
    assert out2["rule_summary"]["new_dump"]["excluded_reasons"]
    assert out2["rule_summary"]["reclamation"]["excluded_reasons"]


def test_m0702_common_valid_noise_area_and_zone_split():
    p = profile(h=30, w=30)
    b, a = mining_scene()
    # 共同有效：FVC 全 NaN 时，依赖 FVC 的 new_dump 不出图斑
    a3 = {k: v.copy() for k, v in a.items()}
    a3["FVC"] = np.full((30, 30), np.nan)
    bb = {k: v.copy() for k, v in b.items()}
    bb["FVC"] = np.full((30, 30), np.nan)
    out = mp.detect_changes(bb, a3, p, project="P",
                            config={"priority": ["new_dump"], "min_area_m2": 100})
    assert out["patches"] == []
    # 噪声过滤 + 面积筛选记录前后面积
    b4 = {"NDVI": const(30, 30, 0.5), "BSI": const(30, 30, 0.1)}
    a4 = {"NDVI": const(30, 30, 0.5), "BSI": const(30, 30, 0.1)}
    a4["NDVI"][15, 15] = 0.0
    a4["BSI"][15, 15] = 0.5
    out4 = mp.detect_changes(b4, a4, p, config={"priority": ["new_mining"],
                                                "noise_kernel": 3, "min_area_m2": 100})
    s = out4["rule_summary"]["new_mining"]
    assert s["candidate_pixels"] == 1
    assert s["noise_removed_pixels"] >= 1 and out4["patches"] == []
    # 按分区切割：同一变化跨两个分区 -> 两个图斑
    b5, a5 = mining_scene(box_rc=(0, 0, 30, 30))
    p5 = profile(h=30, w=30, y0=300.0)
    zs = [zone("L", (0, 150, 300, 300)), zone("R", (0, 0, 300, 150))]
    out5 = mp.detect_changes(b5, a5, p5, zones=zs, project="P",
                             config={"priority": ["new_mining"], "min_area_m2": 100})
    assert {x["zone_id"] for x in out5["patches"]} == {"L", "R"}


def test_m0703_attributes_stable_id_export_and_evidence(tmp_path):
    p = profile(h=30, w=30)
    b, a = mining_scene()
    out = mp.detect_changes(b, a, p, project="P", periods=["t0", "t1"], out_dir=str(tmp_path),
                            config={"priority": ["new_mining"], "evidence": True})
    x = out["patches"][0]
    for k in ("patch_id", "project", "zone_id", "date", "centroid_x", "centroid_y",
              "centroid_lon", "centroid_lat", "area_m2", "diff", "rule", "confidence",
              "evidence", "review_status", "crs"):
        assert k in x, k
    assert x["diff"]["NDVI"] < 0 and x["diff"]["BSI"] > 0
    assert x["evidence"]["before_png"] and os.path.exists(x["evidence"]["before_png"])
    # 稳定编号跨次一致
    out2 = mp.detect_changes(b, a, p, project="P", periods=["t0", "t1"],
                             config={"priority": ["new_mining"]})
    assert out2["patches"][0]["patch_id"] == x["patch_id"]
    paths = mp.export_patches(out["patches"], p, str(tmp_path))
    assert set(paths) == {"gpkg", "shp", "csv"}
    for k, v in paths.items():
        assert os.path.exists(v), (k, v)


def test_m0704_four_state_review_rejected_excluded_and_trail():
    p = profile(h=30, w=30)
    b, a = mining_scene()
    out = mp.detect_changes(b, a, p, project="P",
                            config={"priority": ["new_mining"], "min_area_m2": 100})
    pid = out["patches"][0]["patch_id"]
    assert out["patches"][0]["review_status"] == "pending"
    p1 = mp.apply_review(out["patches"], pid, "field_check", reason="疑似新采掘，需核查")
    assert p1[0]["review_status"] == "field_check"
    p2 = mp.apply_review(p1, pid, "confirmed", category="new_mining", reason="现场确认")
    p3 = mp.apply_review(p2, pid, "rejected", reason="复核驳回")
    assert [h["to"] for h in p3[0]["review_history"]] == ["field_check", "confirmed", "rejected"]
    assert p3[0]["review_history"][-1]["version"] == 4
    summ = mp.confirmed_area(p3, unit="hm2")
    assert summ["confirmed_area"] == 0.0
    assert summ["counts"]["rejected"] == 1
    assert summ["rejected_excluded_area"] == pytest.approx(0.49, abs=1e-6)


# ============================ M08 ============================

def parcel(h=10, w=10, *, fvc_b=0.30, fvc_c=0.55, bsi_b=0.4, bsi_c=0.05,
           ctrl=0.60, series_vals=None, rsei_compatible=True, control=True):
    series_vals = series_vals or [0.30, 0.38, 0.45, 0.55]
    return {
        "parcel_id": "P001", "project": "某矿", "implementation_date": "2020-06",
        "before": {"date": "2019-06", "arrays": {"FVC": const(h, w, fvc_b),
                                                 "BSI": const(h, w, bsi_b)}},
        "after": {"date": "2021-06", "arrays": {"FVC": const(h, w, 0.40),
                                                "BSI": const(h, w, 0.20)}},
        "current": {"date": "2024-06", "arrays": {"FVC": const(h, w, fvc_c),
                                                  "BSI": const(h, w, bsi_c)}},
        "control": ({"date": "2024-06", "matches": True,
                     "arrays": {"FVC": const(h, w, ctrl)}} if control else None),
        "rsei": ({"compatible": rsei_compatible, "model": "RSEI-v2", "weights": "0.25/0.25",
                  "before": const(h, w, 0.3), "current": const(h, w, 0.5)}
                 if rsei_compatible else {"compatible": False, "model": "v1"}),
        "series": [{"date": f"20{20+i}-06", "arrays": {"FVC": const(h, w, v)}}
                   for i, v in enumerate(series_vals)],
    }


def test_m0801_archive_validation_and_noncomputable():
    p = profile()
    good = parcel()
    v = mr.validate_parcel(good)
    assert v["ok"] and v["dates"] == {"before": "2019-06", "after": "2021-06", "current": "2024-06"}
    bad = parcel()
    bad["before"]["date"] = "2025-06"  # 顺序错
    bad["control"] = None
    bad["rsei"] = {"compatible": False}
    v2 = mr.validate_parcel(bad)
    assert not v2["ok"]
    assert "relative_recovery_level" in v2["non_computable"]
    assert "eco_quality_change" in v2["non_computable"]
    rep = mr.compute_indicators(bad, p)
    assert rep["indicators"]["eco_quality_change"]["computed"] is False
    assert rep["indicators"]["relative_recovery_level"]["computed"] is False


def test_m0802_seven_indicators_fvc_increment_and_all_fields():
    p = profile()
    rep = mr.compute_indicators(parcel(), p)
    assert set(rep["indicators"]) == set(mr.SEVEN_KEYS)
    for k, ind in rep["indicators"].items():
        for field in ("formula", "periods", "unit", "effective_denominator",
                      "quality_label", "computed"):
            assert field in ind, (k, field)
    # 0.30 -> 0.55 = +25 百分点
    assert rep["indicators"]["fvc_increment"]["value"] == pytest.approx(25.0)
    assert rep["indicators"]["fvc_increment"]["unit"] == "百分点"
    assert rep["indicators"]["eco_quality_change"]["value"] == pytest.approx(0.2)
    assert rep["indicators"]["relative_recovery_level"]["value"] == pytest.approx(-0.05)


def test_m0802_bare_reduction_new_net_and_separate_conversion():
    p = profile()
    rep = mr.compute_indicators(parcel(), p, {"unit": "hm2"})[
        "indicators"]["bare_soil_reduction_area"]
    assert rep["value"] == pytest.approx(1.0, abs=1e-9)  # 1 hm² 裸土减少
    assert rep["detail"]["new_bare_area"] == 0.0
    assert rep["detail"]["net_reduction_area"] == pytest.approx(1.0)
    assert "to_water_or_built_area" in rep["detail"]


def test_m0802_relative_recovery_control_zero_no_ratio_and_rsei_incompatible():
    p = profile()
    rep = mr.compute_indicators(parcel(ctrl=0.0), p)["indicators"]["relative_recovery_level"]
    assert rep["detail"]["ratio"] is None
    assert rep["detail"]["ratio_reason"]
    rep2 = mr.compute_indicators(parcel(rsei_compatible=False), p)
    assert rep2["indicators"]["eco_quality_change"]["computed"] is False
    assert "禁止跨期比较" in rep2["indicators"]["eco_quality_change"]["reason"]


def test_m0802_stability_insufficient_evidence_and_secondary_degradation():
    p = profile()
    # 仅 2 期有效观测 -> 稳定性证据不足
    rep = mr.compute_indicators(parcel(series_vals=[0.3, 0.5]), p)
    assert rep["indicators"]["recovery_stability"]["quality_label"] == "证据不足"
    # 先恢复后退化 -> 二次退化面积 = 全地块
    out = mr.compute_indicators(parcel(series_vals=[0.2, 0.6, 0.3]), p, {"unit": "hm2"})
    sd = out["indicators"]["secondary_degradation_area"]
    assert sd["computed"] is True
    assert sd["value"] == pytest.approx(1.0, abs=1e-9)
    # 恢复后无观测 -> 不可计算
    out2 = mr.compute_indicators(parcel(series_vals=[0.2, 0.6]), p)
    assert out2["indicators"]["secondary_degradation_area"]["computed"] is False


def test_m0803_trend_data_suspected_vs_reviewed_separated():
    p = profile()
    pc = parcel()
    rep = mr.compute_indicators(pc, p)
    pc["reviewed_periods"] = ["2020-06"]
    td = mr.trend_data(rep, pc)
    assert len(td["trend_curve"]) == 4
    assert len(td["reviewed_curve"]) == 1
    assert td["trend_curve"][0]["source"] == "疑似改善（遥感线索）"
    assert td["reviewed_curve"][0]["source"] == "已复核改善（现场核查）"
    assert td["change_grade_map"] and len(td["grade_stacks"]) == 4
    assert {r["key"] for r in td["stats_table"]} == set(mr.SEVEN_KEYS)


def test_m0804_four_series_states_and_no_interpolation():
    cfg = {"min_observations": 3}
    s_fall = mr.classify_series([0.20, 0.35, 0.50, 0.40, 0.30, 0.22],
                                [f"202{i}-06" for i in range(6)], config=cfg)
    assert "先升后降" in s_fall["status"]
    s_rise = mr.classify_series([0.20, 0.30, 0.40, 0.50, 0.60],
                                [f"202{i}-06" for i in range(5)], config=cfg)
    assert s_rise["status"] == "持续改善"
    s_stable = mr.classify_series([0.50, 0.505, 0.498, 0.502, 0.50],
                                  [f"202{i}-06" for i in range(5)], config=cfg)
    assert s_stable["status"] == "长期稳定"
    s_missing = mr.classify_series([0.2, 0.4, None, 0.6, 0.7],
                                   [f"202{i}-06" for i in range(5)], config=cfg,
                                   min_coverage=0.9)
    assert s_missing["status"] == "缺测不可判定"
    assert any(e["note"].startswith("缺测") for e in s_missing["evidence"])
    # 同期窗口过滤后不足 -> 证据不足，绝不把缺测插补成达标
    s_season = mr.classify_series([0.5, 0.6, 0.7], ["2020-01", "2020-07", "2021-01"],
                                  season_window=[6], config=cfg)
    assert s_season["status"] in ("证据不足", "缺测不可判定")


def test_v15_facade_exposed_in_mining():
    for name in ("v15_zone_statistics", "v15_export_zones", "v15_detect_changes",
                 "v15_review_patch", "v15_export_patches", "v15_reclamation",
                 "v15_series_state", "v15_trend_data"):
        assert callable(getattr(mining, name)), name
    assert set(mining.V15_INTEGRATION) == {"M06", "M07", "M08"}
