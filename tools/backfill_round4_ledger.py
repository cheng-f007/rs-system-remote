# -*- coding: utf-8 -*-
"""V2.2 独立复验台账第四轮（R3-01~R3-04）追加回填。

原则：以三轮已回填台账为底稿，不修改任何既有单元格（原登记、独立复验意见、二轮/三轮整改列全部保留），
仅在每表末尾追加列/行：
- sheet1「V2.2 独立复验」：追加 M~P 列（四轮 R3 交付版本 / 补正代码模块 / 实测证据 / 残留）。
- sheet2「本轮核验」：追加 N~Q 列（N01~N05 与 R3 关系），并在第 16~23 行追加 R3-01~R3-04、补测与回归、
  四期样包复算、外部样例、未实测项记录。
- sheet3「使用说明」：追加第 10 行四轮回填说明。
- sheet4~9 六张明细表：末列后追加 2 列（四轮 R3 整改补正 / 证据与残留），按行内点名/关联编号回填。

    python tools/backfill_round4_ledger.py --src <三轮已回填台账.xlsx> --out <四轮回填副本.xlsx> --commit <代码提交>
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
    NS, read_sheets, get_rows, cell_style, set_cell, update_dimension, col_idx, idx_col, SHEETS,
)

VER = "V2.2 四轮 R3 整改 2026-12-16（代码提交 {commit}）"

BASE_LOG = "docs/e2e/round4_pytest_baseline.txt（交接包 3 failed/1 passed；隔离副本 3 failed, 1 passed in 2.32s）"
FIXED_LOG = "docs/e2e/round4_pytest_new_batch.txt（4 passed in 2.02s）"
EXTRA_LOG = "docs/e2e/round4_pytest_extra.txt（9 passed in 3.12s）"
SELECTED_LOG = "docs/e2e/round4_pytest_selected.txt（95 passed, 2 warnings in 33.28s）"
FULL_LOG = "docs/e2e/round4_pytest_full.txt（919 passed, 6 skipped, 49 warnings in 178.53s）"
BATCH_JSON = "docs/e2e/round4_pytest_batches.json"

R3_META = {
    "R3-01": {
        "short": "必要波段仅核对文件头，数据块损坏仍放行并写可信摘要",
        "case": "tests/test_r3_business.py::test_r3_truncated_pixel_block",
        "fix": "backend/flow.py::_verify_band_pixels/_check_scene_bands_detail/_cache_band_record/_ensure_product_assets：1024 窗口分块读像元；首次下载、补齐/重取、缓存首次登记均校验；仅 trust 且 pixel_verified 才写 checksum/pixel_verified，损坏标 stale 阻断",
        "evidence": "docs/e2e/round4_r3_pixel_check.json（all_ok=true：1200×1200 分 4 块、截尾 4096 3 块后 RasterioIOError、损坏不写可信摘要且 stale、修复后重取 pixel_verified=true、正常缓存复用不重复下载）；tests/test_round4_extra.py 3 例",
    },
    "R3-02": {
        "short": "指定运行版本下载未按不可变清单精确取主指数，缺主文件时以分类图代替",
        "case": "tests/test_r3_business.py::test_r3_missing_primary",
        "fix": "backend/app.py::_load_run_manifest/_resolve_manifest_artifact/_normalize_result_kind/api_download_result/api_result_image/api_result_file：按 manifest files[].rel 精确匹配 FVC.tif/_class.tif/_preview.png/_class.png，校验 manifest_digest 与实际 SHA-256；缺件 410、摘要失配 409、清单无此图层 410、不存在版本 404；flow._adapter_report 输出 original/class/preview 三类 download_urls",
        "evidence": "tests/test_round4_extra.py::test_r3_two_versions_artifacts_and_download_errors；docs/e2e/ui_real_page_round4_20261216.json（两版 FVC 各与本版清单一致、移走主文件不替代、不存在版本 404）",
    },
    "R3-03": {
        "short": "指定分区无效时仍按全图生成地块指标（未报错）",
        "case": "tests/test_r3_business.py::test_r3_unmatched_zone",
        "fix": "backend/app.py::api_v15_reclamation：范围判定提前到加载影像前，显式三模式 zone / explicit_geometry / full_extent；不匹配分区 404、跨项目分区 409、缺范围/几何无效/零像元重叠 400；backend/mine_reclamation.py::compute_indicators 输出 scope/scope_mode",
        "evidence": "tests/test_r3_business.py::test_r3_zone_scope 与 tests/test_round4_extra.py::test_r3_zone_modes_extra（不匹配、跨项目、合法分区与一致显式几何、不一致几何 400、带孔范围 mask_pixels 减少、空区 400、显式 full 200、导出字段）；docs/e2e/round4_sample_pack_check.json 复垦 JSON zone_mapping.mapped=true、scope_mode=zone",
    },
    "R3-04": {
        "short": "页面缺原生入口选择两版确认报告并分别下载 FVC（禁止注入临时链接替代）",
        "case": "页面原生按钮（真实浏览器 8 步）",
        "fix": "frontend/index.html#v2-r-detail 报告成果下载区；frontend/v2.js::reportDetail 从 payload.indices 生成原生 a.btn[data-v2-act=r-dl][download]（每指数原始/分类/预览三类），点击走浏览器原生下载",
        "evidence": "docs/e2e/ui_real_page_round4_20261216.json（ok=true，8 步 0 失败）；docs/e2e/round4_ui_evidence/（01_report_list.png、02/03 两版详情、v1/v2_FVC.tif、manifest_excerpt）；tools/verify_round4_ui.py",
    },
}

# 各明细表行内出现这些编号视为与某项 R3 相关
R3_TOKENS = {
    "R3-01": ["V03", "N03", "M03-01", "M03-03", "M03-06", "E2E-04"],
    "R3-02": ["V04", "V05", "RS-07", "M09-05", "M10-05", "E2E-10", "E2E-11"],
    "R3-03": ["V06", "M08-01", "M08-02", "E2E-07", "E2E-11"],
    "R3-04": ["V04", "M10-05", "E2E-11"],
}


def match_r3(row_cells, rel_cols):
    text = " ".join(str(row_cells.get(c, "") or "") for c in rel_cols)
    found = []
    for rid in sorted(R3_TOKENS):
        hit = re.search(r"(?<![A-Za-z0-9])" + re.escape(rid) + r"(?![0-9-])", text)
        if not hit:
            for tok in R3_TOKENS[rid]:
                if re.search(r"(?<![A-Za-z0-9-])" + re.escape(tok) + r"(?![0-9-])", text):
                    hit = True
                    break
        if hit:
            found.append(rid)
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commit", default="PENDING")
    ap.add_argument("--backup", default="")
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    out = os.path.abspath(args.out)
    if args.backup:
        bk = os.path.abspath(args.backup)
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        shutil.copy2(src, bk)
        print("backup:", bk)
    VER_STR = VER.format(commit=args.commit)

    sheet_files = read_sheets(src)
    patches = {}
    report = {"matched_rows": {}}

    for name, target in sheet_files:
        root = ET.fromstring(zipfile.ZipFile(src).read(target))
        rows = get_rows(root)

        if name == "V2.2 独立复验":
            headers = ["四轮 R3 整改交付版本（2026-12-16）", "四轮补正代码/模块", "四轮实测证据", "四轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(13 + j)}1", h)
            per_v = {
                "V01": ("本轮未涉及 R3 点名问题；V01 原修复（flow._run_approved）保留并随回归复测通过。", f"{SELECTED_LOG}（test_v22_extra.py 7 例通过）", "待独立复验签认。"),
                "V02": ("本轮未涉及 R3 点名问题；V02 原修复（_mark_candidates_consumed）保留并随回归复测通过。", f"{SELECTED_LOG}（test_v22_extra.py 7 例通过）", "待独立复验签认。"),
                "V03": ("R3-01 加强：" + R3_META["R3-01"]["fix"], R3_META["R3-01"]["evidence"] + f"；{EXTRA_LOG}", "真实两源下载与目标机外验未做，不以合成夹具替代。"),
                "V04": ("R3-02/R3-04 加强：" + R3_META["R3-02"]["fix"] + "；" + R3_META["R3-04"]["fix"], R3_META["R3-02"]["evidence"] + "；" + R3_META["R3-04"]["evidence"], "真实页面两版下载已测；两源真实在线下载未实测。"),
                "V05": ("R3-02 强化：不存在版本 404 保留；新增分类/预览分类型下载与缺件 410、摘要失配 409、清单无此图层 410。", R3_META["R3-02"]["evidence"], "待独立复验签认。"),
                "V06": ("R3-03 加强：" + R3_META["R3-03"]["fix"], R3_META["R3-03"]["evidence"], "生产中无复垦历史样例，仅隔离夹具与四期样包验证。"),
                "V07": ("本轮未涉及 R3 点名问题；V07 原修复（整批归档并入确认版 PDF）保留并随样包复测通过。", "docs/e2e/round4_sample_pack_check.json（archive_confirmed_pdf_matches_export=true）", "待独立复验签认。"),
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
                    set_cell(root, f"{idx_col(13 + j)}{ri}", v)
                n += 1
            report["sheet1_filled"] = n

        elif name == "本轮核验":
            headers = ["四轮 R3 整改交付版本（2026-12-16）", "四轮补正代码/模块（与 R3 编号对应）", "四轮验收测试与证据", "四轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(14 + j)}1", h)
            per_n = {
                "N01": ("本轮未涉及 R3 点名问题；V01 基期判定保留。", f"{SELECTED_LOG}（test_v22_extra.py::test_v22_approved_run 通过）", "待独立复验签认。"),
                "N02": ("本轮未涉及 R3 点名问题；边界逻辑未改。", f"{SELECTED_LOG}；四期样包 n02_boundary_effective_all_periods 通过", "待独立复验签认。"),
                "N03": ("R3-01 加强：" + R3_META["R3-01"]["fix"], R3_META["R3-01"]["evidence"], "真实两源下载/目标机外验未做。"),
                "N04": ("本轮未改替补策略（V02 保留）。", f"{SELECTED_LOG}（test_v22_retry_across_steps 通过）", "待独立复验签认。"),
                "N05": ("本轮未改图斑逻辑；四期样包复核通过。", "docs/e2e/round4_sample_pack_check.json（n05_feb_reviewed / n05_april_patches_independent_pending=true）", "旧样包 2 个缺日期图斑待人工核对。"),
            }
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                if code not in per_n:
                    continue
                vals = [VER_STR, per_n[code][0], per_n[code][1], per_n[code][2]]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(14 + j)}{ri}", v)

            def style_at(col_letter, tmpl_row=15):
                return cell_style(root, f"{col_letter}{tmpl_row}") or cell_style(root, f"A{tmpl_row}") or "3"

            new_rows = {
                16: ["四轮 R3-01 必要波段像元可读性校验",
                     "交接包 tests/test_r3_business.py 基线 3 failed/1 passed：test_r3_truncated_pixel_block 数据块截断仍 ok=True",
                     "1024 窗口分块读像元；首次下载/补齐重取/缓存首次登记均验证；仅 trust 且 pixel_verified 才写可信 checksum，损坏标 stale 阻断并重取",
                     "补齐 5 例全过；实测记录 all_ok=true（1200×1200 4 块；截尾 4096 报 RasterioIOError；损坏不写可信摘要；修复后重取 pixel_verified=true；正常缓存复用不重复下载）",
                     f"{FIXED_LOG}；{EXTRA_LOG}；docs/e2e/round4_r3_pixel_check.json"],
                17: ["四轮 R3-02 确认报告按不可变清单精确取件",
                     "基线 test_r3_missing_primary 移走 FVC.tif 后返回 200 且内容等于 FVC_class.tif",
                     "manifest files[].rel 精确匹配主指数/分类/预览并核对 manifest_digest 与实际 SHA-256；缺主文件 410 不替代、摘要失配 409、清单无此图层 410、不存在版本 404",
                     "正常两版、缺主文件、仅剩分类图、摘要失配、不存在版本均验证通过；报告 indices 增 original/class/preview 三类 download_urls",
                     f"{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}"],
                18: ["四轮 R3-03 复垦评价范围三模式",
                     "基线 test_r3_unmatched_zone 指定不存在分区 mapped=False 仍按全图计算 value=-14.0625",
                     "范围判定提前到 _load_rasters 之前：显式 zone/explicit_geometry/full_extent；不匹配 404、跨项目 409、缺范围/几何无效/零像元重叠 400；输出 scope/scope_mode/zone_mapping",
                     "test_r3_zone_scope 与 test_r3_zone_modes_extra 全过（不匹配、跨项目、带孔、空区、显式 full）；四期样包复垦 JSON mapped=true、scope_mode=zone",
                     f"{FIXED_LOG}；{EXTRA_LOG}；docs/e2e/round4_sample_pack_check.json"],
                19: ["四轮 R3-04 页面原生两版确认报告 FVC 下载",
                     "补齐页面原生“查看→报告成果下载”按钮（每指数 原始/分类/预览），未注入临时链接",
                     "真实浏览器（隔离展示副本 uishow_r4，8901 端口）点击原生按钮下载两版 FVC：v1 r_20261216_122524_b7a1 / run_20261216_122524_0774 → 1598B SHA-256 7abfb230ce29829bae20fcfbe02d6b5b31e01c6da71f232be26c0adb66d76466（均值 0.918）；v2 r_20261216_122800_ab2b / run_20261216_122759_2680 → 1575B SHA-256 161fea2cb11c79bd0f2982810793886147bcfe3e4467ca84a6da4382634123e6（均值 0.9792）",
                     "8 步全过 0 失败；两版摘要不同且各与本版清单一致；不存在版本探针 404；无异常请求与脚本错误",
                     f"docs/e2e/ui_real_page_round4_20261216.json；docs/e2e/round4_ui_evidence/；tools/verify_round4_ui.py"],
                20: ["四轮补测与完整回归",
                     "原新增四例（tests/test_r3_business.py，SHA-256 329fa4ff…67d3 与交接包一致）＋补测 tests/test_round4_extra.py 5 例",
                     f"新增四例 4 passed in 2.02s；补测+新增 9 passed in 3.12s；V01~V07+原五例+正向+样包+相关回归 95 passed in 33.28s",
                     "完整回归 919 passed / 6 skipped / 0 failed（178.53s）；6 skipped=GF 合成夹具 3 + 副本无 SAM 权重 2 + WorldCover 无端到端 TIF 1",
                     f"{BATCH_JSON}；{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}"],
                21: ["四轮四期样包重建与独立复算",
                     "docs/e2e/sample_pack_round4_20261216/（project P12c55b0e3f，分区 一号采坑 Zb3e58e0d90，顺序 2025-01→03→04→02）",
                     "306 文件全部可打开、0 失配；NDVI/FVC/BSI 四期独立复算均值与分区表、期望值一致（FVC 0.244792/0.489583/0.734375/0.917969）",
                     "18 项一致性断言全过；整批归档含确认版 PDF（113203B，SHA-256 98562700…7482）与 DOCX（3836B，SHA-256 9582954e…22d1cf）字节与导出一致；历史样包未覆盖",
                     "docs/e2e/round4_sample_pack_check.json；docs/e2e/sample_pack_round4_20261216/；tools/verify_round4_sample_pack.py"],
                22: ["四轮外部样例（目标机/在线条件）",
                     "在线检索：Sentinel CDSE 与 Landsat M2M 各 3 条（仅元数据检索，未实际下载）；WorldCover v200 N39E114 真实 /vsicurl 在线取样 2.69s、缓存复用 0.001s",
                     "SAM 本机样例：models/sam_vit_b_01ec64.pth（SHA-256 ec2df627…c912）合成场景 320×320 0.8m 检出 2 栋（800/576 m²，NDVI≈0.031）；tests/test_buildings_sam.py 本机 2 passed in 12.76s",
                     "以上为本机/在线样例，不等同目标部署机自检或两源真实下载闭环；目标机 SAM 自检、真实下载未做",
                     "docs/e2e/external_samples/（online_search.json、worldcover/manifest.json、sam/sample_extract.json、sam/pytest_buildings_sam.txt）；docs/e2e/round4_sam_test.txt"],
                23: ["四轮未实测/受阻项（不标通过）",
                     "两源真实下载与端到端闭环仅完成元数据检索；真实 data/ 迁移回退、桌面 Office/GIS 人工打开、实机调度与性能签认、管理签认未执行",
                     "目标机 SAM 依赖自检未做；旧样包 2 个缺日期图斑待人工核对；生产 data 无历史运行/报告/归档样本可核",
                     "以上均需管理员/目标环境/授权账号后补做；不得以模拟验证或样包结果替代实际外验，不宣称全功能签收",
                     "见 docs/复验整改与复测报告-20261216-四轮R3系列.md 第 10 节"],
            }
            for rnum, vals in new_rows.items():
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(1 + j)}{rnum}", v, style=style_at(idx_col(1 + j)))
            report["sheet2_filled"] = len(new_rows)

        elif name == "使用说明":
            set_cell(root, "A10", "四轮 R3 整改（2026-12-16）", style=cell_style(root, "B9") or "3")
            set_cell(root, "B10",
                     "原登记、独立复验意见与二轮/三轮整改记录全部保留未改。sheet1 追加 M~P 列（四轮交付版本/补正代码/实测证据/残留）；"
                     "sheet2 追加 N~Q 列（N01~N05 与 R3 关系）及第 16~23 行 R3-01~R3-04、补测与完整回归、四期样包复算、外部样例、未实测项；"
                     "sheet4~9 每行末尾追加 2 列（四轮 R3 整改补正/证据与残留），仅对点名或关联编号行填对应内容，其余行标注本轮未涉及并注明全量回归 919 passed / 6 skipped。",
                     style=cell_style(root, "B9") or "3")
            report["sheet3_filled"] = 1

        elif name in SHEETS:
            cfg = SHEETS[name]
            last = max(rows.get(1, {}).keys())  # 以底稿当前表头末列为准（三轮已追加占用了旧 last+1/+2）
            headers = ["四轮 R3 整改补正（2026-12-16，R3-01~R3-04）", "四轮 R3 证据与残留（未实测项不标通过）"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            matched = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                found = match_r3(rows[ri], cfg["rel"])
                if found:
                    matched += 1
                    c1 = ("四轮 R3 关联：" + "；".join(
                        f"{x}（{R3_META[x]['short']}）→ {R3_META[x]['fix']}" for x in found))[:1800]
                    c2 = (f"修复前基线 {BASE_LOG}；修复后 " + "、".join(R3_META[x]["case"] for x in found) +
                          f" 通过；{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}。"
                          "未实测外验（两源真实下载、真实 data 迁移回退、桌面人工打开、目标机 SAM、性能/管理签认）不标通过，仍待独立复验签认。")
                else:
                    c1 = "本轮未涉及 R3-01~R3-04 点名条款（沿用原填报、独立复验意见及二/三轮整改结论，未改该条实现）"
                    c2 = f"随四轮完整回归复跑：919 passed / 6 skipped / 0 failed（178.53s，隔离副本含交接包四例与补测五例）；逐项人工签认仍待验收人"
                set_cell(root, f"{idx_col(last + 1)}{ri}", c1)
                set_cell(root, f"{idx_col(last + 2)}{ri}", c2)
            report["matched_rows"][name] = matched

        else:
            continue

        update_dimension(root)
        patches[target] = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="utf-8")

    # 写入输出副本
    tmp = out + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, patches.get(item.filename, zin.read(item.filename)))
    os.replace(tmp, out)

    # 校验：既有单元格一字未改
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
