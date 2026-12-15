"""RS-17 首次启动误报：首次运行 / 格式损坏 / 实际读写错误三类可区分"""
import builtins
import json
import os

import pytest

from backend import history


# 可配置夹具：场景名由参数注入，测试不写死特定场景名
@pytest.fixture(params=["first_run", "valid", "corrupt", "read_error"])
def scenario(request):
    return request.param


def _small_sample(n=2):
    """小型合成样本：避免依赖真实历史文件。"""
    return [{"id": f"sample-{i}", "kind": "process", "status": "done",
             "title": f"合成样本 {i}", "result": {"size": i}}
            for i in range(n)]


def test_first_run_zero_corrupt_report(tmp_path, monkeypatch):
    p = tmp_path / "history.json"
    monkeypatch.setattr(history, "_PATH", str(p))
    assert not p.exists()
    assert history.classify_load(str(p)) == history.LOAD_FIRST_RUN
    assert history._load() == []
    assert history.last_load_status() == history.LOAD_FIRST_RUN
    assert not [n for n in os.listdir(tmp_path) if "corrupt" in n], "首次运行不得产生损坏备份"


def test_valid_file_loads_ok(tmp_path, monkeypatch):
    p = tmp_path / "history.json"
    p.write_text(json.dumps(_small_sample(3), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(history, "_PATH", str(p))
    assert history.classify_load(str(p)) == history.LOAD_OK
    items = history._load()
    assert len(items) == 3 and items[0]["id"] == "sample-0"
    assert history.last_load_status() == history.LOAD_OK


def test_corrupt_file_backed_up_and_reported(tmp_path, monkeypatch):
    p = tmp_path / "history.json"
    p.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(history, "_PATH", str(p))
    assert history.classify_load(str(p)) == history.LOAD_CORRUPT
    assert history._load() == []
    assert history.last_load_status() == history.LOAD_CORRUPT
    assert not p.exists(), "损坏文件应被改名备份"
    assert [n for n in os.listdir(tmp_path) if ".corrupt-" in n], "应保留损坏备份"


def test_corrupt_structure_detected(tmp_path, monkeypatch):
    """JSON 合法但顶层不是数组 → 判为格式损坏"""
    p = tmp_path / "history.json"
    p.write_text('{"not": "a list"}', encoding="utf-8")
    monkeypatch.setattr(history, "_PATH", str(p))
    assert history.classify_load(str(p)) == history.LOAD_CORRUPT


def test_read_error_not_renamed(tmp_path, monkeypatch):
    """实际读取错误：报告读错误但不改名移动原文件"""
    p = tmp_path / "history.json"
    p.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(history, "_PATH", str(p))
    real_open = builtins.open

    def fake_open(f, *a, **k):
        if str(f) == str(p):
            raise OSError("permission denied")
        return real_open(f, *a, **k)

    monkeypatch.setattr(builtins, "open", fake_open)
    assert history.classify_load(str(p)) == history.LOAD_READ_ERROR
    assert history._load() == []
    assert history.last_load_status() == history.LOAD_READ_ERROR
    assert p.exists(), "读错误不得移动原文件"
    assert not [n for n in os.listdir(tmp_path) if "corrupt" in n]


def test_scenarios_are_distinct(scenario, tmp_path, monkeypatch):
    """可配置夹具：四种场景的状态两两不同"""
    p = tmp_path / "history.json"
    monkeypatch.setattr(history, "_PATH", str(p))
    expected = {
        "first_run": history.LOAD_FIRST_RUN,
        "valid": history.LOAD_OK,
        "corrupt": history.LOAD_CORRUPT,
        "read_error": history.LOAD_READ_ERROR,
    }
    if scenario != "first_run":
        p.write_text("[]" if scenario == "valid" else
                     ("{bad" if scenario == "corrupt" else "[]"), encoding="utf-8")
    if scenario == "read_error":
        real_open = builtins.open
        def fake_open(f, *a, **k):
            if str(f) == str(p):
                raise OSError("deny")
            return real_open(f, *a, **k)
        monkeypatch.setattr(builtins, "open", fake_open)
    assert history.classify_load(str(p)) == expected[scenario]
