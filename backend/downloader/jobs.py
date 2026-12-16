"""下载任务包装与按需资产编排（V1.3 / M03）

统一 fn(*args, update) 签名（供 API 与定时任务复用、便于重试）。
M03 新增：
- 资产并集：按模板/指数/预处理/预览/质量求所需波段并集（NDVI 与 FVC 共用红+近红，
  加 NDMI 只补缺失波段）；
- 下载前清单：必要/已缓存/缺失/需更新、体积、剩余空间、通道、分辨率；
- 资产缓存去重索引（来源/产品/处理版本/波段/分辨率/范围/校验）；
- 可暂停/恢复/取消/重试/切通道的下载任务状态机（不登记残缺产品）。
"""
import json
import os
import shutil
import threading
import time

from .. import config
from ..indices import registry as _index_registry
from . import landsat, sentinel

# 逻辑波段 -> 指数依赖（只列真实物理波段，共享波段自动去重）。
# R5-02：映射以 registry.needs_for 为唯一来源生成，覆盖全部指数与矿山模板
# （BSI/SAVI/NDBSI/NDBI/IBI/MNDWI/AWEI/NDWI/WET/EVI2/TVDI/UTFVI 等），
# 避免模板声明需要但下载计划漏列（如 BSI 缺 blue/swir1、RSEI 缺 swir2）。
# 若新增指数只需在 registry.ORDER/SPECS 登记，此处自动同步。
INDEX_BANDS = {
    name.lower(): tuple(_index_registry.needs_for(name))
    for name in _index_registry.ORDER
}
# 公式变体入口（NDWI 选 McFeeters G-NIR 时经 registry 动态补 SPEC，不在 ORDER）
INDEX_BANDS.setdefault("ndwi_nir", ("green", "nir"))


def _bands_for_index(index, params: dict | None = None) -> tuple:
    """解析指数名/别名/变体到物理波段依赖；未知返回空元组。

    D01：公式也参与波段依赖。调用方传入「最终参数」（含 formula 选择）时，
    以 registry.needs_for(index, params) 为唯一来源解析——NDWI 选原始
    McFeeters 式为 green/nir、默认 MNDWI 为 green/swir1；EVI 选 evi2 免蓝、
    AWEI 选 non_shadow 免蓝。未传 params 时沿用默认映射，保持历史零回归。
    """
    name = str(index or "").strip()
    if isinstance(params, dict) and params:
        # registry._variant 兼容 {index:{...}} 与 {...} 两种参数约定
        return tuple(_index_registry.needs_for(name, params))
    key = name.lower()
    if key in INDEX_BANDS:
        return tuple(INDEX_BANDS[key])
    entry = _index_registry.search_entry(name)
    if entry:
        if entry.lower() in INDEX_BANDS:
            return tuple(INDEX_BANDS[entry.lower()])
        return tuple(_index_registry.needs_for(entry))
    return ()
# 质量/预览辅助资产（不是可选装饰，是 M02 两步质量的必需项）
QUALITY_BANDS = {"scl": ("scl",), "qa": ("qa",)}
RESOLUTION_M = {"sentinel": {"blue": 10, "green": 10, "red": 10, "nir": 10,
                             "swir1": 20, "swir2": 20, "scl": 20,
                             "re": 20, "nir2": 20},
                "landsat": {k: 30 for k in
                            ("blue", "green", "red", "nir", "swir1", "swir2", "st", "qa")}}

CACHE_PATH = os.path.join(config.DATA_DIR, "asset_cache.json")
_LOCK = threading.RLock()


def download_sentinel(product_id, fmt, dest_root, update, need_red_edge=False):
    return sentinel.download(product_id, update, fmt=fmt or "bands",
                             dest_root=dest_root, need_red_edge=bool(need_red_edge))


def download_landsat(product_id, fmt, dest_root, product_name, update):
    # 主通道 USGS M2M 失败时自动切换备用通道（Planetary Computer）
    return landsat.download_product(product_id, update, fmt=fmt or "bands",
                                    dest_root=dest_root, product_name=product_name)


# ---------------- 资产并集与下载清单 ----------------
def params_for_index(params: dict | None, index) -> dict | None:
    """从全局参数表 {index:{...},...} 中取单个指数的最终参数（含公式选择）。

    D01：选景/下载计划/缓存补齐/计算必须共用同一份最终参数。支持三种入参：
    ① {index:{...}} 全量参数表；② 已是该指数的参数本体 {...}；③ None。
    """
    if not isinstance(params, dict) or not params:
        return None
    name = str(index or "").strip()
    entry = _index_registry.search_entry(name) or name
    for k in (name, entry):
        v = params.get(k)
        if isinstance(v, dict):
            return v
    # 单指数参数本体（键是 formula/端点等，而非指数名）
    if any(k in params for k in ("formula", "veg_min", "veg_max", "fvc_min", "fvc_max")):
        return params
    return None


def required_bands(indices: list | tuple, with_quality: bool = True,
                   quality_kind: str = "scl", params: dict | None = None) -> list:
    """求所需物理波段并集（有序、去重）。NDVI+FVC 仅红+近红，加 NDMI 只补 swir1。

    D01：params 为最终选参表，公式变体按 registry.needs_for 解析。
    """
    bands = []
    for idx in indices or []:
        for b in _bands_for_index(idx, params_for_index(params, idx)):
            if b not in bands:
                bands.append(b)
    if with_quality:
        for b in QUALITY_BANDS.get(quality_kind, ()):
            if b not in bands:
                bands.append(b)
    return bands


def needs_red_edge(indices: list | tuple, params: dict | None = None) -> bool:
    """所选指数是否需要红边资产（B05->re、B8A->nir2）。

    仅 NDRE 等红边指数需要；其余指数保持原下载体积不变。
    """
    return any("re" in _bands_for_index(i, params_for_index(params, i))
               for i in (indices or []))


def asset_key(source: str, product: str, version: str, band: str,
              resolution: int, extent: list | tuple | None = None) -> str:
    """资产去重键：来源/产品/处理版本/波段/分辨率/范围。范围参与键，防止小范围缓存误用全景。"""
    ext = ",".join(f"{float(v):.6f}" for v in (extent or []))
    return "|".join([str(source), str(product), str(version), str(band),
                     str(resolution), ext])


def bbox_contains(outer: list | tuple | None, inner: list | tuple | None) -> bool:
    """outer 范围是否完整包含 inner（经纬度 [w,s,e,n]）。None 表示未知范围。"""
    if not outer or not inner or len(outer) != 4 or len(inner) != 4:
        return False
    ow, os_, oe, on = [float(v) for v in outer]
    iw, is_, ie, in_ = [float(v) for v in inner]
    return ow <= iw and os_ <= is_ and oe >= ie and on >= in_


def free_space_bytes(path: str) -> int:
    try:
        return shutil.disk_usage(os.path.abspath(path)).free
    except Exception:
        return 0


def build_asset_plan(indices: list, product: dict, cached: dict | None = None,
                     version: str = "L2A", quality_kind: str = "scl",
                     dest_root: str | None = None, fmt: str = "bands",
                     params: dict | None = None) -> dict:
    """下载前清单：必要/已缓存/缺失/需更新 + 体积/剩余空间/通道/分辨率。

    cached: {asset_key: {path, checksum, extent, bytes}}（来自 asset_cache.json 或调用方）。
    product: {source, product_id, name, size_bytes?, bounds?}。
    params: D01 最终选参表（含公式），公式变体波段按 registry.needs_for 解析。
    """
    cached = cached or {}
    source = product.get("source", "sentinel")
    bands = required_bands(indices, with_quality=True,
                           quality_kind=quality_kind, params=params)
    extent = product.get("bounds") or product.get("bbox")
    needed, have, missing, update_ = [], [], [], []
    res_map = RESOLUTION_M.get(source, {})
    for band in bands:
        prod_id = product.get("product_id") or product.get("name")
        res = res_map.get(band, 30)
        key = asset_key(source, prod_id, version, band, res, extent)
        rec = cached.get(key)
        # 同波段但不同范围的缓存：小范围不能当全景用，标记为「需补齐」而非「缺失」
        sibling = None
        if not rec:
            # asset_key 无 extent 时以 "|" 结尾，直接用它做前缀（不再拼 "|"）
            prefix = asset_key(source, prod_id, version, band, res)
            for k, v in cached.items():
                if k.startswith(prefix):
                    sibling = v
                    break
        if not rec and sibling:
            update_.append({"band": band, "key": key, "reason": "缓存范围不足需补齐",
                            "cached_extent": sibling.get("extent")})
            needed.append(band)
            continue
        if not rec:
            missing.append({"band": band, "key": key, "resolution_m": res})
            needed.append(band)
        elif rec.get("stale") or (rec.get("path") and not os.path.exists(rec["path"])):
            update_.append({"band": band, "key": key, "reason": "源更新或损坏"})
            needed.append(band)
        elif extent and rec.get("extent") and not bbox_contains(rec["extent"], extent):
            # 缓存范围不足以覆盖本次请求（小范围缓存不得误用全景）
            update_.append({"band": band, "key": key, "reason": "缓存范围不足需补齐"})
            needed.append(band)
        else:
            have.append({"band": band, "key": key, "path": rec.get("path")})
    est_bytes = sum(int(rec.get("bytes") or 0) for rec in cached.values()
                    if rec.get("key") in [x["key"] for x in have])
    size = product.get("size_bytes")
    if size is None and missing:
        # 无官方体积时用经验值：分辨率越高、波段越多越大；仅作展示，非实际传输量
        size = sum(80 * 1024 * 1024 for _ in missing)
    root = dest_root or config.get_download_root()
    return {"product": product.get("name") or product.get("product_id"),
            "source": source, "fmt": fmt, "channel": _channel_name(source),
            "version": version, "necessary": bands, "cached": have,
            "missing": missing, "needs_update": update_, "need_download": needed,
            "estimated_bytes": int(size or 0), "cached_bytes": est_bytes,
            "free_bytes": free_space_bytes(root),
            "space_ok": free_space_bytes(root) >= int(size or 0),
            "resolution_m": {b: res_map.get(b, 30) for b in bands}}


def _channel_name(source: str) -> str:
    return {"sentinel": "CDSE", "landsat": "USGS M2M（失败切 Planetary Computer）",
            "gf": "本地导入", "lutan": "本地导入"}.get(source, source)


# ---------------- 资产缓存去重索引 ----------------
def _load_cache_unlocked() -> dict:
    if not os.path.exists(CACHE_PATH):
        return {}
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _save_cache_unlocked(cache: dict) -> None:
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CACHE_PATH)


def cache_put(record: dict) -> str:
    key = record.get("key") or asset_key(
        record["source"], record["product"], record["version"],
        record["band"], record["resolution"], record.get("extent"))
    with _LOCK:
        cache = _load_cache_unlocked()
        cache[key] = {**record, "key": key, "updated": time.time()}
        _save_cache_unlocked(cache)
    return key


def cache_get(key: str) -> dict | None:
    with _LOCK:
        return _load_cache_unlocked().get(key)


def cache_all() -> dict:
    with _LOCK:
        return _load_cache_unlocked()


def cache_verify(key: str) -> dict:
    """识别源更新与损坏：按校验值复核缓存文件。"""
    rec = cache_get(key)
    if not rec:
        return {"ok": False, "reason": "未缓存"}
    path = rec.get("path")
    if not path or not os.path.exists(path):
        return {"ok": False, "reason": "文件缺失（不完整场景需补齐）"}
    expected = rec.get("checksum")
    if expected:
        from .checksum import verify_file
        try:
            verify_file(path, expected=expected, algo=rec.get("checksum_algo", "md5"))
        except Exception as e:
            return {"ok": False, "reason": f"校验失败（需重取）：{e}"}
    return {"ok": True, "size": os.path.getsize(path)}


def mark_stale(product: str, source: str | None = None) -> int:
    """源更新时把相关缓存标记为需更新（不删除，保留历史证据）。"""
    n = 0
    with _LOCK:
        cache = _load_cache_unlocked()
        for k, rec in cache.items():
            if rec.get("product") == product and (source is None or rec.get("source") == source):
                rec["stale"] = True
                n += 1
        _save_cache_unlocked(cache)
    return n


def backfill_scene_assets(scene: dict) -> int:
    """兼容旧场景/不完整场景：按已识别波段补齐缓存索引（不重新下载）。"""
    n = 0
    for band, path in (scene.get("bands") or {}).items():
        if not path or not os.path.exists(path):
            continue
        asset_key(scene.get("source", "unknown"), scene.get("product_id") or scene.get("scene_id"),
                  scene.get("gf_level") or scene.get("level") or "unknown", band,
                        RESOLUTION_M.get(scene.get("source", ""), {}).get(band, 30),
                        scene.get("bounds"))
        cache_put({"source": scene.get("source"), "product": scene.get("product_id") or scene.get("scene_id"),
                   "version": scene.get("gf_level") or scene.get("level") or "unknown",
                   "band": band, "resolution": RESOLUTION_M.get(scene.get("source", ""), {}).get(band, 30),
                   "extent": scene.get("bounds"), "path": path,
                   "bytes": os.path.getsize(path), "scene_id": scene.get("scene_id")})
        n += 1
    return n


# ---------------- 可控制的下载任务 ----------------
class DownloadJob:
    """暂停/恢复/取消/重试/切通道的任务状态机。

    真实网络下载委托给 jobs.download_sentinel/download_landsat（它们复用
    stream_download 的续传语义）。取消通过 tasks.request_cancel 的共享 Event 传递；
    断网/取消时主通道失败不登记残缺产品（只有成功回调才写入缓存与场景注册）。
    """

    STATES = ("pending", "downloading", "paused", "resuming", "cancelled", "done", "failed")

    def __init__(self, kind: str, args: dict, product_id: str):
        self.kind = kind
        self.args = args
        self.product_id = product_id
        self.state = "pending"
        self.channel = "primary"
        self.progress = 0.0
        self.message = ""
        self.error = ""
        self.result = None
        self.net_bytes = 0        # 网络传输量（含重试/续传重复字节）
        self.saved_bytes = 0      # 最终落盘保存量
        self.history = []

    def _log(self, action: str):
        self.history.append({"action": action, "state": self.state,
                             "channel": self.channel, "ts": time.time()})

    def pause(self) -> bool:
        if self.state == "downloading":
            self.state = "paused"
            self._log("pause")
            return True
        return False

    def resume(self) -> bool:
        if self.state == "paused":
            self.state = "resuming"
            self._log("resume")
            return True
        return False

    def cancel(self) -> bool:
        if self.state in ("done", "cancelled"):
            return False
        self.state = "cancelled"
        self._log("cancel")
        return True

    def switch_channel(self, reason: str = "主通道失败"):
        self.channel = "fallback" if self.channel == "primary" else "primary"
        self.error = ""
        self._log(f"switch_channel:{reason}")

    def update(self, p: float, msg: str = ""):
        if self.state == "cancelled":
            from ..tasks import TaskCancelled
            raise TaskCancelled(self.product_id)
        if self.state == "paused":
            # 暂停：阻塞 until resume/cancel（状态机测试用 spin，真实下载时由 update 驱动）
            deadline = time.time() + 300
            while self.state == "paused" and time.time() < deadline:
                time.sleep(0.05)
            if self.state == "cancelled":
                from ..tasks import TaskCancelled
                raise TaskCancelled(self.product_id)
        self.progress = float(p)
        self.message = msg

    def run(self, retry: int = 2, space_required: int = 0):
        """执行下载；失败重试/切通道；空间不足直接失败；成功后仅登记完整产品。"""
        from ..tasks import TaskCancelled
        root = self.args.get("dest_root") or config.get_download_root()
        if space_required and free_space_bytes(root) < space_required:
            self.state = "failed"
            self.error = "磁盘空间不足，无法下载"
            self._log("space_insufficient")
            return self
        self.state = "downloading"
        for attempt in range(retry + 1):
            try:
                if self.state == "cancelled":
                    raise TaskCancelled(self.product_id)
                if self.kind == "sentinel":
                    # need_red_edge 由任务参数传入：仅 NDRE 等红边指数需要 B05/B8A
                    result = download_sentinel(
                        self.product_id, self.args.get("fmt", "bands"), root,
                        self.update, bool(self.args.get("need_red_edge")))
                else:
                    # 参数顺序须与 download_landsat(product_id, fmt, dest_root,
                    # product_name, update) 一致（旧代码把 update 与 product_name
                    # 对调，真实流程走 DownloadJob 下载 Landsat 时报
                    # 'function' object has no attribute 'strip'）。
                    result = download_landsat(
                        self.product_id, self.args.get("fmt", "bands"), root,
                        self.args.get("product_name"), self.update)
                if self.state == "cancelled":
                    raise TaskCancelled(self.product_id)
                self.result = result
                self.saved_bytes = _dir_size(result.get("root")) if isinstance(result, dict) else 0
                self.net_bytes = max(self.net_bytes, self.saved_bytes)
                self.state = "done"
                self._log("success")
                return self
            except TaskCancelled:
                self.state = "cancelled"
                self.error = "已取消，不登记残缺产品"
                self._log("cancelled_during_download")
                return self
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                self._log(f"fail_attempt_{attempt}")
                if attempt < retry:
                    self.switch_channel("失败重试")
                    continue
                self.state = "failed"
                return self
        return self

    def as_dict(self) -> dict:
        return {"product_id": self.product_id, "kind": self.kind, "state": self.state,
                "channel": self.channel, "progress": self.progress, "message": self.message,
                "error": self.error, "net_bytes": self.net_bytes,
                "saved_bytes": self.saved_bytes, "history": list(self.history)}


def _dir_size(path: str | None) -> int:
    if not path or not os.path.isdir(path):
        return 0
    total = 0
    for dp, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(dp, fn))
            except OSError:
                pass
    return total


# ---------------- M03-06：备选与扩大窗口 ----------------
def choose_fallback(candidates: list, rejected: dict, step_days: int = 5,
                    max_days: int = 30) -> dict:
    """第一候选不合格自动备选 / 按步长扩大窗口；达上限记缺测（不制造指数值）。"""
    for c in candidates:
        pid = c.get("product_id") or c.get("id")
        if pid not in rejected:
            return {"action": "fallback", "candidate": c}
    expanded = int(rejected.get("expanded_days") or 0) + step_days
    if expanded > max_days:
        return {"action": "missing", "reason": rejected.get("reason") or "全部候选不合格",
                "note": "达扩大窗口上限，记缺测，不制造指数值"}
    return {"action": "expand_window", "expanded_days": expanded, "max_days": max_days}
