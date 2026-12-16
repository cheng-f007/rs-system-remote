# -*- coding: utf-8 -*-
"""第五轮 R4-02 四期样包独立复核：在四轮复核基础上增加复垦范围空间口径核对。

只读 docs/e2e/sample_pack_round5_20261216，不修改样包内任何数据、不调用复垦接口，
直接读样包导出的 04_exports/复垦评价_*.json、_state/projects.json 与 03_results 下的
指数 TIF，独立重投影分区几何→栅格化→按掩膜重算 FVC 均值与增量。

用法：python tools/verify_round5_sample_pack.py [pack_dir] [out_json]
默认：pack_dir=docs/e2e/sample_pack_round5_20261216
      out_json=docs/e2e/round5_sample_pack_check.json
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np
import rasterio
from pyproj import CRS, Geod, Transformer
from rasterio.features import rasterize
from shapely import transform as shp_transform
from shapely.geometry import shape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.verify_round4_sample_pack import verify as verify_round4  # noqa: E402


def _crs(x):
    try:
        return CRS.from_user_input(x)
    except Exception:
        return None


def _crs_text(c):
    try:
        return CRS.from_user_input(c).to_string() if c is not None else None
    except Exception:
        return str(c) if c is not None else None


def _project(geom, src, dst):
    """独立投影：pyproj Transformer + shapely.transform，返回 (geom, reprojected)。"""
    cs, cd = _crs(src), _crs(dst)
    if cs is None or cd is None:
        raise ValueError(f"CRS 无法识别：{src!r} → {dst!r}")
    if cs.equals(cd):
        return geom, False
    tr = Transformer.from_crs(cs, cd, always_xy=True)

    def _fn(coords):
        x, y = tr.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    return shp_transform(geom, _fn), True


def _pixel_area_m2(profile):
    """像元实地面积：地理坐标用 pyproj.Geod 椭球面积，投影坐标用 |a*e|×单位换算²。"""
    t = profile["transform"]
    c = _crs(profile.get("crs"))
    if c is not None and c.is_geographic:
        corners = [tuple(t @ (col, row)) for col, row in ((0, 0), (1, 0), (1, 1), (0, 1))]
        ll = corners if c.to_epsg() == 4326 else [
            Transformer.from_crs(c, "EPSG:4326", always_xy=True).transform(x, y)
            for x, y in corners]
        geod = Geod(ellps="WGS84")
        area, _ = geod.polygon_area_perimeter([p[0] for p in ll], [p[1] for p in ll])
        return abs(float(area))
    factor = 1.0
    if c is not None and c.is_projected:
        try:
            factor = float(c.axis_info[0].unit_conversion_factor)
        except (IndexError, TypeError, ValueError):
            factor = 1.0
    return abs(float(t.a)) * abs(float(t.e)) * factor * factor


def _find_tif(results_root, pid, run_id, idx):
    run_dir = os.path.join(results_root, "__runs__", pid, run_id)
    cands = []
    for dp, _dn, fs in os.walk(run_dir):
        for fn in fs:
            if fn == f"{idx}.tif" and os.path.basename(dp).split("@")[0] == idx:
                cands.append(os.path.join(dp, fn))
    return sorted(cands)[0] if cands else None


def _masked_mean(path, mask):
    with rasterio.open(path) as ds:
        arr = ds.read(1).astype("float64")
        finite = np.isfinite(arr)
        if ds.nodata is not None and not (isinstance(ds.nodata, float) and np.isnan(ds.nodata)):
            finite &= arr != ds.nodata
    ok = mask & finite
    return (round(float(arr[ok].mean()), 6) if ok.any() else None), int(ok.sum())


def verify(pack_dir):
    pack_dir = os.path.abspath(pack_dir)
    out = verify_round4(pack_dir)
    extra = {"pack": out.get("pack"), "checks": {}, "problems": []}

    def bad(msg):
        extra["problems"].append(msg)
        out["ok"] = False
        out.setdefault("problems", []).append("R5: " + msg)

    results_root = os.path.join(pack_dir, "03_results")
    with open(os.path.join(pack_dir, "00_manifest.json"), "r", encoding="utf-8") as f:
        man = json.load(f)
    pid = man["project"]["project_id"]
    runs = {r["period"]: r for r in man.get("runs") or []}

    rec_files = sorted(glob.glob(os.path.join(pack_dir, "04_exports", "复垦评价*.json")))
    if not rec_files:
        bad("缺少复垦评价导出 JSON")
        out["round5_scope_check"] = extra
        return out
    with open(rec_files[0], "r", encoding="utf-8-sig") as f:
        rec = json.load(f)
    scope = rec.get("scope") or {}
    zm = rec.get("zone_mapping") or {}
    ind = rec.get("indicators") or {}
    ctrl = rec.get("control_scope") or {}

    # 1) 导出记录的字段自洽（空间口径已显式落到响应/导出）
    extra["export_scope"] = {
        "file": os.path.relpath(rec_files[0], ROOT).replace("\\", "/"),
        "scope": scope, "zone_mapping": zm, "control_scope": ctrl,
    }
    for k in ("geometry_crs", "raster_crs", "reprojected", "mask_pixels",
              "mask_area_m2", "compat_source"):
        if k not in scope:
            bad(f"导出 scope 缺少字段 {k}")
        if k not in zm:
            bad(f"导出 zone_mapping 缺少字段 {k}")
    if scope.get("mask_pixels") != zm.get("mask_pixels"):
        bad(f"scope 与 zone_mapping 的 mask_pixels 不一致：{scope.get('mask_pixels')} != {zm.get('mask_pixels')}")

    # 2) 读样包状态与当前期 FVC 栅格
    with open(os.path.join(pack_dir, "_state", "projects.json"), "r", encoding="utf-8") as f:
        st = json.load(f)
    zones = [z for z in (st.get("zones") or []) if z.get("project_id") == pid]
    zone = next((z for z in zones if z.get("zone_id") == rec.get("zone_id")), None)
    per = ind.get("fvc_increment", {}).get("periods") or []
    if len(per) < 2:
        bad("fvc_increment 缺少基期/当前期日期")
        out["round5_scope_check"] = extra
        return out
    with open(os.path.join(pack_dir, "_state", "scenes.json"), "r", encoding="utf-8") as f:
        scenes = json.load(f)
    sid_by_date = {s.get("date"): s.get("scene_id") for s in scenes}
    run_by_sid = {r.get("scene_id"): r for r in runs.values()}
    period_by_date = {}
    for pname, r in runs.items():
        sid = r.get("scene_id")
        for s in scenes:
            if s.get("scene_id") == sid and s.get("date"):
                period_by_date[s["date"]] = pname

    checks = {}
    if zone is None:
        bad(f"projects.json 中找不到分区 {rec.get('zone_id')}")
    else:
        zsrc = zone.get("crs") or ((zone.get("geojson") or {}).get("crs") or {}).get("properties", {}).get("name") or "EPSG:4326"
        zgeom = shape(zone["geojson"])
        cur_period = period_by_date.get(per[1])
        bef_period = period_by_date.get(per[0])
        cur_tif = _find_tif(results_root, pid, runs[cur_period]["run_id"], "FVC") if cur_period else None
        bef_tif = _find_tif(results_root, pid, runs[bef_period]["run_id"], "FVC") if bef_period else None
        if not cur_tif or not bef_tif:
            bad(f"找不到 FVC 栅格：before={bef_tif} current={cur_tif}")
        else:
            with rasterio.open(cur_tif) as ds:
                prof = ds.profile.copy()
                rast_crs = ds.crs
            rast_crs_txt = _crs_text(rast_crs)
            g_proj, reproj = _project(zgeom, zsrc, rast_crs_txt)
            burn = rasterize([(g_proj, 1)], out_shape=(int(prof["height"]), int(prof["width"])),
                             transform=prof["transform"], fill=0, dtype="uint8",
                             all_touched=False).astype(bool)
            px = int(burn.sum())
            px_area = _pixel_area_m2(prof)
            area = round(px * px_area, 4)

            # 独立校验 1：几何投影 + 栅格化像元数与导出/接口一致
            ok_px = (px == scope.get("mask_pixels") == zm.get("mask_pixels")
                     == ind.get("fvc_increment", {}).get("effective_denominator"))
            if not ok_px:
                bad(f"独立栅格化像元数不一致：独立 {px}，导出 {scope.get('mask_pixels')}/"
                    f"{zm.get('mask_pixels')}，有效分母 "
                    f"{ind.get('fvc_increment', {}).get('effective_denominator')}")
            ok_area = abs(area - float(scope.get("mask_area_m2") or -1)) <= 0.01
            if not ok_area:
                bad(f"掩膜面积不一致：独立 {area}，导出 {scope.get('mask_area_m2')}")
            ok_crs = (_crs(scope.get("raster_crs")) is not None
                      and rast_crs is not None
                      and _crs(scope.get("raster_crs")).equals(rast_crs))
            if not ok_crs:
                bad(f"raster_crs 与样包栅格不符：导出 {scope.get('raster_crs')}，栅格 {rast_crs_txt}")
            ok_reproj = bool(scope.get("reprojected")) == bool(reproj)
            if not ok_reproj:
                bad(f"reprojected 标记与独立判断不符：导出 {scope.get('reprojected')}，独立 {reproj}")

            # 独立校验 2：按掩膜从基期/当前期 FVC 栅格重算均值与增量
            bef_mean, bef_n = _masked_mean(bef_tif, burn)
            cur_mean, cur_n = _masked_mean(cur_tif, burn)
            inc = round((cur_mean - bef_mean) * 100, 6)
            fv = ind.get("fvc_increment") or {}
            det = fv.get("detail") or {}
            ok_inc = (abs(float(fv.get("value") or 0) - inc) <= 5e-4
                      and det.get("before_mean") is not None
                      and det.get("current_mean") is not None
                      and abs(det["before_mean"] - bef_mean) <= 1e-5
                      and abs(det["current_mean"] - cur_mean) <= 1e-5)
            if not ok_inc:
                bad(f"FVC 增量/均值不一致：独立 {bef_mean}→{cur_mean} 增量 {inc}，"
                    f"导出 {det.get('before_mean')}→{det.get('current_mean')} 增量 {fv.get('value')}")

            checks.update({
                "zone_id": rec.get("zone_id"),
                "geometry_source_crs": zsrc,
                "geometry_crs_declared": scope.get("geometry_crs"),
                "raster_crs_actual": rast_crs_txt,
                "reprojected_overall": reproj,
                "independent_mask_pixels": px,
                "export_mask_pixels": scope.get("mask_pixels"),
                "independent_pixel_area_m2": round(px_area, 4),
                "independent_mask_area_m2": area,
                "export_mask_area_m2": scope.get("mask_area_m2"),
                "fvc_before_tif": os.path.relpath(bef_tif, pack_dir).replace("\\", "/"),
                "fvc_current_tif": os.path.relpath(cur_tif, pack_dir).replace("\\", "/"),
                "independent_fvc_before_mean": bef_mean, "independent_fvc_before_pixels": bef_n,
                "independent_fvc_current_mean": cur_mean, "independent_fvc_current_pixels": cur_n,
                "independent_fvc_increment": inc,
                "export_fvc_increment": fv.get("value"),
                "export_detail": det,
                "checks": {"mask_pixels_match": ok_px, "mask_area_match": ok_area,
                           "raster_crs_match": ok_crs, "reprojected_match": ok_reproj,
                           "fvc_increment_match": ok_inc},
            })

    # 3) 对照区与相对恢复水平（导出值自洽；对照区几何不在导出中，面积/均值由专门范围核验记录）
    try:
        cur_mean_ind = (checks.get("independent_fvc_current_mean")
                        if checks.get("independent_fvc_current_mean") is not None
                        else (ind.get("fvc_increment", {}).get("detail") or {}).get("current_mean"))
        rel = ind.get("relative_recovery_level") or {}
        cmean = (rel.get("detail") or {}).get("control_mean")
        c_val = round(cur_mean_ind - cmean, 6) if (cur_mean_ind is not None and cmean is not None) else None
        ok_rel = (c_val is not None and abs(float(rel.get("value") or 0) - c_val) <= 2e-6)
        if not ok_rel:
            bad(f"相对恢复水平与当前期/对照区均值不一致：独立 {c_val}，导出 {rel.get('value')}")
        ok_cs = (ctrl.get("mask_pixels") is not None and int(ctrl["mask_pixels"]) > 0
                 and bool(ctrl.get("matches")) is True
                 and _crs(ctrl.get("raster_crs")) is not None
                 and bool(ctrl.get("reprojected")) == (not _crs(ctrl.get("geometry_crs")).equals(_crs(ctrl.get("raster_crs")))))
        if not ok_cs:
            bad(f"control_scope 字段不自洽：{ctrl}")
        checks["control_relative_check"] = {
            "control_scope": ctrl,
            "relative_recovery_level_value": rel.get("value"),
            "expected_from_means": c_val,
            "ratio": (rel.get("detail") or {}).get("ratio"),
            "checks": {"relative_formula_match": ok_rel, "control_scope_consistent": ok_cs},
        }
    except Exception as exc:  # pragma: no cover
        bad(f"对照区一致性检查异常：{exc!r}")

    # 4) 旧版无 scope 调用可追踪：样包构建器以旧用法（不带 scope）调用复垦接口
    checks["legacy_trace"] = {
        "compat_source": scope.get("compat_source"),
        "legacy_inferred": scope.get("legacy_inferred"),
        "legacy_unscoped": scope.get("legacy_unscoped"),
        "requested_scope": scope.get("requested_scope"),
        "explicit_full_extent": scope.get("explicit_full_extent"),
        "note": "样包构建器沿用旧调用（不带 scope），应标记 legacy_inferred 且仍按分区模式解析；显式请求为 explicit",
    }
    if not (scope.get("compat_source") == "legacy_inferred"
            and scope.get("legacy_inferred") is True
            and scope.get("requested_scope") is None
            and scope.get("explicit_full_extent") is False):
        bad(f"旧版调用追踪标记异常：{checks['legacy_trace']}")

    extra["checks"] = checks
    extra["ok"] = not extra["problems"]
    out["round5_scope_check"] = extra
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    pack = argv[0] if argv else os.path.join(
        ROOT, "docs", "e2e", "sample_pack_round5_20261216")
    out_path = argv[1] if len(argv) > 1 else os.path.join(
        ROOT, "docs", "e2e", "round5_sample_pack_check.json")
    res = verify(pack)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    r5 = res.get("round5_scope_check") or {}
    summary = {
        "pack": res.get("pack"), "ok": res.get("ok"), "problems": res.get("problems"),
        "manifest_files": res.get("manifest_files"),
        "runs": [{"period": r["period"],
                  "means": {k: v.get("mean_recomputed") for k, v in r["indices"].items()}}
                 for r in res.get("runs", [])],
        "reclamation_ok": (res.get("reclamation_check") or {}).get("valid"),
        "round5_scope_ok": r5.get("ok"),
        "round5_scope": {
            "zone": (r5.get("checks") or {}).get("zone_id"),
            "mask_pixels": (r5.get("checks") or {}).get("independent_mask_pixels"),
            "mask_area_m2": (r5.get("checks") or {}).get("independent_mask_area_m2"),
            "fvc_increment": (r5.get("checks") or {}).get("independent_fvc_increment"),
            "checks": (r5.get("checks") or {}).get("checks"),
        },
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
