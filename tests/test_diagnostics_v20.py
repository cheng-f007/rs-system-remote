# -*- coding: utf-8 -*-
"""RS-10/11/15 诊断、验证口径与 InSAR 图件配对测试（V2.0）。

全部用注入式 mock / 合成数组，不执行 pip install、不下载 SAM 权重、
不做真实 SAM/LightGBM 训练，避免依赖目标机的 375MB 模型文件。
"""
import json
import os
import re

import numpy as np
import pytest
from rasterio.transform import from_origin

from backend import buildings as B
from backend.eco import ml as ML
from backend.insar import pipeline as IN


# ============================================================
# RS-10：依赖不可用原因四类细分
# ============================================================
def _sam_importer(exc=None, module=None):
    def _imp(name):
        assert name == "samgeo"
        if exc is not None:
            raise exc
        return module if module is not None else object()
    return _imp


def _missing(name):
    return ModuleNotFoundError(f"No module named '{name}'", name=name)


def test_diagnose_sam_not_installed():
    d = B.diagnose_sam(importer=_sam_importer(exc=_missing("samgeo")))
    assert d["available"] is False
    assert d["kind"] == "not_installed"
    assert "pip install" in d["reason"] and "segment-geospatial" in d["reason"]
    assert "samgeo" in d["detail"]["exception"]


@pytest.mark.parametrize("exc", [
    OSError("[WinError 126] 找不到指定的模块"),
    ImportError("DLL load failed while importing samgeo: 找不到指定的模块"),
])
def test_diagnose_sam_dll_load_failed(exc):
    """Windows 上 DLL 失败可能是 OSError 也可能是 ImportError，两者都要识别。"""
    d = B.diagnose_sam(importer=_sam_importer(exc=exc))
    assert d["kind"] == "dll_load_failed" and d["available"] is False
    assert "动态库" in d["reason"] and "VC++" in d["reason"]


def test_diagnose_sam_weight_missing():
    d = B.diagnose_sam(importer=_sam_importer(), exists=lambda p: False)
    assert d["kind"] == "weight_missing" and d["available"] is False
    assert "sam_vit_b_01ec64.pth" in d["reason"]
    assert "models" in d["reason"]
    assert d["detail"]["stage"] == "weight"


def test_diagnose_sam_runtime_error_from_probe():
    def probe():
        raise RuntimeError("CUDA out of memory")
    d = B.diagnose_sam(importer=_sam_importer(), exists=lambda p: True, probe=probe)
    assert d["kind"] == "runtime_error" and d["available"] is False
    assert "运行时错误" in d["reason"] and "CUDA out of memory" in d["reason"]


def test_diagnose_sam_ok():
    d = B.diagnose_sam(importer=_sam_importer(), exists=lambda p: True,
                       probe=lambda: None)
    assert d["available"] is True and d["kind"] == "ok"
    assert d["detail"]["stage"] == "ok"


def test_sam_engine_uses_diagnostic_as_single_error_entry(monkeypatch):
    """_sam_engine 不再把缺依赖/缺权重混成一句「未安装」。"""
    monkeypatch.setattr(B, "diagnose_sam", lambda *a, **k: {
        "available": False, "kind": "weight_missing",
        "reason": "SAM 模型权重缺失：Fake.pth", "detail": {}})
    with pytest.raises(RuntimeError, match="权重缺失"):
        B._sam_engine("vit_l", 16, "cpu")


@pytest.mark.parametrize("exc,kind,word", [
    (_missing("lightgbm"), "not_installed", "pip install lightgbm"),
    (OSError("[WinError 126] 动态库加载失败"), "dll_load_failed", "VC++"),
    (ImportError("DLL load failed while importing lightgbm"), "dll_load_failed", "动态库"),
    (RuntimeError("torch schema mismatch"), "runtime_error", "运行时错误"),
])
def test_diagnose_lightgbm_kinds(exc, kind, word):
    def importer():
        raise exc
    d = ML.diagnose_lightgbm(importer=importer)
    assert d["kind"] == kind and d["available"] is False
    assert word in d["reason"]


def test_status_exposes_kind_and_validation_fields(monkeypatch):
    monkeypatch.setattr(ML, "diagnose_lightgbm", lambda: {
        "available": False, "kind": "dll_load_failed",
        "reason": "LightGBM 动态库加载失败", "detail": "WinError 126"})
    st = ML.status()
    assert st["kind"] == "dll_load_failed"
    assert st["reason"] == "LightGBM 动态库加载失败"
    assert "validation_method" in st and "validation_label" in st
    assert "feature_order" in st and "classes" in st


# ============================================================
# RS-11：验证口径标签 / 严格模式 / 版本与激活一致性
# ============================================================
def test_new_version_id_has_unique_suffix():
    ids = [ML._new_version_id() for _ in range(8)]
    assert len(set(ids)) == len(ids), "连续训练同秒不能重名"
    assert all(re.fullmatch(r"eco_v\d{8}_\d{6}_[0-9a-f]{4}", v) for v in ids)


def _sample_arrays(n, n_classes):
    rows = np.arange(n) % 100
    cols = np.arange(n) // 100
    y = (np.arange(n) % n_classes).astype(np.int64)
    return y, rows, cols


def test_validation_label_few_samples():
    tr, va, info = ML.plan_validation(*_sample_arrays(80, 7))
    assert info["validation_method"] == "stratified-random"
    assert info["validation_degraded"] is True
    assert info["validation_label"] == ML.VALIDATION_LABELS["stratified-random"]
    assert "空间分块留出验证" in info["validation_sample_advice"]
    assert "有效样本 80 < 500" in info["validation_degradation_reason"]
    assert tr.size + va.size == 80


def test_validation_label_few_classes():
    _, _, info = ML.plan_validation(*_sample_arrays(600, 2))
    assert info["validation_method"] == "stratified-random"
    assert info["n_classes"] == 2
    assert "类别数 2 < 3" in info["validation_degradation_reason"]
    assert "补充样本" in info["validation_sample_advice"]


def test_validation_label_normal_spatial_holdout():
    tr, va, info = ML.plan_validation(*_sample_arrays(600, 7))
    assert info["validation_method"] == "spatial-holdout"
    assert info["validation_degraded"] is False
    assert "空间分块留出验证" in info["validation_label"]
    assert info["validation_sample_advice"] is None
    assert tr.size + va.size == 600


def test_strict_mode_refuses_degradation_and_asks_for_more_samples():
    y, rows, cols = _sample_arrays(80, 7)
    with pytest.raises(ML.MLError, match="严格验收模式.*补充样本"):
        ML.plan_validation(y, rows, cols, strict_mode=True)


def test_strict_mode_refuses_incomplete_spatial_val():
    y, rows, cols = _sample_arrays(600, 7)
    _, va, _ = ML.acc.spatial_holdout(rows, cols, 0.2, 64, 42)
    y = np.ones(600, np.int64)
    y[np.setdiff1d(np.arange(600), va)] = np.arange(600 - va.size) % 7
    with pytest.raises(ML.MLError, match="严格验收模式.*空间分块验证不可用"):
        ML.plan_validation(y, rows, cols, strict_mode=True)


class _FakeBooster:
    def predict(self, X):
        cls = (np.nan_to_num(X[:, 0]) * 10).astype(int) % 7
        out = np.full((len(X), 7), 0.01, np.float32)
        out[np.arange(len(X)), cls] = 0.9
        return out

    def save_model(self, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("fake-lgbm-model")

    def current_iteration(self):
        return 1


class _FakeLGB:
    class Dataset:
        def __init__(self, X, label=None, **kw):
            self.X, self.label = X, label

    @staticmethod
    def train(params, dtrain, num_boost_round=10):
        return _FakeBooster()

    @staticmethod
    def Booster(model_file):
        return _FakeBooster()


@pytest.fixture()
def fake_train_env(monkeypatch, tmp_path):
    """轻量训练替身：保留真实特征堆叠/精度评价/落盘，只替换 LightGBM 与样本源。"""
    models = tmp_path / "models"
    monkeypatch.setattr(ML, "MODELS_DIR", str(models))
    monkeypatch.setattr(ML, "ACTIVE_FILE", str(models / "active.json"))
    monkeypatch.setattr(ML, "LGB_AVAILABLE", True)
    monkeypatch.setattr(ML, "lgb", _FakeLGB)
    monkeypatch.setattr(ML, "_eco_ml_dir",
                        lambda sid: str(tmp_path / "results" / sid / "ECO_ML"))

    shape = (32, 32)
    feats = {k: np.full(shape, float(i) + 0.5, np.float32)
             for i, k in enumerate(ML.FEATURE_ORDER)}
    prof = {"height": shape[0], "width": shape[1],
            "transform": from_origin(500000.0, 4200000.0, 10.0, 10.0),
            "crs": "EPSG:32649", "_sensor": "4B"}

    def build_features(sid, *a, **k):
        return feats, dict(prof), list(ML.FEATURE_ORDER)

    def samples(sid, **kw):
        n = 120
        return {"rows": np.arange(n) % 32, "cols": np.arange(n) // 32,
                "y": (np.arange(n) % 7).astype(np.int64)}

    monkeypatch.setattr(ML, "build_feature_arrays", build_features)
    monkeypatch.setattr(ML.smp, "samples_from_tree", samples)
    return models


def test_train_meta_labels_validation_method_and_active_version(fake_train_env):
    msgs = []
    out = ML.train(["A"], update=lambda p, m="": msgs.append(m))
    assert out["validation_method"] == "stratified-random"   # 120 < 500
    assert out["validation_label"] == ML.VALIDATION_LABELS["stratified-random"]
    assert out["activated"] is True
    assert out["active_version"] == out["version"]
    assert any("已保存并激活" in m and out["version"] in m for m in msgs)

    meta = json.loads((fake_train_env / out["version"] / "meta.json").read_text(
        encoding="utf-8"))
    assert meta["validation_method"] == out["validation_method"]
    assert meta["validation_label"] == out["validation_label"]
    assert meta["validation_degraded"] is True
    assert meta["active_version"] == out["version"]
    assert meta["validation_label"] in meta["boundary_note"]
    assert "验证集精度" not in out["note"]

    st = ML.status()
    assert st["active_model"] == out["version"]
    assert st["validation_method"] == out["validation_method"]


def test_two_consecutive_trainings_keep_active_version_consistent(fake_train_env):
    msgs_a, msgs_b = [], []
    a = ML.train(["A"], update=lambda p, m="": msgs_a.append(m))
    b = ML.train(["B"], update=lambda p, m="": msgs_b.append(m))
    assert a["version"] != b["version"]
    assert b["activated"] is False
    assert b["active_version"] == a["version"]
    assert any("活动版本仍为" in m and a["version"] in m for m in msgs_b)

    st = ML.status()
    assert st["active_model"] == a["version"]     # 新版本不会偷换活动指针
    pred = ML.predict("B", update=lambda p, m="": None)
    assert pred["model_version"] == a["version"]  # 未显式指定版本时实际用的就是活动版
    assert pred["active_version"] == a["version"]
    with open(pred["meta"], encoding="utf-8") as f:
        assert json.load(f)["model_version"] == a["version"]


def test_set_active_then_predict_and_status_agree(fake_train_env):
    a = ML.train(["A"], update=lambda p, m="": None)
    b = ML.train(["B"], update=lambda p, m="": None)
    assert ML.set_active(b["version"])["ok"] is True
    assert ML.status()["active_model"] == b["version"]
    pred = ML.predict("A", update=lambda p, m="": None)
    assert pred["model_version"] == b["version"]
    assert pred["active_version"] == b["version"]


def test_compare_rejects_model_version_mismatch(fake_train_env, monkeypatch):
    from backend.eco import codes as eco_codes

    d = ML._eco_ml_dir("S")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"model_version": "eco_vAAAA_0000_aaaa"}, f)
    import rasterio
    with rasterio.open(os.path.join(d, "codes.tif"), "w", driver="GTiff",
                       width=2, height=2, count=1, dtype="uint8",
                       transform=from_origin(10.0, 20.0, 1.0, 1.0)) as dst:
        dst.write(np.ones((2, 2), np.uint8), 1)
    prof = {"height": 2, "width": 2,
            "transform": from_origin(10.0, 20.0, 1.0, 1.0)}
    monkeypatch.setattr(eco_codes, "load_codes",
                        lambda sid: (np.ones((2, 2), np.uint8), prof, None))
    with pytest.raises(ML.MLError, match="不一致"):
        ML.compare("S", version="eco_vBBBB_0000_bbbb")


# ============================================================
# RS-15：InSAR 图件配对、单位与日期差优先级
# ============================================================
def test_pair_priority_labels_for_0_1_2_3_days():
    expect = {0: "same_day", 1: "adjacent_day", 2: "short_2d", 3: "short_3d"}
    for days, tier in expect.items():
        p = IN.pair_priority(days)
        assert p["tier"] == tier and p["rank"] == days
        assert "date diff=%d" % days in p["label"]
    assert IN.pair_priority(0)["label"] != IN.pair_priority(1)["label"]
    assert IN.pair_priority(7)["tier"] == "long_baseline"
    assert IN.pair_priority(None)["tier"] == "unknown"


def test_suggest_pairs_ranks_same_day_before_adjacent(monkeypatch):
    def scene(sid, date):
        return {"scene_id": sid, "name": sid, "date": date, "beam": "Q1",
                "pol": ["HH"], "satellite": "LT-1", "mode": "N"}
    scenes = [scene("a", "2026-01-01"), scene("b", "2026-01-01"),
              scene("c", "2026-01-02"), scene("d", "2026-01-03"),
              scene("e", "2026-01-04")]
    monkeypatch.setattr(IN, "list_sar_scenes", lambda: scenes)
    pairs = IN.suggest_pairs(limit=50)
    assert pairs[0]["days"] == 0 and pairs[0]["tier"] == "same_day"
    days_seq = [p["days"] for p in pairs]
    assert days_seq == sorted(days_seq), "同日→相邻→2/3天必须按序排列"
    assert all(p["priority_label"] for p in pairs)
    tiers = {p["days"]: p["tier"] for p in pairs}
    assert tiers[0] == "same_day" and tiers[1] == "adjacent_day"
    assert tiers[2] == "short_2d" and tiers[3] == "short_3d"


def _fake_phase_payload():
    h = w = 16
    rng = np.random.default_rng(2)
    filt = rng.normal(size=(h, w)).astype(np.float32)
    prof = {"height": h, "width": w,
            "transform": from_origin(500000.0, 4200000.0, 10.0, 10.0),
            "crs": "EPSG:32649"}
    off = {"ok": True, "mean": [0.1, 0.2], "rows": np.zeros(1, int),
           "cols": np.zeros(1, int), "drow": np.zeros(1), "dcol": np.zeros(1),
           "ncc": np.array([0.9])}
    quality = {"residues": 1, "density": 0.001, "threshold": 0.002,
               "low_confidence": False, "suggestion": ""}
    return {
        "master_scene": {"name": "M", "date": "2026-01-01", "scene_id": "m"},
        "slave_scene": {"name": "S", "date": "2026-01-02", "scene_id": "s"},
        "sar_m": {"beam": "Q1", "mode": "N"}, "sar_s": {"beam": "Q1", "mode": "N"},
        "pol": "HH", "lam": 0.2384057, "inc_deg": 35.0, "bperp": 50.0,
        "orbit_dir": "ASCENDING（升轨）", "meta_warnings": [],
        "days": 1, "is_bist": False,
        "unw": np.cumsum(filt, axis=1).astype(np.float32), "filt": filt,
        "coh": np.full((h, w), 0.8, np.float32), "valid": np.ones((h, w), bool),
        "ml_intf": np.ones((h, w), np.complex64),
        "ml_m": np.ones((h, w), np.complex64),
        "ml_s": np.ones((h, w), np.complex64),
        "prof": prof, "prof_orig": prof, "looks": 1, "off": off,
        "resid": 0.1, "quality": quality,
    }


def test_run_pair_emits_paired_outputs_and_units(monkeypatch, tmp_path):
    root = tmp_path / "results"
    monkeypatch.setattr(IN, "get_results_root", lambda: str(root))
    monkeypatch.setattr(IN, "pair_phase",
                        lambda m, s, opts=None, update=None: _fake_phase_payload())
    report = IN.run_pair("m", "s", {"detrend": False}, update=lambda p, m="": None)
    out_dir = report["outputs"]["dir"]
    outs = report["outputs"]

    assert len(outs["paired_outputs"]) == 4
    assert [g["kind"] for g in outs["paired_outputs"]] == [
        "filtered_phase", "coherence", "unwrapped_phase", "los_displacement"]
    for group in outs["paired_outputs"] + outs["extra_outputs"]:
        for key in ("tif", "png"):
            if key in group:
                assert (os.path.isfile(os.path.join(out_dir, group[key]))), group[key]
    assert os.path.isfile(os.path.join(out_dir, "unwrapped_preview.png"))
    assert outs["unwrapped_preview"] == "unwrapped_preview.png"

    with open(os.path.join(out_dir, "preview_units.json"), encoding="utf-8") as f:
        units = json.load(f)
    assert "rad" in units["unwrapped_preview.png"]
    assert "独立图件" in units["unwrapped_preview.png"]
    assert "mm" in units["displacement_preview.png"]
    assert units == outs["units"]
    assert report["pair_priority"]["tier"] == "adjacent_day"
    assert any("一一配对" in n and "rad" in n for n in report["notes"])
