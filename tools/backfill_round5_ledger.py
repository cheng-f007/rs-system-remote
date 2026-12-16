# -*- coding: utf-8 -*-
"""V2.2 独立复验台账第五轮（R4-02 复垦评价范围整改）追加回填。

原则：以四轮已回填台账为底稿，不修改任何既有单元格（原登记、独立复验意见、
二轮/三轮/四轮整改列全部保留），仅在每表末尾追加列/行：
- sheet1「V2.2 独立复验」：追加 Q~T 列（五轮 R4-02 交付版本 / 补正代码模块 / 实测证据 / 残留）。
- sheet2「本轮核验」：追加 R~U 列，并在第 24~29 行追加 R4-02 两项缺陷、补测与回归、
  四期样包复算、掩膜与页面记录、历史只读筛查与外验条件。
- sheet3「使用说明」：追加第 11 行五轮回填说明。
- sheet4~9 六张明细表：末列后追加 2 列（五轮 R4-02 整改补正 / 证据与残留），
  按行内点名或关联编号（V06、M08-01、M08-02、E2E-07、E2E-11）回填；其余行标注本轮未涉及。

    python tools/backfill_round5_ledger.py --src <四轮已回填台账.xlsx> --out <五轮回填副本.xlsx> --commit ad213fb --backup <备份路径>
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

VER = "V2.2 五轮 R4-02 整改 2026-12-16（代码提交 {commit}）"

HANDOFF_LOG = "docs/e2e/round5_pytest_handoff_3failed.txt（交接包 3 failed in 1.17s）"
BASE_LOG = "docs/e2e/round5_pytest_baseline.txt（隔离副本复现 3 failed in 2.01s）"
FIXED_LOG = "docs/e2e/round5_pytest_fixed.txt（3 passed in 1.92s）"
EXTRA_LOG = "docs/e2e/round5_pytest_extra.txt（7 passed in 4.28s）"
SELECTED_LOG = "docs/e2e/round5_pytest_selected.txt（95 passed, 2 warnings in 32.21s）"
FULL_LOG = "docs/e2e/round5_pytest_full.txt（926 passed, 6 skipped, 49 warnings in 187.55s）"
BATCH_JSON = "docs/e2e/round5_pytest_batches.json"
SCOPE_JSON = ("docs/e2e/round5_scope_check.json（all_ok=true：EPSG:32650 左半分区/显式几何=128 像元、"
              "FVC 增量 0、带孔 124、对照区相对恢复≈0、缺参 400、空区 400）")
MASK_PNG = "docs/e2e/round5_scope_mask_geometry.png / round5_scope_mask_zone.png / round5_scope_mask_hole.png"
UI_JSON = ("docs/e2e/ui_real_page_round5_20261216.json（ok=True steps=6 fail=0；缺项目/缺分区页面阻断 0 请求；"
           "正常分区 mask_pixels=256 FVC 增量 68.75；明确全区 full_extent/explicit；round5_ui_evidence/01~04）")
PACK_JSON = ("docs/e2e/round5_sample_pack_check.json（306 文件 0 失配；四期均值一致；复垦范围独立复算 "
             "mask 256=256、mask_area_m2=97176.4141、FVC 增量 67.3177、compat_source=legacy_inferred）")
AUDIT_JSON = ("docs/e2e/round5_scope_audit.json（生产 data 无复垦历史；4 个历史样包只读列出未重算；"
              "独立栅格化像元数=报告分母，均 EPSG:4326 口径一致）")

R4 = {
    "A": {
        "short": "R4-02-A 复垦评价坐标系不一致",
        "fix": ("backend/app.py::_project_geom_to_grid/_crs_text/_same_crs/_geom_declared_crs 与 api_v15_reclamation："
                "分区几何/显式 GeoJSON/对照区几何统一投影到主影像 CRS 后再做有效性→投影→一致性比较→栅格化预检→"
                "mine_reclamation 掩膜与指标→对照区掩膜→导出；对照区影像跨 CRS 用 rasterio.warp.reproject 到主影像网格；"
                "几何缺 CRS/无法识别/地理坐标越界/对照区空区 400 并给出可操作提示；"
                "输出 scope/zone_mapping/control_scope 增 geometry_crs、raster_crs、reprojected、mask_pixels、mask_area_m2；"
                "响应头 X-RS-Scope-Crs/X-RS-Scope-Mask-Pixels 与日志 reclamation scope 记录；"
                "backend/flow.py::_adapter_stats 复垦段落同步投影分区几何并写入 scope；"
                "frontend/index.html + frontend/v2.js 增评价范围/对照区坐标系控件（geometry_crs/control geometry_crs）"),
        "evidence": (f"{SCOPE_JSON}；{MASK_PNG}；tests/test_r4_scope.py::test_r4_utm_zone[geometry|zone] 与 "
                     "tests/test_round5_extra.py::test_r5_utm_zone_and_hole/test_r5_utm_control_area/test_r5_crs_insufficient；"
                     f"{PACK_JSON}"),
    },
    "B": {
        "short": "R4-02-B 指定分区缺参回退全图",
        "fix": ("backend/app.py::api_v15_reclamation：scope=zone 强制校验 project_id 与 zone_id（缺失 400 不输出 indicators，"
                "分区不存在 404，跨项目 409）；scope 非法值 400；scope=geometry 缺 geometry 400；scope=full 或 full_extent=true "
                "才全图；旧版无 scope 请求仅在明确推断出分区/几何时按对应模式计算，纯旧用法标记 compat_source="
                "legacy_unscoped/legacy_inferred、legacy_inferred/legacy_unscoped、requested_scope；响应头 X-RS-Scope-Mode/"
                "X-RS-Scope-Source 与日志 reclamation scope: mode/source/requested 可区分追踪；"
                "frontend/v2.js::reclamationBody：zone 模式缺项目/分区直接抛错不发请求，始终显式传 scope/project_id/zone_id；"
                "index.html 明确全区选项仅走 scope=full"),
        "evidence": ("tests/test_r4_scope.py::test_r4_missing_scope；tests/test_round5_extra.py::"
                     "test_r5_scope_explicit_trace_and_legacy；" + UI_JSON + "；tools/verify_round5_scope.py"),
    },
}

R4_TOKENS = {
    "R4-02": ["V06", "M08-01", "M08-02", "E2E-07", "E2E-11"],
}


def match_r4(row_cells, rel_cols):
    text = " ".join(str(row_cells.get(c, "") or "") for c in rel_cols)
    found = []
    for rid in sorted(R4_TOKENS):
        hit = re.search(r"(?<![A-Za-z0-9])" + re.escape(rid) + r"(?![0-9-])", text)
        if not hit:
            for tok in R4_TOKENS[rid]:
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
            headers = ["五轮 R4-02 整改交付版本（2026-12-16）", "五轮补正代码/模块", "五轮实测证据", "五轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(17 + j)}1", h)
            per_v = {
                "V01": ("本轮未涉及 V01 基期判定；原修复（flow._run_approved）保留，随完整回归复测通过。",
                        f"{SELECTED_LOG}", "待独立复验签认。"),
                "V02": ("本轮未涉及 V02 重试/替补；原修复保留，随完整回归复测通过。",
                        f"{SELECTED_LOG}", "待独立复验签认。"),
                "V03": ("本轮未涉及 V03 波段像元可读性；flow 仅在复垦 JSON 段落增加分区投影，不改像素校验；完整回归通过。",
                        f"{FIXED_LOG}；{SELECTED_LOG}", "真实两源下载与目标机外验未做，不以合成夹具替代。"),
                "V04": ("本轮仅在页面复垦表单增加范围/坐标系控件与强制显式参数，未改报告两版下载逻辑；完整回归通过。",
                        UI_JSON, "真实页面复垦操作已测；两源真实在线下载未实测。"),
                "V05": ("本轮未涉及 V05 结果版本下载；完整回归通过。",
                        f"{SELECTED_LOG}", "待独立复验签认。"),
                "V06": ("R4-02 专项整改（A/B）：" + R4["A"]["fix"] + "；" + R4["B"]["fix"],
                        R4["A"]["evidence"] + "；" + R4["B"]["evidence"] + f"；{BASE_LOG}→{FIXED_LOG}→{EXTRA_LOG}",
                        "本机修复与补测全过；独立复验确认（R5-01）尚未签认；两源真实下载、目标机外验未做。"),
                "V07": ("本轮未涉及 V07 整批归档并入确认版报告；四期样包重建后归档/PDF/DOCX/复垦 JSON 字节一致已复核。",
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
                    set_cell(root, f"{idx_col(17 + j)}{ri}", v)
                n += 1
            report["sheet1_filled"] = n

        elif name == "本轮核验":
            headers = ["五轮 R4-02 整改交付版本（2026-12-16）", "五轮补正代码/模块（与 R4-02 对应）",
                       "五轮验收测试与证据", "五轮残留问题与未实测项"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(18 + j)}1", h)
            per_n = {
                "N01": ("本轮未涉及 N01 基期判定；完整回归通过。",
                        f"{SELECTED_LOG}（test_v22_extra.py::test_v22_approved_run 通过）", "待独立复验签认。"),
                "N02": ("本轮未涉及 N02 边界生效；四期样包重建通过。",
                        PACK_JSON, "待独立复验签认。"),
                "N03": ("本轮 flow 仅在复垦 JSON 段落投影分区几何，不改波段可读性校验逻辑。",
                        f"{FULL_LOG}", "真实两源下载/目标机外验未做。"),
                "N04": ("本轮未改替补/重试策略；完整回归通过。",
                        f"{SELECTED_LOG}（test_v22_retry_across_steps 通过）", "待独立复验签认。"),
                "N05": ("本轮未改图斑逻辑；四期样包重建与复算通过。",
                        PACK_JSON, "旧样包 2 个缺日期图斑待人工核对。"),
            }
            for ri in range(2, 7):
                code = str(rows.get(ri, {}).get(1, "")).strip()
                if code not in per_n:
                    continue
                vals = [VER_STR, per_n[code][0], per_n[code][1], per_n[code][2]]
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(18 + j)}{ri}", v)

            def style_at(col_letter, tmpl_row=15):
                return cell_style(root, f"{col_letter}{tmpl_row}") or cell_style(root, f"A{tmpl_row}") or "3"

            new_rows = {
                24: ["五轮 R4-02-A 复垦评价坐标系统一投影",
                     "交接包 test_r4_utm_zone[geometry|zone]：EPSG:32650 16×16 影像 + WGS84 左半分区/显式几何 → 400 无重叠像元（预期 128 像元、FVC 增量 0）",
                     R4["A"]["fix"],
                     "EPSG:32650 左半分区/显式几何/WGS84/投影坐标声明/带孔 128→124 像元、FVC 增量 0；对照区两种坐标系相对恢复水平≈0、control_mean=current_mean；空区 400；无 CRS/裸投影坐标/无法识别 CRS 400 带提示；独立复算与接口一致（polygon/intersection 面积 12800m²、掩膜 128 px）",
                     f"{SCOPE_JSON}；{MASK_PNG}；{FIXED_LOG}；{EXTRA_LOG}"],
                25: ["五轮 R4-02-B 分区缺参阻断与旧版可区分追踪",
                     "交接包 test_r4_missing_scope：scope=zone+parcel_id 省略项目/分区/几何 → 200、full_extent_legacy、FVC 增量 −14.0625",
                     R4["B"]["fix"],
                     "接口：scope=zone 缺项目/缺分区 400 无 indicators、不存在分区 404；scope=geometry 缺几何 400；非法 scope 400；显式 zone/full/geometry 响应头 source=explicit；旧版无 scope 请求头 source=legacy_unscoped/legacy_inferred 且结果正确；页面：缺项目/缺分区在页面即报错且 0 评价请求，正常分区 mask_pixels=256 增量 68.75，明确全区 full_extent/explicit",
                     f"{UI_JSON}；{FIXED_LOG}；{EXTRA_LOG}；docs/e2e/round5_ui_evidence/"],
                26: ["五轮新增三例、补测与完整回归",
                     "tests/test_r4_scope.py（SHA-256 24331186…e29b 与交接包一致，未改断言）；新增 tests/test_round5_extra.py 4 函数（带孔/空区/对照区/坐标不足/缺参与旧版追踪）",
                     f"基线复现 3 failed in 2.01s；修复后 3 passed in 1.92s；补测+新增 7 passed in 4.28s；V01~V07+原五例+正向+样包+相关回归 95 passed in 32.21s",
                     "完整回归 926 passed / 6 skipped / 0 failed（187.55s）；6 skipped=GF 合成夹具 3 + 本机副本无 SAM 权重 2 + WorldCover 无端到端 TIF 1；独立核验环境 1 failed/837 passed/1 skipped（SAM 动态库加载失败等）属对方环境，单列不替代",
                     f"{BATCH_JSON}；{HANDOFF_LOG}；{BASE_LOG}；{FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}"],
                27: ["五轮四期样包重建与独立复算",
                     "docs/e2e/sample_pack_round5_20261216/（project P9fb2a2afd9，分区 一号采坑 Za57403461b，顺序 2025-01→03→04→02；历史样包未覆盖）",
                     "306 文件 0 失配、18 项一致性断言全过；NDVI/FVC/BSI 四期独立重算均值与期望值及分区表一致（FVC 0.244792/0.489583/0.734375/0.917969）",
                     "复垦导出 JSON 新增 scope/zone_mapping/control_scope 追溯字段；独立复算分区掩膜 256 px（=分母 256）、pixel_area≈379.596 m²、mask_area_m2=97176.4141、FVC 增量 67.3177；构建器沿用旧无 scope 调用，导出 compat_source=legacy_inferred 且按分区计算，证明旧版请求可追踪且结果一致",
                     f"{PACK_JSON}；docs/e2e/sample_pack_round5_20261216/；docs/e2e/round5_pack_build.txt；tools/verify_round5_sample_pack.py"],
                28: ["五轮掩膜图、独立复算与真实页面记录",
                     "tools/verify_round5_scope.py：临时 EPSG:32650 合成场景 + 项目左半/带孔分区；不调后端指标函数，pyproj 投影→与影像范围求交→rasterize→FVC 前后均值差",
                     "独立复算与接口一致：geometry/zone 128=128 像元、增量 0=0；hole 124=124、0=0；对照区 128 像元相对恢复≈0；missing_scope 400；explicit_full 200；日志 reprojected=True mask_pixels=128",
                     "页面真实浏览器（隔离 uishow_r5，8902 端口）6 步 0 失败：缺项目/缺分区阻断、正常分区 200、明确全区 200、评价请求共 2 条无异常；掩膜图 3 张（浅绿=评价范围、深灰=区外）",
                     f"{SCOPE_JSON}；{MASK_PNG}；{UI_JSON}；docs/e2e/round5_ui_evidence/；tools/verify_round5_ui.py"],
                29: ["五轮历史疑似批次只读筛查与外验条件",
                     "只读扫描生产 data/（project 1、zones 0、scenes 8、history 18 无复垦、tasks 32 无复垦、无 flow_runs/reports、results 仅 2 CSV）与 4 个历史样包、仓库文档/日志、_review_work/round2~5",
                     "历史样包：一轮/二轮样包无 zone/scope 字段（分母 256=整幅影像）；三轮仅 zone_mapping；四轮有 scope/mask_pixels 无 CRS 追溯字段；四者影像 EPSG:4326、分区 WGS84，独立栅格化像元数=报告分母，未发现受影响；full_extent_legacy 仅出现在 _review_work/round4 测试临时产物与交接包基线日志",
                     "按要求仅只读列出、未重算未改写（reclamation_export sha256 审计前后一致）；外验未完成项逐项列条件：两源授权下载（R4-03）、目标机 SAM/WorldCover/迁移回退/调度/长稳/性能（R4-04）、桌面 Office/GIS 人工核对与 220 行签认/版本同步（R4-05），均待条件具备后补做，不标通过",
                     f"{AUDIT_JSON}；docs/复验整改与复测报告-20261216-五轮R4-02范围坐标系.md"],
            }
            for rnum, vals in new_rows.items():
                for j, v in enumerate(vals):
                    set_cell(root, f"{idx_col(1 + j)}{rnum}", v, style=style_at(idx_col(1 + j)))
            report["sheet2_filled"] = len(new_rows)

        elif name == "使用说明":
            set_cell(root, "A11", "五轮 R4-02 整改（2026-12-16）", style=cell_style(root, "B9") or "3")
            set_cell(root, "B11",
                     "原登记、独立复验意见与二/三/四轮整改记录全部保留未改。sheet1 追加 Q~T 列（五轮交付版本/补正代码/实测证据/残留）；"
                     "sheet2 追加 R~U 列及第 24~29 行（R4-02-A 坐标系统一、R4-02-B 缺参阻断与旧版追踪、新增三例/补测/回归、四期样包复算、"
                     "掩膜图与页面记录、历史只读筛查与外验条件）；sheet4~9 每行末尾追加 2 列（五轮 R4-02 补正/证据与残留），"
                     "仅对关联编号行填入 R4-02 内容，其余标注本轮未涉及并注明完整回归 926 passed / 6 skipped / 0 failed。",
                     style=cell_style(root, "B9") or "3")
            report["sheet3_filled"] = 1

        elif name in SHEETS:
            cfg = SHEETS[name]
            last = max(rows.get(1, {}).keys())  # 以四轮底稿当前表头末列为准
            headers = ["五轮 R4-02 整改补正（2026-12-16，坐标系/缺参阻断）", "五轮 R4-02 证据与残留（未实测项不标通过）"]
            for j, h in enumerate(headers):
                set_cell(root, f"{idx_col(last + 1 + j)}1", h)
            matched = 0
            for ri in sorted(rows):
                if ri == 1:
                    continue
                rid = str(rows[ri].get(cfg["id"], "")).strip()
                if not rid:
                    continue
                found = match_r4(rows[ri], cfg["rel"])
                if found:
                    matched += 1
                    c1 = ("五轮 R4-02 关联：" +
                          "；".join(f"{x} {R4['A']['short'] if x == 'A' else R4['B']['short']} → "
                                    f"{R4['A']['fix'] if x == 'A' else R4['B']['fix']}" for x in found))[:1800]
                    c2 = (f"修复前 {HANDOFF_LOG}；{BASE_LOG}；修复后 {FIXED_LOG}；{EXTRA_LOG}；{SELECTED_LOG}；{FULL_LOG}。"
                          f"{SCOPE_JSON}；{PACK_JSON}；{AUDIT_JSON}。"
                          "未实测外验（两源真实下载、目标机 SAM/迁移回退/调度/性能、桌面人工核对与签认）不标通过，仍待独立复验签认。")
                else:
                    c1 = "本轮未涉及 R4-02 复垦范围点名条款（沿用原填报、独立复验意见及二/三/四轮整改结论，未改该条实现）"
                    c2 = ("随五轮完整回归复跑：926 passed / 6 skipped / 0 failed（187.55s，隔离副本含 tests/test_r4_scope.py 3 例与 "
                          "tests/test_round5_extra.py 4 例）；逐项人工签认仍待验收人")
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
