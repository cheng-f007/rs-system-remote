# -*- coding: utf-8 -*-
"""复验交付：同一矿区三期样包生成与打开/一致性校验（调用 tools/build_review_sample_pack.py）。

验证：
1. 三期流程（隔离运行目录）产物齐全，分区统计/图斑/复垦/报告/制图/GIS 包/归档可逐文件打开；
2. 结果相互对应：FVC 均值随恢复单调升、分区统计 JSON=CSV、图斑 JSON=规则子项=GPKG=CSV、
   复垦前/后/当前+对照+序列趋势一致、报告确认版与制图运行/期间对应、归档 manifest 对应项目期次；
3. 打开校验失败数为 0（无坏 zip/坏 docx/坏 tif/坏 pdf）。
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
for p in (ROOT, TOOLS):
    if p not in sys.path:
        sys.path.insert(0, p)

import build_review_sample_pack as pack  # noqa: E402


def test_review_sample_pack_three_periods_open_and_consistent(tmp_path):
    out = tmp_path / "sample_pack"
    manifest = pack.build(str(out), clean=True)
    assert manifest["ok"] is True, (
        manifest["open_check"],
        [c for c in manifest["consistency_checks"] if not c["passed"]],
    )
    assert manifest["periods"] == ["2025-01", "2025-02", "2025-03"]
    # 234 个左右文件逐一能打开（至少包括 tif/png/pdf/docx/zip/json/csv/gpkg）
    by_type = manifest["open_check"]["by_type"]
    for ext in (".tif", ".png", ".pdf", ".docx", ".zip", ".json", ".csv", ".gpkg"):
        assert by_type.get(ext, {}).get("total", 0) >= 1, (ext, by_type)
        assert by_type[ext]["opened"] == by_type[ext]["total"], (ext, by_type)
    assert manifest["open_check"]["failed"] == 0
    # 三期运行：第 1 期无上一期图斑 → partial；第 2/3 期全链路 success
    st = {r["period"]: r["status"] for r in manifest["runs"]}
    assert st["2025-01"] == "partial" and st["2025-02"] == "success"
    assert st["2025-03"] == "success"
    # 导出文件均存在且非空
    assert os.path.isfile(out / "04_exports" / "监测报告_2025-03_确认版.docx")
    assert os.path.isfile(out / "04_exports" / "归档包_2025-03.zip")
    assert os.path.isfile(out / "00_manifest.json")
    saved = json.loads((out / "00_manifest.json").read_text(encoding="utf-8"))
    assert saved["report_id"] == manifest["report_id"]
    assert all(c["passed"] for c in saved["consistency_checks"])
