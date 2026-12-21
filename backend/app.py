import copy
import json as _json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date as _date
from logging.handlers import RotatingFileHandler
from typing import Literal

import numpy as np
import rasterio
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .config import (AOI_TTL, DATA_DIR, DOWNLOAD_DIR, FORMATS, FRONTEND_DIR,
                     RESULTS_DIR, UPLOAD_DIR, aoi_cache_info, credential_states,
                     drop_aoi, get_default_format, get_download_root,
                     get_results_root, get_scene, load_aoi, load_credentials,
                     load_scenes, normalize_dir, remove_scene, save_aoi,
                     save_credentials, set_default_format, set_download_root,
                     set_results_root)
from .downloader import jobs, landsat, sentinel
from .downloader.archive import extract_archive
from .indexer import register_scene
from .indices import geom as aoi_geom
from .indices import registry
from .indices import normalize as norm_mod
from .indices.pipeline import (compute_array, diff_pair, preprocess_image_path,
                              preprocess_preview, preprocess_report,
                              results_dir, run_indices)
from .indices.utils import (DIVERGE_RAMP, colorize, downsample_rgb, pixel_area_km2,
                            result_url, results_base, save_png, save_result)
from . import history as hist
from . import migrate as migrate_mod
from . import preflight
from . import dashboard_stats
from . import coverage as coverage_mod
from . import spatial_match as spatial_match_mod
from . import mining
from . import eco
from . import buildings
from . import importer
from . import scheduler as sched
from .tasks import (create_task, get_task, list_tasks, recover_tasks,
                    register_task_factory, request_cancel, retry_task,
                    set_finish_hook, shutdown as shutdown_tasks)

# ---------------- 日志：统一配置 + 敏感信息脱敏 + 轮转（写在 data/ 外的 logs/） ----------------
LOG_DIR = os.path.join(os.path.dirname(DATA_DIR), "logs")
os.makedirs(LOG_DIR, exist_ok=True)


class _RedactFilter(logging.Filter):
    """屏蔽日志中的 token / password / Authorization 等敏感值"""

    _PAT = re.compile(
        r"(?i)\b(token|password|passwd|authorization|secret|api[_-]?key)\b"
        r"(\s*[:=]\s*|\s+)([^\s,;]+)")

    @classmethod
    def _scrub(cls, value):
        if not isinstance(value, str):
            return value
        return cls._PAT.sub(lambda m: f"{m.group(1)}{m.group(2)}***", value)

    def filter(self, record):
        try:
            record.msg = self._scrub(str(record.msg))
            if record.args:
                record.args = tuple(self._scrub(v) for v in record.args) \
                    if isinstance(record.args, tuple) else self._scrub(record.args)
        except Exception:
            pass
        return True


logger = logging.getLogger("rs-system")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    _fh = RotatingFileHandler(os.path.join(LOG_DIR, "rs-system.log"),
                              maxBytes=10 * 1024 * 1024, backupCount=3,
                              encoding="utf-8")
    _fh.setFormatter(_fmt)
    _fh.addFilter(_RedactFilter())
    logger.addHandler(_fh)
    _sh = logging.StreamHandler()
    _sh.setFormatter(_fmt)
    _sh.addFilter(_RedactFilter())
    logger.addHandler(_sh)


# ---------------- 轻量本地认证（默认宽松，RS_AUTH=1 才强制） ----------------
_AUTH_ENABLED = os.environ.get("RS_AUTH", "").strip().lower() in (
    "1", "true", "yes", "on")
_TOKEN_PATH = os.path.join(DATA_DIR, ".local_token")
_LOCAL_TOKEN = ""


def _init_local_token() -> str:
    """生成/读取本地访问 token（权限 0o600），供严格模式校验"""
    global _LOCAL_TOKEN
    try:
        if os.path.exists(_TOKEN_PATH) and os.path.getsize(_TOKEN_PATH) > 0:
            with open(_TOKEN_PATH, "r", encoding="utf-8") as f:
                _LOCAL_TOKEN = f.read().strip()
        if not _LOCAL_TOKEN:
            _LOCAL_TOKEN = secrets.token_urlsafe(32)
            tmp = _TOKEN_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(_LOCAL_TOKEN)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, _TOKEN_PATH)
    except Exception as e:
        logger.warning("本地 token 初始化失败：%s", e)
    return _LOCAL_TOKEN


@asynccontextmanager
async def lifespan(app: FastAPI):
    """统一启动/关闭钩子（替代 deprecated 的 on_event）"""
    # RS-02：启动前依赖预检——必需依赖缺失时以中文原因中止启动，
    # 可选模型组件缺失只记日志，不让主应用以半残状态运行。
    dep = preflight.assert_ready()
    logger.info(preflight.format_report(dep))
    _init_local_token()
    recover_tasks()          # 重启恢复：未完成的任务标记 interrupted，不自动重跑
    sched.start()
    logger.info("RS-System 已启动（strict_auth=%s）", _AUTH_ENABLED)
    yield
    shutdown_tasks(wait=True)
    logger.info("RS-System 已关闭")


app = FastAPI(title="RS-System", version="1.1", lifespan=lifespan)

# 任务结束即写回历史记录（下载 / 指数处理）
set_finish_hook(hist.on_task_finish)


@app.middleware("http")
async def _local_auth(request: Request, call_next):
    """严格模式：/api/* 仅允许本机 Host + 有效 token；默认模式直接放行"""
    if _AUTH_ENABLED and request.url.path.startswith("/api/"):
        host = (request.url.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse(status_code=403, content={"detail": "仅允许本机访问"})
        supplied = request.headers.get("x-local-token") \
            or request.cookies.get("local_token")
        if not supplied or not secrets.compare_digest(str(supplied), _LOCAL_TOKEN):
            return JSONResponse(status_code=401,
                                content={"detail": "缺少或无效的 X-Local-Token"})
    return await call_next(request)


class SettingsIn(BaseModel):
    sentinel_username: str | None = None
    sentinel_password: str | None = None
    landsat_username: str | None = None
    landsat_token: str | None = None


@app.get("/api/settings")
def get_settings():
    """只回状态标志：密码/令牌不再以任何形式（含掩码）下发到前端"""
    c = load_credentials()
    st = credential_states()
    return {
        "sentinel_username": c.get("sentinel_username", ""),
        "landsat_username": c.get("landsat_username", ""),
        "sentinel_password": "", "landsat_token": "",
        "sentinel_password_set": st["sentinel_password_set"],
        "landsat_token_set": st["landsat_token_set"],
        "sentinel_username_env": st["sentinel_username_env"],
        "sentinel_password_env": st["sentinel_password_env"],
        "landsat_username_env": st["landsat_username_env"],
        "landsat_token_env": st["landsat_token_env"],
    }


@app.post("/api/settings")
def set_settings(s: SettingsIn):
    from .config import CRED_ENV
    creds = load_credentials()
    ignored = []
    for k, v in s.model_dump().items():
        if v is None or v == "":
            continue
        if (os.environ.get(CRED_ENV.get(k, "")) or "").strip():
            ignored.append(k)
            continue
        creds[k] = v
    save_credentials(creds)
    return {"ok": True, "ignored_env_fields": ignored}


# ---------------- 检索 ----------------
class SearchIn(BaseModel):
    source: Literal["sentinel", "landsat"]
    bbox: list[float] = Field(..., min_length=4, max_length=4)  # [minLon, minLat, maxLon, maxLat]
    start: str                       # YYYY-MM-DD
    end: str                         # YYYY-MM-DD
    max_cloud: float = Field(20.0, ge=0, le=100)
    min_coverage: float = Field(100.0, ge=0, le=100)  # 影像范围对边界的最低覆盖度 %，默认 100
    limit: int = Field(50, ge=1, le=100)
    level: str | None = Field(None, max_length=8)  # L1/L2（Landsat）、L1C/L2A（Sentinel）


@app.post("/api/search")
def api_search(q: SearchIn):
    if len(q.bbox) != 4:
        raise HTTPException(400, "bbox 需为 [minLon, minLat, maxLon, maxLat]")
    x1, y1, x2, y2 = q.bbox
    if not (-180 <= x1 < x2 <= 180 and -90 <= y1 < y2 <= 90):
        raise HTTPException(400, "坐标范围不合法")
    d1, d2 = _parse_day(q.start, "开始日期"), _parse_day(q.end, "结束日期")
    if d1 > d2:
        raise HTTPException(400, f"开始日期（{d1}）不能晚于结束日期（{d2}）")
    if (d2 - d1).days > 366 * 5:
        raise HTTPException(400, "时间跨度超过 5 年，请缩小范围后重试")
    q.start, q.end = d1.isoformat(), d2.isoformat()
    level = (q.level or "L2").upper()
    used_fallback = False       # 是否走了 Planetary Computer 备用通道
    try:
        if q.source == "sentinel":
            items = sentinel.search(q.bbox, q.start, q.end, q.max_cloud, q.limit,
                                    level=level)
        elif q.source == "landsat":
            # 主通道：USGS M2M；账号不可用（登录失败 / 未配置）时自动切 Planetary Computer
            try:
                client = landsat.M2MClient()
                client.login()
                try:
                    items = client.search(q.bbox, q.start, q.end, q.max_cloud,
                                          q.limit, level=level)
                finally:
                    client.logout()
            except Exception as e:
                logger.warning("[landsat] M2M 检索不可用，改用备用通道：%s", e)
                used_fallback = True
                try:
                    items = landsat.search_planet(q.bbox, q.start, q.end,
                                                  q.max_cloud, q.limit, level=level)
                except Exception as e2:
                    raise RuntimeError(f"Landsat 检索失败（主通道与备用通道均不可用）："
                                       f"USGS M2M — {e}；备用通道 — {e2}")
                for it in items:
                    it["note"] = "备用通道（Planetary Computer）检索结果"
        else:
            raise HTTPException(400, "source 必须为 sentinel 或 landsat")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))
    # 结果被条数上限截断时告知前端（否则用户会误以为时间范围内只有这些）
    # 空间覆盖度：影像范围与边界的矩形交集面积占边界面积的比例（%）
    # 默认要求 100% 全覆盖；影像无范围信息时不剔除，标注 None 由前端显示「未知」
    total_before = len(items)
    items, removed = coverage_mod.filter_by_coverage(items, q.bbox, q.min_coverage)
    truncated = 1 if total_before >= int(q.limit) else 0
    headers = {
        "X-Search-Limit": str(int(q.limit)),
        "X-Search-Truncated": str(truncated),
        "X-Search-Range": f"{q.start}~{q.end}",
        "X-Search-Min-Coverage": str(q.min_coverage),
        "X-Search-Removed-Coverage": str(removed),
    }
    # L1 + 备用通道：公共镜像的 landsat-c2-l1 只有 Landsat 1-5（1972-2013），
    # 不含 L8/9 的 L1。明确告知用户根因，避免只显示"无结果"造成困惑。
    if q.source == "landsat" and level == "L1" and used_fallback:
        headers["X-Search-Hint"] = "landsat-l1-fallback"
    return JSONResponse(content=items, headers=headers)


def _parse_day(s: str, label: str):
    s = (s or "").strip()[:10]
    try:
        return _date.fromisoformat(s)
    except Exception:
        raise HTTPException(400, f"{label}格式不正确（应为 YYYY-MM-DD）：{s or '空'}")


# ---------------- 快视图代理 ----------------
@app.get("/api/browse/sentinel/{product_id}")
def api_browse_sentinel(product_id: str):
    """代理 CDSE 官方快视图（带 Token 鉴权，前端无需凭据）"""
    try:
        data = sentinel.fetch_quicklook(product_id)
    except Exception as e:
        raise HTTPException(500, f"获取快视图失败: {e}")
    return Response(content=data, media_type="image/jpeg")


@app.get("/api/browse/landsat/{product_name:path}")
def api_browse_landsat(product_name: str, size: str = "full"):
    """代理 Landsat 快视图（Planetary Computer 匿名预览）。

    USGS M2M 的 landsatlook 快视图已强制跳转 ERS 登录页，浏览器匿名访问会裂图；
    这里由服务端改用 PC 的 preview.png 生成真彩色预览，前端无需凭据即可显示。
    size=thumb 时 PC 服务端缩放至 256px（图册列表用，加载快 2 倍）；
    size=full 时下载原图本地压到 1024px（灯箱/地图叠加用）。
    """
    size = size if size in ("thumb", "full") else "full"
    try:
        data = landsat.fetch_quicklook(product_name, size=size)
    except Exception as e:
        logger.warning("[landsat] 快视图获取失败（%s, %s）：%s", product_name, size, e)
        raise HTTPException(404, f"该景暂无可用快视图：{e}")
    # fetch_quicklook 已压成 JPEG（Pillow 不可用时回退原始 PNG）
    media = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    return Response(content=data, media_type=media)


# ---------------- 下载 ----------------
class DownloadIn(BaseModel):
    source: str
    product_id: str
    format: str | None = None      # bands / tif / full（None 用系统默认）
    dest: str | None = None        # 本次下载的保存根目录（None 用系统默认）
    name: str | None = None        # 可选：产品名/场景名（仅用于历史记录展示）
    date: str | None = None        # 可选：成像日期（仅用于历史记录展示）


@app.post("/api/download")
def api_download(d: DownloadIn):
    fmt = (d.format or get_default_format(d.source)).lower()
    if fmt not in FORMATS.get(d.source, {}):
        raise HTTPException(400, f"{d.source} 不支持下载格式：{fmt}")
    dest = None
    if d.dest:
        try:
            dest = normalize_dir(d.dest)
        except ValueError as e:
            raise HTTPException(400, f"保存路径不可用：{e}")
    if d.source == "sentinel":
        fn, args = jobs.download_sentinel, (d.product_id, fmt, dest)
    elif d.source == "landsat":
        # 产品名（displayId）一并传下去：备用通道用它定位同一个场景
        fn, args = jobs.download_landsat, (d.product_id, fmt, dest, d.name)
    else:
        raise HTTPException(400, "source 必须为 sentinel 或 landsat")
    payload = d.model_dump()
    payload["format"] = fmt
    payload["dest"] = dest or get_download_root()
    task_id = create_task("download", payload, fn, *args)
    entry_id = hist.add("download", payload, task_id=task_id)
    return {"task_id": task_id, "format": fmt, "dest": payload["dest"],
            "history_id": entry_id}


# ---------------- 存储设置与目录浏览 ----------------
class StorageIn(BaseModel):
    download_root: str | None = None
    results_root: str | None = None
    sentinel_format: str | None = None
    landsat_format: str | None = None


def _disk(path: str) -> dict:
    try:
        du = shutil.disk_usage(path)
        return {"free": du.free, "total": du.total}
    except Exception:
        return {"free": 0, "total": 0}


@app.get("/api/storage")
def api_storage():
    root = get_download_root()
    rroot = get_results_root()
    return {"download_root": root, "default_root": DOWNLOAD_DIR,
            "results_root": rroot, "default_results_root": RESULTS_DIR,
            "formats": FORMATS,
            "defaults": {"sentinel": get_default_format("sentinel"),
                         "landsat": get_default_format("landsat")},
            "writable": os.access(root, os.W_OK), **_disk(root),
            "results_writable": os.access(rroot, os.W_OK),
            "results_disk": _disk(rroot)}


@app.post("/api/storage")
def api_set_storage(s: StorageIn):
    try:
        root = set_download_root(s.download_root) if s.download_root else get_download_root()
        rroot = set_results_root(s.results_root) if s.results_root else get_results_root()
        if s.sentinel_format:
            set_default_format("sentinel", s.sentinel_format)
        if s.landsat_format:
            set_default_format("landsat", s.landsat_format)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "download_root": root, "results_root": rroot,
            "defaults": {"sentinel": get_default_format("sentinel"),
                         "landsat": get_default_format("landsat")}}


def _drives() -> list:
    if os.name != "nt":
        return ["/"]
    import string
    out = []
    for c in string.ascii_uppercase:
        p = f"{c}:\\"
        if os.path.exists(p):
            out.append(p)
    return out


# 目录选择器需要跨磁盘浏览（功能需求），不能简单限制在数据根内；这里采用
# 「敏感系统目录拒绝列表 + 可选 RS_FS_ALLOW_ROOTS 白名单」的折中方案。
def _sensitive_dirs() -> tuple:
    home = os.path.expanduser("~")
    raw = ("/etc", "/proc", "/sys", "/dev", "/boot", "/var/log",
           os.path.join(home, ".ssh"), os.path.join(home, ".aws"),
           os.path.join(home, ".gnupg"), "C:\\Windows\\System32")
    return tuple(os.path.realpath(p) for p in raw)


_SENSITIVE_DIRS = _sensitive_dirs()


def _guard_fs_path(path: str, what: str = "路径") -> str:
    """校验浏览/导入路径：可选白名单 + 拒绝敏感系统目录，返回 realpath"""
    real = os.path.realpath(os.path.abspath(
        os.path.expanduser((path or "").strip().strip('"'))))
    allow = os.environ.get("RS_FS_ALLOW_ROOTS", "")
    if allow:
        roots = [os.path.realpath(p.strip()) for p in allow.split(os.pathsep)
                 if p.strip()]
        if roots and not any(real == r or real.startswith(r + os.sep)
                             for r in roots):
            raise HTTPException(403, f"{what}不在允许的目录范围内")
    norm = real.replace("\\", "/").lower()
    for d in _SENSITIVE_DIRS:
        dn = d.replace("\\", "/").rstrip("/").lower()
        if norm == dn or norm.startswith(dn + "/"):
            raise HTTPException(403, f"出于安全原因不允许访问该{what}")
    if ("/.ssh" in norm or "/.aws" in norm or "/.gnupg" in norm):
        raise HTTPException(403, f"出于安全原因不允许访问该{what}")
    return real


@app.get("/api/fs/list")
def api_fs_list(path: str = ""):
    """目录浏览（用于选择下载保存路径）"""
    cur = _guard_fs_path((path or "").strip().strip('"') or get_download_root(),
                         "目录")
    if not os.path.isdir(cur):
        parent = os.path.dirname(cur.rstrip("\\/"))
        cur = _guard_fs_path(parent if os.path.isdir(parent)
                             else get_download_root(), "目录")
    dirs = []
    try:
        with os.scandir(cur) as it:
            for e in it:
                try:
                    if e.is_dir() and not e.name.startswith((".", "$")):
                        dirs.append({"name": e.name, "path": e.path})
                except OSError:
                    continue
    except OSError as e:
        raise HTTPException(400, f"无法读取目录：{e}")
    dirs.sort(key=lambda d: d["name"].lower())
    parent = os.path.dirname(cur.rstrip("\\/")) or cur
    return {"path": cur, "parent": parent, "dirs": dirs, "drives": _drives(),
            "writable": os.access(cur, os.W_OK), **_disk(cur)}


class MkdirIn(BaseModel):
    parent: str
    name: str


@app.post("/api/fs/mkdir")
def api_fs_mkdir(m: MkdirIn):
    name = (m.name or "").strip()
    if not name or any(ch in name for ch in '\\/:*?"<>|'):
        raise HTTPException(400, "文件夹名不合法（不能包含 \\ / : * ? \" < > |）")
    # 父目录同样要走黑名单校验：/api/fs/list 已校验浏览路径，
    # 但此处此前直接 normalize_dir(m.parent)，可在 /etc、~/.ssh 等
    # 黑名单目录建文件夹，绕过安全约束。
    try:
        safe_parent = _guard_fs_path((m.parent or "").strip().strip('"'), "父目录")
        if not os.path.isdir(safe_parent):
            raise HTTPException(400, "父目录不存在")
        p = normalize_dir(os.path.join(safe_parent, name))
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"path": p}



# ---------------- 临时边界文件（KML / KMZ / GeoJSON） ----------------
# 边界只在本次运行期间临时使用，不写入磁盘；服务重启 / TTL 到期 / 主动移除即释放。
@app.post("/api/aoi")
async def api_aoi_upload(file: UploadFile = File(...)):
    """上传边界文件，解析为多边形并在内存中临时保留；返回面积、外包框与预览几何"""
    name = os.path.basename(file.filename or "边界")
    data = await file.read()
    if not data:
        raise HTTPException(400, "文件为空")
    if len(data) > 40 * 1024 * 1024:
        raise HTTPException(400, "边界文件过大（超过 40 MB），请先简化/裁剪")
    try:
        parsed = aoi_geom.parse_aoi(data, name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    meta = {"id": uuid.uuid4().hex[:12],
            "name": os.path.splitext(name)[0] or "边界",
            "file": name,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "bbox": parsed["bbox"],
            "area_km2": parsed["area_km2"],
            "vertices": parsed["vertices"],
            "parts": parsed["parts"]}
    save_aoi(meta, parsed["geojson"])           # 仅内存缓存，不落盘
    try:
        preview = aoi_geom.preview_geojson(parsed["geojson"])
    except Exception:
        preview = parsed["geojson"]
    # 不回传原始几何，前端只需要预览与外包框，减少内存与网络占用
    return {**meta, "preview": preview, "temp": True,
            "expires_in": AOI_TTL, "cache": aoi_cache_info()}


def _load_aoi_or_400(aoi_id: str) -> dict:
    rec = load_aoi(aoi_id)
    if not rec:
        raise HTTPException(
            400, "临时边界已过期或已释放（边界不落盘，重启服务后需重新上传）")
    return rec


@app.get("/api/aoi/{aoi_id}")
def api_aoi_get(aoi_id: str):
    rec = _load_aoi_or_400(aoi_id)
    out = {k: v for k, v in rec.items() if k not in ("geojson", "created_ts")}
    try:
        out["preview"] = aoi_geom.preview_geojson(rec["geojson"])
    except Exception:
        out["preview"] = rec["geojson"]
    return out


@app.delete("/api/aoi/{aoi_id}")
def api_aoi_drop(aoi_id: str):
    """用完即弃：主动释放临时边界占用的内存"""
    return {"ok": True, "released": drop_aoi(aoi_id)}


def _resolve_clip(clip: dict | None) -> dict | None:
    """把请求里的 clip 参数解析成带完整几何的裁剪上下文"""
    if not clip:
        return None
    if not isinstance(clip, dict):
        raise HTTPException(400, "clip 参数格式不正确")
    if clip.get("aoi_id"):
        rec = _load_aoi_or_400(str(clip["aoi_id"]))
        return {"aoi_id": rec["id"], "name": rec.get("name") or "边界",
                "geojson": rec["geojson"], "bbox": rec.get("bbox"),
                "area_km2": rec.get("area_km2"),
                "area_original_km2": rec.get("area_km2"),
                "area_geometry_km2": rec.get("area_km2"),
                "approx": False,
                "all_touched": bool(clip.get("all_touched", False))}
    if clip.get("geojson"):
        try:
            parsed = aoi_geom.parse_aoi(
                _json.dumps(clip["geojson"]).encode("utf-8"), "inline.geojson")
        except ValueError as e:
            raise HTTPException(400, f"边界几何不合法：{e}")
        return {"name": clip.get("name") or "内联边界",
                "geojson": parsed["geojson"], "bbox": parsed["bbox"],
                "area_km2": parsed["area_km2"],
                "area_original_km2": parsed["area_km2"],
                "area_geometry_km2": parsed["area_km2"],
                "approx": False,
                "all_touched": bool(clip.get("all_touched", False))}
    raise HTTPException(400, "clip 需提供 aoi_id（已上传边界）或 geojson")


def _clip_bbox(clip_ctx: dict | None) -> list | None:
    """取边界的矩形外包框（用于归一化采样等只接受 bbox 的环节）"""
    if not clip_ctx:
        return None
    cb = clip_ctx.get("bbox")
    if not cb:
        try:
            cb = aoi_geom.bbox_of(clip_ctx["geojson"])
        except Exception as e:
            raise HTTPException(400, f"边界解析失败：{e}")
    return list(cb)


def _clip_note(clip_ctx: dict | None) -> str:
    if not clip_ctx:
        return ""
    name = clip_ctx.get("name") or "边界文件"
    area = clip_ctx.get("area_km2")
    return f"；已按边界「{name}」精确裁剪" + (f"（{area} km²）" if area else "")


# ---------------- 上传 ----------------
# 影像整包支持的归档后缀：ZIP / 纯 TAR / gzip TAR（Landsat C2 官方整包为 .tar）
# 统一定义，供后缀白名单与 scene_id 提取共用，避免两处逻辑漂移。
SCENE_ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar", ".zip")
# 长的放前面，保证 ".tar.gz" 先于 ".tar"/".gz" 被剥离
_SCENE_STEM_RE = re.compile(r"(\.tar\.gz|\.tgz|\.tar|\.zip)$", re.I)


def _scene_archive_stem(name: str) -> str | None:
    """从上传文件名剥离受支持的归档后缀，返回 scene_id（stem）。

    返回 None 表示后缀不在白名单内。对 "A.tar.gz" 完整剥离为 "A"，
    不会只去掉 ".gz" 而残留 ".tar"。
    """
    low = name.lower()
    if not any(low.endswith(s) for s in SCENE_ARCHIVE_SUFFIXES):
        return None
    return _SCENE_STEM_RE.sub("", name)


def _guess_source(name: str) -> str:
    from .downloader import gf
    if gf.is_gf(name):
        return "gf"
    if "MSIL2A" in name or name.startswith("S2"):
        return "sentinel"
    return "landsat"


@app.post("/api/upload")
async def api_upload(file: UploadFile = File(...)):
    # 安全：先净化文件名，防止 "..zip" 之类构造使 out_dir 指向 UPLOAD_DIR 之外
    name = os.path.basename(file.filename or "")
    stem = _scene_archive_stem(name)
    if stem is None:
        raise HTTPException(400,
                            "请上传包含波段的影像整包（.zip/.tar/.tar.gz/.tgz，"
                            "Landsat/S2 官方产品包）")
    if (not stem or stem in (".", "..")
            or not re.match(r"^[A-Za-z0-9_.\-]+$", stem)):
        raise HTTPException(400, "文件名不合法（仅允许字母、数字、_ . -）")
    upload_root = os.path.realpath(UPLOAD_DIR)
    out_dir = os.path.realpath(os.path.join(upload_root, stem))
    if os.path.commonpath([upload_root, out_dir]) != upload_root:
        raise HTTPException(400, "解压目标路径不合法")
    # 临时文件用随机名，避免并发覆盖与路径注入
    fd, tmp = tempfile.mkstemp(prefix="rs-upload-", suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as fout:
            while chunk := await file.read(16 * 1024 * 1024):
                fout.write(chunk)
        if os.path.isdir(out_dir):
            shutil.rmtree(out_dir)
        os.makedirs(out_dir)
        try:
            # 统一解压器：Zip Slip + 解压炸弹（大小 / 条目数 / 压缩比）防护
            extract_archive(tmp, out_dir)
        except Exception as e:
            raise HTTPException(400, f"解压失败：{e}")
        date = ""
        m = re.search(r"_(\d{8})T?_", name)
        if not m:
            m = re.search(r"(\d{8})T", stem)
        if m:
            d = m.group(1)
            date = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        # 上传文件名可能不含产品名（如 sv_test.zip），解压后从目录内容探测真实来源
        src = _guess_source(stem)
        if src == "landsat":
            from .downloader import gf as gf_probe
            for dirpath, _, files in os.walk(out_dir):
                for fn in files:
                    if gf_probe.is_gf(fn):
                        src = "gf"
                        break
                if src == "gf":
                    break
        try:
            scene = register_scene(scene_id=stem, source=src,
                                   date=date, cloud=None, root=out_dir,
                                   name=stem if src != "gf" else None)
        except RuntimeError as e:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise HTTPException(400, str(e))
        return scene
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _scene_id_of(scene) -> str | None:
    """从单文件端点返回值中提取 scene_id，兼容 dict / 其它结构。"""
    if isinstance(scene, dict):
        return scene.get("scene_id")
    return None


@app.post("/api/upload/batch")
async def api_upload_batch(files: list[UploadFile] = File(...)):
    """批量上传影像 ZIP 场景包。逐个复用 /api/upload 的单文件逻辑，
    部分失败不影响其他文件；统计成功/失败并回传各自原因。"""
    ok, failed = [], []
    for f in files:
        try:
            scene = await api_upload(f)
            ok.append({"filename": f.filename, "scene_id": _scene_id_of(scene)})
        except HTTPException as e:
            failed.append({"filename": f.filename, "error": e.detail})
        except Exception as e:
            failed.append({"filename": f.filename, "error": f"{type(e).__name__}: {e}"})
    return {"ok": ok, "failed": failed, "total": len(files)}


# ---------------- 上传已处理好的 TIF ----------------
def _tif_summary_and_preview(tif_path: str) -> dict:
    """读取 TIF（超大数据自动降采样），返回统计并生成预览 PNG"""
    with rasterio.open(tif_path) as src:
        scale = max(1, max(src.width, src.height) // 4096)
        arr = src.read(1, out_shape=(src.height // scale, src.width // scale)).astype(np.float32)
        nodata = src.nodata
        if nodata is not None:
            arr[np.isclose(arr, nodata)] = np.nan
        # 常见无效填充值
        arr[(arr <= -3e38) | (arr >= 3e38)] = np.nan
    # 只替换末尾扩展名：全路径 replace 会让 stem 含 ".tif" 的路径错乱
    png_path = os.path.splitext(tif_path)[0] + "_preview.png"
    save_png(downsample_rgb(colorize(arr), 1024), png_path)
    valid = np.isfinite(arr)
    if valid.any():
        v = arr[valid]
        s = {"min": round(float(v.min()), 4), "max": round(float(v.max()), 4),
             "mean": round(float(v.mean()), 4), "std": round(float(v.std()), 4),
             "valid_pct": round(float(valid.mean() * 100), 1)}
    else:
        s = {"valid_pct": 0.0}
    return s


@app.post("/api/upload-tif")
async def api_upload_tif(files: list[UploadFile] = File(...)):
    """上传已处理好的 TIF 结果文件，生成预览与统计，归入 UPLOADED 分组"""
    scene_id = "UPLOADED"
    base = os.path.join(get_results_root(), scene_id)
    out = []
    for f in files:
        name = os.path.basename(f.filename or "")
        if not name.lower().endswith((".tif", ".tiff")):
            raise HTTPException(400, f"{name} 不是 TIF 文件，仅支持 .tif/.tiff")
        stem = re.sub(r"\.tiff?$", "", name, flags=re.I)
        try:
            _safe_comp(stem, "文件名")
        except HTTPException:
            raise HTTPException(400, f"{name} 文件名不合法")
        idx_dir = os.path.join(base, stem)
        os.makedirs(idx_dir, exist_ok=True)
        tif_path = os.path.join(idx_dir, f"{stem}.tif")
        with open(tif_path, "wb") as fout:
            while chunk := await f.read(16 * 1024 * 1024):
                fout.write(chunk)
        try:
            s = _tif_summary_and_preview(tif_path)
        except Exception as e:
            os.remove(tif_path)
            raise HTTPException(400, f"{name} 读取失败：{e}")
        info = {"scene_id": scene_id, "index": stem, "tif": tif_path,
                "preview_fs": tif_path.replace(".tif", "_preview.png"),
                "preview": result_url(scene_id, stem, "preview"),
                "stats": s}
        with open(os.path.join(idx_dir, "stats.json"), "w", encoding="utf-8") as fj:
            _json.dump(info, fj, ensure_ascii=False, indent=2)
        out.append(info)
    return out


# ---------------- 国产高分（GF-1/2/6）数据源说明 ----------------
from .downloader import gf as gf_mod


@app.get("/api/gf/info")
def api_gf_info():
    """高分系列数据源说明：分发渠道、传感器、波段映射、定标方式与限制"""
    return gf_mod.info()


# ---------------- 陆探一号（LT-1）检索助手 ----------------
# CRESDA 无公开免鉴权检索接口（Vue SPA + WAF + 实名审核 + 人工下单），
# 故不提供在线目录检索；本接口把用户输入的 AOI/时间/重叠度组织成一份
# 「官网检索引导」清单，一键跳转 CRESDA 检索页，由用户在官网完成检索下单。
class LutanAssistIn(BaseModel):
    bbox: list[float] = Field(..., min_length=4, max_length=4)
    start: str
    end: str
    max_cloud: float = Field(20.0, ge=0, le=100)
    min_coverage: float = Field(100.0, ge=0, le=100)


@app.post("/api/lutan/assist")
def api_lutan_assist(q: LutanAssistIn):
    """生成 CRESDA 官网检索引导（非在线检索 API，条件仅本地提示）"""
    x1, y1, x2, y2 = q.bbox
    if not (-180 <= x1 < x2 <= 180 and -90 <= y1 < y2 <= 90):
        raise HTTPException(400, "bbox 需为 [minLon, minLat, maxLon, maxLat] 且范围合法")
    d1, d2 = _parse_day(q.start, "开始日期"), _parse_day(q.end, "结束日期")
    if d1 > d2:
        raise HTTPException(400, "开始日期不能晚于结束日期")
    if (d2 - d1).days > 366 * 5:
        raise HTTPException(400, "时间跨度超过 5 年，请缩小范围")
    return {
        "cresda_url": "https://data.cresda.cn/#/mapSearch",
        "guidance": (
            "陆探一号（LT-1）为 L 波段 SAR，全天时全天候、云量不适用。"
            "CRESDA 无公开检索 API，请在打开的官网页面按下列条件检索、订购；"
            "审核通过后下载产品 ZIP，回到本系统「InSAR 形变」页导入即可用于干涉处理。"
        ),
        "checklist": [
            {"label": "空间范围", "value": f"{x1:.4f}, {y1:.4f}, {x2:.4f}, {y2:.4f}",
             "hint": "在官网地图框选大致同一区域（LT-1 按景分发，无法精确到任意 AOI）"},
            {"label": "时间范围", "value": f"{d1.isoformat()} ~ {d2.isoformat()}",
             "hint": "在官网设置成像时间；双星协同重访快，可缩小范围精选"},
            {"label": "载荷 / 产品", "value": "LT-1 / L1A SLC",
             "hint": "选 L1 单视复数产品；干涉优先同波束同极化（STRIP1/2）"},
            {"label": "云量", "value": "不适用（SAR 全天时全天候）",
             "hint": "官网若显示云量项可忽略；微波可穿透云层"},
            {"label": "最低重叠度", "value": f"{q.min_coverage}%",
             "hint": "仅本地记录：请保证目标区落在影像覆盖内、同名波束以获取高相干"},
        ],
        "note": "本助手不自动检索或下载，条件不会写入官网；结果需在官网下单后导入本系统。",
    }


# ---------------- SHP × 边界 空间匹配（自动匹配表单） ----------------
# 前端用 shpjs 把 SHP/ZIP 转 GeoJSON 提交；服务端只做几何，不解析二进制 SHP。
class SpatialMatchIn(BaseModel):
    features: dict                       # FeatureCollection（来自 shpjs）
    clip: dict                           # {"aoi_id": ...} 或 {"geojson": ...}（复用 _resolve_clip）
    basis: Literal["feature", "boundary"] = "feature"
    min_coverage: float = Field(80.0, ge=0, le=100)
    limit: int = Field(200, ge=1, le=2000)


@app.post("/api/spatial-match")
def api_spatial_match(q: SpatialMatchIn):
    """逐要素计算与检索边界的覆盖度，筛出匹配要素形成表单（结果内存缓存供导出）"""
    clip_ctx = _resolve_clip(q.clip)
    if not clip_ctx or not clip_ctx.get("geojson"):
        raise HTTPException(400, "缺少检索边界（请先上传边界或提供 geojson）")
    try:
        result = spatial_match_mod.match_features(
            q.features, clip_ctx["geojson"], q.min_coverage, q.basis, q.limit)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"空间匹配失败：{type(e).__name__}: {e}")
    result["boundary"]["name"] = clip_ctx.get("name") or "检索边界"
    result["match_id"] = spatial_match_mod.save_match(result)
    return result


@app.get("/api/spatial-match/export")
def api_spatial_match_export(match_id: str, format: Literal["csv", "geojson"] = "csv"):
    """导出匹配表单：CSV（含 SHP 属性，BOM 兼容 Excel）或 GeoJSON（含覆盖率属性）"""
    rec = spatial_match_mod.load_match(match_id)
    if not rec:
        raise HTTPException(400, "匹配结果已过期或不存在，请重新执行匹配")
    headers = {"Cache-Control": "no-cache"}
    if format == "csv":
        content = spatial_match_mod.to_csv(rec)
        return Response(content=content, media_type="text/csv; charset=utf-8",
                        headers={**headers,
                                 "Content-Disposition": 'attachment; filename="spatial_match.csv"'})
    content = _json.dumps(spatial_match_mod.to_geojson(rec), ensure_ascii=False)
    return Response(content=content, media_type="application/geo+json; charset=utf-8",
                    headers={**headers,
                             "Content-Disposition": 'attachment; filename="spatial_match.geojson"'})


# ---------------- InSAR（陆探一号 LT-1） ----------------
from .downloader import lutan as lutan_mod
from .insar import pipeline as insar_mod
from .insar import sbas as insar_sbas_mod


@app.get("/api/insar/info")
def api_insar_info():
    """LT-1 数据源说明（成像模式、分发渠道、导入方式）"""
    return lutan_mod.info()


@app.get("/api/insar/scenes")
def api_insar_scenes():
    """SAR 场景列表 + 自动推荐的干涉对"""
    return {"scenes": insar_mod.list_sar_scenes(),
            "pairs": insar_mod.suggest_pairs()}


class InsarImportIn(BaseModel):
    path: str                     # 本地 ZIP / 解压目录
    dest: str | None = None       # ZIP 解压目标根目录（默认下载根目录）


@app.post("/api/insar/import")
def api_insar_import(p: InsarImportIn):
    try:
        src = _guard_fs_path(p.path, "导入路径")
        dest = _guard_fs_path(p.dest, "目标路径") if p.dest else None
        return lutan_mod.import_package(src, dest_root=dest)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")


@app.post("/api/insar/upload")
async def api_insar_upload(file: UploadFile = File(...)):
    """上传 LT-1 产品整包（.zip/.tar/.tar.gz/.tgz）并注册为 SAR 场景"""
    if not file.filename or not file.filename.lower().endswith(SCENE_ARCHIVE_SUFFIXES):
        raise HTTPException(400, "请上传 LT-1 产品包（.zip/.tar/.tar.gz/.tgz）")
    # mkstemp 避免并发同名上传互相覆盖；保留后缀供 import_package 识别格式
    suffix = os.path.splitext(file.filename)[1].lower()
    fd, tmp = tempfile.mkstemp(suffix=suffix, prefix="insar_up_")
    os.close(fd)
    with open(tmp, "wb") as f:
        while chunk := await file.read(16 * 1024 * 1024):
            f.write(chunk)
    try:
        return lutan_mod.import_package(tmp)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


@app.post("/api/insar/upload/batch")
async def api_insar_upload_batch(files: list[UploadFile] = File(...)):
    """批量上传 LT-1 产品 ZIP。逐个复用 /api/insar/upload 的单文件逻辑，
    部分失败不影响其他文件。"""
    ok, failed = [], []
    for f in files:
        try:
            scene = await api_insar_upload(f)
            ok.append({"filename": f.filename, "scene_id": _scene_id_of(scene)})
        except HTTPException as e:
            failed.append({"filename": f.filename, "error": e.detail})
        except Exception as e:
            failed.append({"filename": f.filename, "error": f"{type(e).__name__}: {e}"})
    return {"ok": ok, "failed": failed, "total": len(files)}


# 说明：LT-1「订单链接自动下载」能力已下线（CRESDA 无公开检索 API、
# 下载链接需实名审核，自动下载不稳定且不符数据政策）。数据获取改为：
# ① 检索助手 /api/lutan/assist 生成官网检索引导；② /api/insar/import 与
# /api/insar/upload 导入官方产品 ZIP/目录。历史 insar_download 任务在
# retry 接口明确拒绝，避免任务工厂缺失导致异常。


class InsarRunIn(BaseModel):
    master: str
    slave: str
    options: dict | None = None   # looks / filter_alpha / coh_min / max_side / detrend


@app.post("/api/insar/run")
def api_insar_run(p: InsarRunIn):
    if p.master == p.slave:
        raise HTTPException(400, "主从影像不能是同一景")
    opts = {k: v for k, v in (p.options or {}).items() if v is not None}
    payload = {"master": p.master, "slave": p.slave, "options": opts}
    task_id = create_task("insar", payload, insar_mod.run_pair,
                          p.master, p.slave, opts)
    entry_id = hist.add("insar", payload, task_id=task_id)
    return {"task_id": task_id, "history_id": entry_id}


# ---------------- SAR 双路线：DInSAR（单对） / SBAS（时间序列） ----------------
@app.get("/api/insar/routes")
def api_insar_routes():
    """SAR 处理的两条路线说明（供前端路线切换展示）"""
    return {"routes": [
        {"id": "dinsar", "name": "DInSAR 差分干涉",
         "desc": "两景 SLC 单对干涉：配准→干涉→滤波→解缠→LOS 形变。适合快速判读单次形变事件。",
         "min_scenes": 2, "endpoint": "/api/insar/run"},
        {"id": "sbas", "name": "SBAS 小基线集",
         "desc": "多景 SLC 构成小基线网络，最小二乘反演各期累积形变与平均速率。适合长时间序列监测。",
         "min_scenes": 3, "endpoint": "/api/insar/sbas/run"},
    ]}


class InsarSbasIn(BaseModel):
    scene_ids: list[str]
    options: dict | None = None   # t_base_max / bperp_max / closure_thr / coh_min / filter_alpha / max_side


@app.post("/api/insar/sbas/run")
def api_insar_sbas_run(p: InsarSbasIn):
    ids = [s for s in p.scene_ids if s]
    if len(ids) < 3:
        raise HTTPException(400, "SBAS 至少需要 3 景 SLC（建议 5 景以上）")
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "scene_ids 存在重复场景，请去重")
    # 校验场景存在
    from .config import get_scene as _gs
    missing = [sid for sid in ids if not _gs(sid)]
    if missing:
        raise HTTPException(400, f"场景不存在：{missing[:3]}")
    opts = {k: v for k, v in (p.options or {}).items() if v is not None}
    payload = {"scene_ids": ids, "options": opts}
    task_id = create_task("insar_sbas", payload, insar_sbas_mod.run_sbas,
                          ids, opts)
    entry_id = hist.add("insar_sbas", payload, task_id=task_id)
    return {"task_id": task_id, "history_id": entry_id}


@app.get("/api/insar/sbas/report/{run_id}")
def api_insar_sbas_report(run_id: str):
    _safe_comp(run_id, "SBAS 结果标识")
    path = os.path.join(get_results_root(), run_id, "report.json")
    if not os.path.exists(path):
        raise HTTPException(404, "未找到该 SBAS 任务的报告")
    with open(path, "r", encoding="utf-8") as f:
        return {"report": _json.load(f)}


@app.get("/api/insar/sbas/series/{run_id}")
def api_insar_sbas_series(run_id: str, row: int | None = None,
                          col: int | None = None,
                          u: float | None = None, v: float | None = None):
    """逐像元形变时序：点速度图任意位置，取各期累积位移（mm）。

    坐标两种给法（前端用归一化坐标，避免预览 PNG 与栅格尺寸不一致）：
    - row / col：栅格像元行列
    - u / v：0–1 归一化位置，由栅格宽高换算成行列
    数据源是 SBAS 已落盘的多波段 displacement_timeseries.tif，只读 1×1 窗口。
    """
    _safe_comp(run_id, "SBAS 结果标识")
    base = os.path.join(get_results_root(), run_id)
    tif = os.path.join(base, "displacement_timeseries.tif")
    if not os.path.exists(tif):
        raise HTTPException(404, "该 SBAS 任务没有多期位移文件，请确认任务已完成")
    dates = []
    rep = os.path.join(base, "report.json")
    if os.path.exists(rep):
        try:
            with open(rep, "r", encoding="utf-8") as f:
                dates = _json.load(f).get("dates") or []
        except (OSError, ValueError):
            dates = []
    with rasterio.open(tif) as src:
        height, width = src.height, src.width
        if u is not None and v is not None:
            if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
                raise HTTPException(400, "u/v 必须是 0–1 之间的归一化坐标")
            row = min(int(v * height), height - 1)
            col = min(int(u * width), width - 1)
        if row is None or col is None:
            raise HTTPException(400, "需提供 row/col 或 u/v 坐标")
        if not (0 <= row < height and 0 <= col < width):
            raise HTTPException(
                400, f"像元坐标超出范围：row∈[0,{height - 1}]，col∈[0,{width - 1}]")
        block = src.read(window=((row, row + 1), (col, col + 1)))[:, 0, 0].astype("float64")
        nd = src.nodata
    vals = []
    for val in block:
        if not np.isfinite(val) or (nd is not None and float(val) == float(nd)):
            vals.append(None)                      # JSON 不接受 NaN，统一给 null
        else:
            vals.append(round(float(val), 3))
    if len(dates) != len(vals):
        dates = [f"第{i + 1}期" for i in range(len(vals))]
    ok = [x for x in vals if x is not None]
    return {"row": row, "col": col, "width": width, "height": height,
            "unit": "mm", "dates": dates, "disp_mm": vals,
            "n_periods": len(vals), "valid_periods": len(ok),
            "range_mm": [min(ok), max(ok)] if ok else None}


@app.get("/api/insar/sbas/image/{run_id}/{name}")
def api_insar_sbas_image(run_id: str, name: str):
    _safe_comp(run_id, "SBAS 结果标识")
    _safe_comp(name, "SBAS 图像名")
    if not name.endswith(".png"):
        raise HTTPException(400, "仅支持 PNG 预览图")
    path = os.path.join(get_results_root(), run_id, name)
    if not os.path.exists(path):
        raise HTTPException(404, "预览图不存在")
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/insar/report/{pair_id}")
def api_insar_report(pair_id: str):
    _safe_comp(pair_id, "InSAR 结果标识")
    path = os.path.join(get_results_root(), pair_id, "report.json")
    if not os.path.exists(path):
        raise HTTPException(404, "未找到该干涉对的报告")
    with open(path, "r", encoding="utf-8") as f:
        return {"report": _json.load(f)}


@app.get("/api/insar/image/{pair_id}/{name}")
def api_insar_image(pair_id: str, name: str):
    _safe_comp(pair_id, "InSAR 结果标识")
    _safe_comp(name, "InSAR 图像名")
    if not name.endswith(".png"):
        raise HTTPException(400, "仅支持 PNG 预览图")
    path = os.path.join(get_results_root(), pair_id, name)
    if not os.path.exists(path):
        raise HTTPException(404, "预览图不存在")
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


# ---------------- 场景 ----------------
@app.get("/api/scenes")
def api_scenes():
    """场景列表（附带波段文件完整性标记、产品级别与预处理提示）"""
    return [scenes_with_level(s) for s in load_scenes()]


# 轻量缓存：/api/scenes 会对每景 read_meta（解析 MTL 文本），用短 TTL 进程缓存避免重复 IO
_meta_cache: dict = {}
_META_CACHE_TTL = 300
_META_CACHE_MAX = 256
_sixs_available_cache: bool | None = None


def _sixs_available() -> bool:
    """6S 可执行文件路径探测结果进程级缓存一次"""
    global _sixs_available_cache
    if _sixs_available_cache is None:
        from .indices import sixs as sixs_mod
        _sixs_available_cache = bool(sixs_mod.available())
    return _sixs_available_cache


def _read_meta_cached(scene: dict) -> dict:
    from .indices import preprocess as pp_mod
    key = (str(scene.get("scene_id") or ""), str(scene.get("root") or ""))
    bucket = int(time.time()) // _META_CACHE_TTL
    hit = _meta_cache.get(key)
    if hit and hit[0] == bucket:
        return hit[1]
    meta = pp_mod.read_meta(scene)
    if len(_meta_cache) >= _META_CACHE_MAX:
        _meta_cache.clear()
    _meta_cache[key] = (bucket, meta)
    return meta


def scenes_with_level(scene: dict) -> dict:
    """补上产品级别 L1/L2、产品名与 6S 引擎可用性（不写盘，只随接口返回）"""
    from .indices import preprocess as pp_mod
    d = dict(scene)
    if scene.get("kind") == "sar":
        # SAR 场景：只检查 SLC 文件在位，不走光学波段逻辑
        slc = (scene.get("sar") or {}).get("slc") or {}
        d["valid"] = bool(slc) and all(os.path.exists(p) for p in slc.values())
        d["level"] = "SLC"
        d["sixs_available"] = _sixs_available()
        d["pp_recommend"] = None          # SAR 不走光学预处理
        return d
    bands = scene.get("bands") or {}
    d["valid"] = bool(bands) and all(os.path.exists(p) for p in bands.values())
    try:
        meta = _read_meta_cached(scene)
        d["level"] = pp_mod.detect_level(scene, meta)
        d["pp_recommend"] = pp_mod.recommend_preprocess(
            scene, meta, sixs_available=_sixs_available())
        d["product"] = (meta.get("spacecraft") or meta.get("product_type")
                        or meta.get("level_hint") or "")
    except Exception:
        d.setdefault("level", scene.get("level") or "L2")
        d.setdefault("pp_recommend", None)
    d["sixs_available"] = _sixs_available()
    return d


@app.delete("/api/scenes/{scene_id}")
def api_delete_scene(scene_id: str):
    scene = get_scene(scene_id)
    if not scene:
        raise HTTPException(404, "场景不存在")
    remove_scene(scene_id)
    _meta_cache.clear()               # 场景删除后失效元数据缓存
    shutil.rmtree(scene["root"], ignore_errors=True)
    # 结果目录可能切换过；场景号/展示名两种目录都清理，避免残留占用空间
    names = {scene_id}
    if (scene.get("name") or "").strip() and scene["name"] != scene_id:
        names.add(scene["name"])
    for base in {get_results_root(), RESULTS_DIR}:
        for n in names:
            shutil.rmtree(os.path.join(base, n), ignore_errors=True)
    return {"ok": True}


# ---------------- 指数处理 ----------------
def _validate_index_list(v):
    """指数白名单（以 registry.ORDER 为唯一来源），统一转大写并去重"""
    if not isinstance(v, list):
        return v
    allowed = {str(x).upper() for x in registry.ORDER}
    out = []
    for item in v:
        name = str(item).upper()
        if name not in allowed:
            raise ValueError(f"不支持的指数：{item}")
        if name not in out:
            out.append(name)
    return out


class ProcessIn(BaseModel):
    scene_id: str | None = None
    scene_ids: list[str] | None = Field(None, max_length=24)
    indices: list[str] = Field(..., min_length=1, max_length=16)
    bbox: list[float] | None = Field(None, max_length=4)
    options: dict | None = None       # {"mask":.., "dilate":.., "params": {指数: {..}}}
    clip: dict | None = None          # 可选：{"aoi_id": "..."}，按边界多边形精确裁剪
    full_scene_retry: bool = False    # 整景重试：整景计算→按边界裁剪→无像元时兜底关云掩膜

    @field_validator("indices", mode="before")
    @classmethod
    def _check_indices(cls, v):
        return _validate_index_list(v)


@app.get("/api/indices")
def api_indices():
    """指数元数据（前端参数面板、分级方案、配色由此驱动）"""
    return registry.specs_payload()


# ---------------- 预处理（辐射定标 / 大气校正） ----------------
class PreprocessIn(BaseModel):
    scene_id: str | None = None
    scene_ids: list[str] | None = None
    bbox: list[float] | None = None
    options: dict | None = None


@app.post("/api/preprocess")
def api_preprocess(p: PreprocessIn):
    """跑一遍预处理，返回每波段定标/校正系数、前后统计与对比图"""
    # 预处理报告是单景的定标/校正明细：多景时明确拒绝，避免静默只处理首个
    # 让用户误以为全部完成。
    ids = [s for s in (p.scene_ids or []) if s]
    if len(ids) > 1:
        raise HTTPException(400, "预处理报告一次只支持一景，请逐个查看")
    sid = p.scene_id or next(iter(ids), None)
    if not sid:
        raise HTTPException(400, "请先在左侧勾选一个场景")
    gopts, _ = _split_options(p.options)
    try:
        return preprocess_preview(sid, tuple(p.bbox) if p.bbox else None, gopts)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")


@app.get("/api/preprocess/{scene_id}")
def api_preprocess_report(scene_id: str):
    """上次保存的预处理报告（没有则 report=null）"""
    _safe_comp(scene_id, "场景标识")
    return {"report": preprocess_report(scene_id)}


@app.get("/api/preprocess/image/{scene_id}")
def api_preprocess_image(scene_id: str):
    """预处理前后对比图（左：定标后　右：预处理结果）"""
    _safe_comp(scene_id, "场景标识")
    path = preprocess_image_path(scene_id)
    if not path:
        raise HTTPException(404, "预处理预览图不存在，请先运行预处理预览")
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


def _split_options(options: dict | None):
    options = options or {}
    gopts = {k: v for k, v in options.items()
             if k in registry.GLOBAL_PARAMS and not isinstance(v, dict)}
    params = options.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    return gopts, params


@app.post("/api/process")
def api_process(p: ProcessIn):
    ids = [s for s in ([p.scene_id] if p.scene_id else []) + (p.scene_ids or []) if s]
    if not ids:
        raise HTTPException(400, "请先选择场景")
    seen, uniq = set(), []
    for s in ids:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    if not p.indices:
        raise HTTPException(400, "至少选择一个指数")
    gopts, params = _split_options(p.options)
    clip_ctx = _resolve_clip(p.clip)
    payload = p.model_dump()
    payload["scene_ids"] = uniq
    payload["clip"] = _clip_for_history(clip_ctx, p.clip)
    # 只留说明性参数：临时边界不落盘，历史里也不留 aoi_id/几何
    payload["clip_aoi"] = ({"name": clip_ctx.get("name"),
                            "area_km2": clip_ctx.get("area_km2"),
                            "area_original_km2": clip_ctx.get("area_original_km2",
                                                               clip_ctx.get("area_km2")),
                            "area_geometry_km2": clip_ctx.get("area_geometry_km2",
                                                               clip_ctx.get("area_km2")),
                            "approx": bool(clip_ctx.get("approx", False)),
                            "bbox": clip_ctx.get("bbox"), "temp": True}
                           if clip_ctx else None)
    task_id = create_task("process", payload, run_indices, uniq, p.indices,
                          tuple(p.bbox) if p.bbox else None, gopts, params,
                          clip_ctx, p.full_scene_retry)
    # RS-07：建任务时固化实际结果目录，后续用户改默认路径也不影响历史重跑
    entry_id = hist.add("process", payload, task_id=task_id,
                        result_dir=get_results_root())
    return {"task_id": task_id, "scenes": uniq, "indices": p.indices,
            "history_id": entry_id,
            "clip": ({"name": clip_ctx.get("name"),
                      "area_km2": clip_ctx.get("area_km2"),
                      "area_original_km2": clip_ctx.get("area_original_km2",
                                                         clip_ctx.get("area_km2")),
                      "area_geometry_km2": clip_ctx.get("area_geometry_km2",
                                                         clip_ctx.get("area_km2")),
                      "approx": bool(clip_ctx.get("approx", False))}
                     if clip_ctx else None)}


def _rect_clip(bbox: list, name: str = "边界矩形",
               area_km2: float | None = None) -> dict | None:
    """按外包框构造矩形裁剪上下文（临时边界已释放时用于重跑近似还原）。

    RS-09：分别保留三种面积，禁止用原多边形面积冒充实测面积：
      * `area_original_km2`：首次裁剪时的原边界多边形面积（带孔多边形已扣孔）；
      * `area_geometry_km2`：本次实际使用的几何（外包矩形）面积，用与
        `parse_aoi` 同一测地算法重算；
      * 栅格化面积在管线 `_annotate` 按像元数×像元面积写入 stats.json。
    同时 `approx=True` 透传到统计文件、历史与响应，界面据此标注「矩形近似」。
    """
    try:
        x1, y1, x2, y2 = [float(v) for v in list(bbox)[:4]]
    except Exception:
        return None
    if not (x2 > x1 and y2 > y1):
        return None
    ring = [[x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1]]
    gj = {"type": "Polygon", "coordinates": [ring]}
    try:
        # 与首次裁剪（parse_aoi）完全相同的球面多边形面积算法
        geom_area = aoi_geom.polygon_area_km2(gj)
    except Exception:
        geom_area = None
    return {"name": name, "bbox": [x1, y1, x2, y2],
            # 主面积字段改为本次实际几何面积，不再沿用原多边形面积
            "area_km2": geom_area if geom_area is not None else area_km2,
            "area_original_km2": area_km2,
            "area_geometry_km2": geom_area,
            "geojson": gj,
            "all_touched": False, "approx": True}


def _clip_for_history(clip_ctx: dict | None, raw: dict | None) -> dict | None:
    """历史记录里只留边界的说明性参数（名称/面积/外包框），不存几何。
    边界本身是临时入参、不落盘，重跑时按外包矩形近似或重新上传边界。"""
    if not clip_ctx:
        return None
    return {"name": clip_ctx.get("name") or "边界文件",
            "area_km2": clip_ctx.get("area_km2"),
            "area_original_km2": clip_ctx.get("area_original_km2",
                                               clip_ctx.get("area_km2")),
            "area_geometry_km2": clip_ctx.get("area_geometry_km2",
                                               clip_ctx.get("area_km2")),
            "approx": bool(clip_ctx.get("approx", False)),
            "bbox": clip_ctx.get("bbox"),
            "temp": True}


R3_RESULT_SUFFIX = {
    "original": ".tif",
    "class": "_class.tif",
    "preview": "_preview.png",
    "class_preview": "_class.png",
}


def _normalize_result_kind(kind: str | None) -> str:
    k = str(kind or "original").strip().lower()
    if k in ("", "original", "raw", "tif", "primary", "main"):
        return "original"
    if k in ("class", "class_tif", "class-tif", "classification"):
        return "class"
    if k in ("preview", "png", "preview_png"):
        return "preview"
    if k in ("class_preview", "class-preview", "class_png"):
        return "class_preview"
    raise HTTPException(400, f"未知成果类型：{kind}（支持 original/class/preview/class_preview）")


def _load_run_manifest(run_dir: str) -> tuple[dict | None, str | None]:
    """R3-02：读取不可变运行清单并校验清单自身摘要。"""
    mp = os.path.join(run_dir, "manifest.json")
    if not os.path.isfile(mp):
        return None, "缺少不可变清单 manifest.json，无法校验指定版本成果"
    try:
        with open(mp, "r", encoding="utf-8") as f:
            rec = _json.load(f)
    except Exception as e:
        return None, f"不可变清单损坏：{e}"
    man = rec.get("manifest") if isinstance(rec, dict) else None
    files = (man or {}).get("files") if isinstance(man, dict) else None
    if not isinstance(files, list):
        return None, "不可变清单缺少文件清单"
    try:
        exp = hist.manifest_digest(man)
        if rec.get("digest") and exp != rec.get("digest"):
            return None, "不可变清单摘要不一致（清单可能被改动）"
    except Exception:
        pass
    return rec, None


def _resolve_manifest_artifact(run_dir: str, index_name: str, kind: str) -> dict:
    """R3-02：按不可变清单精确取指定类型成果，缺件/摘要失配明确报错且不替代。"""
    if kind not in R3_RESULT_SUFFIX:
        raise HTTPException(400, f"未知成果类型：{kind}")
    rec, err = _load_run_manifest(run_dir)
    if err:
        raise HTTPException(409, f"指定运行版本成果无法校验：{err}")
    # 参数变体目录名带 @hash，清单内文件名用基础入口名；两种都接受
    base_name = str(index_name).split("@", 1)[0]
    expected_rels = {f"{n}{R3_RESULT_SUFFIX[kind]}" for n in (index_name, base_name)}
    items = (rec.get("manifest") or {}).get("files") or []
    item = next((x for x in items
                 if str(x.get("rel", "")).replace("\\", "/") in expected_rels), None)
    if item is None:
        raise HTTPException(
            410, f"该运行版本清单中不存在 {sorted(expected_rels)}（类型：{kind}），拒绝以其他图层替代")
    expected_rel = str(item["rel"]).replace("\\", "/")
    path = os.path.join(run_dir, expected_rel)
    base = os.path.realpath(run_dir)
    try:
        inside = os.path.commonpath([os.path.realpath(path), base]) == base
    except ValueError:
        inside = False
    if not inside:
        raise HTTPException(403, "只能访问运行目录内的成果")
    if not os.path.isfile(path):
        raise HTTPException(
            410, f"指定运行版本缺少 {expected_rel}（类型：{kind}），文件可能已丢失，"
                 f"拒绝以其他图层替代")
    want = str(item.get("sha256") or "")
    if not want:
        raise HTTPException(409, f"不可变清单未记录 {expected_rel} 的摘要，无法确认完整性")
    got = hist._file_sha256(path)
    if got != want:
        raise HTTPException(
            409, f"成果文件 {expected_rel} 与不可变清单摘要不一致"
                 f"（期望 {want[:12]}…，实际 {got[:12]}…），拒绝下载")
    return {"path": path, "rel": expected_rel, "item": item, "manifest": rec,
            "sha256": got, "run_id": rec.get("run_id")}


def _legacy_result_path(d: str, index_name: str, kind: str) -> str:
    """未指定 run_id 时定位当前视图成果；仅接受可证明类型的精确命名映射。"""
    if kind not in R3_RESULT_SUFFIX:
        raise HTTPException(400, f"未知成果类型：{kind}")
    # 参数变体目录名形如 RSEI@abc123，但成果文件名用基础入口名 RSEI.tif /
    # RSEI_preview.png。前端把 result_key（含 @）当 index_name 传接口，
    # 直接拼 f"{index_name}{suffix}" 会找不到文件导致预览 404 破图。
    base_name = str(index_name).split("@", 1)[0]
    candidates = [index_name, base_name]
    for name in candidates:
        exact = os.path.join(d, f"{name}{R3_RESULT_SUFFIX[kind]}")
        if os.path.isfile(exact):
            return exact
    exact = os.path.join(d, f"{base_name}{R3_RESULT_SUFFIX[kind]}")
    # 旧命名只接受 stats.json 中明确标明类型的路径映射（不遍历任意 TIFF）
    sp = os.path.join(d, "stats.json")
    if os.path.isfile(sp):
        try:
            with open(sp, "r", encoding="utf-8") as f:
                st = _json.load(f)
        except Exception:
            st = {}
        key_map = {"original": "tif", "class": "sym_class_tif",
                   "preview": "preview_fs", "class_preview": None}
        k = key_map.get(kind)
        p = st.get(k) if k else None
        if p:
            base = os.path.basename(str(p))
            # 兼容参数变体：stats 里记的是基础名（RSEI_preview.png）
            if base in {f"{n}{R3_RESULT_SUFFIX[kind]}" for n in candidates}:
                cand = os.path.join(d, base)
                if os.path.isfile(cand):
                    return cand
    return ""


def _result_key_dir(scene_id: str, index_name: str, run_id: str | None = None) -> str:
    """定位指数结果目录：支持默认入口名、参数隔离目录（@hash）与不可变运行目录。

    V05：指定 run_id 时严格按不可变运行目录查找（__runs__/<项目>/<运行>/<场景>/<指数>），
    找不到即 404（已归档/被替换也不回退到当前视图或最新版本，避免下载到其他批次成果）。
    未指定 run_id 时保持旧语义：当前视图目录优先，否则取最新修改的匹配目录。
    """
    _safe_comp(scene_id, "场景标识")
    _safe_comp(index_name, "指数名")
    base = results_dir(scene_id)
    direct = os.path.join(base, index_name)
    if run_id:
        _safe_comp(run_id, "运行编号")
        root = get_results_root()
        runs_root = os.path.join(root, "__runs__")
        found = []
        if os.path.isdir(runs_root):
            for proj in sorted(os.listdir(runs_root)):
                rd = os.path.join(runs_root, proj, run_id, os.path.basename(base))
                if not os.path.isdir(rd):
                    rd = os.path.join(runs_root, proj, run_id, scene_id)
                if os.path.isdir(rd):
                    names = sorted(os.listdir(rd))
                    exact = [nm for nm in names if nm == index_name]
                    variant = [nm for nm in names
                               if nm != index_name and nm.split("@")[0] == index_name]
                    for nm in (exact + variant):
                        p = os.path.join(rd, nm)
                        if os.path.isdir(p):
                            found.append(p)
        if found:
            return found[0]
        raise HTTPException(404, f"指定运行版本不存在或已归档：run_id={run_id}，"
                                 f"场景 {scene_id}，指数 {index_name}")
    if os.path.isdir(direct):
        return direct
    candidates = []
    if os.path.isdir(base):
        for nm in os.listdir(base):
            if nm == index_name or nm.split("@")[0] == index_name:
                candidates.append(os.path.join(base, nm))
    if candidates:
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return candidates[0]
    return direct


@app.get("/api/results/{scene_id}")
def api_results(scene_id: str):
    out = []
    _safe_comp(scene_id, "场景标识")
    base = results_dir(scene_id)
    if os.path.isdir(base):
        for idx in sorted(os.listdir(base)):
            if idx == "__runs__" or idx.startswith("__"):
                continue
            p = os.path.join(base, idx, "stats.json")
            if not os.path.exists(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    it = _json.load(f)
            except Exception:
                continue
            # 结果根目录可切换，预览一律走接口，不复用历史里的静态路径
            it["result_key"] = idx
            it["preview"] = result_url(scene_id, idx, "preview")
            if it.get("class_preview"):
                it["class_preview"] = result_url(scene_id, idx, "class")
            it["out_dir"] = os.path.join(base, idx)
            out.append(it)
    return out


@app.get("/api/result-image/{scene_id}/{index_name}/{kind}")
def api_result_image(scene_id: str, index_name: str, kind: str = "preview",
                     run_id: str | None = None):
    """结果预览图（preview=着色预览，class=分级图）——跟随可配置的结果根目录。

    R3-02：指定 run_id 时按不可变清单精确取预览/分级 PNG，缺件明确报错。
    """
    _safe_comp(scene_id, "场景标识")
    _safe_comp(index_name, "指数名")
    if kind == "preview":
        rkind, suffix = "preview", "_preview.png"
    elif kind == "class":
        rkind, suffix = "class_preview", "_class.png"
    else:
        raise HTTPException(404, "未知的图片类型")
    d = _result_key_dir(scene_id, index_name, run_id)
    headers = {"Cache-Control": "no-store"}
    if run_id:
        art = _resolve_manifest_artifact(d, index_name, rkind)
        headers["X-Run-Id"] = str(art.get("run_id") or run_id)
        headers["X-Manifest-Sha256"] = art["sha256"]
        return FileResponse(art["path"], media_type="image/png", headers=headers)
    path = _legacy_result_path(d, index_name, rkind)
    if not path:
        raise HTTPException(404, f"预览图不存在：{index_name}{suffix}")
    return FileResponse(path, media_type="image/png", headers=headers)


@app.get("/api/download-result/{scene_id}/{index_name}")
def api_download_result(scene_id: str, index_name: str, run_id: str | None = None,
                        kind: str = "original"):
    """下载指数成果：original=主指数 GeoTIFF，class=分类 GeoTIFF，preview=预览 PNG。

    R3-02：指定 run_id 时必须按该版本不可变清单精确取件并校验 SHA-256；
    主文件缺失返回 410，绝不以 FVC_class.tif 等其他图层替代主指数。
    """
    _safe_comp(scene_id, "场景标识")
    _safe_comp(index_name, "指数名")
    rkind = _normalize_result_kind(kind)
    d = _result_key_dir(scene_id, index_name, run_id)
    scene = get_scene(scene_id) or {}
    label = str(scene.get("name") or scene_id)
    headers = {}
    if run_id:
        art = _resolve_manifest_artifact(d, index_name, rkind)
        path = art["path"]
        headers["X-Run-Id"] = str(art.get("run_id") or run_id)
        headers["X-Manifest-Sha256"] = art["sha256"]
    else:
        path = _legacy_result_path(d, index_name, rkind)
        if not path:
            missing_name = f"{index_name}{R3_RESULT_SUFFIX[rkind]}"
            raise HTTPException(
                404, f"成果不存在：{missing_name}（类型：{rkind}，未指定版本；"
                     f"拒绝以其他图层替代）")
    suffix = R3_RESULT_SUFFIX[rkind]
    media = "image/png" if suffix.endswith(".png") else "application/octet-stream"
    return FileResponse(path, media_type=media,
                        filename=f"{label}_{index_name}{suffix}", headers=headers)


SYM_SUFFIXES = ("_class.lyrx", "_class.qml", "_class.tif", ".clr",
                "_symbology.json")


@app.get("/api/result-file/{scene_id}/{index_name}/{fname}")
def api_result_file(scene_id: str, index_name: str, fname: str,
                    run_id: str | None = None):
    """下载指数结果目录里的符号化文件（白名单后缀，防路径穿越）。

    R3-02：指定 run_id 时按不可变清单精确取件并校验摘要。
    """
    _safe_comp(scene_id, "场景标识")
    _safe_comp(index_name, "指数名")
    _safe_comp(fname, "文件名")
    if not fname.endswith(SYM_SUFFIXES) or fname[: len(index_name)] != index_name:
        raise HTTPException(400, "不支持的文件类型")
    d = _result_key_dir(scene_id, index_name, run_id)
    if run_id:
        rec, err = _load_run_manifest(d)
        if err:
            raise HTTPException(409, f"指定运行版本成果无法校验：{err}")
        items = (rec.get("manifest") or {}).get("files") or []
        item = next((x for x in items
                     if str(x.get("rel", "")).replace("\\", "/") == fname), None)
        if item is None:
            raise HTTPException(410, f"该运行版本清单中不存在 {fname}")
        path = os.path.join(d, fname)
        base = os.path.realpath(d)
        try:
            inside = os.path.commonpath([os.path.realpath(path), base]) == base
        except ValueError:
            inside = False
        if not inside:
            raise HTTPException(403, "只能访问结果目录内的文件")
        if not os.path.isfile(path):
            raise HTTPException(410, f"指定运行版本缺少 {fname}")
        want = str(item.get("sha256") or "")
        if not want or hist._file_sha256(path) != want:
            raise HTTPException(409, f"{fname} 与不可变清单摘要不一致，拒绝下载")
    else:
        path = os.path.join(d, fname)
        # 用 realpath + commonpath 约束在 index 目录内，防 junction/符号链接逃逸
        base = os.path.realpath(d)
        if os.path.commonpath([os.path.realpath(path), base]) != base:
            raise HTTPException(403, "只能访问结果目录内的文件")
        if not os.path.isfile(path):
            raise HTTPException(404, "文件不存在")
    media = "application/json" if fname.endswith(
        (".lyrx", ".json")) else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=fname)


class RevealIn(BaseModel):
    path: str | None = None
    kind: str = "results"      # results | download


@app.post("/api/reveal")
def api_reveal(r: RevealIn):
    """在系统文件管理器中打开数据目录（仅允许数据根目录范围内）"""
    import subprocess
    import sys

    root = get_results_root() if r.kind != "download" else get_download_root()
    target = os.path.realpath(r.path or root)
    allowed = [os.path.realpath(p) for p in (root, get_results_root(),
                                             get_download_root(), DATA_DIR)]
    if not any(os.path.commonpath([target, a]) == a for a in allowed):
        raise HTTPException(403, "只能打开数据目录范围内的文件夹")
    if not os.path.isdir(target):
        raise HTTPException(404, "目录不存在")
    try:
        if sys.platform.startswith("win"):
            os.startfile(target)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception as e:
        raise HTTPException(500, f"无法打开目录：{e}")
    return {"ok": True, "path": target}


@app.get("/api/summary/latest")
def api_summary_latest():
    """最近一次批处理生成的汇总 CSV（含下载链接）"""
    root = get_results_root()
    files = []
    if os.path.isdir(root):
        for n in os.listdir(root):
            if n.lower().startswith("summary_") and n.lower().endswith(".csv"):
                p = os.path.join(root, n)
                files.append((os.path.getmtime(p), p, n))
    if not files:
        return {"exists": False}
    files.sort(reverse=True)
    _, p, n = files[0]
    return {"exists": True, "name": n, "path": p,
            "url": f"/api/summary/file/{n}",
            "count": len(files)}


@app.get("/api/summary/file/{name}")
def api_summary_file(name: str):
    if not re.match(r"^summary_[\w\-.]+\.csv$", name, re.I):
        raise HTTPException(400, "文件名不合法")
    path = os.path.join(get_results_root(), name)
    if not os.path.exists(path):
        raise HTTPException(404, "汇总表不存在")
    return FileResponse(path, media_type="text/csv", filename=name)


# ---------------- 时序分析与差值 ----------------
def _baseline_fixed_params(index: str, scene_id: str) -> tuple[dict, str]:
    """从基准景已保存的结果里取出可复用的归一化区间 / 干湿边。

    返回 (params, note)。取不到时 params 为空、note 说明原因——不抛出，
    让时序分析继续用逐景模式跑完，但要把原因回报给用户。
    """
    import json as _json
    idx = str(index or "").upper()
    scene = get_scene(scene_id)
    if not scene:
        return {}, f"基准景 {scene_id} 不存在，已按逐景模式计算"
    path = os.path.join(results_base(scene), idx, "stats.json")
    if not os.path.isfile(path):
        return {}, (f"基准景 {scene_id} 尚无 {idx} 结果，请先处理该景再作基准；"
                    "本次按逐景模式计算")
    try:
        with open(path, encoding="utf-8") as f:
            meta = _json.load(f)
    except (OSError, ValueError) as e:
        return {}, f"基准景结果读取失败（{e}），本次按逐景模式计算"

    if idx == "RSEI":
        comp = meta.get("component_norm_range") or {}
        score = meta.get("score_norm_range") or meta.get("pc1_norm_range")
        order = [k for k in ("greenness", "wetness", "dryness", "heat") if k in comp]
        if not order or not score:
            return {}, "基准景结果缺少归一化区间，本次按逐景模式计算"
        return ({"norm_mode": "fixed",
                 "norm_comp_range": [comp[k] for k in order],
                 "norm_score_range": list(score)},
                f"已沿用基准景 {scene_id} 的固定区间（{len(order)} 个分量）")

    if idx == "TVDI":
        dry, wet, ndvi_r = (meta.get("dry_edge_coeff"), meta.get("wet_edge_coeff"),
                            meta.get("ndvi_range"))
        if not (dry and wet and ndvi_r):
            return {}, "基准景结果缺少干湿边系数，本次按逐景拟合"
        return ({"edge_mode": "fixed",
                 "edge_fixed": {"dry": list(dry), "wet": list(wet),
                                "ndvi": list(ndvi_r)}},
                f"已沿用基准景 {scene_id} 的固定干湿边")

    return {}, ""


# ---------------- RS-05：跨期输入统一校验 ----------------
class PeriodCheckError(Exception):
    """跨期输入校验失败（服务端统一口径，携带结构化缺失/日期信息）"""

    def __init__(self, detail: str, *, code: str, missing: list | None = None,
                 extra: dict | None = None):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.extra = {"missing": list(missing or [])}
        if extra:
            self.extra.update(extra)


@app.exception_handler(PeriodCheckError)
async def _period_check_handler(request: Request, exc: PeriodCheckError):
    """统一返回 400：detail 为中文说明（前端直接展示），同时带上 missing 列表"""
    return JSONResponse(status_code=400,
                        content={"detail": exc.detail, "code": exc.code,
                                 **exc.extra})


# 同日不同景口径：同一观测日内的不同景（同卫星相邻轨道/同传感器不同景）
# 只能算同一时相，不能当作两期对比；跨期接口默认拒绝（allow_same_date=False）。
SAME_DATE_POLICY = "same_date_rejected"


def _validate_periods(scene_ids, *, label: str = "跨期分析", min_periods: int = 2,
                      allow_same_date: bool = False) -> dict:
    """RS-05：服务端先核实场景、去重，再检查有效时相数。

    规则（页面与接口同一口径，最终以本函数为准）：
      1. 输入去重，同一场景只计一次；
      2. 逐个核实场景存在，缺失的统一放 `missing` 列表返回；
      3. 每个场景必须带成像日期，否则无法确认时相（`missing_date`）；
      4. 以「日期」为时相：同日不同景属于同一观测日，不能作为不同时相
         （`same_date`，显式策略见 `SAME_DATE_POLICY`）；
      5. 有效时相数 < min_periods 一律拒绝，不生成跨期结论。
    """
    ids = [str(s) for s in (scene_ids or []) if s]
    seen, uniq = set(), []
    for s in ids:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    dups = sorted({s for s in ids if ids.count(s) > 1})
    by_id = {s: get_scene(s) for s in uniq}
    missing = [s for s in uniq if not by_id[s]]
    if len(uniq) < min_periods:
        extra = (f"；另有 {len(missing)} 景不存在：{'、'.join(missing[:5])}"
                 if missing else "")
        raise PeriodCheckError(
            f"{label}至少需要 {min_periods} 个不同时相（去重后仅 {len(uniq)} 景，"
            "同景不能对比）" + extra,
            code="single_scene", missing=missing)
    if missing:
        head = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
        raise PeriodCheckError(
            f"{label}有 {len(missing)} 景不存在或已删除：{head}，请重新选择场景",
            code="missing_scenes", missing=missing)
    dated, undated = [], []
    for s in uniq:
        d = str((by_id[s] or {}).get("date") or "").strip()
        (dated if d else undated).append((d, s) if d else s)
    if undated:
        raise PeriodCheckError(
            f"{label}有 {len(undated)} 景缺少成像日期，无法确认时相："
            + "、".join(undated[:5]), code="missing_date", missing=[],
            extra={"undated": undated})
    dates = sorted({d for d, _ in dated})
    if len(dates) < min_periods and not allow_same_date:
        day_txt = "、".join(dates)
        raise PeriodCheckError(
            f"{label}的有效时相不足：所选场景均属同一观测日（{day_txt}），"
            "同日不同景属于同一时相，不能作为两期对比；请选择不同日期的影像",
            code="same_date", missing=[],
            extra={"dates": dates, "same_date": True,
                   "scenes_by_date": {d: [s for dd, s in dated if dd == d]
                                      for d in dates}})
    return {"scenes": uniq, "by_id": by_id, "dates": dates,
            "ordered": sorted(dated), "duplicates": dups,
            "n_input": len(ids), "n_unique": len(uniq),
            "same_date_policy": SAME_DATE_POLICY}


class SeriesIn(BaseModel):
    scene_ids: list[str]
    index: str
    bbox: list[float] | None = None
    norm: str = "none"        # none | pif | hist（以最早一景为参考做相对辐射归一化）
    clip: dict | None = None  # 可选：{"aoi_id": "..."}，按边界多边形精确裁剪
    # 指数参数，应用到序列内每一景。做 RSEI/TVDI 跨期对比时在此传
    # norm_mode=fixed 与基准景区间（或 edge_mode=fixed），否则各景独立拉伸/拟合，
    # 曲线台阶里混入的是归一化漂移而非地表变化。
    params: dict | None = None
    baseline_scene_id: str | None = None   # 给定则自动从该景结果取基准区间/边线


@app.post("/api/timeseries")
def api_timeseries(q: SeriesIn):
    """多景同一区域指数均值序列（云像元已掩膜）

    norm 给定时，除参考景（最早一景）外，其余各景反射率先线性拉齐到参考景，
    使整条曲线处于同一辐射基准上（消除跨传感器/大气条件差异的台阶）。
    clip 给定时所有景按边界多边形精确裁剪，统计只计边界内像元。
    """
    if len(q.scene_ids) > 24:
        raise HTTPException(400, "一次最多分析 24 景")
    # RS-05：去重 + 核实场景存在 + 有效时相数检查（同日不同景按同一时相拒绝）
    chk = _validate_periods(q.scene_ids, label="时序分析")
    norm = (q.norm or "none").lower()
    # 指数参数：整个序列复用同一套（固定区间/固定干湿边），否则每景独立定标
    series_params = dict(q.params or {})
    baseline_note = ""
    if q.baseline_scene_id:
        derived, baseline_note = _baseline_fixed_params(q.index, q.baseline_scene_id)
        series_params.update(derived)
    bbox = tuple(q.bbox) if q.bbox else None
    clip_ctx = _resolve_clip(q.clip)
    cb = _clip_bbox(clip_ctx)
    if cb:
        # 归一化采样等环节只接受矩形范围，先与请求 bbox 求交
        if bbox:
            x1, y1 = max(bbox[0], cb[0]), max(bbox[1], cb[1])
            x2, y2 = min(bbox[2], cb[2]), min(bbox[3], cb[3])
            if x1 >= x2 or y1 >= y2:
                raise HTTPException(400, "指定的空间范围与边界文件没有交集")
            bbox_eff = (x1, y1, x2, y2)
        else:
            bbox_eff = tuple(cb)
    else:
        bbox_eff = bbox
    ordered = list(chk["ordered"])     # RS-05：已核实存在、去重、按日期升序
    ref = None
    ref_id = ordered[0][1] if ordered else None
    if norm in ("pif", "hist") and ref_id and q.index.upper() != "LST":
        try:
            ref = norm_mod.load_ref(get_scene(ref_id), bbox_eff)
        except Exception as e:
            # 参考景加载失败不应让整条序列失败，退回不做归一化
            logger.warning("时序参考景 %s 加载失败，跳过归一化：%s", ref_id, e)
            ref = None
    out = []
    for _, sid in ordered:
        scene = get_scene(sid)
        if not scene:
            continue
        item = {"scene_id": sid, "date": scene.get("date") or "",
                "name": scene.get("scene_id")}
        adjust = None
        if norm in ("pif", "hist") and sid != ref_id:
            item["reference"] = ref_id
            if q.index.upper() == "LST":
                item["norm_note"] = "LST 不参与反射率归一化"
            else:
                try:
                    info = (norm_mod.fit_against(ref, scene, bbox_eff, norm)
                            if ref else {})
                    adjust = norm_mod.factors(info)
                except Exception as e:
                    logger.warning("场景 %s 归一化失败，按原值统计：%s", sid, e)
                    info, adjust = {}, None
                item["norm"] = {k: v for k, v in (info or {}).items()
                                if k in ("gain_range", "bias_range", "applied",
                                         "strong", "note")}
        try:
            arr, prof = compute_array(sid, q.index, bbox_eff,
                                      series_params or None, None, adjust,
                                      clip=clip_ctx)
        except Exception as e:
            item["error"] = str(e)
            out.append(item)
            continue
        # 统计分母用边界内像元数（未裁剪时回退全幅），避免 clip 外 NoData
        # 稀释 valid_pct；并对云污染/低有效像元的景打质量标记，防止其均值
        # 混入序列造成假台阶
        total_px = prof.get("_total_px")
        st = _stats(arr)
        if total_px:
            valid_px = int(np.isfinite(arr).sum())
            st["valid_pct"] = round(min(valid_px / int(total_px), 1.0) * 100, 1)
        item["stats"] = st
        quality = {}
        if st.get("valid_pct", 100) < 40:
            quality["warning"] = f"有效像元仅 {st.get('valid_pct')}%（<40%），均值可靠性低"
        elif (prof.get("_cloud_pct") or 0) >= 50:
            quality["warning"] = f"云/无效掩膜 {prof['_cloud_pct']}%（≥50%），建议剔除该景"
        if prof.get("_downsampled"):
            quality.setdefault("note", "本次按最大像元数降采样，统计为重采样估算值")
        if quality:
            item["quality"] = quality
        out.append(item)
    if baseline_note and out:
        # 只挂在首项，避免整条序列重复同一句说明
        out[0]["baseline_note"] = baseline_note
    return out


# 大数组统计的内部降采样上限：不改变接口结构，只避免同步计算时内存峰值过高
_STATS_MAX_ELEMENTS = 20_000_000


def _sample_array(arr):
    """超大数组按步长取样（仅用于统计，输出 TIF 仍保持全分辨率）"""
    try:
        n = int(arr.size)
        if n > _STATS_MAX_ELEMENTS:
            step = max(1, int((n / _STATS_MAX_ELEMENTS) ** 0.5) + 1)
            return arr[::step, ::step]
    except Exception:
        pass
    return arr


# 差值「变好/变差」语义极性：这些指数数值升高代表退化（变差），
# 其余（NDVI/FVC/SAVI/EVI/NDWI/RSEI 及未知指数）按「越高越好」处理。
# 注意：此表只影响变好/变差的统计口径与结论文案，不改变差值 TIF 数值与发散色带。
_LOWER_IS_BETTER = {"LST", "TVDI", "BSI"}


def _change_stats(vals, th: float, index: str, nv_full: int, pxkm2: float) -> dict:
    """按指数量纲与极性统计像元级变化构成（变好/稳定/变差）。

    vals: 降采样后的有限差值数组（后期 - 前期）。
    对 higher-better 指数，vals>th 为变好；对 lower-better 指数（LST/TVDI/BSI），
    数值升高代表退化，故 vals<-th 为变好、vals>th 为变差。
    """
    lower = index.upper() in _LOWER_IS_BETTER
    imp_mask = (vals < -th) if lower else (vals > th)
    deg_mask = (vals > th) if lower else (vals < -th)
    imp_pct = round(float(imp_mask.mean()) * 100, 1)
    deg_pct = round(float(deg_mask.mean()) * 100, 1)
    return {
        "improved_pct": imp_pct,
        "degraded_pct": deg_pct,
        "stable_pct": round(100.0 - imp_pct - deg_pct, 1),
        "improved_km2": round(nv_full * pxkm2 * imp_pct / 100.0, 2),
        "degraded_km2": round(nv_full * pxkm2 * deg_pct / 100.0, 2),
        "threshold": th,
        "polarity": "lower_is_better" if lower else "higher_is_better",
    }


def _stats(arr) -> dict:
    import numpy as np
    arr = _sample_array(arr)
    valid = np.isfinite(arr)
    if not valid.any():
        return {"valid_pct": 0.0}
    v = arr[valid]
    p2, p50, p98 = np.percentile(v, [2, 50, 98])
    return {"min": round(float(v.min()), 4), "max": round(float(v.max()), 4),
            "mean": round(float(v.mean()), 4), "std": round(float(v.std()), 4),
            "p2": round(float(p2), 4), "p50": round(float(p50), 4),
            "p98": round(float(p98), 4),
            "valid_pct": round(float(valid.mean() * 100), 1)}


class DiffIn(BaseModel):
    scene_a: str
    scene_b: str
    index: str
    bbox: list[float] | None = None
    norm: str = "none"        # none | pif | hist
    clip: dict | None = None  # 可选：{"aoi_id": "..."}，按边界多边形精确裁剪


@app.post("/api/diff")
def api_diff(q: DiffIn):
    """两期指数差值图（后期 - 前期），存入结果画廊 DIFF 分组

    norm 指定时先把后期反射率线性归一化到前期基准再相减，用于抵消两期之间
    残留的大气差异、太阳高度角与传感器响应差异（避免「假变化」）。
    clip 指定时两期都按边界多边形精确裁剪后再相减，边界外为 NoData。
    """
    # RS-05：服务端统一核实场景存在、去重与有效时相（同日不同景不算两期）
    chk = _validate_periods([q.scene_a, q.scene_b], label="两期差值")
    sa, sb = chk["by_id"][q.scene_a], chk["by_id"][q.scene_b]
    bbox = tuple(q.bbox) if q.bbox else None
    clip_ctx = _resolve_clip(q.clip)
    cb = _clip_bbox(clip_ctx)
    if cb:
        if bbox:
            x1, y1 = max(bbox[0], cb[0]), max(bbox[1], cb[1])
            x2, y2 = min(bbox[2], cb[2]), min(bbox[3], cb[3])
            if x1 >= x2 or y1 >= y2:
                raise HTTPException(400, "指定的空间范围与边界文件没有交集")
            bbox_eff = (x1, y1, x2, y2)
        else:
            bbox_eff = tuple(cb)
    else:
        bbox_eff = bbox
    try:
        diff, profile_b, ninfo = diff_pair(sa, sb, q.index, bbox_eff,
                                           norm=q.norm, clip=clip_ctx)
    except Exception as e:
        raise HTTPException(400, f"计算失败: {e}")

    index_name = f"{q.index.upper()}_DIFF"
    mode_txt = {"none": "未归一化", "pif": "伪不变特征归一化",
                "hist": "直方图匹配归一化"}.get((q.norm or "none").lower(),
                                              "未归一化")
    _lower = q.index.upper() in _LOWER_IS_BETTER
    _polarity_note = ("红色表示变好，蓝色表示变差" if _lower
                      else "红色表示变差，蓝色表示变好")
    note = f"差值 = 后期 - 前期；{_polarity_note}"
    if (q.norm or "none").lower() != "none":
        note += f"；已做{mode_txt}（参考期 {sa.get('date')}）"
    note += _clip_note(clip_ctx)
    pseudo = {"scene_id": "DIFF"}

    # RS-04：像元级变化统计统一走三态口径（可用/无有效像元/计算失败）。
    # 旧实现在异常时回退 zero_change，把"计算失败"误报为"稳定 100%"，
    # 会误导用户得出无变化结论；新实现在不可用时数值置 None 并给出 reason。
    th = {"LST": 1.0, "FVC": 0.05, "TVDI": 0.05}.get(q.index.upper(), 0.02)
    pxkm2 = pixel_area_km2(profile_b)
    try:
        nv_full = int(np.isfinite(diff).sum())
        change = hist.diff_stat_state(diff, th=th, index=q.index, pxkm2=pxkm2,
                                      nv_full=nv_full, lower_is_better=_lower)
        if change["state"] != "available":
            logger.warning("差值统计不可用（%s）：%s", change["state"], change.get("reason"))
    except Exception as e:
        # 兜底：即使状态函数本身异常也不返回零变化，明确标记失败
        logger.exception("差值变化统计失败：%s", e)
        change = {"state": "computation_failed", "state_label": "计算失败",
                  "reason": str(e), "threshold": th,
                  "polarity": "lower_is_better" if _lower else "higher_is_better",
                  "valid_pct": 0.0, "improved_pct": None, "degraded_pct": None,
                  "stable_pct": None, "improved_km2": None, "degraded_km2": None,
                  "directional": False}

    info = save_result(pseudo, index_name, diff, profile_b,
                       extra={"index": index_name, "base_index": q.index.upper(),
                              "scene_a": q.scene_a, "scene_a_date": sa.get("date"),
                              "scene_b": q.scene_b, "scene_b_date": sb.get("date"),
                              "note": note, "normalization": ninfo, "change": change,
                              "clip": ({"name": clip_ctx.get("name"),
                                        "area_km2": clip_ctx.get("area_km2"),
                                        "area_original_km2": clip_ctx.get(
                                            "area_original_km2",
                                            clip_ctx.get("area_km2")),
                                        "area_geometry_km2": clip_ctx.get(
                                            "area_geometry_km2",
                                            clip_ctx.get("area_km2")),
                                        "approx": bool(clip_ctx.get("approx", False)),
                                        "bbox": clip_ctx.get("bbox"),
                                        "temp": True}
                                       if clip_ctx else None)},
                       ramp=DIVERGE_RAMP, symmetric=True)
    return info


# ---------------- 矿山环境监测专题产品 ----------------


def _mining_scope(bbox, clip):
    """矿山专题共用的范围解析：clip 优先并求交（与 timeseries 同口径）"""
    clip_ctx = _resolve_clip(clip)
    cb = _clip_bbox(clip_ctx)
    b = _intersects_bbox_tuple(bbox, cb)
    return b, clip_ctx


def _intersects_bbox_tuple(bbox, cb):
    if cb:
        if bbox:
            x1, y1 = max(bbox[0], cb[0]), max(bbox[1], cb[1])
            x2, y2 = min(bbox[2], cb[2]), min(bbox[3], cb[3])
            if x1 >= x2 or y1 >= y2:
                raise HTTPException(400, "指定的空间范围与边界文件没有交集")
            return (x1, y1, x2, y2)
        return tuple(cb)
    return tuple(bbox) if bbox else None


class MiningSeriesIn(BaseModel):
    scene_ids: list[str]
    bbox: list[float] | None = None
    clip: dict | None = None
    water_th: float = Field(0.0, ge=-0.5, le=0.8)   # 浑浊煤泥水建议 0.1~0.2
    formula: str = "mndwi"


@app.post("/api/mining/tailings-series")
def api_mining_tailings(q: MiningSeriesIn):
    """尾矿库/沉陷积水面积时序：逐景 MNDWI/NDWI 水体像元面积 + 趋势 + CSV"""
    if not q.scene_ids:
        raise HTTPException(400, "请提供场景列表")
    if len(q.scene_ids) > 24:
        raise HTTPException(400, "一次最多分析 24 景")
    # RS-05：跨期输入统一校验（缺景/同景/同日不同景一律不出结论）
    chk = _validate_periods(q.scene_ids, label="尾矿库积水时序")
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
    try:
        out = mining.tailings_series(chk["scenes"], get_scene, bbox, clip_ctx,
                                     water_th=float(q.water_th),
                                     formula=q.formula)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"计算失败: {e}")
    out["note"] = ("水体判据 %s > %.2f；浑浊煤泥水/尾矿库建议 0.1~0.2%s"
                   % (q.formula.upper(), q.water_th, _clip_note(clip_ctx)))
    return out


class MiningBareIn(BaseModel):
    scene_id: str
    bbox: list[float] | None = None
    clip: dict | None = None
    breaks: list[float] | None = None   # 默认 [-0.1, 0.1, 0.3]


@app.post("/api/mining/bare-grade")
def api_mining_bare(q: MiningBareIn):
    """采坑/排土场 BSI 裸土分级面积表"""
    if q.breaks and (len(q.breaks) < 2 or sorted(q.breaks) != list(
            map(float, q.breaks))):
        raise HTTPException(400, "breaks 需为升序且至少 2 个断点")
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
    try:
        out = mining.bare_grade(q.scene_id, bbox, clip_ctx, breaks=q.breaks)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"计算失败: {e}")
    out["note"] += _clip_note(clip_ctx)
    return out


class MiningChangeIn(BaseModel):
    scene_a: str
    scene_b: str
    bbox: list[float] | None = None
    clip: dict | None = None
    th: float = Field(0.03, ge=0.005, le=0.2)
    cross_check: bool = True


@app.post("/api/mining/dump-change")
def api_mining_change(q: MiningChangeIn):
    """排土场变化/复垦改善检测：两期 BSI 差值 + NDVI 交叉验证，输出面积表"""
    # RS-05：两期必须为不同时相（缺景/同景/同日不同景均拒绝）
    chk = _validate_periods([q.scene_a, q.scene_b], label="排土场变化检测")
    a_id, b_id = chk["scenes"][0], chk["scenes"][1]
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
    try:
        out = mining.dump_change(a_id, b_id, bbox, clip_ctx,
                                 th=float(q.th),
                                 cross_check=bool(q.cross_check))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"计算失败: {e}")
    out["note"] += _clip_note(clip_ctx)
    return out


# ---------------- 二期：六大生态系统分类与宏观生态监测 ----------------
@app.get("/api/eco/rules")
def api_eco_rules():
    """返回类别定义、配色、决策树规则与可编辑阈值（前端规则面板）"""
    return eco.rules_payload()


class EcoClassifyIn(BaseModel):
    scene_id: str
    bbox: list[float] | None = None
    clip: dict | None = None
    rules: list[dict] | None = None       # 规则列表（None 用默认决策树）
    overrides: dict | None = None         # 阈值覆盖 {r0c0_th: 值, ...}
    gopts: dict | None = None             # 预处理/掩膜/降采样参数


@app.post("/api/eco/classify")
def api_eco_classify(q: EcoClassifyIn):
    """单景六大生态系统分类：决策树逐像元判定 → 面积统计 → 落盘"""
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
    try:
        out = eco.classify_scene(q.scene_id, bbox, clip_ctx, q.gopts,
                                 None, q.rules, q.overrides)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"生态分类失败: {e}")
    out["note"] = ("知识决策树分类（非样本训练）；阈值为经验值待实地标定，"
                   "已写入 meta 供跨期一致性校验" + _clip_note(clip_ctx))
    return out


class EcoGrowthIn(BaseModel):
    scene_ids: list[str]
    bbox: list[float] | None = None
    clip: dict | None = None
    base_idx: str = "NDVI"


@app.post("/api/eco/growth")
def api_eco_growth(q: EcoGrowthIn):
    """全域植被长势动态：逐景 NDVI 均值 + 区域基线距平 + Mann-Kendall 趋势"""
    if not q.scene_ids:
        raise HTTPException(400, "请提供场景列表")
    if len(q.scene_ids) > 24:
        raise HTTPException(400, "一次最多分析 24 景")
    chk = _validate_periods(q.scene_ids, label="植被长势动态")
    ids = chk["scenes"]
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)

    def codes_lookup(sid):
        """尝试读取已分类结果的编码栅格作为生态掩膜（缺失则用全域）"""
        try:
            import rasterio as _rio
            p = os.path.join(results_dir(sid), "ECO", "ECO.tif")
            if os.path.exists(p):
                with _rio.open(p) as ds:
                    return ds.read(1)
        except Exception:
            pass
        return None

    try:
        lut = {}
        for sid in ids:
            c = codes_lookup(sid)
            if c is not None:
                lut[sid] = c
        out = eco.growth_series(ids, get_scene, lut, bbox, clip_ctx,
                                base_idx=q.base_idx)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"长势动态分析失败: {e}")
    out["note"] = "无气象数据：以全域同期 NDVI 均值为区域基线做距平；距平反映气候波动，非退化归因" + _clip_note(clip_ctx)
    return out


@app.get("/api/eco/report/{scene_id}")
def api_eco_report(scene_id: str):
    """读取某景分类落盘的 eco_meta.json（含阈值快照、类别统计、置信度）"""
    _safe_comp(scene_id, "场景标识")
    base = os.path.join(results_dir(scene_id), "ECO")
    p = os.path.join(base, "eco_meta.json")
    if not os.path.exists(p):
        raise HTTPException(404, "该场景尚无生态分类结果，请先执行分类")
    try:
        with open(p, "r", encoding="utf-8") as f:
            meta = _json.load(f)
    except Exception as e:
        raise HTTPException(400, f"读取分类报告失败: {e}")
    csv = os.path.join(base, "eco_area.csv")
    if os.path.exists(csv):
        meta["csv_url"] = f"/api/eco/file/{scene_id}/eco_area.csv"
    return meta


@app.get("/api/eco/file/{scene_id}/{fname}")
def api_eco_file(scene_id: str, fname: str):
    """下载生态分类的 CSV 报表（白名单文件名，防路径穿越）"""
    _safe_comp(scene_id, "场景标识")
    if fname not in ("eco_area.csv",):
        raise HTTPException(400, "不支持的文件")
    path = os.path.join(results_dir(scene_id), "ECO", fname)
    if not os.path.isfile(path):
        raise HTTPException(404, "文件不存在")
    return FileResponse(path, filename=fname)


# ---------------- 三期/四期：格局演变 / 城镇 / 水域 / 退化 / 耕地 ----------------
class EcoSeriesIn(BaseModel):
    scene_ids: list[str]
    strict: bool = True                   # 季相/规则不一致时拒绝出数
    classes: list[int] | None = None      # 边界变迁关注的类别（默认全部 6 类）
    connectivity: int = Field(4, ge=4, le=8)
    top_n: int = Field(6, ge=1, le=20)


def _eco_validated_ids(q, label: str) -> list[str]:
    """RS-05：生态跨期接口共用的输入校验（去重/核实场景/有效时相数）"""
    return _validate_periods(q.scene_ids, label=label)["scenes"]


def _eco_stack(q_ids: list[str], strict: bool):
    """读取多景 codes 栈，EcoAlignmentError 转 409"""
    try:
        return eco.load_codes_stack(q_ids, strict=strict)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, f"跨期一致性校验未通过: {e}")
    except Exception as e:
        raise HTTPException(400, f"读取分类结果失败: {e}")


@app.get("/api/eco/stack/quality")
def api_eco_stack_quality(scene_ids: str = "", strict: bool = True):
    """跨期预检：网格/规则/季相/传感器一致性，前端计算前先调"""
    ids = [s for s in scene_ids.split(",") if s.strip()]
    if not ids:
        raise HTTPException(400, "请提供 scene_ids（逗号分隔）")
    try:
        stack, profiles, quality = eco.load_codes_stack(ids, strict=strict)
        return {"ok": quality["level"] != "BLOCK", "quality": quality,
                "n_scenes": int(stack.shape[0]) if stack.size else 0}
    except eco.EcoAlignmentError as e:
        return {"ok": False, "quality": {"level": "BLOCK", "reasons": [str(e)],
                "warnings": [], "missing": [], "dates": []}, "n_scenes": 0}


@app.post("/api/eco/transition")
def api_eco_transition(q: EcoSeriesIn):
    """三期：跨期格局演变 + 转移矩阵 + 生态边界变迁"""
    if len(q.scene_ids) < 2:
        raise HTTPException(400, "格局演变至少需要 2 期已分类场景")
    ids = _eco_validated_ids(q, "格局演变")
    stack, profiles, quality = _eco_stack(ids, q.strict)
    try:
        out = eco.landscape_evolution(stack, profiles, quality,
                                      classes=q.classes, connectivity=q.connectivity,
                                      top_n=q.top_n)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"格局演变分析失败: {e}")
    try:
        eco.save_analysis(ids[0], "transition",
                          [[r["from"], r["to"], r["area_km2"]] for r in out["transition"]["top"]],
                          ["转移自", "转移到", "面积_km2"], out["summary"])
    except Exception:
        pass
    out["csv_url"] = f"/api/eco/analysis/{ids[0]}/transition/transition.csv"
    out["note"] = "格局指标经验值待标定；尺度敏感，同分辨率同网格可比；4邻域默认"
    return out


class EcoUrbanIn(BaseModel):
    scene_ids: list[str]
    strict: bool = True
    with_green: bool = False
    bbox: list[float] | None = None
    clip: dict | None = None
    gopts: dict | None = None
    fvc_th: float = Field(0.5, ge=0, le=1)
    ndvi_th: float = Field(0.55, ge=-1, le=1)
    k: int = Field(1, ge=0, le=5)


@app.post("/api/eco/urban")
def api_eco_urban(q: EcoUrbanIn):
    """三期：城镇扩张（UEII/重心迁移）+ 形态 + 全域绿化覆盖"""
    if len(q.scene_ids) < 2:
        raise HTTPException(400, "城镇扩张至少需要 2 期已分类场景")
    ids = _eco_validated_ids(q, "城镇扩张")
    stack, profiles, quality = _eco_stack(ids, q.strict)
    fvc = ndvi = None
    if q.with_green:
        try:
            bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
            fvc, _ = compute_array(ids[-1], "FVC", bbox, None, q.gopts, None, clip_ctx)
            ndvi, _ = compute_array(ids[-1], "NDVI", bbox, None, q.gopts, None, clip_ctx)
        except Exception as e:
            quality.setdefault("warnings", []).append(f"绿化覆盖特征计算失败: {e}")
    try:
        out = eco.analyze_urban(
            codes_a=stack[0], codes_b=stack[-1], profiles=profiles, quality=quality,
            fvc=fvc, ndvi=ndvi,
            green_params={"k": q.k, "fvc_th": q.fvc_th, "ndvi_th": q.ndvi_th} if q.with_green else None)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"城镇扩张分析失败: {e}")
    out["note"] = "城镇判据 NDVI<0.30 在干旱矿区易混裸土/排土场，阈值待标定"
    return out


@app.post("/api/eco/water")
def api_eco_water(q: EcoSeriesIn):
    """三期：水域湿地面积动态 + 水系格局 + 永久/季节水体频次"""
    ids = _eco_validated_ids(q, "水域动态")
    stack, profiles, quality = _eco_stack(ids, q.strict)
    try:
        out = eco.water_dynamics(stack, profiles, quality)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"水域动态分析失败: {e}")
    try:
        eco.save_analysis(ids[0], "water",
                          [[r["date"], r["area_km2"]] for r in out["records"]],
                          ["日期", "水域面积_km2"], out["summary"])
    except Exception:
        pass
    out["csv_url"] = f"/api/eco/analysis/{ids[0]}/water/water.csv"
    out["note"] = "MNDWI/NDWI 跨传感器不可直接比；水位季节波动易误判为面积变化"
    return out


class EcoDegradationIn(BaseModel):
    scene_id: str
    indicators: list[str] = ["sand", "salt", "erosion"]
    bbox: list[float] | None = None
    clip: dict | None = None
    gopts: dict | None = None
    dem_path: str | None = None
    use_eco_mask: bool = True            # 用分类结果掩膜水体/城镇


@app.get("/api/eco/degradation/rules")
def api_eco_degradation_rules():
    return eco.degradation_payload()


@app.post("/api/eco/degradation")
def api_eco_degradation(q: EcoDegradationIn):
    """四期：沙化/盐渍化/侵蚀风险代理指标（非实测非反演）"""
    invalid = [i for i in q.indicators if i not in ("sand", "salt", "erosion")]
    if invalid:
        raise HTTPException(400, f"不支持的指标: {invalid}")
    codes = None
    if q.use_eco_mask and eco.has_codes(q.scene_id):
        codes = eco.load_codes(q.scene_id)[0]
    try:
        bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
        out = eco.assess_degradation(
            q.scene_id, indicators=q.indicators, bbox=bbox, clip=clip_ctx,
            gopts=q.gopts, dem_path=q.dem_path, codes=codes)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"退化指标分析失败: {e}")
    # codes 数组不可 JSON 序列化 → 转统计与落盘
    inds = out["indicators"]
    for name, d in inds.items():
        c = d.pop("codes", None)
        if c is not None:
            try:
                eco.save_analysis(q.scene_id, f"degradation_{name}",
                                  [[x["code"], x["label"], x["area_km2"], x["pct"]] for x in d["classes"]],
                                  ["等级", "标签", "面积_km2", "占比_%"],
                                  {"boundary": d["boundary"], "sensor_mode": out["sensor_mode"]})
                d["csv_url"] = f"/api/eco/analysis/{q.scene_id}/degradation_{name}/degradation_{name}.csv"
            except Exception:
                pass
    return out


@app.post("/api/eco/farmland")
def api_eco_farmland(q: EcoSeriesIn):
    """四期：耕地范围变化 + 季相质量控制"""
    if len(q.scene_ids) < 2:
        raise HTTPException(400, "耕地变化至少需要 2 期已分类场景")
    ids = _eco_validated_ids(q, "耕地变化")
    stack, profiles, quality = _eco_stack(ids, q.strict)
    try:
        out = eco.farmland_dynamics(stack, profiles, quality, strict=q.strict)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"耕地变化分析失败: {e}")
    if out["summary"].get("rejected"):
        return out
    try:
        t = out["transitions"]
        eco.save_analysis(ids[0], "farmland",
                          [[k, v] for k, v in t.items()],
                          ["指标", "值_km2或%"], out["summary"])
    except Exception:
        pass
    out["csv_url"] = f"/api/eco/analysis/{ids[0]}/farmland/farmland.csv"
    out["note"] = "30m 下碎片化为相对量；耕地与草地/撂荒地混淆；季相不一致会产生假变化"
    return out


@app.post("/api/eco/fragmentation")
def api_eco_fragmentation(q: EcoSeriesIn):
    """四期：耕地碎片化序列 + FI 综合指数"""
    ids = _eco_validated_ids(q, "耕地碎片化")
    stack, profiles, quality = _eco_stack(ids, q.strict)
    try:
        out = eco.fragmentation_series(stack, profiles, quality,
                                       connectivity=q.connectivity)
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(400, f"碎片化分析失败: {e}")
    try:
        eco.save_analysis(ids[0], "fragmentation",
                          [[p.get("date") or i, p.get("np"), p.get("pd"),
                            p.get("ed"), p.get("div"), p.get("ai"), p.get("lsi")]
                           for i, p in enumerate(out["periods"])],
                          ["期次", "NP", "PD", "ED", "DIV", "AI", "LSI"],
                          out["index"])
    except Exception:
        pass
    out["csv_url"] = f"/api/eco/analysis/{ids[0]}/fragmentation/fragmentation.csv"
    out["note"] = "FI 以首期为基线(=1)，越大越碎；各分项裁剪[0,2]防极值"
    return out


@app.get("/api/eco/analysis/{scene_id}/{metric}/{fname}")
def api_eco_analysis_file(scene_id: str, metric: str, fname: str):
    """下载三期/四期分析 CSV（metric + 文件名双白名单，防路径穿越）"""
    _safe_comp(scene_id, "场景标识")
    allowed = eco.METRIC_FILES
    if metric not in allowed or fname != allowed[metric]:
        raise HTTPException(400, "不支持的分析文件")
    path = os.path.join(eco.analysis_dir(scene_id, metric), fname)
    if not os.path.isfile(path):
        raise HTTPException(404, "分析文件不存在，请先执行对应分析")
    return FileResponse(path, filename=fname)


# ---------------- 五期：机器学习分类（LightGBM） ----------------
@app.get("/api/eco/ml/status")
def api_eco_ml_status():
    """ML 依赖与激活模型状态；lightgbm 缺失时 HTTP 200 返回 available=false"""
    return eco.ml_status()


class EcoMlTrainIn(BaseModel):
    scene_ids: list[str]
    source: str = "tree"                  # tree 引导 / local 本地标签
    label_path: str | None = None
    params: dict | None = None
    num_boost_round: int = Field(300, ge=10, le=5000)
    min_conf: float = Field(0.7, ge=0.35, le=1.0)
    max_per_class: int = Field(20000, ge=100, le=500000)


def _ml_train_task(scene_ids, source, label_path, params,
                   num_boost_round, min_conf, max_per_class, update):
    """任务适配器：create_task 把 update 作为末尾位置参数追加，这里转交关键字参数"""
    return eco.ml_train(scene_ids, source=source, label_path=label_path,
                        params=params, num_boost_round=num_boost_round,
                        min_conf=min_conf, max_per_class=max_per_class,
                        update=update)


@app.post("/api/eco/ml/train")
def api_eco_ml_train(q: EcoMlTrainIn):
    """异步训练伪标签 LightGBM 模型，返回 task_id（前端轮询 /api/tasks）"""
    if not q.scene_ids:
        raise HTTPException(400, "请提供至少 1 景训练场景")
    if q.source not in ("tree", "local"):
        raise HTTPException(400, "样本来源仅支持 tree / local")
    if q.source == "local" and not q.label_path:
        raise HTTPException(400, "本地标签模式需提供 label_path")
    if not eco.LGB_AVAILABLE:
        raise HTTPException(503, "lightgbm 未安装，无法训练")
    payload = q.model_dump()
    task_id = create_task(
        "eco_ml_train", payload, _ml_train_task, q.scene_ids, q.source,
        q.label_path, q.params, q.num_boost_round, q.min_conf, q.max_per_class)
    return {"task_id": task_id, "msg": "训练已提交，请轮询 /api/tasks"}


@app.get("/api/eco/ml/models")
def api_eco_ml_models():
    """已训练模型列表（版本 / 创建时间 / 样本数 / 验证精度）"""
    return {"active": (eco.ml_active_model() or {}).get("version"),
            "models": eco.ml_list_models()}


class EcoMlActivateIn(BaseModel):
    version: str


@app.post("/api/eco/ml/activate")
def api_eco_ml_activate(q: EcoMlActivateIn):
    """激活指定模型版本为推理默认"""
    _safe_comp(q.version, "模型版本")
    try:
        return eco.ml_set_active(q.version)
    except eco.ml.MLError as e:
        raise HTTPException(404, str(e))


class EcoMlPredictIn(BaseModel):
    scene_id: str
    version: str | None = None
    bbox: list[float] | None = None
    clip: dict | None = None
    gopts: dict | None = None


@app.post("/api/eco/ml/predict")
def api_eco_ml_predict(q: EcoMlPredictIn):
    """对单景执行 ML 分类，结果写 ECO_ML/ 独立目录（不覆盖决策树结果）"""
    if not eco.LGB_AVAILABLE:
        raise HTTPException(503, "lightgbm 未安装，无法推理")
    bbox, clip_ctx = _mining_scope(tuple(q.bbox) if q.bbox else None, q.clip)
    try:
        out = eco.ml_predict(q.scene_id, q.version, bbox, clip_ctx, q.gopts)
    except eco.ml.MLError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"ML 推理失败: {e}")
    out["note"] += _clip_note(clip_ctx)
    return out


class EcoMlCompareIn(BaseModel):
    scene_id: str
    version: str | None = None


@app.post("/api/eco/ml/compare")
def api_eco_ml_compare(q: EcoMlCompareIn):
    """决策树 vs ML 分类对比：一致性 OA/Kappa + 混淆矩阵 + 面积差"""
    try:
        return eco.ml_compare(q.scene_id, q.version)
    except eco.ml.MLError as e:
        raise HTTPException(400, str(e))
    except eco.EcoAlignmentError as e:
        raise HTTPException(409, f"决策树结果缺失或不一致: {e}")
    except Exception as e:
        raise HTTPException(400, f"对比失败: {e}")


# ---------------- 历史记录（下载 / 指数处理） ----------------
@app.get("/api/history")
def api_history(kind: str | None = None, q: str | None = None, limit: int = 120):
    """历史记录列表（含运行时进度对账）"""
    items = hist.list_entries(kind, q, limit)
    # RS-12：看板统计统一口径（业务时区日统计 + 终态成功率）
    # 用全量条目计算 KPI，不受列表 limit/q/kind 筛选影响，避免筛选后统计漂移。
    all_items = hist.list_entries(None, None, 100000)
    return {"items": items, "stats": hist.stats(),
            "dashboard": dashboard_stats.dashboard_payload(all_items)}


@app.get("/api/history/{entry_id}")
def api_history_one(entry_id: str):
    e = hist.get(entry_id)
    if not e:
        raise HTTPException(404, "历史记录不存在")
    return e


def _safe_comp(s: str, what: str = "参数") -> str:
    """校验路径组件：拒绝目录穿越、分隔符、盘符/冒号（Windows 特有漏洞）"""
    s = str(s or "")
    if (not s or s in (".", "..")
            or any(c in s for c in ("/", "\\", "\x00", ":"))
            or any(ord(c) < 32 for c in s)):
        raise HTTPException(400, f"{what}不合法")
    return s


def _allowed_roots() -> list:
    return [os.path.abspath(p) for p in
            (get_results_root(), get_download_root(), DATA_DIR)]


@app.get("/api/history/manifest/{entry_id}")
def api_history_manifest(entry_id: str, page: int = 1, page_size: int = 50):
    """RS-07：分页取回完整产物清单（含总字节/归档提示）。"""
    if page < 1 or page_size < 1 or page_size > 500:
        raise HTTPException(400, "page 与 page_size 须为正数，page_size ≤ 500")
    out = hist.manifest_page(entry_id, page, page_size)
    if out is None:
        raise HTTPException(404, "历史记录不存在")
    return out


@app.get("/api/history/failures/{entry_id}")
def api_history_failures(entry_id: str):
    """RS-03：导出失败子项明细 CSV（Excel 可直接打开）。"""
    text = hist.failures_csv(entry_id)
    if text is None:
        raise HTTPException(404, "历史记录不存在")
    return Response(content=text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="failures_{entry_id}.csv"'})


@app.get("/api/history/{entry_id}/file")
def api_history_file(entry_id: str, i: int = 0):
    """下载历史记录里的产物（按序号取，避免路径穿越）"""
    e = hist.get(entry_id)
    if not e:
        raise HTTPException(404, "历史记录不存在")
    arts = e.get("artifacts") or []
    if i < 0 or i >= len(arts):
        raise HTTPException(404, "产物不存在")
    a = arts[i]
    path = os.path.realpath(a.get("path") or "")
    if a.get("kind") == "dir":
        raise HTTPException(400, "目录请用「打开目录」查看")
    # realpath 解析 junction/符号链接后再做根目录约束
    if not any(os.path.commonpath([path, os.path.realpath(r)]) == os.path.realpath(r)
               for r in _allowed_roots()):
        raise HTTPException(403, "只能下载数据目录范围内的文件")
    if not os.path.isfile(path):
        raise HTTPException(404, "文件已被移动或删除")
    return FileResponse(path, filename=os.path.basename(path))


def _rerun_download(e: dict) -> dict:
    p = e.get("params") or {}
    source, pid = p.get("source"), p.get("product_id")
    if source not in ("sentinel", "landsat") or not pid:
        return {"ok": False, "id": e["id"], "error": "记录缺少数据源或产品标识"}
    fmt = (p.get("format") or get_default_format(source)).lower()
    if fmt not in FORMATS.get(source, {}):
        fmt = get_default_format(source)
    dest = None
    if p.get("dest"):
        try:
            dest = normalize_dir(p["dest"])
        except ValueError:
            dest = None           # 原目录不可用则回落到默认目录
    fn = jobs.download_sentinel if source == "sentinel" else jobs.download_landsat
    payload = dict(p)
    payload.update({"format": fmt, "dest": dest or get_download_root()})
    args = (pid, fmt, dest) if source == "sentinel" else (pid, fmt, dest, p.get("name"))
    task_id = create_task("download", payload, fn, *args)
    hid = hist.add("download", payload, task_id=task_id, rerun_of=e["id"])
    return {"ok": True, "id": e["id"], "task_id": task_id, "history_id": hid,
            "source": source, "product_id": pid, "format": fmt}


def _rerun_process(e: dict) -> dict:
    p = e.get("params") or {}
    indices = [i.upper() for i in (p.get("indices") or [])]
    if not indices:
        return {"ok": False, "id": e["id"], "error": "记录缺少指数"}
    want = [s for s in (p.get("scene_ids") or []) if s]
    alive = [s for s in want if get_scene(s)]
    missing = [s for s in want if s not in alive]
    if not alive:
        return {"ok": False, "id": e["id"],
                "error": "原场景已不存在（可能已删除），请先重新下载影像"}
    gopts, params = _split_options(p.get("options"))
    clip_ctx, note = None, ""
    if p.get("clip"):
        try:
            clip_ctx = _resolve_clip(p["clip"])
        except HTTPException:
            # 边界是临时入参、不落盘，重跑时几何多半已释放：
            # 有外包框就按矩形近似还原，否则退回整幅处理。
            c = p["clip"] if isinstance(p["clip"], dict) else {}
            clip_ctx = _rect_clip(c.get("bbox") or [], (c.get("name") or "边界") + "（矩形近似）",
                                  c.get("area_km2"))
            if clip_ctx:
                note = "原边界为临时文件（不落盘、已释放），本次按边界外包矩形近似裁剪"
                if (clip_ctx.get("area_original_km2") is not None
                        and clip_ctx.get("area_geometry_km2") is not None):
                    note += (f"；原范围面积 {clip_ctx['area_original_km2']} km²，"
                             f"近似矩形几何面积 {clip_ctx['area_geometry_km2']} km²")
            else:
                note = "原边界已释放，本次按整幅处理"
    bbox = tuple(p["bbox"]) if p.get("bbox") else None
    payload = dict(p)
    payload["scene_ids"] = alive
    # RS-09：近似重跑把 approx 与三种面积写进新历史记录，避免沿用原多边形面积
    if clip_ctx and clip_ctx.get("approx"):
        base_clip = dict(p["clip"]) if isinstance(p.get("clip"), dict) else {}
        base_clip.update({
            "approx": True,
            "area_km2": clip_ctx.get("area_geometry_km2"),
            "area_original_km2": clip_ctx.get("area_original_km2"),
            "area_geometry_km2": clip_ctx.get("area_geometry_km2"),
        })
        payload["clip"] = base_clip
        payload["clip_aoi"] = {
            "name": clip_ctx.get("name"), "bbox": clip_ctx.get("bbox"),
            "area_km2": clip_ctx.get("area_geometry_km2"),
            "area_original_km2": clip_ctx.get("area_original_km2"),
            "area_geometry_km2": clip_ctx.get("area_geometry_km2"),
            "approx": True, "temp": True}
    full_scene_retry = bool(p.get("full_scene_retry"))
    task_id = create_task("process", payload, run_indices, alive, indices,
                          bbox, gopts, params, clip_ctx, full_scene_retry)
    hid = hist.add("process", payload, task_id=task_id, rerun_of=e["id"])
    out = {"ok": True, "id": e["id"], "task_id": task_id, "history_id": hid,
           "scenes": alive, "indices": indices}
    if clip_ctx:
        out["clip"] = {
            "name": clip_ctx.get("name"),
            "area_original_km2": clip_ctx.get("area_original_km2",
                                               clip_ctx.get("area_km2")),
            "area_geometry_km2": clip_ctx.get("area_geometry_km2",
                                               clip_ctx.get("area_km2")),
            "approx": bool(clip_ctx.get("approx", False)),
        }
        out["approx"] = bool(clip_ctx.get("approx", False))
    if missing:
        out["missing"] = missing
        out["note"] = (note + "；" if note else "") + f"{len(missing)} 景已删除，已跳过"
    elif note:
        out["note"] = note
    return out


class HistoryRerunIn(BaseModel):
    ids: list[str]


@app.post("/api/history/rerun")
def api_history_rerun(r: HistoryRerunIn):
    """按历史记录重新执行（可多选）"""
    if not r.ids:
        raise HTTPException(400, "请先选择要重跑的记录")
    if len(r.ids) > 30:
        raise HTTPException(400, "一次最多重跑 30 条")
    out = []
    for eid in r.ids:
        e = hist.get(eid)
        if not e:
            out.append({"ok": False, "id": eid, "error": "记录不存在"})
            continue
        try:
            if e.get("kind") == "download":
                out.append(_rerun_download(e))
            elif e.get("kind") == "process":
                out.append(_rerun_process(e))
            else:
                out.append({"ok": False, "id": eid, "error": "不支持重跑该类型"})
        except HTTPException as ex:
            out.append({"ok": False, "id": eid, "error": str(ex.detail)})
        except Exception as ex:
            out.append({"ok": False, "id": eid, "error": f"{type(ex).__name__}: {ex}"})
    ok = sum(1 for x in out if x.get("ok"))
    return {"ok": ok > 0, "started": ok, "failed": len(out) - ok, "items": out}


@app.post("/api/history/{entry_id}/rerun")
def api_history_rerun_one(entry_id: str):
    return api_history_rerun(HistoryRerunIn(ids=[entry_id]))


class HistoryClearIn(BaseModel):
    kind: str | None = None        # download / process / None=全部


@app.post("/api/history/clear")
def api_history_clear(c: HistoryClearIn):
    return {"deleted": hist.clear(c.kind)}


@app.delete("/api/history/{entry_id}")
def api_history_delete(entry_id: str):
    n = hist.remove(entry_id)
    if not n:
        raise HTTPException(404, "历史记录不存在")
    return {"deleted": n}


# ---------------- 定时任务 ----------------
class ScheduleIn(BaseModel):
    name: str = Field("", max_length=120)
    kind: Literal["optical", "lutan", "insar", "project"] = "optical"
    source: Literal["sentinel", "landsat"] = "sentinel"
    bbox: list[float] | None = Field(None, max_length=4)
    days: int = Field(30, ge=1, le=3650)
    max_cloud: float = Field(20, ge=0, le=100)
    min_coverage: float = Field(100, ge=0, le=100)  # 影像范围对边界的最低覆盖度 %，默认 100
    limit: int = Field(10, ge=1, le=100)
    interval_hours: int = Field(24, ge=1, le=720)
    auto_download: bool = False
    auto_indices: list[str] = Field(default_factory=list, max_length=16)
    watch_dir: str | None = None    # 陆探一号 / InSAR 监控目录
    master_id: str | None = None    # InSAR 固定主影像
    insar_opts: dict = Field(default_factory=dict)  # InSAR 处理参数
    # M09-01 周期调度（cycle=interval 沿用 interval_hours）
    cycle: str = Field("interval", max_length=16)
    tz: str = Field("Asia/Shanghai", max_length=64)
    cycle_time: str = Field("02:00", max_length=5)
    cycle_day: int = Field(1, ge=1, le=31)
    cycle_weekday: int = Field(0, ge=0, le=6)
    cycle_month: int = Field(1, ge=1, le=12)
    interval_days: int = Field(7, ge=1, le=366)
    anchor: str | None = None
    catchup: bool = True
    max_catchup: int = Field(3, ge=0, le=100)
    paused: bool = False
    # M09-02 项目级模板快照全链路
    project_id: str | None = None
    template: dict | None = None
    flow_policy: dict = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("auto_indices", mode="before")
    @classmethod
    def _check_indices(cls, v):
        return _validate_index_list(v)

    @field_validator("cycle")
    @classmethod
    def _check_cycle(cls, v):
        if v not in ("interval", "daily", "3day", "weekly", "monthly",
                     "quarterly", "yearly", "custom"):
            raise ValueError(f"未知周期：{v}")
        return v


@app.get("/api/schedules")
def api_schedules():
    return sched.load_schedules()


@app.post("/api/schedules")
def api_add_schedule(s: ScheduleIn):
    d = s.model_dump()
    if (d.get("kind") or "optical") == "project":
        tpl = d.get("template") or {}
        if not d.get("project_id") or not tpl.get("id"):
            raise HTTPException(400, "项目级调度需提供 project_id 与 template.id")
        try:
            from . import templates as _tpl
            _tpl.get_template(tpl["id"], tpl.get("version"))
        except Exception as e:
            raise HTTPException(400, f"模板不存在或不可用：{e}")
    elif (d.get("kind") or "optical") == "optical":
        if not d.get("bbox") or len(d["bbox"]) != 4:
            raise HTTPException(400, "bbox 需为 [minLon, minLat, maxLon, maxLat]")
    return sched.add_schedule(d)


@app.patch("/api/schedules/{sid}")
def api_update_schedule(sid: str, patch: dict):
    # 复用 ScheduleIn 的字段约束校验 patch，避免非法 interval_hours
    # 等裸 dict 值进入调度线程后抛错停摆。
    try:
        allowed = ScheduleIn.model_fields
        unknown = set(patch) - set(allowed)
        if unknown:
            raise ValueError(f"未知字段：{sorted(unknown)}")
        checked = ScheduleIn.model_validate(
            {**ScheduleIn().model_dump(), **patch}).model_dump()
        patch = {k: checked[k] for k in patch}
    except Exception as e:
        raise HTTPException(400, f"定时任务参数不合法：{e}")
    it = sched.update_schedule(sid, patch)
    if not it:
        raise HTTPException(404, "任务不存在")
    return it


@app.delete("/api/schedules/{sid}")
def api_delete_schedule(sid: str):
    if not sched.delete_schedule(sid):
        raise HTTPException(404, "任务不存在")
    return {"ok": True}


@app.post("/api/schedules/preview")
def api_schedule_preview(body: dict):
    """按周期配置预览未来 n 次执行时间（不落盘）。"""
    from . import cycle as _cycle
    try:
        n = max(1, min(int(body.get("n", 3)), 12))
        return {"next": _cycle.preview_next(body, n=n)}
    except Exception as e:
        raise HTTPException(400, f"周期配置非法：{e}")


@app.get("/api/schedules/{sid}/preview")
def api_schedule_preview_one(sid: str, n: int = 3):
    out = sched.preview_schedule(sid, n=n)
    if out is None:
        raise HTTPException(404, "任务不存在")
    return out


@app.post("/api/schedules/{sid}/trigger")
def api_schedule_trigger(sid: str):
    it = sched.trigger_schedule(sid)
    if not it:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "schedule": it}


@app.post("/api/schedules/{sid}/pause")
def api_schedule_pause(sid: str):
    it = sched.pause_schedule(sid)
    if not it:
        raise HTTPException(404, "任务不存在")
    return it


@app.post("/api/schedules/{sid}/resume")
def api_schedule_resume(sid: str):
    it = sched.resume_schedule(sid)
    if not it:
        raise HTTPException(404, "任务不存在")
    return it


# ---------------- M09-02/03/04 自动化运行记录 ----------------
from . import flow as flow_mod                  # noqa: E402
from . import flow_reports as flow_reports_mod  # noqa: E402


@app.get("/api/flow/runs")
def api_flow_runs(project_id: str | None = None, status: str | None = None,
                  period: str | None = None):
    items = flow_mod.list_runs(project_id=project_id, status=status, period=period)
    return {"items": items, "count": len(items)}


@app.post("/api/flow/runs")
def api_flow_create(body: dict):
    """创建并（可选）执行项目级流程运行。

    页面原始载荷：{project_id, period, template:{id}, cycle, force, run}。
    与周期调度共用 flow_config 统一解析项目边界、模板快照、期间窗口与参数；
    缺条件在创建前逐条返回 400（problems），不静默降级。
    显式传入 config 的内部/兼容路径保持原样。
    """
    from . import flow_config
    try:
        if body.get("config"):
            run = flow_mod.create_run(
                body.get("project_id"), body.get("period"), body.get("template"),
                cycle=body.get("cycle", "monthly"),
                boundary_version=body.get("boundary_version"),
                params=body.get("params"), config=body.get("config"),
                policy=body.get("policy"), trigger="manual",
                force=bool(body.get("force")))
        else:
            run, _resolved = flow_config.create_project_flow_run(
                body.get("project_id"), body.get("period"),
                body.get("template") or {"id": body.get("template_id")},
                trigger="manual",
                cycle=body.get("cycle"), source=body.get("source"),
                overrides=body.get("overrides") or {},
                policy=body.get("policy"), force=bool(body.get("force")))
        if body.get("run", True) and run.get("status") == "pending":
            run = flow_mod.run_flow(run["run_id"])
        return run
    except flow_config.FlowConfigError as e:
        raise HTTPException(400, detail={"message": str(e), "problems": e.problems})
    except flow_mod.FlowError as e:
        raise HTTPException(400, str(e))


@app.get("/api/flow/runs/{run_id}")
def api_flow_get(run_id: str):
    try:
        return flow_mod.get_run_view(run_id)
    except flow_mod.FlowError as e:
        raise HTTPException(404, str(e))


@app.get("/api/flow/runs/{run_id}/rows")
def api_flow_rows(run_id: str):
    try:
        return {"run_id": run_id, "rows": flow_mod.run_rows(run_id)}
    except flow_mod.FlowError as e:
        raise HTTPException(404, str(e))


@app.post("/api/flow/runs/{run_id}/resume")
def api_flow_resume(run_id: str):
    try:
        return flow_mod.resume_run(run_id)
    except flow_mod.FlowError as e:
        raise HTTPException(404, str(e))


@app.post("/api/flow/runs/{run_id}/retry")
def api_flow_retry(run_id: str):
    try:
        return flow_mod.retry_run(run_id)
    except flow_mod.FlowError as e:
        raise HTTPException(404, str(e))


@app.post("/api/flow/runs/{run_id}/cancel")
def api_flow_cancel(run_id: str):
    try:
        return flow_mod.cancel_run(run_id)
    except flow_mod.FlowError as e:
        raise HTTPException(404, str(e))


@app.post("/api/flow/export")
def api_flow_export(body: dict | None = None):
    body = body or {}
    out_dir = body.get("out_dir") or os.path.join(get_results_root(), "flow_exports")
    return flow_mod.export_runs(project_id=body.get("project_id"), out_dir=out_dir)


@app.get("/api/flow/projects/{project_id}/status")
def api_flow_project_status(project_id: str):
    return flow_mod.project_flow_status(project_id)


# ---------------- M09-05 报告两版（待复核 / 确认） ----------------
@app.get("/api/reports")
def api_reports_list(project_id: str | None = None, period: str | None = None,
                     status: str | None = None):
    items = flow_reports_mod.list_reports(project_id=project_id, period=period,
                                          status=status)
    return {"items": items, "count": len(items)}


@app.post("/api/reports/drafts")
def api_reports_create_draft(body: dict):
    try:
        return flow_reports_mod.create_draft(
            body.get("project_id"), body.get("period"), body.get("payload") or {},
            run_id=body.get("run_id"), template=body.get("template"),
            note=body.get("note", ""))
    except flow_reports_mod.ReportError as e:
        raise HTTPException(400, str(e))


@app.get("/api/reports/diff")
def api_reports_diff(a: str, b: str):
    try:
        return flow_reports_mod.diff_reports(a, b)
    except flow_reports_mod.ReportError as e:
        raise HTTPException(404, str(e))


@app.get("/api/reports/{report_id}")
def api_report_get(report_id: str):
    try:
        return flow_reports_mod.get_report(report_id)
    except flow_reports_mod.ReportError as e:
        raise HTTPException(404, str(e))


@app.post("/api/reports/{report_id}/confirm")
def api_report_confirm(report_id: str, body: dict | None = None):
    body = body or {}
    try:
        return flow_reports_mod.confirm(report_id, reviewer=body.get("reviewer", ""),
                                        note=body.get("note", ""))
    except flow_reports_mod.ReportError as e:
        raise HTTPException(400, str(e))


# ---------------- 任务 ----------------
@app.get("/api/tasks")
def api_tasks():
    return list_tasks()


@app.get("/api/tasks/{task_id}")
def api_task(task_id: str):
    t = get_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    return t


@app.post("/api/tasks/{task_id}/cancel")
def api_task_cancel(task_id: str):
    if not get_task(task_id):
        raise HTTPException(404, "任务不存在")
    ok = request_cancel(task_id)
    return {"ok": ok, "msg": "" if ok else "任务不在运行中，无法取消"}


@app.post("/api/tasks/{task_id}/retry")
def api_task_retry(task_id: str):
    t = get_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    if t["status"] not in ("failed", "cancelled", "interrupted"):
        raise HTTPException(400, "仅失败、已取消或中断的任务可重试")
    if t.get("kind") == "insar_download":
        raise HTTPException(400, "订单链接自动下载已下线，请改用「InSAR 形变」页的产品 ZIP/目录导入")
    new_id = retry_task(task_id)
    if not new_id:
        raise HTTPException(500, "任务信息丢失，无法重试")
    if t.get("kind") in ("download", "process"):
        hist.add(t["kind"], t.get("payload") or {}, task_id=new_id,
                 retried_from=task_id)
    return {"task_id": new_id}


@app.post("/api/tasks/{task_id}/retry-full-scene")
def api_task_retry_full_scene(task_id: str):
    """整景重试：保留失败任务的场景/指数/边界，切换为整景模式重跑。

    整景模式下计算期只应用云掩膜、不并入边界掩膜，整景算完再按边界裁剪输出；
    若边界内无有效像元会自动关闭云掩膜兜底，兜底后仍无则给出确诊提示。
    """
    t = get_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    if t["status"] not in ("failed", "cancelled", "interrupted"):
        raise HTTPException(400, "仅失败、已取消或中断的任务可整景重试")
    if t.get("kind") != "process":
        raise HTTPException(400, "仅指数处理任务支持整景重试")
    new_id = retry_task(task_id, full_scene_retry=True)
    if not new_id:
        raise HTTPException(500, "任务信息丢失，无法整景重试")
    payload = copy.deepcopy(t.get("payload") or {})
    payload["full_scene_retry"] = True
    hist.add("process", payload, task_id=new_id, retried_from=task_id)
    return {"task_id": new_id}


# ---------------- 任务工厂：进程重启后按 payload 重建作业（用于 retry） ----------------
def _rebuild_download(payload: dict):
    source = payload.get("source")
    pid = payload.get("product_id")
    fmt = payload.get("format") or get_default_format(source)
    dest = payload.get("dest")
    if source == "sentinel":
        return jobs.download_sentinel, (pid, fmt, dest)
    if source == "landsat":
        return jobs.download_landsat, (pid, fmt, dest, payload.get("name"))
    raise ValueError(f"不支持的下载来源：{source}")


def _rebuild_insar(payload: dict):
    return insar_mod.run_pair, (payload.get("master"), payload.get("slave"),
                                payload.get("options") or {})


def _rebuild_insar_sbas(payload: dict):
    ids = [s for s in (payload.get("scene_ids") or []) if s]
    if len(ids) < 3:
        raise ValueError("SBAS 任务参数不足，无法重建")
    return insar_sbas_mod.run_sbas, (ids, payload.get("options") or {})


def _rebuild_process(payload: dict):
    ids = [s for s in (payload.get("scene_ids") or []) if s]
    indices = [i for i in (payload.get("indices") or []) if i]
    if not ids or not indices:
        raise ValueError("任务参数不足，无法重建指数处理")
    gopts, params = _split_options(payload.get("options"))
    bbox = tuple(payload["bbox"]) if payload.get("bbox") else None
    clip = None
    if payload.get("clip"):
        try:
            clip = _resolve_clip(payload["clip"])
        except Exception:
            clip = None            # 临时边界重启后已释放，退回整幅处理
    full_scene_retry = bool(payload.get("full_scene_retry"))
    return run_indices, (ids, indices, bbox, gopts, params, clip,
                         full_scene_retry)


def _rebuild_ml(payload: dict):
    return _ml_train_task, (payload.get("scene_ids"), payload.get("source"),
                            payload.get("label_path"), payload.get("params"),
                            payload.get("num_boost_round", 300),
                            payload.get("min_conf", 0.7),
                            payload.get("max_per_class", 20000))


# ---------------- 建筑物识别（SAM 出几何 + 光谱出语义 → Shapefile） ----------------
class BuildingsIn(BaseModel):
    scene_id: str | None = None
    scene_ids: list[str] | None = None
    bbox: list[float] | None = Field(None, max_length=4)
    options: dict | None = None       # 全局读取选项（掩膜等）
    params: dict | None = None        # 提取参数，见 /api/buildings/params
    clip: dict | None = None          # 可选：按边界多边形裁剪


@app.get("/api/buildings/params")
def api_buildings_params():
    """提取参数默认值、分辨率门槛与 SHP 字段表（前端面板由此驱动）"""
    return buildings.params_payload()


# ---------------- 单文件多波段影像导入（GF-2 PMS / 无人机正射） ----------------
# 为什么不让用户去「检索下载」页走既有上传：那条通道要求「一波段一文件」且靠
# 文件名推断波段，而多波段 GeoTIFF 的文件名里没有任何波段标记，必然注册失败。
def _import_tmp_root() -> str:
    from .config import DATA_DIR
    p = os.path.join(DATA_DIR, "_import_tmp")
    os.makedirs(p, exist_ok=True)
    return p


def _token_dir(token: str) -> str:
    if not re.match(r"^[0-9a-f]{16,64}$", token or ""):
        raise HTTPException(400, "上传标识不合法")
    p = os.path.join(_import_tmp_root(), token)
    if not os.path.isdir(p):
        raise HTTPException(404, "上传已过期，请重新选择影像")
    return p


def _purge_import_tmp(days: int = 7) -> None:
    """清理过期上传缓存，避免大影像长期占盘"""
    root = _import_tmp_root()
    cutoff = time.time() - days * 86400
    for name in os.listdir(root):
        d = os.path.join(root, name)
        try:
            if os.path.isdir(d) and os.path.getmtime(d) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            continue


@app.post("/api/buildings/probe-tif")
async def api_buildings_probe_tif(file: UploadFile = File(...)):
    """上传多波段影像并探测波段：先让用户确认波段顺序，再正式导入。

    不做「直接导入」是因为波段顺序猜错会让红蓝互换、NDVI 完全失真，
    而单文件动辄上 GB，重新上传代价太高 —— 所以先落临时目录换 token，
    用户确认顺序后用同一 token 导入，无需二次上传。
    """
    name = os.path.basename(file.filename or "")
    if not name.lower().endswith((".tif", ".tiff")):
        raise HTTPException(400, f"{name} 不是 TIF 文件，仅支持 .tif/.tiff")
    _purge_import_tmp()
    token = secrets.token_hex(16)
    d = os.path.join(_import_tmp_root(), token)
    os.makedirs(d, exist_ok=True)
    src = os.path.join(d, "src.tif")
    try:
        with open(src, "wb") as fout:
            while chunk := await file.read(16 * 1024 * 1024):
                fout.write(chunk)
        info = importer.probe(src)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, f"{name} 读取失败：{e}")
    return {"token": token, "filename": name, "probe": info}


class BuildingsImportIn(BaseModel):
    token: str
    band_order: str | None = None      # bgrn / rgb / rgba / bgr / nrg
    name: str | None = None
    date: str | None = None
    scene_id: str | None = None


@app.post("/api/buildings/import-tif")
def api_buildings_import_tif(p: BuildingsImportIn):
    """按指定波段顺序把临时上传的影像拆波段并注册为场景"""
    d = _token_dir(p.token)
    src = os.path.join(d, "src.tif")
    if not os.path.isfile(src):
        raise HTTPException(404, "上传已过期，请重新选择影像")
    if p.scene_id:
        _safe_comp(p.scene_id, "场景标识")
    try:
        res = importer.import_tif(
            src, name=p.name or "imported.tif", band_order=p.band_order,
            date=p.date, scene_id=p.scene_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"导入失败：{e}")
    res["preview_url"] = (f"/api/buildings/preview/{res['scene_id']}"
                          if res.get("preview") else None)
    return res


@app.get("/api/buildings/preview/{scene_id}")
def api_buildings_preview(scene_id: str):
    """真彩色预览：波段顺序选错时，用户看一眼颜色就能发现"""
    _safe_comp(scene_id, "场景标识")
    from .config import UPLOAD_DIR
    p = os.path.join(UPLOAD_DIR, scene_id, "preview_rgb.png")
    if not os.path.isfile(p):
        raise HTTPException(404, "该场景没有导入预览图")
    return FileResponse(p, media_type="image/png")


@app.get("/api/buildings/scene-info/{scene_id}")
def api_buildings_scene_info(scene_id: str):
    """单景地面分辨率预检：让用户在提交前就知道这景能不能出单体建筑"""
    _safe_comp(scene_id, "场景标识")
    try:
        return buildings.scene_resolution(scene_id)
    except RuntimeError as e:
        raise HTTPException(404, str(e))


@app.post("/api/buildings/extract")
def api_buildings_extract(p: BuildingsIn):
    """提交建筑提取任务：CPU 上按块跑 SAM，耗时随框选范围线性增长"""
    ids = [s for s in ([p.scene_id] if p.scene_id else []) + (p.scene_ids or []) if s]
    if not ids:
        raise HTTPException(400, "请先选择一个场景")
    if len(set(ids)) > 1:
        # 建筑成果是单景矢量，多景同时跑会产出互相覆盖的同名 SHP
        raise HTTPException(400, "建筑提取一次只支持一景，请逐个场景执行")
    sid = ids[0]
    if not get_scene(sid):
        raise HTTPException(404, "场景不存在或已被删除")
    gopts, _ = _split_options(p.options)
    clip_ctx = _resolve_clip(p.clip)
    params = buildings.clean_params(p.params)
    # 提交前先用原始分辨率拦一道：分辨率不足时任务注定失败，没必要占一个
    # 任务位并往历史里塞一条失败记录。任务内还有一道同样的守卫（防降采样）。
    pre = buildings.scene_resolution(sid)
    if pre.get("quality") == "coarse" and not params["allow_coarse"]:
        raise HTTPException(400, pre["message"])
    payload = {"scene_ids": [sid], "bbox": p.bbox, "options": p.options,
               "params": params, "clip": _clip_for_history(clip_ctx, p.clip)}
    task_id = create_task("buildings", payload, buildings.run_buildings, sid,
                          tuple(p.bbox) if p.bbox else None, gopts, params, clip_ctx)
    entry_id = hist.add("buildings", payload, task_id=task_id)
    return {"task_id": task_id, "scene_id": sid, "params": params,
            "history_id": entry_id}


@app.get("/api/buildings/result/{scene_id}")
def api_buildings_result(scene_id: str):
    """上次提取结果（含 GeoJSON 要素，供地图直接叠加）"""
    _safe_comp(scene_id, "场景标识")
    scene = get_scene(scene_id)
    if not scene:
        raise HTTPException(404, "场景不存在")
    d = os.path.join(results_base(scene), "BUILDINGS")
    rj = os.path.join(d, "buildings.json")
    gj = os.path.join(d, "buildings.geojson")
    if not os.path.exists(rj):
        return {"result": None}
    with open(rj, encoding="utf-8") as f:
        info = _json.load(f)
    feats = []
    if os.path.exists(gj):
        try:
            with open(gj, encoding="utf-8") as f:
                feats = (_json.load(f) or {}).get("features") or []
        except Exception:
            feats = []
    info["features"] = feats
    return {"result": info}


@app.get("/api/buildings/download/{scene_id}")
def api_buildings_download(scene_id: str):
    """下载 SHP 包（shp/shx/dbf/prj/cpg + geojson）"""
    _safe_comp(scene_id, "场景标识")
    scene = get_scene(scene_id)
    if not scene:
        raise HTTPException(404, "场景不存在")
    zp = os.path.join(results_base(scene), "BUILDINGS", "buildings.zip")
    if not os.path.exists(zp):
        raise HTTPException(404, "还没有提取结果，请先执行一次建筑提取")
    stem = re.sub(r"[^\w.\-]+", "_", str(scene.get("name") or scene_id))[:48]
    return FileResponse(zp, media_type="application/zip",
                        filename=f"buildings_{stem}.zip")


def _rebuild_buildings(payload: dict):
    ids = [s for s in (payload.get("scene_ids") or []) if s]
    if not ids:
        raise ValueError("任务参数不足，无法重建建筑提取")
    gopts, _ = _split_options(payload.get("options"))
    params = buildings.clean_params(payload.get("params"))
    bbox = tuple(payload["bbox"]) if payload.get("bbox") else None
    clip = None
    if payload.get("clip"):
        try:
            clip = _resolve_clip(payload["clip"])
        except Exception:
            clip = None
    return buildings.run_buildings, (ids[0], bbox, gopts, params, clip)


for _kind, _factory in (("download", _rebuild_download),
                        ("insar", _rebuild_insar),
                        ("insar_sbas", _rebuild_insar_sbas),
                        ("process", _rebuild_process),
                        ("buildings", _rebuild_buildings),
                        ("eco_ml_train", _rebuild_ml)):
    register_task_factory(_kind, _factory)


# ============================================================================
# V1.3 / V1.5 / V1.6 业务路由集成（主代理独占 app.py）
#   M01 项目与边界分区   -> projects.py
#   M02 智能选景         -> selection.py + coverage.py
#   M06-M08 矿山业务     -> mining.py 门面（mine_stats / mine_patches / mine_reclamation）
#   M10 制图/报告/归档   -> reporting.py
# 各模块只暴露可调用函数，路由与入参校验统一在本区块，不改实现模块内部。
# ============================================================================
from . import projects as projects_mod          # noqa: E402
from . import selection as selection_mod        # noqa: E402
from . import reporting as reporting_mod        # noqa: E402
from . import mine_stats as mine_stats_mod      # noqa: E402
from . import mine_patches as mine_patches_mod  # noqa: E402
from .indices import geom as grid_geom          # noqa: E402


def _proj_err(e: Exception) -> HTTPException:
    """项目/选景模块的业务异常统一转 400，保留原始中文原因。"""
    return HTTPException(400, str(e))


# ---------------- M01 项目管理 ----------------
@app.get("/api/projects")
def api_projects(include_archived: bool = False, search: str = ""):
    return {"items": projects_mod.list_projects(include_archived, search),
            "active_project_id": projects_mod.active_project_id()}


@app.post("/api/projects")
def api_project_create(fields: dict):
    try:
        return projects_mod.create_project(fields)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/projects/active")
def api_project_active():
    return projects_mod.get_active_project() or {}


@app.get("/api/projects/{project_id}")
def api_project_get(project_id: str):
    p = projects_mod.get_project(project_id)
    if not p:
        raise HTTPException(404, "项目不存在")
    return p


@app.patch("/api/projects/{project_id}")
def api_project_update(project_id: str, patch: dict):
    try:
        return projects_mod.update_project(project_id, patch)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.delete("/api/projects/{project_id}")
def api_project_delete(project_id: str):
    """删除前必须先看影响清单（前端先调 /impact 再二次确认）。"""
    try:
        return projects_mod.delete_project(project_id)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/projects/{project_id}/impact")
def api_project_impact(project_id: str):
    """M01-04：删除/归档前列明受影响对象，不修改任何数据。"""
    return projects_mod.project_impact(project_id)


@app.post("/api/projects/{project_id}/copy")
def api_project_copy(project_id: str, body: dict):
    try:
        return projects_mod.copy_project(project_id, body.get("number"),
                                         body.get("name"))
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.post("/api/projects/{project_id}/archive")
def api_project_archive(project_id: str):
    try:
        return projects_mod.archive_project(project_id)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.post("/api/projects/{project_id}/restore")
def api_project_restore(project_id: str):
    try:
        return projects_mod.restore_project(project_id)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.post("/api/projects/{project_id}/switch")
def api_project_switch(project_id: str):
    try:
        return projects_mod.switch_project(project_id)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/projects/{project_id}/summary")
def api_project_summary(project_id: str):
    """M01-05 项目首页聚合：边界/分区/场景/任务状态。"""
    try:
        return projects_mod.project_summary(project_id)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/projects/{project_id}/boundaries")
def api_boundaries(project_id: str, kind: str | None = None):
    return {"items": projects_mod.list_boundaries(project_id, kind),
            "kinds": list(projects_mod.BOUNDARY_KINDS)}


@app.post("/api/projects/{project_id}/boundaries")
def api_boundary_add(project_id: str, body: dict):
    """M01-02：四类边界；approximate=True 时只存外包框并显式标记。"""
    try:
        return projects_mod.add_boundary(
            project_id, body.get("kind"), body.get("geojson"),
            name=body.get("name"), buffer_m=body.get("buffer_m"),
            effective_date=body.get("effective_date"),
            approximate=bool(body.get("approximate")), crs=body.get("crs"))
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.post("/api/projects/{project_id}/boundaries/import")
async def api_boundary_import(project_id: str, file: UploadFile = File(...),
                              kind: str = "monitoring", crs: str | None = None,
                              name: str | None = None,
                              effective_date: str | None = None):
    """M01-02：SHP/ZIP/GeoJSON/KML 导入。解析失败必须报错，不静默当成空边界。"""
    data = await file.read()
    try:
        parsed = projects_mod.parse_boundary_file(data, file.filename or "boundary", crs)
        # parse_boundary_file 返回的是包装字典 {geojson, bbox, area_km2, ...}，
        # add_boundary 需要的是裸 GeoJSON。此前直接传整个包装字典，导致
        # normalize_geojson 见不到 type 字段而误报「GeoJSON 结构不合法」。
        gj = parsed["geojson"]
    except Exception as e:
        raise HTTPException(400, f"边界文件解析失败：{e}")
    try:
        return projects_mod.add_boundary(project_id, kind, gj, name=name,
                                         effective_date=effective_date, crs=crs)
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/projects/{project_id}/zones")
def api_zones(project_id: str, active_only: bool = True):
    return {"items": projects_mod.list_zones(project_id, active_only),
            "types": list(projects_mod.ZONE_TYPES)}


@app.post("/api/projects/{project_id}/zones")
def api_zone_add(project_id: str, body: dict):
    try:
        return projects_mod.add_zone(
            project_id, body.get("type"), body.get("geojson"),
            name=body.get("name"), effective_date=body.get("effective_date"),
            approximate=bool(body.get("approximate")), crs=body.get("crs"))
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.put("/api/zones/{zone_id}")
def api_zone_update(zone_id: str, body: dict):
    """M01-03：更新分区边界追加新版本，旧版本保留供历史任务加载。"""
    try:
        return projects_mod.update_zone_boundary(
            zone_id, body.get("geojson"),
            effective_date=body.get("effective_date"), crs=body.get("crs"))
    except projects_mod.ProjectError as e:
        raise _proj_err(e)


@app.get("/api/zones/{zone_id}")
def api_zone_get(zone_id: str, version: int | None = None):
    z = projects_mod.get_zone_version(zone_id, version)
    if not z:
        raise HTTPException(404, "分区或该版本不存在")
    return z


@app.get("/api/zones/{zone_id}/versions")
def api_zone_versions(zone_id: str):
    return {"items": projects_mod.list_zone_versions(zone_id)}


# ---------------- M02 智能选景 ----------------
@app.get("/api/selection/config")
def api_selection_config():
    cfg = selection_mod.load_scoring_config()
    return {"config": cfg, "weights": selection_mod.DEFAULT_WEIGHTS,
            "labels": selection_mod.ITEM_LABELS}


@app.put("/api/selection/config")
def api_selection_config_save(patch: dict):
    try:
        return selection_mod.save_scoring_config(patch)
    except Exception as e:
        raise _proj_err(e)


@app.post("/api/selection/validate-window")
def api_selection_validate_window(body: dict):
    """M02-05：统一日期校验。归档不得晚于项目本地今天；未来计划可存不可提前下载。"""
    project_id = body.get("project_id")
    today = (projects_mod.local_today(project_id) if project_id
             else _date.today())
    try:
        if body.get("plan"):
            return selection_mod.validate_future_plan(
                body.get("start"), body.get("end"), today,
                window_days=int(body.get("window_days", 30)))
        d1, d2 = selection_mod.validate_archive_window(
            body.get("start"), body.get("end"), today)
        return {"start": d1.isoformat(), "end": d2.isoformat(),
                "local_today": today.isoformat()}
    except Exception as e:
        raise _proj_err(e)


@app.post("/api/selection/period")
def api_selection_period(body: dict):
    """M02-04：日/月/季/年/跨年同期 -> 检索窗口。"""
    project_id = body.get("project_id")
    today = (projects_mod.local_today(project_id) if project_id
             else _date.today())
    try:
        return selection_mod.period_to_window(body.get("period") or {}, today,
                                              body.get("historical"))
    except Exception as e:
        raise _proj_err(e)


@app.post("/api/selection/prescreen")
def api_selection_prescreen(body: dict):
    """M02-02 第一步：按足迹元数据初筛，返回保留项与逐条拒绝原因。"""
    kept, rejected = selection_mod.prescreen(body.get("candidates") or [],
                                             body.get("config"))
    return {"kept": kept,
            "rejected": [{"candidate": c, "reason": r} for c, r in rejected]}


@app.post("/api/selection/quality")
def api_selection_quality(body: dict):
    """M02-02 第二步：真实矿界内的质量波段复核（不是整景云量）。"""
    try:
        return selection_mod.mine_boundary_quality(
            body.get("raster_path"), body.get("geojson"),
            kind=body.get("kind", "scl"),
            geojson_crs=body.get("geojson_crs", "EPSG:4326"))
    except Exception as e:
        raise _proj_err(e)


@app.post("/api/selection/rank")
def api_selection_rank(body: dict):
    """M02-03：可配置评分 + 候选对照 + 逐项得分 + 拒绝原因，顺序稳定。"""
    return {"items": selection_mod.rank_candidates(
        body.get("candidates") or [], body.get("config"), body.get("ctx"))}


@app.post("/api/selection/override")
def api_selection_override(body: dict):
    """M02-03：人工指定，强制写理由并留痕。"""
    if not str(body.get("reason") or "").strip():
        raise HTTPException(400, "人工指定必须填写理由")
    return selection_mod.apply_manual_override(
        body.get("product_id"), body.get("reason"), body.get("rank"),
        operator=body.get("operator", "user"))


@app.get("/api/selection/overrides")
def api_selection_overrides(product_id: str | None = None):
    return {"current": selection_mod.list_overrides(),
            "history": selection_mod.override_history(product_id)}


@app.post("/api/selection/combine")
def api_selection_combine(body: dict):
    """M02-04：多景组合覆盖，按并集去重计面积。"""
    try:
        return selection_mod.combine_tiles(body.get("tiles") or [])
    except Exception as e:
        raise _proj_err(e)


@app.post("/api/selection/paginate")
def api_selection_paginate(body: dict):
    return selection_mod.paginate(body.get("items") or [],
                                  int(body.get("page", 1)),
                                  int(body.get("page_size", 20)))


# ---------------- M03 按需下载与拼接 ----------------
@app.post("/api/download/plan")
def api_download_plan(body: dict):
    """M03-01：下载前清单——必要/已缓存/缺失/需更新 + 体积/剩余空间/通道/分辨率。

    缓存范围不足以覆盖本次请求时标记为「需补齐」，小范围缓存不得误当全景。
    """
    indices = body.get("indices") or []
    if not indices:
        raise HTTPException(400, "indices 必填")
    try:
        return jobs.build_asset_plan(
            indices, body.get("product") or {}, cached=jobs.cache_all(),
            version=body.get("version", "L2A"),
            quality_kind=body.get("quality_kind", "scl"),
            dest_root=body.get("dest_root"), fmt=body.get("fmt", "bands"),
            params=body.get("params"))
    except Exception as e:
        raise HTTPException(400, f"下载清单生成失败：{e}")


@app.get("/api/download/cache")
def api_download_cache():
    """M03-03：资产缓存去重索引（来源/产品/处理版本/波段/分辨率/范围/校验）。"""
    return {"items": jobs.cache_all()}


@app.post("/api/download/cache/verify")
def api_download_cache_verify(body: dict):
    key = body.get("key")
    if not key:
        raise HTTPException(400, "key 必填")
    return jobs.cache_verify(key)


@app.post("/api/download/cache/backfill")
def api_download_cache_backfill(body: dict):
    """M03-03：兼容旧场景与不完整场景补齐。"""
    scene = body.get("scene")
    if not scene:
        raise HTTPException(400, "scene 必填")
    return {"backfilled": jobs.backfill_scene_assets(scene)}


@app.post("/api/download/mosaic")
def api_download_mosaic(body: dict):
    """M03-05：多景统一网格拼接，重叠区优选，保留来源索引。

    跨日期合成必须显式 allow_cross_date，否则拒绝并写明原因。
    """
    grid = dict(body.get("grid") or {})
    if not grid.get("transform"):
        raise HTTPException(400, "grid.transform 必填（6 元仿射列表 [a,b,c,d,e,f]）")
    grid = _profile_from_json(grid)
    try:
        out = coverage_mod.mosaic_scenes(
            body.get("scenes") or [], grid,
            allow_cross_date=bool(body.get("allow_cross_date")),
            overlap_policy=body.get("overlap_policy", "best_quality"))
    except Exception as e:
        raise HTTPException(400, f"拼接失败：{e}")
    arr = out.pop("out_array", None)
    out["shape"] = list(arr.shape) if arr is not None else None
    nodata = grid.get("nodata", -9999)
    out["valid_pixels"] = (int((arr != nodata).sum()) if arr is not None else 0)
    # 跨日期未授权时拒绝合成，必须把原因原样返回，不能静默产出结果
    out["rejected"] = arr is None
    return out


@app.post("/api/download/zone-quality")
def api_download_zone_quality(body: dict):
    """M03-06：下载后按分区复算有效率/云影/完整性。"""
    try:
        return coverage_mod.recompute_zone_quality(
            body.get("raster_path"), body.get("geojson"),
            kind=body.get("kind", "scl"))
    except Exception as e:
        raise HTTPException(400, f"分区质量复算失败：{e}")


@app.post("/api/download/fallback")
def api_download_fallback(body: dict):
    """M03-04/M09-04：候选替换 → 时间扩展 → 缺测处置（不制造指数值）。"""
    try:
        return jobs.choose_fallback(
            body.get("candidates") or [], body.get("rejected") or {},
            step_days=int(body.get("step_days", 5)),
            max_days=int(body.get("max_days", 30)))
    except Exception as e:
        raise HTTPException(400, f"备选处置失败：{e}")


# ---------------- M06-M08 矿山业务（V1.5） ----------------
def _zone_rows(body: dict) -> list:
    """把请求里的分区描述统一成 mine_stats 期望的结构。

    支持两种来源：project_id（从项目分区库取，带版本）或直接给 zones 列表。
    只存外包框的近似分区没有 geojson，不能参与栅格化——显式报错而不是静默跳过。
    """
    from shapely.geometry import shape as _shp_shape
    rows = []
    if body.get("project_id"):
        want = set(body.get("zone_ids") or [])
        for z in projects_mod.list_zones(body["project_id"], active_only=False):
            if want and z.get("zone_id") not in want:
                continue
            gj = z.get("geojson")
            if not gj:
                raise HTTPException(
                    400, f"分区 {z.get('zone_id')} 为近似记录（仅外包框），"
                         "分区统计需重新上传完整边界")
            # D02：GeoJSON(RFC7946) 几何约定为 WGS84，显式标注 crs 供 mine_stats
            # 投影到成果栅格 CRS；项目若自带 crs 则以项目声明为准。
            rows.append({"zone_id": z.get("zone_id"), "zone_name": z.get("name"),
                         "land_type": z.get("type"), "version": z.get("version"),
                         "crs": z.get("crs") or "EPSG:4326",
                         "geometry": _shp_shape(gj)})
    for z in body.get("zones") or []:
        item = dict(z)
        if item.get("geojson") and not item.get("geometry"):
            item["geometry"] = _shp_shape(item["geojson"])
        rows.append(item)
    if not rows:
        raise HTTPException(400, "未提供任何分区（project_id 或 zones 必填其一）")
    return rows


def _load_rasters(specs: list, bbox, params, gopts, clip):
    """按 {period, scene_id, indices} 列表读栅格并统一到同一标准网格。

    多期多指数必须落在同一网格上才能做共同有效区与差值；网格不一致时走
    geom.align_to_standard（连续量重采样），半像元错位/CRS 缺失直接阻断。
    返回 ({(period, index): array}, profile, {(period, index): meta})。
    """
    arrays: dict = {}
    meta: dict = {}
    std = None
    prof0 = None
    for sp in specs or []:
        period = str(sp.get("period") or "single")
        scene_id = sp.get("scene_id")
        if not scene_id:
            raise HTTPException(400, f"期次 {period} 缺少 scene_id")
        for idx in sp.get("indices") or []:
            name = str(idx).upper()
            try:
                arr, prof = compute_array(scene_id, name, bbox=bbox,
                                          params=params, gopts=gopts, clip=clip)
            except Exception as e:
                raise HTTPException(400, f"{period}/{name} 计算失败：{e}")
            arr = np.asarray(arr, dtype=float)
            if std is None:
                std = grid_geom.StandardGrid.from_profile(prof)
                prof0 = dict(prof)
                arrays[(period, name)] = arr
            else:
                src = grid_geom.StandardGrid.from_profile(prof)
                try:
                    out, _rec = grid_geom.align_to_standard(
                        arr, src, std, kind="continuous", strict=True)
                except Exception as e:
                    raise HTTPException(
                        400, f"{period}/{name} 与标准网格无法配准：{e}")
                arrays[(period, name)] = out
            entry = registry.SPECS.get(name) or {}
            meta[(period, name)] = {
                "formula": entry.get("formula", ""),
                "scene_id": scene_id,
                "quality": sp.get("quality", "ok"),
                "extra": dict(prof.get("_extra") or {}),
            }
    if not arrays:
        raise HTTPException(400, "未提供任何可计算的期次/指数")
    return arrays, prof0, meta


def _mining_out_dir(body: dict, sub: str) -> str:
    root = get_results_root()
    out = os.path.join(root, "mining", sub)
    os.makedirs(out, exist_ok=True)
    return out


def _jsonable_profile(prof: dict) -> dict:
    """把 profile 转成可 JSON 序列化的形式（Affine -> 6 元列表，去内部字段）。"""
    out = {k: v for k, v in (prof or {}).items() if not str(k).startswith("_")}
    t = out.get("transform")
    if t is not None and not isinstance(t, (list, tuple)):
        out["transform"] = [float(t.a), float(t.b), float(t.c),
                            float(t.d), float(t.e), float(t.f)]
    # rasterio CRS 对象不可 JSON 序列化，统一转 WKT 字符串
    crs = out.get("crs")
    if crs is not None and not isinstance(crs, str):
        out["crs"] = str(crs)
    return out


def _profile_from_json(prof: dict) -> dict:
    """把前端回传的 profile 还原成 rasterio 期望的 Affine 变换。"""
    from rasterio.transform import Affine as _Affine
    out = dict(prof or {})
    t = out.get("transform")
    if isinstance(t, (list, tuple)) and len(t) == 6:
        out["transform"] = _Affine(*[float(v) for v in t])
    elif not isinstance(t, _Affine):
        raise HTTPException(400, "profile.transform 需为 6 元仿射列表 [a,b,c,d,e,f]")
    return out


def _jsonable_patches(patches: list) -> list:
    """把图斑内部几何 `_geom`（shapely）转成对外的 `geometry`（GeoJSON）。

    下划线前缀是内部约定，不直接暴露；前端展示、复核回传、再导出都基于
    同一份 GeoJSON，避免几何在序列化环节丢失。
    """
    from shapely.geometry import mapping as _shp_mapping
    out = []
    for p in patches or []:
        item = dict(p)
        g = item.pop("_geom", None)
        if g is not None and item.get("geometry") is None:
            try:
                item["geometry"] = _shp_mapping(g)
            except Exception:
                item["geometry"] = None
        elif item.get("geometry") is not None and not isinstance(item["geometry"], dict):
            try:
                item["geometry"] = _shp_mapping(item["geometry"])
            except Exception:
                item["geometry"] = None
        out.append(item)
    return out


def _patches_with_geom(patches: list) -> list:
    """导出前把 GeoJSON 还原成 export_patches 需要的 `_geom`（shapely）。"""
    from shapely.geometry import shape as _shp_shape
    out = []
    for p in patches or []:
        item = dict(p)
        if item.get("_geom") is None and item.get("geometry") is not None:
            try:
                item["_geom"] = _shp_shape(item["geometry"])
            except Exception as e:
                raise HTTPException(400, f"图斑 {item.get('patch_id')} 几何无法解析：{e}")
        out.append(item)
    return out


@app.post("/api/mining/v15/zonal-stats")
def api_v15_zonal_stats(body: dict):
    """M06-01/02/03：按项目/分区/期间/指数批量统计，含几何/栅格/有效/无效面积。"""
    zones = _zone_rows(body)
    gopts, params = _split_options(body.get("options"))
    arrays, prof, meta = _load_rasters(
        body.get("specs") or [], body.get("bbox"), params, gopts,
        _resolve_clip(body.get("clip")))
    common = None
    if body.get("common_valid", True) and len(arrays) > 1:
        stack = [np.isfinite(a) for a in arrays.values()]
        common = np.logical_and.reduce(stack)
    try:
        report = mining.v15_zone_statistics(
            arrays, prof, zones, breaks=body.get("breaks"),
            unit=body.get("unit", "m2"), project=body.get("project", ""),
            batch=body.get("batch", ""), stats_meta=meta,
            common_valid=common, all_touched=bool(body.get("all_touched")))
    except Exception as e:
        raise HTTPException(400, f"分区统计失败：{e}")
    out = {"report": report,
           "summary": mine_stats_mod.summarize_zones(
               report, mode=body.get("summary_mode", "exclusive"))}
    if body.get("export"):
        out["files"] = mining.v15_export_zones(
            report, zones, prof, _mining_out_dir(body, "zones"),
            basename=body.get("basename", "zone_stats"),
            formats=tuple(body.get("formats") or ("xlsx", "csv", "shp", "gpkg")))
    return out


@app.post("/api/mining/v15/patches/detect")
def api_v15_detect_changes(body: dict):
    """M07-01/02/03：六类候选图斑提取（仅线索，不自动判违规）。"""
    gopts, params = _split_options(body.get("options"))
    clip = _resolve_clip(body.get("clip"))
    need = list(body.get("indices") or [])
    if not need:
        raise HTTPException(400, "indices 必填（两期共用的指数列表）")
    before_spec = [{"period": "before", "scene_id": body.get("before_scene"),
                    "indices": need}]
    after_spec = [{"period": "after", "scene_id": body.get("after_scene"),
                   "indices": need}]
    series_spec = [{"period": str(s.get("period")), "scene_id": s.get("scene_id"),
                    "indices": need} for s in body.get("series") or []]
    arrays, prof, _ = _load_rasters(before_spec + after_spec + series_spec,
                                    body.get("bbox"), params, gopts, clip)
    before = {k: arrays[("before", k.upper())] for k in need}
    after = {k: arrays[("after", k.upper())] for k in need}
    series = None
    if series_spec:
        series = {}
        for k in need:
            series[k.upper()] = [arrays[(str(s.get("period")), k.upper())]
                                 for s in series_spec]
    periods = [str(s.get("period")) for s in series_spec] if series_spec else []
    if not periods:
        # N05：页面直接两期提取未带期次标签时，用场景库的成像日期作为前后期标签，
        # 图斑 date 不再为空（避免空日期导致跨期编号/复核继承歧义）。
        by_sid = {str(s.get("scene_id")): s for s in load_scenes()}
        b_date = str((by_sid.get(str(body.get("before_scene"))) or {}).get("date") or "")
        a_date = str((by_sid.get(str(body.get("after_scene"))) or {}).get("date") or "")
        # 期次标签取 YYYY-MM，与流程运行期次一致，便于同一事件编号/复核合并
        b_lab = b_date[:7] if len(b_date) >= 7 else b_date
        a_lab = a_date[:7] if len(a_date) >= 7 else a_date
        if b_lab or a_lab:
            periods = [b_lab, a_lab]
    zones = _zone_rows(body) if (body.get("project_id") or body.get("zones")) else None
    try:
        result = mining.v15_detect_changes(
            before, after, prof, series=series, periods=periods, zones=zones,
            config=body.get("config"),
            project=body.get("project") or body.get("project_id") or "",
            batch=body.get("batch", ""), out_dir=_mining_out_dir(body, "patches"))
    except Exception as e:
        raise HTTPException(400, f"图斑提取失败：{e}")
    result["patches"] = _jsonable_patches(result.get("patches"))
    # 刷新/重启后保留复核状态：把已落盘的复核结果合并回同编号图斑
    try:
        result["patches"] = mine_patches_mod.merge_stored_reviews(result["patches"])
    except Exception:
        pass
    # 回传可序列化的 profile，供前端原样带回 /patches/export 做矢量化
    result["profile"] = _jsonable_profile(prof)
    return result


@app.post("/api/mining/v15/patches/review")
def api_v15_review_patch(body: dict):
    """M07-04：四态复核（待复核/确认/驳回/需现场核查），保留修改轨迹。"""
    patches = body.get("patches") or []
    try:
        out = mining.v15_review_patch(
            patches, body.get("patch_id"), body.get("action"),
            category=body.get("category"), reason=body.get("reason", ""),
            field_evidence=body.get("field_evidence"),
            reviewer=body.get("reviewer", ""))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(400, f"复核失败：{e}")
    # 复核结果落盘（项目级图斑复核在刷新页面或重启服务后仍保留）
    try:
        proj = str(body.get("project") or body.get("project_id") or "").strip()
        for q in out or []:
            if q.get("patch_id") == body.get("patch_id"):
                project = str(q.get("project") or proj).strip()
                if project:
                    mine_patches_mod.persist_review(dict(q, project=project))
                break
    except Exception:
        pass
    return {"patches": out,
            "confirmed": mine_patches_mod.confirmed_area(
                out, body.get("unit", "m2"))}


@app.post("/api/mining/v15/patches/export")
def api_v15_export_patches(body: dict):
    patches = body.get("patches") or []
    if not patches:
        raise HTTPException(400, "patches 为空")
    if not body.get("profile"):
        raise HTTPException(400, "profile 必填（用于矢量化的仿射与 CRS）")
    prof = _profile_from_json(body["profile"])
    try:
        return mining.v15_export_patches(
            _patches_with_geom(patches), prof, _mining_out_dir(body, "patches"),
            basename=body.get("basename", "change_patches"),
            formats=tuple(body.get("formats") or ("gpkg", "shp", "csv")))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"图斑导出失败：{e}")


def _crs_text(crs) -> str:
    """CRS 转字符串（兼容 rasterio CRS / pyproj CRS / 字符串 / None）。"""
    if crs is None:
        return ""
    if hasattr(crs, "to_string"):
        try:
            return crs.to_string().strip()
        except Exception:
            pass
    return str(crs).strip()


def _crs_from_text(txt: str):
    from pyproj import CRS
    try:
        return CRS.from_user_input(str(txt))
    except Exception:
        return None


def _same_crs(a, b) -> bool:
    ca, cb = _crs_from_text(a), _crs_from_text(b)
    if ca is None or cb is None:
        return False
    try:
        return bool(ca.equals(cb))
    except Exception:
        return False


def _geom_declared_crs(obj) -> str:
    """读取 GeoJSON 内声明的 CRS（GeoJSON 2008 crs 成员或自定义 crs 字段）。"""
    if isinstance(obj, dict):
        c = obj.get("crs")
        if isinstance(c, dict):
            props = c.get("properties") if isinstance(c.get("properties"), dict) else c
            nm = props.get("name") or props.get("code")
            if nm:
                return str(nm).strip()
        elif isinstance(c, str) and c.strip():
            return c.strip()
    return ""


def _project_geom_to_grid(geom, src_crs, dst_crs, label="评价范围"):
    """把范围几何从输入坐标系投影到影像网格坐标系。

    GeoJSON 默认按 WGS84（EPSG:4326）解释；坐标超出经纬度范围而声明为经纬度时明确阻断，
    影像或几何缺少坐标系依据时给出可操作提示，不猜测坐标系。
    返回 (投影后几何, 是否发生投影)。
    """
    from pyproj import Transformer
    from shapely import transform as _shp_transform
    dst_txt = _crs_text(dst_crs)
    if not dst_txt:
        raise HTTPException(
            400, f"影像缺少坐标系信息（CRS），无法将{label}投影到影像网格；请为影像补充 CRS 或改用带坐标系的影像")
    dst = _crs_from_text(dst_txt)
    if dst is None:
        raise HTTPException(
            400, f"影像坐标系无法识别（CRS={dst_txt}），无法将{label}投影到影像网格；请检查影像 CRS 定义")
    src_txt = str(src_crs or "").strip()
    src = _crs_from_text(src_txt) if src_txt else None
    if src is None:
        detail = f"坐标系无法识别（CRS={src_txt}）" if src_txt else "缺少坐标系信息（CRS）"
        raise HTTPException(
            400, f"{label}{detail}，无法投影到影像网格（{dst_txt}）；GeoJSON 默认按 WGS84（EPSG:4326）解释，"
                 f"投影坐标请通过 geometry_crs 明确指定（如 EPSG:32650）")
    if src.is_geographic:
        b = [float(v) for v in geom.bounds]
        if b and (b[0] < -180.5 or b[2] > 180.5 or b[1] < -90.5 or b[3] > 90.5):
            raise HTTPException(
                400, f"{label}坐标超出经纬度范围（疑似投影坐标）而声明为 {src_txt}；"
                     f"请通过 geometry_crs 指定正确坐标系（如 EPSG:32650），或按 WGS84 经纬度重新提供")
    if src.equals(dst):
        return geom, False
    tr = Transformer.from_crs(src, dst, always_xy=True)

    def _fn(coords):
        x, y = tr.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])

    return _shp_transform(geom, _fn), True


@app.post("/api/mining/v15/reclamation/evaluate")
def api_v15_reclamation(body: dict, response: Response = None):
    """M08-01/02：复垦地块七项指标；条件不足的指标写明原因，不编造数值。

    所有期次（before/after/current/series）一次性读入并对齐到同一标准网格，
    再交给复垦评价，避免各期各自取网格导致错位。范围几何统一投影到影像网格坐标系后
    再用于预检、掩膜、指标计算、对照区与导出。
    """
    gopts, params = _split_options(body.get("options"))
    if isinstance(body.get("params"), dict):
        params = {**(params or {}), **body["params"]}
    clip = _resolve_clip(body.get("clip"))
    need = list(body.get("indices") or ["FVC", "BSI"])

    # R3-03 / R4-02：范围模式必须明确——合法分区 / 显式几何 / 明确全区（scope=full）。
    # 显式 scope=zone 严格校验项目与分区，缺参直接阻断；未带 scope 的旧请求按参数推断并标注 legacy。
    from shapely.geometry import shape as _shp_shape
    from shapely.geometry import box as _shp_box

    project_id = str(body.get("project_id") or body.get("project") or "").strip()
    zone_req = str(body.get("zone_id") or "").strip()
    parcel_id_req = str(body.get("parcel_id") or "").strip()
    scope_raw = str(body.get("scope") or body.get("range_mode") or "").strip()
    scope_l = scope_raw.lower()
    geometry_raw = body.get("geometry") or body.get("geojson")
    geom_crs_in = str(body.get("geometry_crs") or body.get("geojson_crs")
                      or body.get("crs") or "").strip()
    zone_scope = {"zone", "parcel", "分区", "地块"}
    geom_scope = {"geometry", "explicit", "explicit_geometry", "geojson", "几何"}
    full_scope = {"full", "all", "full_extent", "全区"}
    if scope_l and scope_l not in (zone_scope | geom_scope | full_scope):
        raise HTTPException(
            400, f"不支持的范围模式 scope={scope_raw}；可选 zone（项目分区）/ geometry（显式几何）/ full（明确全区）")
    scope_req = ("zone" if scope_l in zone_scope else
                 "geometry" if scope_l in geom_scope else
                 "full" if scope_l in full_scope else "")
    if bool(body.get("full_extent")) and scope_req not in ("", "full"):
        raise HTTPException(400, "full_extent=true 与所选范围模式冲突；请仅使用 scope=full 或 scope=zone/geometry 之一")
    full_extent = bool(body.get("full_extent")) or scope_req == "full"
    if scope_req == "geometry" and not geometry_raw:
        raise HTTPException(400, "范围模式为显式几何（scope=geometry）时必须提供 geometry")
    if full_extent and (zone_req or geometry_raw):
        raise HTTPException(400, "明确全区模式（scope=full）不能同时指定分区或几何")

    zones_map = []
    if project_id:
        try:
            for z in projects_mod.list_zones(project_id, active_only=True):
                zones_map.append({"zone_id": z.get("zone_id"), "zone_name": z.get("name"),
                                  "type": z.get("type"), "version": z.get("version")})
        except Exception:
            zones_map = []

    def _lookup_zone(pid, zsel):
        if not pid:
            raise HTTPException(400, f"指定分区 {zsel} 需同时提供 project_id 以核对分区归属")
        all_zones = projects_mod.list_zones(pid, active_only=False)
        zm = next((z for z in all_zones if str(z.get("zone_id")) == zsel), None)
        if zm is not None:
            return zm
        other = None
        try:
            for p in projects_mod.list_projects() or []:
                pid2 = p.get("project_id")
                if not pid2 or pid2 == pid:
                    continue
                zz = next((z for z in projects_mod.list_zones(pid2, active_only=False)
                           if str(z.get("zone_id")) == zsel), None)
                if zz:
                    other = (pid2, zz)
                    break
        except Exception:
            other = None
        if other:
            raise HTTPException(
                409, f"指定分区 {zsel} 属于项目 {other[0]}，与请求项目 {pid} 不一致（跨项目分区不可用）")
        raise HTTPException(
            404, f"指定分区不存在或不属于项目 {pid}：{zsel}；如确需全图统计请显式设置 scope=full")

    zone_meta = None
    zone_raw = None
    zone_source_crs = ""
    explicit_raw = None
    explicit_source_crs = ""
    if geometry_raw:
        try:
            explicit_raw = _shp_shape(geometry_raw)
        except Exception as e:
            raise HTTPException(400, f"评价范围几何解析失败：{e}")
        explicit_source_crs = geom_crs_in or _geom_declared_crs(geometry_raw) or "EPSG:4326"

    scope_mode = "full_extent"
    geometry_source = "explicit_full_extent"
    if full_extent:
        scope_mode, geometry_source = "full_extent", "explicit_full_extent"
    elif scope_req == "zone":
        if not project_id:
            raise HTTPException(
                400, "范围模式为按项目分区（scope=zone）时必须提供 project_id 与 zone_id，不能省略范围参数按全图计算")
        if not zone_req:
            raise HTTPException(
                400, "范围模式为按项目分区（scope=zone）时必须提供 zone_id（项目分区编号）；"
                     "parcel_id 不能代替 zone_id，也不能省略范围参数按全图计算")
        if geometry_raw:
            raise HTTPException(400, "范围模式 zone 仅按项目分区计算；如需提交显式几何请改用 scope=geometry")
        zone_meta = _lookup_zone(project_id, zone_req)
        scope_mode, geometry_source = "zone", "zone_geometry"
    elif scope_req == "geometry":
        if zone_req:
            raise HTTPException(400, "范围模式 geometry 不能同时指定 zone_id；如需按项目分区请改用 scope=zone")
        scope_mode, geometry_source = "explicit_geometry", "explicit_geometry"
    else:
        # 旧版兼容：未显式给 scope，按参数推断，单独标注 legacy_inferred / legacy_unscoped 便于区分追踪
        if geometry_raw:
            if zone_req:
                zone_meta = _lookup_zone(project_id, zone_req)
                scope_mode, geometry_source = "zone", "zone_geometry"
            else:
                scope_mode, geometry_source = "explicit_geometry", "explicit_geometry"
        else:
            # 旧版无 scope 兼容路径：仅当请求显式带项目分区 zone_id 才按分区推断；
            # parcel_id 不再静默代填 zone_id，带 project_id 却无范围参数时直接阻断。
            zsel = zone_req
            if zsel:
                zone_meta = _lookup_zone(project_id, zsel)
                scope_mode, geometry_source = "zone", "zone_geometry"
            elif project_id:
                raise HTTPException(
                    400, "缺少评价范围：请指定项目分区 zone_id（不能以 parcel_id 代替）、"
                         "显式 geometry 或显式全区 scope=full")
            # 兼容旧调用仅传地块标签（无项目/无分区/无几何）：按全图，明确标注 legacy 并可追踪
            else:
                scope_mode, geometry_source = "full_extent_legacy", "legacy_unscoped_full_extent"

    if zone_meta is not None:
        zg = zone_meta.get("geojson")
        if zg:
            try:
                zone_raw = _shp_shape(zg)
            except Exception as e:
                raise HTTPException(400, f"项目分区几何解析失败：{e}")
            zone_source_crs = str(zone_meta.get("crs") or _geom_declared_crs(zg) or "EPSG:4326").strip()
        elif zone_meta.get("bbox"):
            zone_raw = _shp_box(*[float(v) for v in zone_meta["bbox"]])
            zone_source_crs = str(zone_meta.get("crs") or "EPSG:4326").strip()
            geometry_source = "zone_bbox"
        else:
            raise HTTPException(400, f"分区 {zone_meta.get('zone_id')} 缺少可用几何/外包框，无法确定评价范围")

    for _label, _g in (("评价范围", explicit_raw), ("项目分区几何", zone_raw)):
        if _g is None:
            continue
        try:
            if bool(_g.is_empty) or float(_g.area) <= 0:
                raise HTTPException(400, "评价范围为空（几何为空或面积为 0），无法计算地块指标")
            if not bool(_g.is_valid):
                raise HTTPException(400, "评价范围几何无效（自相交或无效多边形），请修正后重试")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"评价范围几何无效：{e}")

    compat_source = ("explicit" if scope_req else
                     "legacy_unscoped" if scope_mode == "full_extent_legacy" else "legacy_inferred")
    scope_info = {
        "mode": scope_mode,
        "project_id": project_id or None,
        "zone_id": (zone_meta.get("zone_id") if zone_meta else (zone_req or None)),
        "zone_name": (zone_meta.get("name") if zone_meta else None),
        "requested_zone": zone_req or None,
        "parcel_id": parcel_id_req or None,
        "geometry_source": geometry_source,
        "explicit_full_extent": bool(full_extent),
        "legacy_unscoped": scope_mode == "full_extent_legacy",
        "requested_scope": scope_raw or None,
        "compat_source": compat_source,
        "legacy_inferred": compat_source == "legacy_inferred",
        "geometry_crs": (zone_source_crs if (zone_raw is not None and explicit_raw is None)
                         else explicit_source_crs or None) if (zone_raw is not None or explicit_raw is not None) else None,
        "raster_crs": None,
        "reprojected": False,
    }

    # R4-02 收尾：解析项目参数快照（项目基线 + 请求覆盖），实际计算、JSON、报告、归档共用同一版本
    from . import params_snapshot as _params_snap_mod
    _proj_obj = projects_mod.get_project(project_id) if project_id else None
    _proj_params = _proj_obj.get("params") if isinstance(_proj_obj, dict) else {}
    params_snapshot, params = _params_snap_mod.resolve_params_snapshot(
        project_id or None, request_params=params, indices=need,
        gopts=gopts, project_params=_proj_params)
    if body.get("save_project_params") and project_id and isinstance(_proj_obj, dict):
        try:
            _merged_proj = _params_snap_mod.normalize_params(_proj_params)
            _merged_proj.update({k: dict(v) for k, v in (params_snapshot.get("indices") or {}).items()})
            projects_mod.update_project(project_id, {"params": _merged_proj})
            params_snapshot = dict(params_snapshot)
            params_snapshot["source"] = "project_saved"
            params_snapshot["saved_to_project"] = True
        except Exception as _e:
            logger.warning("保存项目参数快照失败：%s", _e)

    # 先收集全部期次规格，一次 _load_rasters 统一网格
    jobs = []          # (key, label, spec)
    for key in ("before", "after", "current"):
        sp = body.get(key)
        if sp and sp.get("scene_id"):
            jobs.append((key, key, sp))
    for i, s_item in enumerate(body.get("series") or []):
        if s_item and s_item.get("scene_id"):
            jobs.append((str(s_item.get("period") or i), f"series_{i}", s_item))
    if not any(k == "current" or k == "before" for k, _, _ in jobs):
        raise HTTPException(400, "至少需要 before/current 中的一期栅格")
    specs = [{"period": label, "scene_id": sp["scene_id"], "indices": need}
             for _key, label, sp in jobs]
    arrays, prof0, _meta = _load_rasters(specs, body.get("bbox"), params, gopts, clip)
    _control_meta = {}

    # R4-02：把 WGS84 项目分区/显式 GeoJSON 统一投影到影像网格坐标系，再做预检、掩膜与指标计算
    raster_crs_txt = _crs_text(prof0.get("crs"))
    scope_info["raster_crs"] = raster_crs_txt or None
    geom_obj = None
    if zone_raw is not None or explicit_raw is not None:
        zone_proj = explicit_proj = None
        reproj_any = False
        if zone_raw is not None:
            zone_proj, r1 = _project_geom_to_grid(zone_raw, zone_source_crs, raster_crs_txt, "项目分区几何")
            reproj_any = reproj_any or r1
        if explicit_raw is not None:
            explicit_proj, r2 = _project_geom_to_grid(explicit_raw, explicit_source_crs, raster_crs_txt, "评价范围几何")
            reproj_any = reproj_any or r2
        if zone_proj is not None and explicit_proj is not None:
            area_ref = max(float(zone_proj.area), 1e-9)
            try:
                same = bool(zone_proj.is_valid and explicit_proj.is_valid and
                            zone_proj.symmetric_difference(explicit_proj).area
                            <= max(1e-6, area_ref * 1e-5))
            except Exception:
                same = False
            if not same:
                raise HTTPException(
                    400, "显式几何与指定分区几何不一致（已投影到影像网格比较），请仅传其一或改用 scope=geometry")
            if scope_mode == "zone":
                geometry_source = "zone_and_explicit_geometry_consistent"
                geom_obj = zone_proj
            else:
                geom_obj = explicit_proj
        elif zone_proj is not None:
            geom_obj = zone_proj
        else:
            geom_obj = explicit_proj
        if geom_obj is None or geom_obj.is_empty or float(geom_obj.area) <= 0:
            raise HTTPException(400, "评价范围为空（投影后几何为空或面积为 0），无法计算地块指标")
        if not bool(geom_obj.is_valid):
            raise HTTPException(400, "评价范围几何无效（投影后自相交或无效多边形），请修正后重试")
        scope_info["reprojected"] = bool(reproj_any)
        scope_info["geometry_source"] = geometry_source
        scope_info["geometry_crs"] = explicit_source_crs if explicit_proj is not None else zone_source_crs

    def _entry(label, spec):
        return {"date": spec.get("date"), "arrays": {
            k.upper(): arrays[(label, k.upper())] for k in need}}

    # V06/R3-03：复垦成果带项目号、地块与分区映射及本次实际采用的范围模式
    parcel = {"parcel_id": parcel_id_req or (zone_meta.get("zone_id") if zone_meta else None),
              "project": project_id, "project_id": project_id,
              "zone_id": (zone_meta.get("zone_id") if zone_meta else (zone_req or None)),
              "name": body.get("name") or (zone_meta.get("name") if zone_meta else None),
              "implementation_date": body.get("implementation_date"),
              "scope": scope_info}
    series = []
    for key, label, spec in jobs:
        ent = _entry(label, spec)
        if key in ("before", "after", "current"):
            parcel[key] = ent
        else:
            series.append(ent)
    if series:
        parcel["series"] = series
    ctrl_body = body.get("control")
    if isinstance(ctrl_body, dict) and ctrl_body.get("scene_id"):
        # 对照区影像：不带矿区裁剪读取（对照区通常位于矿界外），再对齐到同一网格并按对照区几何掩膜
        ctrl_label = "control"
        c_specs = [{"period": ctrl_label, "scene_id": ctrl_body["scene_id"],
                    "indices": need}]
        c_arrays, c_prof, _cm = _load_rasters(c_specs, ctrl_body.get("bbox") or body.get("bbox"),
                                             params, gopts, None)
        _control_meta = _cm or {}
        from .indices.utils import align_to_grid
        from rasterio.warp import reproject as _rw_reproject, Resampling as _RWResampling
        c_crs_txt = _crs_text(c_prof.get("crs"))
        c_crs_diff = bool(c_crs_txt and raster_crs_txt and not _same_crs(c_crs_txt, raster_crs_txt))
        if bool(c_crs_txt) != bool(raster_crs_txt):
            raise HTTPException(
                400, "对照区影像与主影像坐标系信息不一致（一方缺少 CRS），无法可靠对齐；请补充影像 CRS 或改用同坐标系影像")
        ctrl_arrs = {}
        for k in need:
            kk = k.upper()
            arr = c_arrays[(ctrl_label, kk)]
            if c_crs_diff:
                # 对照区与主影像坐标系不同：按 CRS 重投影到主影像网格
                dst = np.full((int(prof0["height"]), int(prof0["width"])), np.nan, dtype="float32")
                _rw_reproject(
                    source=np.asarray(arr, dtype="float32"), destination=dst,
                    src_transform=c_prof["transform"], src_crs=c_crs_txt,
                    dst_transform=prof0["transform"], dst_crs=raster_crs_txt,
                    src_nodata=np.nan, dst_nodata=np.nan, resampling=_RWResampling.bilinear)
                arr = dst
            elif arr.shape != (int(prof0["height"]), int(prof0["width"])) or \
                    c_prof.get("transform") != prof0.get("transform"):
                arr = align_to_grid(arr, c_prof["transform"], prof0["transform"],
                                    (int(prof0["height"]), int(prof0["width"])),
                                    fill=np.nan, resampling="bilinear")
            ctrl_arrs[kk] = arr
        ctrl_info = {"geometry_crs": None, "raster_crs": raster_crs_txt or None,
                     "reprojected": False, "mask_pixels": None}
        cgj = ctrl_body.get("geojson") or ctrl_body.get("geometry")
        if cgj:
            from . import mine_stats as _ms
            try:
                cg_raw = _shp_shape(cgj)
            except Exception as e:
                raise HTTPException(400, f"对照区几何解析失败：{e}")
            if cg_raw.is_empty or float(cg_raw.area) <= 0:
                raise HTTPException(400, "对照区范围为空（几何为空或面积为 0），无法计算相对恢复水平")
            if not cg_raw.is_valid:
                raise HTTPException(400, "对照区几何无效（自相交或无效多边形），请修正后重试")
            c_src = str(ctrl_body.get("geometry_crs") or ctrl_body.get("crs")
                        or _geom_declared_crs(cgj) or "EPSG:4326").strip()
            # R4-02：对照区几何与评价范围同一口径，先投影到影像网格坐标系再掩膜
            cg_proj, c_reproj = _project_geom_to_grid(cg_raw, c_src, raster_crs_txt, "对照区几何")
            mask = _ms.rasterize_zone({"geometry": cg_proj}, prof0,
                                      bool(ctrl_body.get("all_touched", False)))
            n_ctrl = int(mask.sum())
            if n_ctrl == 0:
                raise HTTPException(
                    400, "对照区范围为空：与影像网格无重叠像元，无法计算相对恢复水平；请检查对照区几何或坐标系")
            for kk in list(ctrl_arrs):
                a = np.asarray(ctrl_arrs[kk], float).copy()
                a[~mask] = np.nan
                ctrl_arrs[kk] = a
            ctrl_info.update({"geometry_crs": c_src, "reprojected": bool(c_reproj),
                              "mask_pixels": n_ctrl})
        parcel["control"] = {"date": ctrl_body.get("date"),
                             "scene_id": ctrl_body["scene_id"],
                             "arrays": ctrl_arrs,
                             "matches": bool(ctrl_body.get("matches", True)),
                             **ctrl_info}
    elif ctrl_body:
        parcel["control"] = ctrl_body
    if body.get("rsei"):
        parcel["rsei"] = body["rsei"]
    if geom_obj is not None:
        parcel["geometry"] = geom_obj
        # R3-03：核对评价范围与影像网格是否有有效像元（空区明确报错，不生成全图指标）
        try:
            from rasterio import features as _rfeatures
            from shapely.geometry import mapping as _shp_mapping
            shape = (int(prof0["height"]), int(prof0["width"]))
            zmask = _rfeatures.rasterize(
                [(_shp_mapping(geom_obj), 1)], out_shape=shape,
                transform=prof0["transform"], fill=0, dtype="uint8").astype(bool)
            n_mask = int(zmask.sum())
            if n_mask == 0:
                raise HTTPException(400, "评价范围为空：与当前影像网格无重叠像元，无法计算地块指标")
            scope_info["mask_pixels"] = n_mask
            try:
                scope_info["mask_area_m2"] = round(
                    n_mask * float(mining.pixel_area_m2(prof0)), 4)
            except Exception:
                scope_info["mask_area_m2"] = None
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"评价范围掩膜生成失败：{e}")
    try:
        rep = mining.v15_reclamation(parcel, prof0, body.get("config"))
    except Exception as e:
        raise HTTPException(400, f"复垦评价失败：{e}")
    # V06：显式回填项目/地块/分区映射（不把请求项目号当作输出值，输出取实际 parcel）
    rep["project"] = str(rep.get("project") or parcel.get("project") or "")
    rep["parcel_id"] = str(rep.get("parcel_id") or parcel.get("parcel_id") or "")
    rep["parcel"] = {"parcel_id": rep["parcel_id"], "name": parcel.get("name") or "",
                     "project": rep["project"], "zone_id": parcel.get("zone_id") or ""}
    rep["zone_mapping"] = {
        "project": rep["project"], "parcel_id": rep["parcel_id"],
        "zone_id": (zone_meta.get("zone_id") if zone_meta else (zone_req or None)),
        "zone_name": (zone_meta.get("name") if zone_meta else None),
        "mapped": bool(zone_meta), "zones": zones_map,
        "mode": scope_info["mode"],
        "geometry_source": scope_info["geometry_source"],
        "explicit_full_extent": bool(full_extent),
        "mask_pixels": scope_info.get("mask_pixels"),
        "mask_area_m2": scope_info.get("mask_area_m2"),
        "geometry_crs": scope_info.get("geometry_crs"),
        "raster_crs": scope_info.get("raster_crs"),
        "reprojected": scope_info.get("reprojected"),
        "compat_source": scope_info.get("compat_source"),
    }
    rep["scope"] = scope_info
    rep["scope_mode"] = scope_info["mode"]
    # 参数快照：写入实际端元（自动端元逐期分位结果/固定端元配置）与版本，供页面/报告/归档核对
    try:
        from .indices import quality as _iq
        _resolved = {}

        def _collect_endmember(meta_map, label, spec):
            _m = (meta_map or {}).get((label, "FVC")) or {}
            _ex = _m.get("extra") or {}
            if not _ex or ("ndvi_soil" not in _ex and "ndvi_veg" not in _ex):
                return
            _mode = str(_ex.get("endmember_mode") or params_snapshot.get("method") or "auto")
            _soil, _veg = _ex.get("ndvi_soil"), _ex.get("ndvi_veg")
            try:
                _ver = _iq.make_endmember_version(_soil, _veg, _mode, str(spec.get("scene_id") or ""))
            except Exception:
                _ver = None
            _rec = {"scene_id": spec.get("scene_id"), "date": spec.get("date"),
                    "method": _mode, "soil": _soil, "veg": _veg, "version": _ver}
            _warns = list(_ex.get("notes") or [])
            if not _warns and _ex.get("warning"):
                _warns = [str(_ex["warning"])]
            if _warns:
                _rec["warnings"] = _warns
            _resolved[str(label)] = _rec

        for _key, _label, _spec in jobs:
            _collect_endmember(_meta, _label, _spec)
        _ctrl_body = body.get("control")
        if isinstance(_ctrl_body, dict) and _ctrl_body.get("scene_id") and _control_meta:
            _collect_endmember(_control_meta, "control", _ctrl_body)
        params_snapshot = dict(params_snapshot)
        params_snapshot["resolved_endmembers"] = _resolved
    except Exception as _e:
        logger.warning("参数快照端元记录失败：%s", _e)
    rep["params_snapshot"] = params_snapshot
    rep["params_version"] = params_snapshot.get("version")
    rep["fvc_method"] = params_snapshot.get("method")
    rep["zone_mapping"]["params_version"] = params_snapshot.get("version")
    if isinstance(parcel.get("control"), dict) and parcel["control"].get("scene_id") \
            and isinstance(parcel["control"].get("arrays"), dict):
        _c = parcel["control"]
        rep["control_scope"] = {
            "scene_id": _c.get("scene_id"), "date": _c.get("date"),
            "geometry_crs": _c.get("geometry_crs"), "raster_crs": _c.get("raster_crs"),
            "reprojected": bool(_c.get("reprojected")),
            "mask_pixels": _c.get("mask_pixels"),
            "matches": bool(_c.get("matches", True)),
        }
    # R4-02：范围口径可追踪（响应头 + 日志），区分显式请求与旧版兼容推断
    if response is not None:
        try:
            response.headers["X-RS-Scope-Mode"] = str(scope_info.get("mode") or "")
            response.headers["X-RS-Scope-Source"] = str(scope_info.get("compat_source") or "")
            response.headers["X-RS-Scope-Crs"] = str(scope_info.get("raster_crs") or "")
            if scope_info.get("mask_pixels") is not None:
                response.headers["X-RS-Scope-Mask-Pixels"] = str(scope_info["mask_pixels"])
            if params_snapshot.get("version"):
                response.headers["X-RS-Params-Version"] = str(params_snapshot["version"])
            if params_snapshot.get("method"):
                response.headers["X-RS-FVC-Method"] = str(params_snapshot["method"])
        except Exception:
            pass
    try:
        logger.info(
            "reclamation scope: mode=%s source=%s requested=%s project=%s zone=%s "
            "geometry_crs=%s raster_crs=%s reprojected=%s mask_pixels=%s",
            scope_info.get("mode"), scope_info.get("compat_source"),
            scope_info.get("requested_scope"), project_id or "-",
            scope_info.get("zone_id") or "-", scope_info.get("geometry_crs") or "-",
            scope_info.get("raster_crs") or "-", scope_info.get("reprojected"),
            scope_info.get("mask_pixels"))
    except Exception:
        pass
    try:
        logger.info("reclamation params: version=%s method=%s source=%s project=%s zone=%s",
                    params_snapshot.get("version"), params_snapshot.get("method"),
                    params_snapshot.get("source"), project_id or "-", scope_info.get("zone_id") or "-")
    except Exception:
        pass
    # 趋势数据（有年度序列时随评价一并返回，前端直接绘图）
    try:
        trend = mining.v15_trend_data(rep, parcel)
        rep["trend"] = trend
    except Exception as e:
        rep["trend_error"] = str(e)
    return rep


@app.post("/api/mining/v15/reclamation/series")
def api_v15_series_state(body: dict):
    """M08-04：恢复后再退化与持续改善识别。"""
    try:
        return mining.v15_series_state(body.get("values") or [],
                                       body.get("dates"),
                                       **({"config": body["config"]}
                                          if body.get("config") else {}))
    except Exception as e:
        raise HTTPException(400, f"序列状态判定失败：{e}")


@app.post("/api/mining/v15/reclamation/trend")
def api_v15_trend(body: dict):
    """M08-03：年度趋势/等级面积堆叠/变化分级图数据。

    parcel 里的期次若只给 scene_id（页面原始载荷），按 FVC 读取并统一对齐网格后
    再生成趋势，保证与评价口径一致。
    """
    parcel = dict(body.get("parcel") or {})

    def _spec_needs_arrays(ent):
        return (isinstance(ent, dict) and ent.get("scene_id")
                and not isinstance(ent.get("arrays"), dict))

    keys = ("before", "after", "current")
    series_list = list(parcel.get("series") or [])
    if any(_spec_needs_arrays(parcel.get(k)) for k in keys) or \
            any(_spec_needs_arrays(s) for s in series_list):
        try:
            opts = body.get("options") or parcel.get("options") or {}
            gopts, params = _split_options(opts)
            if isinstance(body.get("params"), dict):
                params = {**params, **body["params"]}
            specs, labels = [], []
            for k in keys:
                ent = parcel.get(k)
                if _spec_needs_arrays(ent):
                    specs.append({"period": k, "scene_id": ent["scene_id"],
                                  "indices": ["FVC"]})
                    labels.append((k, ent))
            for i, s in enumerate(series_list):
                if not isinstance(s, dict):
                    continue
                if _spec_needs_arrays(s):
                    lab = f"series_{i}"
                    specs.append({"period": lab, "scene_id": s["scene_id"],
                                  "indices": ["FVC"]})
                    labels.append((lab, s))
            if not specs:
                raise ValueError("无可用期次")
            arrays, _prof, _meta = _load_rasters(
                specs, parcel.get("bbox") or body.get("bbox"), params, gopts,
                _resolve_clip(parcel.get("clip") or body.get("clip")))
            for lab, ent in labels:
                if lab in keys:
                    parcel[lab] = {
                        "date": ent.get("date") or ent.get("period"),
                        "arrays": {"FVC": arrays[(lab, "FVC")]}}
            rebuilt_series = []
            for i, s in enumerate(series_list):
                if not isinstance(s, dict):
                    continue
                lab = f"series_{i}"
                if _spec_needs_arrays(s):
                    rebuilt_series.append({
                        "date": s.get("date") or s.get("period"),
                        "arrays": {"FVC": arrays[(lab, "FVC")]}})
                else:
                    rebuilt_series.append(s)
            if rebuilt_series:
                parcel["series"] = rebuilt_series
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"趋势数据生成失败：{e}")
    try:
        return mining.v15_trend_data(body.get("report") or {},
                                     parcel,
                                     breaks=body.get("breaks"))
    except Exception as e:
        raise HTTPException(400, f"趋势数据生成失败：{e}")


# ---------------- M10 制图 / 报告 / 归档（V1.6） ----------------
@app.get("/api/reporting/dependencies")
def api_reporting_dependencies():
    return reporting_mod.dependency_report()


def _safe_stem(text: str, limit: int = 40) -> str:
    return re.sub(r"[\\/:*?\"<>|]", "_", str(text or ""))[:limit].strip() or "专题图"


def _unique_base(out_dir: str, stem: str) -> str:
    """同名不同期间/重复导出不覆盖：已有同名文件时追加序号。"""
    base = os.path.join(out_dir, _safe_stem(stem, 60))
    if not os.path.exists(base + ".png") and not os.path.exists(base + ".pdf"):
        return base
    i = 2
    while (os.path.exists(f"{base}_{i}.png") or os.path.exists(f"{base}_{i}.pdf")
           or os.path.exists(f"{base}_{i}.docx") or os.path.exists(f"{base}_{i}.zip")):
        i += 1
    return f"{base}_{i}"


def _reporting_url(path: str | None) -> str | None:
    """把 results 目录下的文件转成可下载链接。"""
    if not path:
        return None
    try:
        root = os.path.abspath(get_results_root())
        ap = os.path.abspath(path)
        if ap.startswith(root + os.sep):
            rel = os.path.relpath(ap, root).replace(os.sep, "/")
            return f"/api/reporting/file?path={rel}"
    except Exception:
        pass
    return None


def _flow_run_results(run: dict) -> dict:
    """从运行记录步骤输出提取 {INDEX: {tif, scene_id, ...}}（仅存在文件）。"""
    out = {}
    for st in run.get("steps") or []:
        if st.get("step") == "process" and isinstance(st.get("outputs"), dict):
            for r in st["outputs"].get("results") or []:
                if r.get("index") and r.get("tif") and os.path.isfile(r.get("tif")):
                    out[str(r["index"]).upper()] = r
    return out


def _collect_run_archive_items(run: dict) -> list:
    """从运行记录步骤输出汇总可归档成果（指数栅格/统计/图斑/报告附件），按真实文件过滤。"""
    items, seen = [], set()

    def add(iid, cat, src, sub=""):
        if not src or not os.path.isfile(src):
            return
        key = os.path.abspath(src)
        if key in seen:
            return
        seen.add(key)
        items.append({"id": iid, "category": cat, "src": src,
                      **({"subdir": sub} if sub else {})})

    for st in run.get("steps") or []:
        step = st.get("step")
        out = st.get("outputs") if isinstance(st.get("outputs"), dict) else {}
        if step == "process":
            for r in out.get("results") or []:
                idx = r.get("index") or "result"
                sid = r.get("scene_id") or st.get("seq")
                add(f"raster_{idx}_{sid}", "03遥感指数成果", r.get("tif"))
                add(f"preview_{idx}_{sid}", "08专题地图", r.get("preview_fs"))
                if r.get("out_dir"):
                    add(f"stats_{idx}_{sid}", "11数据质量及处理记录",
                        os.path.join(r["out_dir"], "stats.json"), sub=str(idx))
        elif step == "stats":
            for k, p in (out.get("files") or {}).items():
                if isinstance(p, str):
                    add(f"zone_stats_{k}", "05监测分区统计", p)
        elif step == "patches":
            for k, p in (out.get("files") or {}).items():
                if isinstance(p, str):
                    add(f"patches_{k}", "07变化图斑", p)
        elif step == "report":
            rid = out.get("report_id")
            rec = None
            if rid:
                try:
                    rec = flow_reports_mod.get_report(rid)
                except Exception:
                    rec = None
            for k, p in ((rec or {}).get("artifacts") or {}).items():
                add(f"report_{k}", "10监测报告", p)
    return items


def _pick_flow_run(project_id: str | None, period: str | None,
                   run_id: str | None = None) -> dict:
    if run_id:
        try:
            return flow_mod.get_run(run_id)
        except Exception as e:
            raise HTTPException(400, f"运行记录不存在：{run_id}（{e}）")
    if not project_id or not period:
        raise HTTPException(400, "缺少项目或期间：请选择项目与期次（或指定 run_id）")
    rows = flow_mod.list_runs(project_id=project_id, period=period)
    good = [r for r in rows if r.get("status") in ("success", "partial")
            and _flow_run_results(r)]
    if not good:
        raise HTTPException(400, f"缺少图层：项目 {project_id} 期间 {period} 尚无带计算成果的运行"
                                 f"（请先完成该期流程运行）")
    good.sort(key=lambda r: (int(r.get("seq") or 0), r.get("created_at") or ""))
    return good[-1]


def _read_geo_tif(path: str):
    import rasterio
    with rasterio.open(path) as ds:
        arr = ds.read(1).astype("float32")
        if ds.nodata is not None:
            arr[arr == ds.nodata] = np.nan
        prof = {"transform": ds.transform, "height": ds.height,
                "width": ds.width, "crs": ds.crs, "nodata": ds.nodata}
    return arr, prof


def _resolve_map_rasters(body: dict):
    """从项目与运行记录解析专题图图层；显式传 rasters 路径时直接使用。"""
    raw = body.get("rasters")
    if raw:
        return raw, body.get("metadata"), body.get("boundary"), {}
    kind = body.get("kind", "single")
    project_id = body.get("project_id")
    period = body.get("period")
    index = body.get("index") or body.get("layer")
    layers = body.get("layers") or []
    if not index and layers:
        index = layers[0]
    info = {"run_ids": [], "periods": []}
    if kind in ("compare", "difference"):
        periods = body.get("periods") or []
        pairs = []
        if len(periods) >= 2:
            pairs = [(body.get("base_period") or periods[0], body.get("base_run_id"), None),
                     (period or periods[1], body.get("run_id"), None)]
        else:
            bp, rb = body.get("base_period"), body.get("base_run_id")
            if not (bp and period):
                raise HTTPException(400, "对比/差值图需提供两个期间（periods 或 base_period + period）")
            pairs = [(bp, rb, None), (period, body.get("run_id"), None)]
        specs = []
        for p, rid, _ in pairs:
            run = _pick_flow_run(project_id, p, rid)
            results = _flow_run_results(run)
            if not results:
                raise HTTPException(400, f"缺少图层：期间 {p} 的运行 {run['run_id']} 无计算成果")
            idx = (index or ("NDVI" if "NDVI" in results else sorted(results)[0])).upper()
            if idx not in results:
                raise HTTPException(400, f"缺少图层：期间 {p} 的运行 {run['run_id']} 无 {idx} 成果"
                                         f"（现有：{', '.join(sorted(results))}）")
            info["run_ids"].append(run["run_id"])
            info["periods"].append(run.get("period") or p)
            specs.append((run, results[idx], idx))
        (r1, a, idx), (r2, b, _) = specs[0], specs[1]
        arr_a, prof_a = _read_geo_tif(a["tif"])
        arr_b, prof_b = _read_geo_tif(b["tif"])
        from .indices import pipeline as _pl
        if arr_a.shape != arr_b.shape or tuple(prof_a["transform"])[:6] != tuple(prof_b["transform"])[:6]:
            arr_a, arr_b, prof_a = _pl._align_pair(arr_a, prof_a, arr_b, prof_b)
            prof_b = prof_a
        rasters = [
            {"array": arr_a, "profile": prof_a, "label": f"{idx} · {r1.get('period')}"},
            {"array": arr_b, "profile": prof_b, "label": f"{idx} · {r2.get('period')}"},
        ]
        meta = dict(body.get("metadata") or {})
        meta.setdefault("metric", idx)
        meta.setdefault("period", f"{r1.get('period')} → {r2.get('period')}")
        meta.setdefault("run_id", ",".join(info["run_ids"]))
        return rasters, meta, _map_boundary(body, project_id), info

    run = _pick_flow_run(project_id, period, body.get("run_id"))
    results = _flow_run_results(run)
    if not results:
        raise HTTPException(400, f"缺少图层：运行 {run['run_id']} 无计算成果（请先完成指数计算）")
    idx = (index or ("NDVI" if "NDVI" in results else sorted(results)[0])).upper()
    if idx not in results:
        raise HTTPException(400, f"缺少图层：运行 {run['run_id']} 无 {idx} 成果"
                                 f"（现有：{', '.join(sorted(results))}）")
    rec = results[idx]
    arr, prof = _read_geo_tif(rec["tif"])
    rasters = [{"array": arr, "profile": prof, "label": f"{idx} · {run.get('period')}"}]
    meta = dict(body.get("metadata") or {})
    meta.setdefault("metric", idx)
    meta.setdefault("period", run.get("period"))
    meta.setdefault("run_id", run["run_id"])
    info["run_ids"].append(run["run_id"])
    info["periods"].append(run.get("period"))
    return rasters, meta, _map_boundary(body, project_id or run.get("project_id")), info


def _map_boundary(body: dict, project_id: str | None):
    """按分区/项目边界提供叠加边界（缺少分区提前提示）。"""
    zid = body.get("zone_id")
    gj = None
    if zid:
        if not project_id:
            raise HTTPException(400, "按分区出图需提供 project_id")
        from . import projects as _projects
        zones = _projects.list_zones(project_id, active_only=True)
        z = next((x for x in zones if str(x.get("zone_id")) == str(zid)), None)
        if not z:
            raise HTTPException(400, f"缺少分区：项目 {project_id} 无分区 {zid}")
        gj = z.get("geojson")
    if not gj and body.get("boundary_geojson"):
        gj = body["boundary_geojson"]
    if not gj:
        return None
    from shapely.geometry import shape as _shape
    try:
        import geopandas as _gpd
    except Exception:
        return None
    return _gpd.GeoDataFrame([{"name": body.get("title") or "监测范围",
                               "geometry": _shape(gj)}], crs="EPSG:4326")


@app.post("/api/reporting/map")
def api_reporting_map(body: dict):
    """M10-01/02：六类专题图，300DPI PNG + PDF；可从项目与运行记录选图层/期间/分区。"""
    out_dir = os.path.join(get_results_root(), "maps")
    os.makedirs(out_dir, exist_ok=True)
    try:
        rasters, metadata, boundary, info = _resolve_map_rasters(body)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"图层解析失败：{e}")
    if not rasters:
        raise HTTPException(400, "缺少图层：未指定栅格或运行记录中无可用成果")
    tag = "_".join(str(p) for p in (info.get("periods") or []) if p)
    stem = str(body.get("title") or "专题图")
    if tag:
        stem = f"{stem}_{tag}"
    base = _unique_base(out_dir, stem)
    try:
        out = reporting_mod.render_thematic_map(
            base, title=body.get("title") or "专题图",
            rasters=rasters, kind=body.get("kind", "single"),
            paper=body.get("paper", "A4"),
            orientation=body.get("orientation", "landscape"),
            metadata=metadata, boundary=boundary,
            shared_scale=body.get("shared_scale"), dpi=int(body.get("dpi", 300)))
    except Exception as e:
        raise HTTPException(400, f"制图失败：{e}")
    if isinstance(out, dict):
        out["node"] = body.get("node")
        out["run_ids"] = info.get("run_ids") or []
        out["periods"] = info.get("periods") or []
        out["png_url"] = _reporting_url(out.get("png"))
        out["pdf_url"] = _reporting_url(out.get("pdf"))
        out["download_url"] = out["png_url"]
    return out


@app.post("/api/reporting/templates")
def api_reporting_templates(body: dict):
    """M10-01：一次导出 A3/A4 × 横/纵四套模板（独立目录防同名覆盖）。"""
    import time as _time
    out_dir = os.path.join(get_results_root(), "maps",
                           "tmpl_" + _time.strftime("%Y%m%d-%H%M%S") + f"_{os.urandom(2).hex()}")
    os.makedirs(out_dir, exist_ok=True)
    allowed = {"rasters", "metadata", "boundary", "kind", "shared_scale", "dpi"}
    kwargs = {k: v for k, v in body.items() if k in allowed and v is not None}
    if not kwargs.get("rasters"):
        try:
            rasters, metadata, boundary, _info = _resolve_map_rasters(body)
            kwargs["rasters"] = rasters
            if metadata and not kwargs.get("metadata"):
                kwargs["metadata"] = metadata
            if boundary is not None and not kwargs.get("boundary"):
                kwargs["boundary"] = boundary
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"图层解析失败：{e}")
    try:
        return reporting_mod.render_map_templates(
            out_dir, title=body.get("title") or "专题图", **kwargs)
    except Exception as e:
        raise HTTPException(400, f"模板制图失败：{e}")


def _compose_report_from_record(rec: dict) -> dict:
    from . import flow_reports as _fr
    payload = rec.get("payload") or {}
    indices = payload.get("indices") or {}
    thematic = []
    for idx, inf in indices.items():
        st = (inf.get("stats") or {}) if isinstance(inf, dict) else {}
        thematic.append({"metric": idx, "mean": st.get("mean"), "std": st.get("std"),
                         "min": st.get("min"), "max": st.get("max"),
                         "scene_id": (inf or {}).get("scene_id"),
                         "run_id": (inf or {}).get("run_id")})
    project_id = rec.get("project_id")
    from . import projects as _projects
    proj = _projects.get_project(project_id) or {}

    # 报告第 3 节整改：
    # 1) 批次号取创建运行的 run_id（原来为空）；2) 确认版不再写“待复核”概况；
    # 3) 数据清单按 (期次+场景+运行号) 去重并列出指数（原来同一场景重复三行）；
    # 4) 参数排成可读的“指数：键=值”条目，不再输出原始字典。
    status = rec.get("status") or "draft"
    status_label = {"draft": "待复核", "confirmed": "已确认"}.get(status, status)
    batch_id = (rec.get("created_by_run") or payload.get("run_id") or "")
    if status == "confirmed":
        note_txt = str(payload.get("notes") or "").replace("待复核版", "初版").replace("待复核", "初版")
        overview = (f"本报告为复核确认版（v{rec.get('version')}，确认人："
                    f"{rec.get('confirmed_by') or '—'}）。"
                    f"{note_txt}").strip()
    else:
        overview = payload.get("notes") or f"由运行 {batch_id or '—'} 生成的待复核草稿。"

    inv_map = {}
    for idx, inf in indices.items():
        if not isinstance(inf, dict):
            continue
        key = (rec.get("period"), inf.get("scene_id"), inf.get("run_id"))
        row = inv_map.setdefault(key, {"period": rec.get("period"),
                                       "scene_id": inf.get("scene_id"),
                                       "run_id": inf.get("run_id"), "indices": []})
        row["indices"].append(idx)
    for k in list(inv_map):
        inv_map[k]["indices"] = sorted(set(inv_map[k]["indices"]))
    inventory = list(inv_map.values())

    methods = []
    for k, v in (payload.get("params") or {}).items():
        if isinstance(v, dict) and v:
            detail = "，".join(f"{kk}={vv}" for kk, vv in sorted(v.items()))
            methods.append(f"{k}：{detail}")
        elif v in (None, {}, ""):
            methods.append(f"{k}：默认参数")
        else:
            methods.append(f"{k}：{v}")
    _snap = payload.get("params_snapshot")
    if not isinstance(_snap, dict):
        _rec = payload.get("reclamation")
        if isinstance(_rec, dict) and isinstance(_rec.get("params_snapshot"), dict):
            _snap = _rec.get("params_snapshot")
    if isinstance(_snap, dict) and _snap.get("version"):
        try:
            from .params_snapshot import snapshot_lines as _snap_lines
            for _ln in _snap_lines(_snap):
                if _ln not in methods:
                    methods.append(_ln)
        except Exception:
            pass

    # 图斑带出现日期，复核意见随事件单列（不再仅一行确认人）
    patches = (payload.get("patches") or [])[:200]
    review_lines = [f"复核人：{rec.get('confirmed_by') or '—'}"]
    for p in patches:
        if p.get("review_status") in ("confirmed", "rejected", "field_check"):
            review_lines.append(
                f"图斑 {p.get('patch_id')}（{p.get('date') or '日期待核对'}）"
                f"{p.get('review_status')}：{p.get('review_reason') or ''}")

    return {
        "title": (f"{proj.get('name') or project_id} · {rec.get('period')} 监测报告"
                  f"（{status_label} v{rec.get('version')}）"),
        "project": {"name": proj.get("name") or project_id,
                    "number": proj.get("number") or "",
                    "period": rec.get("period"), "batch_id": batch_id,
                    "version": rec.get("version"), "status": status_label},
        "overview": overview,
        "data_inventory": inventory,
        "methods": methods,
        "quality": {"template": payload.get("template") or rec.get("template") or {},
                    "period_window": payload.get("period_window"),
                    "baseline_provenance": payload.get("baseline_provenance")},
        "thematic_results": thematic,
        "zoning_stats": (payload.get("zone_records") or payload.get("areas") or []),
        "cross_period_stats": [],
        "params_snapshot": _snap if isinstance(_snap, dict) else None,
        "reclamation": payload.get("reclamation") or {},
        "patches": patches,
        "limitations": ["遥感结果仅作线索，未经现场核查不得宣称成因或治理验收",
                        "缺测期不写改善/退化结论"],
        "review_opinion": "；".join(review_lines),
        "attachment_index": [os.path.basename(v) for v in (payload.get("files") or {}).values()
                             if isinstance(v, str)],
    }


@app.post("/api/reporting/report")
def api_reporting_report(body: dict):
    """M10-04：可编辑 Word + PDF；可从报告版本或运行记录生成，同名不覆盖。"""
    out_dir = os.path.join(get_results_root(), "reports")
    os.makedirs(out_dir, exist_ok=True)
    report_id = body.get("report_id")
    rec = None
    report = body.get("report")
    if report_id:
        try:
            rec = flow_reports_mod.get_report(report_id)
        except Exception as e:
            raise HTTPException(404, f"报告版本不存在：{report_id}（{e}）")
        report = _compose_report_from_record(rec)
        if body.get("title"):
            report["title"] = body["title"]
    elif (not isinstance(report, dict) or not report.get("thematic_results")) and (
            body.get("run_id") or (body.get("project_id") and body.get("period"))):
        run = _pick_flow_run(body.get("project_id"), body.get("period"), body.get("run_id"))
        rows = flow_reports_mod.list_reports(project_id=run.get("project_id"),
                                             period=run.get("period"))
        pick = next((r for r in reversed(sorted(rows, key=lambda r: int(r.get("version") or 0)))
                     if r.get("created_by_run") == run["run_id"]), None) or (rows[-1] if rows else None)
        if pick:
            report = _compose_report_from_record(pick)
        else:
            results = _flow_run_results(run)
            stats = []
            for st in run.get("steps") or []:
                if st.get("step") == "stats" and isinstance(st.get("outputs"), dict):
                    stats = st["outputs"].get("summary") or []
            report = {
                "title": body.get("report", {}).get("title") if isinstance(body.get("report"), dict) else None,
                "project": {"name": run.get("project_id"), "period": run.get("period"),
                            "batch_id": run["run_id"]},
                "overview": f"由运行 {run['run_id']} 生成监测报告。",
                "data_inventory": [{"period": run.get("period"), "index": k,
                                    "scene_id": v.get("scene_id")}
                                   for k, v in results.items()],
                "methods": [f"{k} 参数：{v}" for k, v in (run.get("params") or {}).items()],
                "quality": {}, "thematic_results": [
                    {"metric": k, "scene_id": v.get("scene_id"),
                     "stats": v.get("stats")} for k, v in results.items()],
                "zoning_stats": stats, "cross_period_stats": [], "reclamation": {},
                "patches": [], "limitations": ["遥感结果仅作线索，未经现场核查不得宣称成因或治理验收"],
                "review_opinion": "", "attachment_index": [],
            }
        if not report.get("title"):
            report["title"] = f"{run.get('project_id')} · {run.get('period')} 监测报告"
        report["project"] = dict(report.get("project") or {},
                                 period=run.get("period"), batch_id=run["run_id"])
    if not isinstance(report, dict):
        raise HTTPException(400, "report 必须是对象（或提供 report_id / run_id）")
    if isinstance(body.get("reclamation"), dict) and not report.get("reclamation"):
        report["reclamation"] = body["reclamation"]
    _ps = body.get("params_snapshot")
    if not isinstance(_ps, dict):
        _rc = report.get("reclamation")
        if isinstance(_rc, dict) and isinstance(_rc.get("params_snapshot"), dict):
            _ps = _rc.get("params_snapshot")
    if not isinstance(_ps, dict) and isinstance(report.get("params_snapshot"), dict):
        _ps = report.get("params_snapshot")
    if isinstance(_ps, dict) and _ps.get("version"):
        report["params_snapshot"] = _ps
    stem = str(report.get("title") or "监测报告")
    if rec:
        stem = f"{stem}_{rec['report_id']}"
    base = _unique_base(out_dir, stem)
    docx = base + ".docx"
    try:
        figures = body.get("figures")
        out = reporting_mod.write_monitoring_report(
            docx, report=report, figures=figures, pdf_path=base + ".pdf")
    except Exception as e:
        raise HTTPException(400, f"报告生成失败：{e}")
    files = {"docx": out.get("docx"), "pdf": out.get("pdf")}
    out["docx_url"] = _reporting_url(out.get("docx"))
    out["pdf_url"] = _reporting_url(out.get("pdf"))
    out["download_url"] = out["docx_url"]
    if isinstance(_ps, dict) and _ps.get("version"):
        out["params_version"] = _ps.get("version")
        out["params_snapshot"] = {
            "version": _ps.get("version"), "method": _ps.get("method"),
            "method_label": _ps.get("method_label"), "source": _ps.get("source")}
    if rec:
        try:
            flow_reports_mod.attach_artifacts(rec["report_id"], files)
            out["report_id"] = rec["report_id"]
        except Exception:
            pass
    return out


@app.get("/api/reporting/file")
def api_reporting_file(path: str):
    """下载 results 目录下的制图/报告/归档成果（限制在 results 目录内）。"""
    root = os.path.abspath(get_results_root())
    ap = os.path.abspath(path if os.path.isabs(path) else os.path.join(root, path))
    if not (ap == root or ap.startswith(root + os.sep)):
        raise HTTPException(403, "仅允许下载成果目录内的文件")
    if not os.path.isfile(ap):
        raise HTTPException(404, f"文件不存在：{os.path.basename(ap)}")
    return FileResponse(ap, filename=os.path.basename(ap))


@app.post("/api/reporting/gis-bundle")
def api_reporting_gis_bundle(body: dict):
    """M10-03：GeoTIFF/SHP/GPKG/表格/样式打包，带相对路径与 sha256 清单。"""
    out_dir = os.path.join(get_results_root(), "gis")
    os.makedirs(out_dir, exist_ok=True)
    rasters = body.get("rasters")
    vectors = body.get("vectors")
    tables = body.get("tables")
    if (not rasters and not vectors) and (body.get("run_id")
                                          or (body.get("project_id") and body.get("period"))):
        run = _pick_flow_run(body.get("project_id"), body.get("period"), body.get("run_id"))
        results = _flow_run_results(run)
        rasters = [r["tif"] for r in results.values()]
        for st in run.get("steps") or []:
            if st.get("step") == "patches" and isinstance(st.get("outputs"), dict):
                pf = (st["outputs"] or {}).get("files") or {}
                vectors = [p for k, p in pf.items()
                           if isinstance(p, str) and p.endswith((".gpkg", ".shp"))]
                if pf.get("csv"):
                    tables = list(tables or []) + [pf["csv"]]
    name = body.get("bundle_name", "gis_bundle")
    if body.get("project_id") or body.get("period"):
        name = f"{name}_{body.get('period') or ''}_{os.urandom(1).hex()}"
    try:
        out = reporting_mod.export_gis_bundle(
            out_dir, rasters=rasters, vectors=vectors,
            tables=tables, styles=body.get("styles"),
            bundle_name=name)
    except Exception as e:
        raise HTTPException(400, f"GIS 成果打包失败：{e}")
    if isinstance(out, dict):
        out["download_url"] = _reporting_url(out.get("zip"))
    return out


def _augment_confirmed_report_items(items: list, meta: dict) -> list:
    """V07：整批归档时把确认版报告的实际导出件（Word/PDF）并入归档清单。

    优先按 meta.report_id 精确定位；否则取 meta.project + meta.period 的最新确认版。
    已按相同路径存在的条目不重复加入；只补真实存在且登记为报告附件的文件。
    """
    rec = None
    try:
        rid = meta.get("report_id")
        if rid:
            rec = flow_reports_mod.get_report(str(rid))
        elif meta.get("project") and meta.get("period"):
            rows = flow_reports_mod.list_reports(project_id=str(meta.get("project")),
                                                 period=str(meta.get("period")),
                                                 status="confirmed")
            if rows:
                rows.sort(key=lambda r: int(r.get("version") or 0))
                rec = rows[-1]
    except Exception:
        rec = None
    if not rec:
        return items
    have = {os.path.abspath(str(it.get("src"))) for it in items
            if isinstance(it, dict) and it.get("src")}
    arts = rec.get("artifacts") or {}
    for k in ("docx", "pdf"):
        p = arts.get(k)
        if not p or not os.path.isfile(p):
            continue
        ap = os.path.abspath(p)
        if ap in have:
            continue
        items.append({"id": f"report_{k}", "category": "10监测报告", "src": p,
                      "version": f"v{rec.get('version')}",
                      "report_id": rec.get("report_id")})
        have.add(ap)
    return items


@app.post("/api/reporting/archive")
def api_reporting_archive(body: dict):
    """M10-05：11 类目录归档、整批或选择性导出，文件名规范防覆盖。

    未显式给 items 时按项目+期次（或 run_id）自动汇总该次运行的真实成果；
    无成果可归档或指定成果均不存在时返回 400，不得以空清单报成功。
    整批归档（未给 selective_ids）自动并入该期最新确认版报告的 Word 与 PDF。
    """
    out_dir = os.path.join(get_results_root(), "archives")
    os.makedirs(out_dir, exist_ok=True)
    meta = dict(body.get("meta") or {})
    items = [it for it in (body.get("items") or []) if isinstance(it, dict)]
    if not items and not body.get("selective_ids"):
        run_id, project_id, period = body.get("run_id"), body.get("project_id"), body.get("period")
        if run_id or (project_id and period):
            run = _pick_flow_run(project_id, period, run_id)
            items = _collect_run_archive_items(run)
            meta.setdefault("project", run.get("project_id"))
            meta.setdefault("period", run.get("period"))
            meta.setdefault("run_id", run.get("run_id"))
    # R4-02 收尾：参数快照与复垦结果随归档固化（虚拟文件写入包内，清单含 sha256）
    _arch_ps = body.get("params_snapshot") if isinstance(body.get("params_snapshot"), dict) else meta.get("params_snapshot")
    _arch_rec = body.get("reclamation") if isinstance(body.get("reclamation"), dict) else None
    if not isinstance(_arch_ps, dict) and isinstance(_arch_rec, dict) \
            and isinstance(_arch_rec.get("params_snapshot"), dict):
        _arch_ps = _arch_rec.get("params_snapshot")
    if isinstance(_arch_ps, dict) and _arch_ps.get("version"):
        meta["params_snapshot"] = _arch_ps
        meta.setdefault("params_version", _arch_ps.get("version"))
        if not any(it.get("id") == "params_snapshot" for it in items):
            items.append({
                "id": "params_snapshot", "category": "11数据质量及处理记录",
                "filename": f"参数快照_{_arch_ps.get('version')}.json",
                "content": _json.dumps(_arch_ps, ensure_ascii=False, indent=2)})
    if isinstance(_arch_rec, dict) and not any(
            it.get("id") in ("reclamation_result", "reclamation_json") for it in items):
        _ver = (_arch_ps or {}).get("version") or _arch_rec.get("params_version") or "noversion"
        items.append({
            "id": "reclamation_result", "category": "06多期变化分析",
            "filename": f"复垦评价_{_ver}.json",
            "content": _json.dumps(_arch_rec, ensure_ascii=False, indent=2)})
    selective = bool(body.get("selective_ids"))
    meta.setdefault("archive_mode", "selective" if selective else "full_batch")
    if not selective:
        items = _augment_confirmed_report_items(items, meta)
    if not items:
        raise HTTPException(400, "归档失败：没有可归档的成果（请先完成项目期次运行，或指定要归档的成果）")
    name = reporting_mod.build_archive_name(meta)
    zp = os.path.join(out_dir, name + ".zip")
    if os.path.exists(zp):
        i = 2
        while os.path.exists(os.path.join(out_dir, f"{name}_{i}.zip")):
            i += 1
        zp = os.path.join(out_dir, f"{name}_{i}.zip")
    try:
        out = reporting_mod.archive_batch(
            zp, items=items, meta=meta, selective_ids=body.get("selective_ids"))
    except Exception as e:
        raise HTTPException(400, f"归档失败：{e}")
    if not int((out or {}).get("files") or 0):
        try:
            os.remove(zp)
        except OSError:
            pass
        raise HTTPException(400, "归档失败：指定的成果文件均不存在，未生成归档包")
    if isinstance(out, dict):
        out["zip"] = zp
        out["archive_mode"] = meta.get("archive_mode")
        out["download_url"] = _reporting_url(zp)
    return out


@app.post("/api/reports/{report_id}/archive")
def api_report_archive(report_id: str, body: dict | None = None):
    """把已确认/待复核报告及其附件按 11 类目录归档，返回可下载的 zip。"""
    body = body or {}
    try:
        rec = flow_reports_mod.get_report(report_id)
    except Exception as e:
        raise HTTPException(404, f"报告不存在：{report_id}（{e}）")
    items = []
    for k, p in (rec.get("artifacts") or {}).items():
        if isinstance(p, str) and os.path.isfile(p):
            items.append({"id": f"report_{k}", "category": "10监测报告", "src": p})
    for it in body.get("items") or []:
        if isinstance(it, dict):
            items.append(it)
    meta = {"project": rec.get("project_id"), "period": rec.get("period"),
            "report_id": report_id, "version": rec.get("version"),
            "status": rec.get("status")}
    meta.update(body.get("meta") or {})
    _rec_payload = rec.get("payload") or {}
    _rec_ps = _rec_payload.get("params_snapshot")
    if not isinstance(_rec_ps, dict):
        _rec_ps = body.get("params_snapshot") if isinstance(body.get("params_snapshot"), dict) else meta.get("params_snapshot")
    if isinstance(_rec_ps, dict) and _rec_ps.get("version"):
        meta["params_snapshot"] = _rec_ps
        meta.setdefault("params_version", _rec_ps.get("version"))
        if not any(it.get("id") == "params_snapshot" for it in items):
            items.append({
                "id": "params_snapshot", "category": "11数据质量及处理记录",
                "filename": f"参数快照_{_rec_ps.get('version')}.json",
                "content": _json.dumps(_rec_ps, ensure_ascii=False, indent=2)})
    out_dir = os.path.join(get_results_root(), "archives")
    os.makedirs(out_dir, exist_ok=True)
    name = reporting_mod.build_archive_name(meta)
    zp = os.path.join(out_dir, name + ".zip")
    if os.path.exists(zp):
        zp = os.path.join(out_dir, f"{name}_{report_id}.zip")
    try:
        out = reporting_mod.archive_batch(zp, items=items, meta=meta)
    except Exception as e:
        raise HTTPException(400, f"归档失败：{e}")
    if not int((out or {}).get("files") or 0):
        try:
            os.remove(zp)
        except OSError:
            pass
        raise HTTPException(400, "归档失败：该报告尚无已生成的报告文件或附件，未生成归档包")
    out["download_url"] = _reporting_url(zp)
    return out


@app.get("/api/reporting/archives")
def api_reporting_archives():
    return {"items": reporting_mod.list_archives(
        os.path.join(get_results_root(), "archives"))}


# ---------------- 诊断（RS-16 / RS-17） ----------------
@app.get("/api/diagnostics/storage")
def api_diagnostics_storage():
    """数据库连接关闭情况与高频写入耗时；历史加载三态（有效/损坏/缺失）。"""
    from . import task_store as _ts
    out = {"history_load": hist.last_load_status()}
    try:
        out["task_store"] = _ts.write_stats()
    except Exception as e:
        out["task_store"] = {"error": str(e)}
    return out


# ---------------- M04-04 业务模板与版本管理 ----------------
from . import templates as templates_mod        # noqa: E402


@app.get("/api/templates")
def api_templates(include_deleted: bool = False):
    items = templates_mod.list_templates(include_deleted=include_deleted)
    return {"items": items, "count": len(items),
            "builtin_count": len(templates_mod.BUILTIN_ORDER)}


@app.post("/api/templates/validate")
def api_templates_validate(body: dict):
    spec = body.get("spec") if isinstance(body.get("spec"), dict) else body
    probs = templates_mod.validate_template(spec)
    return {"ok": not probs, "problems": probs}


@app.post("/api/templates/check-selection")
def api_templates_check_selection(body: dict):
    try:
        return templates_mod.check_selection(
            body.get("template_id") or body.get("id"), body.get("version"),
            indices=body.get("indices") or [],
            sensor=body.get("sensor") or "sentinel")
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates")
def api_templates_create(body: dict):
    note = body.get("note", "")
    spec = body.get("spec") if isinstance(body.get("spec"), dict) else body
    try:
        return templates_mod.create_template(spec, note=note)
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.get("/api/templates/{tid}")
def api_template_get(tid: str, version: int | None = None):
    try:
        t = templates_mod.get_template(tid, version)
        t["versions"] = templates_mod.list_versions(tid)
        return t
    except templates_mod.TemplateError as e:
        raise HTTPException(404, str(e))


@app.get("/api/templates/{tid}/versions")
def api_template_versions(tid: str):
    try:
        return {"template_id": tid, "versions": templates_mod.list_versions(tid)}
    except templates_mod.TemplateError as e:
        raise HTTPException(404, str(e))


@app.get("/api/templates/{tid}/preview")
def api_template_preview(tid: str, version: int | None = None,
                         sensor: str | None = None):
    try:
        if sensor in (None, "", "all"):
            return templates_mod.preview_all_sensors(tid, version)
        return templates_mod.preview_dependencies(tid, version, sensor=sensor)
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.put("/api/templates/{tid}")
def api_template_update(tid: str, body: dict):
    note = body.get("note", "")
    patch = body.get("patch") if isinstance(body.get("patch"), dict) else {
        k: v for k, v in body.items() if k != "note"}
    try:
        return templates_mod.update_template(tid, patch, note=note)
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates/{tid}/copy")
def api_template_copy(tid: str, body: dict | None = None):
    body = body or {}
    try:
        return templates_mod.copy_template(
            tid, new_name=body.get("new_name"), new_id=body.get("new_id"),
            source_version=body.get("source_version"), note=body.get("note", ""))
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/templates/{tid}")
def api_template_delete(tid: str):
    try:
        return templates_mod.delete_template(tid)
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates/{tid}/restore")
def api_template_restore(tid: str):
    try:
        return templates_mod.restore_template(tid)
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates/{tid}/baseline")
def api_template_baseline(tid: str, body: dict):
    try:
        return templates_mod.fit_baseline(
            tid, body.get("version"), period=body.get("period", ""),
            samples=body.get("samples"), weights=body.get("weights"),
            note=body.get("note", ""))
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates/{tid}/tvdi-baseline")
def api_template_tvdi_baseline(tid: str, body: dict | None = None):
    """矿区干旱 TVDI：选择基准景拟合干湿边并冻结，供跨期复用（缺基准不静默切逐景）。"""
    body = body or {}
    try:
        if body.get("mode") == "fit" or body.get("dry_run"):
            return templates_mod.fit_tvdi_baseline(
                body.get("scene_id"), bbox=body.get("bbox"),
                clip=_resolve_clip(body.get("clip")),
                params=body.get("params"), gopts=body.get("gopts"))
        return templates_mod.set_tvdi_baseline(
            tid, body.get("version"), scene_id=body.get("scene_id"),
            edge_fixed=body.get("edge_fixed"), bbox=body.get("bbox"),
            clip=_resolve_clip(body.get("clip")), params=body.get("params"),
            note=body.get("note", ""))
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.get("/api/templates/{tid}/tvdi-baseline")
def api_template_tvdi_baseline_get(tid: str, version: int | None = None):
    return {"template_id": tid,
            "baseline": templates_mod.get_tvdi_baseline(tid, version)}


@app.post("/api/templates/{tid}/freeze")
def api_template_freeze(tid: str, body: dict | None = None):
    body = body or {}
    try:
        return templates_mod.freeze_template(tid, body.get("version"),
                                             note=body.get("note", ""))
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


@app.post("/api/templates/{tid}/render")
def api_template_render(tid: str, body: dict | None = None):
    body = body or {}
    try:
        return templates_mod.render_template(
            tid, body.get("version"), overrides=body.get("overrides"),
            sensor=body.get("sensor"))
    except templates_mod.TemplateError as e:
        raise HTTPException(400, str(e))


# ---------------- M04-05 批处理编排 ----------------
from . import batch as batch_mod        # noqa: E402


def _batch_runner(item: dict) -> dict:
    """批处理单项执行器：单景单指数同步计算，复用 run_indices 主链路。"""
    idx = item["index"]
    res = run_indices([item["scene_id"]], [idx],
                      params={idx: item.get("params") or {}})
    if not isinstance(res, list) or not res:
        return {"error": "计算无返回"}
    r = res[0]
    if r.get("error"):
        return {"error": str(r.get("error"))}
    return r


batch_mod.set_runner(_batch_runner)


@app.post("/api/batch")
def api_batch_create(body: dict):
    try:
        b = batch_mod.create_batch(
            body.get("items"), name=body.get("name", ""),
            project_id=body.get("project_id"), meta=body.get("meta"),
            template=body.get("template"), projects=body.get("projects"),
            periods=body.get("periods"), indices=body.get("indices"),
            scenes_by_period=body.get("scenes_by_period"),
            formula=body.get("formula"), params=body.get("params"))
    except batch_mod.BatchError as e:
        raise HTTPException(400, str(e))
    if body.get("run"):
        b = batch_mod.enqueue_batch(b["batch_id"])
    return b


@app.get("/api/batch")
def api_batch_list(project_id: str | None = None, status: str | None = None):
    items = batch_mod.list_batches(project_id=project_id, status=status)
    return {"items": items, "count": len(items), "queue": batch_mod.queue_status()}


@app.get("/api/batch/{batch_id}")
def api_batch_get(batch_id: str):
    try:
        return batch_mod.batch_view(batch_id)
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))


@app.post("/api/batch/{batch_id}/start")
def api_batch_start(batch_id: str):
    try:
        return batch_mod.enqueue_batch(batch_id)
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))


@app.post("/api/batch/{batch_id}/cancel")
def api_batch_cancel(batch_id: str):
    try:
        return batch_mod.cancel_batch(batch_id)
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))


@app.post("/api/batch/{batch_id}/retry")
def api_batch_retry(batch_id: str, body: dict | None = None):
    body = body or {}
    try:
        return batch_mod.retry_failed(batch_id, run=bool(body.get("run", True)))
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))


@app.get("/api/batch/{batch_id}/rows")
def api_batch_rows(batch_id: str):
    try:
        rows = batch_mod.batch_rows(batch_id)
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))
    return {"batch_id": batch_id, "rows": rows, "count": len(rows)}


@app.post("/api/batch/{batch_id}/export")
def api_batch_export(batch_id: str, body: dict | None = None):
    body = body or {}
    try:
        out_dir = body.get("out_dir") or os.path.join(get_results_root(),
                                                      "batch_exports")
        return batch_mod.export_batch(batch_id, out_dir=out_dir)
    except batch_mod.BatchError as e:
        raise HTTPException(404, str(e))


# ---------------- V2.0 升级/备份/迁移/回退（E2E-01） ----------------
@app.get("/api/upgrade/status")
def api_upgrade_status():
    """当前数据版本、是否需迁移、已有备份数"""
    st = migrate_mod.status()
    bdir = os.path.join(migrate_mod.DATA_DIR, migrate_mod.BACKUP_DIRNAME)
    st["backups"] = (sorted(f for f in os.listdir(bdir) if f.endswith(".zip"))
                     if os.path.isdir(bdir) else [])
    return st


@app.post("/api/upgrade/backup")
def api_upgrade_backup(body: dict | None = None):
    body = body or {}
    try:
        out = migrate_mod.backup(note=str(body.get("note") or "手动备份"))
    except Exception as e:
        raise HTTPException(400, f"备份失败：{e}")
    return {"ok": True, "backup": out["backup"], "files": out["files"],
            "manifest": out["manifest"]}


@app.post("/api/upgrade/migrate")
def api_upgrade_migrate(body: dict | None = None):
    body = body or {}
    try:
        return migrate_mod.migrate(backup_first=bool(body.get("backup_first", True)))
    except migrate_mod.MigrateError as e:
        raise HTTPException(400, str(e))


class UpgradeRollbackIn(BaseModel):
    backup: str | None = None      # 省略时用最近一次备份


@app.post("/api/upgrade/rollback")
def api_upgrade_rollback(q: UpgradeRollbackIn):
    path = q.backup or migrate_mod.latest_backup()
    if not path:
        raise HTTPException(400, "没有可用备份，无法回退")
    # 只允许回退 data/backups 目录内的备份包，防止任意路径读取
    root = os.path.abspath(migrate_mod.DATA_DIR)
    bdir = os.path.abspath(os.path.join(root, migrate_mod.BACKUP_DIRNAME))
    ap = os.path.abspath(path) if os.path.isabs(path) else os.path.abspath(
        os.path.join(bdir, path))
    if os.path.commonpath([bdir, ap]) != bdir:
        raise HTTPException(400, "备份路径必须位于 data/backups 目录内")
    try:
        return migrate_mod.rollback(ap)
    except migrate_mod.MigrateError as e:
        raise HTTPException(400, str(e))


# ---------------- 静态资源（必须最后注册，避免拦截 API 路由） ----------------
# 安全：不再挂载 data 目录（其中 credentials.json 含明文凭据，任何人都可下载）
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
