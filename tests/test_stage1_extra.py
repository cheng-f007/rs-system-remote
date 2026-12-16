"""阶段一 D01-D03 补测：公式波段、分区坐标四态、批处理重试与恢复。

不修改交接包附件 tests/test_stage1_download.py 的任何断言；本文件为增补。
"""
import json

import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box, mapping, Polygon

from backend import mine_stats as ms
from backend.downloader import jobs
from backend.indices import registry
from backend import batch


# ---------------- D01：公式波段与注册表一致 ----------------
@pytest.mark.parametrize("idx,formula,expect", [
    ("NDWI", "ndwi", {"green", "nir"}),          # 原始 McFeeters G-NIR
    ("NDWI", "mndwi", {"green", "swir1"}),       # 默认 MNDWI
    ("EVI", "evi2", {"red", "nir"}),             # EVI2 免蓝
    ("AWEI", "non_shadow", {"green", "nir", "swir1", "swir2"}),  # 非阴影免蓝
])
def test_s1_formula_bands_match_registry(idx, formula, expect):
    params = {idx: {"formula": formula}}
    assert set(registry.needs_for(idx, params)) == expect
    assert set(jobs.required_bands([idx], with_quality=False, params=params)) == expect
    # 下载计划与计算共用同一份最终参数
    plan = jobs.build_asset_plan([idx], {"source": "sentinel", "product_id": "S"},
                                 cached={}, params=params)
    assert set(plan["necessary"]) == expect | {"scl"}


def test_s1_index_bands_no_formula_unchanged():
    """无公式参数时保持默认映射（历史零回归）。"""
    assert set(jobs.required_bands(["NDWI"], with_quality=False)) == {"green", "swir1"}
    assert set(jobs.required_bands(["EVI"], with_quality=False)) == {"blue", "nir", "red"}


# ---------------- D02：分区坐标四态 ----------------
def _prof(crs="EPSG:32649"):
    return {"crs": crs, "transform": from_origin(500000, 4300000, 10, 10),
            "width": 20, "height": 20}


def test_s1_zone_same_crs():
    """同坐标系：投影坐标几何 + UTM 成果，直接烧录 200 像元。"""
    prof = _prof()
    z = {"zone_id": "same", "crs": "EPSG:32649",
         "geometry": box(500000, 4299800, 500100, 4300000)}
    assert int(ms.rasterize_zone(z, prof).sum()) == 200


def test_s1_zone_with_hole():
    """带孔：外环 10×20、内孔 2×10，孔像元保持 False。"""
    prof = _prof()
    outer = box(500000, 4299800, 500100, 4300000)
    hole = box(500020, 4299800, 500040, 4300000)
    poly = Polygon(outer.exterior.coords, [hole.exterior.coords])
    z = {"zone_id": "hole", "crs": "EPSG:32649", "geometry": poly}
    mask = ms.rasterize_zone(z, prof)
    assert int(mask.sum()) == 200 - 40  # 孔 2 列 × 20 行 = 40，余 160


def test_s1_zone_missing_crs_recorded():
    """缺坐标系：视为已在成果坐标系，但诊断中标注 crs_inferred，不静默掩盖。"""
    prof = _prof()
    z = {"zone_id": "nocrs", "geometry": box(500000, 4299800, 500100, 4300000)}
    pz = ms.projected_zone(z, prof)
    assert pz.get("crs_inferred") == "EPSG:32649"
    assert int(ms.rasterize_zone(z, prof).sum()) == 200


def test_s1_zone_no_intersection_zero_with_reason():
    """无交集：合法 0 像元，但空原因写明几何与栅格不匹配。"""
    prof = _prof()
    z = {"zone_id": "far", "crs": "EPSG:32649",
         "geometry": box(600000, 4399800, 600100, 4400000)}
    arr = np.ones((20, 20), float)
    rep = ms.zonal_stats(arr, prof, [z])
    rec = rep["records"][0]
    assert rec["valid_pixels"] == 0
    assert rec["empty_reason"] and "无有效像元" in rec["empty_reason"]
    assert "far" in rep["diagnostics"]["out_of_bounds"]


def test_s1_zone_projection_failure_not_silent_zero():
    """投影失败必须显式抛错，不得把失败显示为正常零结果。"""
    prof = _prof()
    z = {"zone_id": "bad", "crs": "NOT_A_CRS", "geometry": box(111, 38, 111.01, 38.01)}
    with pytest.raises(ValueError, match="坐标系.*无法识别|投影.*失败"):
        ms.rasterize_zone(z, prof)


# ---------------- D03：批处理重试与恢复 ----------------
def test_s1_batch_transient_retry(monkeypatch, tmp_path):
    """短暂占用一次后重试成功（与附件同语义，独立复核）。"""
    monkeypatch.setattr(batch, "BATCHES_PATH", str(tmp_path / "batches.json"))
    orig = batch.os.replace
    calls = []

    def once(src, dst):
        if str(dst) == batch.BATCHES_PATH and not calls:
            calls.append(1)
            raise PermissionError(13, "transient")
        return orig(src, dst)

    monkeypatch.setattr(batch.os, "replace", once)
    obj = batch.create_batch(items=[{"scene_id": "S", "index": "NDVI", "project_id": "P"}])
    assert batch.get_batch(obj["batch_id"])["batch_id"] == obj["batch_id"]


def test_s1_batch_permanent_failure_preserves_old(monkeypatch, tmp_path):
    """永久失败：明确告警并保全旧记录。"""
    monkeypatch.setattr(batch, "BATCHES_PATH", str(tmp_path / "batches.json"))
    orig = batch.os.replace
    obj = batch.create_batch(items=[{"scene_id": "S1", "index": "NDVI", "project_id": "P"}])
    old = json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))

    def always(src, dst):
        raise PermissionError(13, "permanent")

    monkeypatch.setattr(batch.os, "replace", always)
    with pytest.raises(PermissionError):
        batch.create_batch(items=[{"scene_id": "S2", "index": "BSI", "project_id": "P"}])
    cur = json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))
    assert cur == old  # 旧记录完整保全


def test_s1_batch_concurrent_save_no_tmp_leak(monkeypatch, tmp_path):
    """并发多写者：独立临时文件避免互相覆盖与 WinError 5，无 .tmp 残留、无漏项。"""
    import threading
    monkeypatch.setattr(batch, "BATCHES_PATH", str(tmp_path / "batches.json"))
    errors = []
    ids = []

    def worker(i):
        try:
            obj = batch.create_batch(items=[{"scene_id": f"S{i}", "index": "NDVI",
                                             "project_id": "P"}])
            ids.append(obj["batch_id"])
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len(set(ids)) == 12
    all_ids = {b["batch_id"] for b in batch.list_batches()}
    assert set(ids) <= all_ids  # 无漏项
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]  # 无临时残留


def test_s1_batch_reload_preserves_all_items(monkeypatch, tmp_path):
    """重启恢复：重新加载后子项数量与状态一致，无重复执行。"""
    monkeypatch.setattr(batch, "BATCHES_PATH", str(tmp_path / "batches.json"))
    obj = batch.create_batch(items=[
        {"scene_id": f"S{i}", "index": "NDVI", "project_id": "P"} for i in range(25)])
    loaded = batch.get_batch(obj["batch_id"])
    assert len(loaded["items"]) == 25
    assert all(it["status"] == "pending" and it["attempts"] == 0
               for it in loaded["items"])  # 未重复执行
