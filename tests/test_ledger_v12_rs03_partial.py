"""RS-03 批处理部分失败：计数 / 状态 / 失败明细 / 按失败子项重试"""
import time

from backend import history, tasks


def _ok(idx="NDVI", scene="s1"):
    return {"index": idx, "scene_id": scene, "tif": "/tmp/x.tif"}


def _err(idx="NDVI", scene="s2", msg="计算失败"):
    return {"index": idx, "scene_id": scene, "error": msg}


def test_all_success_status(tmp_path):
    s = tasks.batch_summary([_ok("NDVI", "s1"), _ok("NDWI", "s2")])
    assert s["status"] == "done"
    assert (s["total"], s["success_count"], s["failed_count"], s["skipped_count"]) == (2, 2, 0, 0)


def test_partial_failure_status():
    s = tasks.batch_summary([_ok(), _err(), {"index": "BSI", "scene_id": "s3", "skipped": True}])
    assert s["status"] == "partial_success"
    assert (s["total"], s["success_count"], s["failed_count"], s["skipped_count"]) == (3, 1, 1, 1)
    assert s["failures"][0]["error"] == "计算失败"


def test_all_failed_status():
    s = tasks.batch_summary([_err("NDVI", "s1"), _err("NDWI", "s2")])
    assert s["status"] == "failed"
    assert s["success_count"] == 0 and s["failed_count"] == 2


def test_cancelled_status():
    s = tasks.batch_summary([_ok(), _err()], cancelled=True)
    assert s["status"] == "cancelled"
    assert s["status_label"] == "已取消"


def test_failure_rows_and_retry_subitems():
    items = [_ok(), _err("NDVI", "s2", "A"), _err("BSI", "s3", "B")]
    s = tasks.batch_summary(items)
    rows = tasks.failure_rows(s)
    assert rows == [
        {"index": "NDVI", "scene_id": "s2", "error": "A"},
        {"index": "BSI", "scene_id": "s3", "error": "B"},
    ]
    retry = tasks.retry_subitems(items)
    assert len(retry) == 2
    assert all("tif" not in x for x in retry)


def test_merge_retry_items_replaces_failed():
    base = [_ok("NDVI", "s1"), _err("NDVI", "s2")]
    retry = [{"index": "NDVI", "scene_id": "s2", "tif": "/tmp/fixed.tif"}]
    merged = tasks.merge_retry_items(base, retry)
    assert tasks.batch_summary(merged)["status"] == "done"
    assert merged[1]["tif"] == "/tmp/fixed.tif"


def test_history_keeps_partial_success_and_exports_failures(tmp_path, monkeypatch):
    """历史层记录部分成功 + 计数一致 + 导出失败明细"""
    monkeypatch.setattr(history, "_PATH", str(tmp_path / "history.json"))
    tif = tmp_path / "s1.tif"
    tif.write_bytes(b"x")
    tid = "task-partial"
    entry_id = history.add("process", {"scene_ids": ["s1", "s2"]}, task_id=tid)

    history.on_task_finish({
        "task_id": tid, "status": "done", "created": time.time(),
        "result": [
            {"index": "NDVI", "scene_id": "s1", "tif": str(tif), "out_dir": str(tmp_path)},
            {"index": "NDVI", "scene_id": "s2", "error": "无有效像元"},
        ],
    })
    entry = history.get(entry_id)
    assert entry["status"] == "partial_success"
    r = entry["result"]
    assert (r["count"], r["failed"], r["total"]) == (1, 1, 2)
    assert r["batch_status"] == "partial_success"
    assert r["errors"][0]["scene_id"] == "s2"
    assert history.stats()["partial_success"] == 1

    csv = history.failures_csv(entry_id)
    assert csv and "无有效像元" in csv and "s2" in csv
    assert csv.startswith("\ufeff")


def test_batch_summary_does_not_mutate_input():
    items = [_ok(), _err()]
    snapshot = [dict(x) for x in items]
    tasks.batch_summary(items)
    assert items == snapshot
