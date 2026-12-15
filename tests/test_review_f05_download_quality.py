# -*- coding: utf-8 -*-
"""F05 复验整改回归：资产计划 → 缓存核验 → 差量补齐 → 实际下载 → 拼接 → 矿区质检 → 替补。

覆盖复验报告 F05：
1. 下载接入真实资产计划：NDVI 首次下载记录新增文件/字节/请求；FVC 复用同波段
   不新增；NDMI 复用；NDRE 追加红边波段并再次新增；重跑最后一次新增为 0；
2. 缓存校验：缓存文件损坏后核验标 stale 并触发补齐（新增字节/请求）；
3. 主候选下载失败按候选顺序替补，记录 fallback_used 与替换原因；
4. 多景按统一网格拼接并登记合成场景（MOSAIC_*，成员可追溯）；
5. 矿区质检按项目边界 SCL 实测判定，缺质量波段时只用元数据预估且不得把未知当 0。
"""
import os
import sys

import numpy as np
import rasterio
import pytest
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import config as cfg  # noqa: E402
from backend import flow as F  # noqa: E402
from backend import indexer  # noqa: E402
from backend.downloader import jobs  # noqa: E402

TR = from_origin(500000.0, 4200200.0, 10.0, 10.0)
BOUNDS = [116.30, 39.90, 116.34, 39.94]


def _write_tif(path, arr, crs="EPSG:32650", tr=None, dtype="float32"):
    a = np.asarray(arr)
    h, w = a.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h,
                       count=1, dtype=dtype, crs=crs,
                       transform=tr or TR) as ds:
        ds.write(a.astype(dtype), 1)
    return path


@pytest.fixture
def f05_env(tmp_path, monkeypatch):
    scenes_path = tmp_path / "scenes.json"
    monkeypatch.setattr(cfg, "SCENES_PATH", str(scenes_path))
    cfg.save_scenes([])
    monkeypatch.setattr(jobs, "CACHE_PATH", str(tmp_path / "asset_cache.json"))
    dl_root = tmp_path / "downloads"
    dl_root.mkdir()
    monkeypatch.setattr(F, "_download_root", lambda: str(dl_root))

    products = {
        "P1": {"name": "S2_P1", "date": "2025-01-10", "bounds": BOUNDS},
        "P2": {"name": "S2_P2", "date": "2025-01-12", "bounds": BOUNDS},
        "PA": {"name": "S2_PA", "date": "2025-01-10", "bounds": BOUNDS,
               "split": "left"},
        "PB": {"name": "S2_PB", "date": "2025-01-10", "bounds": BOUNDS,
               "split": "right"},
    }
    state = {"calls": [], "fail": set()}

    def fake_dl(product_id, fmt, dest_root, update, need_red_edge=False):
        state["calls"].append({"product_id": product_id,
                               "need_red_edge": bool(need_red_edge)})
        if product_id in state["fail"]:
            raise RuntimeError("模拟网络中断")
        info = products[product_id]
        outdir = os.path.join(dest_root, info["name"])
        os.makedirs(outdir, exist_ok=True)
        bands = {}
        names = ["blue", "green", "red", "nir", "swir1", "swir2", "scl"]
        if need_red_edge:
            names += ["re", "nir2"]
        for b in names:
            p = os.path.join(outdir, f"{b}.tif")
            if b == "scl":
                arr = np.full((16, 16), 4, "uint8")
                _write_tif(p, arr, dtype="uint8")
            else:
                arr = np.full((16, 16), 0.25, "float32")
                if info.get("split") == "left":
                    arr[:, 8:] = -9999.0
                elif info.get("split") == "right":
                    arr[:, :8] = -9999.0
                _write_tif(p, arr)
            bands[b] = p
        sc = indexer.register_scene(scene_id=info["name"], source="sentinel",
                                    date=info["date"], cloud=5.0, root=outdir,
                                    product_id=product_id, bands_override=bands)
        return sc

    monkeypatch.setattr(jobs, "download_sentinel", fake_dl)
    return {"tmp": tmp_path, "dl_root": dl_root, "state": state,
            "products": products}


def _cfg(indices):
    return {"indices": list(indices), "source": "sentinel", "format": "bands",
            "max_cloud": 20, "min_coverage": 80, "bbox": BOUNDS}


def _run_ctx(indices):
    product = {"product_id": "P1", "name": "S2_P1", "source": "sentinel",
               "bounds": BOUNDS, "size_bytes": 100000}
    run = {"run_id": "R_F05", "project_id": "P_F05", "config": _cfg(indices)}
    return {"run": run, "outputs": {}}, product


def test_f05_incremental_download_records_and_last_run_zero(f05_env):
    st = f05_env["state"]
    # 1) NDVI 首次下载：真实发起 1 次请求并记录新增文件/字节
    ctx, prod = _run_ctx(["NDVI"])
    r1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r1["ok"], r1
    d1 = r1["downloads"]
    assert d1["requests"] == 1
    assert d1["added_files"] >= 3 and d1["added_bytes"] > 0
    assert st["calls"][-1] == {"product_id": "P1", "need_red_edge": False}
    assert "red" in r1["plan"]["necessary"] and "nir" in r1["plan"]["necessary"]
    assert "re" not in r1["plan"]["necessary"]

    # 2) FVC 复用同一对波段：缓存核验通过，不发起下载，新增为 0
    ctx, prod = _run_ctx(["NDVI", "FVC"])
    r2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r2["ok"] and r2["downloads"]["cached"] is True
    assert r2["downloads"]["requests"] == 0
    assert r2["downloads"]["added_files"] == 0 and r2["downloads"]["added_bytes"] == 0
    assert r2["skipped_reason"]
    assert len(st["calls"]) == 1

    # 3) NDMI 所需 swir1 已随标准包落盘并写入缓存索引：仍不重复下载
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI"])
    r3 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r3["ok"] and r3["downloads"]["requests"] == 0
    assert "swir1" in r3["plan"]["necessary"]

    # 4) NDRE 需要红边：发起新请求并新增红边文件（B05/B8A）
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI", "NDRE"])
    r4 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r4["ok"], r4
    d4 = r4["downloads"]
    assert len(st["calls"]) == 2
    assert st["calls"][-1] == {"product_id": "P1", "need_red_edge": True}
    assert d4["requests"] == 1
    assert d4["added_files"] >= 2 and d4["added_bytes"] > 0
    assert "re" in r4["plan"]["necessary"]
    assert all(p.endswith((".tif",)) for p in d4["added_paths"])

    # 5) 重跑同模板：最后一次无新增下载
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI", "NDRE"])
    r5 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r5["ok"] and r5["downloads"]["cached"] is True
    assert r5["downloads"]["requests"] == 0
    assert r5["downloads"]["added_files"] == 0 and r5["downloads"]["added_bytes"] == 0
    assert r5["downloads"]["added_paths"] == []
    assert len(st["calls"]) == 2


def test_f05_cache_corruption_detected_and_replenished(f05_env):
    st = f05_env["state"]
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI"])
    r1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r1["ok"]
    # 破坏已缓存的 swir1 文件（截断），缓存核验应识别为损坏并补齐
    cache = jobs.cache_all()
    swir = next(v for k, v in cache.items() if "|swir1|" in k)
    with open(swir["path"], "wb") as f:
        f.write(b"corrupted")
    verified = F._verified_cache()
    assert any(v.get("stale") for v in verified.values())
    ctx, prod = _run_ctx(["NDVI", "FVC", "NDMI"])
    r2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    assert r2["ok"], r2
    d = r2["downloads"]
    assert d["requests"] >= 1 and not d.get("cached")
    assert d["added_files"] >= 1 and d["added_bytes"] > 0
    # 补齐后再次核验恢复通过
    assert not any(v.get("stale") for v in F._verified_cache().values())


def test_f05_download_falls_back_to_alternative_candidate(f05_env):
    st = f05_env["state"]
    st["fail"].add("P1")
    cfg_run = {"run_id": "R_FB", "project_id": "P_FB",
               "config": _cfg(["NDVI"])}
    ctx = {"run": cfg_run, "outputs": {"select": {
        "product": {"product_id": "P1", "name": "S2_P1", "source": "sentinel",
                    "bounds": BOUNDS, "size_bytes": 100000},
        "alternatives": [{"product_id": "P2", "name": "S2_P2",
                          "source": "sentinel", "bounds": BOUNDS,
                          "size_bytes": 100000}],
    }}}
    out = F._adapter_download(ctx)
    assert out.get("scene_id") == "S2_P2", out
    assert out["fallback_used"] is True
    assert out["replacements"] and out["replacements"][0]["product_id"] == "P1"
    assert "网络中断" in out["replacements"][0]["error"]
    used = [c["product_id"] for c in st["calls"]]
    assert used[0] == "P1" and used[-1] == "P2"
    assert used.count("P1") == 3      # 主候选失败后按 retry=2 重试 3 次再替补

    # 全部候选失败：明确报错并给出 fallback 决策，不产出假场景
    st["fail"].add("P2")
    st["fail"].add("P9")
    st["fail"].add("P8")
    ctx2 = {"run": {"run_id": "R_FB2", "project_id": "P_FB2",
                    "config": _cfg(["NDVI"])},
            "outputs": {"select": {"product": {"product_id": "P9", "name": "S2_P9"},
                                   "alternatives": [{"product_id": "P8", "name": "S2_P8"}]}}}
    out2 = F._adapter_download(ctx2)
    assert "error" in out2 and "scene_id" not in out2
    assert out2["fallback"]["action"] in ("missing", "expand_window")


def test_f05_mosaic_tiles_registers_composite_scene(f05_env):
    st = f05_env["state"]
    run = {"run_id": "R_MOS", "project_id": "P_MOS",
           "config": dict(_cfg(["NDVI"]), mosaic=True, allow_cross_date=False)}
    ctx = {"run": run, "outputs": {"select": {
        "product": {"product_id": "PA", "name": "S2_PA", "source": "sentinel",
                    "bounds": BOUNDS, "size_bytes": 100000},
        "mosaic": True,
        "tiles": [
            {"product_id": "PA", "id": "PA", "name": "S2_PA",
             "source": "sentinel", "bounds": BOUNDS, "date": "2025-01-10",
             "size_bytes": 100000},
            {"product_id": "PB", "id": "PB", "name": "S2_PB",
             "source": "sentinel", "bounds": BOUNDS, "date": "2025-01-10",
             "size_bytes": 100000}]}}}
    out = F._adapter_download(ctx)
    assert out.get("ok") or out.get("scene_id"), out
    assert out["scene_id"].startswith("MOSAIC_")
    sc = F._find_scene(sid=out["scene_id"])
    assert sc and sc.get("mosaic") is True
    assert sc["mosaic_members"] == ["PA", "PB"]
    # 拼接结果同时包含左半与右半有效像元，空洞为 0
    with rasterio.open(sc["bands"]["red"]) as ds:
        arr = ds.read(1)
    assert (arr != -9999).sum() == arr.size
    rep = out.get("mosaic") or []
    assert rep and rep[0]["report"]["scene_count"] == 2


def test_f05_mine_quality_uses_scl_and_unknown_never_zero(f05_env):
    tmp = f05_env["tmp"]
    # 构造 EPSG:4326 SCL 栅格：矿界内大部分为云（7/8/9）
    tr = from_origin(116.30, 39.94, 0.0002, 0.0002)
    scl_cloudy = np.full((20, 20), 7, "uint8")
    scl_cloudy[0:4, :] = 4
    p_cloudy = _write_tif(str(tmp / "scl_cloudy.tif"), scl_cloudy, "EPSG:4326",
                          tr, dtype="uint8")
    scl_clear = np.full((20, 20), 4, "uint8")
    p_clear = _write_tif(str(tmp / "scl_clear.tif"), scl_clear, "EPSG:4326",
                         tr, dtype="uint8")
    poly = {"type": "Polygon", "coordinates": [[
        [116.3002, 39.9362], [116.3038, 39.9362],
        [116.3038, 39.9398], [116.3002, 39.9398],
        [116.3002, 39.9362]]]}
    qcfg = {"max_cloud": 20, "min_effective_pct": 80,
            "clip": {"geojson": poly, "bbox": [116.3002, 39.9362, 116.3038, 39.9398]}}

    # 1) 矿内多云（整景 SCL 实测）→ 质量复核不通过
    scene_bad = {"scene_id": "Q_BAD", "name": "Q_BAD", "source": "sentinel",
                 "date": "2025-01-10", "cloud": 5.0, "root": str(tmp),
                 "bands": {"scl": p_cloudy}}
    cfg.save_scenes([scene_bad])
    ctx = {"run": {"run_id": "R_Q", "project_id": "P_Q", "config": qcfg},
           "outputs": {"download": {"scene_id": "Q_BAD"}}}
    out_bad = F._adapter_quality(ctx)
    assert "error" in out_bad, out_bad
    assert out_bad["quality"]["verified"] is True
    assert out_bad["quality"]["cloud_shadow_union_pct"] > 20

    # 2) 矿内清晰 → 通过，依据为矿区 SCL 实测（不只看整景云量）
    scene_ok = dict(scene_bad, scene_id="Q_OK", name="Q_OK",
                    cloud=80.0, bands={"scl": p_clear})
    cfg.save_scenes([scene_ok])
    ctx = {"run": {"run_id": "R_Q", "project_id": "P_Q", "config": qcfg},
           "outputs": {"download": {"scene_id": "Q_OK"}}}
    out_ok = F._adapter_quality(ctx)
    assert out_ok.get("passed") is True and out_ok["verified"] is True
    assert "SCL" in out_ok["basis"] or "scl" in out_ok["basis"]

    # 3) 缺质量波段 + 有元数据云量：仅元数据预估，verified=False 且未知不计 0
    scene_est = {"scene_id": "Q_EST", "name": "Q_EST", "source": "sentinel",
                 "date": "2025-01-10", "cloud": 12.0, "root": str(tmp),
                 "bands": {}}
    cfg.save_scenes([scene_est])
    ctx = {"run": {"run_id": "R_Q", "project_id": "P_Q", "config": qcfg},
           "outputs": {"download": {"scene_id": "Q_EST"}}}
    out_est = F._adapter_quality(ctx)
    assert out_est.get("passed") is True and out_est["verified"] is False
    assert "元数据" in out_est["basis"]
    assert out_est["quality"].get("estimate") is True
    assert out_est["quality"]["effective_pct"] is None

    # 4) 既无质量波段又无元数据云量：无法判定 → 报错（不得当 0 云放行）
    scene_unknown = dict(scene_est, scene_id="Q_UNK", name="Q_UNK", cloud=None)
    cfg.save_scenes([scene_unknown])
    ctx = {"run": {"run_id": "R_Q", "project_id": "P_Q", "config": qcfg},
           "outputs": {"download": {"scene_id": "Q_UNK"}}}
    out_unk = F._adapter_quality(ctx)
    assert "error" in out_unk and "无法判定" in out_unk["error"]
