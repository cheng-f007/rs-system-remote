"""RS-04 差值统计三态：可用 / 无有效像元 / 计算失败"""
import numpy as np

from backend import history


def test_true_zero_change_is_100_percent_stable():
    """真零变化：稳定 100%，可用，且无方向性结论"""
    r = history.diff_stat_state(np.zeros((8, 8)), th=0.02, index="NDVI")
    assert r["state"] == "available"
    assert r["stable_pct"] == 100.0
    assert r["improved_pct"] == 0.0 and r["degraded_pct"] == 0.0
    assert r["directional"] is False
    assert r["reason"] is None


def test_all_nan_is_no_valid_pixels():
    """全空值：不可用，返回空值与原因，禁止方向性结论"""
    r = history.diff_stat_state(np.full((8, 8), np.nan), th=0.02, index="NDVI")
    assert r["state"] == history.DIFF_NO_VALID
    assert r["improved_pct"] is None and r["degraded_pct"] is None
    assert r["stable_pct"] is None
    assert r["directional"] is False
    assert r["reason"]


def test_empty_array_is_no_valid_pixels():
    r = history.diff_stat_state(np.array([]))
    assert r["state"] == history.DIFF_NO_VALID
    assert r["valid_pct"] == 0.0


def test_computation_failure_is_distinct_state():
    """异常：计算失败，单独状态 + 原因，空值"""
    r = history.diff_stat_state("not-an-array", th=0.02, index="NDVI")
    assert r["state"] == history.DIFF_FAILED
    assert r["reason"] and "计算失败" in r["reason"]
    assert r["improved_pct"] is None and r["stable_pct"] is None
    assert r["directional"] is False


def test_positive_change_directional_for_higher_better():
    r = history.diff_stat_state(np.full((8, 8), 0.1), th=0.02, index="NDVI",
                                nv_full=64, pxkm2=0.0009)
    assert r["state"] == "available"
    assert r["improved_pct"] == 100.0 and r["degraded_pct"] == 0.0
    assert r["directional"] is True
    assert r["improved_km2"] > 0
    assert r["polarity"] == "higher_is_better"


def test_lower_is_better_polarity():
    """LST 升高代表退化：+0.1 计为变差"""
    r = history.diff_stat_state(np.full((8, 8), 0.1), th=0.02, index="LST")
    assert r["degraded_pct"] == 100.0 and r["improved_pct"] == 0.0
    assert r["polarity"] == "lower_is_better"


def test_partial_nan_reports_valid_ratio():
    arr = np.full((10, 10), np.nan)
    arr[0, 0] = 0.5
    r = history.diff_stat_state(arr, th=0.02, index="NDVI")
    assert r["state"] == "available"
    assert 0 < r["valid_pct"] < 100  # 有效像元占比（百分数）
    assert r["improved_pct"] == 100.0  # 仅对有效像元统计


def test_state_labels_are_chinese():
    assert history.DIFF_STATE_LABEL[history.DIFF_AVAILABLE] == "可用"
    assert history.DIFF_STATE_LABEL[history.DIFF_NO_VALID] == "无有效像元"
    assert history.DIFF_STATE_LABEL[history.DIFF_FAILED] == "计算失败"
