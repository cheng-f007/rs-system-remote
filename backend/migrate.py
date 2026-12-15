# -*- coding: utf-8 -*-
"""旧版数据备份、迁移与回退（V2.0 / E2E-01）。

设计目标
--------
* **可回退**：迁移前自动生成 zip 备份 + manifest（每个文件 sha256、字节数），
  回退时逐文件校验摘要，恢复后与迁移前完全一致（原始文件摘要不变）。
* **幂等**：每次迁移先读 `data/schema_version.json`，已应用的步骤不再执行；
  即使重复运行也不会产生重复记录、不改写无变化文件。
* **不伪造追溯**：旧版历史缺少精确范围/面积信息时只追加
  `scope_precision="insufficient"` 标记，不凭空补造面积或图斑关系。
* **只动元数据**：影像、成果 TIF/PNG、上传目录一律不碰。

用法（命令行）
--------------
    python -m backend.migrate status            # 查看当前版本与是否需迁移
    python -m backend.migrate backup            # 只做备份
    python -m backend.migrate migrate           # 备份并迁移（幂等）
    python -m backend.migrate rollback <zip>    # 回退到指定备份
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

try:                                    # 作为包导入：python -m backend.migrate ...
    from . import config
except ImportError:                     # 直接按脚本运行：python backend\\migrate.py ...
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from backend import config

DATA_DIR = config.DATA_DIR
SCHEMA_VERSION = 2

# 迁移会读写（并纳入备份清单）的元数据文件；不存在则跳过，不主动创建
TRACKED_FILES = [
    "history.json", "projects.json", "schedules.json", "scenes.json",
    "app_settings.json", "scoring_config.json", "selection_overrides.json",
    "templates.json", "batches.json", "flow_runs.json", "report_versions.json",
]
# 本模块自己生成的迁移元数据（回退时若不在备份中则删除）
META_FILES = ["schema_version.json", "migrations_log.json"]
BACKUP_DIRNAME = "backups"


class MigrateError(RuntimeError):
    pass


def _root(data_dir: str | None) -> str:
    return os.path.abspath(data_dir or DATA_DIR)


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: str, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="rs-mig-", suffix=".tmp",
                               dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _digest(path: str) -> str:
    """内容摘要（JSON 用规范化序列化比较，避免键顺序/缩进差异误报）"""
    if path.endswith(".json"):
        try:
            obj = _read_json(path)
            return hashlib.sha256(
                json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()
        except Exception:
            pass
    return _sha256(path)


# ---------------- 版本 ----------------
def status(data_dir: str | None = None) -> dict:
    root = _root(data_dir)
    ver = _read_json(os.path.join(root, "schema_version.json"), {}) or {}
    cur = int(ver.get("schema_version") or 0)
    files = [f for f in TRACKED_FILES if os.path.exists(os.path.join(root, f))]
    return {
        "data_dir": root,
        "schema_version": cur,
        "target_version": SCHEMA_VERSION,
        "needs_migration": cur < SCHEMA_VERSION,
        "files": files,
        "has_backup": os.path.isdir(os.path.join(root, BACKUP_DIRNAME)),
    }


def latest_backup(data_dir: str | None = None) -> str | None:
    root = _root(data_dir)
    bdir = os.path.join(root, BACKUP_DIRNAME)
    if not os.path.isdir(bdir):
        return None
    zips = sorted((f for f in os.listdir(bdir) if f.endswith(".zip")),
                  reverse=True)
    return os.path.join(bdir, zips[0]) if zips else None


# ---------------- 备份 ----------------
def backup(data_dir: str | None = None, dest: str | None = None,
           note: str = "") -> dict:
    """把元数据文件打包为 zip，并写入含 sha256/字节数的 manifest。"""
    root = _root(data_dir)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dest = dest or os.path.join(root, BACKUP_DIRNAME,
                                f"backup_{stamp}_{int(time.time() * 1000) % 1000:03d}.zip")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    files = [f for f in TRACKED_FILES if os.path.exists(os.path.join(root, f))]
    manifest = {
        "app": "RS-System",
        "schema_version": status(root)["schema_version"],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir": root,
        "note": note,
        "files": {},
    }
    for name in files:
        p = os.path.join(root, name)
        manifest["files"][name] = {
            "sha256": _sha256(p), "bytes": os.path.getsize(p),
            "content_digest": _digest(p),
        }
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name in files:
            z.write(os.path.join(root, name), name)
        z.writestr("manifest.json",
                   json.dumps(manifest, ensure_ascii=False, indent=2))
    return {"backup": dest, "files": files, "manifest": manifest}


# ---------------- 迁移步骤 ----------------
def _step_history_scope(root: str) -> int:
    """旧历史缺精确范围 → 标记「历史信息不足」，不伪造面积/追溯关系。"""
    p = os.path.join(root, "history.json")
    items = _read_json(p)
    if not isinstance(items, list):
        return 0
    changed = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        params = it.get("params") if isinstance(it.get("params"), dict) else {}
        clip = params.get("clip") if isinstance(params, dict) else None
        needs = (isinstance(clip, dict)
                 and (clip.get("area_original_km2") is None
                      or clip.get("area_geometry_km2") is None))
        if not clip:
            needs = True
        if needs and it.get("scope_precision") != "insufficient":
            it["scope_precision"] = "insufficient"
            it["scope_note"] = "历史信息不足：旧版记录缺少精确范围/面积口径"
            changed += 1
        elif needs and clip and clip.get("approx") is None:
            clip["approx"] = None          # 旧版无法判断是否近似，显式置空
            changed += 1
    if changed:
        _write_json(p, items)
    return changed


def _step_projects_defaults(root: str) -> int:
    p = os.path.join(root, "projects.json")
    data = _read_json(p)
    if not isinstance(data, dict):
        return 0
    changed = 0
    for it in (data.get("items") or []):
        if not isinstance(it, dict):
            continue
        if not it.get("timezone"):
            it["timezone"] = "Asia/Shanghai"
            changed += 1
        if "archived" not in it:
            it["archived"] = False
            changed += 1
    if data.get("schema_version") != SCHEMA_VERSION:
        data["schema_version"] = SCHEMA_VERSION
        changed += 1
    if changed:
        _write_json(p, data)
    return changed


def _step_schedules_cycle(root: str) -> int:
    p = os.path.join(root, "schedules.json")
    items = _read_json(p)
    if not isinstance(items, list):
        return 0
    changed = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        if not it.get("cycle"):
            it["cycle"] = "interval"
            changed += 1
        if "paused" not in it:
            it["paused"] = False
            changed += 1
    if changed:
        _write_json(p, items)
    return changed


STEPS = [
    (1, "history_scope", "旧历史缺少精确范围时标记「历史信息不足」", _step_history_scope),
    (2, "projects_defaults", "项目补齐时区/归档默认值", _step_projects_defaults),
    (2, "schedules_cycle", "调度补齐周期/暂停默认值", _step_schedules_cycle),
]


def migrate(data_dir: str | None = None, *, backup_first: bool = True,
            dest: str | None = None) -> dict:
    """执行迁移（幂等）：已完成的步骤不重跑，无变化不写文件。"""
    root = _root(data_dir)
    st = status(root)
    cur = st["schema_version"]
    bpath = None
    if st["needs_migration"] and backup_first:
        bpath = backup(root, dest=dest, note="migrate前自动备份")["backup"]
    steps_done, details = [], []
    if st["needs_migration"]:
        for ver, name, desc, fn in STEPS:
            if ver <= cur:
                continue
            try:
                n = fn(root)
            except Exception as e:
                raise MigrateError(f"迁移步骤 {name} 失败：{e}") from e
            steps_done.append(name)
            details.append({"step": name, "version": ver, "desc": desc,
                            "changed": int(n)})
        # 版本戳在所有步骤成功后写入（失败则保持旧版本，可重试）
        old = _read_json(os.path.join(root, "schema_version.json"), {}) or {}
        _write_json(os.path.join(root, "schema_version.json"), {
            "app": "RS-System", "schema_version": SCHEMA_VERSION,
            "migrated_from": cur,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "prev_migrated_at": old.get("updated_at"),
        })
        log = _read_json(os.path.join(root, "migrations_log.json"), []) or []
        log.append({"version": SCHEMA_VERSION, "from": cur,
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "steps": steps_done, "backup": bpath})
        _write_json(os.path.join(root, "migrations_log.json"), log)
    return {"ok": True, "from_version": cur, "to_version": SCHEMA_VERSION,
            "migrated": bool(steps_done), "steps": details,
            "backup": bpath, "runs": len(_read_json(
                os.path.join(root, "migrations_log.json"), []) or [])}


# ---------------- 回退 ----------------
def rollback(backup_path: str, data_dir: str | None = None,
             *, verify: bool = True) -> dict:
    """从备份 zip 回退：校验 manifest 摘要 → 恢复文件 → 删除迁移新增元数据。"""
    root = _root(data_dir)
    if not backup_path or not os.path.isfile(backup_path):
        raise MigrateError(f"备份文件不存在：{backup_path}")
    tmp = tempfile.mkdtemp(prefix="rs-rollback-")
    try:
        with zipfile.ZipFile(backup_path) as z:
            names = set(z.namelist())
            if "manifest.json" not in names:
                raise MigrateError("备份包缺少 manifest.json，无法校验摘要")
            # 防 Zip Slip：只接受包内相对文件名
            for n in names:
                if n.startswith(("/", "\\")) or ".." in n.replace("\\", "/").split("/"):
                    raise MigrateError(f"备份包包含非法路径：{n}")
            z.extractall(tmp)
        manifest = _read_json(os.path.join(tmp, "manifest.json"), {}) or {}
        files = manifest.get("files") or {}
        # 先校验备份自身完整性，避免用坏包覆盖现有数据
        for name, meta in files.items():
            p = os.path.join(tmp, name)
            if not os.path.isfile(p) or _sha256(p) != meta.get("sha256"):
                raise MigrateError(f"备份包内文件摘要不符：{name}")
        restored = []
        for name, meta in files.items():
            src = os.path.join(tmp, name)
            dst = os.path.join(root, name)
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            shutil.copy2(src, dst)
            if verify and _sha256(dst) != meta.get("sha256"):
                raise MigrateError(f"回退后摘要校验失败：{name}")
            restored.append(name)
        # 删除迁移期间新增、且不在备份里的元数据文件
        removed = []
        for name in META_FILES:
            if name in files:
                continue
            p = os.path.join(root, name)
            if os.path.exists(p):
                os.unlink(p)
                removed.append(name)
        return {"ok": True, "restored": restored, "removed": removed,
                "manifest_schema_version": manifest.get("schema_version"),
                "backup": backup_path}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- 命令行 ----------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="RS-System 数据备份/迁移/回退")
    ap.add_argument("cmd", choices=["status", "backup", "migrate", "rollback"])
    ap.add_argument("target", nargs="?", help="rollback 时的备份 zip 路径")
    ap.add_argument("--data-dir", default=None, help="数据目录（默认 data/）")
    args = ap.parse_args(argv)
    if args.cmd == "status":
        out = status(args.data_dir)
    elif args.cmd == "backup":
        out = backup(args.data_dir)
    elif args.cmd == "migrate":
        out = migrate(args.data_dir)
    else:
        if not args.target:
            ap.error("rollback 需要提供备份 zip 路径")
        out = rollback(args.target, args.data_dir)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":   # pragma: no cover
    raise SystemExit(main())
