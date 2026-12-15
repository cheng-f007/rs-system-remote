# -*- coding: utf-8 -*-
"""RS-06：LST 归一化说明统一由执行结果生成（静态契约回归）。

不变量：
- 时序页不得再用 `norm !== "none"` 直接推断"已归一化"
- 必须从后端返回项的 `norm.applied` / `norm_note` 生成状态文案
- 结论与图表标题使用实际 appliedCount，而非请求参数
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "frontend", "app.js")
APP = os.path.join(ROOT, "backend", "app.py")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_timeseries_uses_actual_norm_result():
    js = _read(JS)
    assert "appliedCount = ok.filter" in js, "须从执行结果统计实际归一化景数"
    assert "x.norm && x.norm.applied" in js, "须读取后端 norm.applied 实际标志"
    assert 'skippedCount = ok.filter((x) => x.norm_note)' in js, "须识别 LST 跳过等 norm_note"
    assert "const normalized = appliedCount > 0;" in js, "结论/图表须用实际状态"


def test_no_request_based_norm_claim_in_status():
    js = _read(JS)
    # 旧写法 `(norm !== "none" ? " · 已相对辐射归一化" : "")` 必须消失
    assert '(norm !== "none" ? " · 已相对辐射归一化" : "")' not in js
    # 归一化的三种实际状态文案都在
    assert "归一化请求未生效" in js
    assert "归一化已跳过" in js


def test_backend_exposes_norm_note_and_applied():
    app = _read(APP)
    assert '"norm_note"' in app, "后端须回传跳过原因"
    assert '"applied"' in app, "后端须回传实际应用标志"
