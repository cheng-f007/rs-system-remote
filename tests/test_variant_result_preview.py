# -*- coding: utf-8 -*-
"""参数变体结果（RSEI@hash / TVDI@hash）的预览与下载回归。

问题：结果目录名带 @hash，但 PNG/TIF 文件名用基础指数名；
前端把 result_key（含 @）当 index_name 传接口，导致拼出错误文件名 404 破图。
"""
import os
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from backend import app as A
from backend import config
from backend.indices import utils as U


@pytest.fixture
def variant_scene(tmp_path, monkeypatch):
    """构造一个带 @hash 目录的参数变体结果（RSEI@abc123）。"""
    monkeypatch.setattr(A, "get_results_root", lambda: str(tmp_path))
    monkeypatch.setattr(U, "get_results_root", lambda: str(tmp_path))
    sid = "S1"
    idx = "RSEI@abc123"
    base = str(tmp_path)
    d = os.path.join(base, sid, idx)
    os.makedirs(d, exist_ok=True)
    from PIL import Image
    Image.new("RGB", (8, 8), (255, 0, 0)).save(os.path.join(d, "RSEI_preview.png"))
    Image.new("RGB", (8, 8), (0, 255, 0)).save(os.path.join(d, "RSEI_class.png"))
    import json
    with open(os.path.join(d, "stats.json"), "w", encoding="utf-8") as f:
        json.dump({"preview_fs": os.path.join(d, "RSEI_preview.png"),
                   "sym_class_tif": os.path.join(d, "RSEI_class.tif")}, f)
    return sid, idx


def test_variant_preview_via_api(variant_scene):
    sid, idx = variant_scene
    c = TestClient(A.app)
    r = c.get(f"/api/result-image/{sid}/{idx}/preview")
    assert r.status_code == 200, r.text[:200]
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_variant_class_preview_via_api(variant_scene):
    sid, idx = variant_scene
    c = TestClient(A.app)
    r = c.get(f"/api/result-image/{sid}/{idx}/class")
    assert r.status_code == 200, r.text[:200]
