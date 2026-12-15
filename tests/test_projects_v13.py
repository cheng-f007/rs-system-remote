"""M01 项目/边界/分区 + M03 资产编排 V1.3 测试。

覆盖：同名不同编号隔离、编号冲突、重启后保留、边界版本、近似标识、
资产并集去重、缓存误用防护、下载任务状态机、拼接、备选扩大窗口。
持久化路径重定向 tmp_path。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import coverage, projects  # noqa: E402
from backend.downloader import jobs  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "PROJECTS_PATH", str(tmp_path / "projects.json"))
    monkeypatch.setattr(jobs, "CACHE_PATH", str(tmp_path / "cache.json"))
    return tmp_path


def _poly(x1, y1, x2, y2):
    return {"type": "Polygon", "coordinates": [
        [[x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]]]}


def _proj(number="MS01", name="某露天矿"):
    return {"name": name, "number": number, "mineral": "煤", "mining_method": "露天",
            "crs": "EPSG:4326", "timezone": "Asia/Shanghai", "cycle": "月度",
            "default_source": "sentinel", "output_dir": "data/results"}


# ---------- M01-01 项目 CRUD / 开关 / 隔离 / 冲突 / 持久 ----------
def test_project_crud_number_conflict_and_isolation(store):
    p1 = projects.create_project(_proj("MS01"))
    p2 = projects.create_project(_proj("MS02"))   # 同名不同编号
    with pytest.raises(projects.ProjectError, match="编号冲突"):
        projects.create_project(_proj("MS01"))
    assert len(projects.list_projects(search="露天")) == 2

    # 边界隔离：切到 P1 加边界，切到 P2 看不到
    b1 = projects.add_boundary(p1["project_id"], "mining_right", _poly(0, 0, 1, 1))
    projects.switch_project(p1["project_id"])
    assert projects.active_project_id() == p1["project_id"]
    assert len(projects.list_boundaries(p1["project_id"])) == 1
    assert len(projects.list_boundaries(p2["project_id"])) == 0
    projects.switch_project(p2["project_id"])
    assert len(projects.list_boundaries(p2["project_id"])) == 0

    # 重启后保留：直接从磁盘重载
    with open(store / "projects.json", encoding="utf-8") as f:
        data = json.load(f)
    assert len(data["projects"]) == 2 and data["active_project_id"] == p2["project_id"]
    assert any(b["boundary_id"] == b1["boundary_id"] for b in data["boundaries"])


def test_project_archive_restore_copy_and_impact(store):
    p = projects.create_project(_proj("MS01"))
    projects.copy_project(p["project_id"], "MS02")
    assert len(projects.list_projects()) == 2
    projects.archive_project(p["project_id"])
    assert len(projects.list_projects()) == 1
    assert len(projects.list_projects(include_archived=True)) == 2
    projects.restore_project(p["project_id"])
    assert len(projects.list_projects()) == 2
    projects.add_boundary(p["project_id"], "monitoring", _poly(0, 0, 1, 1))
    impact = projects.project_impact(p["project_id"])
    assert impact["boundaries"] == 1
    projects.delete_project(p["project_id"])
    assert len(projects.list_projects()) == 1
    assert len(projects.list_boundaries(p["project_id"])) == 1  # 版本保留


# ---------- M01-02 边界类型 / 导入 / 校验 / 缓冲 ----------
def test_boundary_kinds_and_projection_validation(store):
    p = projects.create_project(_proj())
    for kind in projects.BOUNDARY_KINDS:
        projects.add_boundary(p["project_id"], kind, _poly(0, 0, 1, 1))
    assert len(projects.list_boundaries(p["project_id"])) == 4
    # 多面 + 孔洞面积应小于外包矩形
    holed = {"type": "Polygon", "coordinates": [
        [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]],
        [[1, 1], [3, 1], [3, 3], [1, 3], [1, 1]]]}
    b = projects.add_boundary(p["project_id"], "buffer", holed)
    assert b["area_km2"] < projects.geodesic_area_km2(_poly(0, 0, 4, 4))
    with pytest.raises(projects.ProjectError):
        projects.add_boundary(p["project_id"], "bad", _poly(0, 0, 1, 1))


def test_projected_coords_require_crs(store):
    # 大坐标（米制）未指定 CRS -> 拒绝猜测
    from backend.projects import normalize_geojson
    with pytest.raises(projects.ProjectError, match="投影坐标"):
        normalize_geojson(_poly(400000, 3000000, 401000, 3001000))
    # 显式给 CRS -> 转换到 WGS84 成功
    gj = normalize_geojson(_poly(400000, 3000000, 401000, 3001000), crs="EPSG:32649")
    assert -180 <= gj["coordinates"][0][0][0] <= 180


def test_buffer_distance_meters(store):
    out = projects.buffer_geojson(_poly(109, 38, 109.01, 38.01), 500)
    assert out["type"] in ("Polygon", "MultiPolygon")
    assert projects.geodesic_area_km2(out) > projects.geodesic_area_km2(_poly(109, 38, 109.01, 38.01))


def test_parse_geojson_with_hole(store):
    gj = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {
        "type": "Polygon", "coordinates": [
            [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]],
            [[0.5, 0.5], [1.5, 0.5], [1.5, 1.5], [0.5, 1.5], [0.5, 0.5]]]}}]}
    out = projects.parse_boundary_file(json.dumps(gj).encode(), "b.geojson")
    assert out["parts"] >= 1 and out["area_km2"] > 0


def test_parse_missing_crs_shp_requires_explicit(store):
    import io
    import zipfile
    # 造一个最小 ZIP 无 .shp -> 明确报错
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "no shp")
    with pytest.raises(projects.ProjectError, match="没有 .shp"):
        projects.parse_boundary_file(buf.getvalue(), "b.zip")


# ---------- M01-03 分区版本 / 旧任务加载旧版 ----------
def test_zone_versions_and_report(store):
    p = projects.create_project(_proj())
    z = projects.add_zone(p["project_id"], "pit", _poly(0, 0, 1, 1),
                          effective_date="2026-01-01")
    z2 = projects.update_zone_boundary(z["zone_id"], _poly(0, 0, 2, 2),
                                       effective_date="2026-06-01")
    assert z2["version"] == 2 and z2["active"] is True
    old = projects.get_zone_version(z["zone_id"], version=1)
    assert old["effective_date"] == "2026-01-01" and old["bbox"] == [0.0, 0.0, 1.0, 1.0]
    assert projects.get_zone_version(z["zone_id"])["version"] == 2
    assert len(projects.list_zone_versions(z["zone_id"])) == 2


# ---------- M01-04 近似标识 / 临时 AOI ----------
def test_approximate_boundary_strict_compare(store):
    p = projects.create_project(_proj())
    b = projects.add_boundary(p["project_id"], "mining_right",
                              {"type": "BBox", "bbox": [0, 0, 1, 1]}, approximate=True)
    assert b["approximate"] is True
    with pytest.raises(projects.ProjectError, match="近似"):
        projects.boundary_for_comparison(b["boundary_id"], strict=True)
    assert projects.boundary_for_comparison(b["boundary_id"], strict=False)["bbox"] == [0, 0, 1, 1]


def test_temp_aoi_still_memory_only(store):
    from backend import config
    rec = config.save_aoi({"id": "abc123"}, {"type": "Polygon", "coordinates": []})
    assert rec["temp"] is True
    assert config.load_aoi("abc123")["temp"] is True


# ---------- M03-01 资产并集 / 清单 ----------
def test_asset_union_ndvi_fvc_ndmi():
    assert jobs.required_bands(["ndvi", "fvc"], with_quality=False) == ["red", "nir"]
    assert jobs.required_bands(["ndvi", "ndmi"], with_quality=False) == ["red", "nir", "swir1"]


def test_build_asset_plan_cached_missing_update(store):
    p = projects.create_project(_proj())
    prod = {"source": "sentinel", "product_id": "S2A", "name": "S2A",
            "size_bytes": 4 * 80 * 1024 * 1024, "bounds": [0, 0, 1, 1]}
    key_red = jobs.asset_key("sentinel", "S2A", "L2A", "red", 10, [0, 0, 1, 1])
    # 缓存一个小范围 red：不足以覆盖全景 -> 需更新补齐
    small = jobs.asset_key("sentinel", "S2A", "L2A", "red", 10, [0.2, 0.2, 0.5, 0.5])
    jobs.cache_put({"source": "sentinel", "product": "S2A", "version": "L2A", "band": "red",
                    "resolution": 10, "extent": [0.2, 0.2, 0.5, 0.5], "path": "/x/red.tif",
                    "bytes": 1024})
    assert jobs.bbox_contains([0.2, 0.2, 0.5, 0.5], [0, 0, 1, 1]) is False
    plan = jobs.build_asset_plan(["ndvi"], prod, cached=jobs.cache_all())
    assert "red" in [x["band"] for x in plan["needs_update"]]
    assert "nir" in [x["band"] for x in plan["missing"]]
    assert plan["channel"] == "CDSE" and plan["resolution_m"]["red"] == 10


# ---------- M03-03 缓存去重 / 校验 / 补齐 ----------
def test_cache_dedup_verify_and_backfill(store, tmp_path):
    k = jobs.cache_put({"source": "sentinel", "product": "S1", "version": "L2A",
                        "band": "red", "resolution": 10, "extent": [0, 0, 1, 1],
                        "path": str(tmp_path / "missing.tif")})
    assert jobs.cache_get(k)["band"] == "red"
    assert jobs.cache_verify(k)["ok"] is False  # 文件缺失 -> 不完整需补齐
    scene = {"scene_id": "S1", "source": "sentinel", "product_id": "S1",
             "bands": {"red": str(tmp_path / "r.tif"), "nir": str(tmp_path / "n.tif")}}
    for f in scene["bands"].values():
        with open(f, "wb") as fh:
            fh.write(b"x" * 100)
    n = jobs.backfill_scene_assets(scene)
    assert n == 2
    assert jobs.mark_stale("S1") >= 1


# ---------- M03-04 下载状态机 ----------
def test_download_job_state_machine(store):
    j = jobs.DownloadJob("sentinel", {}, "S2A")
    assert j.pause() is False  # pending 不可暂停
    j.state = "downloading"
    assert j.pause() is True and j.state == "paused"
    assert j.resume() is True and j.state == "resuming"
    j.switch_channel("主通道失败")
    assert j.channel == "fallback"
    assert j.cancel() is True and j.state == "cancelled"
    assert j.as_dict()["state"] == "cancelled"


def test_download_job_space_insufficient(store):
    j = jobs.DownloadJob("sentinel", {}, "S2A")
    j.run(space_required=10 ** 15)
    assert j.state == "failed" and "空间不足" in j.error


# ---------- M03-05 拼接 ----------
def test_mosaic_cross_date_requires_permission(tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    paths = []
    for i, date in enumerate(("2026-06-10", "2026-06-12")):
        p = str(tmp_path / f"s{i}.tif")
        with rasterio.open(p, "w", driver="GTiff", height=10, width=10, count=1,
                           dtype="float32", crs="EPSG:4326", nodata=-9999,
                           transform=from_origin(0, 10, 1, 1)) as dst:
            dst.write(np.full((10, 10), 10 + i, dtype="float32"), 1)
        paths.append(p)
    scenes = [{"product_id": f"P{i}", "date": d, "path": p, "quality": 90 - i * 10}
              for i, (d, p) in enumerate(zip(("2026-06-10", "2026-06-12"), paths))]
    grid = {"width": 10, "height": 10, "transform": from_origin(0, 10, 1, 1),
            "crs": "EPSG:4326", "nodata": -9999}
    denied = coverage.mosaic_scenes(scenes, grid, allow_cross_date=False)
    assert "跨日期" in denied["report"]["reason"]
    ok = coverage.mosaic_scenes(scenes, grid, allow_cross_date=True)
    assert ok["report"]["date_span"] == ["2026-06-10", "2026-06-12"]
    assert len(ok["source_index"]) == 2


# ---------- M03-06 备选 / 扩大窗口 ----------
def test_choose_fallback_and_missing():
    cands = [{"product_id": "A"}, {"product_id": "B"}]
    out = jobs.choose_fallback(cands, {"A": True})
    assert out["action"] == "fallback" and out["candidate"]["product_id"] == "B"
    out2 = jobs.choose_fallback(cands, {"A": True, "B": True}, step_days=5, max_days=10)
    assert out2["action"] == "expand_window"
    out3 = jobs.choose_fallback(cands, {"A": True, "B": True, "expanded_days": 10},
                                step_days=5, max_days=10)
    assert out3["action"] == "missing" and "不制造指数值" in out3["note"]


# ---------- NDRE 波段映射（indexer） ----------
def test_indexer_maps_b05_to_re_and_b8a_to_nir2():
    from backend import indexer
    # S2 L2A 文件名：B05_20m=红边 re，B8A_20m=窄近红外独立逻辑波段 nir2。
    # B8A 不得占用 nir：L1C 平铺目录下它与 B08 同分，胜者由遍历顺序决定。
    assert indexer._match("T49SCC_20261103_B05_20m.jp2") == "re"
    assert indexer._match("T49SCC_20261103_B8A_20m.jp2") == "nir2"
    assert indexer._match("T49SCC_20261103_B8A_20m.tif") == "nir2"
    assert indexer._match("T49SCC_20261103_B08_10m.jp2") == "nir"
    # Landsat B5 仍映射为 nir（不能被红边规则吃掉）
    assert indexer._match("LC08_L2SP_127034_SR_B5.TIF") == "nir"


def test_indexer_scan_bands_with_red_edge(store, tmp_path):
    from backend import indexer
    # 造一组含 B05/B8A 的 S2 L2A 波段文件，验证 scan_bands 产出 re
    for fname in ("B02_10m.jp2", "B03_10m.jp2", "B04_10m.jp2", "B08_10m.jp2",
                  "B05_20m.jp2", "B8A_20m.jp2", "B11_20m.jp2", "B12_20m.jp2",
                  "SCL_20m.jp2"):
        with open(tmp_path / f"T49SCC_20261103_{fname}", "wb") as f:
            f.write(b"x" * 100)
    bands = indexer.scan_bands(str(tmp_path))
    assert "re" in bands and "nir" in bands and "red" in bands
    assert bands["re"].endswith("B05_20m.jp2")
    # B8A 独立成 nir2，nir 锁定 B08(10m)，NDVI 等既有指数口径不变
    assert bands["nir"].endswith("B08_10m.jp2")
    assert bands["nir2"].endswith("B8A_20m.jp2")


def test_ndre_asset_union_requests_re():
    from backend.downloader import jobs
    assert jobs.required_bands(["ndre"], with_quality=False) == ["nir", "re"]
    assert jobs.needs_red_edge(["ndre"]) is True
    assert jobs.needs_red_edge(["ndvi", "ndmi"]) is False


# ---------- 覆盖度几何 ----------
def test_geodesic_area_and_hole():
    full = _poly(0, 0, 1, 1)
    assert coverage.geodesic_area_km2(full) > 0
    holed = {"type": "Polygon", "coordinates": [
        [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]],
        [[0.5, 0.5], [1.5, 0.5], [1.5, 1.5], [0.5, 1.5], [0.5, 0.5]]]}
    assert coverage.geodesic_area_km2(holed) < coverage.geodesic_area_km2(_poly(0, 0, 2, 2))
