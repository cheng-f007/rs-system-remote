"""Landsat 主通道补查 L7 数据集并合并（回归测试）。

问题背景：M2M 主通道原只查 landsat_ot_c2_l2（OT=仅 L8/9），当主通道
账号可用时不再走备用通道，导致 2018-09-03 过境的 Landsat 7（LE07）
场景被漏掉（此前账号不可用时降级到 PC 备用通道 landsat-c2-l2 含 L7
故能搜到）。修复：M2MClient.search 同时查 OT(L8/9) 与 ETM(L7) 两个
数据集并合并去重。
"""
from types import SimpleNamespace

import pytest

from backend.downloader import landsat as L


def _scene(display_id, cloud=10.0, entity=None):
    return {
        "displayId": display_id,
        "entityId": entity or display_id,
        "cloudCover": cloud,
        "spatialBounds": {"coordinates": [[[109.2, 38.2], [109.4, 38.2],
                                           [109.4, 38.4], [109.2, 38.4]]]},
        "browse": [],
    }


def test_m2m_searches_both_ot_and_etm_and_merges(monkeypatch):
    """主通道同时对 OT(L8/9) 与 ETM(L7) 发 scene-search，结果合并。"""
    calls = []

    def fake_call(self, endpoint, payload, *a, **kw):
        calls.append(payload.get("datasetName"))
        if payload.get("datasetName") == L.DATASET_L2:
            return {"results": [_scene("LC08_L2SP_128033_20180902_20200831_02_T1", 64.0)]}
        if payload.get("datasetName") == L.DATASET_ETM_L2:
            return {"results": [_scene("LE07_L2SP_127033_20180903_20200828_02_T1", 1.0)]}
        return {"results": []}

    monkeypatch.setattr(L.M2MClient, "_call", fake_call)
    c = L.M2MClient()
    items = c.search([109.28, 38.28, 109.33, 38.33], "2018-09-01", "2018-09-10",
                     max_cloud=100, limit=50, level="L2")

    assert L.DATASET_L2 in calls and L.DATASET_ETM_L2 in calls, calls
    names = [it["name"] for it in items]
    assert any(n.startswith("LC08") for n in names)
    assert any(n.startswith("LE07") for n in names), names
    # 按日期降序（L7 09-03 在 L8 09-02 之前）
    dates = [it["date"] for it in items]
    assert dates == sorted(dates, reverse=True), dates
    le = next(it for it in items if it["name"].startswith("LE07"))
    assert le["date"] == "2018-09-03" and le["cloud"] == 1.0


def test_m2m_dedups_cross_dataset_same_product(monkeypatch):
    """两数据集返回同名产品时只保留一条（按 product_id 去重）。"""
    def fake_call(self, endpoint, payload, *a, **kw):
        p = payload.get("datasetName")
        if p == L.DATASET_L2:
            return {"results": [_scene("LC08_L2SP_128033_20180902_20200831_02_T1", 5.0)]}
        if p == L.DATASET_ETM_L2:
            return {"results": [_scene("LC08_L2SP_128033_20180902_20200831_02_T1", 5.0)]}
        return {"results": []}

    monkeypatch.setattr(L.M2MClient, "_call", fake_call)
    items = L.M2MClient().search([109.2, 38.2, 109.4, 38.4], "2018-09-01", "2018-09-10",
                                 max_cloud=100, limit=50, level="L2")
    assert len(items) == 1, [it["name"] for it in items]


def test_m2m_etm_failure_keeps_ot_results(monkeypatch):
    """L7 数据集查询失败时不影响 L8/9 主结果（容错不中断）。"""
    def fake_call(self, endpoint, payload, *a, **kw):
        p = payload.get("datasetName")
        if p == L.DATASET_L2:
            return {"results": [_scene("LC08_L2SP_128033_20180902_20200831_02_T1", 5.0)]}
        if p == L.DATASET_ETM_L2:
            raise RuntimeError("ETM dataset unavailable")
        return {"results": []}

    monkeypatch.setattr(L.M2MClient, "_call", fake_call)
    items = L.M2MClient().search([109.2, 38.2, 109.4, 38.4], "2018-09-01", "2018-09-10",
                                 max_cloud=100, limit=50, level="L2")
    assert len(items) == 1 and items[0]["name"].startswith("LC08")


def test_m2m_ot_failure_still_returns_etm(monkeypatch):
    """L8/9 主数据集为空/失败时仍返回 L7 结果。"""
    def fake_call(self, endpoint, payload, *a, **kw):
        p = payload.get("datasetName")
        if p == L.DATASET_ETM_L2:
            return {"results": [_scene("LE07_L2SP_127033_20180903_20200828_02_T1", 1.0)]}
        return {"results": []}

    monkeypatch.setattr(L.M2MClient, "_call", fake_call)
    items = L.M2MClient().search([109.2, 38.2, 109.4, 38.4], "2018-09-01", "2018-09-10",
                                 max_cloud=100, limit=50, level="L2")
    assert len(items) == 1 and items[0]["name"].startswith("LE07")


def test_dataset_etm_mapping():
    """L7 数据集常量与级别映射正确（L1/L2 各自对应 ETM 数据集）。"""
    assert L.DATASET_ETM_L2 == "landsat_etm_c2_l2"
    assert L.DATASET_ETM_L1 == "landsat_etm_c2_l1"
    assert L.dataset_of_multi("L2") == [L.DATASET_L2, L.DATASET_ETM_L2]
    assert L.dataset_of_multi("L1") == [L.DATASET_L1, L.DATASET_ETM_L1]


def test_dataset_of_recognizes_l7_product():
    """单景下载数据集判定：L7 产品名必须映射到 ETM，否则 download-options 用错数据集。"""
    assert L.dataset_of("LE07_L2SP_127033_20180903_20200828_02_T1") == L.DATASET_ETM_L2
    assert L.dataset_of("LE07_L1TP_127033_20180903_20200918_02_T1") == L.DATASET_ETM_L1
    assert L.dataset_of("LT05_L2SP_127033_20180903_20200828_02_T1") == L.DATASET_ETM_L2
    # L8/9 仍走 OT
    assert L.dataset_of("LC08_L2SP_128033_20180902_20200831_02_T1") == L.DATASET_L2
    # 纯级别字符串保持原行为
    assert L.dataset_of("L2") == L.DATASET_L2
    assert L.dataset_of("L1") == L.DATASET_L1
