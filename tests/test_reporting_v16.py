"""V1.6 成果交付测试：M10-01~05，用合成栅格/模拟统计，验证中文、CRS、NoData、归档去重。"""
from __future__ import annotations

import json
import os
import zipfile

import numpy as np
import pytest

from backend import reporting as R
from backend.indices import symbology as S


@pytest.fixture
def synth_tif(tmp_path):
    """合成 32x24 GeoTIFF：含真实 0、NoData(255 由 nan 表达)、梯度值。"""
    import rasterio
    from rasterio.transform import from_origin

    h, w = 24, 32
    arr = np.linspace(-1, 1, h * w).reshape(h, w).astype(np.float32)
    arr[0, 0] = 0.0                      # 真实零值
    arr[2:4, 2:4] = np.nan               # NoData（浮点 nan）
    prof = dict(driver="GTiff", width=w, height=h, count=1, dtype="float32",
                crs="EPSG:4326", transform=from_origin(113.0, 23.2, 0.01, 0.01), nodata=-9999)
    p = str(tmp_path / "ndvi.tif")
    with rasterio.open(p, "w", **prof) as dst:
        dst.write(arr, 1)
    return p, arr, prof


# ---------------- M10-01 ----------------
def test_dependency_report_truthful():
    d = R.dependency_report()
    assert d["制图PNG_PDF"]["available"] is True
    assert d["GeoTIFF"]["available"] is True
    # GDAL/osgeo 如实标为不可用（本机实测）
    assert d["GDAL绑定"]["available"] is False
    assert "rasterio" in d["GDAL绑定"]["backend"]


def test_render_map_templates_four_orientations(tmp_path, synth_tif):
    p, _, _ = synth_tif
    out = R.render_map_templates(str(tmp_path / "maps"), title="矿区NDVI监测图",
                                 rasters=[p], kind="single",
                                 metadata={"project": "甲矿", "period": "2026Q1",
                                           "region": "华北", "metric": "NDVI",
                                           "formula": "(NIR-RED)/(NIR+RED)",
                                           "batch_id": "B1", "run_id": "R1"})
    assert set(out) == {"A4_landscape", "A4_portrait", "A3_landscape", "A3_portrait"}
    for key, res in out.items():
        assert os.path.isfile(res["png"]) and os.path.isfile(res["pdf"])
        assert res["size_px"][0] > 1000 and res["size_px"][1] > 1000
        assert res["paper"] in ("A3", "A4")
        with open(res["pdf"], "rb") as f:
            assert f.read(4) == b"%PDF"
    # A3 横版应比 A4 横版更宽（真实尺寸差异）
    assert out["A3_landscape"]["size_px"][0] > out["A4_landscape"]["size_px"][0]
    assert out["A4_portrait"]["size_px"][1] > out["A4_landscape"]["size_px"][1]


# ---------------- M10-02 ----------------
def test_nodata_and_true_zero_distinct():
    arr = np.array([[np.nan, 0.0, 0.5], [-1.0, 1.0, np.nan]])
    rgba, nd = R._norm_rgba(arr, -1, 1, [(200, 0, 0), (0, 200, 0), (0, 0, 200)],
                            nodata=None)
    assert nd.sum() == 2                       # 两个 nan 判为 NoData
    assert tuple(rgba[0, 0, :3]) == (128, 128, 128)   # NoData 灰
    assert tuple(rgba[0, 1, :3]) != (128, 128, 128)   # 真实 0 走色带，不与 NoData 同色


def test_shared_scale_same_value_same_color():
    """同一数值在两期图中颜色一致。"""
    shared = {"vmin": 0.0, "vmax": 1.0, "colors": [(0, 0, 0), (255, 255, 255)]}
    a = np.array([[0.5]])
    b = np.array([[0.5, 0.8]])
    r1, _ = R._norm_rgba(a, shared["vmin"], shared["vmax"], shared["colors"])
    r2, _ = R._norm_rgba(b, shared["vmin"], shared["vmax"], shared["colors"])
    assert tuple(r1[0, 0, :3]) == tuple(r2[0, 0, :3])


def test_compare_and_difference(tmp_path, synth_tif):
    p, _, _ = synth_tif
    r = R.render_thematic_map(str(tmp_path / "diff.png"), title="前后对照",
                              rasters=[p, p], kind="difference", paper="A4",
                              metadata={"project": "乙矿", "period": "2025-2026"})
    assert os.path.isfile(r["png"]) and r["kind"] == "difference"
    assert r["warnings"] == []


# ---------------- M10-03 ----------------
def test_export_geotiff_colormap(tmp_path):
    import rasterio

    arr = np.array([[0, 1], [2, 255]], dtype=np.uint8)
    prof = dict(width=2, height=2, crs="EPSG:4326",
                transform=rasterio.transform.from_origin(0, 2, 1, 1))
    out = R.export_geotiff(str(tmp_path / "cls.tif"), array=arr, profile=prof,
                           colormap={0: (194, 82, 60), 1: (0, 220, 0), 255: (128, 128, 128)})
    with rasterio.open(out["path"]) as ds:
        cm = ds.colormap(1)
        assert cm[0][:3] == (194, 82, 60)
        assert ds.nodata == 255


def test_export_vector_shp_gpkg_chinese_fields(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    gdf = gpd.GeoDataFrame({"名称": ["甲", "乙"], "NDVI值": [0.3, 0.7]},
                           geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326")
    for ext in (".shp", ".gpkg"):
        res = R.export_vector(str(tmp_path / ("v" + ext)), gdf=gdf)
        assert os.path.isfile(res["path"])
        back = gpd.read_file(res["path"])
        assert len(back) == 2
    res = R.export_vector(str(tmp_path / "v2.shp"), gdf=gdf)
    with open(res["field_map_sidecar"], encoding="utf-8") as f:
        fmap = json.load(f)["field_map"]
    assert set(fmap) == {"名称", "NDVI值"}
    assert all(len(v) <= 10 for v in fmap.values())


def test_export_table_csv_xlsx(tmp_path):
    rows = [{"分区": "北区", "均值": 0.45, "像元": 120}, {"分区": "南区", "均值": 0.31, "像元": 90}]
    csv = R.export_table(str(tmp_path / "s.csv"), rows=rows)
    xls = R.export_table(str(tmp_path / "s.xlsx"), rows=rows)
    assert os.path.getsize(csv["path"]) > 0 and os.path.getsize(xls["path"]) > 0
    with zipfile.ZipFile(xls["path"]) as z:
        assert "xl/worksheets/sheet1.xml" in z.namelist()
        assert "分区" in z.read("xl/sharedStrings.xml").decode("utf-8")
    assert csv["format"] == "csv" and xls["format"] == "xlsx"


def test_symbology_bundle_and_validate(tmp_path):
    from rasterio.transform import from_origin

    prof = dict(width=8, height=8, crs="EPSG:4326", transform=from_origin(0, 8, 1, 1))
    cls = np.zeros((8, 8), dtype=np.int16)
    files = S.export_index_symbology(str(tmp_path / "sym"), index="NDVI",
                                     profile=prof, class_arr=cls)
    assert files["formula"]
    chk = S.validate_style_bundle(str(tmp_path / "sym"), index="NDVI")
    assert chk["ok"], chk["problems"]
    diff = S.export_diff_symbology(str(tmp_path / "diff"), name="DIF", profile=prof,
                                   class_arr=cls, vmin=-0.5, vmax=0.5)
    assert len(diff["colors_hex"]) == 5


# ---------------- M10-04 ----------------
def test_report_docx_pdf_no_auto_conclusion(tmp_path, synth_tif):
    r = R.render_thematic_map(str(tmp_path / "fig.png"), title="成果图",
                              rasters=[synth_tif[0]], kind="single")
    report = {
        "title": "矿山遥感监测报告",
        "project": {"name": "甲矿", "period": "2026Q1", "batch_id": "B1"},
        "overview": "测试项目概况",
        "data_inventory": [{"数据源": "Sentinel-2", "分辨率": "10m"}],
        "methods": ["固定区间归一化"],
        "quality": {"valid_pct": 96.5},
        "thematic_results": [{"指标": "NDVI", "均值": 0.42}],
        "zoning_stats": [{"分区": "北区", "均值": 0.45}],
        "cross_period_stats": [
            {"period": "2025Q4", "available": True, "stats": {"valid_pct": 95.0}},
            {"period": "2026Q1", "available": False, "stats": {"valid_pct": 0.0}},
        ],
        "reclamation": {"达标率": 0.8},
        "patches": [{"类型": "违规占地", "面积": 2.3}],
        "limitations": ["云覆盖影响"],
        "review_opinion": "植被显著改善",  # 诱导性结论，应被缺测保护覆盖
        "attachment_index": [{"附件": "统计表.xlsx"}],
    }
    res = R.write_monitoring_report(str(tmp_path / "report.docx"), report=report,
                                    figures=[r["png"]], pdf_path=str(tmp_path / "report.pdf"))
    assert os.path.getsize(res["docx"]) > 0 and os.path.getsize(res["pdf"]) > 0
    with zipfile.ZipFile(res["docx"]) as z:
        doc = z.read("word/document.xml").decode("utf-8")
        assert "2026Q1" in doc and "未作改善" in doc   # 缺测期不写改善结论
        assert "植被显著改善" not in doc
        assert any(n.startswith("word/media/") for n in z.namelist())
    with open(res["pdf"], "rb") as f:
        assert f.read(4) == b"%PDF"


def test_report_all_valid_keeps_review(tmp_path):
    report = {
        "title": "报告", "project": {},
        "cross_period_stats": [
            {"period": "P1", "stats": {"valid_pct": 90}},
            {"period": "P2", "stats": {"valid_pct": 92}},
        ],
        "review_opinion": "植被整体改善",
    }
    res = R.write_monitoring_report(str(tmp_path / "r.docx"), report=report)
    with zipfile.ZipFile(res["docx"]) as z:
        doc = z.read("word/document.xml").decode("utf-8")
        assert "植被整体改善" in doc


# ---------------- M10-05 ----------------
def test_archive_selective_verify_and_no_credential(tmp_path):
    f1 = tmp_path / "a.tif"
    f2 = tmp_path / "b.csv"
    f3 = tmp_path / "config.yaml"
    f1.write_bytes(b"rasterdata")
    f2.write_bytes(b"x,y\n1,2\n")
    f3.write_text("password: secret123\n")
    items = [
        {"id": "r1", "category": 3, "src": str(f1)},
        {"id": "t1", "category": "09统计表格", "src": str(f2)},
        {"id": "c1", "category": 11, "src": str(f3)},
    ]
    # 选择性导出：不含 c1，避免附带凭据文件
    res = R.archive_batch(str(tmp_path / "out" / "batch.zip"), items=items,
                          meta={"project": "甲矿", "period": "Q1", "password": "LEAK"},
                          selective_ids=["r1", "t1"])
    chk = R.verify_archive(res["zip"])
    assert chk["ok"] and chk["checked"] == 2, chk["problems"]
    with zipfile.ZipFile(res["zip"]) as z:
        names = z.namelist()
        assert "config.yaml" not in " ".join(names)
        mf = json.loads(z.read("manifest.json").decode("utf-8"))
        assert "password" not in mf["meta"]               # 凭据字段被剔除
        assert all(not p["path"].startswith("/") for p in mf["files"])
        assert "03遥感指数成果" in names[0] or any("03遥感" in n for n in names)


def test_archive_unique_names_and_history(tmp_path):
    f = tmp_path / "x.tif"
    f.write_bytes(b"x")
    meta = {"project": "同名矿", "period": "同秒", "region": "R", "metric": "NDVI",
            "formula": "f", "version": "v1", "run_id": "123"}
    n1, n2 = R.build_archive_name(meta), R.build_archive_name(meta)
    assert n1 != n2
    R.archive_batch(str(tmp_path / "hist" / (n1 + ".zip")),
                    items=[{"id": "x", "category": 1, "src": str(f)}], meta=meta)
    R.archive_batch(str(tmp_path / "hist" / (n2 + ".zip")),
                    items=[{"id": "x", "category": 1, "src": str(f)}], meta=meta)
    hist = R.list_archives(str(tmp_path / "hist"))
    assert len(hist) == 2 and all(h["files"] == 1 for h in hist)


def test_verify_detects_tamper(tmp_path):
    f = tmp_path / "d.bin"
    f.write_bytes(b"original")
    res = R.archive_batch(str(tmp_path / "v.zip"),
                          items=[{"id": "d", "category": 11, "src": str(f)}])
    # 篡改 zip 内文件字节
    with zipfile.ZipFile(res["zip"], "a") as z:
        pass
    with zipfile.ZipFile(res["zip"], "r") as z:
        data = {n: z.read(n) for n in z.namelist()}
    with zipfile.ZipFile(res["zip"], "w") as z:
        for n, b in data.items():
            if n.endswith("d.bin"):
                b = b"TAMPERED"
            z.writestr(n, b)
    chk = R.verify_archive(res["zip"])
    assert not chk["ok"]
    assert any("校验不符" in p for p in chk["problems"])
