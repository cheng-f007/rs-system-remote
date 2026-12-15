# -*- coding: utf-8 -*-
"""界面中文化 / 去参数化回归测试（V2.1）。

背景：界面要求「不出现代码参数类信息、内容中文显示」。这里锁定三类约束：
1) 算法参数区、参数说明入口、JSON 输入/输出块一律不展示（隐藏或移除）；
2) V2.0 工作台表格中的 HTML 单元格使用 h: 渲染器（否则会被转义成源码文本）；
3) 后端枚举值（边界类型、分区类型、周期、状态等）在界面上一律显示中文。
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
V2 = (ROOT / "frontend" / "v2.js").read_text(encoding="utf-8")
APP = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "frontend" / "style.css").read_text(encoding="utf-8")


def _visible_text(html: str) -> str:
    body = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", "", html, flags=re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    return " ".join(body.split())


def test_param_sections_are_hidden_or_removed():
    # 指数处理「算法参数」整块隐藏
    assert re.search(r'<div class="sec sec-wide" hidden>\s*<h3>5\. 算法参数</h3>', HTML)
    # 建筑识别参数隐藏（运行按钮仍在可见区）
    assert '<h3 hidden>识别参数</h3>' in HTML
    assert 'id="btn-bd-run"' in HTML
    # 预处理细节参数、干涉参数、机器学习训练参数均放入 hidden
    for anchor in ('<div hidden>\n          <label>预处理流程',
                   '<h3>4. 运行差分干涉</h3>\n          <div hidden>',
                   '<h3>4. 运行小基线集时序</h3>\n          <div hidden>'):
        assert anchor in HTML, anchor
    # 参数说明入口与弹层移除
    assert "doc-modal" not in HTML
    assert "param-docs.js" not in HTML
    assert "injectStaticDocButtons();" not in APP
    # 隐藏属性必须有全局样式保证
    assert "[hidden] { display: none !important; }" in CSS


def test_v2_json_inputs_and_dumps_removed():
    for el in ("v2-t-new-json", "v2-t-json", "v2-mt-payload", "v2-r-payload",
               "v2-bt-scenes", "v2-mz-specs", "v2-t-json"):
        assert f'id="{el}"' not in HTML, el
    assert "textContent = JSON.stringify" not in V2
    assert "spec_hash" not in V2
    assert "指纹" not in V2


def test_v2_tables_use_html_renderer_for_actions_and_pills():
    # 操作列/状态标签返回 HTML，必须走 h: 渲染器，否则页面显示源码文本
    assert V2.count("h: (") >= 10
    for needle in ('data-v2-act="p-open"', 'data-v2-act="t-open"',
                   'data-v2-act="b-rows"', 'data-v2-act="f-open"',
                   'data-v2-act="s-preview"', 'data-v2-act="r-open"'):
        assert needle in V2, needle
    # 表格实现：h 优先，其余转义
    assert 'c.h ? c.h(row) : escH(fmt(' in V2


def test_v2_enum_labels_are_chinese():
    for code, cn in (("mining_right", "矿权范围"), ("eco_restoration", "生态修复责任范围"),
                     ("pit", "采坑"), ("dump", "排土场"), ("tailings", "尾矿库"),
                     ("reclaimed", "已复垦"), ("control", "对照区"),
                     ("monthly", "每月"), ("quarterly", "每季"),
                     ("schedule", "周期调度"), ("Asia/Shanghai", "北京时间"),
                     ("published", "已发布"), ("not_applicable", "不适用")):
        assert code in V2 and cn in V2, (code, cn)
    # 项目详情分类不再输出 raw 的 k:v
    assert "`${k}:${v}`" not in V2


def test_v2_json_textareas_replaced_with_business_controls():
    # 选景候选与分区统计/图斑/复垦改用场景多选或下拉
    for sel in ("v2-s-cands", "v2-mz-scenes", "v2-mp-before", "v2-mp-after",
                "v2-mr-before", "v2-mr-current", "v2-f-template", "v2-sc-template",
                "v2-r-diff-a", "v2-r-diff-b"):
        assert f'id="{sel}"' in HTML, sel


def test_visible_interface_text_is_chinese():
    text = _visible_text(HTML)
    for bad in ("DInSAR", "SBAS", "InSAR", "Landsat", "CRESDA", "NoData", "AOI",
                "SuperView", "Planetary"):
        assert bad not in text, bad
