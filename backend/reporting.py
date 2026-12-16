"""V1.6 成果交付：专业制图、专题图、GIS 成果导出、监测报告、归档。

设计原则
--------
1. 所有成果基于真实传入数据（栅格路径/数组 + 统计字典），绝不硬编码示例数字。
2. 只使用已安装依赖；缺失依赖优雅降级并给出明确提示，绝不生成假文件。
3. 提供纯函数供主代理在 app.py 接入；本模块不改动 app.py/registry/前端。

实际依赖（Python315 实测，见 dependency_report()）：
  - matplotlib  : OK  -> 300 DPI PNG + PDF 制图（A3/A4 横纵四模板）
  - rasterio    : OK  -> GeoTIFF 读写、colormap、真实地理范围
  - geopandas   : OK  -> SHP / GeoPackage / GeoJSON（引擎 pyogrio）
  - pyogrio     : OK  -> 矢量写引擎
  - shapely     : OK  -> 边界/图斑几何
  - Pillow      : OK  -> PNG 尺寸校验
  - python-docx : 缺失 -> .docx 用标准 OOXML(zipfile+xml) 生成，可 Word 编辑
  - reportlab   : 缺失 -> PDF 用 matplotlib PdfPages 生成（多页、中文、嵌图）
  - openpyxl    : 缺失 -> .xlsx 用标准 OOXML 生成，Excel 可打开编辑
  - osgeo/GDAL  : 缺失 -> 由 rasterio/geopandas 覆盖，无需 GDAL Python 绑定
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape as _xml_escape

import numpy as np

# ---------------------------------------------------------------------------
# 依赖检查（如实记录，缺失不 pip install）
# ---------------------------------------------------------------------------


def _has(mod: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def dependency_report() -> dict:
    """返回各能力项的依赖状态：{能力: {available, backend, note}}。"""
    caps = {
        "制图PNG_PDF": ("matplotlib", "matplotlib(Agg)+PdfPages", "300DPI，中文用 msyh.ttc"),
        "GeoTIFF": ("rasterio", "rasterio", "含内嵌 colormap"),
        "矢量SHP_GPKG": ("geopandas", "geopandas+pyogrio", "中文名/短字段映射"),
        "矢量写引擎": ("pyogrio", "pyogrio", "fiona 缺失由 pyogrio 覆盖"),
        "几何": ("shapely", "shapely", "边界/图斑"),
        "PNG校验": ("PIL", "Pillow", "尺寸/DPI 校验"),
        "Word_docx": ("docx", "stdlib OOXML", "python-docx 缺失，用 zipfile+xml 生成可编辑 docx"),
        "PDF报告": ("matplotlib", "matplotlib PdfPages", "reportlab 缺失，用 PdfPages 生成"),
        "Excel_xlsx": ("openpyxl", "stdlib OOXML", "openpyxl 缺失，用 zipfile+xml 生成 .xlsx"),
        "GDAL绑定": ("osgeo", "rasterio 替代", "osgeo 缺失，功能由 rasterio/geopandas 覆盖"),
    }
    out = {}
    for name, (mod, backend, note) in caps.items():
        present = _has(mod)
        if name == "Word_docx":
            # 有 python-docx 也用 OOXML（保证零依赖可复现），但如实标注
            out[name] = {"available": True, "backend": backend,
                         "note": note + ("；python-docx 已装" if present else "；python-docx 未装")}
        elif name == "Excel_xlsx":
            out[name] = {"available": True, "backend": backend,
                         "note": note + ("；openpyxl 已装" if present else "；openpyxl 未装")}
        elif name == "矢量SHP_GPKG":
            out[name] = {"available": present and _has("pyogrio"), "backend": backend, "note": note}
        elif name == "GDAL绑定":
            out[name] = {"available": present, "backend": backend,
                         "note": note + ("；osgeo 已装" if present else "；osgeo 未装（不影响功能）")}
        else:
            out[name] = {"available": present, "backend": backend, "note": note}
    return out


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/msyhbd.ttc",
]

ARCHIVE_CATEGORIES = [
    "01原始遥感影像", "02预处理影像", "03遥感指数成果", "04指数分级成果",
    "05监测分区统计", "06多期变化分析", "07变化图斑", "08专题地图",
    "09统计表格", "10监测报告", "11数据质量及处理记录",
]

REPORT_SECTIONS = [
    "项目概况", "数据清单", "处理方法", "数据质量", "各专题成果",
    "分区与跨期统计", "复垦评价", "变化图斑", "局限与不确定性",
    "复核意见", "附件索引",
]

THEMATIC_KINDS = ("single", "compare", "difference", "classes", "reclamation", "patches")

# A3/A4 毫米尺寸（长边, 短边）
_PAPER_MM = {"A3": (420.0, 297.0), "A4": (297.0, 210.0)}


def _font_prop():
    from matplotlib import font_manager as fm

    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                fm.fontManager.addfont(path)
                return fm.FontProperties(fname=path)
            except Exception:
                continue
    return fm.FontProperties()  # 退化：仍出图，字体由 matplotlib 决定


def _setup_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fp = _font_prop()
    plt.rcParams["font.family"] = fp.get_name()
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 100
    return plt, fp


def _ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def _ramp_colors(name: str) -> list[tuple[int, int, int]]:
    """从 registry 唯一色源取色带（连续优先），避免与系统预览不一致。"""
    try:
        from .indices import registry

        ramp = registry.RAMP_DEFS.get(name) or registry.RAMP_DEFS["veg"]
        seq = ramp.get("continuous") or ramp.get("discrete")
        return [tuple(int(c) for c in col) for col in seq]
    except Exception:
        return [(194, 82, 60), (238, 161, 19), (255, 255, 0), (0, 220, 0), (11, 44, 123)]


def _load_raster(src) -> tuple[np.ndarray, dict]:
    """src 可为 GeoTIFF 路径，或 {"array":..., "profile":...}。返回 (数组, profile)。"""
    import rasterio

    if isinstance(src, str):
        with rasterio.open(src) as ds:
            arr = ds.read(1).astype(np.float64)
            prof = {
                "width": ds.width, "height": ds.height, "crs": ds.crs,
                "transform": ds.transform, "nodata": ds.nodata,
                "bounds": ds.bounds, "dtype": ds.dtypes[0],
            }
        return arr, prof
    if isinstance(src, dict) and "array" in src:
        arr = np.asarray(src["array"], dtype=np.float64)
        prof = dict(src.get("profile") or {})
        if "nodata" not in prof:
            prof["nodata"] = None
        return arr, prof
    raise TypeError("raster 需为 GeoTIFF 路径或 {'array':..., 'profile':...} 字典")


def _rgb_hex(col) -> str:
    return "#%02X%02X%02X" % tuple(int(c) for c in col[:3])


def _norm_rgba(arr, vmin, vmax, colors, nodata=None, discrete=False,
               nodata_rgb=(128, 128, 128)) -> tuple[np.ndarray, np.ndarray]:
    """把数值数组映射为 RGBA；NoData 独立灰色，真实 0 走色带低值，二者绝不混色。

    返回 (rgba uint8[H,W,4], nodata_mask bool[H,W])。供制图与测试直接调用。
    """
    a = np.asarray(arr, dtype=np.float64)
    nd = ~np.isfinite(a)
    if nodata is not None:
        try:
            nd = nd | np.isclose(a, float(nodata), rtol=0, atol=1e-12)
        except (TypeError, ValueError):
            pass
    rgba = np.zeros(a.shape + (4,), dtype=np.uint8)
    valid = ~nd
    cols = list(colors) or [(0, 0, 0)]
    n = len(cols)
    if valid.any():
        av = a[valid]  # 只在有效像元上计算，避免 nan 参与 cast 触发 RuntimeWarning
        if discrete:
            idx = np.clip(np.rint(av).astype(int), 0, n - 1)
        else:
            span = float(vmax) - float(vmin)
            t = (av - float(vmin)) / span if span > 0 else np.zeros_like(av)
            idx = np.clip((np.clip(t, 0, 1) * n).astype(int), 0, n - 1)
        cmap = np.array([[int(c[0]), int(c[1]), int(c[2]), 255] for c in cols], dtype=np.uint8)
        rgba[valid] = cmap[idx]
    rgba[nd] = [int(nodata_rgb[0]), int(nodata_rgb[1]), int(nodata_rgb[2]), 255]
    return rgba, nd


def _extent_from_profile(prof: dict) -> tuple[float, float, float, float]:
    from rasterio.transform import array_bounds

    b = prof.get("bounds")
    if b is not None:
        return (float(b.left), float(b.right), float(b.bottom), float(b.top))
    tr = prof.get("transform")
    h, w = int(prof.get("height", 1)), int(prof.get("width", 1))
    if tr is None:
        return (0.0, float(w), 0.0, float(h))
    left, bottom, right, top = array_bounds(h, w, tr)
    return (float(left), float(right), float(bottom), float(top))


def _nice(v: float) -> float:
    """取 1/2/5×10^n 的整齐值，用于比例尺/刻度。"""
    if not np.isfinite(v) or v <= 0:
        return 1.0
    exp = math.floor(math.log10(v))
    base = v / (10 ** exp)
    step = 1.0 if base < 1.5 else 2.0 if base < 3.0 else 5.0 if base < 7.0 else 10.0
    return step * (10 ** exp)


def _scale_bar(extent, prof, target_frac: float = 0.22):
    """按真实地理范围计算比例尺：返回 (标注, 数据坐标长度)。地理/投影坐标均处理。"""
    left, right, bottom, top = extent
    w = max(right - left, 1e-12)
    span_units = w * target_frac
    crs = prof.get("crs")
    is_geo = bool(crs is not None and getattr(crs, "is_geographic", False))
    if is_geo:
        lat = (top + bottom) / 2.0
        m_per_unit = 111320.0 * math.cos(math.radians(max(-80, min(80, lat))))
        meters = span_units * m_per_unit
        nice_m = _nice(meters)
        data_len = nice_m / max(m_per_unit, 1.0)
        label = (f"{int(nice_m)} m" if nice_m < 1000 else f"{nice_m/1000:g} km")
    else:
        # 投影坐标默认单位为米（若英尺需上层在 profile 里注明，此处按米）
        nice_m = _nice(span_units)
        data_len = nice_m
        label = f"{int(nice_m)} m" if nice_m < 1000 else f"{nice_m/1000:g} km"
    return label, data_len


# ---------------------------------------------------------------------------
# M10-01 / M10-02 专业制图 + 专题图
# ---------------------------------------------------------------------------


def _draw_panel(ax, arr, prof, title, vmin, vmax, colors, nodata, discrete, fp,
                boundary=None, show_grid=True):
    extent = _extent_from_profile(prof)
    rgba, _ = _norm_rgba(arr, vmin, vmax, colors, nodata=nodata, discrete=discrete)
    ax.imshow(rgba, extent=extent, origin="upper", interpolation="nearest", aspect="auto")
    ax.set_title(title, fontproperties=fp, fontsize=11, pad=6)
    if boundary is not None:
        try:
            boundary.plot(ax=ax, facecolor="none", edgecolor="#FFD400", linewidth=1.6, zorder=5)
        except Exception:
            pass
    ax.set_xlim(extent[0], extent[1])
    ax.set_ylim(extent[2], extent[3])
    ax.set_xticks(np.linspace(extent[0], extent[1], 5))
    ax.set_yticks(np.linspace(extent[2], extent[3], 5))
    if show_grid:
        ax.grid(color="#FFFFFF", alpha=0.28, linewidth=0.6, zorder=6)
    ax.tick_params(labelsize=8, colors="#333333")
    return extent


def _north_arrow(ax, fp):
    ax.annotate("N", xy=(0.06, 0.93), xytext=(0.06, 0.78), xycoords="axes fraction",
                textcoords="axes fraction", ha="center", va="center", fontsize=12,
                fontweight="bold", fontproperties=fp, color="#FFFFFF",
                arrowprops=dict(arrowstyle="-|>", color="#FFFFFF", lw=1.8), zorder=9)
    ax.text(0.06, 0.72, "指北针", transform=ax.transAxes, ha="center", fontsize=7,
            fontproperties=fp, color="#FFFFFF", zorder=9)


def _legend_axes(plt, fig, rect, colors, labels, fp, continuous, nodata_shown):
    ax = fig.add_axes(rect)
    ax.axis("off")
    ax.set_title("图例", fontproperties=fp, fontsize=11, loc="left", pad=6)
    y = 0.90
    if continuous and len(colors) > 2:
        grad = np.linspace(0, 1, 256).reshape(-1, 1)
        cmap = np.array([[int(c[0]), int(c[1]), int(c[2])] for c in colors], dtype=float)
        pos = np.linspace(0, 1, len(cmap))
        rgb = np.stack([np.interp(grad.ravel(), pos, cmap[:, k]) for k in range(3)], axis=1)
        rgb = rgb.reshape(256, 1, 3).astype(np.uint8)
        ax.imshow(rgb, extent=(0.05, 0.45, y - 0.22, y), aspect="auto")
        lo, hi = labels[0], labels[-1]
        ax.text(0.05, y - 0.26, str(lo), fontproperties=fp, fontsize=8, va="top")
        ax.text(0.45, y - 0.26, str(hi), fontproperties=fp, fontsize=8, va="top", ha="right")
        y -= 0.36
    else:
        step = min(0.075, 0.62 / max(len(colors), 1))
        for col, lab in zip(colors, labels):
            ax.add_patch(plt.Rectangle((0.05, y - step * 0.7), 0.14, step * 0.7,
                                       transform=ax.transAxes, facecolor=_rgb_hex(col),
                                       edgecolor="#666666", linewidth=0.4))
            ax.text(0.23, y - step * 0.35, str(lab), transform=ax.transAxes,
                    fontproperties=fp, fontsize=8, va="center")
            y -= step
    if nodata_shown:
        ax.add_patch(plt.Rectangle((0.05, y - 0.05), 0.14, 0.05, transform=ax.transAxes,
                                   facecolor="#808080", edgecolor="#666666", linewidth=0.4,
                                   hatch="//"))
        ax.text(0.23, y - 0.025, "NoData/缺测", transform=ax.transAxes,
                fontproperties=fp, fontsize=8, va="center")
    return ax


def render_thematic_map(
    out_path: str,
    *,
    title: str,
    rasters: list[dict],
    kind: str = "single",
    paper: str = "A4",
    orientation: str = "landscape",
    metadata: dict | None = None,
    boundary=None,
    shared_scale: dict | None = None,
    dpi: int = 300,
) -> dict:
    """M10-01/M10-02：渲染专业制图与六类专题图，导出 300DPI PNG + PDF。

    参数
    ----
    out_path : 输出基名（可含 .png，自动派生 .pdf）。
    title : 图名。
    rasters : 单期=[r1]；对比/差值=[基准, 目标]；其余=[主图]。
              r = GeoTIFF 路径 或 {"array": ndarray, "profile": dict, "label": str}。
    kind : single|compare|difference|classes|reclamation|patches。
    paper/orientation : A3|A4、landscape|portrait。
    metadata : {project, period, region, data_source, acquisition_date, resolution_m,
                crs, batch_id, quality_note, map_time, version, run_id, metric, formula}。
    boundary : GeoDataFrame/GeoSeries（可选边界）。
    shared_scale : {vmin, vmax, colors, breaks, labels}。多期传同一份 => 同值同色、统一断点/色带/图例。
    dpi : 300。

    返回
    ----
    {"png", "pdf", "paper", "orientation", "size_px", "kind", "warnings"}。
    """
    if kind not in THEMATIC_KINDS:
        raise ValueError(f"未知专题图类型 {kind}，应为 {THEMATIC_KINDS}")
    plt, fp = _setup_matplotlib()
    meta = dict(metadata or {})
    md = meta.get("metric") or "指数"
    warnings: list[str] = []

    loaded = [_load_raster(r) for r in rasters]
    profiles = [p for _, p in loaded]

    # 统一范围：多期用基准图范围（M10-02 多期统一范围）
    extent = _extent_from_profile(profiles[0])

    # 统一数值域：多期取所有期并集，或显式 shared_scale（保证同值同色）
    sc = dict(shared_scale or {})
    finite_vals = [a[np.isfinite(a)] for a, _ in loaded]
    finite_vals = [v for v in finite_vals if v.size]
    if kind == "difference":
        d = np.subtract(*[a for a, _ in loaded[:2]])
        d = d[np.isfinite(d)]
        data_min = float(-np.max(np.abs(d))) if d.size else -1.0
        data_max = -data_min
        ramp = _ramp_colors("diverge")
    elif kind in ("classes", "reclamation", "patches"):
        data_min, data_max = 0.0, 1.0
        ramp = _ramp_colors(meta.get("ramp", "ndvi"))
    else:
        allv = np.concatenate(finite_vals) if finite_vals else np.array([0.0, 1.0])
        data_min, data_max = float(np.min(allv)), float(np.max(allv))
        ramp = _ramp_colors(meta.get("ramp", "ndvi"))
    if data_max <= data_min:
        data_max = data_min + 1.0
    vmin = float(sc.get("vmin", data_min))
    vmax = float(sc.get("vmax", data_max))
    colors = sc.get("colors") or ramp
    colors = [tuple(int(c) for c in col) for col in colors]
    breaks = sc.get("breaks")
    labels = sc.get("labels")
    if breaks is not None and labels is None:
        labels = [f"{breaks[0]:g}以下"] + [f"{breaks[i]:g}-{breaks[i+1]:g}" for i in range(len(breaks)-1)] + [f"{breaks[-1]:g}以上"]
    if labels is None:
        labels = [f"{vmin:g}", f"{vmax:g}"]
    discrete = kind in ("classes", "reclamation", "patches")
    if discrete and breaks is not None:
        labels = labels if len(labels) == len(breaks) + 1 else cls_labels_from_breaks(breaks)
    nodata = profiles[0].get("nodata")

    # 四个模板尺寸（英寸）
    long_mm, short_mm = _PAPER_MM.get(paper.upper(), _PAPER_MM["A4"])
    w_mm, h_mm = (long_mm, short_mm) if orientation == "landscape" else (short_mm, long_mm)
    fig_w, fig_h = w_mm / 25.4, h_mm / 25.4

    fig = plt.figure(figsize=(fig_w, fig_h))
    n_panels = 2 if kind in ("compare", "difference") else 1
    # 面板区 + 右侧图例 + 底部元信息条
    panel_left, panel_right = 0.06, 0.76
    panel_bottom, panel_top = 0.20, 0.92
    gap = 0.02
    if n_panels == 2:
        pw = (panel_right - panel_left - gap) / 2
        rects = [(panel_left, panel_bottom, pw, panel_top - panel_bottom),
                 (panel_left + pw + gap, panel_bottom, pw, panel_top - panel_bottom)]
    else:
        rects = [(panel_left, panel_bottom, panel_right - panel_left, panel_top - panel_bottom)]

    axes = []
    for i, rect in enumerate(rects):
        ax = fig.add_axes(rect)
        axes.append(ax)
        if kind == "difference":
            arr = np.subtract(loaded[0][0], loaded[1][0])
            ttl = f"差值（{meta.get('period','')} 目标-基准）"
        else:
            arr = loaded[i][0]
            ttl = (rasters[i].get("label") if isinstance(rasters[i], dict) else None) or (
                f"{md} · {meta.get('period','')}" if meta.get("period") else f"{md}")
        _draw_panel(ax, arr, profiles[min(i, len(profiles)-1)], ttl, vmin, vmax,
                    colors, nodata, discrete, fp, boundary=boundary if i == 0 else None)
        _north_arrow(ax, fp)
        lab, dlen = _scale_bar(extent, profiles[0])
        bx0 = extent[0] + (extent[1] - extent[0]) * 0.03
        by0 = extent[2] + (extent[3] - extent[2]) * 0.04
        ax.plot([bx0, bx0 + dlen], [by0, by0], color="#FFFFFF", lw=3, zorder=9)
        ax.plot([bx0, bx0], [by0 - dlen * 0.06, by0 + dlen * 0.06], color="#FFFFFF", lw=2, zorder=9)
        ax.plot([bx0 + dlen, bx0 + dlen], [by0 - dlen * 0.06, by0 + dlen * 0.06],
                color="#FFFFFF", lw=2, zorder=9)
        ax.text(bx0, by0 + dlen * 0.10, lab, color="#FFFFFF", fontsize=8, zorder=9)

    # 图例（右侧独立 axes，避免遮挡）
    _legend_axes(plt, fig, [0.79, 0.35, 0.19, 0.56], colors, labels, fp,
                 continuous=(not discrete), nodata_shown=True)

    # 图名（顶部）
    fig.text(0.06, 0.955, title, fontproperties=fp, fontsize=17, fontweight="bold", va="top")
    coord = f"CRS: {profiles[0].get('crs') or '未知'}"
    fig.text(0.94, 0.955, coord, fontproperties=fp, fontsize=9, ha="right", va="top")

    # 底部元信息条（数据源/日期/分辨率/制图时间/质量/批次/公式）
    res = meta.get("resolution_m")
    res_s = f"{res} m" if res not in (None, "") else "见数据源"
    info = (f"项目：{meta.get('project','-')}    期次：{meta.get('period','-')}    "
            f"区域：{meta.get('region','-')}    指标：{md}\n"
            f"数据源：{meta.get('data_source','-')}    获取日期：{meta.get('acquisition_date','-')}    "
            f"分辨率：{res_s}    坐标系：{profiles[0].get('crs') or meta.get('crs','-')}\n"
            f"公式/方法：{meta.get('formula','-')}    质量说明：{meta.get('quality_note','-')}\n"
            f"批次号：{meta.get('batch_id','-')}    运行编号：{meta.get('run_id','-')}    "
            f"版本：{meta.get('version','-')}    制图时间：{meta.get('map_time') or datetime.now().strftime('%Y-%m-%d %H:%M')}")
    fig.text(0.06, 0.03, info, fontproperties=fp, fontsize=8.5, va="bottom",
             bbox=dict(boxstyle="round,pad=0.4", facecolor="#F5F5F5", edgecolor="#BBBBBB"))

    base = out_path[:-4] if out_path.lower().endswith(".png") else out_path
    png_path, pdf_path = base + ".png", base + ".pdf"
    _ensure_dir(os.path.dirname(os.path.abspath(base)))
    try:
        fig.savefig(png_path, dpi=dpi, facecolor="white")
        fig.savefig(pdf_path, facecolor="white")
    finally:
        plt.close(fig)

    size_px = None
    if _has("PIL"):
        from PIL import Image

        with Image.open(png_path) as im:
            size_px = list(im.size)
    return {
        "png": png_path, "pdf": pdf_path, "paper": paper.upper(),
        "orientation": orientation, "size_px": size_px, "kind": kind,
        "warnings": warnings,
    }


def cls_labels_from_breaks(breaks: list) -> list[str]:
    if not breaks:
        return ["低", "高"]
    return ([f"<{breaks[0]:g}"] + [f"{breaks[i]:g}-{breaks[i+1]:g}" for i in range(len(breaks)-1)]
            + [f">{breaks[-1]:g}"])


def render_map_templates(out_dir: str, **kwargs) -> dict:
    """M10-01：一次性导出 A3/A4 × 横/纵 四种模板的 PNG + PDF（共 8 文件）。"""
    _ensure_dir(out_dir)
    base = kwargs.get("title", "专题图")
    safe = re.sub(r"[\\/:*?\"<>|]", "_", base)[:40]
    out = {}
    for paper in ("A4", "A3"):
        for orient in ("landscape", "portrait"):
            key = f"{paper}_{orient}"
            path = os.path.join(out_dir, f"{safe}_{key}")
            out[key] = render_thematic_map(path, title=base, paper=paper,
                                           orientation=orient, **{
                                               k: v for k, v in kwargs.items() if k != "title"})
    return out


# ---------------------------------------------------------------------------
# M10-03 GIS 成果导出
# ---------------------------------------------------------------------------


def export_geotiff(out_path: str, *, array, profile: dict, colormap: dict | None = None,
                   nodata=None, tags: dict | None = None) -> dict:
    """导出 GeoTIFF；colormap={类值:(r,g,b)} 时写入内嵌配色（uint8）。"""
    import rasterio

    _ensure_dir(os.path.dirname(os.path.abspath(out_path)))
    a = np.asarray(array)
    prof = dict(profile)
    if colormap is not None:
        a = np.where(np.isfinite(a), a, 255).astype(np.uint8)
        prof.update(driver="GTiff", count=1, dtype="uint8", nodata=255,
                    compress="deflate", tiled=False)
    else:
        prof.update(driver="GTiff", count=1, dtype=a.dtype, nodata=nodata, compress="deflate")
    with rasterio.open(out_path, "w", **prof) as dst:
        dst.write(a, 1)
        if colormap is not None:
            cm = {int(k): (int(v[0]), int(v[1]), int(v[2]), 255) for k, v in colormap.items()}
            dst.write_colormap(1, cm)
        if tags:
            dst.update_tags(**{str(k): str(v) for k, v in tags.items()})
    return {"path": out_path, "bytes": os.path.getsize(out_path)}


def shp_field_map(fields: list[str], max_len: int = 10) -> dict:
    """中文字段 -> SHP 短字段映射；ASCII 名优先，中文退化为 F0,F1...（确定性、无覆盖）。

    返回 {原名: 短名}；调用方把 gdf 列名改为短名写出，并把本映射存到 _fields.json。
    """
    used: set[str] = set()
    mapping: dict[str, str] = {}
    for i, f in enumerate(fields):
        s = str(f)
        ascii_name = re.sub(r"[^0-9A-Za-z_]", "_", s).strip("_")[:max_len]
        if not ascii_name or any("\u4e00" <= ch <= "\u9fff" for ch in s):
            cand = f"F{i}"
        else:
            cand = ascii_name or f"F{i}"
        base, k = cand, 1
        while cand.lower() in used:
            cand = f"{base[:max_len-len(str(k))]}{k}"
            k += 1
        used.add(cand.lower())
        mapping[s] = cand
    return mapping


def export_vector(out_path: str, *, gdf, short_fields: bool = True,
                  encoding: str = "utf-8", driver: str | None = None,
                  layer: str | None = None) -> dict:
    """导出 SHP/GPKG/GeoJSON（geopandas+pyogrio）。SHP 写中文->短字段映射 sidecar。"""
    ext = os.path.splitext(out_path)[1].lower()
    drv = driver or {".shp": "ESRI Shapefile", ".gpkg": "GPKG",
                     ".geojson": "GeoJSON"}.get(ext, "GPKG")
    _ensure_dir(os.path.dirname(os.path.abspath(out_path)))
    data = gdf.copy()
    sidecar = None
    if short_fields and drv == "ESRI Shapefile":
        fmap = shp_field_map([c for c in data.columns if c != data.geometry.name])
        rev = {old: new for old, new in fmap.items()}
        data = data.rename(columns=rev)
        sidecar = os.path.splitext(out_path)[0] + "_fields.json"
        with open(sidecar, "w", encoding="utf-8") as f:
            json.dump({"encoding": encoding, "field_map": fmap}, f, ensure_ascii=False, indent=2)
    kwargs = {"driver": drv, "encoding": encoding}
    if layer:
        kwargs["layer"] = layer
    data.to_file(out_path, **kwargs)
    return {"path": out_path, "driver": drv, "field_map_sidecar": sidecar,
            "bytes": os.path.getsize(out_path)}


_XLSX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    '</Types>'
)


def export_table(out_path: str, *, rows: list[dict], columns: list[str] | None = None,
                 sheet: str = "统计") -> dict:
    """导出 CSV 或 Excel(.xlsx)。.xlsx 用标准 OOXML 生成（openpyxl 缺失时的真实实现）。"""
    _ensure_dir(os.path.dirname(os.path.abspath(out_path)))
    ext = os.path.splitext(out_path)[1].lower()
    cols = columns or (list(rows[0].keys()) if rows else [])
    if ext == ".csv":
        import csv

        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in cols})
        return {"path": out_path, "format": "csv", "bytes": os.path.getsize(out_path)}
    if ext != ".xlsx":
        raise ValueError("export_table 仅支持 .csv / .xlsx")

    def col_letter(n):
        s = ""
        while n >= 0:
            s = chr(65 + n % 26) + s
            n = n // 26 - 1
        return s

    shared: list[str] = []
    sidx = {}

    def sid(v):
        s = str(v)
        if s not in sidx:
            sidx[s] = len(shared)
            shared.append(s)
        return sidx[s]

    row_xml = []
    for ri, r in enumerate([{c: c for c in cols}] + rows, start=1):
        cells = []
        for ci, c in enumerate(cols):
            v = r.get(c, "")
            ref = f"{col_letter(ci)}{ri}"
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="s"><v>{sid(v)}</v></c>')
        row_xml.append(f'<row r="{ri}">{"".join(cells)}</row>')
    sst = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
           f'count="{len(shared)}" uniqueCount="{len(shared)}">'
           + "".join(f'<si><t>{_xml_escape(s)}</t></si>' for s in shared) + '</sst>')
    sheet_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                 '<sheetData>' + "".join(row_xml) + '</sheetData></worksheet>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
          f'<sheets><sheet name="{_xml_escape(sheet[:31])}" sheetId="1" r:id="rId1"/></sheets></workbook>')
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
               '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
               '</Relationships>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _XLSX_CONTENT_TYPES)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return {"path": out_path, "format": "xlsx", "bytes": os.path.getsize(out_path)}


def export_gis_bundle(out_dir: str, *, rasters: list[str] | None = None,
                      vectors: list[str] | None = None, tables: list[str] | None = None,
                      styles: list[str] | None = None, bundle_name: str = "gis_bundle") -> dict:
    """M10-03：打包 GeoTIFF/SHP/GPKG/表格/样式，生成含相对路径与 sha256 的清单。"""
    _ensure_dir(out_dir)
    zip_path = os.path.join(out_dir, bundle_name + ".zip")
    members: list[tuple[str, str]] = []
    for group, paths in (("03遥感指数成果", rasters), ("07变化图斑", vectors),
                         ("09统计表格", tables), ("08专题地图", styles)):
        for p in paths or []:
            rel = os.path.join(group, os.path.basename(p))
            members.append((p, rel))
    manifest = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for src, rel in members:
            if not os.path.isfile(src):
                continue
            z.write(src, rel.replace("\\", "/"))
            with open(src, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            manifest.append({"path": rel.replace("\\", "/"),
                             "bytes": os.path.getsize(src), "sha256": digest})
        z.writestr("manifest.json", json.dumps(
            {"relative_paths": True, "files": manifest}, ensure_ascii=False, indent=2))
    return {"zip": zip_path, "files": len(manifest), "bytes": os.path.getsize(zip_path)}


# ---------------------------------------------------------------------------
# M10-04 监测报告（可编辑 Word + PDF）
# ---------------------------------------------------------------------------


def _improvement_or_neutral(report: dict) -> str:
    """复核意见：缺测期绝不自动写改善结论（M10-04 硬约束）。"""
    cross = report.get("cross_period_stats") or []
    missing = [p for p in cross if p.get("available") is False or
               (p.get("stats") or {}).get("valid_pct", 100) == 0]
    if missing:
        periods = "、".join(str(p.get("period", "?")) for p in missing)
        return (f"{periods} 数据缺测，未作改善或退化结论；仅对有效时段作客观统计描述。"
                "（本报告不替缺测期编写任何趋势性判断。）")
    return str(report.get("review_opinion") or "各期数据有效，结论以随附统计表与栅格统计为准。")


def _docx_document_xml(report: dict, figures: list[str]) -> tuple[str, dict]:
    """构建 Word document.xml，返回 (xml, {图片rid: 本地路径})。"""
    def para(text: str, style: str | None = None, bold=False, size=None):
        rpr = ""
        if bold or size:
            rpr = "<w:rPr>" + ("<w:b/>" if bold else "") + (
                f'<w:sz w:val="{size*2}"/>' if size else "") + "</w:rPr>"
        ppr = f'<w:pStyle w:val="{style}"/>' if style else ""
        esc = _xml_escape(str(text)).replace("\n", "</w:t></w:r><w:r><w:t xml:space=\"preserve\">")
        return (f'<w:p>{f"<w:pPr>{ppr}</w:pPr>" if ppr else ""}'
                f'<w:r>{rpr}<w:t xml:space="preserve">{esc}</w:t></w:r></w:p>')

    parts = [para(report.get("title", "遥感监测报告"), "Title", bold=True, size=18),
             para(f"项目：{report.get('project', {}).get('name','-')}    "
                  f"期次：{report.get('project', {}).get('period','-')}    "
                  f"批次号：{report.get('project', {}).get('batch_id','-')}")]
    for sec in REPORT_SECTIONS:
        parts.append(para(sec, "Heading1", bold=True, size=14))
        key_map = {
            "项目概况": "overview", "数据清单": "data_inventory", "处理方法": "methods",
            "数据质量": "quality", "各专题成果": "thematic_results",
            "分区与跨期统计": "zoning_stats", "复垦评价": "reclamation",
            "变化图斑": "patches", "局限与不确定性": "limitations",
            "复核意见": "_review", "附件索引": "attachment_index",
        }
        key = key_map[sec]
        val = report.get(key)
        if key == "_review":
            parts.append(para(_improvement_or_neutral(report)))
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    text = "；".join(f"{k}={v}" for k, v in item.items() if v not in (None, ""))
                else:
                    text = str(item)
                parts.append(para("• " + text))
        elif isinstance(val, dict):
            for k, v in val.items():
                parts.append(para(f"{k}：{v}"))
        elif val:
            parts.append(para(str(val)))
        else:
            parts.append(para("（本节数据随附件统计表提供）"))
    # 附图（base64 通过 a:blip r:embed 引用，写入 media）
    rels = {}
    for i, fig in enumerate(figures or []):
        if not os.path.isfile(fig):
            continue
        rid = f"rIdFig{i}"
        rels[rid] = fig
        parts.append(para(f"附图 {i+1}：{os.path.basename(fig)}"))
        parts.append(
            '<w:p><w:r><w:drawing><wp:inline '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            '<wp:extent cx="5486400" cy="3200400"/><wp:docPr id="%d" name="fig%d"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:nvPicPr><pic:cNvPr id="%d" name="fig%d"/><pic:cNvPicPr/></pic:nvPicPr>'
            '<pic:blipFill><a:blip r:embed="%s" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="5486400" cy="3200400"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
            % (i, i, i, i, rid))
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body>' + "".join(parts) + '<w:sectPr/></w:body></w:document>')
    return doc, rels


def summarize_reclamation(rec) -> dict:
    """把复垦评价结果压成报告可读摘要，保留参数快照版本、FVC 端元方法/实际端元与指标值。"""
    if rec is None:
        return {}
    if not isinstance(rec, dict):
        return rec
    if not rec:
        return {}
    if "indicators" not in rec and "params_snapshot" not in rec:
        return dict(rec)
    out = {}
    ps = rec.get("params_snapshot") if isinstance(rec.get("params_snapshot"), dict) else {}
    if ps:
        out["参数快照版本"] = ps.get("version")
        out["参数快照来源"] = ps.get("source")
        if ps.get("method_label"):
            out["FVC 端元方法"] = ps.get("method_label")
        if ps.get("method"):
            out["FVC 端元方式"] = ps.get("method")
        if ps.get("indices"):
            out["参数快照内容"] = json.dumps(ps.get("indices"), ensure_ascii=False, sort_keys=True)
        resolved = ps.get("resolved_endmembers") or {}
        if resolved:
            parts = []
            for k, v in resolved.items():
                if not isinstance(v, dict):
                    continue
                parts.append(f"{k}:{v.get('scene_id')} soil={v.get('soil')} "
                             f"veg={v.get('veg')} ({v.get('version')})")
            if parts:
                out["FVC 实际端元"] = "；".join(parts)
    zm = rec.get("zone_mapping") if isinstance(rec.get("zone_mapping"), dict) else {}
    if zm:
        if zm.get("mode"):
            out["范围模式"] = zm.get("mode")
        if zm.get("zone_id"):
            out["分区"] = zm.get("zone_id")
        if zm.get("mask_pixels") is not None:
            out["范围像元数"] = zm.get("mask_pixels")
        if zm.get("mask_area_m2") is not None:
            out["范围面积m2"] = zm.get("mask_area_m2")
        if zm.get("params_version"):
            out["范围映射参数版本"] = zm.get("params_version")
    inds = rec.get("indicators")
    if isinstance(inds, dict):
        for k, v in inds.items():
            if not isinstance(v, dict):
                continue
            label = v.get("label") or k
            if v.get("computed") and v.get("value") is not None:
                val = f"{v.get('value')}"
                if v.get("unit"):
                    val += f" {v.get('unit')}"
                val += f"（{v.get('quality_label') or '-'}）"
                out[label] = val
            else:
                out[label] = f"不可计算：{v.get('reason') or '条件不足'}"
    for k in ("params_version", "fvc_method", "scope_mode", "status", "disclaimer"):
        if k in rec and k not in out and not isinstance(rec[k], (dict, list)):
            out[k] = rec[k]
    return out


def normalize_report_for_write(report: dict) -> dict:
    """写报告前统一整理：参数快照进入处理方法并保留版本/端元方法；复垦结果转可读摘要。"""
    rep = dict(report or {})
    rec = rep.get("reclamation")
    snap = rep.get("params_snapshot")
    if not isinstance(snap, dict) and isinstance(rec, dict) \
            and isinstance(rec.get("params_snapshot"), dict):
        snap = rec.get("params_snapshot")
    if isinstance(snap, dict) and snap.get("version"):
        rep["params_snapshot"] = snap
        methods = list(rep.get("methods") or [])
        try:
            from .params_snapshot import snapshot_lines
            lines = snapshot_lines(snap)
        except Exception:
            lines = [f"参数快照版本：{snap.get('version')}"]
        for line in lines:
            if line not in methods:
                methods.append(line)
        rep["methods"] = methods
    if rec:
        rep["reclamation"] = summarize_reclamation(rec)
    return rep


def write_monitoring_report(docx_path: str, *, report: dict, figures: list[str] | None = None,
                            pdf_path: str | None = None) -> dict:
    """M10-04：生成可编辑 Word(.docx) + PDF。数字完全取 report 内的真实统计字典。

    report 关键键：title, project{...}, overview, data_inventory[], methods[],
    quality{}, thematic_results[], zoning_stats[], cross_period_stats[]（含 available/valid_pct）,
    reclamation{}, patches[], limitations[], review_opinion, attachment_index[]。
    """
    _ensure_dir(os.path.dirname(os.path.abspath(docx_path)))
    report = normalize_report_for_write(report)
    doc_xml, fig_rels = _docx_document_xml(report, figures or [])
    ctypes = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="xml" ContentType="application/xml"/>'
              '<Default Extension="png" ContentType="image/png"/>'
              '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
              '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                 '</Relationships>')
    doc_rel_items = []
    for rid, path in fig_rels.items():
        ext = os.path.splitext(path)[1].lstrip(".").lower() or "png"
        doc_rel_items.append(
            f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{rid}.{ext}"/>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(doc_rel_items) + '</Relationships>')
    with zipfile.ZipFile(docx_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ctypes)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("word/document.xml", doc_xml)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        for rid, path in fig_rels.items():
            ext = os.path.splitext(path)[1].lstrip(".").lower() or "png"
            with open(path, "rb") as f:
                z.writestr(f"word/media/{rid}.{ext}", f.read())
    result = {"docx": docx_path, "docx_bytes": os.path.getsize(docx_path)}

    if pdf_path:
        pdf_res = _report_pdf(pdf_path, report, figures or [])
        result["pdf"] = pdf_res["pdf"]
        result["pdf_bytes"] = pdf_res["pdf_bytes"]
    return result


def _report_pdf(pdf_path: str, report: dict, figures: list[str]) -> dict:
    plt, fp = _setup_matplotlib()
    _ensure_dir(os.path.dirname(os.path.abspath(pdf_path)))
    from matplotlib.backends.backend_pdf import PdfPages

    def text_page(lines: list[str], title: str):
        fig = plt.figure(figsize=(11.69, 8.27))  # A4 横向
        fig.text(0.06, 0.94, title, fontproperties=fp, fontsize=18, fontweight="bold", va="top")
        y = 0.88
        for ln in lines:
            if y < 0.08:
                break
            fig.text(0.06, y, ln, fontproperties=fp, fontsize=10, va="top", wrap=True)
            y -= 0.055
        return fig

    for fig in figures:
        if not os.path.isfile(fig):
            continue
    with PdfPages(pdf_path) as pp:
        p = report.get("project", {})
        cover = text_page([
            f"项目：{p.get('name','-')}", f"期次：{p.get('period','-')}",
            f"区域：{p.get('region','-')}", f"批次号：{p.get('batch_id','-')}",
            f"制图时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        ], report.get("title", "遥感监测报告"))
        pp.savefig(cover)
        plt.close(cover)
        lines = []
        for sec in REPORT_SECTIONS:
            lines.append(f"■ {sec}")
            key = {"项目概况": "overview", "数据清单": "data_inventory", "处理方法": "methods",
                   "数据质量": "quality", "各专题成果": "thematic_results",
                   "分区与跨期统计": "zoning_stats", "复垦评价": "reclamation",
                   "变化图斑": "patches", "局限与不确定性": "limitations",
                   "复核意见": "_review", "附件索引": "attachment_index"}[sec]
            val = _improvement_or_neutral(report) if key == "_review" else report.get(key)
            if isinstance(val, list):
                for it in val:
                    lines.append("  - " + ("；".join(f"{k}={v}" for k, v in it.items())
                                           if isinstance(it, dict) else str(it)))
            elif isinstance(val, dict):
                lines.append("  " + "；".join(f"{k}={v}" for k, v in val.items()))
            elif val:
                lines.append("  " + str(val))
        for i in range(0, len(lines), 12):
            pg = text_page(lines[i:i+12], "正文")
            pp.savefig(pg)
            plt.close(pg)
        for fig_path in figures:
            if not os.path.isfile(fig_path):
                continue
            from PIL import Image

            with Image.open(fig_path) as im:
                w, h = im.size
            aspect = h / max(w, 1)
            fw = 10.0
            fh = min(7.0, fw * aspect)
            fig = plt.figure(figsize=(fw, fh))
            ax = fig.add_axes([0, 0, 1, 1])
            ax.imshow(plt.imread(fig_path))
            ax.axis("off")
            pp.savefig(fig)
            plt.close(fig)
    return {"pdf": pdf_path, "pdf_bytes": os.path.getsize(pdf_path)}


# ---------------------------------------------------------------------------
# M10-05 归档
# ---------------------------------------------------------------------------

_CRED_HINT = re.compile(r"(password|passwd|token|secret|credential|账号|密码|密钥|api[_-]?key)", re.I)


def build_archive_name(meta: dict) -> str:
    """文件名含 项目/期次/区域/指标/公式/版本/运行编号 + 时间戳+uuid，避免同名矿山/同秒覆盖。"""
    def clean(s):
        return re.sub(r"[\\/:*?\"<>|\s]+", "_", str(s or "-"))[:24]

    parts = [clean(meta.get("project")), clean(meta.get("period")),
             clean(meta.get("region")), clean(meta.get("metric")),
             clean(meta.get("formula"))[:16], clean(meta.get("version")),
             clean(meta.get("run_id"))]
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    return "_".join(parts) + "_" + ts + "_" + uuid.uuid4().hex[:8]


def archive_batch(out_zip: str, *, items: list[dict], meta: dict | None = None,
                  base_dir: str | None = None, selective_ids: list[str] | None = None) -> dict:
    """M10-05：按 11 类目录归档、整批/选择性导出、清单相对路径、无凭据。

    items: [{"id", "category"(类别名或1-11), "src"(路径), "subdir"(可选)}]。
    selective_ids 给定时仅导出这些 id。清单 manifest.json 用相对路径 + sha256。
    """
    _ensure_dir(os.path.dirname(os.path.abspath(out_zip)))
    meta = dict(meta or {})
    chosen = [it for it in items if not selective_ids or it.get("id") in selective_ids]
    manifest = []
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for it in chosen:
            src = it.get("src")
            content = it.get("content")
            if content is None and (not src or not os.path.isfile(src)):
                continue
            cat = it.get("category")
            if isinstance(cat, int) or (isinstance(cat, str) and cat.isdigit()):
                idx = int(cat)
                cat = ARCHIVE_CATEGORIES[idx - 1] if 1 <= idx <= 11 else "11数据质量及处理记录"
            cat = cat if cat in ARCHIVE_CATEGORIES else "11数据质量及处理记录"
            sub = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_\-.]", "_", str(it.get("subdir") or ""))
            if content is not None:
                filename = os.path.basename(str(it.get("filename") or it.get("name") or "data.json"))
                rel = "/".join([cat] + ([sub] if sub else []) + [filename])
                data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
                z.writestr(rel, data)
                manifest.append({"id": it.get("id"), "path": rel, "bytes": len(data),
                                 "sha256": hashlib.sha256(data).hexdigest()})
                continue
            rel = "/".join([cat] + ([sub] if sub else []) + [os.path.basename(src)])
            z.write(src, rel)
            with open(src, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            manifest.append({"id": it.get("id"), "path": rel, "bytes": os.path.getsize(src),
                             "sha256": digest})
        safe_meta = {k: v for k, v in meta.items() if not _CRED_HINT.search(str(k))}
        z.writestr("manifest.json", json.dumps({
            "relative_paths": True, "categories": ARCHIVE_CATEGORIES,
            "meta": safe_meta, "files": manifest,
        }, ensure_ascii=False, indent=2))
    return {"zip": out_zip, "files": len(manifest), "bytes": os.path.getsize(out_zip),
            "name": build_archive_name(meta)}


def verify_archive(archive_zip: str) -> dict:
    """完整性验证：逐文件比对 sha256、拒绝绝对路径/../穿越、检查清单。"""
    problems = []
    checked = 0
    with zipfile.ZipFile(archive_zip, "r") as z:
        names = z.namelist()
        if "manifest.json" not in names:
            return {"ok": False, "checked": 0, "problems": ["缺少 manifest.json"]}
        manifest = json.loads(z.read("manifest.json").decode("utf-8"))
        for entry in manifest.get("files", []):
            rel = entry["path"]
            if rel.startswith("/") or ".." in rel.split("/"):
                problems.append(f"非法路径: {rel}")
                continue
            if rel not in names:
                problems.append(f"缺失: {rel}")
                continue
            digest = hashlib.sha256(z.read(rel)).hexdigest()
            checked += 1
            if digest != entry.get("sha256"):
                problems.append(f"校验不符: {rel}")
    return {"ok": not problems, "checked": checked, "problems": problems}


def list_archives(root: str) -> list[dict]:
    """历史下载：扫描归档目录内所有 zip 的清单，返回可下载记录。"""
    out = []
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        if not name.lower().endswith(".zip"):
            continue
        path = os.path.join(root, name)
        try:
            with zipfile.ZipFile(path, "r") as z:
                mf = json.loads(z.read("manifest.json").decode("utf-8")) if "manifest.json" in z.namelist() else {}
            out.append({"path": path, "name": name, "bytes": os.path.getsize(path),
                        "files": len(mf.get("files", [])), "meta": mf.get("meta", {})})
        except Exception:
            out.append({"path": path, "name": name, "bytes": os.path.getsize(path), "error": "无法读取清单"})
    return out
