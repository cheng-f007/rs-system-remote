"""RS-01 重算覆盖旧成果：运行编号隔离 / 原子发布 / 失败只清本次临时目录"""
import os
import re
import threading

from backend import history


def _write(path, content: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


def test_new_run_id_unique_within_same_second(monkeypatch):
    """同秒两批：运行编号不重名（时间戳+单调计数+随机后缀）"""
    monkeypatch.setattr(history.time, "strftime", lambda *a, **k: "20261215120000")
    ids = {history.new_run_id() for _ in range(200)}
    assert len(ids) == 200
    for i in ids:
        assert re.match(r"^\d{14}-\d{4}-[0-9a-f]{6}$", i), i


def test_commit_preserves_old_dir_and_digest(tmp_path):
    """旧成果不被覆盖：旧目录原子归档，摘要不变，可按清单取回"""
    root = str(tmp_path)
    first = history.begin_run(root, "S1", "NDVI", "run-old")
    _write(os.path.join(first["stage_dir"], "NDVI.tif"), b"old-content")
    r1 = history.commit_run(first)
    old_hash = r1["manifest"]["files"][0]["sha256"]
    final_tif = os.path.join(first["final_dir"], "NDVI.tif")

    second = history.begin_run(root, "S1", "NDVI", "run-new")
    _write(os.path.join(second["stage_dir"], "NDVI.tif"), b"new-content")
    r2 = history.commit_run(second)

    # 当前目录已是新内容
    with open(final_tif, "rb") as f:
        assert f.read() == b"new-content"
    # 旧目录被归档且内容/摘要不变
    assert r2["archived_dir"] and os.path.isdir(r2["archived_dir"])
    with open(os.path.join(r2["archived_dir"], "NDVI.tif"), "rb") as f:
        assert f.read() == b"old-content"
    archived = history.build_artifact_manifest([r2["archived_dir"]], with_hash=True)
    assert archived["files"][0]["sha256"] == old_hash
    # 临时目录已清理
    assert not os.path.exists(second["stage_dir"])


def test_failed_run_cleans_only_its_stage(tmp_path):
    """异常重跑：校验失败只清本次临时目录，已发布旧目录保持不动"""
    root = str(tmp_path)
    first = history.begin_run(root, "S1", "NDVI", "ok")
    _write(os.path.join(first["stage_dir"], "NDVI.tif"), b"keep")
    history.commit_run(first)
    final_tif = os.path.join(first["final_dir"], "NDVI.tif")

    bad = history.begin_run(root, "S1", "NDVI", "bad")
    _write(os.path.join(bad["stage_dir"], "junk.txt"), b"junk")
    # 校验器强制失败
    try:
        history.commit_run(bad, validator=lambda d: (_ for _ in ()).throw(RuntimeError("boom")))
    except RuntimeError:
        pass
    else:
        raise AssertionError("应当抛出校验失败")

    assert not os.path.exists(bad["stage_dir"]), "只应清理本次临时目录"
    with open(final_tif, "rb") as f:
        assert f.read() == b"keep", "旧目录不得被破坏"
    assert os.path.isdir(first["final_dir"])


def test_empty_stage_rejected_and_cleaned(tmp_path):
    """空临时目录拒绝发布，且只清理自身"""
    layout = history.begin_run(str(tmp_path), "S2", "BSI", "empty")
    try:
        history.commit_run(layout)
    except RuntimeError:
        pass
    else:
        raise AssertionError("空产物应拒绝发布")
    assert not os.path.exists(layout["stage_dir"])


def test_concurrent_runs_different_params(tmp_path):
    """同景不同参数并发：各自独立目录，互不覆盖"""
    root = str(tmp_path)
    results = []
    errors = []

    def worker(index, payload):
        try:
            layout = history.begin_run(root, "S1", index)
            _write(os.path.join(layout["stage_dir"], f"{index}.tif"), payload)
            results.append((index, history.commit_run(layout)))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [
        threading.Thread(target=worker, args=("NDVI", b"a")),
        threading.Thread(target=worker, args=("NDWI", b"b")),
        threading.Thread(target=worker, args=("BSI", b"c")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len(results) == 3
    for index, _ in results:
        p = os.path.join(root, "S1", index, f"{index}.tif")
        assert os.path.isfile(p), p
    assert len({r["run_id"] for _, r in results}) == 3


def test_summary_csv_name_carries_run_id():
    """汇总 CSV 加运行编号，同秒两批不重名"""
    a = history.run_summary_csv_name("run-a", stamp="20261215120000")
    b = history.run_summary_csv_name("run-b", stamp="20261215120000")
    assert a != b
    assert a == "summary_20261215120000_run-a.csv"
    assert "run-b" in b


def test_manifest_digest_tracks_content(tmp_path):
    """不可变文件清单摘要：内容变化即摘要变化"""
    p = str(tmp_path / "NDVI.tif")
    _write(p, b"one")
    m1 = history.build_artifact_manifest([p], with_hash=True)
    _write(p, b"two")
    m2 = history.build_artifact_manifest([p], with_hash=True)
    assert history.manifest_digest(m1) != history.manifest_digest(m2)
    assert history.manifest_digest(m1) == history.manifest_digest(m1)  # 稳定


def test_formula_variants_isolated_by_output_name(tmp_path):
    """同批 EVI/EVI2 变体按 registry.output_name 隔离，互不覆盖（默认零回归）"""
    assert history.isolation_key("EVI") == "EVI"
    assert history.isolation_key("EVI", {}) == "EVI"          # 默认公式：基础名
    assert history.isolation_key("EVI", {"formula": "evi2"}) == "EVI2"

    base = history.run_layout(str(tmp_path), "S1", "EVI", "run-default")
    variant = history.run_layout(str(tmp_path), "S1", "EVI", "run-variant",
                                 params={"formula": "evi2"})
    assert base["final_dir"] != variant["final_dir"], "默认与变体不得共用发布目录"

    # 两者各自发布成功，互不覆盖
    _write(os.path.join(base["stage_dir"], "EVI.tif"), b"base")
    history.commit_run(base)
    _write(os.path.join(variant["stage_dir"], "EVI2.tif"), b"variant")
    history.commit_run(variant)
    with open(os.path.join(base["final_dir"], "EVI.tif"), "rb") as f:
        assert f.read() == b"base"
    with open(os.path.join(variant["final_dir"], "EVI2.tif"), "rb") as f:
        assert f.read() == b"variant"
