# -*- coding: utf-8 -*-
"""V2.2 独立复验台账第三轮（V01~V07）逐行回填。

原则：不修改任何既有单元格（原填报、独立复验意见、二轮整改列完整保留），只在各表末尾追加列/行：
- sheet1「V2.2 独立复验」：追加 G~L 列（三轮整改交付版本 / 修复代码定位 / 修复前日志 / 修复后验证 / 实测证据 / 残留）。
- sheet2「本轮核验」：追加 J~M 列（N01~N05 与 V01~V07 的补正映射），并在下方追加批次、页面两版下载核对、四期样包、生产只读排查记录行。
- sheet3「使用说明」：追加三轮整改回填说明行。
- sheet4~9 六张明细表：在末列之后追加 2 列（三轮整改补正 / 三轮整改证据与残留），按行内是否点名 V01~V07 或其关联编号回填。

    python tools/backfill_round3_ledger.py --src <原台账.xlsx> --out <回填副本.xlsx> --commit <代码提交>
"""
import argparse
import json
import os
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
ET.register_namespace("", NS)
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

CODE_COMMIT_DEFAULT = "PENDING"


def col_idx(col):
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def idx_col(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def read_sheets(path):
    z = zipfile.ZipFile(path)
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rmap = {r.get("Id"): r.get("Target") for r in rels}
    out = []
    for sh in wb.find(f"{{{NS}}}sheets"):
        rid = sh.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        t = rmap[rid].lstrip("/")
        if not t.startswith("xl/"):
            t = "xl/" + t
        out.append((sh.get("name"), t))
    return out


def get_rows(root):
    rows = {}
    for row in root.find(f"{{{NS}}}sheetData"):
        ri = int(row.get("r"))
        cells = {}
        for c in row.findall(f"{{{NS}}}c"):
            ci = col_idx(re.match(r"([A-Z]+)", c.get("r")).group(1))
            if c.get("t") == "inlineStr":
                is_el = c.find(f"{{{NS}}}is")
                val = "".join(x.text or "" for x in is_el.iter(f"{{{NS}}}t")) if is_el is not None else ""
            else:
                v = c.find(f"{{{NS}}}v")
                val = (v.text or "") if v is not None else ""
            cells[ci] = val
        rows[ri] = cells
    return rows


def cell_style(root, ref):
    for row in root.find(f"{{{NS}}}sheetData").findall(f"{{{NS}}}row"):
        for c in row.findall(f"{{{NS}}}c"):
            if c.get("r") == ref:
                return c.get("s") or "3"
    return None


def set_cell(root, ref, text, style=None):
    text = str(text if text is not None else "").replace("\r", "")
    if len(text) > 30000:
        text = text[:29990] + "…"
    row_num = int(re.match(r"[A-Z]+(\d+)", ref).group(1))
    sd = root.find(f"{{{NS}}}sheetData")
    row_el = None
    for row in sd.findall(f"{{{NS}}}row"):
        if int(row.get("r")) == row_num:
            row_el = row
            break
    if row_el is None:
        row_el = ET.SubElement(sd, f"{{{NS}}}row")
        row_el.set("r", str(row_num))
    cells = row_el.findall(f"{{{NS}}}c")
    target = next((c for c in cells if c.get("r") == ref), None)
    if target is None:
        if style is None:
            style = cells[-1].get("s") if cells else "3"
        target = ET.SubElement(row_el, f"{{{NS}}}c")
        target.set("r", ref)
        target.set("s", style or "3")
        allc = row_el.findall(f"{{{NS}}}c")
        allc.sort(key=lambda c: col_idx(re.match(r"([A-Z]+)", c.get("r")).group(1)))
        for c in allc:
            row_el.remove(c)
        for c in allc:
            row_el.append(c)
    target.set("t", "inlineStr")
    for child in list(target):
        target.remove(child)
    is_el = ET.SubElement(target, f"{{{NS}}}is")
    t_el = ET.SubElement(is_el, f"{{{NS}}}t")
    if text != text.strip() or "\n" in text or "  " in text:
        t_el.set(XML_SPACE, "preserve")
    t_el.text = text


def update_dimension(root):
    mr = mc = 0
    for row in root.find(f"{{{NS}}}sheetData").findall(f"{{{NS}}}row"):
        r = int(row.get("r"))
        for c in row.findall(f"{{{NS}}}c"):
            m = re.match(r"([A-Z]+)(\d+)", c.get("r"))
            if m:
                mr = max(mr, int(m.group(2)))
                mc = max(mc, col_idx(m.group(1)))
    dim = root.find(f"{{{NS}}}dimension")
    if dim is not None:
        dim.set("ref", f"A1:{idx_col(mc)}{mr}")


# V01~V07 元数据（与交接包 sheet1 原登记一一对应，不改原登记列）
V_META = {
    "V01": {
        "short": "同月重跑未确认草稿替代批准版（基期须取实际 confirmed 报告所属运行）",
        "fix": "backend/flow.py::_run_approved（读 report 步骤 outputs.report_id 查 flow_reports 状态为 confirmed，或取本 run 创建/归属的 confirmed 报告；保留 run.approved 与步骤输出判断）",
        "before": "chosen['run_id'] 选中第二次未确认运行（草稿替代批准版）",
        "after": "仅实际 confirmed 报告所属运行作为批准版基期，并记录基期运行号",
        "case": "test_v22_approved_run",
    },
    "V02": {
        "short": "一次替补跨步骤重复处理同一候选（资产处理顺序 A B B）",
        "fix": "backend/flow.py::_mark_candidates_consumed/_adapter_download/run_flow（已消耗替补从 select.alternatives 移除、回写 select.product 与 replaced/replace_count；全部失败同步 consumed=len(cands)-1）",
        "before": "资产处理顺序 seen==['A','B','B']，替换次数未同步",
        "after": "只处理 A B，保留替换次数与 replacement_policy{used_after,remaining,selected_product_id,candidates_tried}",
        "case": "test_v22_retry_across_steps",
    },
    "V03": {
        "short": "下载后仍缺必要波段（red）却判定资产步骤成功",
        "fix": "backend/flow.py::_check_scene_bands/_ensure_product_assets（下载完成后核对必要波段存在/非空/rasterio 可读；未齐全返回 ok=False 及 missing_bands/unreadable_bands，不置 trust=True；缓存快路径补 download_completed/verified_for_indices）",
        "before": "缺 red 仍 ok=True，放行进入计算",
        "after": "必要波段不齐全返回 ok=False 并列出缺失/不可读波段，补齐或失败后才放行",
        "case": "test_v22_missing_band_after_download",
    },
    "V04": {
        "short": "重算后确认报告链接返回其他批次/重算文件（下载未绑定版本）",
        "fix": "backend/flow.py::_adapter_report（报告 indices 行 run_id=ver_id=run.run_id，download_url=/api/download-result/{scene}/{index}?run_id={ver_id}）",
        "before": "确认报告链接返回重算后文件（如 /api/download-result/F07_BEFORE/FVC）",
        "after": "每份下载与对应确认版本一致（页面实测两版 SHA-256 不同且各与本版不可变目录及 manifest 条目一致）",
        "case": "test_v22_report_link",
    },
    "V05": {
        "short": "请求不存在的运行版本号仍返回 HTTP 200（静默回退到最新文件）",
        "fix": "backend/app.py::_result_key_dir（指定 run_id 仅在该 run 隔离目录 exact/variant 查找，找不到 raise HTTPException 404 且不回退；result_image/download_result/result_file 共用）",
        "before": "不存在 run_id 返回 HTTP 200",
        "after": "指定版本不存在返回 404（无 run_id 时保持原直接/最新语义）",
        "case": "test_v22_missing_version",
    },
    "V06": {
        "short": "复垦评价 JSON 项目号为空、地块未映射项目分区",
        "fix": "backend/flow.py::_adapter_stats（复垦 parcel 带 project/zone_id）；backend/app.py::api_v15_reclamation（解析 project_id/zone_id、列项目 active 分区生成 zone_mapping、geometry 缺省取分区 geojson 并回填 project/parcel/zone_mapping）；backend/mine_reclamation.py::compute_indicators（输出 project/zone_id）",
        "before": "复垦 JSON project 为空字符串",
        "after": "project=P0a67797e47、parcel_id=R-ROUND2-01、zone_id=Z214b5790bf、mapped=true（样包直接读导出 JSON 校验）",
        "case": "test_v22_project_id",
    },
    "V07": {
        "short": "整批归档缺少确认版报告 PDF",
        "fix": "backend/app.py::_augment_confirmed_report_items/api_reporting_archive（整批归档自动并入最新 confirmed 报告的 artifacts docx/pdf，按 abspath 去重；meta.archive_mode=full_batch/selective 并在返回中区分）",
        "before": "整批归档 zip 无 PDF 文件",
        "after": "整批 zip 含确认版 PDF/DOCX，且与导出交付件字节一致（SHA-256 相同）",
        "case": "test_v22_pdf_in_batch",
    },
}

V_TOKENS = {
    "V01": ["M05-06", "M09-02", "M09-05", "E2E-06", "E2E-09"],
    "V02": ["M03-04", "M09-04", "E2E-03", "E2E-04"],
    "V03": ["M03-01", "M03-03", "M03-06", "E2E-04"],
    "V04": ["RS-01", "RS-07", "M09-05", "M10-05", "E2E-10", "E2E-11"],
    "V05": ["RS-07", "M10-05", "E2E-11"],
    "V06": ["M08-01", "M08-02", "E2E-07", "E2E-11"],
    "V07": ["M10-04", "M10-05", "E2E-11"],
}

SHEETS = {
    "开发任务": {"id": 1, "last": 19, "rel": [1, 14, 19]},
    "整改复验": {"id": 1, "last": 20, "rel": [1, 15, 20]},
    "综合验收": {"id": 1, "last": 18, "rel": [1, 13, 18]},
    "模板验收": {"id": 1, "last": 18, "rel": [1, 13, 18]},
    "原需求复核": {"id": 1, "last": 19, "rel": [1, 14, 19]},
    "原验收复核": {"id": 1, "last": 17, "rel": [1, 12, 17]},
}


def match_v(row_cells, rel_cols):
    """只在编号列、关联问题/范围列、独立意见列中匹配，避免长正文误命中。"""
    text = " ".join(str(row_cells.get(c, "") or "") for c in rel_cols)
    found = []
    for v in sorted(V_META):
        hit = re.search(r"(?<![A-Za-z0-9])" + v + r"(?![0-9])", text)
        if not hit:
            for tok in V_TOKENS[v]:
                if re.search(r"(?<![A-Za-z0-9-])" + re.escape(tok) + r"(?![0-9-])", text):
                    hit = True
                    break
        if hit:
            found.append(v)
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commit", default=CODE_COMMIT_DEFAULT)
    ap.add_argument("--backup", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    VER = f"V2.2 三轮整改 2026-12-16（代码提交 {args.commit}，基线 79fe020 / 交接包台账 2026-12-16）"
    BASE_LOG = "docs/e2e/round3_pytest_baseline.txt（隔离副本 7 failed in 6.88s；交接包原始输出 7 failed in 4.90s）"
    FIXED_LOG = "docs/e2e/round3_pytest_fixed.txt（7 passed in 6.42s）"
    BATCH_EV = "docs/e2e/round3_pytest_batches.json（完整回归 910 passed / 6 skipped / 0 failed，201.18s，含新增七例）"
    SAMPLE = "docs/e2e/sample_pack_round3_20261216/00_manifest.json（308 文件全部可打开；18 项一致性断言全过）"
    UI = "docs/e2e/ui_real_page_round3_20261216.json（真实页面 10 步全过，0 失败）"
    AUDIT = "docs/e2e/round3_prod_audit.json"

    src = os.path.abspath(args.src)
    out = os.path.abspath(args.out)
    if args.backup:
        bk = os.path.abspath(args.backup)
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        shutil.copy2(src, bk)
        print("backup:", bk)

    sheet_files = read_sheets(src)
    patches = {}
    report = {"matched_rows": {}}

    for name, target in sheet_files:
        data = zipfile.ZipFile(src).read(target)
        root = ET.fromstring(data)
        rows = get_rows(root)

        if name == "V2.2 独立复验":
            headers = ["三轮整改交付版本（2026-12-16）", "修复代码定位", "修复前日志", "修复后验证", "实测证据", "残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(7 + j)}1", h)
            n = 0
            for ri in sorted(rows):
                if ri < 2:
                    continue
                code = str(rows[ri].get(1, "")).strip()
                if code not in V_META:
                    continue
                m = V_META[code]
                vals = [
                    VER,
                    m["fix"],
                    f"{m['before']}；{BASE_LOG}",
                    f"{m['after']}；tests/test_v22_extra.py::{m['case']} 通过；{FIXED_LOG}",
                    f"{FIXED_LOG}；{BATCH_EV}；{SAMPLE}；{UI}",
                    "已修复并交新增七例+原五例/正向/样包含回归证据；待独立复验签认，不替代生产核查或整体签收。",
                ]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(7 + j)}{ri}", v)
                n += 1
            report["sheet1_filled"] = n

        elif name == "本轮核验":
            headers = ["三轮整改交付版本（2026-12-16）", "三轮补正代码/模块（与 V 编号对应）", "三轮验收测试与证据", "残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(10 + j)}1", h)
            fix_map = {
                "N01": ("V01 补正：backend/flow.py::_run_approved 以 flow_reports confirmed 状态与 run 归属判定批准版基期，同月未确认草稿不再被选中；二轮 _previous_run_with_results 更早/可比筛选保留。",
                        "tests/test_v22_extra.py::test_v22_approved_run 通过；四期样包 n01_backfill_baseline_is_january / n01_all_baselines_strictly_earlier 通过；" + BATCH_EV),
                "N02": ("本轮未改边界逻辑（沿用二轮 backend/flow_config.py::resolve_boundary）；四期样包复核边界版本 1、生效日 2025-01-01、retrospective=false。",
                        "四期样包 n02_boundary_effective_all_periods / n02_imaging_dates_recorded 通过；" + BATCH_EV),
                "N03": ("V03 补正：backend/flow.py::_check_scene_bands/_ensure_product_assets 下载完成后复核必要波段齐全可读才 trust=True 放行；二轮摘要校验逻辑保留。",
                        "tests/test_v22_extra.py::test_v22_missing_band_after_download 通过；四期样包 n03_all_results_have_manifest 通过；" + BATCH_EV),
                "N04": ("V02 补正：backend/flow.py::_mark_candidates_consumed/_adapter_download 将已消耗替补从 select.alternatives 移除并回写 select.product/replaced/replace_count，跨步骤不再重复处理；二轮 _replacement_policy 预算逻辑保留。",
                        "tests/test_v22_extra.py::test_v22_retry_across_steps 通过（seen 仅 A B，保留替换次数）；" + BATCH_EV),
                "N05": ("本轮未改图斑逻辑（沿用二轮 backend/mine_patches.py 事件化与同证据继承）；四期样包复核 2 月图斑确认、4 月图斑独立 pending。",
                        "四期样包 n05_feb_reviewed / n05_april_patches_independent_pending 通过；" + BATCH_EV),
            }
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                if code not in fix_map:
                    continue
                fix, ev = fix_map[code]
                set_cell(root, f"J{ri}", VER)
                set_cell(root, f"K{ri}", fix)
                set_cell(root, f"L{ri}", ev)
                set_cell(root, f"M{ri}", "待独立复验签认；其他未逐项签认条款不视为已通过；不以样包替代生产核查或整体签收。")
            # 追加记录行（第 11~15 行，模板样式取第 10 行同列）
            def style_at(col_letter, tmpl_row=10):
                return cell_style(root, f"{col_letter}{tmpl_row}") or cell_style(root, f"A{tmpl_row}") or "3"

            new_rows = {
                11: ["三轮整改复现与修复",
                     "隔离副本基线（79fe020 归档 + 交接包 tests/test_v22_extra.py 原样）",
                     "7 failed in 6.88s（交接包原始输出 7 failed in 4.90s）：V01 选错基期运行、V02 seen=[A,B,B]、V03 缺 red 仍 ok、V04 报告链接返回重算文件、V05 不存在 run_id 返回 200、V06 复垦 project 为空、V07 整批 zip 无 PDF",
                     "修复后 tests/test_v22_extra.py 7 passed in 6.42s（无告警；用例文件 SHA-256 899685ed…ca208 与交接包一致，断言未改）",
                     f"{BASE_LOG}；{FIXED_LOG}；{BATCH_EV}"],
                12: ["测试批次",
                     "原批次（二轮独立核验 2026-12-16）/ 上轮整改 2026-12-15 / 二轮整改 2026-12-16 / 三轮整改 2026-12-16",
                     "806 例：803 passed / 2 failed / 1 skipped；889 passed / 3 skipped / 0 failed；906 passed / 3 skipped / 0 failed；910 passed / 6 skipped / 0 failed（201.18s）",
                     "三轮原五例+正向+样包+相关回归 53 passed in 33.11s；6 skipped=GF 合成夹具 3 + 副本无 SAM 权重 2 + WorldCover 无端到端 TIF 1",
                     "docs/e2e/round3_pytest_full.txt；round3_pytest_selected.txt；round3_pytest_batches.json"],
                13: ["真实页面两版下载核对",
                     "v1 报告 r_20261216_113356_d001 / 运行 run_20261216_113354_beb6（二轮样包验收员）",
                     "/api/download-result/SAMPLE_P4/FVC?run_id=run_20261216_113354_beb6 → 1598 bytes，SHA-256 7abfb230ce29829bae20fcfbe02d6b5b31e01c6da71f232be26c0adb66d76466；浏览器下载与页面 fetch 均与本版不可变目录及 manifest 条目一致；FVC 均值 0.918",
                     "v2 报告 r_20261216_113459_820c / 运行 run_20261216_113458_2615（页面验收员B）→ 1575 bytes，SHA-256 161fea2cb11c79bd0f2982810793886147bcfe3e4467ca84a6da4382634123e6；与 v1 摘要不同，为本批次独立成果；FVC 均值 0.9792；不存在版本号探针返回 404",
                     f"{UI}；docs/e2e/round3_ui_batches.json；docs/e2e/ui_shots_round3_20261216/01_flow_report_list.png"],
                14: ["四期样包重建（含 V06/V07 断言）",
                     "docs/e2e/sample_pack_round3_20261216/（project P0a67797e47，分区 一号采坑 Z214b5790bf，顺序 2025-01→03→04→02）",
                     "308 文件全部可打开（open_failed=0）；18 项一致性断言全过（原 15 项保留+新增 PDF/DOCX 字节一致、复垦 JSON 一致性、archive_mode=full_batch）",
                     "整批归档 15 项含确认版 PDF（SHA-256 e9707dfa…73d3）与 DOCX（f61c0351…8983），字节与导出交付件一致；复垦 JSON project=P0a67797e47 / parcel_id=R-ROUND2-01 / zone Z214b5790bf；二轮旧样包原件保留未动",
                     f"{SAMPLE}；docs/e2e/round3_pack_build.txt"],
                15: ["生产只读排查",
                     "生产 data/：flow_runs.json、report_versions.json 均不存在；scenes 8 个场景波段可读（V03 无问题）；history 18 条 out_dir 无缺失；无复垦/整批/归档 zip 原件",
                     "findings=0（未发现可核的 V01~V07 生产命中）；未清空历史、未批量重算、未改动任何生产文件",
                     "pending_verification=3：①生产 data 无 flow_runs.json，V01/V02 无运行历史可核 ②无 report_versions.json，V04/V05 无确认报告可核 ③无整批/归档 zip，V07 仅能核对样包；样包结果不得替代生产核查",
                     f"{AUDIT}；生产历史仅只读排查"],
            }
            for rnum, vals in new_rows.items():
                for j, v in enumerate(vals):
                    ref = f"{idx_col(1 + j)}{rnum}"
                    set_cell(root, ref, v, style=style_at(idx_col(1 + j)))
            report["sheet2_filled"] = 5

        elif name == "使用说明":
            for j, v in enumerate([
                "三轮整改（V01~V07，2026-12-16）",
                "原登记与独立复验意见全部保留未改。sheet1 追加 G~L 列（交付版本/修复代码定位/修复前日志/修复后验证/实测证据/残留）；"
                "sheet2 追加 J~M 列（N01~N05 与 V01~V07 补正映射）及批次、页面两版下载核对、四期样包、生产只读排查记录行；"
                "sheet4~9 每行末尾追加 2 列（三轮整改补正/证据与残留），仅对行内点名 V 编号或其关联编号的行填对应修复，其余行标注本轮未涉及并注明全量回归结果。",
            ]):
                set_cell(root, f"{idx_col(1 + j)}9", v, style=cell_style(root, f"B8") or "3")
            report["sheet3_filled"] = 1

        elif name in SHEETS:
            cfg = SHEETS[name]
            last = cfg["last"]
            headers = ["三轮整改补正（2026-12-16，V01~V07）", "三轮整改证据与残留（未实测项不标通过）"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            matched = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                vs = match_v(rows[ri], cfg["rel"])
                if vs:
                    matched += 1
                    parts = []
                    for v in vs:
                        m = V_META[v]
                        parts.append(f"{v}：{m['short']}→已修复（{m['fix'].split('（')[0]}）")
                    c1 = "三轮点名/关联：" + "；".join(parts)[:1800]
                    cases = "、".join(f"tests/test_v22_extra.py::{V_META[v]['case']}" for v in vs)
                    c2 = (f"修复前：{BASE_LOG}；修复后：{cases} 通过；{FIXED_LOG}；{BATCH_EV}；"
                          "仍待独立复验签认，其他未逐项签认条款不视为已通过")
                else:
                    c1 = "本轮未涉及 V01~V07 点名条款（沿用原填报、独立复验意见与二轮整改结论，未改该条实现）"
                    c2 = "随三轮完整回归复跑：910 passed / 6 skipped / 0 failed（201.18s，隔离副本含新增七例）；逐项人工签认仍待验收人"
                set_cell(root, f"{idx_col(last + 1)}{ri}", c1)
                set_cell(root, f"{idx_col(last + 2)}{ri}", c2)
            report["matched_rows"][name] = matched

        else:
            continue

        update_dimension(root)
        patches[target] = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + \
            ET.tostring(root, encoding="utf-8")

    if args.dry_run:
        print(json.dumps({"dry_run": True, **report}, ensure_ascii=False))
        return

    tmp = out + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, patches.get(item.filename, zin.read(item.filename)))
    os.replace(tmp, out)
    print(json.dumps({"out": out, "commit": args.commit, **report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
