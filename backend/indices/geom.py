"""AOI 边界解析与按多边形精确裁剪

支持 KML / KMZ / GeoJSON（SHP 由前端用 shpjs 转成 GeoJSON 后上传）。
裁剪判定按多边形逐像元进行（rasterio.features 栅格化），不是按外包矩形，
因此输出影像中边界以外的像元一律置为 NoData。
"""
import json
import math
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import numpy as np
import rasterio.features
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.warp import reproject as _reproject
from rasterio.warp import transform_geom
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping, shape

from .utils import align_to_grid

try:                                    # shapely >= 2.0
    from shapely import make_valid, union_all
except ImportError:                     # pragma: no cover
    from shapely.validation import make_valid
    from shapely.ops import unary_union as union_all

MAX_VERTICES = 200000     # 防御性上限：异常大文件直接拒绝

_GEOM_TYPES = {"Point", "MultiPoint", "LineString", "MultiLineString",
               "Polygon", "MultiPolygon", "GeometryCollection"}


# ---------------- 基础工具 ----------------
def _tag(el) -> str:
    """去掉命名空间后的标签名（KML 默认带 xmlns）"""
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def _text(el) -> str:
    return (el.text or "").strip()


def _kml_coords(text: str) -> list:
    """KML <coordinates> 文本 -> [(lon, lat), ...]（丢掉高程）"""
    pts = []
    for token in (text or "").split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        try:
            lon, lat = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if not (math.isfinite(lon) and math.isfinite(lat)):
            continue
        if abs(lon) > 180 or abs(lat) > 90:
            continue
        pts.append((lon, lat))
    return pts


def _kml_ring(container) -> list:
    """取 outerBoundaryIs / innerBoundaryIs 里的坐标"""
    for el in container.iter():
        if _tag(el) == "coordinates":
            return _kml_coords(_text(el))
    return []


def _polygon_from_rings(rings: list) -> list:
    """[(role, points), ...] -> shapely Polygon 列表"""
    out = []
    shell, holes = None, []
    for role, pts in rings:
        if len(pts) < 3:
            continue
        if role == "outerBoundaryIs":
            if shell:
                out.append(Polygon(shell, holes) if holes else Polygon(shell))
                holes = []
            shell = pts
        elif shell:
            holes.append(pts)
    if shell:
        out.append(Polygon(shell, holes) if holes else Polygon(shell))
    return out


def _parse_kml(text: str) -> list:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"KML 解析失败（XML 格式错误）：{e}")
    geoms = []
    for el in root.iter():
        if _tag(el) != "Polygon":
            continue
        rings = []
        for child in el:
            role = _tag(child)
            if role in ("outerBoundaryIs", "innerBoundaryIs"):
                rings.append((role, _kml_ring(child)))
        if not rings:          # 兼容非标准结构：直接抓 coordinates
            pts = _kml_ring(el)
            if len(pts) >= 3:
                rings = [("outerBoundaryIs", pts)]
        geoms += _polygon_from_rings(rings)
    return geoms


def _geojson_geoms(obj) -> list:
    if not isinstance(obj, dict):
        raise ValueError("GeoJSON 结构不合法")
    t = obj.get("type")
    items = []
    if t == "FeatureCollection":
        items = [f.get("geometry") for f in obj.get("features") or []
                 if isinstance(f, dict)]
    elif t == "Feature":
        items = [obj.get("geometry")]
    elif t in _GEOM_TYPES:
        items = [obj]
    else:
        raise ValueError("GeoJSON 需为 FeatureCollection / Feature / Geometry")
    out = []
    for g in items:
        if not isinstance(g, dict):
            continue
        try:
            out.append(shape(g))
        except Exception:
            continue
    return out


def _polygonal(geom) -> list:
    """把任意几何拆成有效多边形（自动修复自相交、丢弃线/点）"""
    if geom is None or geom.is_empty:
        return []
    if not geom.is_valid:
        try:
            geom = make_valid(geom)
        except Exception:
            geom = geom.buffer(0)
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        out = []
        for g in geom.geoms:
            out += _polygonal(g)
        return out
    return []


# ---------------- 解析入口 ----------------
def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "ignore")


def parse_aoi(data: bytes, filename: str = "aoi") -> dict:
    """解析边界文件，返回 {"geojson", "bbox", "area_km2", "vertices"}"""
    name = filename or "aoi"
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if not data:
        raise ValueError("文件为空")

    if ext == "kmz":
        try:
            with zipfile.ZipFile(_BytesReader(data)) as z:
                kml = [n for n in z.namelist() if n.lower().endswith(".kml")]
                if not kml:
                    raise ValueError("KMZ 中没有 .kml 文件")
                data = z.read(kml[0])
        except zipfile.BadZipFile:
            raise ValueError("KMZ 文件损坏或不是有效的压缩包")
        geoms = _parse_kml(_decode(data))
    elif ext == "kml" or data[:400].lstrip().startswith(b"<?xml"):
        geoms = _parse_kml(_decode(data))
    elif ext in ("geojson", "json") or data.lstrip()[:1] in (b"{", b"["):
        try:
            obj = json.loads(_decode(data))
        except json.JSONDecodeError as e:
            raise ValueError(f"GeoJSON 解析失败：{e}")
        geoms = _geojson_geoms(obj)
    elif ext in ("shp", "dbf", "zip"):
        raise ValueError("SHP 请通过界面上传（浏览器会自动转换为 GeoJSON）；"
                         "接口仅接受 KML / KMZ / GeoJSON")
    else:
        raise ValueError(f"不支持的边界文件类型：.{ext}（支持 KML / KMZ / GeoJSON）")

    polys = []
    for g in geoms:
        polys += _polygonal(g)
    if not polys:
        raise ValueError("文件中没有有效多边形（请确认是面要素，而不是线或点）")

    merged = union_all(polys)
    polys = _polygonal(merged) or polys
    verts = sum(len(p.exterior.coords) + sum(len(r.coords) for r in p.interiors)
                for p in polys)
    if verts > MAX_VERTICES:
        raise ValueError(f"边界顶点过多（{verts}），请先简化后重新上传")

    # CRS 校验：面积用球面公式计算，要求输入必须为 WGS84 经纬度。
    # 米制投影坐标（CGCS2000/UTM 等）会被当成经纬度算出荒谬面积并使裁剪错位，
    # 口径与 spatial_match._lonlat_ok 保持一致（含 0.5° 容差）。
    bbox = _bbox(polys)
    xmin, ymin, xmax, ymax = bbox
    if not (-180.5 <= xmin <= xmax <= 180.5 and -90.5 <= ymin <= ymax <= 90.5):
        raise ValueError(
            "边界坐标需为 WGS84 经纬度（经度 -180~180、纬度 -90~90），"
            "米制投影坐标请先转换后再上传")

    gj = _to_geojson(polys)
    return {"geojson": gj, "bbox": bbox,
            "area_km2": round(_area_km2(polys), 3),
            "vertices": int(verts),
            "parts": len(polys)}


def _to_geojson(polys: list) -> dict:
    if len(polys) == 1:
        geom = polys[0]
    else:
        geom = MultiPolygon(polys)
    d = mapping(geom)
    return {"type": d["type"],
            "coordinates": _round_coords(d["coordinates"], 9)}


def _round_coords(c, nd):
    if isinstance(c[0], (int, float)):
        return [round(float(c[0]), nd), round(float(c[1]), nd)]
    return [_round_coords(x, nd) for x in c]


def _bbox(polys: list) -> list:
    xs = [c[0] for p in polys for c in p.exterior.coords]
    ys = [c[1] for p in polys for c in p.exterior.coords]
    return [round(min(xs), 8), round(min(ys), 8),
            round(max(xs), 8), round(max(ys), 8)]


def _ring_area_km2(coords: list) -> float:
    """球面多边形面积（Chamberlain & Duquette），单位 km²"""
    R = 6371.0088
    if len(coords) < 3:
        return 0.0
    if coords[0] != coords[-1]:
        coords = list(coords) + [coords[0]]
    total = 0.0
    for (lon1, lat1), (lon2, lat2) in zip(coords, coords[1:]):
        total += math.radians(lon2 - lon1) * (
            2 + math.sin(math.radians(lat1)) + math.sin(math.radians(lat2)))
    return abs(total * R * R / 2.0)


def _area_km2(polys: list) -> float:
    total = 0.0
    for p in polys:
        total += _ring_area_km2(list(p.exterior.coords))
        for r in p.interiors:
            total -= _ring_area_km2(list(r.coords))
    return max(total, 0.0)


def polygon_area_km2(geojson: dict) -> float:
    """任意 GeoJSON 多边形的球面面积（km²），与 parse_aoi 同一算法（含孔洞扣减）。

    RS-09：近似重跑用外包矩形时，必须用**与首次裁剪相同的算法**重算矩形面积，
    不能沿用原多边形面积；本函数即该唯一口径，供 `_rect_clip` 与校验复用。
    """
    polys = _polygonal(shape(geojson))
    if not polys:
        raise ValueError("边界几何为空")
    return round(_area_km2(polys), 3)


def bbox_of(geojson: dict) -> list:
    """从 GeoJSON 几何求经纬度外包框"""
    geoms = _polygonal(shape(geojson))
    if not geoms:
        raise ValueError("边界几何为空")
    return _bbox(geoms)


def preview_geojson(geojson: dict, max_points: int = 3000) -> dict:
    """给前端地图预览用的简化几何（不参与计算）"""
    geoms = _polygonal(shape(geojson))
    if not geoms:
        return geojson
    b = _bbox(geoms)
    tol = max(b[2] - b[0], b[3] - b[1]) / 1200.0
    simplified = [g.simplify(tol, preserve_topology=True) for g in geoms]
    simplified = [g for g in simplified if not g.is_empty] or geoms
    if sum(len(g.exterior.coords) for g in simplified) > max_points:
        return _to_geojson(geoms[:1])
    return _to_geojson(simplified)


# ---------------- 栅格化掩膜 ----------------
def mask_for_grid(geojson: dict, transform, shape_hw, crs=None,
                  all_touched: bool = False) -> np.ndarray:
    """把经纬度多边形栅格化到目标网格，返回 bool 数组（True=边界内）

    all_touched=False 按像元中心判定，面积统计更接近几何面积。
    """
    geom = geojson
    if crs is not None:
        epsg = None
        try:
            epsg = crs.to_epsg()
        except Exception:
            epsg = None
        if epsg != 4326:
            try:
                geom = transform_geom("EPSG:4326", crs, geojson, precision=-1)
            except Exception as e:
                raise ValueError(f"边界投影转换失败：{e}")
    geoms = _polygonal(shape(geom)) if isinstance(geom, dict) else []
    if not geoms:
        raise ValueError("边界与影像坐标系不兼容")
    shapes = [mapping(g) for g in geoms]
    inside = rasterio.features.geometry_mask(
        shapes, out_shape=(int(shape_hw[0]), int(shape_hw[1])),
        transform=transform, invert=True, all_touched=all_touched)
    if not inside.any():
        raise ValueError("边界与影像范围没有交集")
    return inside


class _BytesReader:
    """给 zipfile 用的内存文件对象（避免落盘临时文件）"""

    def __init__(self, data: bytes):
        import io
        self._io = io.BytesIO(data)

    def __getattr__(self, item):
        return getattr(self._io, item)


# =====================================================================
# V1.4 / M05-01 项目标准网格；M05-02 重采样策略
# =====================================================================
class GridAlignmentError(ValueError):
    """网格无法无歧义配准时抛出（半像元偏移 / CRS 缺失 / 范围无交集）"""


def _crs_key(crs) -> str | None:
    """CRS 的可比较标识（避免 rasterio CRS 对象跨版本比较行为差异）"""
    if crs is None:
        return None
    try:
        return str(crs.to_string()).strip().upper()
    except Exception:
        return str(crs).strip().upper() or None


@dataclass(frozen=True)
class ResampleRecord:
    """一次重采样的口径记录：原始/输出分辨率、方法、实际缩放。

    M05-02 验收要点：放大网格不得标为「增加真实分辨能力」，因此
    effective_resolution 取 max(原始, 输出)，并在 note 明示。
    """

    src_resolution: tuple
    dst_resolution: tuple
    method: str
    kind: str = "continuous"
    note: str = ""

    @property
    def scale(self) -> tuple:
        """(源像元边长 / 目标像元边长)：>1 降采样，<1 放大，=1 不变"""
        return (round(float(self.src_resolution[0]) / float(self.dst_resolution[0]), 6),
                round(float(self.src_resolution[1]) / float(self.dst_resolution[1]), 6))

    @property
    def effective_resolution(self) -> tuple:
        """重采样后仍具备的真实分辨能力（放大不会凭空增加细节）"""
        return (max(float(self.src_resolution[0]), float(self.dst_resolution[0])),
                max(float(self.src_resolution[1]), float(self.dst_resolution[1])))

    def to_dict(self) -> dict:
        return {
            "src_resolution_m": [float(v) for v in self.src_resolution],
            "dst_resolution_m": [float(v) for v in self.dst_resolution],
            "method": self.method, "kind": self.kind,
            "scale": list(self.scale),
            "effective_resolution_m": [float(v) for v in self.effective_resolution],
            "note": self.note,
        }


@dataclass(frozen=True)
class StandardGrid:
    """项目标准网格：CRS + 像元原点 + 分辨率 + 仿射变换 + 行列数 + 有效范围。

    所有逐像元差值/拼接/分区/生态/排土场分析共用本对象与 align_to_standard，
    避免各模块各写一套下标对齐导致半像元错位。
    """

    transform: Affine
    width: int
    height: int
    crs: object = None
    nodata: float = float("nan")
    name: str = "project-standard"

    @classmethod
    def from_profile(cls, profile: dict, name: str = "project-standard") -> "StandardGrid":
        tr = profile.get("transform")
        if tr is None:
            raise GridAlignmentError("网格缺少 transform，无法建立标准网格")
        return cls(transform=tr, width=int(profile["width"]),
                   height=int(profile["height"]), crs=profile.get("crs"),
                   nodata=profile.get("nodata", float("nan")), name=name)

    @classmethod
    def from_bounds(cls, bounds, resolution, crs=None,
                    name: str = "project-standard") -> "StandardGrid":
        """由外包框 (xmin, ymin, xmax, ymax) 与分辨率建网格（左上角对齐）"""
        xmin, ymin, xmax, ymax = [float(v) for v in bounds]
        rx, ry = abs(float(resolution[0])), abs(float(resolution[1]))
        if rx <= 0 or ry <= 0 or xmax <= xmin or ymax <= ymin:
            raise GridAlignmentError("边界或分辨率非法，无法建立标准网格")
        tr = Affine(rx, 0, xmin, 0, -ry, ymax)
        w = max(1, int(math.ceil((xmax - xmin) / rx - 1e-9)))
        h = max(1, int(math.ceil((ymax - ymin) / ry - 1e-9)))
        return cls(transform=tr, width=w, height=h, crs=crs, name=name)

    @property
    def shape(self) -> tuple:
        return (self.height, self.width)

    @property
    def origin(self) -> tuple:
        """左上角像元外角坐标 (x, y)"""
        return (float(self.transform.c), float(self.transform.f))

    @property
    def resolution(self) -> tuple:
        """像元边长绝对值 (x, y)，单位随 CRS（投影坐标通常为米）"""
        return (abs(float(self.transform.a)), abs(float(self.transform.e)))

    @property
    def bounds(self) -> tuple:
        x, y = self.origin
        rx, ry = self.resolution
        return (x, y - self.height * ry, x + self.width * rx, y)

    def pixel_center(self, row: int, col: int) -> tuple:
        tr = self.transform
        return (tr.c + (float(col) + 0.5) * tr.a + (float(row) + 0.5) * tr.b,
                tr.f + (float(col) + 0.5) * tr.d + (float(row) + 0.5) * tr.e)

    def rowcol(self, x: float, y: float) -> tuple:
        """地理坐标 → 行、列（向下取整；越界返回负值由调用方判定）"""
        inv = ~self.transform
        c, r = inv @ (float(x), float(y))
        return (int(math.floor(r)), int(math.floor(c)))

    def same_as(self, other: "StandardGrid", tol: float = 1e-6) -> bool:
        if self.shape != other.shape:
            return False
        if _crs_key(self.crs) != _crs_key(other.crs):
            return False
        a, b = tuple(self.transform)[:6], tuple(other.transform)[:6]
        return bool(np.allclose(np.asarray(a, float), np.asarray(b, float),
                                atol=tol, rtol=0.0))

    def to_dict(self) -> dict:
        return {
            "name": self.name, "crs": _crs_key(self.crs),
            "origin": list(self.origin), "resolution": list(self.resolution),
            "transform": list(tuple(self.transform)[:6]),
            "rows": self.height, "cols": self.width,
            "shape": list(self.shape), "bounds": list(self.bounds),
            "nodata": (None if self.nodata is None or
                       (isinstance(self.nodata, float) and np.isnan(self.nodata))
                       else float(self.nodata)),
        }


def resampling_for(kind: str, src_resolution, dst_resolution) -> ResampleRecord:
    """按物理意义选重采样方法并生成口径记录（M05-02）。

    连续反射率：降采样 average（面积加权）、放大 bilinear；
    分类/质量标记：一律 nearest（保守聚合，不插值出新类别）。
    """
    sx, sy = float(src_resolution[0]), float(src_resolution[1])
    dx, dy = float(dst_resolution[0]), float(dst_resolution[1])
    if sx <= 0 or sy <= 0 or dx <= 0 or dy <= 0:
        raise GridAlignmentError("分辨率必须为正数")
    categorical = str(kind).lower() in ("categorical", "class", "classification",
                                         "mask", "quality", "flag", "nearest")
    # 源像元比目标像元小 → 合并到粗网格 = 降采样（average）；反之放大（bilinear）
    down = sx < dx - 1e-9 or sy < dy - 1e-9
    up = sx > dx + 1e-9 or sy > dy + 1e-9
    if categorical:
        method = "nearest"
        note = "分类/质量标记用最近邻保守聚合，不产生中间类别"
    elif down:
        method = "average"
        note = "连续反射率降采样用面积平均（average），避免混叠"
    elif up:
        method = "bilinear"
        note = ("放大网格仅做双线性内插，输出分辨率是显示网格，"
                "不增加真实分辨能力")
    else:
        method = "none"
        note = "分辨率一致，无需重采样"
    return ResampleRecord((sx, sy), (dx, dy), method,
                          "categorical" if categorical else "continuous", note)


def check_alignment(src_grid: StandardGrid, dst_grid: StandardGrid,
                    allow_half_pixel: bool = False) -> dict:
    """判定两网格的配准方式；返回 status=OK/BLOCK + action + 原因。

    · 同网格 → identity（零拷贝）
    · 整像元平移 → reindex（最近邻索引重排，不变区严格不变）
    · 半像元偏移 → 默认 BLOCK；显式 allow_half_pixel 才按连续/分类重采样
    · 分辨率不同 → resample（按 resampling_for 选方法）
    · CRS 不同且两者已知 → reproject；CRS 缺失 → BLOCK
    """
    if src_grid.same_as(dst_grid):
        return {"status": "OK", "action": "identity", "reason": "网格完全一致"}
    ks, kd = _crs_key(src_grid.crs), _crs_key(dst_grid.crs)
    if ks != kd:
        if ks is None or kd is None:
            return {"status": "BLOCK", "action": "blocked",
                    "reason": f"CRS 不一致或缺失（源 {ks} / 目标 {kd}），无法保证地理配准"}
        return {"status": "OK", "action": "reproject",
                "reason": f"CRS 不同（{ks} → {kd}），需按地理坐标重投影"}
    rs, rd = src_grid.resolution, dst_grid.resolution
    if abs(rs[0] - rd[0]) > 1e-6 or abs(rs[1] - rd[1]) > 1e-6:
        rec = resampling_for("continuous", rs, rd)
        return {"status": "OK", "action": "resample", "reason": "分辨率不同，按物理意义重采样",
                "resample": rec}
    # 同 CRS 同分辨率：检查原点偏移是否为整像元
    a = src_grid.transform
    dx = (float(dst_grid.transform.c) - float(a.c)) / float(a.a)
    dy = (float(dst_grid.transform.f) - float(a.f)) / float(a.e)
    offx, offy = abs(dx - round(dx)), abs(dy - round(dy))
    if max(offx, offy) > 0.25:
        if not allow_half_pixel:
            return {"status": "BLOCK", "action": "blocked",
                    "reason": (f"检测到半像元偏移（列 {dx:.3f}、行 {dy:.3f}）；"
                               "无法无歧义配准，请显式重采样或统一产品网格")}
        return {"status": "OK", "action": "resample",
                "reason": "半像元偏移，按显式授权重采样（不变区可能被平滑）",
                "resample": resampling_for("continuous", rs, rd)}
    return {"status": "OK", "action": "reindex",
            "reason": f"整像元平移（列 {round(dx)}、行 {round(dy)}），按地理坐标重排"}


def resample_to_grid(arr: np.ndarray, src_grid: StandardGrid,
                     dst_grid: StandardGrid, kind: str = "continuous",
                     fill=None) -> tuple:
    """按目标网格重采样，返回 (数组, ResampleRecord)。

    连续波段降采样走 rasterio average，放大走双线性；分类/掩膜一律最近邻。
    CRS 不同时用 rasterio reproject 做真正的地理重投影。
    """
    rec = resampling_for(kind, src_grid.resolution, dst_grid.resolution)
    out_shape = dst_grid.shape
    if rec.method == "none" and src_grid.same_as(dst_grid):
        return arr, rec
    if fill is None:
        fill = False if arr.dtype == bool else np.nan
    rs = getattr(Resampling, rec.method, Resampling.nearest)
    is_bool = arr.dtype == bool
    src = np.asarray(arr, dtype=np.uint8) if is_bool else np.asarray(arr)
    dst_dtype = np.uint8 if is_bool else (np.float32 if arr.dtype.kind == "f"
                                          else arr.dtype)
    out = np.full(out_shape, int(fill) if is_bool else fill, dtype=dst_dtype)
    ks, kd = _crs_key(src_grid.crs), _crs_key(dst_grid.crs)
    if ks is None or kd is None or ks == kd:
        if rec.method in ("nearest", "none"):
            out = align_to_grid(arr, src_grid.transform, dst_grid.transform,
                                out_shape, fill=fill, resampling="nearest")
        else:
            _reproject(src, out, src_transform=src_grid.transform,
                       src_crs=src_grid.crs or dst_grid.crs or
                       rasterio.crs.CRS.from_epsg(3857),
                       dst_transform=dst_grid.transform,
                       dst_crs=dst_grid.crs or src_grid.crs or
                       rasterio.crs.CRS.from_epsg(3857),
                       resampling=rs, src_nodata=fill, dst_nodata=fill,
                       init_dest_nodata=True)
    else:
        _reproject(src, out, src_transform=src_grid.transform, src_crs=src_grid.crs,
                   dst_transform=dst_grid.transform, dst_crs=dst_grid.crs,
                   resampling=rs, src_nodata=fill, dst_nodata=fill,
                   init_dest_nodata=True)
    return (out.astype(bool) if is_bool else out), rec


def align_to_standard(arr: np.ndarray, src_grid: StandardGrid,
                      dst_grid: StandardGrid, kind: str = "continuous",
                      allow_half_pixel: bool = False, strict: bool = True,
                      fill=None) -> tuple:
    """统一配准入口：返回 (数组或 None, AlignmentRecord)。

    strict=True 且 status=BLOCK 时抛 GridAlignmentError；strict=False 时
    返回 (None, record)，由调用方写入质量报告（M05-07）。
    """
    chk = check_alignment(src_grid, dst_grid, allow_half_pixel=allow_half_pixel)
    rec = chk.get("resample")
    action = chk["action"]
    if chk["status"] == "BLOCK":
        if strict:
            raise GridAlignmentError(chk["reason"])
        return None, chk
    if action == "identity":
        return arr, {**chk, "resample": None}
    if action == "reindex":
        # 整像元平移用最近邻重排：不变区数值严格不变，不引入内插假变化
        out = align_to_grid(arr, src_grid.transform, dst_grid.transform,
                            dst_grid.shape,
                            fill=(False if arr.dtype == bool else np.nan)
                            if fill is None else fill,
                            resampling="nearest")
        return out, {**chk, "resample": None}
    out, rec = resample_to_grid(arr, src_grid, dst_grid, kind=kind, fill=fill)
    return out, {**chk, "resample": rec.to_dict()}


def grid_snapshot(grid: StandardGrid) -> dict:
    """写进结果/参数快照的标准网格描述（供差值、报告复用）"""
    return grid.to_dict()
