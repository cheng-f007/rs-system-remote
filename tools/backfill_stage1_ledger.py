# -*- coding: utf-8 -*-
"""V2.2 台账阶段一增量（下载与指数处理专项：D01 公式波段 / D02 分区统计 / D03 批处理）。

以七轮已回填台账为底稿，**不修改任何既有单元格**，仅在每表末尾追加阶段一列/行：
- sheet1「V2.2 独立复验」/ sheet4~9：末尾追加 2 列（阶段一补正 / 证据与残留）。
- sheet2「本轮核验」：末尾追加 2 列 + 3 行阶段一记录。
- sheet3「使用说明」：追加第 14 行。

    python tools/backfill_stage1_ledger.py --src <七轮回填台账.xlsx> --out <阶段一台账.xlsx> --commit <提交> --backup <备份>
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

BATCH = "S1-20261216-0b6524-D01D02D03"
BASE = ("docs/e2e/stage1_pytest_baseline.txt / stage1_pytest_baseline_exit.txt"
        "（隔离副本 0b6524f + 原样附件，全新独占可写临时目录：6 failed in 1.80s，退出码 1）")
ACCEPT = "docs/e2e/stage1_pytest_accept.txt（同附件原样：6 passed, 1 warning in 1.64s，退出码 0）"
SPECIAL = "docs/e2e/stage1_pytest_special.txt（附件+补测 20 passed, 1 warning in 3.28s，退出码 0）"
BATCH3 = ("docs/e2e/stage1_batch_run1~3.txt + stage1_batch_3runs.txt"
          "（批处理相关测试连续 3 次均 15 passed，退出码 0,0,0）")
FULL = "docs/e2e/stage1_pytest_full.txt（完整回归 967 passed, 3 skipped, 53 warnings in 261.69s，退出码 0）"
MATRIX = ("docs/e2e/stage1_support_matrix.json（22 指数+4 公式变体×4 数据源=26 行支持矩阵；"
          "缺 st：Sentinel-2/GF/吕梁不支持 LST/TVDI/UTFVI；缺 re：Landsat/GF/吕梁不支持 NDRE；"
          "GF/吕梁缺 swir1/swir2 不支持 MNDWI 类指数）")
CHAIN = ("docs/e2e/stage1_evidence_chain.json（界面选参→计划波段→实际资产→缓存复用→成果文件→复算结果 六段对应记录）")
REPORT = "docs/复验报告-20261216-阶段一下载与指数处理专项.md；docs/变更清单-20261216-阶段一下载与指数处理专项.md"

S1 = {
    "A": ("D01 公式与波段", "registry.needs_for 随最终 params 解析：NDWI 原始=green/nir、默认 MNDWI=green/swir1、"
          "EVI2 免蓝、AWEInsh 免蓝；选景/下载计划/缓存补齐/计算共用同一份最终参数；jobs.py 增 params_for_index 并贯穿 required_bands/needs_red_edge/build_asset_plan，"
          "jobs.build_asset_plan/app./api/download/plan/flow._ensure_product_assets 传参"),
    "B": ("D02 分区统计坐标统一", "mine_stats.projected_zone 统一投影到成果 CRS（幂等、显式 crs 无法识别或投影失败抛 ValueError）；"
          "rasterize_zone/zonal_stats/diagnose_zones/_records_to_gdf(导出) 共用；app._zone_rows 对 GeoJSON 标 EPSG:4326；"
          "补测同坐标系/带孔/缺 crs/无交集四态 + 投影失败显式报错"),
    "C": ("D03 批处理原子写入", "batch._save_unlocked 改独立临时文件(PID+线程+纳秒+随机)+fsync+有限重试(指数退避, RS_BATCH_SAVE_RETRIES 可调)；"
          "仅占用类错误重试；永久失败清理临时文件、LOG.error 告警、抛原始异常、旧记录完整保全"),
}
TOKENS = ["D01", "D02", "D03", "M03-01", "M06-01", "M06-02", "M04-05", "M06-04", "V03", "E2E-04"]


def match(row, rel):
    text = " ".join(str(row.get(c, "") or "") for c in rel)
    return bool(re.search(r"(?<![A-Za-z0-9-])(?:%s)(?![0-9-])" % "|".join(map(re.escape, TOKENS)), text))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--commit", default="PENDING")
    ap.add_argument("--backup", default="")
    args = ap.parse_args()
    src, out = os.path.abspath(args.src), os.path.abspath(args.out)
    if args.backup:
        os.makedirs(os.path.dirname(os.path.abspath(args.backup)), exist_ok=True)
        shutil.copy2(src, args.backup)
    root_all = {}
    report = {"matched": {}}
    for name, target in read_sheets(src):
        root = ET.fromstring(zipfile.ZipFile(src).read(target))
        rows = get_rows(root)
        if name in ("V2.2 独立复验", "本轮核验", "使用说明") or name in SHEETS:
            last = max(rows.get(1, {}).keys())
            if name == "使用说明":
                set_cell(root, "A14", f"阶段一 {BATCH}（2026-12-16）", style=cell_style(root, "B9") or "3")
                set_cell(root, "B14", "阶段一只做下载与指数处理 D01-D03；图斑/变化归因/复垦评价/人工判读属阶段二，不作为本阶段通过条件。"
                         "原登记、独立复验意见与二~七轮整改全部保留未改：各表末尾追加阶段一列/行，既有单元格 0 改动。"
                         "正式签认留验收人，缺真实外验条件条目保留待验。", style=cell_style(root, "B9") or "3")
            elif name == "本轮核验":
                for j, h in enumerate([f"阶段一补正 {BATCH}", "阶段一证据与残留"]):
                    set_cell(root, f"{idx_col(last + 1 + j)}1", h)
                for ri in range(2, 7):
                    v = str(rows.get(ri, {}).get(1, "")).strip()
                    if v in ("N01", "N02", "N03", "N04", "N05"):
                        set_cell(root, f"{idx_col(last + 1)}{ri}", f"阶段一未直接改动 {v} 条款；完整回归 {FULL_S}（退出码 0）")
                        set_cell(root, f"{idx_col(last + 2)}{ri}", f"{FULL_S}；逐项签认留验收人")
                style = cell_style(root, "A15") or "3"
                start = max(rows.keys()) + 1
                new_rows = {
                    start: [f"阶段一 D01 公式与波段（{BATCH}）", "附件变体计划对照",
                            "以 registry.needs_for 为唯一来源解析公式；最终参数贯穿选景/计划/缓存补齐/计算；NDWI 原始=green/nir、默认 MNDWI=green/swir1、EVI2 与 AWEInsh 免蓝",
                            "附件 3 变体 + 流程 1 项全从 failed 转 passed；补测公式波段 5 项通过", f"{BASE_S}；{ACCEPT_S}；{SPECIAL_S}"],
                    start + 1: [f"阶段一 D02 分区统计与 D03 批处理（{BATCH}）", "接口/导出坐标统一 + 原子写入重试",
                            "mine_stats.projected_zone 统一投影到成果 CRS（统计/诊断/导出共用、幂等、失败显式抛错）；batch 独立临时文件+有限重试、永久失败告警保全旧记录",
                            "zonal 四组 [0,0,0,0]→[200,200,200,200]；批处理瞬时占用转成功、永久失败保全、并发无 tmp 残留、重启恢复；连续 3 次批处理测试 15 passed ×3", f"{ACCEPT_S}；{BATCH3_S}"],
                    start + 2: [f"阶段一全量复验与剩余风险（{BATCH}）", "附件 6→6、完整回归与连续 3 次批处理",
                            "附件原样 6 passed；专项 20 passed；完整回归 967 passed/3 skipped/0 failed；批处理连续 3 次均 15 passed",
                            "阶段二（图斑/分区候选/对照区季节/人工复核）未做且不作为阶段一通过条件；联网下载与原波段复算沿用归档/附件独立核验；全部注册指数逐项真实复算缺条件待验；不代签",
                            f"{SPECIAL_S}；{FULL_S}；{MATRIX}；{CHAIN}"],
                }
                for rnum, vals in new_rows.items():
                    for j, v in enumerate(vals):
                        set_cell(root, f"{idx_col(1 + j)}{rnum}", v, style=style)
            else:
                for j, h in enumerate([f"阶段一补正 {BATCH}（2026-12-16）", "阶段一证据与残留（待验不标通过）"]):
                    set_cell(root, f"{idx_col(last + 1 + j)}1", h)
                cfg = SHEETS.get(name, {})
                for ri in sorted(rows):
                    if ri == 1:
                        continue
                    rid = str(rows[ri].get(cfg.get("id", 1), "")).strip()
                    hit = match(rows[ri], cfg.get("rel", []))
                    if hit:
                        c1 = f"阶段一关联：D01+D02+D03 → " + "；".join(x[0] + " " + x[1][:120] for x in S1.values())
                        c2 = f"{BASE_S}；{ACCEPT_S}；{FULL_S}；{MATRIX}；{CHAIN}。阶段二图斑/人工复核不标通过。"
                    else:
                        c1 = "阶段一未点名该条款（沿用原填报与二~七轮结论，未改该条实现）"
                        c2 = f"随阶段一完整回归 {FULL_S}（退出码 0）；逐项签认留验收人"
                    set_cell(root, f"{idx_col(last + 1)}{ri}", c1[:2400])
                    set_cell(root, f"{idx_col(last + 2)}{ri}", c2[:2400])
                    if hit:
                        report["matched"][name] = report["matched"].get(name, 0) + 1
        update_dimension(root)
        root_all[target] = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="utf-8")
    tmp = out + ".tmp"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, root_all.get(item.filename, zin.read(item.filename)))
    os.replace(tmp, out)
    changed = 0
    for _, target in read_sheets(src):
        b = get_rows(ET.fromstring(zipfile.ZipFile(src).read(target)))
        a = get_rows(ET.fromstring(zipfile.ZipFile(out).read(target)))
        for ri, cells in b.items():
            for ci, v in cells.items():
                if str(a.get(ri, {}).get(ci, "")) != str(v):
                    changed += 1
    report["existing_cells_changed"] = changed
    print(json.dumps({"out": out, "batch": BATCH, "commit": args.commit, **report}, ensure_ascii=False))


BASE_S = "基线 6 failed/退出码1"
ACCEPT_S = "附件原样 6 passed/退出码0"
SPECIAL_S = "专项 20 passed/退出码0"
BATCH3_S = "批处理连续3次 15 passed/退出码0"
FULL_S = "完整回归 967 passed/3 skipped/退出码0"

if __name__ == "__main__":
    main()
