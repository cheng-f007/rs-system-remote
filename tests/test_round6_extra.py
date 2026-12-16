# -*- coding: utf-8 -*-
"""R4-02 收尾补测：显式分区严格缺参、自动/固定端元参数快照跨端一致、flow_runs 原子写。

只使用 f07_env 临时合成场景与临时结果目录，不触碰生产 data/。
"""
import json
import logging
import os
import re
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_f07_flow_chain import f07_env, appmod  # noqa: E402,F401

from backend import config as cfg  # noqa: E402
from backend import flow as F  # noqa: E402
from backend import projects as projects_mod  # noqa: E402
from backend import reporting as RPT  # noqa: E402
from tools.build_round2_four_period_pack import PERIODS, _make_scene  # noqa: E402

URL = "/api/mining/v15/reclamation/evaluate"


@pytest.fixture
def sample_env(f07_env):
    """在 f07_env 临时目录补齐四期 SAMPLE 场景（固定端元样例与附件一致）。"""
    scenes = [_make_scene(str(f07_env["tmp"]), sid, frac, date)
              for sid, date, frac, _, _ in PERIODS.values()]
    cfg.save_scenes(scenes)
    return f07_env


def _zone_body(env, **kw):
    pid = env["project"]["project_id"]
    zid = env["zone"]["zone_id"]
    body = {
        "scope": "zone", "project_id": pid, "zone_id": zid,
        "parcel_id": "R-R6-01", "name": "参数快照地块",
        "indices": ["FVC", "BSI"], "options": {"mask": "none"},
        "before": {"scene_id": "SAMPLE_P1", "date": "2025-01-10"},
        "current": {"scene_id": "SAMPLE_P4", "date": "2025-04-10"},
    }
    body.update(kw)
    return body


def _docx_text(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    txt = re.sub(r"</w:p>", "\n", xml)
    txt = re.sub(r"<[^>]+>", "", txt)
    return txt.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def test_r6_explicit_zone_requires_project_and_zone_independently(sample_env):
    c = TestClient(appmod.app)
    pid = sample_env["project"]["project_id"]
    zid = sample_env["zone"]["zone_id"]
    base = {
        "scope": "zone", "parcel_id": "R-R6-01", "indices": ["FVC", "BSI"],
        "options": {"mask": "none"},
        "before": {"scene_id": "SAMPLE_P1", "date": "2025-01-10"},
        "current": {"scene_id": "SAMPLE_P4", "date": "2025-04-10"},
    }
    # 1) 省略 zone_id，即使 parcel_id 恰好等于已存在分区号，也不得静默代填
    r = c.post(URL, json=dict(base, project_id=pid, parcel_id=zid))
    assert r.status_code == 400, r.text[:240]
    assert "zone_id" in r.text and "indicators" not in r.json()
    # 2) 有 zone_id 但缺 project_id
    r = c.post(URL, json=dict(base, zone_id=zid))
    assert r.status_code == 400, r.text[:240]
    assert "project_id" in r.text and "indicators" not in r.json()
    # 3) 两者都缺
    r = c.post(URL, json=dict(base, parcel_id=zid))
    assert r.status_code == 400 and "indicators" not in r.json()
    # 4) 显式完整参数正常
    r = c.post(URL, json=dict(base, project_id=pid, zone_id=zid))
    assert r.status_code == 200, r.text[:240]
    d = r.json()
    assert d["scope"]["compat_source"] == "explicit"
    assert d["scope"]["mode"] == "zone"
    assert d["indicators"]["fvc_increment"]["computed"] is True
    # 5) 旧版无 scope：带 project_id 但只给 parcel_id（不代填 zone_id）→ 阻断，不回退全图
    legacy = {k: v for k, v in dict(base, project_id=pid, parcel_id=zid).items() if k != "scope"}
    r = c.post(URL, json=legacy)
    assert r.status_code == 400 and "indicators" not in r.json()
    # 6) 旧版无 scope 且无 project（仅地块标签）仍按旧兼容标注 legacy_unscoped 可追踪
    legacy2 = {k: v for k, v in dict(base, parcel_id="R-OLD").items() if k != "scope"}
    r = c.post(URL, json=legacy2)
    assert r.status_code == 200, r.text[:200]
    assert r.headers.get("x-rs-scope-source") == "legacy_unscoped"
    assert r.json()["scope"]["legacy_unscoped"] is True


def test_r6_fixed_and_auto_endmember_snapshots(sample_env):
    c = TestClient(appmod.app)
    env = sample_env
    # 自动端元（默认，不强制所有矿区固定）：样例 68.75 个百分点
    r_auto = c.post(URL, json=_zone_body(env))
    assert r_auto.status_code == 200, r_auto.text[:240]
    d_auto = r_auto.json()
    auto_val = d_auto["indicators"]["fvc_increment"]["value"]
    assert auto_val == pytest.approx(68.75, abs=1e-4)
    ps_auto = d_auto["params_snapshot"]
    assert ps_auto["version"].startswith("ps-")
    assert ps_auto["method"] == "auto" and "自动" in ps_auto["method_label"]
    assert ps_auto["indices"]["FVC"]["endmember"] == "auto"
    assert ps_auto["source"] == "defaults"
    resolved = ps_auto["resolved_endmembers"]
    assert set(("before", "current")).issubset(resolved)
    for rec in resolved.values():
        assert rec["method"] == "auto" and rec["soil"] is not None and rec["veg"] is not None
        assert str(rec["version"]).startswith("fvc-em-")
    assert r_auto.headers.get("x-rs-params-version") == ps_auto["version"]
    assert r_auto.headers.get("x-rs-fvc-method") == "auto"

    # 固定端元 0.05/0.85：样例 67.3177 个百分点
    fixed_opts = {"mask": "none",
                  "params": {"FVC": {"endmember": "fixed", "soil": 0.05, "veg": 0.85}}}
    r_fix = c.post(URL, json=_zone_body(env, options=fixed_opts))
    assert r_fix.status_code == 200, r_fix.text[:240]
    d_fix = r_fix.json()
    fix_val = d_fix["indicators"]["fvc_increment"]["value"]
    assert fix_val == pytest.approx(67.3177, abs=1e-4)
    ps_fix = d_fix["params_snapshot"]
    assert ps_fix["method"] == "fixed" and "0.05" in ps_fix["method_label"] \
        and "0.85" in ps_fix["method_label"]
    assert ps_fix["indices"]["FVC"] == {"endmember": "fixed", "soil": 0.05, "veg": 0.85}
    for rec in ps_fix["resolved_endmembers"].values():
        assert rec["method"] == "fixed"
        assert rec["soil"] == pytest.approx(0.05) and rec["veg"] == pytest.approx(0.85)
    assert ps_fix["version"] != ps_auto["version"]
    assert fix_val != auto_val
    # 方法/版本标注进入日志/响应，参数不同版本必不同（非全局硬编码）
    r_other = c.post(URL, json=_zone_body(env, options={
        "mask": "none",
        "params": {"FVC": {"endmember": "fixed", "soil": 0.08, "veg": 0.80}}}))
    assert r_other.status_code == 200
    d_other = r_other.json()
    assert d_other["params_snapshot"]["version"] != ps_fix["version"]
    assert d_other["indicators"]["fvc_increment"]["value"] != fix_val

    # 项目参数快照：保存后不传 options.params 即沿用同一版本/同一数值
    projects_mod.update_project(env["project"]["project_id"], {"params": {
        "FVC": {"endmember": "fixed", "soil": 0.05, "veg": 0.85}}})
    r_proj = c.post(URL, json=_zone_body(env, options={"mask": "none"}))
    assert r_proj.status_code == 200, r_proj.text[:240]
    d_proj = r_proj.json()
    assert d_proj["params_snapshot"]["source"] == "project"
    assert d_proj["params_snapshot"]["version"] == ps_fix["version"]
    assert d_proj["indicators"]["fvc_increment"]["value"] == pytest.approx(fix_val, abs=1e-9)
    # 请求覆盖项目但不落盘：数值随请求参数变化，项目参数不变
    r_over = c.post(URL, json=_zone_body(env, options={"mask": "none"} | {
        "params": {"FVC": {"endmember": "auto"}}}))
    assert r_over.status_code == 200
    d_over = r_over.json()
    assert d_over["params_snapshot"]["source"] == "project_override"
    assert d_over["params_snapshot"]["method"] == "auto"
    assert d_over["indicators"]["fvc_increment"]["value"] == pytest.approx(auto_val, abs=1e-4)
    proj_now = projects_mod.get_project(env["project"]["project_id"])
    assert proj_now["params"]["FVC"]["endmember"] == "fixed"


def test_r6_same_param_version_cross_end_consistency(sample_env):
    """同一参数版本：接口 JSON / 报告 Word / 归档 manifest+JSON 数值与版本一致。"""
    c = TestClient(appmod.app)
    env = sample_env
    pid = env["project"]["project_id"]
    cases = [
        ("固定端元", {"mask": "none", "params": {
            "FVC": {"endmember": "fixed", "soil": 0.05, "veg": 0.85}}}, 67.3177),
        ("自动端元", {"mask": "none"}, 68.75),
    ]
    for tag, opts, expected in cases:
        r = c.post(URL, json=_zone_body(env, options=opts))
        assert r.status_code == 200, r.text[:240]
        d = r.json()
        ver = d["params_snapshot"]["version"]
        val = d["indicators"]["fvc_increment"]["value"]
        assert val == pytest.approx(expected, abs=1e-4)
        # 1) 报告：版本、方法、数值均写入 Word；返回值带参数版本
        rep = c.post("/api/reporting/report", json={
            "project_id": pid,
            "params_snapshot": d["params_snapshot"],
            "report": {
                "title": f"R6 参数跨端-{tag}",
                "project": {"name": "F07 矿", "period": "2025-01→2025-04", "batch_id": ver},
                "overview": f"参数快照跨端核对（{tag}）",
                "methods": [], "reclamation": d,
            },
        })
        assert rep.status_code == 200, rep.text[:300]
        rep_d = rep.json()
        assert rep_d["params_version"] == ver
        assert rep_d["params_snapshot"]["method"] == d["params_snapshot"]["method"]
        text = _docx_text(rep_d["docx"])
        assert ver in text
        assert d["params_snapshot"]["method_label"] in text
        assert str(val) in text
        assert f"{val} 百分点" in text
        assert os.path.getsize(rep_d["pdf"]) > 1000
        # 2) 归档：manifest meta + 参数快照 JSON + 复垦 JSON 与接口一致
        arc = c.post("/api/reporting/archive", json={
            "meta": {"project": pid, "period": "2025-04",
                     "params_snapshot": d["params_snapshot"], "params_version": ver},
            "params_snapshot": d["params_snapshot"],
            "reclamation": d,
            "items": [
                {"id": "report_docx", "category": "10监测报告", "src": rep_d["docx"]},
                {"id": "report_pdf", "category": "10监测报告", "src": rep_d["pdf"]},
            ],
        })
        assert arc.status_code == 200, arc.text[:300]
        arc_d = arc.json()
        assert RPT.verify_archive(arc_d["zip"])["ok"] is True
        with zipfile.ZipFile(arc_d["zip"]) as z:
            names = z.namelist()
            man = json.loads(z.read("manifest.json").decode("utf-8"))
            assert man["meta"]["params_version"] == ver
            assert man["meta"]["params_snapshot"]["version"] == ver
            snap_name = next(n for n in names if n.endswith(f"参数快照_{ver}.json"))
            rec_name = next(n for n in names if n.endswith(f"复垦评价_{ver}.json"))
            snap_obj = json.loads(z.read(snap_name).decode("utf-8"))
            rec_obj = json.loads(z.read(rec_name).decode("utf-8"))
            assert snap_obj["version"] == ver
            assert snap_obj["indices"] == d["params_snapshot"]["indices"]
            assert snap_obj["method"] == d["params_snapshot"]["method"]
            assert rec_obj["params_version"] == ver
            assert rec_obj["params_snapshot"]["version"] == ver
            assert rec_obj["indicators"]["fvc_increment"]["value"] == pytest.approx(val, abs=1e-9)
            # 归档内报告 Word 与直接导出报告字节一致（同一参数版本同一报告）
            rep_name = next(n for n in names if n.endswith(".docx"))
            assert z.read(rep_name) == Path(rep_d["docx"]).read_bytes()


def test_r6_flow_runs_atomic_write_preserves_original_error(tmp_path, monkeypatch, caplog):
    path = tmp_path / "flow_runs.json"
    monkeypatch.setattr(F, "FLOW_RUNS_PATH", str(path))
    data = {"version": 1, "runs": {"run_a": {"run_id": "run_a", "status": "success"}}}

    # 1) 前两次替换失败（模拟 Windows 共享冲突），随后成功：唯一临时名 + 原始错误写入告警
    calls = {"n": 0}
    seen_tmp = []

    def flaky(src, dst):
        calls["n"] += 1
        seen_tmp.append(src)
        if calls["n"] <= 2:
            raise PermissionError(5, "Access is denied (simulated original error)", dst)
        os.replace(src, dst)

    monkeypatch.setattr(F, "_replace_file", flaky)
    monkeypatch.setenv("RS_FLOW_RUNS_REPLACE_RETRIES", "5")
    with caplog.at_level(logging.WARNING, logger="rs-system.flow"):
        F._save_unlocked(data)
    assert calls["n"] == 3
    assert seen_tmp[0] != str(path) + ".tmp"
    assert all(str(path) + "." in s and s.endswith(".tmp") for s in seen_tmp)
    assert not any(p.name.endswith(".tmp") for p in tmp_path.iterdir())
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["runs"]["run_a"]["status"] == "success"
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "Access is denied (simulated original error)" in logs
    assert "PermissionError" in logs and "原始错误" in logs

    # 2) 持续失败：最终抛出原始 PermissionError（不被笼统异常覆盖），临时文件清理
    def always_fail(src, dst):
        raise PermissionError(5, "persistent access denied original", dst)

    monkeypatch.setattr(F, "_replace_file", always_fail)
    monkeypatch.setenv("RS_FLOW_RUNS_REPLACE_RETRIES", "2")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="rs-system.flow"):
        with pytest.raises(PermissionError) as ei:
            F._save_unlocked({"version": 1, "runs": {}})
    assert "persistent access denied original" in str(ei.value)
    assert not any(p.name.endswith(".tmp") for p in tmp_path.iterdir())
    logs2 = "\n".join(r.getMessage() for r in caplog.records)
    assert "persistent access denied original" in logs2 and "最终失败" in logs2
    # 原文件未被破坏
    assert json.loads(path.read_text(encoding="utf-8"))["runs"]["run_a"]["status"] == "success"


def test_r6_frontend_has_param_controls_and_no_parcel_fallback():
    root = Path(__file__).resolve().parent.parent
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = (root / "frontend" / "v2.js").read_text(encoding="utf-8")
    for cid in ("v2-mr-em-mode", "v2-mr-em-soil", "v2-mr-em-veg",
                "v2-mr-params-save", "v2-mr-params-out", "v2-mr-report",
                "v2-mr-archive", "v2-mr-links"):
        assert f'id="{cid}"' in html, f"缺少控件 {cid}"
    assert "zoneId || parcelId" not in js
    assert "按项目分区评价时须填写分区编号" in js
    assert "save_project_params" in js and "params_snapshot" in js
