# -*- coding: utf-8 -*-
"""二轮核验台账逐行回填（保留原填报与独立意见，仅追加交付方整改列）。

- 六张明细表共 220 行：在末列之后追加 4 列
  「二轮整改交付版本」「二轮整改代码/模块」「二轮整改实测证据」「残留问题与未实测项」。
- 首页「本轮核验」追加 N01~N05 整改交付列与批次/筛查记录行。
- 不修改任何既有单元格（原始填报、独立意见完整保留）。

    python tools/backfill_round2_ledger.py --src <原台账.xlsx> --out <回填副本.xlsx> --commit 5af4637
"""
import argparse
import json
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
ET.register_namespace("", NS)
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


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


def set_cell(root, ref, text):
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
        style = cells[0].get("s") if cells else "3"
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


# 各表列位置（1 基）
SHEETS = {
    "开发任务": {"id": 1, "status": 6, "files": 7, "evidence": 9, "last": 14},
    "整改复验": {"id": 1, "status": 7, "files": 8, "evidence": 10, "last": 15},
    "综合验收": {"id": 1, "status": 5, "files": 6, "evidence": 8, "last": 13},
    "模板验收": {"id": 1, "status": 5, "files": 6, "evidence": 8, "last": 13},
    "原需求复核": {"id": 1, "status": 6, "files": 7, "evidence": 9, "last": 14},
    "原验收复核": {"id": 1, "status": 4, "files": 5, "evidence": 7, "last": 12},
}

EXTERNAL_HINT = {
    "M02-01": "两源真实在线检索/下载需授权账号与外网，未实测",
    "FR-DL-04": "真实在线下载需授权账号与外网，未实测",
    "FR-SCHED-01": "在线下载链路需授权环境，未实测",
    "M03-02": "真实数据流量外验受阻，未实测",
    "M10-03": "桌面 GIS 人工打开未执行（仅自动化打开校验）",
    "M10-04": "桌面 Office 人工打开未执行（仅自动化 OOXML 校验）",
    "FR-BLD-07": "建筑物权重下载需目标机联网确认",
    "FR-INSAR-03": "真实 LT-1 全链路外验受阻",
    "FR-INSAR-04": "真实双景图件人工核对待外验",
    "DR-RET-03": "制度执行项需管理员确认",
    "E2E-01": "真实 data 迁移/回退演练待用户确认后执行",
    "E2E-02": "两源真实在线闭环外验受阻",
    "RS-02": "全新干净环境安装记录待外部环境",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commit", default="5af4637")
    args = ap.parse_args()
    VER = f"V2.2 二轮整改 2026-12-16（代码提交 {args.commit}，基线 5223953 / 台账 f44320b）"
    BATCH_EV = "docs/e2e/round2_pytest_batches.json（新批次 906 passed / 3 skipped / 0 failed，新增 17 用例）"
    SAMPLE = "docs/e2e/sample_pack_round2_20261216/00_manifest.json"
    UI = "docs/e2e/ui_real_page_round2_20261216.json（真实页面 32 步）"
    AUDIT = "docs/e2e/round2_affected_audit.json"
    DIAG = "docs/e2e/round2_queue_sam_diagnosis.json"

    src = os.path.abspath(args.src)
    out = os.path.abspath(args.out)
    sheet_files = read_sheets(src)
    patches = {}
    report = {}

    # 先读首页 N01~N05 关联范围
    n_map = {}
    for name, target in sheet_files:
        data = zipfile.ZipFile(src).read(target)
        root = ET.fromstring(data)
        rows = get_rows(root)
        if name == "本轮核验":
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                scope = str(rows.get(ri, {}).get(5, ""))
                if code.startswith("N0"):
                    for rid in re.split(r"[、,，\s]+", scope):
                        rid = rid.strip()
                        if rid:
                            n_map.setdefault(rid, []).append(code)

    def evidence_for(rid, n_codes, last_text, status):
        ev = [BATCH_EV]
        if any(c in n_codes for c in ("N01", "N02", "N03", "N04", "N05")):
            ev.append(f"{SAMPLE}（15 项一致性断言全通过：基准/边界/成像日/摘要/图斑复核/报告/归档）")
            ev.append(f"{UI}（图斑提取与复核、复垦、制图、报告确认、GIS、归档列表）")
            if "N01" in n_codes:
                ev.append("tests/test_acceptance_20261216.py::test_n01_backfill_uses_earlier_period、"
                          "tests/test_acceptance_positive_20261216.py::test_n01_out_of_order_cross_year_and_rerun 等")
            if "N02" in n_codes:
                ev.append("tests/test_acceptance_20261216.py::test_n02_future_boundary_blocked、"
                          "tests/test_acceptance_positive_20261216.py::test_n02_* 共 3 项")
            if "N03" in n_codes:
                ev.append("tests/test_acceptance_20261216.py::test_n03_stale_checksum_not_trusted、"
                          "tests/test_acceptance_positive_20261216.py::test_n03_cache_variants_and_normal_reuse")
            if "N04" in n_codes:
                ev.append("tests/test_acceptance_20261216.py::test_n04_replace_disabled_never_uses_second、"
                          "tests/test_acceptance_positive_20261216.py::test_n04_replacement_budget_shared_and_limited")
            if "N05" in n_codes:
                ev.append("tests/test_acceptance_20261216.py::test_n05_event_date_and_no_cross_period_inherit、"
                          "tests/test_acceptance_positive_20261216.py::test_n05_same_evidence_keeps_review_new_period_pending")
        if rid in ("M04-05", "E2E-12") or "队列" in last_text:
            ev.append(f"{DIAG}（队列异常静默吞掉根因+修复）；tests/test_batch_v14.py 连续 3 次 10/10 通过")
        if "SAM" in last_text or rid == "RS-10":
            ev.append(f"{DIAG}（SAM 依赖/权重诊断）；tests/test_buildings_sam.py 本机 2/2 通过")
        if "样包" in last_text or "确认版" in last_text or "分包索引" in last_text:
            ev.append("tests/test_acceptance_positive_20261216.py；四期样包 306 文件全部可打开（open_check.failed=0）")
        return "；".join(ev)

    def code_for(rid, n_codes, last_text, files_old):
        mods = []
        if any(c in n_codes for c in ("N01", "N03", "N04", "N05")):
            mods.append("backend/flow.py（基期选择/摘要校验/替补预算/图斑基准与成像日）")
        if "N02" in n_codes:
            mods.append("backend/flow_config.py（resolve_boundary 阻断未来边界+回溯标注）")
        if "N05" in n_codes:
            mods.append("backend/mine_patches.py（事件编号/出现日期/tracking_id/同证据继承）")
        if rid in ("M04-05", "E2E-12") or "队列" in last_text:
            mods.append("backend/batch.py（工作线程异常记录并标 failed）")
        if "SAM" in last_text or rid == "RS-10":
            mods.append("无代码修改（torch/samgeo/cv2/权重环境诊断）")
        if "样包" in last_text or "确认版" in last_text or "分包索引" in last_text:
            mods.append("backend/app.py（报告第3节补正/归档收集）；frontend/v2.js（图斑日期列/四态/确认面积）")
        if "N05" in n_codes:
            mods.append("frontend/v2.js（图斑出现日期、待复核/已确认文案、确认面积对象）；backend/app.py（图斑接口期次标签/CRS 序列化）")
        old = str(files_old or "").strip()[:260]
        if mods:
            return "；".join(mods) + (f"；原实现：{old}" if old else "")
        return f"沿用上轮实现（commit 5223953），本轮未改该条模块" + (f"：{old}" if old else "")

    def residue_for(rid, n_codes, last_text, status):
        parts = []
        st = str(status or "")
        if rid in EXTERNAL_HINT or any(k in st for k in ("受阻", "外验", "待外", "人工打开", "人工核对", "联网", "管理员", "待用户")):
            hint = EXTERNAL_HINT.get(rid, st[:80])
            parts.append(f"残留/受阻：{hint}；未实测，不得标为已通过")
        if "SAM" in last_text or rid == "RS-10":
            parts.append("SAM：本机 2/2 通过属环境差异；目标部署机仍需自检 VC++ 2015-2022 运行库、torch/CUDA 匹配、"
                         "samgeo 与权重路径，目标机未实测前不标全部通过")
        if rid in ("M04-05", "E2E-12") or "队列" in last_text:
            parts.append("队列：本机连续 3 次与组合回归通过；目标机长稳/真实调度唤醒仍待外验")
        if n_codes:
            parts.append("本轮整改：" + "、".join(n_codes) + " 已修复并交核心断言+正向测试+四期乱序样包+真实页面证据，"
                         "待独立复验签认（不代替全功能签收）")
        if "部分通过" in st and not parts:
            parts.append(f"保留原部分通过状态（{st[:80]}），未新增实测签认")
        if not parts:
            parts.append("未发现新增残留；随本轮全量回归复跑通过（906 passed/3 skipped），逐项人工签认仍待验收人")
        return "；".join(parts)

    for name, target in sheet_files:
        data = zipfile.ZipFile(src).read(target)
        root = ET.fromstring(data)
        rows = get_rows(root)
        if name == "本轮核验":
            headers = ["二轮整改交付版本", "修复代码/提交", "验收测试与证据", "残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(6 + j)}1", h)
            fix_map = {
                "N01": ("backend/flow.py::_previous_run_with_results/_period_end/_run_comparable/_baseline_provenance；"
                        "仅取更早、周期与参数可比、带成果的期次并按观测结束日取最近；无更早则删测并记录 provenance。",
                        "tests/test_acceptance_20261216.py::test_n01_backfill_uses_earlier_period；"
                        "tests/test_acceptance_positive_20261216.py 3 项 N01 正向用例；"
                        f"{SAMPLE}（execution_order 01→03→04→02，02 基期=2025-01；15 项断言全通过）；{UI}",
                        "四期乱序样包与页面复验通过；待独立复验确认；其他未逐条签认项不视为已通过。"),
                "N02": ("backend/flow_config.py::resolve_boundary(allow_future=False 默认阻断未来边界；回溯需显式选择并写 clip.calculation_note/config.boundary_notice)。",
                        "tests/test_acceptance_20261216.py::test_n02_future_boundary_blocked；"
                        "tests/test_acceptance_positive_20261216.py 3 项 N02 正向用例；"
                        f"{SAMPLE}（n02_boundary_effective_all_periods / n02_imaging_dates_recorded）；{UI}",
                        "有效边界按期生效、未来边界阻断并提示补录或明确回溯；待独立复验确认。"),
                "N03": ("backend/flow.py::_sync_scene_assets(读取旧 checksum，与当前文件 MD5 不一致时保留可信旧摘要并标 stale/observed_checksum；"
                        "下载后 trust=True 才更新)；_adapter_process 记录 scene_date。",
                        "tests/test_acceptance_20261216.py::test_n03_stale_checksum_not_trusted；"
                        "tests/test_acceptance_positive_20261216.py 2 项 N03 正向用例；"
                        f"{SAMPLE}（n03_all_results_have_manifest）；{UI}（GIS 包含 TIF/GPKG/清单）",
                        "摘要异常先核对不覆盖可信摘要并触发重取；待独立复验确认。"),
                "N04": ("backend/flow.py::_replacement_policy/_adapter_download/_try_replace（candidate_replace=False 仅尝试主景；"
                        "开启时按 max_replace 扣减已用替补预算，主景+替补共享预算）。",
                        "tests/test_acceptance_20261216.py::test_n04_replace_disabled_never_uses_second；"
                        "tests/test_acceptance_positive_20261216.py::test_n04_replacement_budget_shared_and_limited；"
                        "tests/test_review_f03_* / test_f01 等回归随 906 passed 复跑",
                        "P1 级问题已整改并有自动化故障注入；待独立复验确认。"),
                "N05": ("backend/mine_patches.py::detect_changes（事件编号=项目+规则+分区+两期+规则版本+质心；date=after_period；"
                        "tracking_id 稳定；merge_stored_reviews 仅同证据继承）；backend/flow.py::_adapter_patches 传两期期次；"
                        "backend/app.py 图斑接口期次标签；frontend/v2.js 显示出现日期与四态、修复确认面积对象显示。",
                        "tests/test_acceptance_20261216.py::test_n05_event_date_and_no_cross_period_inherit；"
                        "tests/test_acceptance_positive_20261216.py::test_n05_same_evidence_keeps_review_new_period_pending；"
                        f"{SAMPLE}（n05_feb_reviewed / n05_april_patches_independent_pending：2月确认 24294.10 m²，4月 1 个图斑待复核且有日期）；"
                        f"{UI}（页面 4月图斑出现日期 2025-04、待复核→确认面积 18220.578 m²）",
                        "同证据跨期保留、新期独立复核已实测；旧样包 2 个缺日期图斑列入待核验（未清空历史、未批量重算）。"),
            }
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                if code in fix_map:
                    fix, ev, res = fix_map[code]
                    set_cell(root, f"F{ri}", VER)
                    set_cell(root, f"G{ri}", fix)
                    set_cell(root, f"H{ri}", ev)
                    set_cell(root, f"I{ri}", res)
            # 批次与受筛查记录（保留原第7行范围说明）
            set_cell(root, "A9", "批次对照")
            set_cell(root, "B9", "原批次（二轮独立核验 2026-12-16）")
            set_cell(root, "C9", "806 例：803 通过 / 2 失败（队列 15s 超时、SAM 动态库）/ 1 跳过（WorldCover 缺 TIF）")
            set_cell(root, "D9", "上轮整改批次 2026-12-15：889 passed / 3 skipped / 0 failed")
            set_cell(root, "E9", "本轮新批次 2026-12-16：906 passed / 3 skipped / 0 failed（新增 17 用例）；证据 docs/e2e/round2_pytest_batches.json")
            set_cell(root, "A10", "受影响运行筛查")
            set_cell(root, "B10", "run_count=7（旧三期样包 3 + 新四期样包 4；生产 data 无历史运行）")
            set_cell(root, "C10", "findings=0（基期晚于目标期/未来边界/摘要异常均无）")
            set_cell(root, "D10", "pending_verification=2（旧样包 2 个图斑缺日期/无 tracking_id，待人工核对归属）")
            set_cell(root, "E10", f"{AUDIT}；历史原件与人工轨迹未清空、未批量重算")
            report[name] = 5
        elif name in SHEETS:
            cfg = SHEETS[name]
            last = cfg["last"]
            headers = ["二轮整改交付版本（2026-12-16）", "二轮整改代码/模块", "二轮整改实测证据", "残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            filled = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                status = str(rows[ri].get(cfg["status"], "") or "")
                files_old = str(rows[ri].get(cfg["files"], "") or "")
                last_text = str(rows[ri].get(last, "") or "")
                n_codes = n_map.get(rid, [])
                vals = [
                    VER,
                    code_for(rid, n_codes, last_text, files_old),
                    evidence_for(rid, n_codes, last_text, status),
                    residue_for(rid, n_codes, last_text, status),
                ]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(last + 1 + j)}{ri}", v)
                filled += 1
            report[name] = filled
        else:
            continue
        patches[target] = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + \
            ET.tostring(root, encoding="utf-8")

    tmp = out + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, patches.get(item.filename, zin.read(item.filename)))
    os.replace(tmp, out)
    print(json.dumps({"out": out, "filled": report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
