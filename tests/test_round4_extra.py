# -*- coding: utf-8 -*-
"""第四轮 R3-01~R3-03 补测（隔离副本合成数据；不改动原始验收用例）。"""
from pathlib import Path
import hashlib
import json
import sys
from unittest.mock import patch

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_f05_download_quality import f05_env, _run_ctx, _write_tif  # noqa: E402
from test_review_f07_flow_chain import f07_env, projects_mod, appmod  # noqa: E402
from test_v22_extra import execute, confirm  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from backend import flow as F  # noqa: E402
from backend.downloader import jobs  # noqa: E402


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------- R3-01 ----------------
def test_r3_pixel_check_chunked_and_cache_reuse(f05_env):
    ctx, prod = _run_ctx(["NDVI"])
    r1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r1["ok"], r1
    assert r1["downloads"].get("verified_for_indices") is True
    pc = r1["downloads"].get("pixel_check") or {}
    assert pc.get("ok") is True and pc.get("bands")
    recs = [v for v in jobs.cache_all().values() if v.get("pixel_verified") is True]
    assert recs and all(v.get("checksum") for v in recs)
    assert len(f05_env["state"]["calls"]) == 1
    # 正常缓存复用：不重复下载、不重复像元读取
    r2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r2["ok"] and r2["downloads"].get("cached") is True
    assert r2["downloads"]["requests"] == 0
    assert len(f05_env["state"]["calls"]) == 1
    assert "pixel_check" not in r2["downloads"]


def test_r3_pixel_check_large_chunked_and_corrupt_strip(f05_env, tmp_path):
    # 正常大景：1200x1200（窗口 1024 → 4 块），验证分块可读且内存受控
    arr = np.linspace(0, 1, 1200 * 1200, dtype="float32").reshape(1200, 1200)
    p = str(tmp_path / "large.tif")
    _write_tif(p, arr)
    info = F._verify_band_pixels(p, window=F.PIXEL_CHECK_WINDOW)
    assert info["ok"] and info["blocks"] == 4, info
    # 损坏条带：把文件尾部截断（文件头仍可解析出尺寸，数据块读取失败）
    data = Path(p).read_bytes()
    bad = str(tmp_path / "large_truncated.tif")
    Path(bad).write_bytes(data[:-4096])
    with rasterio.open(bad) as ds:
        assert ds.width == 1200 and ds.height == 1200
    det = F._check_scene_bands_detail(
        {"scene_id": "BAD", "bands": {"red": bad}}, ["red"])
    assert det["unreadable"] and any("red" in x for x in det["unreadable"])
    assert det["bands"][0]["ok"] is False


def test_r3_pixel_check_corrupt_then_refetch(f05_env):
    st = f05_env["state"]
    original = jobs.download_sentinel
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        res = original(*args, **kwargs)
        if calls["n"] == 1:
            f = Path(res["bands"]["red"])
            f.write_bytes(f.read_bytes()[:-200])
        return res

    ctx, prod = _run_ctx(["NDVI"])
    with patch.object(jobs, "download_sentinel", side_effect=flaky):
        out1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
        assert not out1.get("ok")
        assert not out1.get("downloads", {}).get("verified_for_indices")
        # 未被标记为可信：无 pixel_verified=True 的可信摘要
        bad_rec = next(v for v in jobs.cache_all().values() if v.get("band") == "red")
        assert bad_rec.get("pixel_verified") is not True
        assert bad_rec.get("stale") is True
        # 修复后重取：第二次下载完整文件，通过校验后再登记可信
        out2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
        assert out2.get("ok"), out2
        rec2 = next(v for v in jobs.cache_all().values() if v.get("band") == "red")
        assert rec2.get("pixel_verified") is True
        assert rec2.get("checksum") and not rec2.get("stale")


# ---------------- R3-02 ----------------
def test_r3_two_versions_artifacts_and_download_errors(f07_env):
    c = TestClient(appmod.app)
    a = execute(f07_env, "2025-01", "F07_BEFORE")
    rep1 = confirm(a)
    b = execute(f07_env, "2025-01", "F07_BEFORE")
    rep2 = confirm(b)
    rows = [rep1["payload"]["indices"]["FVC"], rep2["payload"]["indices"]["FVC"]]
    assert rows[0]["run_id"] != rows[1]["run_id"]
    for row in rows:
        vd = Path(row["version_dir"])
        mf = json.loads((vd / "manifest.json").read_text(encoding="utf-8"))
        files = {x["rel"]: x["sha256"] for x in mf["manifest"]["files"]}
        # 原始主指数
        r = c.get(row["download_url"])
        assert r.status_code == 200, r.text[:200]
        assert _sha(vd / "FVC.tif") == files["FVC.tif"]
        assert hashlib.sha256(r.content).hexdigest() == files["FVC.tif"]
        # 分类与预览独立下载，各自与清单一致
        rc = c.get(row["download_url"] + "&kind=class")
        assert rc.status_code == 200
        assert hashlib.sha256(rc.content).hexdigest() == files["FVC_class.tif"]
        rp = c.get(row["download_url"] + "&kind=preview")
        assert rp.status_code == 200 and rp.headers["content-type"].startswith("image/png")
        assert hashlib.sha256(rp.content).hexdigest() == files["FVC_preview.png"]
        # 符号化文件按清单验证
        rl = c.get(f"/api/result-file/F07_BEFORE/FVC/FVC_class.lyrx?run_id={row['run_id']}")
        assert rl.status_code == 200
        assert hashlib.sha256(rl.content).hexdigest() == files["FVC_class.lyrx"]

    # 不存在版本
    assert c.get("/api/download-result/F07_BEFORE/FVC?run_id=no_such_run").status_code in (404, 410)

    # 仅剩分类图：移走主文件 → 410，绝不返回分类图内容
    vd0 = Path(rows[0]["version_dir"])
    prim = vd0 / "FVC.tif"
    offline = prim.with_suffix(".offline")
    prim.rename(offline)
    try:
        r = c.get(rows[0]["download_url"])
        cls_bytes = (vd0 / "FVC_class.tif").read_bytes()
        assert r.status_code in (404, 409, 410)
        assert r.content != cls_bytes
        # 分类图仍可独立下载
        rc = c.get(rows[0]["download_url"] + "&kind=class")
        assert rc.status_code == 200 and rc.content == cls_bytes
    finally:
        offline.rename(prim)

    # 摘要失配（同长度改写主文件）→ 409
    raw = bytearray(prim.read_bytes())
    raw[-16] ^= 0xFF
    prim.write_bytes(bytes(raw))
    try:
        r = c.get(rows[0]["download_url"])
        assert r.status_code == 409, (r.status_code, r.text[:200])
    finally:
        # 从清单对应不可变副本无法恢复；本用例临时目录内重建原始字节用于后续清理
        pass


# ---------------- R3-03 ----------------
def _zone_geom(pid, coords):
    return {"type": "Polygon", "coordinates": [coords]}


def test_r3_zone_modes_extra(f07_env):
    c = TestClient(appmod.app)
    pid = f07_env["project"]["project_id"]
    base = dict(indices=["FVC", "BSI"], options={"mask": "none"},
                before=dict(scene_id="F07_BEFORE", date="2025-01-10"),
                current=dict(scene_id="F07_AFTER", date="2025-02-10"))
    left = _zone_geom(pid, [[116.3, 39.9368], [116.3016, 39.9368],
                            [116.3016, 39.94], [116.3, 39.94], [116.3, 39.9368]])
    zone = projects_mod.add_zone(pid, "pit", left, name="左侧无变化区")
    zid = zone["zone_id"]

    def ev(body):
        r = c.post("/api/mining/v15/reclamation/evaluate", json=body)
        return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text)

    # 1) 不匹配分区：404 或指标不可计算，不生成全图数值
    st, d = ev(dict(base, project_id=pid, zone_id="NO_MATCH", parcel_id="NO_MATCH"))
    assert st in (400, 404, 422) or d["indicators"]["fvc_increment"]["value"] is None

    # 2) 跨项目分区：明确错误
    p2 = projects_mod.create_project({"name": "另一矿", "number": "F07-02",
                                      "mineral": "煤", "timezone": "Asia/Shanghai",
                                      "default_source": "sentinel"})
    z2 = projects_mod.add_zone(p2["project_id"], "pit", left, name="他项目分区")
    st, d = ev(dict(base, project_id=pid, zone_id=z2["zone_id"]))
    assert st in (400, 404, 409, 422), (st, d)

    # 3) 合法分区与一致显式几何：结果一致且映射正确
    st1, d1 = ev(dict(base, project_id=pid, zone_id=zid, parcel_id=zid))
    st2, d2 = ev(dict(base, project_id=pid, geometry=left, parcel_id="R-X", scope="geometry"))
    assert st1 == 200 and st2 == 200, (d1, d2)
    assert d1["zone_mapping"]["mapped"] is True and d1["zone_mapping"]["zone_id"] == zid
    assert d1["indicators"]["fvc_increment"]["value"] == d2["indicators"]["fvc_increment"]["value"] == 0
    assert d2["zone_mapping"]["mode"] == "explicit_geometry"
    assert d2["indicators"]["fvc_increment"]["computed"] is True

    # 分区+不一致显式几何：处理冲突并保留所用范围（拒绝）
    other_geo = _zone_geom(pid, [[116.3016, 39.9368], [116.3032, 39.9368],
                                 [116.3032, 39.94], [116.3016, 39.94],
                                 [116.3016, 39.9368]])
    st3, d3 = ev(dict(base, project_id=pid, zone_id=zid, geometry=other_geo))
    assert st3 == 400, (st3, d3)

    # 4) 带孔范围：孔内像元不计入（孔覆盖右半变化区的一部分）
    hole_outer = [[116.3, 39.9368], [116.3032, 39.9368], [116.3032, 39.94],
                  [116.3, 39.94], [116.3, 39.9368]]
    hole_inner = [[116.3008, 39.9376], [116.3024, 39.9376],
                  [116.3024, 39.9388], [116.3008, 39.9388],
                  [116.3008, 39.9376]]
    hole_geo = {"type": "Polygon", "coordinates": [hole_outer, hole_inner]}
    zh = projects_mod.add_zone(pid, "dump", hole_geo, name="带孔排土场")
    st4, d4 = ev(dict(base, project_id=pid, zone_id=zh["zone_id"]))
    st5, d5 = ev(dict(base, project_id=pid, geometry=hole_geo, scope="geometry"))
    assert st4 == 200 and st5 == 200, (d4, d5)
    assert d4["indicators"]["fvc_increment"]["value"] == d5["indicators"]["fvc_increment"]["value"]
    assert d4["zone_mapping"]["mask_pixels"] == d5["zone_mapping"]["mask_pixels"]
    assert d4["zone_mapping"]["mask_pixels"] < 16 * 16

    # 5) 空区：影像范围外分区 → 阻断并说明原因
    far = _zone_geom(pid, [[120.0, 30.0], [120.01, 30.0], [120.01, 30.01],
                           [120.0, 30.01], [120.0, 30.0]])
    zf = projects_mod.add_zone(pid, "pit", far, name="范围外空区")
    st6, d6 = ev(dict(base, project_id=pid, zone_id=zf["zone_id"]))
    assert st6 == 400 and ("空" in str(d6) or "无重叠" in str(d6)), (st6, d6)

    # 6) 明确全区模式：只有显式 scope=full 才按全图计算
    st7, d7 = ev(dict(base, project_id=pid, scope="full", parcel_id="R-FULL"))
    assert st7 == 200, d7
    assert d7["zone_mapping"]["mode"] == "full_extent"
    assert d7["zone_mapping"]["explicit_full_extent"] is True
    assert d7["indicators"]["fvc_increment"]["computed"] is True
    assert d7["indicators"]["fvc_increment"]["value"] != 0

    # 7) 导出字段核对：分区评价响应带 project/parcel/zone/scope
    assert d1["project"] == pid and d1["parcel"]["zone_id"] == zid
    assert d1["scope_mode"] == "zone" and d1["zone_mapping"]["project"] == pid
