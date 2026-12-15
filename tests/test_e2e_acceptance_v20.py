# -*- coding: utf-8 -*-
"""端到端验收补充用例（任务书第 14 章 E2E-03/04/05 的合成样本部分）。

* E2E-03 质量优选：整景少云矿内多云 / 整景多云矿内清晰 / 质量未知三景排序；
  质量未知不得被当作优质排到已核实候选之前。
* E2E-04 按需补齐：NDVI→FVC→NDMI→NDRE 所需波段逐级补齐，红边仅 NDRE 需要，
  已有缓存第二次同模板请求无新增下载（missing/needs_update 为空）。
* E2E-05 公式与模板：九套模板 × 各传感器适用性，缺热红外不产生伪 LST
  （LST/TVDI/UTFVI 不适用，RSEI 降级三分量并给原因），全入口可解析。
"""
import pytest

from backend import selection as sel
from backend import templates as T
from backend.downloader import jobs
from backend.indices import registry


# ---------------- E2E-03 质量优选 ----------------
def _cand(pid, verified=True, effective=90, cloud_union=5, cloud=10):
    q = ({"verified": True, "effective_pct": effective,
          "cloud_shadow_union_pct": cloud_union} if verified else {})
    return {"product_id": pid, "coverage": 98, "source": "sentinel",
            "date": "2023-06-15", "confirmed_assets": ["red", "nir"],
            "cloud": cloud, "quality": q}


def test_e2e_03_quality_preference_and_unknown_not_premium():
    # 甲：整景少云（cloud=5）但矿内多云（union=70）
    # 乙：整景多云（cloud=60）但矿内清晰（union=8）
    # 丙：质量未知（无 quality 字段，cloud 很低）
    a = _cand("A", effective=40, cloud_union=70, cloud=5)
    b = _cand("B", effective=88, cloud_union=8, cloud=60)
    c = {"product_id": "C", "coverage": 98, "source": "sentinel",
         "date": "2023-06-15", "confirmed_assets": ["red", "nir"],
         "cloud": 3}                               # 质量未知
    cfg = sel.load_scoring_config()
    ranked = sel.rank_candidates([c, a, b], config=cfg,
                                 ctx={"target_date": "2023-06-15"})
    ids = [r["product_id"] for r in ranked]
    # 已核实且矿内清晰者排在质量未知之前
    assert ids.index("B") < ids.index("C")
    assert ranked[0]["product_id"] == "B"
    # 未知项无有效质量分项，标注 quality_verified=False，不得判为优质
    rec_c = next(r for r in ranked if r["product_id"] == "C")
    assert rec_c["quality_verified"] is False
    assert rec_c["per_item"]["effective"]["known"] is False

    # 预筛按项目阈值过滤（云量/覆盖度）
    kept, rejected = sel.prescreen(
        [{"product_id": "A", "cloud": 5, "coverage": 98, "source": "sentinel"},
         {"product_id": "B", "cloud": 60, "coverage": 98, "source": "sentinel"}],
        {"max_cloud": 50, "min_coverage": 80})
    assert [x["product_id"] for x in kept] == ["A"]
    assert "云量" in rejected[0][1]


# ---------------- E2E-04 按需补齐 ----------------
def test_e2e_04_bands_grow_incrementally_and_red_edge_on_demand():
    b_ndvi = jobs.required_bands(["NDVI"])
    assert set(b_ndvi) >= {"red", "nir"} and "re" not in b_ndvi
    b_fvc = jobs.required_bands(["NDVI", "FVC"])
    assert set(b_fvc) == set(b_ndvi)                  # FVC 复用同一对波段
    b_ndmi = jobs.required_bands(["NDVI", "FVC", "NDMI"])
    assert "swir1" in b_ndmi and set(b_ndvi) <= set(b_ndmi)
    b_ndre = jobs.required_bands(["NDVI", "FVC", "NDMI", "NDRE"])
    assert {"re", "nir"} <= set(b_ndre) and "swir1" in b_ndre
    # 红边只在 NDRE 时按需追加
    assert jobs.needs_red_edge(["NDVI", "FVC", "NDMI"]) is False
    assert jobs.needs_red_edge(["NDRE"]) is True
    assert b_ndre == jobs.required_bands(["NDVI", "FVC", "NDMI", "NDRE"])


def test_e2e_04_second_identical_request_reuses_cache():
    product = {"source": "sentinel", "product_id": "P1", "name": "P1",
               "bounds": [116.0, 39.0, 116.5, 39.5], "size_bytes": 1000}
    plan1 = jobs.build_asset_plan(["NDVI", "FVC", "NDMI", "NDRE"], product,
                                  cached={}, dest_root=".")
    assert len(plan1["missing"]) == len(plan1["necessary"]) >= 5
    # 模拟首次下载全部落盘后的缓存索引
    cached = {m["key"]: {"path": __file__, "extent": product["bounds"],
                         "bytes": 100}
              for m in plan1["missing"]}
    plan2 = jobs.build_asset_plan(["NDVI", "FVC", "NDMI", "NDRE"], product,
                                  cached=cached, dest_root=".")
    assert plan2["missing"] == [] and plan2["needs_update"] == []
    assert plan2["need_download"] == []
    assert len(plan2["cached"]) == len(plan1["necessary"])


# ---------------- E2E-05 公式与模板 ----------------
def test_e2e_05_all_templates_and_sensors_no_pseudo_lst():
    # 18 个核心入口 + 变体全部可解析为模板所需依赖
    assert len(T.CORE_INDICES) == 18
    for spec in T.list_templates():
        tid = spec["id"]
        for sensor in ("sentinel", "landsat"):
            dep = T.preview_dependencies(spec, spec.get("version"), sensor)
            rows = list(dep["indices"]) + list(dep.get("optional") or [])
            items = {i["index"]: i for i in rows}
            if sensor == "sentinel":
                # 哨兵-2 无热红外：不得产生伪 LST/TVDI/UTFVI，RSEI 降级三分量
                for ix in ("LST", "TVDI", "UTFVI"):
                    if ix in items:
                        assert items[ix]["status"] == "not_applicable", (tid, ix)
                if "RSEI" in items:
                    assert items["RSEI"]["status"] == "degraded"
            if sensor == "landsat":
                # Landsat 无红边：NDRE 必须是 not_applicable
                if "NDRE" in items:
                    assert items["NDRE"]["status"] == "not_applicable"
            # 每个条目必须给出状态与原因字段，不得静默跳过
            for it in rows:
                assert it["status"] in ("ok", "degraded", "not_applicable")
                if it["status"] != "ok":
                    assert it.get("reason")


def test_e2e_05_registry_entries_and_formula_variants_complete():
    assert len(registry.SPECS) >= 21
    assert registry.output_name("NDWI", {"formula": "ndwi"}) == "NDWI_NIR"
    assert registry.output_name("AWEI", {"formula": "non_shadow"}) == "AWEI_NSH"
    for idx in T.CORE_INDICES:
        e = registry.SPECS.get(idx)
        assert e is not None, f"模板核心指数 {idx} 未注册"
        # 每个入口都声明了所需波段或热红外标记
        assert e.get("needs") or e.get("thermal"), idx
