# -*- coding: utf-8 -*-
"""V2.2 独立复验台账第六轮（R4-02 收尾：严格缺参 + 参数快照贯通 + flow_runs 替换失败原始错误保留 + R4-03 真实两源验证）追加回填。

原则：以五轮已回填台账为底稿，不修改任何既有单元格（原登记、独立复验意见与二~五轮整改列全部保留），
仅在每表末尾追加列/行：
- sheet1「V2.2 独立复验」：末尾追加 4 列（六轮交付版本 / 补正代码模块 / 实测证据 / 残留与未实测项）。
- sheet2「本轮核验」：末尾追加 4 列，并在既有末行之后追加第 30~35 行六轮记录。
- sheet3「使用说明」：追加第 12 行六轮说明。
- sheet4~9 六张明细表：末列后追加 2 列（六轮 R4-02 收尾补正 / 证据与残留），按关联编号行回填。

    python tools/backfill_round6_ledger.py --src <五轮已回填台账.xlsx> --out <六轮回填副本.xlsx> --commit <代码提交> --backup <备份路径>
"""
import argparse
import json
import os
import re
import shutil
import sys
import zipfile
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backfill_round3_ledger import (  # noqa: E402
    read_sheets, get_rows, cell_style, set_cell, update_dimension, idx_col, SHEETS,
)

VER = "V2.2 六轮 R4-02 收尾 2026-12-16（代码提交 {commit}）"

HANDOFF_BASE = ("交接包独立核验环境记录：《分区缺参与端元对照.txt》1 failed, 1 passed in 1.16s（缺 zone_id 返回 200 静默代填）；"
                "《重点102例重跑.txt》102 passed in 24.86s；《扩大选测首次记录.txt》846 例 842 passed/1 failed/1 skipped/"
                "2 errors（两项准备错误为同一次 flow_runs.json 替换 WinError 5）")
BASE_LOG = "docs/e2e/round6_pytest_baseline.txt（隔离副本 3d2bf6f 复现 1 failed, 1 passed in 2.00s）"
FIXED_LOG = ("docs/e2e/round6_pytest_accept.txt（2 passed in 1.89s；缺 zone_id→400 无 indicators；"
             "{} / mask none / 固定 0.05+0.85 参数对照 256 像元 68.75 / 68.75 / 67.3177）")
EXTRA_LOG = "docs/e2e/round6_pytest_extra.txt（test_r5_accept.py + test_round6_extra.py 5 例，7 passed in 3.35s）"
SELECTED_LOG = "docs/e2e/round6_pytest_102.txt（102 passed, 2 warnings in 65.05s）"
FULL_LOG = "docs/e2e/round6_pytest_full.txt（933 passed, 6 skipped, 49 warnings in 228.17s）"
BATCH_JSON = "docs/e2e/round6_pytest_batches.json"
PACK_JSON = ("docs/e2e/round6_sample_pack_check.json（313 文件 0 失配；round4 复核 ok；显式 scope=zone/compat_source=explicit；"
             "参数快照 ps-47ecf9439e58 method=fixed 0.05/0.85；独立栅格化 256 像元/独立固定端元从 NDVI 复算 FVC 增量 67.3177=导出；"
             "参数快照 JSON/主报告/复垦报告/归档 manifest 与字节版本一致）")
UI_JSON = ("docs/e2e/ui_real_page_round6_20261216.json（ok=True steps=11 fail=0；缺项目/缺分区(地块填分区号)页面阻断 0 请求；"
           "项目参数快照固定 67.3177 版本 ps-912cf321bb65；切自动 68.75/版本 ps-f8039dc9c917；显式固定回同版本；"
           "保存+刷新沿用 source=project；复垦报告 Word/PDF 与归档 ZIP 版本/数值一致；截图 round6_ui_evidence/01~10）")
EXTERNAL_DL = ("docs/e2e/round6_external_download.json（真实下载：Sentinel-2 S2A_20250414 599,144,922B/95.3s、"
               "S2B_20250407 608,435,619B/127.8s、S2C_20250323 588,315,937B/77.5s（CDSE，各 7 波段文件）；"
               "Landsat-8 LC08_L2SP_127033_20250423 852,733,379B/144.9s/24 文件（USGS M2M）；45 文件 SHA-256 登记；"
               "缓存复用：重复请求 Sentinel 8.4s、Landsat 3.42s（不再传输波段字节）；资产计划缺 0）")
EXTERNAL_MP_PLACEHOLDER = "MULTI_PERIOD_PENDING"

R6 = {
    "A": {
        "short": "R4-02 收尾-1 显式分区严格缺参",
        "fix": ("backend/app.py::api_v15_reclamation：scope=zone 独立校验 project_id 与 zone_id（缺任一 400 且无 indicators，"
                "parcel_id 即使等于分区号也不代填）；旧版无 scope 不再以 parcel_id 代填分区号，带 project 无 zone 400 不回退全图，"
                "仅保留无 scope 且有兼容标识（zone_id 或完全无范围）的 legacy_inferred / legacy_unscoped 并带响应头/日志追踪；"
                "frontend/v2.js：删除 zoneId||parcelId 代填，缺项目/缺分区分别抛错不发请求"),
        "evidence": ("tests/test_r5_accept.py::test_explicit_zone_without_zone_id（400 无指标）；"
                     "tests/test_round6_extra.py::test_r6_explicit_zone_requires_project_and_zone_independently；"
                     + UI_JSON + "；" + BASE_LOG + "→" + FIXED_LOG),
    },
    "B": {
        "short": "R4-02 收尾-2 参数快照贯通与同版本跨端一致",
        "fix": ("backend/params_snapshot.py（快照 schema/版本 ps-…/来源/方法/实际端元 resolved_endmembers）；"
                "app.py 评价接口 params/options.params/save_project_params、params_snapshot/params_version/fvc_method/zone_mapping.params_version、"
                "响应头 X-RS-Params-Version/X-RS-FVC-Method 与日志 reclamation params:；indices/ndvi_fvc.py 回传实际端元；"
                "flow.py stats/reclam 带 params_snapshot；reporting.py summarize_reclamation/normalize_report_for_write、"
                "archive_batch 虚拟文件；app.py 报告/归档接口写快照与 参数快照_<ver>.json/复垦评价_<ver>.json；"
                "frontend 端元方式控件/保存项目参数/参数展示/生成复垦报告/归档按钮；数值由参数动态计算，未硬编码、未强制所有矿区固定端元"),
        "evidence": ("tests/test_r5_accept.py::test_fvc_parameter_comparison（68.75 / 68.75 / 67.3177 打印对照）；"
                     "tests/test_round6_extra.py::test_r6_fixed_and_auto_endmember_snapshots、"
                     "test_r6_same_param_version_cross_end_consistency、test_r6_frontend_has_param_controls_and_no_parcel_fallback；"
                     + PACK_JSON + "；" + UI_JSON),
    },
    "C": {
        "short": "R4-02 收尾-3 flow_runs.json 替换偶发失败根因与原始错误保留",
        "fix": ("backend/flow.py：_save_unlocked 唯一临时名（pid/线程/uuid）+ fsync；_replace_file 重试（RS_FLOW_RUNS_REPLACE_RETRIES 默认 12，"
                "指数退避封顶 0.5s）；每次失败/重试成功/最终失败日志均保留原始异常类型、消息、winerror、tmp 与目标路径；"
                "最终以原始异常对象抛出并 add_note 原始错误摘要，finally 清理残留 tmp；_write_run 读存储 strict=True 保留原始读错误不静默覆盖"),
        "evidence": ("tests/test_round6_extra.py::test_r6_flow_runs_atomic_write_preserves_original_error"
                     "（注入 PermissionError WinError 5：重试成功保留原始错误日志；持续失败抛出原始错误文本且无 .tmp 残留、原文件未破坏）；"
                     + SELECTED_LOG + "；" + FULL_LOG),
    },
}

R6_TOKENS = {
    "R6": ["V06", "M08-01", "M08-02", "E2E-07", "E2E-11"],
}


def match_r6(row_cells, rel_cols):
    text = " ".join(str(row_cells.get(c, "") or "") for c in rel_cols)
    return bool(re.search(r"(?<![A-Za-z0-9-])(?:V06|M08-01|M08-02|E2E-07|E2E-11)(?![0-9-])", text))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commit", default="PENDING")
    ap.add_argument("--backup", default="")
    ap.add_argument("--external-mp", default="")
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    out = os.path.abspath(args.out)
    if args.backup:
        bk = os.path.abspath(args.backup)
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        shutil.copy2(src, bk)
        print("backup:", bk)
    VER_STR = VER.format(commit=args.commit)
    ext_mp = args.external_mp or EXTERNAL_MP_PLACEHOLDER

    sheet_files = read_sheets(src)
    patches = {}
    report = {"matched_rows": {}}

    for name, target in sheet_files:
        root = ET.fromstring(zipfile.ZipFile(src).read(target))
        rows = get_rows(root)

        if name == "V2.2 独立复验":
            last = max(rows.get(1, {}).keys())
            headers = ["六轮 R4-02 收尾交付版本（2026-12-16）", "六轮补正代码/模块", "六轮实测证据", "六轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            per_v = {
                "V01": ("本轮未涉及 V01 基期判定；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "V02": ("本轮未涉及 V02 重试/替补；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "V03": ("本轮 flow 仅在 stats/reclam/_adapter_report 增加 params_snapshot，不改波段可读性校验；完整回归通过。",
                        FULL_LOG, "真实两源真实下载已完成 4 景；目标机外验未做。"),
                "V04": ("本轮页面复垦区增加参数快照/端元/复垦报告/归档操作并真实浏览器验证；完整回归通过。",
                        UI_JSON, "真实页面复垦操作已测；目标机两版下载未复测。"),
                "V05": ("本轮未涉及 V05 结果版本下载；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "V06": ("六轮 R4-02 收尾：" + R6["A"]["fix"] + "；" + R6["B"]["fix"] + "；" + R6["C"]["fix"],
                        R6["A"]["evidence"] + "；" + R6["B"]["evidence"] + "；" + R6["C"]["evidence"]
                        + f"；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}；{EXTERNAL_DL}；{ext_mp}",
                        "本机修复与补测全过；R5-01 独立复验确认尚未签认；Landsat 仅完成下载+缓存复用（未做 Landsat 多期指数）；目标机外验与其余 R4-04/R4-05 未做。"),
                "V07": ("本轮整批归档新增虚拟文件 参数快照_<ver>.json 与 复垦评价_<ver>.json，manifest 记 params_version；六轮样包重建后归档一致性已复核。",
                        PACK_JSON, "待独立复验签认。"),
            }
            n = 0
            for ri in sorted(rows):
                if ri < 2:
                    continue
                code = str(rows[ri].get(1, "")).strip()
                if code not in per_v:
                    continue
                vals = [VER_STR, per_v[code][0], per_v[code][1], per_v[code][2]]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(last + 1 + j)}{ri}", v)
                n += 1
            report["sheet1_filled"] = n

        elif name == "本轮核验":
            last = max(rows.get(1, {}).keys())
            headers = ["六轮 R4-02 收尾交付版本（2026-12-16）", "六轮补正代码/模块（与 R4-02 收尾对应）",
                       "六轮验收测试与证据", "六轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            per_n = {
                "N01": ("本轮未涉及 N01 基期判定；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "N02": ("本轮未涉及 N02 边界生效；六轮样包重建通过。", PACK_JSON, "待独立复验签认。"),
                "N03": ("本轮 flow 仅增 params_snapshot 透传，不改波段可读性校验。", FULL_LOG, "Landsat 多期指数与目标机外验未做。"),
                "N04": ("本轮未改替补/重试策略；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "N05": ("本轮未改图斑逻辑；六轮样包重建与复算通过。", PACK_JSON, "旧样包 2 个缺日期图斑待人工核对。"),
            }
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                if code not in per_n:
                    continue
                vals = [VER_STR, per_n[code][0], per_n[code][1], per_n[code][2]]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(last + 1 + j)}{ri}", v)

            def style_at(col_letter, tmpl_row=15):
                return cell_style(root, f"{col_letter}{tmpl_row}") or cell_style(root, f"A{tmpl_row}") or "3"

            start = max(rows.keys()) + 1
            new_rows = {
                start: ["六轮 R4-02 收尾-1 显式 scope=zone 严格缺参（前后端独立校验，parcel_id 不代填）",
                        "交接包附件 test_explicit_zone_without_zone_id：scope=zone + 有效 project_id、省略 zone_id、parcel_id=已有分区号 → 200（静默代填），断言 400 失败",
                        R6["A"]["fix"],
                        "修复前隔离副本 1 failed, 1 passed in 2.00s；修复后附件 2 passed in 1.89s（缺 zone 400 无 indicators；打印 68.75/68.75/67.3177）；补测 7 passed：scope=zone 缺 project→400、缺 zone（parcel=分区号）→400、都缺→400、旧版带 project 无 zone→400 不回退全图、旧版无 project 仅 parcel→200 legacy_unscoped；页面缺项目/缺分区(地块填分区号)阻断且 0 评价请求",
                        f"{BASE_LOG}；{FIXED_LOG}；{EXTRA_LOG}；{UI_JSON}"],
                start + 1: ["六轮 R4-02 收尾-2 参数快照贯通页面/计算/JSON/报告/归档与同版本跨端一致",
                            "交接包 test_fvc_parameter_comparison：{} 256 68.75；mask none 256 68.75；固定 0.05/0.85 256 67.3177",
                            R6["B"]["fix"],
                            "固定端元 0.05/0.85→67.3177、自动→68.75（由参数动态计算；另一组 0.08/0.80 数值版本均不同；项目参数/请求覆盖/默认/保存 project_saved 行为均验证）；resolved_endmembers 记录各期实际端元与 fvc-em 版本；同一参数版本在接口 JSON、Word/PDF 报告文本与字节、归档 参数快照/复垦评价 JSON 与 manifest 全一致；页面 11 步真实操作通过",
                            f"{FIXED_LOG}；{EXTRA_LOG}；{PACK_JSON}；{UI_JSON}"],
                start + 2: ["六轮 R4-02 收尾-3 flow_runs.json 原子替换偶发失败（WinError 5）根因修复与原始错误保留",
                            "交接环境扩大选测首轮 2 项准备错误：固定临时名 flow_runs.json.tmp 直接 os.replace 被 Windows 拒绝（PermissionError WinError 5），且旧 _load_unlocked 读失败静默返空库",
                            R6["C"]["fix"],
                            "注入 PermissionError(5) 前两次失败：唯一临时名 + 重试成功后告警日志保留原始错误文本与 winerror；持续失败：抛出原始异常对象（文本含原始错误）并带 note、日志含最终失败、无 .tmp 残留、原文件未破坏；本机 102 例首轮未复现该偶发失败（已用确定性注入测试覆盖）",
                            f"{EXTRA_LOG}；{SELECTED_LOG}"],
                start + 3: ["六轮附件测试、补测与完整回归",
                            "tests/test_r5_accept.py（SHA-256 0b6d472f…e6e0 与交接包一致，未改断言）；新增 tests/test_round6_extra.py 5 函数",
                            "交接包 1 failed/1 passed in 1.16s；隔离副本基线 1 failed/1 passed in 2.00s；修复后附件 2 passed in 1.89s；附件+补测 7 passed in 3.35s；16 文件 102 例 102 passed, 2 warnings in 65.05s",
                            "完整回归 933 passed / 6 skipped / 0 failed（228.17s；较五轮 +7=附件 2+补测 5）；6 skipped=GF 合成夹具 3+副本无 SAM 权重 2+WorldCover 无端到端 TIF 1；交接环境 846 例首轮记录单列不与本机重复相加",
                            f"{BATCH_JSON}；{BASE_LOG}；{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}"],
                start + 4: ["六轮四期样包重建与独立复算、真实页面记录",
                            "docs/e2e/sample_pack_round6_20261216/（313 文件；项目 params 显式 FVC fixed 0.05/0.85；复垦改为显式 scope=zone + 项目参数快照；历史样包 sample_pack_20261215 与 round2~round5 未覆盖）",
                            "构建 ok=true files=313 checks_failed=[]（9.37s）；独立复核 tools/verify_round6_sample_pack.py ok=true problems=[]：独立投影栅格化 256 像元、固定端元从 NDVI TIF 独立复算 FVC 增量 67.3177=导出、参数快照/报告/归档版本与字节一致",
                            "页面真实浏览器（隔离 uishow_r6，8903 端口）11 步 0 失败：缺项目/缺分区(parcel=分区号)阻断 0 请求；项目固定 67.3177/版本 ps-912cf321bb65；自动 68.75/版本 ps-f8039dc9c917；显式固定回同版本；保存后刷新沿用；复垦报告 Word/PDF 与归档 ZIP 版本数值一致；注：round5 校验脚本 legacy_trace 断言不适用于六轮样包（新样包为显式 scope），故用六轮校验脚本",
                            f"{PACK_JSON}；docs/e2e/round6_pack_build.txt；{UI_JSON}；tools/verify_round6_sample_pack.py；tools/verify_round6_ui.py"],
                start + 5: ["六轮 R4-03 真实两源下载、缓存复用与单源多期核对",
                            "既有授权环境（CDSE 用户名/密码、USGS 用户名/M2M Token 已配置，凭据状态只记布尔；下载/登记/缓存全部隔离于 _review_work/round6/ext，未写生产 data/）",
                            EXTERNAL_DL,
                            ext_mp,
                            f"{EXTERNAL_DL}；{ext_mp}；docs/e2e/round6_external_download.json；docs/e2e/round6_external_multi_period.json"],
            }
            for rnum, vals in new_rows.items():
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(1 + j)}{rnum}", v, style=style_at(idx_col(1 + j)))
            report["sheet2_filled"] = len(new_rows)

        elif name == "使用说明":
            set_cell(root, "A12", "六轮 R4-02 收尾（2026-12-16）", style=cell_style(root, "B9") or "3")
            set_cell(root, "B12",
                     "原登记、独立复验意见与二~五轮整改记录全部保留未改。sheet1 末尾追加 4 列（六轮交付版本/补正代码/实测证据/残留）；"
                     "sheet2 末尾追加 4 列及第 30~35 行（显式 scope 严格缺参、参数快照贯通与同版本跨端一致、flow_runs 替换失败原始错误保留、"
                     "附件/补测/102 例/完整回归 933 例、四期样包复算与真实页面、R4-03 真实两源下载与单源多期）；"
                     "sheet4~9 每行末尾追加 2 列（六轮 R4-02 收尾补正/证据与残留），仅对关联编号行填入，其余标注本轮未涉及并注明完整回归结果。",
                     style=cell_style(root, "B9") or "3")
            report["sheet3_filled"] = 1

        elif name in SHEETS:
            cfg = SHEETS[name]
            last = max(rows.get(1, {}).keys())
            headers = ["六轮 R4-02 收尾补正（2026-12-16，严格缺参/参数快照/flow_runs 原始错误）",
                       "六轮 R4-02 收尾证据与残留（未实测项不标通过）"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            matched = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                if match_r6(rows[ri], cfg["rel"]):
                    matched += 1
                    c1 = ("六轮 R4-02 收尾关联：" + R6["A"]["short"] + " → " + R6["A"]["fix"]
                          + "；" + R6["B"]["short"] + " → " + R6["B"]["fix"]
                          + "；" + R6["C"]["short"] + " → " + R6["C"]["fix"])[:1800]
                    c2 = (f"修复前 {HANDOFF_BASE}；{BASE_LOG}；修复后 {FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}。"
                          f"{PACK_JSON}；{UI_JSON}；{EXTERNAL_DL}；{ext_mp}。"
                          "未签认/未做的外验（R5-01 独立复验确认、Landsat 多期指数、目标机外验、R4-05 签认）不标通过。")
                else:
                    c1 = "本轮未涉及 R4-02 收尾点名条款（沿用原填报、独立复验意见及二~五轮整改结论，未改该条实现）"
                    c2 = ("随六轮完整回归复跑：933 passed / 6 skipped / 0 failed（228.17s，隔离副本含 tests/test_r5_accept.py 2 例与 "
                          "tests/test_round6_extra.py 5 例）；逐项人工签认仍待验收人")
                set_cell(root, f"{idx_col(last + 1)}{ri}", c1)
                set_cell(root, f"{idx_col(last + 2)}{ri}", c2)
            report["matched_rows"][name] = matched

        else:
            continue

        update_dimension(root)
        patches[target] = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="utf-8")

    tmp = out + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, patches.get(item.filename, zin.read(item.filename)))
    os.replace(tmp, out)

    changed = 0
    for name, target in sheet_files:
        before = get_rows(ET.fromstring(zipfile.ZipFile(src).read(target)))
        after = get_rows(ET.fromstring(zipfile.ZipFile(out).read(target)))
        for ri, cells in before.items():
            for ci, v in cells.items():
                if str(after.get(ri, {}).get(ci, "")) != str(v):
                    changed += 1
    report["existing_cells_changed"] = changed
    print(json.dumps({"out": out, "commit": args.commit, **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
