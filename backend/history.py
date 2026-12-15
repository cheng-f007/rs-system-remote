"""任务历史：下载与指数处理的持久化记录，可按原条件重放

设计要点
  · 每条记录同时保存「可重放的最小参数」与「结果摘要 / 产物列表」，所以服务重启后
    依然能重新下载或重新处理，不依赖内存里的任务对象。
  · 记录在任务创建时写入（状态 running），任务结束时由 tasks 的完成回调补全，
    读取时再与运行时任务对账（进度、状态、服务重启导致的断档）。
  · 存储 data/history.json，时间倒序，最多保留 CAP 条。
"""
import csv
import hashlib
import json
import os
import shutil
import threading
import time
import uuid

from . import tasks as task_registry
from .config import DATA_DIR

CAP = 400
_PATH = os.path.join(DATA_DIR, "history.json")
_lock = threading.RLock()

KIND_LABEL = {"download": "下载", "process": "指数处理"}
STATUS_LABEL = {"running": "进行中", "done": "已完成", "failed": "失败",
                "cancelled": "已取消", "interrupted": "已中断",
                "partial_success": "部分成功"}
SOURCE_LABEL = {"sentinel": "哨兵-2", "landsat": "Landsat 8/9"}
MASK_LABEL = {"none": "关闭", "cloud": "常规", "strict": "严格"}

# RS-17 历史文件加载状态：首次运行 / 正常 / 格式损坏 / 实际读写错误
LOAD_FIRST_RUN = "first_run"
LOAD_OK = "ok"
LOAD_CORRUPT = "corrupt"
LOAD_READ_ERROR = "read_error"
_last_load_status = LOAD_FIRST_RUN


# ---------------- 存储 ----------------
def _log(level: str, msg: str, *args) -> None:
    try:
        import logging
        getattr(logging.getLogger("rs-system.history"), level)(msg, *args)
    except Exception:
        pass


def classify_load(path: str | None = None) -> str:
    """RS-17：只读分类历史文件状态，不修改任何文件。

    返回 ``first_run``（文件不存在）/ ``ok`` / ``corrupt``（JSON/结构损坏）/
    ``read_error``（权限等实际 I/O 错误）。供测试与诊断区分三类行为。
    """
    path = path or _PATH
    if not os.path.exists(path):
        return LOAD_FIRST_RUN
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return LOAD_CORRUPT
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
        return LOAD_CORRUPT
    except OSError:
        return LOAD_READ_ERROR
    except Exception:
        return LOAD_READ_ERROR
    return LOAD_OK


def _load_with_status(path: str | None = None) -> tuple[list, str]:
    """加载历史，返回 (条目, 状态)。只有「格式损坏」才备份重建；读写错误不改名，
    避免把有权限问题的原始文件移走造成二次损失。"""
    global _last_load_status
    path = path or _PATH
    status = classify_load(path)
    if status == LOAD_FIRST_RUN:
        _last_load_status = status
        return [], status   # 首次运行：零损坏误报，直接空列表
    if status == LOAD_OK:
        _last_load_status = status
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return (data if isinstance(data, list) else []), status
        except Exception:
            status = LOAD_READ_ERROR  # 分类与读取之间被改动/锁定的极端情况
    if status == LOAD_CORRUPT:
        # 损坏：备份原文件后重建，避免下次 _save 静默覆盖导致历史永久丢失。
        try:
            bad = path + ".corrupt-" + time.strftime("%Y%m%d%H%M%S")
            os.replace(path, bad)
            _log("error", "历史文件格式损坏，已备份后重建（原文件保留）：%s -> %s",
                 path, bad)
        except OSError as e:
            _log("error", "历史文件格式损坏且备份失败：%s；错误：%s", path, e)
    else:  # READ_ERROR
        _log("error", "历史文件读取错误（原文件未改动）：%s；错误：%s", path, status)
    _last_load_status = status
    return [], status


def _load() -> list:
    items, _ = _load_with_status()
    return items


def last_load_status() -> str:
    """最近一次加载的状态（RS-17：首次运行 vs 损坏 vs 读错误）。"""
    return _last_load_status


def _save(items: list) -> None:
    os.makedirs(os.path.dirname(_PATH), exist_ok=True)
    tmp = _PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _PATH)


def _new_id() -> str:
    return f"{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4]}"


def _short(name: str, n: int = 34) -> str:
    name = str(name or "")
    return name if len(name) <= n else name[:n] + "…"


def _dir_size(path: str, max_files: int = 4000) -> int:
    """目录占用字节数（限制遍历数量，避免大目录拖慢历史列表）"""
    total, seen = 0, 0
    try:
        for root, _, files in os.walk(path):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except OSError:
                    pass
                seen += 1
                if seen >= max_files:
                    return total
    except OSError:
        pass
    return total


# ---------------- RS-01 运行隔离写入 ----------------
STAGE_TAG = "__stage__"
RUNS_TAG = "__runs__"
_run_id_lock = threading.Lock()
_run_id_counter = [0]


def new_run_id() -> str:
    """生成全局唯一运行编号（秒时间戳 + 单调计数 + 随机后缀），同秒两批不重名。"""
    with _run_id_lock:
        _run_id_counter[0] += 1
        seq = _run_id_counter[0]
    return f"{time.strftime('%Y%m%d%H%M%S')}-{seq:04d}-{uuid.uuid4().hex[:6]}"


def isolation_key(index: str, params: dict | None = None) -> str:
    """RS-01/RS-17：公式变体隔离键。

    用 registry.output_name 把「默认公式」与「非默认公式」映射到不同输出入口名，
    避免同批 EVI/EVI2、NDWI/NDWI_NIR、IBI/IBI_ASI 共用目录互相覆盖。
    registry 懒加载且失败回落基础名，保证 history 模块可独立导入（无循环依赖）。
    params 为空时返回基础名，与旧调用零回归。
    """
    if not params:
        return index
    try:
        from .indices import registry
        base = registry.output_name(index, params) or index
        p = params
        if (len(p) == 1 and index in p and isinstance(p[index], dict)):
            p = p[index]
        defaults = {}
        try:
            defaults = registry.default_params(index) or {}
        except Exception:
            defaults = {}
        extra = {}
        for k, v in (p or {}).items():
            if k == "formula":
                continue
            if k in defaults and v == defaults[k]:
                continue
            extra[k] = v
        if extra:
            raw = json.dumps(extra, sort_keys=True, default=str, ensure_ascii=False)
            tag = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
            return f"{base}@{tag}"
        return base
    except Exception:
        return index


MANIFEST_NAME = "manifest.json"
_publish_lock = threading.RLock()


def run_layout(root: str, scene_id: str, index: str, run_id: str,
               params: dict | None = None, project_id: str | None = None) -> dict:
    """给出一次运行的目录：临时构建 / 不可变发布 / 当前视图 / 旧版归档。

    隔离维度：项目 / 运行编号 / 场景 / 指数 / 公式变体（isolation_key）。
    每次运行拥有独立临时区与不可变运行目录；当前视图目录只做原子指针式发布，
    失败只清本次临时区，不影响历史版本与旧成果摘要。
    """
    key = isolation_key(index, params)
    scene_root = os.path.join(root, scene_id)
    proj = str(project_id or "_default")
    return {
        "run_id": run_id,
        "scene_id": scene_id,
        "index": index,
        "project_id": proj,
        "isolation_key": key,
        "scene_root": scene_root,
        "stage_dir": os.path.join(root, STAGE_TAG, proj, run_id, scene_id, key),
        "run_dir": os.path.join(root, RUNS_TAG, proj, run_id, scene_id, key),
        "final_dir": os.path.join(scene_root, key),
        "archive_dir": os.path.join(scene_root, RUNS_TAG, key, run_id),
    }


def begin_run(root: str, scene_id: str, index: str, run_id: str | None = None,
              params: dict | None = None, project_id: str | None = None) -> dict:
    """开始一次运行：仅创建本次临时目录，不触碰已发布的旧目录。"""
    run_id = run_id or new_run_id()
    layout = run_layout(root, scene_id, index, run_id, params=params,
                        project_id=project_id)
    os.makedirs(layout["stage_dir"], exist_ok=True)
    return layout


def _default_validate(stage_dir: str) -> None:
    if not os.path.isdir(stage_dir):
        raise RuntimeError(f"临时目录不存在：{stage_dir}")
    if not any(os.path.isfile(os.path.join(r, f))
               for r, _, fs in os.walk(stage_dir) for f in fs):
        raise RuntimeError("临时目录无产物，拒绝发布")


def abort_run(layout: dict) -> None:
    """失败只清理本次临时目录，旧目录保持不动。"""
    stage = (layout or {}).get("stage_dir")
    if stage and os.path.isdir(stage):
        shutil.rmtree(stage, ignore_errors=True)


def _mirror_tree(src: str, dst: str) -> None:
    """把不可变运行目录内容镜像到当前视图（优先硬链接，失败回退复制）。"""
    for r, _, fs in os.walk(src):
        for f in fs:
            if f == MANIFEST_NAME:
                continue
            sp = os.path.join(r, f)
            rel = os.path.relpath(sp, src)
            dp = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(dp), exist_ok=True)
            try:
                if os.path.exists(dp):
                    os.remove(dp)
                os.link(sp, dp)
            except OSError:
                shutil.copy2(sp, dp)


def commit_run(layout: dict, validator=None) -> dict:
    """校验临时目录 → 固化不可变运行目录 → 原子归档旧视图 → 原子发布新视图。

    不可变运行目录（__runs__/<项目>/<运行>/<场景>/<指数>）保存该次运行全部产物，
    旧历史记录即使当前视图被后续重算替换，也能按各自运行目录原样下载并校验摘要。
    任何失败只清理本次临时区并恢复旧视图，不破坏旧成果。
    """
    stage = layout["stage_dir"]
    final = layout["final_dir"]
    archive = layout["archive_dir"]
    run_dir = layout.get("run_dir") or os.path.join(
        os.path.dirname(final), RUNS_TAG, str(layout.get("run_id") or new_run_id()),
        layout.get("isolation_key") or os.path.basename(final))
    tmp_final = None
    archived = None
    old_moved = False
    with _publish_lock:
        try:
            (validator or _default_validate)(stage)
            os.makedirs(os.path.dirname(run_dir), exist_ok=True)
            if os.path.exists(run_dir):
                shutil.rmtree(run_dir, ignore_errors=True)
            os.replace(stage, run_dir)       # 临时区转为不可变运行记录
            manifest = build_artifact_manifest([run_dir], with_hash=True)
            digest = manifest_digest(manifest)
            with open(os.path.join(run_dir, MANIFEST_NAME), "w",
                      encoding="utf-8") as mf:
                json.dump({"run_id": layout.get("run_id"),
                           "project_id": layout.get("project_id"),
                           "scene_id": layout.get("scene_id"),
                           "index": layout.get("index"),
                           "isolation_key": layout.get("isolation_key"),
                           "manifest": manifest, "digest": digest},
                          mf, ensure_ascii=False, indent=2)
            if os.path.isdir(final):
                os.makedirs(os.path.dirname(archive), exist_ok=True)
                if os.path.exists(archive):
                    shutil.rmtree(archive, ignore_errors=True)
                os.replace(final, archive)   # 旧视图归档，仍可按清单取回
                archived, old_moved = archive, True
            tmp_final = final + ".new-" + str(layout.get("run_id") or "")
            if os.path.isdir(tmp_final):
                shutil.rmtree(tmp_final, ignore_errors=True)
            os.makedirs(tmp_final, exist_ok=True)
            _mirror_tree(run_dir, tmp_final)
            os.makedirs(os.path.dirname(final), exist_ok=True)
            os.replace(tmp_final, final)     # 原子发布：新结果瞬时生效
            tmp_final = None
        except Exception:
            abort_run(layout)
            if tmp_final and os.path.isdir(tmp_final):
                shutil.rmtree(tmp_final, ignore_errors=True)
            if old_moved and archived and os.path.isdir(archived) \
                    and not os.path.isdir(final):
                try:
                    os.replace(archived, final)
                except OSError:
                    pass
            raise
    return {
        "run_id": layout["run_id"],
        "final_dir": final,
        "run_dir": run_dir,
        "archived_dir": archived,
        "manifest": manifest,
        "manifest_digest": digest,
    }


def verify_run(run_dir: str) -> dict:
    """核对不可变运行目录与清单摘要：断电/篡改后用于一致性检查。"""
    mpath = os.path.join(run_dir, MANIFEST_NAME)
    if not os.path.isfile(mpath):
        return {"ok": False, "error": "缺少运行清单", "mismatches": []}
    try:
        with open(mpath, "r", encoding="utf-8") as f:
            rec = json.load(f)
    except Exception as e:
        return {"ok": False, "error": f"清单损坏：{e}", "mismatches": []}
    expected = rec.get("manifest") or {}
    mismatches = []
    for item in expected.get("files") or []:
        rel = item.get("rel") or ""
        fp = os.path.join(run_dir, rel)
        if not os.path.isfile(fp):
            mismatches.append({"rel": rel, "reason": "missing"})
        elif _file_sha256(fp) != item.get("sha256"):
            mismatches.append({"rel": rel, "reason": "digest_changed"})
    return {"ok": not mismatches, "digest": rec.get("digest"),
            "expected_digest": manifest_digest(expected),
            "mismatches": mismatches}


def recover_interrupted(root: str) -> dict:
    """进程重启/断电后的恢复清扫：只清遗留临时区与半成品新视图，不触碰已发布成果。"""
    removed_stages = 0
    removed_tmp = 0
    stage_root = os.path.join(root, STAGE_TAG)
    if os.path.isdir(stage_root):
        for name in os.listdir(stage_root):
            p = os.path.join(stage_root, name)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
                removed_stages += 1
    # 清理 final_dir 同级残留的 .new-* 临时发布目录
    for dirpath, dirnames, _ in os.walk(root):
        if os.path.basename(dirpath) in (STAGE_TAG, RUNS_TAG):
            dirnames[:] = []
            continue
        for d in list(dirnames):
            if ".new-" in d:
                shutil.rmtree(os.path.join(dirpath, d), ignore_errors=True)
                removed_tmp += 1
                dirnames.remove(d)
    return {"stages_removed": removed_stages, "tmp_views_removed": removed_tmp}


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def archive_hint(count: int, threshold: int = 400) -> str | None:
    """RS-07：产物超过阈值时给归档提示，系统不自动删除。"""
    if int(count or 0) > threshold:
        return (f"产物 {count} 条超过 {threshold} 条，建议归档旧批次"
                "（系统不会自动删除）")
    return None


def build_artifact_manifest(paths, with_hash: bool = False) -> dict:
    """RS-01/RS-07：完整产物清单（不截断）+ 总字节数。"""
    entries, total = [], 0
    for p in (paths or []):
        if os.path.isfile(p):
            pairs = [(p, os.path.basename(p))]
        elif os.path.isdir(p):
            pairs = [(os.path.join(r, n), os.path.relpath(os.path.join(r, n), p))
                     for r, _, ns in os.walk(p) for n in ns]
        else:
            continue
        for fp, rel in pairs:
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            item = {"path": fp, "rel": str(rel).replace("\\", "/"), "size": size}
            if with_hash:
                try:
                    item["sha256"] = _file_sha256(fp)
                except OSError:
                    item["sha256"] = ""
            entries.append(item)
            total += size
    count = len(entries)
    return {"files": entries, "count": count, "total_bytes": total,
            "archive_hint": archive_hint(count)}


def manifest_digest(manifest: dict | None) -> str:
    """不可变清单摘要：用于历史绑定，产物一旦变化摘要即改变。"""
    h = hashlib.sha256()
    for f in sorted((manifest or {}).get("files") or [],
                    key=lambda x: str(x.get("path") or "")):
        h.update("|".join([str(f.get("rel") or ""), str(f.get("size") or 0),
                           str(f.get("sha256") or "")]).encode("utf-8"))
    return h.hexdigest()


def freeze_result_dir(path: str | None) -> str | None:
    """建任务时固化实际结果目录（绝对 realpath），后续改默认路径不影响历史下载。"""
    if not path:
        return None
    return os.path.realpath(os.path.abspath(str(path)))


def run_summary_csv_name(run_id: str, stamp: str | None = None) -> str:
    """RS-01：汇总 CSV 带运行编号，同秒两批不重名。"""
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    return f"summary_{stamp}_{run_id}.csv"


def paginate(items, page: int = 1, page_size: int = 50) -> dict:
    """RS-07：通用分页——按需取回，不一次性堆给前端。"""
    items = list(items or [])
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = max(1, min(int(page_size), 500))
    except (TypeError, ValueError):
        page_size = 50
    total = len(items)
    pages = (total + page_size - 1) // page_size
    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "page": page, "page_size": page_size, "total": total, "pages": pages,
        "has_next": page < pages, "has_prev": page > 1,
    }


def manifest_page(entry_id: str, page: int = 1, page_size: int = 50) -> dict | None:
    """按历史条目分页取回产物清单（完整清单存于条目 manifest 中）。"""
    e = get(entry_id)
    if not e:
        return None
    manifest = e.get("manifest") or {}
    result = paginate(manifest.get("files") or [], page, page_size)
    result["count"] = manifest.get("count", 0)
    result["total_bytes"] = manifest.get("total_bytes", 0)
    result["archive_hint"] = manifest.get("archive_hint")
    return result


def bind_manifest(entry_id: str, manifest: dict | None,
                  result_dir: str | None = None) -> bool:
    """把不可变产物清单（及固化目录）绑定到历史记录（RS-01/RS-07）。"""
    with _lock:
        items = _load()
        for e in items:
            if e.get("id") == entry_id:
                e["manifest"] = manifest or {"files": [], "count": 0,
                                             "total_bytes": 0, "archive_hint": None}
                e["manifest_digest"] = manifest_digest(manifest)
                if result_dir is not None:
                    e["result_dir"] = freeze_result_dir(result_dir)
                _save(items)
                return True
    return False


def archive_stats() -> dict:
    """历史条目规模与归档提示（不自动删除任何记录）。"""
    with _lock:
        items = _load()
    n = len(items)
    return {"total": n, "cap": CAP, "archive_hint": archive_hint(n, CAP)}


# ---------------- RS-04 差值统计三态 ----------------
DIFF_AVAILABLE = "available"
DIFF_NO_VALID = "no_valid_pixels"
DIFF_FAILED = "computation_failed"
DIFF_STATE_LABEL = {DIFF_AVAILABLE: "可用", DIFF_NO_VALID: "无有效像元",
                    DIFF_FAILED: "计算失败"}
LOWER_IS_BETTER = frozenset({"LST", "TVDI", "BSI"})


def diff_stat_state(arr, th: float = 0.02, index: str = "", pxkm2: float = 0.0,
                    nv_full: int | None = None, lower_is_better: bool | None = None,
                    sample_max: int = 2_000_000) -> dict:
    """RS-04：差值统计三态（可被 app.py 直接接入 API 的 ``change`` 字段）。

    状态：``available``（可用）/ ``no_valid_pixels``（无有效像元）/ ``computation_failed``。
    · 真零变化（全部有限且为 0）→ available 且 stable_pct=100.0；
    · 全空值/NaN/Inf → no_valid_pixels，数值置 None 并给 reason，无方向性结论；
    · 计算异常 → computation_failed，同样置 None + reason。
    ``directional`` 仅在实际存在变好/变差时为真，避免对不可用结果下方向性结论。
    """
    lower = ((str(index).upper() in LOWER_IS_BETTER)
             if lower_is_better is None else bool(lower_is_better))
    out = {
        "state": DIFF_FAILED, "state_label": DIFF_STATE_LABEL[DIFF_FAILED],
        "reason": None, "threshold": th,
        "polarity": "lower_is_better" if lower else "higher_is_better",
        "valid_pct": 0.0, "improved_pct": None, "degraded_pct": None,
        "stable_pct": None, "improved_km2": None, "degraded_km2": None,
        "directional": False,
    }
    try:
        import numpy as np
        a = np.asarray(arr)
        n = int(a.size)
        if n > sample_max:
            step = max(1, int((n / sample_max) ** 0.5) + 1)
            sample = a[::step, ::step] if a.ndim >= 2 else a[::step]
        else:
            sample = a
        vm = np.isfinite(sample)
        nv = int(vm.sum())
        if nv == 0:
            out["state"] = DIFF_NO_VALID
            out["state_label"] = DIFF_STATE_LABEL[DIFF_NO_VALID]
            out["reason"] = "无有效像元（全为空值或 NoData）"
            return out
        vals = sample[vm]
        imp_mask = (vals < -th) if lower else (vals > th)
        deg_mask = (vals > th) if lower else (vals < -th)
        imp_pct = round(float(imp_mask.mean()) * 100, 1)
        deg_pct = round(float(deg_mask.mean()) * 100, 1)
        full = int(nv_full) if nv_full is not None else nv
        out.update({
            "state": DIFF_AVAILABLE,
            "state_label": DIFF_STATE_LABEL[DIFF_AVAILABLE],
            "valid_pct": round(float(vm.mean()) * 100, 1),
            "improved_pct": imp_pct, "degraded_pct": deg_pct,
            "stable_pct": round(100.0 - imp_pct - deg_pct, 1),
            "improved_km2": round(full * pxkm2 * imp_pct / 100.0, 2),
            "degraded_km2": round(full * pxkm2 * deg_pct / 100.0, 2),
            "directional": bool(imp_pct or deg_pct),
        })
        return out
    except Exception as e:
        out["state"] = DIFF_FAILED
        out["state_label"] = DIFF_STATE_LABEL[DIFF_FAILED]
        out["reason"] = f"计算失败：{type(e).__name__}: {e}"
        return out


# ---------------- 摘要文案 ----------------
def _title(kind: str, params: dict) -> str:
    p = params or {}
    if kind == "download":
        src = SOURCE_LABEL.get(p.get("source"), p.get("source") or "影像")
        name = p.get("name") or p.get("product_id") or "未命名产品"
        return f"{src} · {_short(name, 30)}"
    if kind == "process":
        idx = "+".join(p.get("indices") or []) or "指数"
        n = len(p.get("scene_ids") or [])
        return f"{idx} · {n} 景"
    return KIND_LABEL.get(kind, kind)


def _subtitle(kind: str, params: dict) -> str:
    p = params or {}
    if kind == "download":
        bits = []
        if p.get("date"):
            bits.append(str(p["date"])[:10])
        bits.append(f"格式 {p.get('format') or '默认'}")
        if p.get("dest"):
            bits.append(f"目录 {_short(p['dest'], 28)}")
        return " · ".join(bits)
    if kind == "process":
        opts = p.get("options") or {}
        bits = [f"掩膜 {MASK_LABEL.get(opts.get('mask') or 'cloud', '常规')}"]
        if opts.get("dilate"):
            bits.append(f"膨胀 {opts['dilate']}px")
        if opts.get("max_px"):
            bits.append(f"降采样上限 {opts['max_px']}")
        clip = p.get("clip") or {}
        if clip.get("name"):
            area = f" {clip['area_km2']}km²" if clip.get("area_km2") else ""
            if clip.get("approx"):
                # RS-09：近似重跑必须显式标注，不能只显示一个面积数字
                orig = clip.get("area_original_km2")
                tail = f"（矩形近似；原范围 {orig}km²）" if orig is not None else "（矩形近似）"
                bits.append(f"边界 {_short(clip['name'], 18)}{area}{tail}")
            else:
                bits.append(f"边界 {_short(clip['name'], 18)}{area}")
        if p.get("bbox"):
            bits.append("限 AOI 范围")
        return " · ".join(bits)
    return ""


# ---------------- 结果归档 ----------------
def _digest_download(result, params: dict):
    """下载结果 → (摘要, 产物)"""
    if not isinstance(result, dict):
        return None, []
    root = result.get("root")
    bands = result.get("bands") or {}
    size = _dir_size(root) if root else 0
    artifacts, preview = [], None
    if root:
        artifacts.append({"label": "影像目录", "path": root, "kind": "dir",
                          "size": size})
        for p in bands.values():
            if p.lower().endswith((".tif", ".tiff")):
                preview = p
                break
        if preview:
            artifacts.append({"label": "首个 GeoTIFF", "path": preview,
                              "kind": "file",
                              "size": os.path.getsize(preview) if os.path.exists(preview) else 0})
    summary = {"scene_id": result.get("scene_id"), "date": result.get("date") or "",
               "root": root, "size": size, "bands": len(bands),
               "format": params.get("format") or "默认"}
    return summary, artifacts


def _digest_process(result, params: dict):
    """处理结果 → (摘要, 产物)

    RS-03/RS-07：摘要带成功/失败/跳过计数与批处理状态；失败明细完整保留；
    产物清单（含总字节）完整不截断，展示用 artifacts 仍限量避免拖拽历史列表。
    """
    rows = result if isinstance(result, list) else []
    batch = task_registry.batch_summary(rows)
    ok = batch["success"]
    def _version_path(r: dict) -> str | None:
        """优先绑定不可变运行目录：即使当前视图被重算替换，旧记录仍可原样下载。"""
        p = r.get("tif")
        vd = r.get("version_dir")
        if vd and p:
            rel = os.path.basename(p)
            cand = os.path.join(vd, rel)
            if os.path.isfile(cand):
                return cand
            try:
                cand = os.path.join(vd, os.path.relpath(p, r.get("out_dir") or ""))
                if os.path.isfile(cand):
                    return cand
            except Exception:
                pass
        return p
    dirs, seen = [], set()
    for r in ok:
        d = r.get("version_dir") or r.get("out_dir")
        if d and d not in seen:
            seen.add(d)
            dirs.append(d)
    artifacts = []
    for r in ok[:40]:
        p = _version_path(r)
        try:
            size = os.path.getsize(p) if p else 0
        except OSError:
            size = 0
        artifacts.append({"label": f"{r.get('index')} · {_short(r.get('scene_id') or '', 22)}",
                          "path": p, "kind": "file", "size": size,
                          "run_id": r.get("run_id"),
                          "version_dir": r.get("version_dir"),
                          "manifest_digest": r.get("manifest_digest")})
    for d in dirs[:4]:
        artifacts.append({"label": f"结果目录 · {_short(os.path.basename(d), 20)}",
                          "path": d, "kind": "dir", "size": 0})
    # 完整清单：优先不可变版本目录；保留版本编号与摘要便于逐份校验
    version_dirs = [d for d in dirs if d]
    if version_dirs:
        manifest = build_artifact_manifest(version_dirs)
        manifest["versions"] = [{"run_id": r.get("run_id"),
                                 "version_dir": r.get("version_dir"),
                                 "digest": r.get("manifest_digest"),
                                 "index": r.get("index"),
                                 "scene_id": r.get("scene_id")}
                                for r in ok]
    else:
        manifest = build_artifact_manifest(
            [r["tif"] for r in ok if r.get("tif")] + dirs)
    summary = {
        "count": batch["success_count"],
        "failed": batch["failed_count"],
        "skipped": batch["skipped_count"],
        "total": batch["total"],
        "batch_status": batch["status"],
        "status": batch["status"],
        "indices": sorted({r.get("index") for r in ok if r.get("index")}),
        "scenes": sorted({r.get("scene_id") for r in ok if r.get("scene_id")}),
        "out_dirs": dirs,
        "size": manifest["total_bytes"],
        "artifact_count": manifest["count"],
        "manifest": manifest,
        "archive_hint": manifest.get("archive_hint"),
        "errors": task_registry.failure_rows(batch),
    }
    return summary, artifacts


def failures_csv(entry_id: str) -> str | None:
    """RS-03：导出某条历史的失败明细为 CSV（含 BOM，兼容 Excel）。"""
    e = get(entry_id)
    if not e:
        return None
    rows = (e.get("result") or {}).get("errors") or []
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["index", "scene_id", "error"])
    for r in rows:
        w.writerow([r.get("index") or "", r.get("scene_id") or "", r.get("error") or ""])
    return "\ufeff" + buf.getvalue()


def _digest(kind: str, result, params: dict):
    if kind == "download":
        return _digest_download(result, params)
    if kind == "process":
        return _digest_process(result, params)
    return None, []


# ---------------- 写入 ----------------
def add(kind: str, params: dict, task_id: str | None = None,
        result_dir: str | None = None, **meta) -> str:
    """新增一条记录（状态 running），返回记录 id。

    result_dir 在建任务时固化（RS-07），后续改默认结果根目录不影响历史下载。
    """
    params = params or {}
    entry = {
        "id": _new_id(),
        "kind": kind,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_ts": time.time(),
        "finished_at": None,
        "duration_s": None,
        "status": "running",
        "task_id": task_id,
        "title": _title(kind, params),
        "subtitle": _subtitle(kind, params),
        "params": params,
        "scene_ids": list(params.get("scene_ids") or []),
        "progress": 0.0,
        "message": "已排队",
        "result": None,
        "artifacts": [],
        "manifest": {"files": [], "count": 0, "total_bytes": 0,
                     "archive_hint": None},
        "manifest_digest": None,
        "result_dir": freeze_result_dir(result_dir),
        "error": None,
    }
    entry.update(meta or {})
    with _lock:
        items = _load()
        items.insert(0, entry)
        _save(items[:CAP])
    # 极快的任务可能在写入记录前就已结束，这里补一次对账，避免记录停在「进行中」
    if task_id:
        t = task_registry.get_task(task_id)
        if t and t.get("status") in ("done", "failed", "cancelled"):
            on_task_finish(t)
    return entry["id"]


def _apply_task(entry: dict, task: dict) -> None:
    """把运行时任务状态写回记录"""
    status = task.get("status")
    entry["status"] = status
    entry["error"] = task.get("error")
    entry["progress"] = task.get("progress", entry.get("progress") or 0)
    if task.get("message"):
        entry["message"] = task["message"]
    if status in ("done", "failed", "cancelled"):
        entry["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        entry["duration_s"] = round(
            time.time() - float(task.get("created") or time.time()), 1)
    if status == "done":
        summary, artifacts = _digest(entry["kind"], task.get("result"),
                                     entry.get("params") or {})
        entry["result"] = summary
        entry["artifacts"] = artifacts
        if summary and summary.get("manifest"):
            entry["manifest"] = summary["manifest"]
            entry["manifest_digest"] = manifest_digest(summary["manifest"])
        # RS-03：部分成功在历史层单独标记，便于筛选/看板识别
        if summary and summary.get("batch_status") == "partial_success":
            entry["status"] = "partial_success"
        if summary and summary.get("scene_id"):
            entry["scene_ids"] = [summary["scene_id"]]
        elif summary and summary.get("scenes"):
            entry["scene_ids"] = summary["scenes"]


def on_task_finish(task: dict) -> None:
    """由 tasks 的完成回调调用（任务进入终态时写回一次）"""
    tid = (task or {}).get("task_id")
    if not tid:
        return
    with _lock:
        items = _load()
        hit = False
        for e in items:
            if e.get("task_id") == tid:
                _apply_task(e, task)
                hit = True
                break
        if hit:
            _save(items)


# ---------------- 读取 ----------------
def _reconcile(items: list) -> bool:
    """把处于进行中的记录与运行时任务对账（进度/状态/服务重启断档）"""
    changed = False
    for e in items:
        if e.get("status") != "running":
            continue
        t = task_registry.get_task(e.get("task_id") or "")
        if not t:
            e["status"] = "interrupted"
            e["error"] = "服务重启或任务已丢失，最终状态未知"
            changed = True
            continue
        if t.get("progress") is not None:
            e["progress"] = t.get("progress")
        if t.get("message"):
            e["message"] = t["message"]
        if t.get("status") in ("running", "cancelling"):
            if t.get("status") == "cancelling":
                e["message"] = "正在取消…"
        else:
            _apply_task(e, t)
            changed = True
    return changed


def list_entries(kind: str | None = None, q: str | None = None,
                 limit: int = 120) -> list:
    with _lock:
        items = _load()
        if _reconcile(items):
            _save(items)
        out = items
    if kind and kind != "all":
        out = [e for e in out if e.get("kind") == kind]
    kw = (q or "").strip().lower()
    if kw:
        def hit(e):
            blob = " ".join([
                str(e.get("title") or ""), str(e.get("subtitle") or ""),
                " ".join(e.get("scene_ids") or []),
                str((e.get("params") or {}).get("product_id") or ""),
                " ".join((e.get("params") or {}).get("indices") or []),
            ]).lower()
            return kw in blob
        out = [e for e in out if hit(e)]
    return out[:max(1, min(int(limit or 120), 500))]


def get(entry_id: str) -> dict | None:
    with _lock:
        items = _load()
        if _reconcile(items):
            _save(items)
        for e in items:
            if e.get("id") == entry_id:
                return e
    return None


def remove(ids) -> int:
    ids = {ids} if isinstance(ids, str) else set(ids or [])
    if not ids:
        return 0
    with _lock:
        items = _load()
        kept = [e for e in items if e.get("id") not in ids]
        n = len(items) - len(kept)
        if n:
            _save(kept)
    return n


def clear(kind: str | None = None) -> int:
    """清空历史：kind 为空/all 时清全部，否则只清该类型"""
    with _lock:
        items = _load()
        if not kind or kind == "all":
            kept = []
        else:
            kept = [e for e in items if e.get("kind") != kind]
        n = len(items) - len(kept)
        if n:
            _save(kept)
    return n


def stats() -> dict:
    with _lock:
        items = _load()
    out = {"total": len(items), "download": 0, "process": 0,
           "running": 0, "failed": 0, "partial_success": 0, "bytes": 0}
    for e in items:
        out["download" if e.get("kind") == "download" else "process"] += 1
        if e.get("status") == "running":
            out["running"] += 1
        if e.get("status") == "failed":
            out["failed"] += 1
        if e.get("status") == "partial_success":
            out["partial_success"] += 1
        r = e.get("result") or {}
        try:
            out["bytes"] += int(r.get("size") or 0)
        except (TypeError, ValueError):
            pass
    return out
