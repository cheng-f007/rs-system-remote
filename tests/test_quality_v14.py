# -*- coding: utf-8 -*-
"""V1.4 M05-01~07 跨期一致性与质量控制验收测试。

覆盖：标准网格/重采样策略/共同有效区与数据级别/FVC 基准端元/RSEI 三模式/
差值与时序一致性/三态质量报告。禁止跳过，全部为可执行断言。
"""
import numpy as np
import pytest
from rasterio.crs import CRS

from backend.indices import normalize as N
from backend.indices import quality as Q
from backend.indices import rsei as R
from backend.indices.geom import (GridAlignmentError, StandardGrid,
                                  align_to_standard, check_alignment,
                                  resampling_for, resample_to_grid)

GRID = StandardGrid.from_bounds((0, 0, 80, 80), (10, 10),
                                crs=CRS.from_epsg(32650), name="test-grid")


# ==================== M05-01 标准网格 ====================
def test_standard_grid_fields():
    g = GRID
    assert g.origin == (0.0, 80.0)
    assert g.resolution == (10.0, 10.0)
    assert g.shape == (8, 8)
    assert g.bounds == (0.0, 0.0, 80.0, 80.0)
    d = g.to_dict()
    for k in ("crs", "origin", "resolution", "rows", "cols", "transform", "bounds"):
        assert k in d
    assert d["rows"] == 8 and d["cols"] == 8


def test_rowcol_pixel_center_roundtrip():
    r, c = 3, 5
    x, y = GRID.pixel_center(r, c)
    assert GRID.rowcol(x, y) == (r, c)


def test_from_profile_matches_from_bounds():
    g = StandardGrid.from_profile({"transform": GRID.transform, "width": 8,
                                   "height": 8, "crs": GRID.crs})
    assert g.same_as(GRID)


def test_same_grid_identity_zero_copy():
    arr = np.ones((8, 8), np.float32)
    out, rec = align_to_standard(arr, GRID, GRID)
    assert out is arr and rec["action"] == "identity"


def test_integer_pixel_shift_exact_reindex():
    """整像元平移：按地理坐标重排，不变区数值严格不变（无插值假变化）"""
    src = np.arange(64, dtype=np.float32).reshape(8, 8)
    shifted = StandardGrid.from_bounds((10, 10, 90, 90), (10, 10),
                                       crs=GRID.crs)
    chk = check_alignment(GRID, shifted)
    assert chk["status"] == "OK" and chk["action"] == "reindex"
    out, _ = align_to_standard(src, GRID, shifted)
    np.testing.assert_array_equal(out[1:, :-1], src[:-1, 1:])


def test_half_pixel_shift_blocked():
    half = StandardGrid.from_bounds((5, -5, 85, 75), (10, 10), crs=GRID.crs)
    chk = check_alignment(GRID, half)
    assert chk["status"] == "BLOCK" and "半像元" in chk["reason"]
    with pytest.raises(GridAlignmentError, match="半像元"):
        align_to_standard(np.ones((8, 8), np.float32), GRID, half)
    out, rec = align_to_standard(np.ones((8, 8), np.float32), GRID, half,
                                 strict=False)
    assert out is None and rec["status"] == "BLOCK"


def test_different_crs_reprojects():
    g1 = StandardGrid.from_bounds((0, 0, 100, 100), (10, 10),
                                  crs=CRS.from_epsg(4326))
    g2 = StandardGrid.from_bounds((0, 0, 100, 100), (10, 10),
                                  crs=CRS.from_epsg(3857))
    chk = check_alignment(g1, g2)
    assert chk["status"] == "OK" and chk["action"] == "reproject"
    out, _ = align_to_standard(np.ones(g1.shape, np.float32), g1, g2)
    assert out.shape == g2.shape


def test_missing_crs_blocked():
    g = StandardGrid.from_bounds((0, 0, 80, 80), (10, 10), crs=None)
    chk = check_alignment(GRID, g)
    assert chk["status"] == "BLOCK" and "CRS" in chk["reason"]


# ==================== M05-02 重采样策略 ====================
def test_continuous_downsample_uses_average():
    rec = resampling_for("continuous", (10, 10), (20, 20))
    assert rec.method == "average" and rec.scale == (0.5, 0.5)
    assert "面积平均" in rec.note


def test_continuous_upsample_never_claims_new_detail():
    rec = resampling_for("reflectance", (20, 20), (10, 10))
    assert rec.method == "bilinear"
    assert rec.effective_resolution == (20.0, 20.0)
    assert "不增加真实分辨能力" in rec.note


def test_categorical_always_nearest():
    up = resampling_for("mask", (20, 20), (10, 10))
    down = resampling_for("class", (10, 10), (20, 20))
    assert up.method == down.method == "nearest"
    assert "不产生中间类别" in up.note


def test_average_downsample_preserves_quantity():
    g10 = StandardGrid.from_bounds((0, 0, 40, 40), (10, 10))
    g20 = StandardGrid.from_bounds((0, 0, 40, 40), (20, 20))
    arr = np.arange(16, dtype=np.float32).reshape(4, 4)
    out, rec = resample_to_grid(arr, g10, g20, kind="continuous")
    assert rec.method == "average" and out.shape == (2, 2)
    assert abs(float(np.nanmean(out)) - float(arr.mean())) < 1e-3


def test_bool_mask_nearest_keeps_dtype():
    g10 = StandardGrid.from_bounds((0, 0, 40, 40), (10, 10))
    g20 = StandardGrid.from_bounds((0, 0, 40, 40), (20, 20))
    m = np.zeros((4, 4), bool)
    m[1, 1] = True
    out, rec = resample_to_grid(m, g10, g20, kind="mask")
    assert out.dtype == bool and rec.method == "nearest"


# ==================== M05-03 跨传感器归一化 ====================
def test_common_valid_area_80_70_60():
    a = np.zeros(100, bool)
    b = np.zeros(100, bool)
    a[:80] = True                    # 前期有效 80
    b[20:90] = True                  # 后期有效 70，重合 60（索引 20~79）
    cv = Q.common_valid_area(a, b)
    assert cv.a_valid_pct == 80.0 and cv.b_valid_pct == 70.0
    assert cv.comparable_pct == 60.0 and cv.non_comparable_pct == 40.0
    assert cv.a_only_pct == 20.0 and cv.b_only_pct == 10.0
    assert cv.comparable_px == 60
    s = cv.summary()
    assert "只用共同有效像元" in s["note"]


def test_common_valid_insufficient_reason():
    a = np.zeros(100, bool); b = np.zeros(100, bool)
    a[:80] = True; b[20:90] = True   # 重合 60
    cv = Q.common_valid_area(a, b, min_coverage_pct=70)
    assert cv.block_reason and "低于要求" in cv.block_reason
    dis = Q.common_valid_area(np.ones(10, bool), np.zeros(10, bool))
    assert "没有共同有效像元" in dis.block_reason


def test_mismatched_mask_shape_blocked():
    with pytest.raises(ValueError, match="尺寸不同"):
        Q.common_valid_area(np.ones(4, bool), np.ones(5, bool))


def test_data_level_mismatch_blocks():
    a = {"scene_id": "a", "level": "L1", "source": "landsat"}
    b = {"scene_id": "b", "level": "L2", "source": "landsat"}
    r = N.check_level_compat(a, b)
    assert not r["ok"] and "禁止直接相减" in r["reason"]
    assert N.check_level_compat(a, b, allow_mixed=True)["ok"]


def test_same_level_passes():
    a = {"level": "L2", "source": "sentinel"}
    b = {"level": "L2", "source": "landsat"}
    assert N.check_level_compat(a, b)["ok"]


def test_thermal_indices_skip_reflective_norm():
    for idx in ("LST", "TVDI", "UTFVI"):
        assert N.skip_reflective_norm(idx)
    assert not N.skip_reflective_norm("NDVI")


def test_hist_match_line():
    u = np.linspace(0.01, 1.0, 5000)
    v = 1.1 * u + 0.02
    g, b = N.hist_match_line(u, v)
    assert abs(g - 1.1) < 0.01 and abs(b - 0.02) < 0.01
    assert N.fit_pair_guarded({"level": "L1"}, {"level": "L2"},
                              index="LST")["skipped_reason"] == "thermal"
    blocked = N.fit_pair_guarded({"level": "L1", "scene_id": "a"},
                                 {"level": "L2", "scene_id": "b"})
    assert blocked["blocked"] and "数据级别" in blocked["reason"]


# ==================== M05-04 FVC 基准端元 ====================
def test_fvc_half_at_midpoint_endmembers():
    spec = Q.FvcEndmemberSpec(0.05, 0.85, "v1")
    v = Q.fvc_from_ndvi(np.array([[0.45]], np.float32), spec)
    assert abs(float(v[0, 0]) - 0.5) < 1e-6


def test_endmember_validation():
    with pytest.raises(ValueError, match="植被端元必须大于"):
        Q.validate_endmembers(0.5, 0.5)
    with pytest.raises(ValueError, match="有限"):
        Q.validate_endmembers(np.nan, 0.8)


def test_baseline_estimate_is_locked_and_versioned():
    ndvi = np.linspace(0.02, 0.92, 4000, dtype=np.float32).reshape(50, 80)
    spec = Q.estimate_fvc_endmembers(ndvi, baseline_scene_id="base-2020")
    assert spec.veg > spec.soil and spec.version.startswith("fvc-em-")
    assert spec.baseline_scene_id == "base-2020"
    assert Q.estimate_fvc_endmembers(ndvi, baseline_scene_id="base-2020").version \
        == spec.version


def test_new_endmembers_new_version_and_recompute_note():
    old = Q.FvcEndmemberSpec(0.05, 0.85, "v1")
    new = Q.FvcEndmemberSpec(0.03, 0.80, "v2")
    note = Q.endmember_change_note(old, new)
    assert note and "整序列" in note and "不可混比" in note
    assert Q.endmember_change_note(old, old) is None


def test_save_load_endmember_spec(tmp_path):
    spec = Q.FvcEndmemberSpec(0.04, 0.82, "v3", samples={"p5": 0.04})
    p = tmp_path / "endmembers" / "v3.json"
    Q.save_endmember_spec(spec, p)
    loaded = Q.load_endmember_spec(p)
    assert loaded == spec


# ==================== M05-05 RSEI 三模式 ====================
class _RseiCtx:
    """无落盘的合成场景：复用与 test_rsei_weights 一致的极小 ctx 接口"""

    def __init__(self, seed=7, size=48, with_st=True, st_shift=0.0,
                 veg_boost=0.0, params=None):
        rng = np.random.default_rng(seed)
        n = size * size
        ndvi = np.linspace(0.05, 0.85, n).reshape(size, size).astype(np.float32)
        ndvi = np.clip(ndvi + rng.normal(0, 0.01, ndvi.shape) + veg_boost, -1, 1)
        self._bands = {
            "blue": (0.05 + 0.01 * rng.random(ndvi.shape)).astype(np.float32),
            "green": (0.08 + 0.02 * rng.random(ndvi.shape)).astype(np.float32),
            "red": (0.20 - 0.10 * ndvi).astype(np.float32),
            "nir": (0.15 + 0.45 * ndvi).astype(np.float32),
            "swir1": (0.30 - 0.12 * ndvi).astype(np.float32),
            "swir2": (0.25 - 0.10 * ndvi).astype(np.float32),
        }
        self._st = (312.0 - 18.0 * ndvi + rng.normal(0, 1.5, ndvi.shape)
                    + st_shift).astype(np.float32)
        self.paths = {k: k for k in self._bands}
        if with_st:
            self.paths["st"] = "ST_B10"
        self._params = dict(params or {})
        self.source = "landsat"
        self.scene = {"scene_id": f"ctx-{seed}", "source": "landsat"}
        self.profile = {"height": size, "width": size}
        self.total_px = n
        self.full_scene = False
        self.inside = None

    def p(self, name):
        return self._params

    def refl(self, name):
        return self._bands[name]

    def st(self):
        return self._st


def test_rsei_components_four_and_three():
    c4 = R.rsei_components(_RseiCtx())
    assert c4["names"] == ["greenness", "wetness", "dryness", "heat"]
    c3 = R.rsei_components(_RseiCtx(with_st=False))
    assert c3["names"] == ["greenness", "wetness", "dryness"]
    assert "heat" not in c3["components"]


def test_water_mask_applied_to_components():
    base = _RseiCtx(params={"water_mask": False})
    # 合成场景 MNDWI 在 -0.57~-0.33：阈值 -0.45 只剔高 NDVI 区
    masked = _RseiCtx(params={"water_mask": True, "water_th": -0.45})
    n0 = int(np.isfinite(R.rsei_components(base)["components"]["greenness"]).sum())
    n1 = int(np.isfinite(R.rsei_components(masked)["components"]["greenness"]).sum())
    assert n1 < n0


def test_fixed_model_recompute_is_frozen():
    ctx = _RseiCtx()
    run = R.run_rsei(ctx, save=False)
    model = R.build_rsei_model(ctx, run, mode="fixed")
    assert model.mode == "fixed" and model.version.startswith("rsei-")
    out = R.rsei_from_model(ctx, model, save=False)
    assert out["extra"]["model_frozen"] is True
    assert np.isfinite(out["arr"]).mean() > 0.9


def test_append_new_period_does_not_change_history():
    c0 = _RseiCtx(seed=11)
    model = R.build_rsei_model(c0, R.run_rsei(c0, save=False))
    a1 = R.rsei_from_model(c0, model, save=False)["arr"]
    R.run_rsei_joint([c0, _RseiCtx(seed=12, st_shift=3.0)], save=False)
    a2 = R.rsei_from_model(c0, model, save=False)["arr"]
    np.testing.assert_allclose(a1, a2, equal_nan=True)


def test_joint_mode_and_new_version_on_refit():
    a, b = _RseiCtx(seed=21), _RseiCtx(seed=22, st_shift=2.0)
    joint = R.run_rsei_joint([a, b], save=False)
    assert joint["model"].mode == "joint" and len(joint["results"]) == 2
    assert all(np.isfinite(r["arr"]).mean() > 0.8 for r in joint["results"])
    c = _RseiCtx(seed=23, veg_boost=0.25, st_shift=12.0)
    joint2 = R.run_rsei_joint([a, b, c], save=False)
    assert joint2["model"].version != joint["model"].version


def test_three_four_components_cannot_mix():
    chk = R.check_component_compatibility(
        {"names": ["greenness", "wetness", "dryness"]},
        {"names": ["greenness", "wetness", "dryness", "heat"]})
    assert not chk["ok"] and "禁止混比" in chk["reason"]


def test_pc1_direction_review():
    names = ["greenness", "wetness", "dryness", "heat"]
    good, gmsg = R.pc1_direction_review(
        {"greenness": 0.5, "wetness": 0.4, "dryness": -0.5, "heat": -0.3}, names)
    bad, bmsg = R.pc1_direction_review(
        {"greenness": -0.5, "wetness": -0.4, "dryness": 0.5, "heat": 0.3}, names)
    assert good and gmsg == ""
    assert not bad and "复核" in bmsg


# ==================== M05-06 差值与时序一致性 ====================
def test_diff_identical_is_zero():
    a = np.random.default_rng(1).normal(size=(6, 6)).astype(np.float32)
    d = Q.diff_arrays(a, a.copy())["arr"]
    assert np.nanmax(np.abs(d)) == 0.0


def test_diff_swapped_sign_reverses():
    rng = np.random.default_rng(2)
    a = rng.normal(size=(6, 6)).astype(np.float32)
    b = a + rng.normal(size=(6, 6)).astype(np.float32)
    d1 = Q.diff_arrays(a, b)["arr"]
    d2 = Q.diff_arrays(b, a)["arr"]
    np.testing.assert_allclose(d1, -d2, equal_nan=True)


def test_diff_no_valid_pixels_stats_empty():
    a = np.full((4, 4), np.nan, np.float32)
    b = np.full((4, 4), np.nan, np.float32)
    out = Q.diff_arrays(a, b)
    assert out["stats"]["empty"] is True and out["stats"]["mean"] is None
    assert not np.isfinite(out["arr"]).any()


def test_diff_common_valid_stats():
    a = np.ones(100, np.float32); b = np.ones(100, np.float32)
    ma = np.zeros(100, bool); mb = np.zeros(100, bool)
    ma[:80] = True; mb[20:90] = True
    out = Q.diff_arrays(a, b, ma, mb, interval_days=365)
    s = out["stats"]
    assert s["a_valid_pct"] == 80.0 and s["b_valid_pct"] == 70.0
    assert s["common_valid_pct"] == 60.0 and s["missing_pct"] == 40.0
    assert s["interval_days"] == 365 and s["valid_px"] == 60
    with_area = Q.diff_arrays(a, b, ma, mb, pixel_area_km2=0.01)["stats"]
    assert with_area["a_valid_km2"] == 0.8 and with_area["b_valid_km2"] == 0.7
    assert with_area["common_km2"] == 0.6 and with_area["missing_km2"] == 0.4


def test_diff_snapshot_stable_and_same():
    grid = GRID.to_dict()
    s1 = Q.make_diff_snapshot("NDVI", grid, "pif", {"method": "pif"})
    s2 = Q.make_diff_snapshot("NDVI", grid, "pif", {"method": "pif"})
    assert s1.same_as(s2) and s1.formula_version == Q.DIFF_FORMULA_VERSION
    s3 = Q.make_diff_snapshot("NDVI", grid, "hist", {"method": "hist"})
    assert not s1.same_as(s3)


def test_unified_grading_and_utfvi_note():
    vals = np.array([-0.5, -0.3, -0.1, 0.0, 0.1, 0.3, 0.5], np.float32)
    g = Q.grade_change(vals)
    assert len(np.unique(g)) == 7 and np.all(np.diff(g) > 0)
    note = Q.utfvi_temperature_note("UTFVI")
    assert note and "禁止" in note and "LST" in note
    assert Q.utfvi_temperature_note("NDVI") is None


# ==================== M05-07 三态质量报告 ====================
def test_quality_report_three_states():
    ok = Q.QualityReport("s", "NDVI")
    assert ok.status == Q.OK and ok.publishable
    ok.warn("mask_coverage", "共同有效区偏少")
    assert ok.status == Q.WARN and ok.publishable
    ok.block("missing_band", "缺少红光波段")
    assert ok.status == Q.BLOCK and not ok.publishable
    assert ok.flags()["processing_flag"] == "blocked"


def test_strict_mode_escalates_fallback():
    loose = Q.QualityReport(strict=False)
    loose.warn("model_fallback", "固定区间缺失，回退逐景")
    assert loose.status == Q.WARN
    strict = Q.QualityReport(strict=True)
    strict.warn("model_fallback", "固定区间缺失，回退逐景", strict_block=True)
    assert strict.status == Q.BLOCK and not strict.publishable


def test_flags_are_single_source_for_all_channels():
    r = Q.QualityReport("s", "RSEI", strict=True)
    r.warn("sensor_diff", "跨传感器", strict_block=True)
    f = r.flags()
    assert f == r.to_dict()["flags"]
    assert f["status"] == "BLOCK" and f["n_block"] == 1
    assert f["publishable"] is False and len(f["blocks"]) == 1


def test_check_missing_bands_and_level():
    r = Q.check_missing_bands(Q.QualityReport(), {"bands": {"red": "x"}},
                              ["red", "nir"])
    assert r.status == Q.BLOCK
    assert any("nir" in i.message for i in r.issues)
    r2 = Q.check_data_level(Q.QualityReport(), "L1", "L2")
    assert r2.status == Q.BLOCK


def test_check_grid_block_and_resample_note():
    r = Q.check_grid(Q.QualityReport(),
                     {"status": "BLOCK", "reason": "半像元偏移"})
    assert r.status == Q.BLOCK
    rec = resampling_for("reflectance", (20, 20), (10, 10))
    r2 = Q.check_resample(Q.QualityReport(), rec)
    assert r2.status == Q.WARN
    assert "双线性" in r2.issues[0].message and "不增加真实分辨能力" in \
        r2.issues[0].message


def test_check_distribution_empty():
    r = Q.check_distribution(Q.QualityReport(), np.full((3, 3), np.nan))
    assert r.status == Q.BLOCK and any(i.code == "empty_result" for i in r.issues)


def test_build_quality_report_end_to_end():
    ma = np.zeros(100, bool); mb = np.zeros(100, bool)
    ma[:80] = True; mb[20:90] = True
    cv = Q.common_valid_area(ma, mb)
    r = Q.build_quality_report(
        "s1", "NDVI", strict=True,
        scene={"bands": {"red": "r", "nir": "n"}}, needed=["red", "nir"],
        validity=cv, level_a="L2", level_b="L2",
        source_a="landsat", source_b="landsat",
        arr=np.linspace(0, 1, 100))
    assert r.status == Q.OK and r.publishable
    assert r.flags()["processing_flag"] == "ok"
