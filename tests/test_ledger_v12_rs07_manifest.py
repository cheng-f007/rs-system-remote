"""RS-07 历史产物清单：完整不截断 / 总字节 / 分页 / 固化目录 / 归档提示"""
import os

from backend import history


def _make_files(d, n, size=10):
    paths = []
    for i in range(n):
        p = os.path.join(str(d), f"f{i:03d}.tif")
        with open(p, "wb") as f:
            f.write(b"x" * size)
        paths.append(p)
    return paths


def test_manifest_full_45_files_and_exact_bytes(tmp_path):
    paths = _make_files(tmp_path, 45, size=7)
    m = history.build_artifact_manifest(paths)
    assert m["count"] == 45
    assert m["total_bytes"] == 45 * 7
    assert len(m["files"]) == 45
    assert m["archive_hint"] is None


def test_manifest_directory_walk_not_truncated(tmp_path):
    _make_files(tmp_path, 450, size=3)
    m = history.build_artifact_manifest([str(tmp_path)])
    assert m["count"] == 450
    assert m["total_bytes"] == 450 * 3


def test_archive_hint_threshold():
    assert history.archive_hint(400) is None
    assert history.archive_hint(401) and "归档" in history.archive_hint(401)
    assert history.archive_hint(45) is None


def test_paginate_boundaries():
    items = list(range(45))
    p1 = history.paginate(items, page=1, page_size=20)
    assert p1["items"] == list(range(20))
    assert (p1["page"], p1["page_size"], p1["total"], p1["pages"]) == (1, 20, 45, 3)
    assert p1["has_next"] and not p1["has_prev"]
    p3 = history.paginate(items, page=3, page_size=20)
    assert p3["items"] == [40, 41, 42, 43, 44]
    assert not p3["has_next"] and p3["has_prev"]
    p0 = history.paginate(items, page=0, page_size=-5)
    assert p0["page"] == 1 and p0["page_size"] >= 1


def test_manifest_page_roundtrip_all_45(tmp_path, monkeypatch):
    """45 条产物可逐页取回，总量准确"""
    monkeypatch.setattr(history, "_PATH", str(tmp_path / "history.json"))
    files_dir = tmp_path / "artifacts"
    files_dir.mkdir()
    _make_files(files_dir, 45, size=11)
    manifest = history.build_artifact_manifest([str(files_dir)])

    entry_id = history.add("process", {"scene_ids": ["s1"]})
    assert history.bind_manifest(entry_id, manifest) is True

    seen = []
    page = 1
    while True:
        p = history.manifest_page(entry_id, page=page, page_size=20)
        seen.extend(p["items"])
        assert p["total"] == 45
        assert p["total_bytes"] == 45 * 11
        if not p["has_next"]:
            break
        page += 1
    assert len(seen) == 45
    assert len({f["path"] for f in seen}) == 45
    assert sum(f["size"] for f in seen) == 45 * 11


def test_freeze_dir_survives_default_path_change(tmp_path, monkeypatch):
    """建任务固化实际目录；修改默认路径后历史仍指向原目录"""
    monkeypatch.setattr(history, "_PATH", str(tmp_path / "history.json"))
    old = tmp_path / "old_results"
    new = tmp_path / "new_results"
    old.mkdir()
    new.mkdir()
    eid = history.add("process", {"scene_ids": ["s1"]}, result_dir=str(old))
    frozen = history.get(eid)["result_dir"]
    assert os.path.isabs(frozen)

    # 模拟默认结果根目录切换：新任务指向新目录，旧记录不变
    eid2 = history.add("process", {"scene_ids": ["s2"]}, result_dir=str(new))
    assert history.get(eid)["result_dir"] == frozen
    assert history.get(eid2)["result_dir"] == os.path.realpath(str(new))
    assert history.get(eid)["result_dir"] != history.get(eid2)["result_dir"]


def test_archive_stats_not_auto_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_PATH", str(tmp_path / "history.json"))
    for i in range(5):
        history.add("process", {"scene_ids": [f"s{i}"]})
    st = history.archive_stats()
    assert st["total"] == 5 and st["cap"] == history.CAP
    assert st["archive_hint"] is None  # 未超 400，不提示也不删除
    assert history.stats()["total"] == 5
