# -*- coding: utf-8 -*-
"""R4-02 补测：复垦评价坐标系、带孔/空区/对照区、缺参阻断与旧版兼容可追踪。

只使用 f07_env 临时合成场景（在测试内改为 EPSG:32650 10m 网格），不触碰生产数据。
"""
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from rasterio.warp import transform_geom

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_f07_flow_chain import f07_env, appmod  # noqa: E402,F401

from backend import projects as projects_mod  # noqa: E402
from backend import config as cfg  # noqa: E402

URL = "/api/mining/v15/reclamation/evaluate"
TR = from_origin(500000, 4420000, 10, 10)


def _body(**kw):
    b = dict(indices=["FVC", "BSI"], options={"mask": "none"},
             before=dict(scene_id="F07_BEFORE", date="2025-01-10"),
             current=dict(scene_id="F07_AFTER", date="2025-02-10"))
    b.update(kw)
    return b


def _to_utm(env):
    for scene in env["scenes"]:
        for p in scene["bands"].values():
            assert Path(p).resolve().is_relative_to(env["tmp"].resolve())
            with rasterio.open(p, "r+") as ds:
                ds.crs = "EPSG:32650"
                ds.transform = TR


def _utm(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[
        [x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _utm_hole():
    outer = [[500000, 4420000], [500080, 4420000],
             [500080, 4419840], [500000, 4419840], [500000, 4420000]]
    hole = [[500020, 4419960], [500040, 4419960],
            [500040, 4419980], [500020, 4419980], [500020, 4419960]]
    return {"type": "Polygon", "coordinates": [outer, hole]}


LEFT = _utm(500000, 4420000, 500080, 4419840)   # 左半：8×16=128 像元，无变化
LEFT_WGS = transform_geom("EPSG:32650", "EPSG:4326", LEFT)


def _post(c, body):
    return c.post(URL, json=body)


def test_r5_utm_zone_and_hole(f07_env):
    env = f07_env
    _to_utm(env)
    pid = env["project"]["project_id"]
    c = TestClient(appmod.app)

    # 1) 显式 WGS84 GeoJSON → 投影到 EPSG:32650 网格，128 像元、FVC 增量 0
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT_WGS))
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert d["zone_mapping"]["mask_pixels"] == 128
    assert d["indicators"]["fvc_increment"]["value"] == 0
    assert d["scope"]["geometry_crs"] == "EPSG:4326"
    assert "32650" in (d["scope"]["raster_crs"] or "")
    assert d["scope"]["reprojected"] is True
    assert abs(d["scope"]["mask_area_m2"] - 128 * 100.0) < 1.0

    # 2) 显式投影坐标 + geometry_crs 声明 → 不重复投影
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT,
                       geometry_crs="EPSG:32650"))
    assert r.status_code == 200, r.text[:300]
    d2 = r.json()
    assert d2["zone_mapping"]["mask_pixels"] == 128
    assert d2["indicators"]["fvc_increment"]["value"] == 0
    assert d2["scope"]["reprojected"] is False

    # 3) 带孔范围：孔内 2×2=4 像元不计入，掩膜 124；显式几何与项目分区一致
    hole_wgs = transform_geom("EPSG:32650", "EPSG:4326", _utm_hole())
    z = projects_mod.add_zone(pid, "dump", hole_wgs, name="UTM 带孔区")
    r = _post(c, _body(project_id=pid, scope="zone", zone_id=z["zone_id"]))
    assert r.status_code == 200, r.text[:300]
    dh = r.json()
    assert dh["zone_mapping"]["mask_pixels"] == 124
    assert dh["indicators"]["fvc_increment"]["value"] == 0
    assert dh["zone_mapping"]["mapped"] is True
    assert dh["scope"]["reprojected"] is True
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=hole_wgs))
    assert r.status_code == 200, r.text[:300]
    dg = r.json()
    assert dg["zone_mapping"]["mask_pixels"] == 124
    assert dg["indicators"]["fvc_increment"]["value"] == dh["indicators"]["fvc_increment"]["value"] == 0

    # 4) 空区：范围与影像网格无重叠 → 400 且不输出指标
    far_wgs = transform_geom("EPSG:32650", "EPSG:4326",
                             _utm(600000, 4500000, 600080, 4499840))
    zf = projects_mod.add_zone(pid, "pit", far_wgs, name="UTM 范围外空区")
    r = _post(c, _body(project_id=pid, scope="zone", zone_id=zf["zone_id"]))
    assert r.status_code == 400, r.text[:200]
    assert ("空" in r.text or "无重叠" in r.text)
    assert "indicators" not in r.json()
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=far_wgs))
    assert r.status_code == 400 and "indicators" not in r.json()


def test_r5_utm_control_area(f07_env):
    env = f07_env
    _to_utm(env)
    pid = env["project"]["project_id"]
    c = TestClient(appmod.app)
    z = projects_mod.add_zone(pid, "pit", LEFT_WGS, name="UTM 左半对照区")

    # 对照区几何（WGS84）落在左半无变化区、对照场景=F07_BEFORE：
    # 当前均值与对照均值应一致，相对恢复水平≈0；若对照几何未投影则无重叠会报错
    body = _body(project_id=pid, scope="zone", zone_id=z["zone_id"],
                 control={"scene_id": "F07_BEFORE", "date": "2025-01-10",
                          "geojson": LEFT_WGS})
    r = _post(c, body)
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert d["zone_mapping"]["mask_pixels"] == 128
    rel = d["indicators"]["relative_recovery_level"]
    assert rel["computed"] is True and rel["detail"]["control_mean"] is not None
    assert abs(rel["value"]) < 1e-4, rel
    inc = d["indicators"]["fvc_increment"]
    assert abs(rel["detail"]["control_mean"] - inc["detail"]["current_mean"]) < 1e-4, (rel, inc)
    cs = d["control_scope"]
    assert cs["mask_pixels"] == 128 and cs["geometry_crs"] == "EPSG:4326"
    assert cs["reprojected"] is True and "32650" in (cs["raster_crs"] or "")

    # 对照区几何以投影坐标提交并声明 CRS：坐标一致、不重复投影
    body2 = dict(body, control={"scene_id": "F07_BEFORE", "date": "2025-01-10",
                                "geojson": LEFT, "geometry_crs": "EPSG:32650"})
    r2 = _post(c, body2)
    assert r2.status_code == 200, r2.text[:300]
    d2 = r2.json()
    assert d2["control_scope"]["mask_pixels"] == 128
    assert d2["control_scope"]["reprojected"] is False
    assert d2["indicators"]["relative_recovery_level"]["value"] == rel["value"]

    # 对照区为空（范围外）：明确 400，不生成相对恢复水平
    far_wgs = transform_geom("EPSG:32650", "EPSG:4326",
                             _utm(600000, 4500000, 600080, 4499840))
    r3 = _post(c, dict(body, control={"scene_id": "F07_BEFORE", "geojson": far_wgs}))
    assert r3.status_code == 400, r3.text[:200]
    assert "对照区" in r3.text and "空" in r3.text


def test_r5_crs_insufficient(f07_env, tmp_path):
    env = f07_env
    pid = env["project"]["project_id"]
    c = TestClient(appmod.app)
    z = projects_mod.add_zone(pid, "pit", LEFT_WGS, name="无CRS场景分区")
    orig = {s["scene_id"]: dict(s["bands"]) for s in env["scenes"]}

    # 1) 影像无 CRS：给出可操作提示，阻断而非猜测坐标系
    for scene in env["scenes"]:
        newb = {}
        for k, p in orig[scene["scene_id"]].items():
            with rasterio.open(p) as src:
                arr = src.read(1)
                prof = dict(driver="GTiff", width=src.width, height=src.height,
                            count=1, dtype=src.dtypes[0], transform=src.transform)
            np_path = tmp_path / f"nocrs_{scene['scene_id']}_{k}.tif"
            with rasterio.open(np_path, "w", **prof) as dst:
                dst.write(arr, 1)
            newb[k] = str(np_path)
        scene["bands"] = newb
    cfg.save_scenes(list(env["scenes"]))

    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT_WGS))
    assert r.status_code == 400, r.text[:200]
    assert "缺少坐标系" in r.text and "CRS" in r.text
    r = _post(c, _body(project_id=pid, scope="zone", zone_id=z["zone_id"]))
    assert r.status_code == 400 and "缺少坐标系" in r.text

    # 2) 投影坐标未声明 CRS（按默认 WGS84 解释）→ 超出经纬度范围，提示 geometry_crs
    for scene in env["scenes"]:
        newb = {}
        for k, p in orig[scene["scene_id"]].items():
            with rasterio.open(p) as src:
                arr = src.read(1)
                prof = dict(driver="GTiff", width=src.width, height=src.height,
                            count=1, dtype=src.dtypes[0], crs="EPSG:32650",
                            transform=TR)
            utm_path = tmp_path / f"utm_{scene['scene_id']}_{k}.tif"
            with rasterio.open(utm_path, "w", **prof) as dst:
                dst.write(arr, 1)
            newb[k] = str(utm_path)
        scene["bands"] = newb
    cfg.save_scenes(list(env["scenes"]))
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT))
    assert r.status_code == 400, r.text[:200]
    assert "超出经纬度" in r.text and "geometry_crs" in r.text
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT_WGS,
                       geometry_crs="EPSG:999999"))
    assert r.status_code == 400 and "无法识别" in r.text
    # 正确声明后通过且 128 像元、增量为 0
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=LEFT,
                       geometry_crs="EPSG:32650"))
    assert r.status_code == 200, r.text[:200]
    assert r.json()["zone_mapping"]["mask_pixels"] == 128
    assert r.json()["indicators"]["fvc_increment"]["value"] == 0


def test_r5_scope_explicit_trace_and_legacy(f07_env):
    env = f07_env
    pid = env["project"]["project_id"]
    c = TestClient(appmod.app)
    left4326 = {"type": "Polygon", "coordinates": [[
        [116.3, 39.9368], [116.3016, 39.9368],
        [116.3016, 39.94], [116.3, 39.94], [116.3, 39.9368]]]}
    z = projects_mod.add_zone(pid, "pit", left4326, name="左半分区")

    # 1) 缺参必须阻断且不输出指标
    r = _post(c, _body(scope="zone", parcel_id="demo"))
    assert r.status_code in (400, 404, 422), r.text[:200]
    assert r.status_code == 400 and "project_id" in r.text
    assert "indicators" not in r.json()
    r = _post(c, _body(scope="zone", project_id=pid))
    assert r.status_code == 400 and "zone_id" in r.text and "indicators" not in r.json()
    r = _post(c, _body(scope="zone", project_id=pid, zone_id="NO_SUCH"))
    assert r.status_code == 404, r.text[:200]
    r = _post(c, _body(scope="geometry", project_id=pid))
    assert r.status_code == 400 and "geometry" in r.text
    r = _post(c, _body(scope="banana", project_id=pid))
    assert r.status_code == 400 and "范围模式" in r.text

    # 2) 显式分区：返回头与 scope 可区分（explicit）
    r = _post(c, _body(project_id=pid, scope="zone", zone_id=z["zone_id"]))
    assert r.status_code == 200, r.text[:200]
    d = r.json()
    assert r.headers.get("x-rs-scope-mode") == "zone"
    assert r.headers.get("x-rs-scope-source") == "explicit"
    assert r.headers.get("x-rs-scope-mask-pixels") == "128"
    assert d["scope"]["requested_scope"] == "zone"
    assert d["scope"]["compat_source"] == "explicit"
    assert d["scope"]["legacy_inferred"] is False and d["scope"]["legacy_unscoped"] is False
    assert d["indicators"]["fvc_increment"]["value"] == 0

    # 3) 显式全区：只有主动选择 scope=full 才按全图
    r = _post(c, _body(project_id=pid, scope="full", parcel_id="R-FULL"))
    assert r.status_code == 200, r.text[:200]
    df = r.json()
    assert r.headers.get("x-rs-scope-mode") == "full_extent"
    assert r.headers.get("x-rs-scope-source") == "explicit"
    assert df["scope_mode"] == "full_extent" and df["zone_mapping"]["explicit_full_extent"] is True
    assert df["indicators"]["fvc_increment"]["value"] != 0

    # 4) 显式几何（WGS84）在 EPSG:4326 场景：128 像元、增量 0
    r = _post(c, _body(project_id=pid, scope="geometry", geometry=left4326))
    assert r.status_code == 200, r.text[:200]
    assert r.json()["zone_mapping"]["mask_pixels"] == 128
    assert r.json()["indicators"]["fvc_increment"]["value"] == 0

    # 5) 旧版兼容可区分：无 scope/无项目/无分区（旧调用）→ legacy_unscoped 可追踪
    r = _post(c, _body(parcel_id="R-001", name="旧接口地块"))
    assert r.status_code == 200, r.text[:200]
    dl = r.json()
    assert r.headers.get("x-rs-scope-source") == "legacy_unscoped"
    assert dl["scope_mode"] == "full_extent_legacy" and dl["scope"]["legacy_unscoped"] is True
    assert dl["scope"]["requested_scope"] is None

    # 6) 旧版兼容：无 scope 但带 project+zone_id → 推断为 zone，标注 legacy_inferred
    r = _post(c, _body(project_id=pid, zone_id=z["zone_id"], parcel_id=z["zone_id"]))
    assert r.status_code == 200, r.text[:200]
    di = r.json()
    assert r.headers.get("x-rs-scope-source") == "legacy_inferred"
    assert r.headers.get("x-rs-scope-mode") == "zone"
    assert di["scope"]["legacy_inferred"] is True and di["scope"]["requested_scope"] is None
    assert di["indicators"]["fvc_increment"]["value"] == 0

    # 7) 旧版兼容：无 scope 但带 geometry + zone_id（一致）→ 仍按分区并记录一致性来源
    r = _post(c, _body(project_id=pid, zone_id=z["zone_id"], geometry=left4326))
    assert r.status_code == 200, r.text[:200]
    dc = r.json()
    assert r.headers.get("x-rs-scope-source") == "legacy_inferred"
    assert dc["scope"]["geometry_source"].endswith("consistent")
    assert dc["indicators"]["fvc_increment"]["value"] == 0
