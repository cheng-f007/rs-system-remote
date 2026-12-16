# -*- coding: utf-8 -*-
"""R3-01 实测记录：分块像元可读性校验（正常/损坏/缓存复用/重试）。

在 _review_work/round4/pixel_meas 独立临时目录运行合成数据，输出
docs/e2e/round4_r3_pixel_check.json（相对路径，不触碰生产数据）。
"""
import json
import os
import shutil
import sys
import time

import numpy as np
import rasterio
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import config as cfg  # noqa: E402
from backend import flow as F  # noqa: E402
from backend import indexer  # noqa: E402
from backend.downloader import jobs  # noqa: E402

TMP = r"G:/rs_system/_review_work/round4/pixel_meas"
if os.path.isdir(TMP):
    shutil.rmtree(TMP)
os.makedirs(os.path.join(TMP, "downloads"), exist_ok=True)
TR = from_origin(500000.0, 4200200.0, 10.0, 10.0)
BOUNDS = [116.30, 39.90, 116.34, 39.94]


def write_tif(path, arr, dtype="float32", size=None):
    a = np.asarray(arr, dtype=dtype)
    h, w = a.shape
    if size is not None:
        prof = dict(driver="GTiff", width=w, height=h, count=1, dtype=dtype,
                    crs="EPSG:32650", transform=TR, tiled=True,
                    blockxsize=size, blockysize=size, compress="none")
    else:
        prof = dict(driver="GTiff", width=w, height=h, count=1, dtype=dtype,
                    crs="EPSG:32650", transform=TR)
    with rasterio.open(path, "w", **prof) as ds:
        ds.write(a, 1)
    return path


def rel(p):
    return os.path.relpath(p, r"G:/rs_system").replace("\\", "/")


def run():
    records = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
               "window_px": F.PIXEL_CHECK_WINDOW, "records": []}
    cfg.SCENES_PATH = os.path.join(TMP, "scenes.json")
    cfg.save_scenes([])
    jobs.CACHE_PATH = os.path.join(TMP, "asset_cache.json")
    F._download_root = lambda: os.path.join(TMP, "downloads")
    calls = {"n": 0}
    state = {"truncate_red": False}

    def fake_dl(product_id, fmt, dest_root, update, need_red_edge=False):
        calls["n"] += 1
        outdir = os.path.join(dest_root, "S2_P1")
        os.makedirs(outdir, exist_ok=True)
        bands = {}
        for b in ("blue", "green", "red", "nir", "swir1", "swir2", "scl"):
            p = os.path.join(outdir, f"{b}.tif")
            if b == "scl":
                write_tif(p, np.full((16, 16), 4, "uint8"), dtype="uint8")
            else:
                write_tif(p, np.full((16, 16), 0.25, "float32"))
            bands[b] = p
        if state["truncate_red"]:
            rp = bands["red"]
            with open(rp, "rb") as f:
                data = f.read()
            with open(rp, "wb") as f:
                f.write(data[:-200])
        sc = indexer.register_scene(scene_id="S2_P1", source="sentinel",
                                    date="2025-01-10", cloud=5.0, root=outdir,
                                    product_id=product_id, bands_override=bands)
        return sc

    jobs.download_sentinel = fake_dl
    ctx = {"run": {"run_id": "R_MEAS", "project_id": "P_MEAS",
                   "config": {"indices": ["NDVI"], "source": "sentinel",
                              "format": "bands", "bbox": BOUNDS}},
           "outputs": {}}
    prod = {"product_id": "P1", "name": "S2_P1", "source": "sentinel",
            "bounds": BOUNDS, "size_bytes": 100000}

    t0 = time.perf_counter()
    r1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    dt1 = round((time.perf_counter() - t0) * 1000, 2)
    records["records"].append({
        "case": "first_download_16x16",
        "ok": bool(r1.get("ok")), "elapsed_ms": dt1,
        "download_requests": calls["n"],
        "verified_for_indices": r1.get("downloads", {}).get("verified_for_indices"),
        "pixel_check": r1.get("downloads", {}).get("pixel_check"),
    })
    t0 = time.perf_counter()
    r2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    dt2 = round((time.perf_counter() - t0) * 1000, 2)
    records["records"].append({
        "case": "cache_reuse_second_call",
        "ok": bool(r2.get("ok")),
        "cached": r2.get("downloads", {}).get("cached"),
        "download_requests_total": calls["n"], "elapsed_ms": dt2,
        "pixel_check_skipped": "pixel_check" not in (r2.get("downloads") or {}),
    })

    # 正常大景 1200x1200（分块窗口 1024 → 4 块）
    big = write_tif(os.path.join(TMP, "large_1200.tif"),
                    np.linspace(0, 1, 1200 * 1200, dtype="float32").reshape(1200, 1200),
                    size=256)
    t0 = time.perf_counter()
    info = F._verify_band_pixels(big)
    dt = round((time.perf_counter() - t0) * 1000, 2)
    records["records"].append({
        "case": "large_raster_1200x1200", "ok": info.get("ok"),
        "elapsed_ms": dt, "blocks": info.get("blocks"),
        "window": info.get("window"),
        "shape": [info.get("width"), info.get("height")],
        "tiled_block": 256,
    })
    # 截尾损坏：文件头仍可打开读出尺寸，数据块读取失败
    data = open(big, "rb").read()
    bad = os.path.join(TMP, "large_1200_truncated.tif")
    open(bad, "wb").write(data[:-4096])
    t0 = time.perf_counter()
    det = F._check_scene_bands_detail({"scene_id": "BIG", "bands": {"red": bad}}, ["red"])
    dt = round((time.perf_counter() - t0) * 1000, 2)
    records["records"].append({
        "case": "large_raster_truncated_tail",
        "ok": not det["unreadable"], "elapsed_ms": dt,
        "unreadable": det["unreadable"],
        "band_detail": det["bands"][0],
    })

    # 首次下载数据块损坏 → 阻断且不写可信摘要；修复后重取成功
    cfg.save_scenes([])
    os.remove(jobs.CACHE_PATH) if os.path.exists(jobs.CACHE_PATH) else None
    calls["n"] = 0
    state["truncate_red"] = True
    t0 = time.perf_counter()
    rb1 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    dt = round((time.perf_counter() - t0) * 1000, 2)
    rec_bad = next((v for v in jobs.cache_all().values() if v.get("band") == "red"), {})
    records["records"].append({
        "case": "download_truncated_block_first",
        "ok": bool(rb1.get("ok")), "elapsed_ms": dt,
        "verified_for_indices": rb1.get("downloads", {}).get("verified_for_indices"),
        "error": rb1.get("error"),
        "red_record": {"pixel_verified": rec_bad.get("pixel_verified"),
                       "has_trusted_checksum": bool(rec_bad.get("checksum")),
                       "stale": rec_bad.get("stale"),
                       "observed_checksum": bool(rec_bad.get("observed_checksum"))},
        "pixel_check": rb1.get("downloads", {}).get("pixel_check"),
    })
    state["truncate_red"] = False
    t0 = time.perf_counter()
    rb2 = F._ensure_product_assets(ctx, prod, ctx["run"]["config"])
    dt = round((time.perf_counter() - t0) * 1000, 2)
    rec_ok = next((v for v in jobs.cache_all().values() if v.get("band") == "red"), {})
    records["records"].append({
        "case": "refetch_after_fix",
        "ok": bool(rb2.get("ok")), "elapsed_ms": dt,
        "download_requests_total": calls["n"],
        "red_record": {"pixel_verified": rec_ok.get("pixel_verified"),
                       "has_trusted_checksum": bool(rec_ok.get("checksum")),
                       "stale": rec_ok.get("stale")},
    })
    records["all_ok"] = all(
        (r["case"] == "large_raster_truncated_tail" and r["ok"] is False)
        or (r["case"] == "download_truncated_block_first" and r["ok"] is False
            and r["verified_for_indices"] is False
            and r["red_record"]["pixel_verified"] is not True
            and not r["red_record"]["has_trusted_checksum"])
        or (r["case"] in ("first_download_16x16", "cache_reuse_second_call",
                          "large_raster_1200x1200", "refetch_after_fix")
            and r["ok"] is True)
        for r in records["records"])
    out = os.path.join(ROOT, "docs", "e2e", "round4_r3_pixel_check.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    print(json.dumps(records, ensure_ascii=False, indent=2)[:2500])
    return 0 if records["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(run())
