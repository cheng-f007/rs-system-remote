# -*- coding: utf-8 -*-
"""R4-02 复垦坐标系/范围实测：EPSG:32650 影像左半分区与显式 WGS84 几何掩膜、独立复算与掩膜图。

在临时目录生成 16×16 EPSG:32650（10m）合成场景（复用 f07 夹具生成函数，仅在临时副本操作），
调用产品接口后独立复算像元数/面积/FVC 增量，并输出掩膜 PNG 与 JSON 记录。

    python tools/verify_round5_scope.py
输出：
    docs/e2e/round5_scope_check.json
    docs/e2e/round5_scope_mask_geometry.png
    docs/e2e/round5_scope_mask_zone.png
    docs/e2e/round5_scope_mask_hole.png
"""
import hashlib
import json
import os
import struct
import sys
import tempfile
import time
import zlib

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import transform_geom
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as shp_transform

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from backend import app as appmod  # noqa: E402
from backend import config as cfg  # noqa: E402
from backend import flow as F  # noqa: E402
from backend import flow_reports as FR  # noqa: E402
from backend import mine_patches as MP  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import templates as T  # noqa: E402
from backend.indices import pipeline, utils as iutils  # noqa: E402
from test_review_f07_flow_chain import _make_scene  # noqa: E402

OUT_DIR = os.path.join(ROOT, "docs", "e2e")
OUT_JSON = os.path.join(OUT_DIR, "round5_scope_check.json")
TR = from_origin(500000, 4420000, 10, 10)
URL = "/api/mining/v15/reclamation/evaluate"
EPSG = "EPSG:32650"


def _utm(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[
        [x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]}


def _utm_hole():
    outer = [[500000, 4420000], [500080, 4420000],
             [500080, 4419840], [500000, 4419840], [500000, 4420000]]
    hole = [[500020, 4419960], [500040, 4419960],
            [500040, 4419980], [500020, 4419980], [500020, 4419960]]
    return {"type": "Polygon", "coordinates": [outer, hole]}


def _png(path, mask, scale=16):
    h, w = mask.shape
    rgb = np.where(mask[..., None], np.array([235, 245, 235], np.uint8),
                   np.array([40, 44, 52], np.uint8)).astype(np.uint8)
    big = np.repeat(np.repeat(rgb, scale, axis=0), scale, axis=1)
    H, W = big.shape[:2]
    raw = b"".join(b"\x00" + big[y].tobytes() for y in range(H))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return os.path.relpath(path, ROOT).replace("\\", "/")


def _independent(wgs_geom, geom_crs="EPSG:4326"):
    """独立复算：pyproj 直接投影 → 与影像范围求交面积 / 像元面积；栅格化复核像元数。"""
    from pyproj import Transformer

    def _fn(coords):
        tr = Transformer.from_crs(geom_crs, EPSG, always_xy=True)
        x, y = tr.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    from shapely import transform as _shp_transform
    g = _shp_transform(shape(wgs_geom), _fn)
    extent = box(500000, 4419840, 500160, 4420000)
    inter = g.intersection(extent)
    area_m2 = round(float(inter.area), 4)
    mask = rasterize([(g, 1)], out_shape=(16, 16), transform=TR, fill=0,
                     dtype="uint8").astype(bool)
    return g, inter, area_m2, mask


def _fvc_delta(mask):
    gopts = {"mask": "none"}
    fb, _ = pipeline.compute_array("F07_BEFORE", "FVC", gopts=gopts)
    fc, _ = pipeline.compute_array("F07_AFTER", "FVC", gopts=gopts)
    fb, fc = np.asarray(fb, float), np.asarray(fc, float)
    mb = float(fb[mask].mean())
    mc = float(fc[mask].mean())
    return mb, mc, round((mc - mb) * 100, 6)


def main():
    tmp = tempfile.mkdtemp(prefix="round5_scope_")
    cfg.SCENES_PATH = os.path.join(tmp, "scenes.json")
    results = os.path.join(tmp, "results")
    os.makedirs(results, exist_ok=True)
    pipeline.get_results_root = lambda: results
    iutils.get_results_root = lambda: results
    cfg.get_results_root = lambda: results
    appmod.get_results_root = lambda: results
    projects_mod.PROJECTS_PATH = os.path.join(tmp, "projects.json")
    F.FLOW_RUNS_PATH = os.path.join(tmp, "flow_runs.json")
    FR.REPORTS_PATH = os.path.join(tmp, "reports.json")
    MP.REVIEWS_PATH = os.path.join(tmp, "patch_reviews.json")
    T.TEMPLATES_PATH = os.path.join(tmp, "templates.json")
    T.TVDI_BASELINES_PATH = os.path.join(tmp, "tvdi.json")

    s1 = _make_scene(__import__("pathlib").Path(tmp), "F07_BEFORE", change=False)
    s2 = _make_scene(__import__("pathlib").Path(tmp), "F07_AFTER", change=True)
    cfg.save_scenes([s1, s2])
    for sc in (s1, s2):
        for p in sc["bands"].values():
            with rasterio.open(p, "r+") as ds:
                ds.crs = EPSG
                ds.transform = TR
    p = projects_mod.create_project({"name": "R5 范围实测", "number": "R5-01",
                                     "mineral": "煤", "timezone": "Asia/Shanghai",
                                     "default_source": "sentinel"})
    pid = p["project_id"]
    left = _utm(500000, 4420000, 500080, 4419840)
    left_wgs = transform_geom(EPSG, "EPSG:4326", left)
    zone = projects_mod.add_zone(pid, "pit", left_wgs, name="左半无变化区")
    hole = _utm_hole()
    hole_wgs = transform_geom(EPSG, "EPSG:4326", hole)
    zhole = projects_mod.add_zone(pid, "dump", hole_wgs, name="左半带孔区")

    base = dict(project_id=pid, indices=["FVC", "BSI"], options={"mask": "none"},
                before=dict(scene_id="F07_BEFORE", date="2025-01-10"),
                current=dict(scene_id="F07_AFTER", date="2025-02-10"))
    c = TestClient(appmod.app)

    def ev(body):
        r = c.post(URL, json=body)
        d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        return r, d

    rec = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
           "raster": {"crs": EPSG, "transform": [500000, 10, 0, 4420000, 0, -10],
                      "shape": [16, 16], "pixel_m": 10, "pixel_area_m2": 100.0},
           "inputs": {"left_zone_wgs84": left_wgs, "left_hole_wgs84": hole_wgs},
           "cases": {}}
    all_ok = True

    for name, body, png_name, wgs_in, zone_mask_pixels in (
        ("geometry", dict(base, scope="geometry", geometry=left_wgs, parcel_id="R-GEO"),
         "round5_scope_mask_geometry.png", left_wgs, 128),
        ("zone", dict(base, scope="zone", zone_id=zone["zone_id"]),
         "round5_scope_mask_zone.png", left_wgs, 128),
        ("hole", dict(base, scope="zone", zone_id=zhole["zone_id"]),
         "round5_scope_mask_hole.png", hole_wgs, 124),
    ):
        r, d = ev(body)
        g_ind, inter, area_m2, mask_ind = _independent(wgs_in)
        mb, mc, delta_ind = _fvc_delta(mask_ind)
        api_val = ((d.get("indicators") or {}).get("fvc_increment") or {}).get("value")
        api_px = (d.get("zone_mapping") or {}).get("mask_pixels")
        png_rel = _png(os.path.join(OUT_DIR, png_name), mask_ind)
        ok = (r.status_code == 200 and api_px == int(mask_ind.sum()) == zone_mask_pixels
              and api_val == 0 and delta_ind == 0
              and abs(float(area_m2) - api_px * 100.0) < 1.0)
        all_ok = all_ok and ok
        rec["cases"][name] = {
            "status": r.status_code, "ok": bool(ok),
            "request_scope": body.get("scope"), "request_zone_id": body.get("zone_id"),
            "api": {"mask_pixels": api_px,
                    "mask_area_m2": (d.get("scope") or {}).get("mask_area_m2"),
                    "fvc_increment": api_val,
                    "fvc_detail": ((d.get("indicators") or {}).get("fvc_increment") or {}).get("detail"),
                    "scope": d.get("scope"), "headers": {
                        "X-RS-Scope-Mode": r.headers.get("x-rs-scope-mode"),
                        "X-RS-Scope-Source": r.headers.get("x-rs-scope-source"),
                        "X-RS-Scope-Mask-Pixels": r.headers.get("x-rs-scope-mask-pixels"),
                    }},
            "independent": {"polygon_area_m2": area_m2,
                            "intersection_area_m2": round(float(inter.area), 4),
                            "mask_pixels": int(mask_ind.sum()),
                            "expected_pixels_from_area": round(float(inter.area) / 100.0, 4),
                            "fvc_before_mean": round(mb, 6), "fvc_after_mean": round(mc, 6),
                            "fvc_delta_recomputed": delta_ind},
            "mask_image": png_rel,
            "mask_image_sha256": hashlib.sha256(open(os.path.join(OUT_DIR, png_name), "rb").read()).hexdigest(),
        }

    # 对照区（WGS84 左半几何 + F07_BEFORE）独立核查相对恢复水平≈0
    r, d = ev(dict(base, scope="zone", zone_id=zone["zone_id"],
                   control={"scene_id": "F07_BEFORE", "date": "2025-01-10",
                            "geojson": left_wgs}))
    rel = ((d.get("indicators") or {}).get("relative_recovery_level") or {})
    ok_c = (r.status_code == 200 and rel.get("computed") is True
            and abs(float(rel.get("value") or 0)) < 1e-4
            and (d.get("control_scope") or {}).get("mask_pixels") == 128)
    all_ok = all_ok and ok_c
    rec["cases"]["control"] = {"status": r.status_code, "ok": bool(ok_c),
                               "relative_recovery_level": rel,
                               "control_scope": d.get("control_scope")}

    # 缺参阻断（scope=zone 无项目/无分区）与显式全区对照
    miss_body = dict(base, scope="zone", parcel_id="demo")
    miss_body.pop("project_id", None)
    r_miss, d_miss = ev(miss_body)
    r_full, d_full = ev(dict(base, scope="full", parcel_id="R-FULL"))
    ok_m = r_miss.status_code == 400 and "indicators" not in d_miss
    ok_f = r_full.status_code == 200 and d_full.get("scope_mode") == "full_extent" \
        and ((d_full.get("indicators") or {}).get("fvc_increment") or {}).get("value") not in (0, None)
    all_ok = all_ok and ok_m and ok_f
    rec["cases"]["missing_scope"] = {"status": r_miss.status_code, "ok": bool(ok_m),
                                     "body": d_miss,
                                     "headers": {"X-RS-Scope-Source": r_miss.headers.get("x-rs-scope-source")}}
    rec["cases"]["explicit_full"] = {"status": r_full.status_code, "ok": bool(ok_f),
                                     "scope_mode": d_full.get("scope_mode"),
                                     "mask_pixels": (d_full.get("zone_mapping") or {}).get("mask_pixels"),
                                     "fvc_increment": ((d_full.get("indicators") or {}).get("fvc_increment") or {}).get("value"),
                                     "headers": {"X-RS-Scope-Mode": r_full.headers.get("x-rs-scope-mode"),
                                                 "X-RS-Scope-Source": r_full.headers.get("x-rs-scope-source")}}
    rec["all_ok"] = bool(all_ok)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)
    print(json.dumps({"all_ok": bool(all_ok), "out": OUT_JSON,
                      "cases": {k: {"ok": v.get("ok"), "status": v.get("status"),
                                    "api_px": (v.get("api") or {}).get("mask_pixels"),
                                    "ind_px": (v.get("independent") or {}).get("mask_pixels"),
                                    "delta_api": (v.get("api") or {}).get("fvc_increment"),
                                    "delta_ind": (v.get("independent") or {}).get("fvc_delta_recomputed")}
                                    for k, v in rec["cases"].items()}},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
