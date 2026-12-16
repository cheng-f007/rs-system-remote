# -*- coding: utf-8 -*-
"""二轮四期乱序样包真实页面复验（隔离副本，不触碰生产 data/ 与样包原件）。

页面动作：图斑提取/复核（含出现日期与独立待复核）、复垦评价与趋势、单期/对比专题图、
GIS 成果打包、流程页报告列表/新建草稿/页面确认、按报告编号归档、归档列表整批包下载校验。
证据输出：docs/e2e/ui_real_page_round2_20261216.json + docs/e2e/ui_shots_round2_20261216/。
"""
import io
import json
import os
import time
import xml.etree.ElementTree as ET
import zipfile

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8898"
ROOT = r"G:/rs_system/rs-system-optimized"
PACK = os.path.join(ROOT, "docs", "e2e", "sample_pack_round2_20261216")
SHOTS = os.path.join(ROOT, "docs", "e2e", "ui_shots_round2_20261216")
OUT_JSON = os.path.join(ROOT, "docs", "e2e", "ui_real_page_round2_20261216.json")
os.makedirs(SHOTS, exist_ok=True)

manifest = json.load(open(os.path.join(PACK, "00_manifest.json"), encoding="utf-8"))
PROJECT_ID = manifest["project"]["project_id"]
RUN_BY_PERIOD = {r["period"]: r["run_id"] for r in manifest["runs"]}
REPORT_ID = manifest["report_id"]

log = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": [],
       "checks": [], "fail": []}


def step(name, ok, detail):
    log["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
    print(("OK  " if ok else "FAIL") + " " + name + " :: " + str(detail)[:300])
    if not ok:
        log["fail"].append({"step": name, "detail": detail})


def shot(page, name):
    path = os.path.join(SHOTS, name)
    page.screenshot(path=path, full_page=False)
    return os.path.relpath(path, ROOT).replace("\\", "/")


def fetch(url):
    full = url if url.startswith("http") else BASE + url
    r = ctx.request.get(full, timeout=30000)
    return r.status, r.headers.get("content-type", ""), r.body()


def check_download(label, url, magic):
    st, ct, body = fetch(url)
    ms = magic if isinstance(magic, list) else [magic]
    ok = st == 200 and len(body) > 500 and all(body[:len(m)] == m for m in ms)
    log["checks"].append({"label": label, "url": url, "status": st,
                          "content_type": ct, "bytes": len(body), "magic_ok": ok})
    step("下载校验 " + label, ok, {"status": st, "bytes": len(body), "url": url})
    return body


def docx_text_from_bytes(body):
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    return "\n".join("".join(t.text or "" for t in p.iter(ns + "t"))
                     for p in root.iter(ns + "p"))


POLY = json.dumps({"type": "Polygon", "coordinates": [[
    [116.3016, 39.9368], [116.3032, 39.9368], [116.3032, 39.9400],
    [116.3016, 39.9400], [116.3016, 39.9368]]]}, ensure_ascii=False)

with sync_playwright() as p:
    br = p.chromium.launch(channel="msedge", headless=True)
    ctx = br.new_context(viewport={"width": 1500, "height": 1000}, accept_downloads=True)
    page = ctx.new_page()
    console_all, bad_responses = [], []
    phase = {"name": "init"}
    page.on("dialog", lambda d: d.accept("二轮页面验收员"))
    page.on("console", lambda m: console_all.append({"phase": phase["name"], "text": m.text})
            if m.type == "error" else None)
    page.on("pageerror", lambda e: console_all.append(
        {"phase": phase["name"], "text": "pageerror: " + str(e)}))
    page.on("response", lambda r: bad_responses.append(
        {"phase": phase["name"], "status": r.status, "url": r.url}) if r.status >= 400 else None)

    page.goto(BASE + "/", wait_until="networkidle", timeout=45000)
    page.click('button.tab[data-tab="miningv15"]')
    page.wait_for_function(
        "() => document.querySelectorAll('#v2-mr-before option').length >= 5", timeout=20000)
    opts = page.eval_on_selector_all("#v2-mr-before option", "els => els.map(e => e.value)")
    step("打开矿山业务页并加载四期场景", all(s in opts for s in
         ("SAMPLE_P1", "SAMPLE_P2", "SAMPLE_P3", "SAMPLE_P4")), opts)

    # ---------- 1. 变化图斑：提取（P3→P4）并核对出现日期/独立待复核 ----------
    page.fill("#v2-mp-project", PROJECT_ID)
    page.select_option("#v2-mp-before", "SAMPLE_P3")
    page.select_option("#v2-mp-after", "SAMPLE_P4")
    page.fill("#v2-mp-indices", "NDVI,FVC,BSI")
    page.click("#v2-mp-detect")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mp-status').textContent || '';"
        " return t.includes('提取完成') || document.querySelector('#v2-mp-status').classList.contains('err'); }",
        timeout=40000)
    st1 = page.inner_text("#v2-mp-status")
    rows1 = page.eval_on_selector_all(
        "#v2-mp-table tr", "els => els.map(e => Array.from(e.children).map(c => c.innerText.trim()))")
    body_rows1 = rows1[1:] if rows1 else []
    head1 = rows1[0] if rows1 else []
    pid_cell = body_rows1[0][0] if body_rows1 else ""
    date_ok = bool(body_rows1) and all(len(r) >= 3 and r[2].startswith("2025-04") for r in body_rows1)
    pending_ok = bool(body_rows1) and all("待复核" in r[4] for r in body_rows1)
    step("变化图斑提取（页面点击）", "提取完成" in st1 and bool(body_rows1) and date_ok,
         {"status": st1, "head": head1, "rows": body_rows1[:5]})
    step("图斑带出现日期", date_ok, {"dates": [r[2] for r in body_rows1]})
    step("4月图斑独立待复核（不继承2月确认）", pending_ok,
         {"statuses": [r[4] for r in body_rows1]})
    log["shot_patch_detect"] = shot(page, "01_patch_detect.png")

    # ---------- 2. 图斑复核（页面提交确认，显示确认面积） ----------
    page.fill("#v2-mp-pid", pid_cell)
    page.select_option("#v2-mp-action", "confirmed")
    page.fill("#v2-mp-reason", "二轮页面复验确认（合成样包）")
    page.fill("#v2-mp-reviewer", "二轮页面验收员")
    page.click("#v2-mp-review")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mp-review-status').textContent || '').includes('已复核')"
        " || document.querySelector('#v2-mp-review-status').classList.contains('err')", timeout=30000)
    st2 = page.inner_text("#v2-mp-review-status")
    rows2 = page.eval_on_selector_all(
        "#v2-mp-table tr", "els => els.map(e => Array.from(e.children).map(c => c.innerText.trim()))")
    body_rows2 = rows2[1:] if rows2 else []
    ok_rev = "已复核" in st2 and "确认面积合计" in st2 and any("已确认" in r[4] for r in body_rows2)
    step("图斑复核提交（页面点击）", ok_rev,
         {"status": st2, "pid": pid_cell, "rows": body_rows2[:5]})
    log["patch_review_page"] = {"pid": pid_cell, "status": st2, "rows": body_rows2[:5]}
    log["shot_patch_review"] = shot(page, "02_patch_review.png")

    # ---------- 3. 复垦评价（四期序列 + 对照区几何） ----------
    page.fill("#v2-mr-parcel", "R-ROUND2-UI")
    page.fill("#v2-mr-name", "一号采坑东帮复垦区")
    page.fill("#v2-mr-date", "2025-01-15")
    page.fill("#v2-mr-indices", "FVC,BSI")
    page.select_option("#v2-mr-before", "SAMPLE_P1")
    page.select_option("#v2-mr-after", "SAMPLE_P2")
    page.select_option("#v2-mr-current", "SAMPLE_P4")
    page.select_option("#v2-mr-control", "SAMPLE_CTRL")
    page.fill("#v2-mr-control-geo", POLY)
    page.select_option("#v2-mr-series", ["SAMPLE_P1", "SAMPLE_P2", "SAMPLE_P3", "SAMPLE_P4"])
    page.click("#v2-mr-eval")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mr-status').textContent || '';"
        " return t.includes('复垦评价完成') || document.querySelector('#v2-mr-status').classList.contains('err'); }",
        timeout=40000)
    mr_st = page.inner_text("#v2-mr-status")
    mr_rows = page.eval_on_selector_all(
        "#v2-mr-table tr", "els => els.map(e => e.innerText.replace(/\\s+/g,' ').trim())")
    page.click("#v2-mr-trend")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status').textContent || '').includes('趋势数据已生成')",
        timeout=30000)
    mr_st2 = page.inner_text("#v2-mr-status")
    trend = page.inner_text("#v2-mr-trend-out")
    ok_rec = ("复垦评价完成" in mr_st and len(mr_rows) >= 4
              and "趋势数据已生成" in mr_st2 and "2025-01" in trend and "2025-04" in trend)
    step("复垦评价与四期趋势（页面点击）", ok_rec,
         {"eval": mr_st, "trend_status": mr_st2, "rows": mr_rows[:6], "trend": trend[:300]})
    log["shot_reclamation"] = shot(page, "03_reclamation.png")

    # ---------- 4. 单期 / 对比专题图 ----------
    page.select_option("#v2-mt-kind", "map")
    page.fill("#v2-mt-title", "二轮四期样包 NDVI 单期图（页面）")
    page.fill("#v2-mt-project", PROJECT_ID)
    page.fill("#v2-mt-period", "2025-04")
    page.fill("#v2-mt-runid", RUN_BY_PERIOD["2025-04"])
    page.fill("#v2-mt-index", "NDVI")
    page.select_option("#v2-mt-maptype", "single")
    page.fill("#v2-mt-baseperiod", "")
    page.fill("#v2-mt-zone", "")
    page.select_option("#v2-mt-paper", "A4")
    page.select_option("#v2-mt-orient", "landscape")
    page.click("#v2-mt-run")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mt-status').textContent || '';"
        " return t.includes('已完成') || document.querySelector('#v2-mt-status').classList.contains('err'); }",
        timeout=60000)
    mt1 = page.inner_text("#v2-mt-status")
    links1 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("单期专题图（页面点击）", "已完成" in mt1 and len(links1) >= 2,
         {"status": mt1, "links": links1})
    for label, href in links1:
        if "PNG" in label:
            check_download("单期专题图PNG", href, b"\x89PNG\r\n\x1a\n")
        elif "PDF" in label:
            check_download("单期专题图PDF", href, b"%PDF-")
    log["shot_map_single"] = shot(page, "04_map_single.png")

    page.select_option("#v2-mt-maptype", "compare")
    page.fill("#v2-mt-title", "二轮四期样包 NDVI 对比图 2025-01→2025-04（页面）")
    page.fill("#v2-mt-baseperiod", "2025-01")
    page.fill("#v2-mt-index", "NDVI")
    page.select_option("#v2-mt-paper", "A3")
    page.click("#v2-mt-run")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mt-status').textContent || '';"
        " return t.includes('已完成') || document.querySelector('#v2-mt-status').classList.contains('err'); }",
        timeout=60000)
    mt2 = page.inner_text("#v2-mt-status")
    links2 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("对比专题图（页面点击）", "已完成" in mt2 and len(links2) >= 2,
         {"status": mt2, "links": links2})
    for label, href in links2:
        if "PNG" in label:
            check_download("对比专题图PNG", href, b"\x89PNG\r\n\x1a\n")
        elif "PDF" in label:
            check_download("对比专题图PDF", href, b"%PDF-")
    log["shot_map_compare"] = shot(page, "05_map_compare.png")

    # ---------- 5. GIS 成果打包 ----------
    page.select_option("#v2-mt-kind", "gis-bundle")
    page.fill("#v2-mt-title", "二轮样包_GIS成果_页面")
    page.fill("#v2-mt-period", "2025-04")
    page.fill("#v2-mt-reportid", "")
    page.click("#v2-mt-run")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mt-status').textContent || '';"
        " return t.includes('已完成') || document.querySelector('#v2-mt-status').classList.contains('err'); }",
        timeout=60000)
    mt3 = page.inner_text("#v2-mt-status")
    links3 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("GIS 成果打包（页面点击）", "已完成" in mt3 and len(links3) >= 1,
         {"status": mt3, "links": links3})
    for _lbl, href in links3:
        body = check_download("GIS成果包ZIP", href, b"PK\x03\x04")
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            names = z.namelist()
        step("GIS成果包含栅格/矢量/表", len(names) >= 5 and any(n.endswith(".tif") for n in names),
             {"entries": names[:12]})
    log["shot_gis"] = shot(page, "06_gis_bundle.png")

    # ---------- 6. 报告导出（确认版 v1） ----------
    page.select_option("#v2-mt-kind", "report")
    page.fill("#v2-mt-period", "2025-04")
    page.fill("#v2-mt-title", "二轮四期样包 2025-04 监测报告（页面导出）")
    page.fill("#v2-mt-reportid", REPORT_ID)
    page.click("#v2-mt-run")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mt-status').textContent || '';"
        " return t.includes('已完成') || document.querySelector('#v2-mt-status').classList.contains('err'); }",
        timeout=60000)
    mt4 = page.inner_text("#v2-mt-status")
    links4 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("监测报告导出（页面点击）", "已完成" in mt4 and len(links4) >= 1,
         {"status": mt4, "links": links4})
    rep_docx_ok, rep_docx_info = False, {}
    for label, href in links4:
        if "Word" in label or "docx" in href.lower():
            body = check_download("报告DOCX", href, b"PK")
            txt = docx_text_from_bytes(body)
            rep_docx_ok = (RUN_BY_PERIOD["2025-04"] in txt) and ("待复核" not in txt)
            rep_docx_info = {"has_run_id": RUN_BY_PERIOD["2025-04"] in txt,
                             "no_pending_word": "待复核" not in txt,
                             "chars": len(txt)}
            step("确认版报告含批次号且无待复核", rep_docx_ok, rep_docx_info)
        elif "PDF" in label:
            check_download("报告PDF", href, b"%PDF-")
    log["shot_report"] = shot(page, "07_report_export.png")

    # ---------- 7. 按报告归档（页面点击） ----------
    page.select_option("#v2-mt-kind", "archive")
    page.fill("#v2-mt-period", "2025-04")
    page.fill("#v2-mt-reportid", REPORT_ID)
    page.click("#v2-mt-run")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-mt-status').textContent || '';"
        " return t.includes('已完成') || document.querySelector('#v2-mt-status').classList.contains('err'); }",
        timeout=60000)
    mt5 = page.inner_text("#v2-mt-status")
    links5 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("按报告归档（页面点击）", "已完成" in mt5 and len(links5) >= 1,
         {"status": mt5, "links": links5})
    for _lbl, href in links5:
        body = check_download("页面归档ZIP", href, b"PK\x03\x04")
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            n2 = z.namelist()
        step("页面归档包含清单与报告", "manifest.json" in n2 and len(n2) >= 2,
             {"entries": n2[:8]})
    log["shot_archive"] = shot(page, "08_archive_by_report.png")

    # ---------- 8. 归档列表：下载整批归档包并核对交付类别 ----------
    page.fill("#v2-mt-reportid", "")
    page.click("#v2-mt-archives")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mt-status').textContent || '').includes('共 ')",
        timeout=20000)
    mt6 = page.inner_text("#v2-mt-status")
    out6 = page.inner_text("#v2-mt-out")
    links6 = page.eval_on_selector_all(
        "#v2-mt-links a", "els => els.map(e => [e.textContent, e.getAttribute('href')])")
    step("列出归档包（页面点击）", "共 " in mt6 and len(links6) >= 1,
         {"status": mt6, "out": out6[:400], "links": [l[0] for l in links6]})
    batch_link = next((href for lbl, href in links6 if "整批" in lbl), links6[0][1] if links6 else "")
    if batch_link:
        body = check_download("整批归档ZIP", batch_link, b"PK\x03\x04")
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            names = z.namelist()
            man = json.loads(z.read("manifest.json").decode("utf-8"))
        need = ("10监测报告", "08专题地图", "05监测分区统计", "07变化图斑",
                "03遥感指数成果", "06多期变化分析")
        exts = (".tif", ".gpkg", ".json", ".xlsx")
        cat_ok = all(any(c in n for n in names) for c in need)
        ext_ok = all(any(n.lower().endswith(e) for n in names) for e in exts)
        step("整批归档类别齐全", cat_ok, {"need": list(need), "entries": names[:20]})
        step("整批归档含TIF/GPKG/JSON/XLSX", ext_ok,
             {"exts": list(exts), "count": len(names)})
        log["batch_archive_entries"] = names
        log["batch_archive_meta"] = man.get("meta") if isinstance(man, dict) else None
    log["shot_archives"] = shot(page, "09_archives_list.png")

    # ---------- 9. 流程页：四期运行列表 + 报告页面确认 ----------
    phase["name"] = "flow"
    page.click('button.tab[data-tab="flow"]')
    page.wait_for_function(
        "() => document.querySelectorAll('#v2-f-table tr').length >= 1", timeout=20000)
    f_rows = page.eval_on_selector_all(
        "#v2-f-table tr", "els => els.map(e => e.innerText.replace(/\\s+/g,' ').trim())")
    f_text = "\n".join(f_rows)
    per_ok = all(p in f_text for p in ("2025-01", "2025-02", "2025-03", "2025-04"))
    step("流程运行列表显示四期", per_ok, {"rows": f_rows[:8]})

    page.wait_for_function(
        "() => document.querySelectorAll('#v2-r-table tr').length >= 1", timeout=20000)
    r_rows0 = page.eval_on_selector_all(
        "#v2-r-table tr", "els => els.map(e => e.innerText.replace(/\\s+/g,' ').trim())")
    has_confirmed = any("2025-04" in r and "已确认" in r for r in r_rows0)
    step("报告列表含 2025-04 已确认版", has_confirmed, {"rows": r_rows0[:6]})

    page.fill("#v2-r-project", PROJECT_ID)
    page.fill("#v2-r-period", "2025-04")
    page.fill("#v2-r-note", "二轮页面复验草稿")
    page.click("#v2-r-create")
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-r-status').textContent || '';"
        " return t.includes('已生成待复核版本') || document.querySelector('#v2-r-status').classList.contains('err'); }",
        timeout=30000)
    r_st1 = page.inner_text("#v2-r-status")
    new_row_sel = '#v2-r-table tr:has-text("2025-04"):has-text("第 2 版")'
    page.wait_for_selector(new_row_sel + ' [data-v2-act="r-confirm"]', timeout=20000)
    btn_n = page.eval_on_selector_all(
        '#v2-r-table [data-v2-act="r-confirm"]', "els => els.length")
    log["shot_report_draft"] = shot(page, "10_report_draft_created.png")
    page.click(new_row_sel + ' [data-v2-act="r-confirm"]')
    page.wait_for_function(
        "() => { const t = document.querySelector('#v2-r-status').textContent || '';"
        " const rows = Array.from(document.querySelectorAll('#v2-r-table tr')).map(r => r.innerText);"
        " const hit = rows.filter(x => x.includes('2025-04') && x.includes('第 2 版'));"
        " return t.includes('报告已确认') && hit.length === 1 && hit[0].includes('已确认'); }",
        timeout=30000)
    r_st2 = page.inner_text("#v2-r-status")
    r_rows1 = page.eval_on_selector_all(
        "#v2-r-table tr", "els => els.map(e => e.innerText.replace(/\\s+/g,' ').trim())")
    ok_confirm_row = any("2025-04" in r and "第 2 版" in r and "已确认" in r for r in r_rows1)
    step("报告页面新建草稿并确认（页面点击）",
         "已生成待复核版本" in r_st1 and "报告已确认" in r_st2 and ok_confirm_row,
         {"create_status": r_st1, "confirm_status": r_st2, "confirm_buttons_before": btn_n,
          "rows": r_rows1})
    log["shot_report_confirmed"] = shot(page, "11_report_confirmed.png")

    unexpected_bad = [b for b in bad_responses if not b["url"].endswith("/favicon.ico")]
    log["bad_responses"] = bad_responses
    log["console_messages"] = console_all
    step("页面无异常请求/脚本错误",
         len(unexpected_bad) == 0 and not any("pageerror" in c["text"] for c in console_all),
         {"unexpected": unexpected_bad})
    log["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    log["ok"] = len(log["fail"]) == 0
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    br.close()
    print("\nRESULT ok=%s steps=%d fail=%d" % (log["ok"], len(log["steps"]), len(log["fail"])))
