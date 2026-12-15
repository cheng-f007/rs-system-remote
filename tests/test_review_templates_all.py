# -*- coding: utf-8 -*-
"""九套内置模板逐套实际执行与导出验证（复验台账 模板验收 TPL-01～09 / 整改复验 M04-04）。

对每套模板 × 适用传感器：
1. `preview_dependencies` 列出 ok/degraded/not_applicable 及原因（缺波段不静默跳过）；
2. 对所有可执行入口（含变体入口 AWEI_NSH、NDWI 指定公式等）调用真实 `run_indices` 计算；
3. 检查每个入口产出 GeoTIFF、预览 PNG、stats.json 均可打开，数值有效（非全空）；
4. 用首个成果导出专题图 PNG + PDF 并回读校验；
5. `mine_drought` 先拟合冻结 TVDI 基准景干湿边再执行固定边；
   `eco_quality`/`thermal_env` 在含 ST_B10 的 Landsat 场景执行，哨兵场景不适用项必须带原因。
"""
import json
import os
import sys

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import config as cfg  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import reporting as reporting_mod  # noqa: E402
from backend import templates as T  # noqa: E402
from backend.indices import pipeline, utils as iutils  # noqa: E402

TR = from_origin(116.3000, 39.9400, 0.0002, 0.0002)
N = 64


def _write(path, arr, dtype):
    h, w = arr.shape
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=1,
                       dtype=dtype, crs="EPSG:4326", transform=TR) as ds:
        ds.write(arr.astype(dtype), 1)
    return path


def _make_scene(tmp_path, sid, sensor):
    """合成 64×64 场景：NDVI 随列增加、TVDI/LST 三角形分布，含红边（哨兵）/热红外（Landsat）。"""
    root = tmp_path / f"bands_{sid}"
    root.mkdir(parents=True, exist_ok=True)
    yy, xx = np.mgrid[0:N, 0:N]
    xn = xx / (N - 1.0)
    yn = yy / (N - 1.0)
    ndvi = np.clip(-0.15 + 0.95 * xn + 0.12 * (yn - 0.5) * xn, -0.25, 0.85)
    base = 0.20 + 0.05 * yn
    refl = {}
    refl["nir"] = base * (1.0 + ndvi)
    refl["red"] = base * (1.0 - ndvi)
    refl["green"] = refl["red"] * 0.75 + 0.03
    refl["blue"] = refl["red"] * 0.55 + 0.02
    refl["swir1"] = 0.10 + 0.20 * (1.0 - ndvi)
    refl["swir2"] = 0.06 + 0.12 * (1.0 - ndvi)
    refl["re"] = refl["red"] * 0.5 + 0.08 * xn
    for k in refl:
        refl[k] = np.clip(refl[k], 0.01, 0.95)
    # LST 三角形：湿边 293+8*NDVI，干边 318-35*NDVI，TVDI 随 y 增大
    wet = 293.0 + 8.0 * ndvi
    dry = 318.0 - 35.0 * ndvi
    lst = wet + yn * (dry - wet)
    bands = {}
    if sensor == "landsat":
        # Landsat C2 L2：ρ = DN*2.75e-5 - 0.2
        for k, arr in refl.items():
            if k == "re":
                continue
            dn = (arr + 0.2) / 2.75e-5
            p = str(root / f"{k}.tif")
            _write(p, np.clip(np.round(dn), 1, 65535), "uint16")
            bands[k] = p
        st_dn = (lst - 149.0) / 0.00341802
        p = str(root / "st.tif")
        _write(p, np.clip(np.round(st_dn), 1, 65535), "uint16")
        bands["st"] = p
    else:
        # 哨兵 L2A：ρ = (DN+offset)/10000，offset=-1000 → DN=ρ*10000+1000
        for k, arr in refl.items():
            dn = arr * 10000.0 + 1000.0
            p = str(root / f"{k}.tif")
            _write(p, np.clip(np.round(dn), 1, 65535), "uint16")
            bands[k] = p
    return {"scene_id": sid, "name": sid, "product_id": sid, "source": sensor,
            "date": "2025-03-10", "cloud": 0.0, "root": str(root),
            "bands": bands, "has_thermal": sensor == "landsat"}


@pytest.fixture
def tpl_env(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "SCENES_PATH", str(tmp_path / "scenes.json"))
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setattr(pipeline, "get_results_root", lambda: str(results))
    monkeypatch.setattr(iutils, "get_results_root", lambda: str(results))
    monkeypatch.setattr(cfg, "get_results_root", lambda: str(results))
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH", str(tmp_path / "projects.json"))
    monkeypatch.setattr(T, "TEMPLATES_PATH", str(tmp_path / "templates.json"))
    monkeypatch.setattr(T, "TVDI_BASELINES_PATH", str(tmp_path / "tvdi.json"))
    ls = _make_scene(tmp_path, "TPL_LANDSAT", "landsat")
    se = _make_scene(tmp_path, "TPL_SENTINEL", "sentinel")
    cfg.save_scenes([ls, se])
    return {"tmp": tmp_path, "results": results,
            "scenes": {"landsat": ls, "sentinel": se}}


def _entry_params(spec, entry, index, formula):
    params = dict((spec.get("index_params") or {}).get(index) or {})
    if entry != index:
        return dict((spec.get("index_params") or {}).get(entry) or {})
    if formula:
        params["formula"] = formula
    return params


def test_nine_templates_execute_and_export(tpl_env):
    tmp = tpl_env["tmp"]
    report = []
    # mine_drought：先拟合冻结 TVDI 基准景干湿边
    fitted = T.fit_tvdi_baseline("TPL_LANDSAT")
    edge = fitted["edge_fixed"]
    assert len(edge["dry"]) == 2 and len(edge["wet"]) == 2
    T.set_tvdi_baseline("mine_drought", scene_id="TPL_LANDSAT",
                        edge_fixed=edge, note="九模板回归基准景")

    for tid in T.BUILTIN_ORDER:
        base = T.get_template(tid)
        snap = T.render_template(tid, sensor="landsat")
        spec = snap["spec"]
        for sensor in ("landsat", "sentinel"):
            deps = T.preview_dependencies(T._clean_spec(base), sensor=sensor)
            ok_entries = [e for e in deps["indices"] if e["status"] in ("ok", "degraded")]
            na_entries = [e for e in deps["indices"] if e["status"] == "not_applicable"]
            # 所有不适用项必须带中文原因
            for e in na_entries:
                assert e.get("reason"), (tid, sensor, e)
            if not ok_entries:
                report.append({"template": tid, "sensor": sensor,
                               "status": "not_applicable", "entries": 0,
                               "reasons": [e["reason"] for e in na_entries]})
                continue
            scene_id = tpl_env["scenes"][sensor]["scene_id"]
            # 按入口分别执行（变体入口直接运行；同指数不同公式分开运行）
            results_all = {}
            for e in ok_entries:
                entry = e["entry"]
                params = _entry_params(spec, entry, e["index"], e.get("formula"))
                # TVDI 固定边：注入已冻结基准
                if entry == "TVDI":
                    params = dict(params)
                    params["edge_fixed"] = edge
                res = pipeline.run_indices(
                    [scene_id], [entry], None, {"mask": "none"}, {entry: params},
                    None, False, None, project_id="P_TPL", run_id=f"tpl_{tid}_{sensor}")
                assert res, (tid, sensor, entry, "无结果")
                row = res[0]
                assert row.get("status", "success") not in ("failed", "error"), (tid, entry, row)
                tif = row.get("tif")
                assert tif and os.path.isfile(tif), (tid, entry, row)
                with rasterio.open(tif) as ds:
                    arr = ds.read(1).astype("float64")
                    assert np.isfinite(arr).any(), (tid, entry, "结果全为空")
                st = row.get("stats")
                assert isinstance(st, dict) and st.get("valid_pct") is not None, (tid, entry, st)
                stats_path = os.path.join(row.get("out_dir") or "", "stats.json")
                assert os.path.isfile(stats_path), (tid, entry, stats_path)
                with open(stats_path, encoding="utf-8") as _f:
                    saved = json.load(_f)
                assert saved.get("index") == row.get("index"), (tid, entry, saved.get("index"))
                preview = row.get("preview_fs")
                assert preview and os.path.isfile(preview), (tid, entry, preview)
                results_all[e["entry"]] = row
            # 导出专题图（PNG + PDF）并回读
            first = next(iter(results_all.values()))
            out_base = str(tmp / f"map_{tid}_{sensor}")
            out = reporting_mod.render_thematic_map(
                out_base, title=f"{base['name']}·{sensor}",
                rasters=[first["tif"]], kind="single",
                metadata={"metric": first.get("index"), "period": "2025-03"})
            assert os.path.getsize(out["png"]) > 0 and os.path.getsize(out["pdf"]) > 0
            with open(out["png"], "rb") as f:
                assert f.read(4) == b"\x89PNG"
            with open(out["pdf"], "rb") as f:
                assert f.read(4) == b"%PDF"
            report.append({"template": tid, "sensor": sensor, "status": "ok",
                           "entries": len(ok_entries),
                           "entry_names": sorted(results_all),
                           "not_applicable": [e["index"] for e in na_entries],
                           "map_png": out["png"]})
    # 九套模板全部覆盖，且全部有可执行项
    tids = {r["template"] for r in report}
    assert tids == set(T.BUILTIN_ORDER)
    ok_tids = {r["template"] for r in report if r["status"] == "ok"}
    assert ok_tids == set(T.BUILTIN_ORDER), report
    # 尾矿库含阴影/非阴影两种 AWEI；年度综合含 18 核心入口（哨兵缺热红外项带原因）
    tail = [r for r in report if r["template"] == "tailings_water" and r["sensor"] == "landsat"][0]
    assert "AWEI_NSH" in tail["entry_names"] and "AWEI" in tail["entry_names"]
    ann_ls = [r for r in report if r["template"] == "annual_comprehensive" and r["sensor"] == "landsat"][0]
    assert "TVDI" in ann_ls["entry_names"] and "LST" in ann_ls["entry_names"]
    assert "NDRE" in ann_ls["not_applicable"]
    ann_se = [r for r in report if r["template"] == "annual_comprehensive" and r["sensor"] == "sentinel"][0]
    assert "LST" in ann_se["not_applicable"]
    # 输出清单留档到测试临时目录，便于人工核对
    with open(tmp / "templates_exec.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
