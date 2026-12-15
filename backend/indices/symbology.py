"""V1.6 样式导出扩展：在既有 utils.write_symbology_files 之上补充专项能力。

不改动 registry.py 或其它 indices 文件（专家 B/C 域）。本模块仅新增：
  - export_index_symbology(index, ...)  : 按注册指数名自动取色带/断点，导出 lyrx/qml/clr/内嵌配色 tif
  - export_diff_symbology(...)          : 差值/变化类发散配色（同值同色，NoData 独立）
  - validate_style_bundle(dir)          : 校验样式文件齐全且可被解析

真实依赖（Python315 实测）：matplotlib/rasterio/geopandas/pyogrio 可用；
osgeo(GDAL Python 绑定) 与 fiona 缺失。.lyr(ArcMap) 需 arcpy 环境，由 tools/make_lyr.py
覆盖；本模块导出的 .lyrx(ArcGIS Pro)/.qml(QGIS)/内嵌 colormap tif 不依赖 arcpy。
"""
from __future__ import annotations

import json
import os

from . import registry
from .utils import INVALID_RGB, write_symbology_files


def _colors_hex(colors) -> list[str]:
    return ["#%02X%02X%02X" % tuple(int(c) for c in col[:3]) for col in colors]


def export_index_symbology(out_dir: str, *, index: str, profile: dict,
                           class_arr=None, vmin=None, vmax=None) -> dict:
    """M10-03：按注册指数自动取色带/断点/标签，导出 ArcGIS Pro + QGIS 样式。

    index 需在 registry.SPECS 注册。返回 write_symbology_files 的文件清单，
    另附 colors_hex 与 scheme 供报告/前端图例复用。
    """
    spec = registry.SPECS.get(index)
    if spec is None:
        raise ValueError(f"未注册指数：{index}")
    scheme_name = spec.get("classes")
    scheme = registry.CLASS_SCHEMES.get(scheme_name or "")
    rng = spec.get("range") or [None, None]
    vmin = rng[0] if vmin is None else vmin
    vmax = rng[1] if vmax is None else vmax
    ramp = registry.RAMP_DEFS.get(spec.get("ramp", "veg"), registry.RAMP_DEFS["veg"])
    breaks = labels = colors = None
    if scheme:
        breaks = scheme.get("breaks") or scheme.get("breaks_k")
        labels = scheme.get("labels")
        colors = registry.CLASS_COLORS[scheme["color"]]
    os.makedirs(out_dir, exist_ok=True)
    files = write_symbology_files(
        out_dir, index, profile, vmin=vmin, vmax=vmax,
        ramp_colors=ramp["continuous"], class_arr=class_arr,
        breaks=breaks, labels=labels, colors=colors)
    files["colors_hex"] = _colors_hex(colors or ramp["continuous"])
    files["scheme"] = scheme_name
    files["formula"] = spec.get("formula")
    return files


def export_diff_symbology(out_dir: str, *, name: str, profile: dict,
                          class_arr=None, vmin=-1.0, vmax=1.0) -> dict:
    """M10-02/03：差值/变化类发散配色（红-白-蓝），NoData 独立灰。

    多期统一传入 vmin/vmax（如变化率的固定域），保证同一差值颜色一致。
    """
    ramp = registry.RAMP_DEFS["diverge"]
    os.makedirs(out_dir, exist_ok=True)
    mid = (vmin + vmax) / 2.0
    step = (vmax - vmin) / 4.0
    breaks = [vmin + step, mid, vmax - step]
    labels = [f"{vmin:g}~{breaks[0]:g}（减少）", f"{breaks[0]:g}~{breaks[1]:g}",
              f"{breaks[1]:g}~{breaks[2]:g}", f"{breaks[2]:g}~{vmax:g}（增加）"]
    colors = ramp["discrete"]
    files = write_symbology_files(
        out_dir, name, profile, vmin=vmin, vmax=vmax,
        ramp_colors=ramp["continuous"], class_arr=class_arr,
        breaks=breaks, labels=labels, colors=colors)
    files["colors_hex"] = _colors_hex(colors)
    files["nodata_color"] = list(INVALID_RGB)
    return files


def validate_style_bundle(out_dir: str, *, index: str) -> dict:
    """校验样式文件齐全且结构合法：.lyrx 为 CIM JSON、.qml 为 XML、symbology.json 可解析。"""
    result = {"ok": True, "index": index, "problems": [], "files": {}}
    required = {
        "symbology_json": f"{index}_symbology.json",
        "qml": f"{index}_class.qml",
        "lyrx": f"{index}_class.lyrx",
    }
    for key, name in required.items():
        p = os.path.join(out_dir, name)
        if not os.path.isfile(p) or os.path.getsize(p) == 0:
            result["ok"] = False
            result["problems"].append(f"缺失或空文件: {name}")
            continue
        result["files"][key] = p
    sym = os.path.join(out_dir, required["symbology_json"])
    if os.path.isfile(sym):
        try:
            with open(sym, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data.get("colors"), list) or not data.get("breaks"):
                result["ok"] = False
                result["problems"].append("symbology.json 缺 colors/breaks")
        except Exception as e:
            result["ok"] = False
            result["problems"].append(f"symbology.json 解析失败: {e}")
    lyrx = os.path.join(out_dir, required["lyrx"])
    if os.path.isfile(lyrx):
        try:
            with open(lyrx, encoding="utf-8") as f:
                cim = json.load(f)
            if cim.get("type") != "CIMLayerDocument":
                result["ok"] = False
                result["problems"].append(".lyrx 非 CIMLayerDocument")
        except Exception as e:
            result["ok"] = False
            result["problems"].append(f".lyrx 解析失败: {e}")
    qml = os.path.join(out_dir, required["qml"])
    if os.path.isfile(qml):
        try:
            import xml.etree.ElementTree as ET

            ET.parse(qml)
        except Exception as e:
            result["ok"] = False
            result["problems"].append(f".qml 解析失败: {e}")
    return result
