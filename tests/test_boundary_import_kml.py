# -*- coding: utf-8 -*-
"""边界文件导入回归：KML 上传必须成功落库，不得报「GeoJSON 结构不合法」。

根因：api_boundary_import 把 parse_boundary_file 的包装字典直接传给 add_boundary，
而 add_boundary 需要裸 GeoJSON；本测试覆盖 KML/GeoJSON 两种文件端到端上传。
"""
from fastapi.testclient import TestClient

from backend import app as A
from backend import projects as P


KML = b'''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark>
<Polygon><outerBoundaryIs><LinearRing><coordinates>
109.0,38.0,0 109.1,38.0,0 109.1,38.1,0 109.0,38.1,0 109.0,38.0,0
</coordinates></LinearRing></outerBoundaryIs></Polygon>
</Placemark></Document></kml>'''

GEOJSON = b'''{"type":"Polygon","coordinates":[[
[109.0,38.0],[109.1,38.0],[109.1,38.1],[109.0,38.1],[109.0,38.0]]]}'''


def _project():
    import uuid
    made = P.create_project({"name": "KML导入测试",
                             "number": "KML-REG-" + uuid.uuid4().hex[:10]})
    return made["project_id"]


def test_kml_import_via_api(tmp_path):
    """上传 KML 应返回 200，并写入一条非近似边界。"""
    pid = _project()
    c = TestClient(A.app)
    r = c.post(f"/api/projects/{pid}/boundaries/import?kind=monitoring&name=ydtl_2026",
               files={"file": ("陕西煤业化工集团有限责任公司.kml", KML,
                               "application/vnd.google-earth.kml+xml")})
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert body.get("geojson", {}).get("type") in ("Polygon", "MultiPolygon")
    assert body.get("area_km2", 0) > 0
    rows = P.list_boundaries(pid, kind="monitoring")
    assert any(b["boundary_id"] == body["boundary_id"] for b in rows)


def test_geojson_import_via_api(tmp_path):
    """GeoJSON 文件同样走 import 接口，行为一致。"""
    pid = _project()
    c = TestClient(A.app)
    r = c.post(f"/api/projects/{pid}/boundaries/import?kind=monitoring",
               files={"file": ("范围.geojson", GEOJSON, "application/geo+json")})
    assert r.status_code == 200, r.text[:300]
    assert r.json().get("geojson", {}).get("type") == "Polygon"
