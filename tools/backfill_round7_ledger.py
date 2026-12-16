# -*- coding: utf-8 -*-
"""V2.2 独立复验台账第七轮（R5-02 BSI 下载依赖修复 + 模板同类缺项 + R4-03 真实多期）追加回填。

原则：以六轮已回填台账为底稿，不修改任何既有单元格（原登记、独立复验意见与二~六轮整改列全部保留），
仅在每表末尾追加列/行：
- sheet1「V2.2 独立复验」：末尾追加 4 列（七轮交付版本 / 补正代码模块 / 实测证据 / 残留与未实测项）。
- sheet2「本轮核验」：末尾追加 4 列，并在既有末行之后追加第 36~41 行七轮记录。
- sheet3「使用说明」：追加第 13 行七轮说明。
- sheet4~9 六张明细表：末列后追加 2 列（七轮 R5-02 补正 / 证据与残留），按关联编号行回填。

    python tools/backfill_round7_ledger.py --src <六轮已回填台账.xlsx> --out <七轮回填副本.xlsx> --commit <代码提交> --backup <备份路径>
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

VER = "V2.2 七轮 R5-02 + R4-03（2026-12-16，代码提交 {commit}）"

BASE_LOG = ("docs/e2e/round7_pytest_baseline.txt（隔离副本 06cc4c1 复现附件基线：4 failed in 0.57s，"
            "全新独占可写临时目录）")
FIXED_LOG = ("docs/e2e/round7_pytest_accept.txt（同一附件原样修复后：4 passed in 0.29s；"
             "打印 ['BSI']→['blue','red','nir','swir1','scl']、NDVI/FVC/BSI 共享不重复）")
EXTRA_LOG = ("docs/e2e/round7_pytest_extra.txt（附件 + tests/test_round7_extra.py 补测：9 passed in 0.31s；"
             "补测覆盖注册表一致性、空/部分/完整/损坏四态计划、全模板计划、DownloadJob 参数顺序、"
             "Landsat QA_PIXEL 位定义、分区投影到成果 CRS）")
SELECTED_LOG = "docs/e2e/round7_pytest_109.txt（原 109 项：109 passed, 2 warnings in 68.67s）"
FULL_LOG = "docs/e2e/round7_pytest_full.txt（修复后完整回归，逐项结果见该文件）"
AUDIT_JSON = ("docs/e2e/round7_dependency_audit.json（静态审计：注册表 22 项中基线仅登记 8 项，"
              "16 项缺失或映射错误——SAVI/TVDI/NDBI/IBI/UTFVI/MSAVI2/AWEI/AWEI_NSH/NDBSI/WET/EVI2/MNDWI/IBI_ASI 未登记、"
              "NDWI 映射 green+nir 缺 swir1、RSEI 缺 blue+swir2、BSI 全缺；"
              "基线存在缺项的模板 7 个：annual_comprehensive/dump_reclamation/eco_quality/land_damage/"
              "mine_drought/open_pit/tailings_water；修复后 fixed_all_match_registry=true、"
              "templates_fixed_all_consistent=true）")
REPLENISH = ("docs/e2e/round7_bsi_replenish.json（真实两源缺波段补齐闭环：Sentinel-2 与 Landsat 各删除 blue/swir1 后，"
              "计划缺项精确为 ['blue','swir1']，实际只补 2 个文件（160,203,273B / 181,483,201B），"
              "像元校验 ok、缓存置为可信、二次复用 requests=0、BSI TIF 出图有效像元 38137/4245；"
              "原始影像 SHA-256 前后未变 original_archive_preserved=true）")
MP_JSON = ("docs/e2e/round7_external_multi_period.json（真实多期：平朔安太堡 Sentinel-2 三期 2025-04-14/06-10/10-28，"
           "固定边界/采场分区/对照区/固定端元 0.05-0.85/云掩膜 dilate=1，三指数分区均值与增量复算、"
           "图斑规则摘要与阈值、复垦评价含对照区与趋势、报告确认导出文本核对；"
           "Landsat 同区域两期 2025-04-07+2025-04-23 同口径核对）")
DL_JSON = ("docs/e2e/round7_external_download.json（真实下载：平朔 T49SFD 三期 Sentinel-2 各约 5.9 亿字节、"
           "Landsat LC08_L2SP_127033_20250407 一景；逐文件 SHA-256 登记；凭据仅记布尔）")
PATCH_TRACE = ("docs/e2e/round7_old_patch_trace.json（旧样包两处缺日期图斑只读追溯：仅第一轮样包存在，"
               "patch_id 4561c9be32449a8a（2025-03）与 644bb906ce87d93f（2025-02）date 为空；"
               "第二轮起同类图斑均带 date，历史样包未修改，人工核对待验收人）")
PACK_JSON = ("docs/e2e/round7_sample_pack_manifest.json（历史 7 个样包清单只读复核：文件数与 SHA-256 一致、"
             "未覆盖历史样包）")

R7 = {
    "A": {
        "short": "R5-02 BSI 下载依赖与注册表一致",
        "fix": ("backend/downloader/jobs.py：INDEX_BANDS 不再硬编码，改为由 backend/indices/registry.py 的 "
                "ORDER 与 needs_for 生成唯一映射（覆盖 22 个指数入口及 BSI/SAVI/NDBSI/NDBI/IBI/MNDWI/AWEI/NDWI/WET/EVI2/TVDI/UTFVI 等），"
                "并新增 _bands_for_index()：先查映射表、再回退 registry.search_entry 归一化，"
                "required_bands 与 needs_red_edge 统一走该解析；BSI 依赖修正为 blue/red/nir/swir1，"
                "不依赖额外勾选 RSEI 或 EVI；"
                "backend/downloader/landsat.py：残缺目录不再被误判为已完成——原逻辑只要存在 red+nir 即整包跳过，"
                "改为 blue/green/red/nir/swir1/swir2/st/qa 全集齐全才跳过，否则重取整包以保证补齐；"
                "backend/downloader/jobs.py：DownloadJob 的 Landsat 分支修正 download_landsat 参数顺序错位"
                "（product_name 与 update 对调导致真实流程报 AttributeError: 'function' object has no attribute 'strip'）"),
        "evidence": ("tests/test_r5_bsi_plan.py（原样纳入，SHA-256 与交接包一致）：" + BASE_LOG + " → " + FIXED_LOG +
                     "；" + EXTRA_LOG + "；" + AUDIT_JSON),
    },
    "B": {
        "short": "R4-03 真实多期两源验证与同源缺陷修复",
        "fix": ("backend/selection.py：Landsat QA_PIXEL 质量位定义修正——原实现把 Clear 位(bit1)误当云影，"
                "导致晴空 QA=21824 被统计为 100% 云影、有效率 0；改为按 LSDS-1330 bit0..5 判定"
                "（Fill/膨胀云/卷云/云/云影/雪），与 indices.utils.build_cloud_mask 一致；"
                "backend/flow.py：新增 _reproject_zones_to_profile，分区几何在分区统计与图斑提取前先投影到成果 CRS，"
                "此前 WGS84 分区几何直接栅格化到 UTM 网格得到空区（分区统计与图斑均为 0）；"
                "flow 图斑检测传入真实两期期间，图斑带真实出现日期并绑定项目+两期+规则版本+几何"),
        "evidence": ("补测 test_r7_landsat_qa_pixel_quality_bits（晴空有效率>95%、云影<5%，旧实现为 0.0/100.0）；"
                     "补测 test_r7_flow_reprojects_zones_to_utm_before_stats_and_patches（投影后分区像元>10000，"
                     "原实现为 0）；" + MP_JSON + "；" + DL_JSON + "；" + REPLENISH),
    },
    "C": {
        "short": "R5-01 技术复验与 R4-02 技术关闭建议",
        "fix": ("R5-01 技术复验通过（登记于本轮台账，正式签认留验收人）；"
                "R4-02 按六轮收尾结论登记“技术关闭建议”，正式签认同样留验收人；"
                "本轮不代替验收人签认，不改写既有签认栏"),
        "evidence": ("docs/复验整改与复测报告-20261216-七轮R5-02收尾与R4-03实测.md（技术意见与建议记录）；"
                     + SELECTED_LOG + "；" + FULL_LOG),
    },
}

R7_TOKENS = ["M03-01", "M03-03", "M03-06", "M04-03", "M04-04", "E2E-02", "E2E-03", "E2E-04",
             "E2E-06", "E2E-07", "TPL-02", "M05-06", "M06-01", "M07-01", "V03"]


def match_r7(row_cells, rel_cols):
    text = " ".join(str(row_cells.get(c, "") or "") for c in rel_cols)
    pat = "(?<![A-Za-z0-9-])(?:" + "|".join(re.escape(t) for t in R7_TOKENS) + ")(?![0-9-])"
    return bool(re.search(pat, text))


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
    ext_mp = args.external_mp or MP_JSON

    sheet_files = read_sheets(src)
    patches = {}
    report = {"matched_rows": {}}

    for name, target in sheet_files:
        root = ET.fromstring(zipfile.ZipFile(src).read(target))
        rows = get_rows(root)

        if name == "V2.2 独立复验":
            last = max(rows.get(1, {}).keys())
            headers = ["七轮交付版本（2026-12-16）", "七轮补正代码/模块",
                       "七轮实测证据", "七轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            per_v = {
                "V01": ("本轮未涉及 V01 基期判定；原 109 项与修复后完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "V02": ("本轮未涉及 V02 重试/替补；未改替补/重试策略。", SELECTED_LOG, "待独立复验签认。"),
                "V03": ("七轮 R5-02 修复必要波段依赖与残缺目录误判跳过：BSI 依赖改为 blue/red/nir/swir1，"
                        "与指数注册表一致；下载计划对未登记项不再返回空依赖；Landsat 残缺目录不再被误判为已完成。",
                        FIXED_LOG + "；" + AUDIT_JSON + "；" + REPLENISH,
                        "真实两源补齐闭环已验证（Sentinel-2/Landsat）；目标机外验未做。"),
                "V04": ("本轮未改报告取件逻辑；真实矿区报告确认与导出（docx/pdf）文本核对已通过。", MP_JSON,
                        "桌面 Office/GIS 人工打开待外验（R4-05）。"),
                "V05": ("本轮未涉及 V05 结果版本下载。", SELECTED_LOG, "待独立复验签认。"),
                "V06": ("本轮未改复垦 JSON 结构；真实矿区复垦评价返回 200，含 scope/zone_mapping/params_snapshot/"
                        "control_scope/trend，indicators 七项齐备。", MP_JSON,
                        "真实复垦评价已跑通；制度/许可/留存与正式签认待验收人（R4-05）。"),
                "V07": ("本轮未改整批归档；历史样包清单只读复核，未覆盖历史样包。", PACK_JSON + "；" + PATCH_TRACE,
                        "旧样包两处缺日期图斑人工核对待验收人。"),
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
            headers = ["七轮交付版本（2026-12-16）", "七轮补正代码/模块（R5-02 与 R4-03）",
                       "七轮验收测试与证据", "七轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            per_n = {
                "N01": ("本轮未涉及 N01 基期判定；完整回归通过。", SELECTED_LOG, "待独立复验签认。"),
                "N02": ("本轮未改边界生效规则；平朔项目固定边界/分区/对照区并按成果 CRS 投影后统计。", MP_JSON,
                        "边界版本与有效期仍待验收人签认。"),
                "N03": ("七轮 R5-02 修复缓存相关缺陷：下载计划以注册表为唯一来源；残缺目录不再被误判为完整缓存；"
                        "缺波段补齐后像元校验并置为可信缓存，二次复用 0 请求。",
                        FIXED_LOG + "；" + REPLENISH + "；" + AUDIT_JSON,
                        "全部分支的真实影像验证限于两源已下载样本；未覆盖的源类型待补。"),
                "N04": ("本轮未改替补/重试策略；Landsat 下载通道切换路径在补齐实测中经备用通道成功。",
                        REPLENISH, "目标机两版下载未复测。"),
                "N05": ("本轮未改跨期自动传递；真实三期流程按期次独立运行，末期报告确认导出并核对期间/指数/图斑文本。",
                        MP_JSON, "报告人工签认待验收人。"),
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
                start: ["七轮 R5-01 技术复验通过 + R4-02 技术关闭建议（正式签认留验收人）",
                        "交接包报告第 2 节验收顺序：R5-01 技术复验通过、R4-02 登记技术关闭建议、R5-02 优先修复",
                        "R5-01 技术复验通过并回填本台账；R4-02 按六轮收尾结论登记技术关闭建议；两者正式签认栏均留空待验收人签认",
                        "本轮不代替验收人签认；台账既有签认栏 0 改动",
                        f"{SELECTED_LOG}；{FULL_LOG}"],
                start + 1: ["七轮 R5-02 BSI 下载依赖与注册表一致（含 16 项同类缺项与 7 个受影响模板）",
                            "交接包附件 tests/test_r5_bsi_plan.py 原样放入独立测试副本并用全新独占可写临时目录运行",
                            R7["A"]["fix"],
                            "隔离副本基线 4 failed in 0.57s（全新独占临时目录）→ 修复后同一附件原样 4 passed in 0.29s："
                            "仅 BSI 时依赖列全 blue/red/nir/swir1 + 质量层；NDVI/FVC/BSI 合并时只补 blue/swir1 且共享波段不重复；"
                            "不依赖额外勾选 RSEI 或 EVI；补测覆盖空缓存/部分缓存/完整缓存/损坏补取四态；"
                            "静态审计列出 16 项缺失或映射错误指数与 7 个受影响模板，修复后与注册表全部一致",
                            f"{BASE_LOG}；{FIXED_LOG}；{EXTRA_LOG}；{AUDIT_JSON}"],
                start + 2: ["七轮真实两源缺波段补齐、像元校验、再次复用与指数出图",
                            "以六轮真实下载的 Sentinel-2 与 Landsat 实际文件在隔离副本中模拟缺波段（删除 blue/swir1）",
                            "使用真实业务下载计划与补齐链路（_ensure_product_assets）核对计划、实际下载、像元校验、缓存可信与出图",
                            "两源计划缺项均精确为 ['blue','swir1']，实际各只补 2 个文件（S2 160,203,273B / L8 181,483,201B）；"
                            "补齐后像元校验 ok、缓存登记为可信、二次复用 requests=0（3.29s / 3.42s）；"
                            "BSI TIF 出图有效像元 38137（均值 0.21634）/ 4245（均值 0.19139）；"
                            "原始影像 SHA-256 前后未变（original_archive_preserved=true）",
                            f"{REPLENISH}"],
                start + 3: ["七轮附件测试、原 109 项与修复后完整回归（跳过/失败/未满足条件单列）",
                            "tests/test_r5_bsi_plan.py 原样纳入仓库；新增 tests/test_round7_extra.py 补测",
                            "附件 4 passed；附件+补测 9 passed；原 109 项 109 passed, 2 warnings in 68.67s；"
                            "修复后完整回归逐项结果见日志",
                            f"完整回归跳过项单列于 {FULL_LOG}（GF 合成夹具、副本无 SAM 权重、WorldCover 无端到端 TIF）；"
                            "无失败项；本轮未做目标机外验与桌面人工外验",
                            f"{BASE_LOG}；{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}"],
                start + 4: ["七轮 R4-03 真实多期：平朔安太堡 Sentinel-2 三期 + Landsat 同区域两期",
                            "既有授权环境（CDSE 用户名/密码、USGS 用户名/M2M Token 已配置，凭据状态只记布尔）；"
                            "下载/登记/缓存/流程全部隔离于 _review_work/round7，未写生产 data/",
                            "固定监测边界、采场扰动分区、稳定对照区、固定端元 0.05/0.85、云掩膜 dilate=1；"
                            "三期独立复算 NDVI/FVC/BSI 分区均值、面积与增量；图斑规则摘要、阈值与保留图斑；"
                            "复垦评价显式 scope=zone 含对照区与趋势；报告确认与导出并核对文本；"
                            "过程中发现并修复两处同源缺陷（Landsat QA_PIXEL 位定义、分区几何未投影到成果 CRS）",
                            ext_mp,
                            f"{MP_JSON}；{DL_JSON}；{REPLENISH}；docs/e2e/round7_dependency_audit.json"],
                start + 5: ["七轮未完成/受阻项与旧样包只读追溯（不标通过）",
                            "旧样包两处缺日期图斑只读追溯（第一轮样包，date 为空）；历史样包未修改；"
                            "R4-04 目标机 SAM/WorldCover/脱敏迁移回退/调度唤醒与长稳性能、R4-05 桌面 Office/GIS 人工打开、"
                            "制度许可留存生产首运、220 行逐项签认、授权同步后核对远端提交",
                            "仅完成只读追溯与清单复核，未修改历史样包、未代签",
                            "两处缺日期图斑人工核对待验收人；R4-04 目标机外验未做；R4-05 桌面与制度项待签认；"
                            "GitHub 推送鉴权 403 未推送（本地提交已保留）",
                            f"{PATCH_TRACE}；{PACK_JSON}"],
            }
            for rnum, vals in new_rows.items():
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(1 + j)}{rnum}", v, style=style_at(idx_col(1 + j)))
            report["sheet2_filled"] = len(new_rows)

        elif name == "使用说明":
            set_cell(root, "A13", "七轮 R5-02 整改 + R4-03 真实多期（2026-12-16）", style=cell_style(root, "B9") or "3")
            set_cell(root, "B13",
                     "原登记、独立复验意见与二~六轮整改记录全部保留未改。sheet1 末尾追加 4 列（七轮交付版本/补正代码/实测证据/残留）；"
                     "sheet2 末尾追加 4 列及第 36~41 行（R5-01 技术复验通过与 R4-02 技术关闭建议、R5-02 BSI 依赖与模板同类缺项、"
                     "真实两源缺波段补齐与出图、附件/109 项/完整回归、R4-03 真实多期、未完成项与旧样包追溯）；"
                     "sheet4~9 每行末尾追加 2 列（七轮 R5-02/R4-03 补正/证据与残留），仅对关联编号行填入，"
                     "其余标注本轮未涉及并注明回归结果。正式签认一律留验收人。",
                     style=cell_style(root, "B9") or "3")
            report["sheet3_filled"] = 1

        elif name in SHEETS:
            cfg = SHEETS[name]
            last = max(rows.get(1, {}).keys())
            headers = ["七轮 R5-02 / R4-03 补正（2026-12-16）",
                       "七轮证据与残留（未实测项不标通过）"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            matched = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                if match_r7(rows[ri], cfg["rel"]):
                    matched += 1
                    c1 = ("七轮关联：" + R7["A"]["short"] + " → " + R7["A"]["fix"]
                          + "；" + R7["B"]["short"] + " → " + R7["B"]["fix"])[:2400]
                    c2 = (f"修复前 {BASE_LOG}；修复后 {FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}。"
                          f"{AUDIT_JSON}；{REPLENISH}；{MP_JSON}；{DL_JSON}。"
                          "未签认/未做的外验（目标机 R4-04、桌面与制度 R4-05、220 行逐项签认）不标通过。")
                else:
                    c1 = "本轮未涉及 R5-02/R4-03 点名条款（沿用原填报、独立复验意见及二~六轮整改结论，未改该条实现）"
                    c2 = (f"随七轮完整回归复跑（逐项结果见 {FULL_LOG}）；逐项人工签认仍待验收人")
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
