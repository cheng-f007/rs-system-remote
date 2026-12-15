# -*- coding: utf-8 -*-
"""V2.0 升级/迁移/回退测试（E2E-01）。

覆盖：旧数据备份摘要、迁移幂等（重复迁移无重复数据）、旧历史标记
「历史信息不足」而不伪造面积/追溯、回退后原始文件摘要完全一致、
损坏备份包拒绝覆盖、升级接口路由。
"""
import hashlib
import json
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend import app as appmod
from backend import migrate as M


def _mkdir_legacy(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "history.json").write_text(json.dumps([
        {"id": "H1", "kind": "process", "params": {
            "indices": ["NDVI"], "scene_ids": ["S1"],
            "clip": {"name": "采坑", "area_km2": 1.25, "bbox": [1, 2, 3, 4],
                     "temp": True}}},
        {"id": "H2", "kind": "download", "params": {"product_id": "P1"}},
    ], ensure_ascii=False), encoding="utf-8")
    (d / "projects.json").write_text(json.dumps({
        "active_project_id": "P1",
        "items": [{"project_id": "P1", "name": "老矿区", "number": "MN-001"}],
    }, ensure_ascii=False), encoding="utf-8")
    (d / "schedules.json").write_text(json.dumps([
        {"id": "S1", "kind": "download", "interval_hours": 24},
    ], ensure_ascii=False), encoding="utf-8")
    (d / "scenes.json").write_text(json.dumps([
        {"scene_id": "S1", "date": "2023-06-01"}], ensure_ascii=False),
        encoding="utf-8")
    return d


def _raw_digests(root):
    return {f: hashlib.sha256((root / f).read_bytes()).hexdigest()
            for f in ("history.json", "projects.json", "schedules.json",
                      "scenes.json")
            if (root / f).exists()}


def test_status_reports_legacy_needs_migration(tmp_path):
    d = _mkdir_legacy(tmp_path)
    st = M.status(str(d))
    assert st["schema_version"] == 0 and st["needs_migration"] is True
    assert set(st["files"]) >= {"history.json", "projects.json"}


def test_migrate_twice_is_idempotent_and_marks_legacy_history(tmp_path):
    d = _mkdir_legacy(tmp_path)
    r1 = M.migrate(str(d))
    assert r1["ok"] and r1["migrated"] is True
    assert r1["from_version"] == 0 and r1["to_version"] == M.SCHEMA_VERSION
    assert r1["backup"] and os.path.isfile(r1["backup"])
    assert {x["step"] for x in r1["steps"]} == {
        "history_scope", "projects_defaults", "schedules_cycle"}
    # 旧历史缺少精确范围 → 只打标记，不伪造面积/追溯关系
    hist = json.loads((d / "history.json").read_text(encoding="utf-8"))
    h1 = next(x for x in hist if x["id"] == "H1")
    assert h1["scope_precision"] == "insufficient"
    assert "历史信息不足" in h1["scope_note"]
    assert h1["params"]["clip"].get("area_original_km2") is None
    assert "area_original_km2" not in h1["params"]["clip"]
    # 项目/调度默认值补齐
    proj = json.loads((d / "projects.json").read_text(encoding="utf-8"))
    assert proj["items"][0]["timezone"] == "Asia/Shanghai"
    assert proj["items"][0]["archived"] is False
    assert proj["schema_version"] == M.SCHEMA_VERSION
    sch = json.loads((d / "schedules.json").read_text(encoding="utf-8"))
    assert sch[0]["cycle"] == "interval" and sch[0]["paused"] is False

    # 第二次迁移：不重跑步骤、不追加迁移日志、文件字节不变
    snap = _raw_digests(d)
    log_before = json.loads((d / "migrations_log.json").read_text(encoding="utf-8"))
    r2 = M.migrate(str(d))
    assert r2["migrated"] is False and r2["steps"] == []
    assert r2["backup"] is None
    assert _raw_digests(d) == snap
    log_after = json.loads((d / "migrations_log.json").read_text(encoding="utf-8"))
    assert len(log_after) == len(log_before) == 1


def test_rollback_restores_original_digests_and_removes_meta(tmp_path):
    d = _mkdir_legacy(tmp_path)
    before = _raw_digests(d)
    r = M.migrate(str(d))
    assert _raw_digests(d) != before          # 迁移确实改了元数据
    out = M.rollback(r["backup"], str(d))
    assert out["ok"] is True
    assert _raw_digests(d) == before          # 回退后原始文件摘要完全一致
    assert not (d / "schema_version.json").exists()
    assert not (d / "migrations_log.json").exists()
    # 回退后重启可读旧历史（旧结构原样）
    hist = json.loads((d / "history.json").read_text(encoding="utf-8"))
    assert [x["id"] for x in hist] == ["H1", "H2"]
    assert hist[0]["params"]["clip"]["area_km2"] == 1.25
    assert "scope_precision" not in hist[0]
    # 回退后可再次迁移（升级路径可重复演练）
    r2 = M.migrate(str(d))
    assert r2["migrated"] is True


def test_backup_manifest_lists_digest_and_size(tmp_path):
    d = _mkdir_legacy(tmp_path)
    b = M.backup(str(d), note="演练")
    with zipfile.ZipFile(b["backup"]) as z:
        man = json.loads(z.read("manifest.json").decode("utf-8"))
        assert set(z.namelist()) >= {"manifest.json", "history.json"}
    assert man["note"] == "演练" and man["schema_version"] == 0
    for f, meta in man["files"].items():
        assert len(meta["sha256"]) == 64 and meta["bytes"] > 0
    # 备份文件唯一，不覆盖旧备份
    b2 = M.backup(str(d))
    assert b2["backup"] != b["backup"]
    assert M.latest_backup(str(d)) in (b["backup"], b2["backup"])


def test_rollback_rejects_tampered_backup(tmp_path):
    d = _mkdir_legacy(tmp_path)
    b = M.backup(str(d))
    bad = tmp_path / "tampered.zip"
    with zipfile.ZipFile(b["backup"]) as zin, \
            zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n == "history.json":
                data = data.replace(b"H1", b"XX")
            zout.writestr(n, data)
    with pytest.raises(M.MigrateError) as ei:
        M.rollback(str(bad), str(d))
    assert "摘要不符" in str(ei.value)
    # 现有数据未被坏包覆盖
    assert "H1" in (d / "history.json").read_text(encoding="utf-8")


def test_upgrade_routes_status_migrate_rollback(tmp_path, monkeypatch):
    d = _mkdir_legacy(tmp_path)
    monkeypatch.setattr(M, "DATA_DIR", str(d))
    c = TestClient(appmod.app)
    st = c.get("/api/upgrade/status").json()
    assert st["needs_migration"] is True and st["backups"] == []
    r = c.post("/api/upgrade/backup", json={"note": "路由备份"})
    assert r.status_code == 200 and os.path.isfile(r.json()["backup"])
    r = c.post("/api/upgrade/migrate", json={})
    assert r.status_code == 200 and r.json()["migrated"] is True
    assert c.get("/api/upgrade/status").json()["schema_version"] == M.SCHEMA_VERSION
    # 越权路径被拒
    r = c.post("/api/upgrade/rollback", json={"backup": "/etc/passwd"})
    assert r.status_code == 400 and "backups" in r.json()["detail"]
    r = c.post("/api/upgrade/rollback", json={})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert c.get("/api/upgrade/status").json()["needs_migration"] is True


def test_cli_runs_from_any_working_directory(tmp_path):
    """在任意目录直接按脚本路径运行也可用（不依赖 cwd 在仓库根）。"""
    import subprocess
    import sys

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(root, "backend", "migrate.py")
    d = _mkdir_legacy(tmp_path)
    r = subprocess.run([sys.executable, script, "status", "--data-dir", str(d)],
                       cwd=str(tmp_path), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60,
                       env={**os.environ, "PYTHONPATH": ""})
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["needs_migration"] is True and out["target_version"] == M.SCHEMA_VERSION
