"""第七轮 R5-02 补测：BSI 下载依赖与其他矿山模板/指数注册表一致性。

覆盖：
1. jobs.INDEX_BANDS 与 registry.needs_for 对全部注册指数/别名/模板指数一致；
2. 两源（Sentinel-2 L2A / Landsat L2SP）空缓存、部分缓存、完整缓存、损坏补取的
   资产计划：BSI 列全 blue/red/nir/swir1 与质量层，共享波段不重复下载；
3. 全部内置矿山模板（含年度综合）所需波段并集覆盖注册表依赖，且不依赖额外勾选
   RSEI/EVI。
"""
import pytest

from backend import templates
from backend.downloader import jobs
from backend.indices import registry


def _fixture_cache(tmp_path, source, version, q, bands):
    cached = {}
    for b in bands:
        p = tmp_path / b
        p.write_bytes(b"fixture")
        key = jobs.asset_key(source, "demo", version, b, jobs.RESOLUTION_M[source][b])
        cached[key] = {"path": str(p), "key": key, "bytes": 7}
    return cached


def test_r7_index_bands_match_registry_and_all_template_indices():
    assert jobs._bands_for_index("BSI") == ("blue", "red", "nir", "swir1")
    assert jobs._bands_for_index("MNDWI") == ("green", "swir1")
    assert jobs._bands_for_index("NDWI") == tuple(registry.needs_for("NDWI"))
    assert jobs._bands_for_index("RSEI") == tuple(registry.needs_for("RSEI"))
    assert set(jobs._bands_for_index("RSEI")) >= {"blue", "green", "red", "nir", "swir1", "swir2"}
    assert jobs._bands_for_index("NDWI_McFeeters") == ("green", "nir")
    assert jobs._bands_for_index("AWEIsh") == tuple(registry.needs_for("AWEI"))
    assert jobs._bands_for_index("MSAVI") == ("red", "nir")
    assert jobs.needs_red_edge(["NDRE"]) is True
    assert jobs.needs_red_edge(["BSI", "RSEI"]) is False

    for name in registry.ORDER:
        assert jobs._bands_for_index(name) == tuple(registry.needs_for(name)), name
        assert jobs._bands_for_index(name.lower()) == tuple(registry.needs_for(name)), name

    seen = set()
    for t in templates.list_templates():
        for idx in list(t.get("required_indices") or []) + list(t.get("optional_indices") or []):
            seen.add(idx)
            assert jobs._bands_for_index(idx) == tuple(registry.needs_for(idx)), (t.get("id"), idx)
            assert jobs._bands_for_index(idx), f"模板 {t.get('id')} 指数 {idx} 缺少下载依赖"
    # 矿山模板涉及的全部指数均应显式有依赖（非空）
    assert {"BSI", "NDBSI", "MNDWI", "AWEI", "WET", "TVDI", "UTFVI", "EVI2", "MSAVI2"} <= seen
    for idx in seen:
        assert jobs._bands_for_index(idx), idx


@pytest.mark.parametrize("source,q,v", [("sentinel", "scl", "L2A"), ("landsat", "qa", "L2SP")])
def test_r7_bsi_plan_empty_partial_full_and_corrupt(tmp_path, source, q, v):
    prod = {"source": source, "product_id": "demo", "name": "demo",
            "size_bytes": 1000}
    cache_dir = tmp_path / "deny"  # 空缓存基准：用不存在目录的根路径
    plan0 = jobs.build_asset_plan(["BSI"], prod, cached={}, version=v,
                                  quality_kind=q, dest_root=str(cache_dir))
    assert set(plan0["necessary"]) == {"blue", "red", "nir", "swir1", q}
    assert len(plan0["necessary"]) == len(set(plan0["necessary"]))
    assert set(plan0["need_download"]) == {"blue", "red", "nir", "swir1", q}
    assert plan0["cached"] == []

    # 部分缓存：只有 red/nir/质量层（六轮基线漏报场景）
    cached = _fixture_cache(tmp_path, source, v, q, ["red", "nir", q])
    plan1 = jobs.build_asset_plan(["BSI"], prod, cached=cached, version=v,
                                  quality_kind=q, dest_root=str(tmp_path))
    assert set(plan1["necessary"]) == {"blue", "red", "nir", "swir1", q}
    assert set(plan1["need_download"]) == {"blue", "swir1"}
    assert {x["band"] for x in plan1["cached"]} == {"red", "nir", q}
    assert not {"red", "nir", q} & set(plan1["need_download"])

    # NDVI+FVC+BSI 共享波段去重且不重复下载已有红/近红
    plan_mix = jobs.build_asset_plan(["NDVI", "FVC", "BSI"], prod, cached=cached,
                                     version=v, quality_kind=q, dest_root=str(tmp_path))
    assert plan_mix["necessary"].count("red") == 1 and plan_mix["necessary"].count("nir") == 1
    assert set(plan_mix["need_download"]) == {"blue", "swir1"}

    # 补齐 blue/swir1 后：完整缓存，不再缺项/需更新
    full = _fixture_cache(tmp_path, source, v, q, ["blue", "red", "nir", "swir1", q])
    plan2 = jobs.build_asset_plan(["NDVI", "FVC", "BSI"], prod, cached=full, version=v,
                                  quality_kind=q, dest_root=str(tmp_path))
    assert plan2["need_download"] == [] and plan2["missing"] == [] and plan2["needs_update"] == []
    assert {x["band"] for x in plan2["cached"]} == {"blue", "red", "nir", "swir1", q}
    assert plan2["cached_bytes"] == 5 * 7

    # 损坏/过期标记：仅该波段需补取
    corrupt = {k: dict(vv) for k, vv in full.items()}
    for k, vv in corrupt.items():
        if jobs.asset_key(source, "demo", v, "swir1", jobs.RESOLUTION_M[source]["swir1"]) == k:
            vv["stale"] = True
    plan3 = jobs.build_asset_plan(["BSI"], prod, cached=corrupt, version=v,
                                  quality_kind=q, dest_root=str(tmp_path))
    assert set(plan3["need_download"]) == {"swir1"}
    assert {x["band"] for x in plan3["needs_update"]} == {"swir1"}

    # 缓存文件被删除（记录在但路径不存在）→ 该波段补取
    gone = {k: dict(vv) for k, vv in full.items()}
    for k, vv in gone.items():
        if jobs.asset_key(source, "demo", v, "blue", jobs.RESOLUTION_M[source]["blue"]) == k:
            vv["path"] = str(tmp_path / "missing_blue.bin")
    plan4 = jobs.build_asset_plan(["BSI"], prod, cached=gone, version=v,
                                  quality_kind=q, dest_root=str(tmp_path))
    assert set(plan4["need_download"]) == {"blue"}


def test_r7_all_template_plans_cover_registry_and_bsi_without_extra_selection(tmp_path):
    for tid, spec in templates.BUILTIN_SPECS.items():
        idxs = list(spec.get("required_indices") or [])
        expected = set()
        for i in idxs:
            expected |= set(registry.needs_for(i))
        expected.add("scl")
        for source, q, v in (("sentinel", "scl", "L2A"), ("landsat", "qa", "L2SP")):
            exp = set(expected)
            if source == "landsat":
                exp.discard("scl")
                exp.add("qa")
            prod = {"source": source, "product_id": tid, "bounds": [0, 0, 1, 1]}
            plan = jobs.build_asset_plan(idxs, prod, cached={}, version=v,
                                         quality_kind=q, dest_root=str(tmp_path))
            assert set(plan["necessary"]) == exp, (tid, source, set(plan["necessary"]) ^ exp)

    # BSI 单独选择即覆盖 blue/swir1，不依赖额外勾选 RSEI 或 EVI
    for source, q, v in (("sentinel", "scl", "L2A"), ("landsat", "qa", "L2SP")):
        prod = {"source": source, "product_id": "bsi-only", "bounds": [0, 0, 1, 1]}
        plan = jobs.build_asset_plan(["BSI"], prod, cached={}, version=v,
                                     quality_kind=q, dest_root=str(tmp_path))
        assert {"blue", "swir1"} <= set(plan["necessary"])
        assert {"blue", "swir1"} <= set(plan["need_download"])


def test_r7_downloadjob_landsat_passes_product_name_and_update_in_order(monkeypatch, tmp_path):
    """DownloadJob 调用 download_landsat 时 product_name 必须是字符串、update 必须是回调。

    旧实现把 update 与 product_name 对调，真实流程下载 Landsat 时报
    AttributeError: 'function' object has no attribute 'strip'。
    """
    seen = {}

    def fake_dl(product_id, fmt, dest_root, product_name, update):
        seen.update(product_id=product_id, fmt=fmt, dest_root=dest_root,
                    product_name=product_name, update_callable=callable(update))
        return {"root": str(tmp_path), "scene_id": product_id}

    monkeypatch.setattr(jobs, "download_landsat", fake_dl)
    job = jobs.DownloadJob("landsat", {"fmt": "bands", "dest_root": str(tmp_path),
                                       "product_name": "LC08_L2SP_127033_20250423_20250429_02_T1"},
                           "LC81270332025113LGN00")
    job.run(retry=0)
    assert job.state == "done"
    assert seen["product_id"] == "LC81270332025113LGN00"
    assert seen["product_name"] == "LC08_L2SP_127033_20250423_20250429_02_T1"
    assert seen["update_callable"] is True


def test_r7_landsat_qa_pixel_quality_bits(tmp_path):
    """R4-03 发现：Landsat QA_PIXEL 质量统计位定义错误（Clear 位被误判云影）。

    修复后：晴空 QA=21824 应统计为 100% 有效；Fill/膨胀云/卷云/云/云影/雪
    分别按 LSDS-1330 bit0..5 计入无效，与 indices.utils.build_cloud_mask 一致。
    """
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    from pyproj import Transformer
    from backend import selection

    arr = np.full((20, 20), 21824, dtype=np.uint16)   # 晴空（Clear=1, 各置信度低）
    arr[0, 0] = 1 << 0        # Fill
    arr[0, 1] = 1 << 1        # Dilated cloud
    arr[0, 2] = 1 << 2        # Cirrus
    arr[0, 3] = 1 << 3        # Cloud
    arr[0, 4] = 1 << 4        # Cloud shadow
    arr[0, 5] = 1 << 5        # Snow
    p = tmp_path / "qa_pixel.tif"
    tr = from_origin(500000, 4400000, 30, 30)
    with rasterio.open(p, "w", driver="GTiff", width=20, height=20, count=1,
                       dtype="uint16", crs="EPSG:32649", transform=tr) as ds:
        ds.write(arr, 1)
    t = Transformer.from_crs("EPSG:32649", "EPSG:4326", always_xy=True)
    xs, ys = t.transform([500000, 500600, 500600, 500000], [4400000, 4400000, 4399400, 4399400])
    gj = {"type": "Polygon", "coordinates": [[[xs[0], ys[0]], [xs[1], ys[1]],
                                              [xs[2], ys[2]], [xs[3], ys[3]],
                                              [xs[0], ys[0]]]]}
    q = selection.mine_boundary_quality(str(p), gj, kind="qa")
    assert q["verified"] is True and q["inside_pixels"] >= 390
    assert q["invalid_pct"] > 0 and q["cloud_pct"] > 0 and q["shadow_pct"] > 0 and q["snow_pct"] > 0
    assert q["effective_pct"] > 95.0               # 旧实现此处为 0.0（100% 云影）
    assert q["shadow_pct"] < 5.0                   # 旧实现为 100.0
    assert abs(q["invalid_pct"] + q["cloud_pct"] + q["shadow_pct"] + q["snow_pct"]
               + q["effective_pct"] - 100.0) < 0.1


def test_r7_flow_reprojects_zones_to_utm_before_stats_and_patches():
    """R4-03 发现：flow 分区统计/图斑提取直接用 WGS84 分区几何在 UTM 网格栅格化得到空区。

    _reproject_zones_to_profile 把 WGS84 分区投影到成果 CRS，掩膜像元数与在 UTM
    坐标直接构造同形分区一致；图斑检测在分区内产生带 zone_id 的候选。
    """
    import numpy as np
    from rasterio.transform import from_origin
    from pyproj import Transformer
    from shapely.geometry import box, shape
    from backend import flow as F, mine_patches, mine_stats

    prof = {"crs": "EPSG:32649", "transform": from_origin(500000, 4400000, 10, 10),
            "height": 300, "width": 300}
    inv = Transformer.from_crs("EPSG:32649", "EPSG:4326", always_xy=True)
    lon0, lat0 = inv.transform(500400, 4399600)
    lon1, lat1 = inv.transform(501600, 4398400)
    wgs = [{"zone_id": "Z1", "zone_name": "测试区", "crs": "EPSG:4326",
            "geometry": box(lon0, lat1, lon1, lat0)}]
    zg, info = F._reproject_zones_to_profile(wgs, prof)
    assert info["reprojected"] == 1 and not info["errors"]
    g_utm = zg[0]["geometry"]
    assert abs(g_utm.bounds[0] - 500400) < 1.0 and abs(g_utm.bounds[2] - 501600) < 1.0
    assert abs(g_utm.bounds[1] - 4398400) < 1.0 and abs(g_utm.bounds[3] - 4399600) < 1.0
    px_grid = int(mine_stats.rasterize_zone(zg[0], prof).sum())
    assert px_grid > 10000
    # 原实现（不投影，WGS84 经纬度直接栅格化）为空
    assert int(mine_stats.rasterize_zone({"geometry": wgs[0]["geometry"]}, prof).sum()) == 0

    yy, xx = np.mgrid[0:300, 0:300]
    inside = ((xx >= 40) & (xx < 160) & (yy >= 40) & (yy < 160))  # 120x120 = 1200m x 1200m
    ndvi_b = np.where(inside, 0.6, 0.4).astype("float32")
    ndvi_a = np.where(inside, 0.2, 0.4).astype("float32")
    bsi_b = np.where(inside, 0.0, 0.1).astype("float32")
    bsi_a = np.where(inside, 0.3, 0.1).astype("float32")
    before = {"NDVI": ndvi_b, "BSI": bsi_b}
    after = {"NDVI": ndvi_a, "BSI": bsi_a}
    res = mine_patches.detect_changes(before, after, prof, zones=zg,
                                      project="P", batch="b", periods=["2025-04", "2025-10"])
    assert res["patches"], "投影后的分区内应提取到保留图斑"
    assert all(p["zone_id"] == "Z1" for p in res["patches"])
    assert res["rule_summary"]["new_mining"]["patches"] >= 1
