# -*- coding: utf-8 -*-
"""V2.0 前端工作台（frontend/v2.js）静态接线与路由冒烟测试。

校验：新标签与面板一一对应、v2.js 已加载、六个工作台都调用对应后端路由、
关键交互字段（状态/错误/空态/权限确认）不缺失，且页面静态资源可经 HTTP 访问。
"""
import os
import re

import pytest
from fastapi.testclient import TestClient

from backend import app as appmod

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HTML = (__import__("pathlib").Path(ROOT, "frontend", "index.html")).read_text(encoding="utf-8")
V2 = (__import__("pathlib").Path(ROOT, "frontend", "v2.js")).read_text(encoding="utf-8")

NEW_TABS = ["projects", "selection", "templates", "batch", "flow", "upgrade", "miningv15"]


def _has_tab(tab: str) -> bool:
    return f'data-tab="{tab}"' in HTML


def test_new_tabs_and_panels_paired():
    """每个新标签都必须有同名面板，否则切换时 .panel 找不到会报错。"""
    for tab in NEW_TABS:
        assert _has_tab(tab), f"缺少导航标签 {tab}"
        assert f'id="tab-{tab}"' in HTML, f"缺少面板 tab-{tab}"
    # 允许但不强求：所有 data-tab 必须有对应面板（全局一致性）
    tabs = set(re.findall(r'data-tab="([a-z0-9_-]+)"', HTML))
    for t in tabs:
        assert f'id="tab-{t}"' in HTML, f"标签 {t} 无对应面板"


def test_v2_script_loaded_after_app():
    """v2.js 依赖 app.js 暴露的 apiFetch/readJson/escH，必须在其后加载。"""
    i_app = HTML.find('src="app.js"')
    i_v2 = HTML.find('src="v2.js"')
    assert i_app != -1 and i_v2 != -1
    assert i_v2 > i_app


def test_v2_covers_all_v2_backend_modules():
    """六个工作台必须分别调用对应的 V2.0 后端路由。"""
    required = [
        "/api/projects", "/api/projects/${encodeURIComponent(projectId)}/summ",
        "/boundaries", "/boundaries/import", "/zones",
        "/api/selection/config", "/api/selection/prescreen",
        "/api/selection/rank", "/api/selection/override",
        "/api/templates", "/preview", "/render", "/freeze",
        "/check-selection", "/api/templates/validate",
        "/api/batch", "/rows", "/start", "/cancel", "/retry", "/export",
        "/api/flow/runs", "/api/flow/export", "/api/flow/runs/${encodeURIComponent(id)}/resume",
        "/api/reports", "/api/reports/drafts", "/confirm", "/api/reports/diff",
        "/api/upgrade/status", "/api/upgrade/backup", "/api/upgrade/migrate",
        "/api/upgrade/rollback",
    ]
    for frag in required:
        assert frag in V2, f"v2.js 未接入 {frag}"


def test_v2_uses_safe_helpers_and_error_status():
    """插入 HTML 的数据必须转义；操作失败必须落到状态文案，不能静默。"""
    assert "function escH" not in V2, "应复用 app.js 的 escH，不重复定义"
    assert "apiFetch" in V2 and "readJson" in V2
    assert 'class="err"' in V2 or "classList.toggle(\"err\"" in V2
    assert V2.count("catch (e)") >= 12


def test_v2_dangerous_actions_require_confirmation():
    """删除项目/迁移/回退属于破坏性操作，必须二次确认。"""
    assert "impact" in V2 and "confirm(" in V2
    for kw in ("删除项目将影响", "执行数据迁移", "确认回退到备份"):
        assert kw in V2, f"缺少确认文案：{kw}"


def test_v2_template_sensor_and_cycle_options():
    """传感器值必须与后端 SENSOR_BANDS 键一致；周期选项覆盖主要周期。"""
    assert 'value="sentinel"' in HTML and 'value="landsat"' in HTML
    assert 'value="landsat-8/9"' not in HTML
    for c in ("monthly", "quarterly", "yearly", "weekly", "custom"):
        assert f'value="{c}"' in HTML


def test_static_v2_served():
    """静态挂载可访问 index.html 与 v2.js（挂载必须在 API 路由之后仍生效）。"""
    client = TestClient(appmod.app)
    r = client.get("/")
    assert r.status_code == 200
    assert "v2.js" in r.text and 'data-tab="projects"' in r.text
    r2 = client.get("/v2.js")
    assert r2.status_code == 200
    assert "api/projects" in r2.text


def test_mining_v15_workbench_wiring():
    """矿山业务页覆盖分区统计/图斑复核/复垦评价/制图归档，且复核状态取值与后端一致。"""
    for frag in ("/api/mining/v15/zonal-stats", "/api/mining/v15/patches/detect",
                 "/api/mining/v15/patches/review", "/api/mining/v15/patches/export",
                 "/api/mining/v15/reclamation/evaluate",
                 "/api/mining/v15/reclamation/trend",
                 "/api/reporting/archives", "/api/reporting/${kind}"):
        assert frag in V2, f"v2.js 未接入 {frag}"
    for opt in ('value="map"', 'value="report"', 'value="gis-bundle"', 'value="archive"'):
        assert opt in HTML, f"制图/归档类型缺少选项 {opt}"
    # 四态复核取值必须与 mine_patches.REVIEW_STATES 一致
    for st in ("pending", "confirmed", "rejected", "field_check"):
        assert f'<option value="{st}"' in HTML, f"缺少复核状态选项 {st}"
    # 复核必须要求理由
    assert "复核必须填写理由" in V2
    # 图斑仅线索，不自动判违规的提示
    assert "不自动判违规" in HTML


def test_schedule_cycle_workbench_wiring():
    """周期调度页覆盖周期字段、预览/触发/暂停/恢复/删除与项目级模板快照。"""
    for frag in ("/api/schedules", "/preview?n=5", "/trigger", "/pause",
                 "/resume", "cycle_time", "cycle_day", "interval_days",
                 "catchup", "template"):
        assert frag in V2, f"周期调度前端缺少 {frag}"
    for c in ("monthly", "quarterly", "yearly", "weekly", "daily", "custom"):
        assert f'value="{c}"' in HTML
    assert 'value="project"' in HTML


def test_v2_no_unescaped_innerhtml_of_api_data():
    """innerHTML 赋值必须经过 escH 或拼装自 escH 片段；直接塞原始字符串视为注入风险。"""
    bad = re.findall(r"innerHTML\s*=\s*(?!`[^`]*escH)[^;]+;", V2)
    # 允许 `${...escH...}` 这种模板；真正禁止的是直接 innerHTML = 变量
    for stmt in bad:
        assert not re.search(r"innerHTML\s*=\s*[A-Za-z_$][\w$.]*\s*;", stmt), stmt
