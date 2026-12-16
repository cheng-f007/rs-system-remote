# -*- coding: utf-8 -*-
"""第六轮 R4-02 收尾真实页面复验（Edge headless + Playwright，全部原生控件操作）。

隔离副本 uishow_r6（round6 四期样包拷贝，端口 8903，
_review_work/round6/ui_server_r6.py 启动；不触碰生产 data/）。

覆盖：
1. 显式分区缺项目编号 → 页面原生校验阻断、不发评价请求；
2. 显式分区缺分区编号（即使把已有分区号填进地块编号）→ 页面阻断、不发请求；
3. 项目参数快照（FVC 固定端元 0.05/0.85）随页面评价落到计算/JSON/参数版本头/页面展示；
4. 页面切换自动端元 → 实际计算随请求参数变化，参数版本不同；
5. 页面显式固定端元 → 版本一致、数值回到 67.3177；
6. 勾选“保存为项目参数快照” → 保存到项目 params；刷新页面后默认沿用该快照；
7. 生成复垦报告 Word/PDF 链接可下载且含参数版本与数值；
8. 归档复垦成果 ZIP 含 参数快照_<ver>.json / 复垦评价 / 报告 docx/pdf，manifest 版本一致。

输出：docs/e2e/ui_real_page_round6_20261216.json、docs/e2e/round6_ui_evidence/*.png
"""
import io
import json
import os
import re
import time
import urllib.request
import zipfile

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8903"
ROOT = r"G:/rs_system/rs-system-optimized"
EVID = os.path.join(ROOT, "docs", "e2e", "round6_ui_evidence")
OUT_JSON = os.path.join(ROOT, "docs", "e2e", "ui_real_page_round6_20261216.json")
os.makedirs(EVID, exist_ok=True)

PID = "Pc2134b7655"
ZID = "Z010c62cda7"


def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


log = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
       "mode": "native_page_controls_only", "isolation_copy": "G:/rs_system/_review_work/round6/uishow_r6",
       "steps": [], "cases": {}, "fail": []}


def step(name, ok, detail):
    log["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
    print(("OK  " if ok else "FAIL") + " " + name + " :: " + str(detail)[:260], flush=True)
    if not ok:
        log["fail"].append({"step": name, "detail": detail})


def shot(page, name):
    path = os.path.join(EVID, name)
    page.screenshot(path=path, full_page=False)
    return rel(path)


for _ in range(40):
    try:
        with urllib.request.urlopen(BASE + "/api/templates", timeout=2) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(0.5)
else:
    raise SystemExit("隔离服务未启动：%s" % BASE)

with sync_playwright() as p:
    br = p.chromium.launch(channel="msedge", headless=True)
    ctx = br.new_context(viewport={"width": 1500, "height": 1000}, accept_downloads=True)
    page = ctx.new_page()
    bad_responses, console_errors, eval_requests = [], [], []
    page.on("dialog", lambda d: d.accept("页面验收员R6"))
    page.on("console", lambda m: console_errors.append(m.text)
            if m.type == "error" and not str(m.text).startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    page.on("response", lambda r: bad_responses.append({"status": r.status, "url": r.url})
            if r.status >= 400 else None)
    page.on("request", lambda r: eval_requests.append({
        "method": r.method, "url": r.url, "body": r.post_data})
        if "/reclamation/evaluate" in r.url and r.method == "POST" else None)

    def open_page():
        page.goto(BASE + "/", wait_until="networkidle", timeout=45000)
        page.click('button.tab[data-tab="miningv15"]')
        page.wait_for_function(
            "() => document.querySelectorAll('#v2-mr-before option').length >= 3", timeout=20000)
        page.locator("#v2-mr-eval").scroll_into_view_if_needed()

    open_page()
    scene_opts = page.eval_on_selector_all("#v2-mr-before option", "els => els.map(e => e.value)")
    page.select_option("#v2-mr-em-mode", "project")
    page.fill("#v2-mr-project", PID)
    page.fill("#v2-mr-zone", ZID)
    page.fill("#v2-mr-parcel", "R-R6-UI")
    page.fill("#v2-mr-name", "页面验收-一号采坑")
    page.fill("#v2-mr-date", "2025-04-15")
    page.select_option("#v2-mr-before", "SAMPLE_P1")
    page.select_option("#v2-mr-current", "SAMPLE_P4")
    page.fill("#v2-mr-indices", "FVC,BSI")
    shot_form = shot(page, "01_reclamation_form.png")
    step("进入矿山业务页，复垦表单与场景候选由页面原生加载（含新增端元控件）",
         len(scene_opts) >= 3 and "SAMPLE_P1" in scene_opts
         and page.locator("#v2-mr-em-mode").count() == 1
         and page.locator("#v2-mr-em-soil").count() == 1
         and page.locator("#v2-mr-em-veg").count() == 1
         and page.locator("#v2-mr-params-save").count() == 1,
         {"scene_options": scene_opts, "screenshot": shot_form})

    def status_text():
        return (page.inner_text("#v2-mr-status") or "").strip()

    def run_eval(expect_text=None, timeout=30000):
        """点击评价并等待一次 POST /reclamation/evaluate 响应返回。"""
        with page.expect_response(
                lambda r: "/reclamation/evaluate" in r.url and r.request.method == "POST",
                timeout=timeout) as ri:
            page.click("#v2-mr-eval")
        resp = ri.value
        body_req = json.loads(resp.request.post_data or "{}")
        try:
            dj = resp.json()
        except Exception:
            dj = None
        if expect_text:
            page.wait_for_function(
                "(t) => (document.querySelector('#v2-mr-status')?.innerText || '').includes(t)",
                arg=expect_text, timeout=15000)
        return resp, body_req, dj

    # ---------- 1) 缺项目编号（地块号填分区号也不得代填） ----------
    page.select_option("#v2-mr-scope", "zone")
    page.fill("#v2-mr-project", "")
    page.fill("#v2-mr-zone", "")
    page.fill("#v2-mr-parcel", ZID)
    n0 = len(eval_requests)
    page.click("#v2-mr-eval")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('须填写项目编号')",
        timeout=8000)
    st1 = status_text()
    shot1 = shot(page, "02_missing_project_blocked.png")
    step("显式分区缺 project_id：页面阻断、未发评价请求",
         "须填写项目编号" in st1 and len(eval_requests) == n0,
         {"status": st1, "evaluate_requests": len(eval_requests), "screenshot": shot1})
    log["cases"]["missing_project"] = {"status": st1, "request_sent": len(eval_requests) > n0,
                                       "evaluate_request_total": len(eval_requests),
                                       "screenshot": shot1}

    # ---------- 2) 缺分区编号（parcel 填了已有分区号 Z010c62cda7 也不得静默代填） ----------
    page.fill("#v2-mr-project", PID)
    page.fill("#v2-mr-zone", "")
    page.fill("#v2-mr-parcel", ZID)
    n1 = len(eval_requests)
    page.click("#v2-mr-eval")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('须填写分区编号')",
        timeout=8000)
    st2 = status_text()
    shot2 = shot(page, "03_missing_zone_parcel_is_zone_blocked.png")
    step("显式分区缺 zone_id（parcel_id=已有分区号）：页面阻断、未发评价请求",
         "须填写分区编号" in st2 and "不能用地块编号代替" in st2 and len(eval_requests) == n1,
         {"status": st2, "evaluate_requests": len(eval_requests), "screenshot": shot2})
    log["cases"]["missing_zone_with_parcel_equal_zone"] = {
        "status": st2, "parcel_id_filled": ZID, "request_sent": len(eval_requests) > n1,
        "evaluate_request_total": len(eval_requests), "screenshot": shot2}

    # ---------- 3) 项目参数快照：默认跟随项目（固定端元 0.05/0.85） ----------
    page.select_option("#v2-mr-scope", "zone")
    page.fill("#v2-mr-project", PID)
    page.fill("#v2-mr-zone", ZID)
    page.fill("#v2-mr-parcel", "R-R6-UI")
    page.select_option("#v2-mr-em-mode", "project")
    resp3, req3, d3 = run_eval("复垦评价完成")
    st3 = status_text()
    params_out3 = (page.inner_text("#v2-mr-params-out") or "").strip()
    table3 = page.eval_on_selector_all("#v2-mr-table tr", "els => els.map(e => e.innerText)")
    shot3 = shot(page, "04_project_fixed_endmember.png")
    fvc3 = ((d3.get("indicators") or {}).get("fvc_increment") or {}).get("value")
    ps3 = d3.get("params_snapshot") or {}
    ver_fixed = ps3.get("version")
    ok3 = (resp3.status == 200 and req3.get("scope") == "zone"
           and req3.get("project_id") == PID and req3.get("zone_id") == ZID
           and "params" not in (req3.get("options") or {})
           and abs(float(fvc3) - 67.3177) <= 0.01
           and ps3.get("method") == "fixed" and ps3.get("source") == "project"
           and "0.05" in str(ps3.get("method_label")) and "0.85" in str(ps3.get("method_label"))
           and resp3.headers.get("x-rs-params-version") == ver_fixed
           and resp3.headers.get("x-rs-fvc-method") == "fixed"
           and str(ver_fixed) in st3 and str(ver_fixed) in params_out3
           and "soil=0.05" in params_out3 and "veg=0.85" in params_out3
           and (d3.get("zone_mapping") or {}).get("mask_pixels") == 256)
    step("项目参数快照：页面默认跟随项目（固定端元 0.05/0.85），数值/版本/端元展示一致",
         ok3, {"status": resp3.status, "fvc_increment": fvc3,
               "params_version": ver_fixed, "method": ps3.get("method"),
               "source": ps3.get("source"), "method_label": ps3.get("method_label"),
               "status_text": st3, "params_out": params_out3,
               "headers": {"X-RS-Params-Version": resp3.headers.get("x-rs-params-version"),
                           "X-RS-FVC-Method": resp3.headers.get("x-rs-fvc-method")},
               "request_options": req3.get("options"), "table_rows": table3, "screenshot": shot3})
    log["cases"]["project_fixed_endmember"] = {
        "request": {k: req3.get(k) for k in ("scope", "project_id", "zone_id", "parcel_id", "indices", "options")},
        "status": resp3.status, "fvc_increment": fvc3, "params_version": ver_fixed,
        "method": ps3.get("method"), "source": ps3.get("source"),
        "method_label": ps3.get("method_label"), "resolved_endmembers": ps3.get("resolved_endmembers"),
        "status_text": st3, "params_out": params_out3, "table_rows": table3, "screenshot": shot3}

    # ---------- 4) 页面切换自动端元 → 计算与版本随之变化 ----------
    page.select_option("#v2-mr-em-mode", "auto")
    resp4, req4, d4 = run_eval("复垦评价完成")
    st4 = status_text()
    params_out4 = (page.inner_text("#v2-mr-params-out") or "").strip()
    shot4 = shot(page, "05_auto_endmember.png")
    fvc4 = ((d4.get("indicators") or {}).get("fvc_increment") or {}).get("value")
    ps4 = d4.get("params_snapshot") or {}
    ver_auto = ps4.get("version")
    req4_fvc = ((req4.get("options") or {}).get("params") or {}).get("FVC") or {}
    ok4 = (resp4.status == 200 and req4_fvc.get("endmember") == "auto"
           and abs(float(fvc4) - 68.75) <= 0.01
           and ps4.get("method") == "auto" and ps4.get("source") == "project_override"
           and ver_auto and ver_auto != ver_fixed
           and resp4.headers.get("x-rs-fvc-method") == "auto"
           and str(ver_auto) in params_out4 and "自动端元" in params_out4)
    step("页面切换自动端元：请求带 options.params.FVC=auto，数值/自动端元/版本随计算更新",
         ok4, {"status": resp4.status, "fvc_increment": fvc4, "params_version": ver_auto,
               "method": ps4.get("method"), "source": ps4.get("source"),
               "method_label": ps4.get("method_label"), "request_options": req4.get("options"),
               "params_out": params_out4, "status_text": st4, "screenshot": shot4})
    log["cases"]["auto_endmember_from_page"] = {
        "request_options": req4.get("options"), "status": resp4.status,
        "fvc_increment": fvc4, "params_version": ver_auto, "method": ps4.get("method"),
        "source": ps4.get("source"), "method_label": ps4.get("method_label"),
        "resolved_endmembers": ps4.get("resolved_endmembers"),
        "params_out": params_out4, "status_text": st4, "screenshot": shot4}

    # ---------- 5) 页面显式固定端元 0.05/0.85 → 与项目快照同版本同数值 ----------
    page.select_option("#v2-mr-em-mode", "fixed")
    page.fill("#v2-mr-em-soil", "0.05")
    page.fill("#v2-mr-em-veg", "0.85")
    resp5, req5, d5 = run_eval("复垦评价完成")
    params_out5 = (page.inner_text("#v2-mr-params-out") or "").strip()
    shot5 = shot(page, "06_explicit_fixed_endmember.png")
    fvc5 = ((d5.get("indicators") or {}).get("fvc_increment") or {}).get("value")
    ps5 = d5.get("params_snapshot") or {}
    ver5 = ps5.get("version")
    req5_fvc = ((req5.get("options") or {}).get("params") or {}).get("FVC") or {}
    ok5 = (resp5.status == 200
           and req5_fvc == {"endmember": "fixed", "soil": 0.05, "veg": 0.85}
           and abs(float(fvc5) - 67.3177) <= 0.01
           and ps5.get("method") == "fixed" and ps5.get("source") == "project"
           and ver5 == ver_fixed
           and "soil=0.05" in params_out5 and "veg=0.85" in params_out5)
    step("页面显式固定端元 0.05/0.85：数值与版本回到项目快照同一版本",
         ok5, {"status": resp5.status, "fvc_increment": fvc5, "params_version": ver5,
               "expected_version": ver_fixed, "source": ps5.get("source"),
               "params_out": params_out5, "screenshot": shot5})
    log["cases"]["explicit_fixed_endmember"] = {
        "request_options": req5.get("options"), "status": resp5.status,
        "fvc_increment": fvc5, "params_version": ver5, "expected_version": ver_fixed,
        "source": ps5.get("source"), "params_out": params_out5, "screenshot": shot5}

    # ---------- 6) 勾选保存为项目参数快照 → 保存并刷新后沿用 ----------
    page.select_option("#v2-mr-em-mode", "fixed")
    page.fill("#v2-mr-em-soil", "0.05")
    page.fill("#v2-mr-em-veg", "0.85")
    page.check("#v2-mr-params-save")
    resp6, req6, d6 = run_eval("复垦评价完成")
    ps6 = d6.get("params_snapshot") or {}
    shot6 = shot(page, "07_save_project_params.png")
    ok6a = (resp6.status == 200 and req6.get("save_project_params") is True
            and ps6.get("source") == "project_saved"
            and ps6.get("version") == ver_fixed)
    step("勾选保存为项目参数快照：请求带 save_project_params，响应标注 project_saved",
         ok6a, {"status": resp6.status, "request_save_flag": req6.get("save_project_params"),
                "source": ps6.get("source"), "version": ps6.get("version"), "screenshot": shot6})

    # 刷新页面：默认 endmember 选择 project，且不再带 options.params，仍使用项目已保存快照
    open_page()
    page.fill("#v2-mr-project", PID)
    page.fill("#v2-mr-zone", ZID)
    page.fill("#v2-mr-parcel", "R-R6-UI")
    page.fill("#v2-mr-name", "页面验收-一号采坑")
    page.fill("#v2-mr-date", "2025-04-15")
    page.select_option("#v2-mr-before", "SAMPLE_P1")
    page.select_option("#v2-mr-current", "SAMPLE_P4")
    page.fill("#v2-mr-indices", "FVC,BSI")
    page.select_option("#v2-mr-scope", "zone")
    em_default = page.input_value("#v2-mr-em-mode")
    resp7, req7, d7 = run_eval("复垦评价完成")
    ps7 = d7.get("params_snapshot") or {}
    fvc7 = ((d7.get("indicators") or {}).get("fvc_increment") or {}).get("value")
    shot7 = shot(page, "08_reload_project_snapshot_reused.png")
    ok6b = (em_default == "project" and resp7.status == 200
            and "params" not in (req7.get("options") or {})
            and ps7.get("source") == "project" and ps7.get("method") == "fixed"
            and ps7.get("version") == ver_fixed
            and abs(float(fvc7) - 67.3177) <= 0.01)
    step("刷新页面后默认沿用项目参数快照：无请求参数覆盖、source=project、数值一致",
         ok6b, {"em_mode_default": em_default, "status": resp7.status,
                "source": ps7.get("source"), "version": ps7.get("version"),
                "fvc_increment": fvc7, "request_options": req7.get("options"), "screenshot": shot7})
    log["cases"]["save_and_reload_project_params"] = {
        "save_request_save_flag": req6.get("save_project_params"),
        "save_response_source": ps6.get("source"), "save_response_version": ps6.get("version"),
        "reload_em_mode_default": em_default, "reload_request_options": req7.get("options"),
        "reload_source": ps7.get("source"), "reload_version": ps7.get("version"),
        "reload_fvc_increment": fvc7, "screenshots": [shot6, shot7]}

    # ---------- 7) 生成复垦报告（Word/PDF 链接） ----------
    page.click("#v2-mr-report")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('复垦报告已生成')",
        timeout=30000)
    st8 = status_text()
    links_report = page.eval_on_selector_all(
        "#v2-mr-links a", "els => els.map(e => ({text: e.innerText, href: e.getAttribute('href')}))")
    shot8 = shot(page, "09_report_generated.png")
    rep_checks = []
    for ln in links_report:
        url = ln["href"] if ln["href"].startswith("http") else BASE + ln["href"]
        r = ctx.request.get(url)
        rep_checks.append({"label": ln["text"], "href": ln["href"], "status": r.status,
                           "bytes": len(r.body()) if r.status == 200 else 0})
    docx_text, docx_ok, pdf_ok = "", False, False
    for c in rep_checks:
        if c["status"] != 200:
            continue
        url = c["href"] if c["href"].startswith("http") else BASE + c["href"]
        raw = ctx.request.get(url).body()
        if c["label"].endswith("Word"):
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as zr:
                    xml = zr.read("word/document.xml").decode("utf-8", "ignore")
                docx_text = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml))
                c["text_has_version"] = ver_fixed in docx_text
                c["text_has_method_label"] = "固定端元" in docx_text and "0.05" in docx_text and "0.85" in docx_text
                c["text_has_fvc_value"] = "67.3177" in docx_text
                docx_ok = (c["bytes"] > 1500 and c["text_has_version"]
                           and c["text_has_method_label"] and c["text_has_fvc_value"])
            except Exception as e:
                c["parse_error"] = f"{type(e).__name__}: {e}"
        elif c["label"].endswith("PDF"):
            pdf_ok = c["bytes"] > 1000
    ok8 = ("复垦报告已生成" in st8 and str(ver_fixed) in st8
           and len(links_report) >= 2 and docx_ok and pdf_ok)
    step("页面生成复垦报告：Word/PDF 链接可下载，状态含参数版本",
         ok8, {"status_text": st8, "links": links_report, "downloads": rep_checks, "screenshot": shot8})
    log["cases"]["report_from_page"] = {
        "status_text": st8, "links": links_report, "downloads": rep_checks, "screenshot": shot8}

    # ---------- 8) 归档复垦成果（ZIP 含参数快照/复垦评价/报告） ----------
    page.click("#v2-mr-archive")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('复垦成果已归档')",
        timeout=30000)
    st9 = status_text()
    links_arc = page.eval_on_selector_all(
        "#v2-mr-links a", "els => els.map(e => ({text: e.innerText, href: e.getAttribute('href')}))")
    shot9 = shot(page, "10_archive_generated.png")
    arc_url = next((ln["href"] for ln in links_arc if "ZIP" in ln["text"]), None)
    arc_checks = {}
    if arc_url:
        u = arc_url if arc_url.startswith("http") else BASE + arc_url
        r = ctx.request.get(u)
        arc_checks["status"] = r.status
        arc_checks["bytes"] = len(r.body()) if r.status == 200 else 0
        if r.status == 200:
            with zipfile.ZipFile(io.BytesIO(r.body())) as z:
                names = z.namelist()
                arc_checks["entry_count"] = len(names)
                arc_checks["entries"] = names[:30]
                man_name = next((n for n in names if n.endswith("manifest.json")), None)
                aman = json.loads(z.read(man_name).decode("utf-8")) if man_name else {}
                meta = aman.get("meta") or {}
                arc_checks["meta_params_version"] = meta.get("params_version")
                arc_checks["meta_version_match"] = meta.get("params_version") == ver_fixed
                arc_checks["has_snapshot_entry"] = any(n.endswith(f"参数快照_{ver_fixed}.json") for n in names)
                arc_checks["has_reclamation_entry"] = any("复垦评价_" in n and n.endswith(".json") for n in names)
                arc_checks["has_report_docx"] = any(n.endswith(".docx") for n in names)
                arc_checks["has_report_pdf"] = any(n.endswith(".pdf") for n in names)
                rec_entry = next((n for n in names if "复垦评价_" in n and n.endswith(".json")), None)
                if rec_entry:
                    rj = json.loads(z.read(rec_entry).decode("utf-8"))
                    arc_checks["reclamation_version_match"] = (rj.get("params_snapshot") or {}).get("version") == ver_fixed
                    arc_checks["reclamation_fvc_value"] = ((rj.get("indicators") or {}).get("fvc_increment") or {}).get("value")
                    arc_checks["reclamation_value_match"] = abs(float(arc_checks["reclamation_fvc_value"] or 0) - 67.3177) <= 0.01
    ok9 = ("复垦成果已归档" in st9 and arc_url is not None
           and arc_checks.get("status") == 200 and arc_checks.get("meta_version_match") is True
           and arc_checks.get("has_snapshot_entry") is True and arc_checks.get("has_reclamation_entry") is True
           and arc_checks.get("has_report_docx") is True and arc_checks.get("has_report_pdf") is True
           and arc_checks.get("reclamation_version_match") is True
           and arc_checks.get("reclamation_value_match") is True)
    step("页面归档复垦成果：ZIP 含 参数快照/复垦评价/复垦报告，manifest 版本与数值一致",
         ok9, {"status_text": st9, "links": links_arc, "archive": arc_checks, "screenshot": shot9})
    log["cases"]["archive_from_page"] = {"status_text": st9, "links": links_arc,
                                          "archive": arc_checks, "screenshot": shot9}

    # ---------- 汇总 ----------
    n_eval = len(eval_requests)
    # 成功请求：项目快照、自动端元、显式固定、保存、刷新沿用（5 次）→ 共 5 次 POST；两次缺参被阻断不计数
    step("页面评价请求计数与异常检查（仅 5 次有效请求、无 4xx/5xx、无控制台错误）",
         n_eval == 5 and not bad_responses and not console_errors,
         {"evaluate_requests": n_eval, "bad_responses": bad_responses,
          "console_errors": console_errors})
    log["evaluate_requests"] = eval_requests
    log["bad_responses"] = bad_responses
    log["console_errors"] = console_errors
    log["ok"] = len(log["fail"]) == 0
    log["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    br.close()

with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(log, f, ensure_ascii=False, indent=2)
print("RESULT ok=%s steps=%d fail=%d" % (log["ok"], len(log["steps"]), len(log["fail"])))
