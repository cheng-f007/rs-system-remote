# -*- coding: utf-8 -*-
"""read_band_grid 降采样读取整型波段的回归测试。

Landsat C2 L2 的 SR/ST 是 uint16 且带 nodata=0；开启 max_px 降采样时
`ma.filled(np.nan)` 对 uint16 masked 数组会抛
`TypeError: Cannot convert fill_value nan to dtype uint16`，
导致真实 Landsat 场景在降采样模式下 NDVI/LST 全部失败（Sentinel 是 float 不受影响）。
"""
import numpy as np
import rasterio
from rasterio.transform import from_origin

from backend.indices.utils import read_band_grid


def _make_uint16(path, nodata=0):
    data = np.full((80, 80), 3000, np.uint16)
    data[:10, :] = nodata
    with rasterio.open(path, "w", driver="GTiff", height=80, width=80,
                       count=1, dtype="uint16", crs="EPSG:32649",
                       transform=from_origin(500000, 4420000, 10, 10),
                       nodata=nodata) as dst:
        dst.write(data, 1)


def test_downsample_read_uint16_band_with_nodata(tmp_path):
    p = str(tmp_path / "B04.tif")
    _make_uint16(p)
    arr, tr = read_band_grid(p, max_px=400)      # 80x80=6400 > 400 → 走降采样
    assert arr.dtype == np.float32
    assert arr.shape[0] < 80 and arr.shape[1] < 80
    assert np.isfinite(arr).any()
    assert np.isnan(arr).any()                   # nodata 区被填成 NaN
    v = arr[np.isfinite(arr)]
    assert v.min() >= 2990 and v.max() <= 3010


def test_default_read_uint16_band_keeps_values(tmp_path):
    p = str(tmp_path / "B04.tif")
    _make_uint16(p)
    arr, _ = read_band_grid(p)
    assert arr.shape == (80, 80) and arr.dtype == np.float32
    assert arr[40, 40] == 3000.0 and np.isnan(arr[0, 0])
