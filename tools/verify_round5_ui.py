# -*- coding: utf-8 -*-
"""第五轮 R4-02 真实页面复验：缺参阻断、正常分区、明确全区。

隔离副本 uishow_r5（端口 8902，_review_work/round5/ui_server_r5.py 启动），
浏览器 Edge headless（Playwright），全部通过产品页面原生控件操作。
输出：docs/e2e/ui_real_page_round5_20261216.json 与 docs/e2e/round5_ui_evidence/ 截图（相对路径）。
"""
import json
import os
import time
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8902"
ROOT = r"G:/rs_system/rs-system-optimized"
EVID = os.path.join(ROOT, "docs", "e2e", "round5_ui_evidence")
OUT_JSON = os.path.join(ROOT, "docs", "e2e", "ui_real_page_round5_20261216.json")
os.makedirs(EVID, exist_ok=True)


def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


log = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
       "mode": "native_page_controls_only", "steps": [], "cases": {}, "fail": []}


def step(name, ok, detail):
    log["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
    print(("OK  " if ok else "FAIL") + " " + name + " :: " + str(detail)[:300])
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
    page.on("dialog", lambda d: d.accept("页面验收员E"))
    page.on("console", lambda m: console_errors.append(m.text)
            if m.type == "error" and not str(m.text).startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    page.on("response", lambda r: bad_responses.append({"status": r.status, "url": r.url})
            if r.status >= 400 else None)
    page.on("request", lambda r: eval_requests.append({
        "method": r.method, "url": r.url, "body": r.post_data})
        if "/reclamation/evaluate" in r.url and r.method == "POST" else None)

    page.goto(BASE + "/", wait_until="networkidle", timeout=45000)
    page.click('button.tab[data-tab="miningv15"]')
    page.wait_for_function(
        "() => document.querySelectorAll('#v2-mr-before option').length >= 3", timeout=20000)
    page.locator("#v2-mr-eval").scroll_into_view_if_needed()
    shot_form = shot(page, "01_mining_reclamation_form.png")
    scene_opts = page.eval_on_selector_all(
        "#v2-mr-before option", "els => els.map(e => e.value)")
    step("进入矿山业务页，复垦表单与场景候选由页面原生加载",
         len(scene_opts) >= 3 and "SAMPLE_P1" in scene_opts,
         {"scene_options": scene_opts, "screenshot": shot_form})

    def set_common(before="SAMPLE_P1", current="SAMPLE_P4"):
        page.select_option("#v2-mr-before", before)
        page.select_option("#v2-mr-current", current)
        page.fill("#v2-mr-indices", "FVC,BSI")
        page.fill("#v2-mr-date", "2025-04-15")

    def status_text():
        return (page.inner_text("#v2-mr-status") or "").strip()

    # ---------- 用例 1：缺参（分区模式缺项目 / 缺分区）必须阻断且不发评价请求 ----------
    set_common()
    page.select_option("#v2-mr-scope", "zone")
    page.fill("#v2-mr-project", "")
    page.fill("#v2-mr-zone", "")
    page.fill("#v2-mr-parcel", "R-UI-MISS")
    n_before = len(eval_requests)
    page.click("#v2-mr-eval")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('项目编号')",
        timeout=8000)
    st_miss1 = status_text()
    shot_miss = shot(page, "02_missing_project_error.png")
    step("缺项目编号：页面原生校验阻断，未发出评价请求",
         "须填写项目编号" in st_miss1 and len(eval_requests) == n_before,
         {"status": st_miss1, "evaluate_requests": len(eval_requests),
          "screenshot": shot_miss})
    log["cases"]["missing_project"] = {"status": st_miss1, "request_sent": False,
                                       "screenshot": shot_miss}

    page.fill("#v2-mr-project", "P12c55b0e3f")
    page.fill("#v2-mr-zone", "")
    page.fill("#v2-mr-parcel", "")
    n_before = len(eval_requests)
    page.click("#v2-mr-eval")
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('分区编号')",
        timeout=8000)
    st_miss2 = status_text()
    step("缺分区编号：页面原生校验阻断，未发出评价请求",
         "须填写分区编号" in st_miss2 and len(eval_requests) == n_before,
         {"status": st_miss2, "evaluate_requests": len(eval_requests)})
    log["cases"]["missing_zone"] = {"status": st_miss2, "request_sent": False}

    # ---------- 用例 2：正常分区（显式 scope=zone） ----------
    page.select_option("#v2-mr-scope", "zone")
    page.fill("#v2-mr-project", "P12c55b0e3f")
    page.fill("#v2-mr-zone", "Zb3e58e0d90")
    page.fill("#v2-mr-parcel", "R-UI-ZONE")
    page.fill("#v2-mr-name", "页面验收-一号采坑")
    with page.expect_response(
            lambda r: "/reclamation/evaluate" in r.url and r.request.method == "POST",
            timeout=30000) as ri:
        page.click("#v2-mr-eval")
    resp = ri.value
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('复垦评价完成')",
        timeout=15000)
    body_req = json.loads(resp.request.post_data or "{}")
    dj = resp.json()
    table_zone = page.eval_on_selector_all(
        "#v2-mr-table tr", "els => els.map(e => e.innerText)")
    shot_zone = shot(page, "03_zone_success.png")
    ok_zone = (resp.status == 200 and body_req.get("scope") == "zone"
               and body_req.get("project_id") == "P12c55b0e3f"
               and body_req.get("zone_id") == "Zb3e58e0d90"
               and dj.get("scope_mode") == "zone"
               and resp.headers.get("x-rs-scope-mode") == "zone"
               and resp.headers.get("x-rs-scope-source") == "explicit"
               and dj.get("zone_mapping", {}).get("mask_pixels") == 256
               and dj.get("zone_mapping", {}).get("mapped") is True)
    step("正常分区：页面提交 scope=zone + 项目 + 分区，200 且 256 像元",
         ok_zone, {"status": resp.status, "request_body_subset": {
             k: body_req.get(k) for k in ("scope", "project_id", "zone_id", "parcel_id")},
             "scope_mode": dj.get("scope_mode"), "mask_pixels": dj.get("zone_mapping", {}).get("mask_pixels"),
             "fvc_increment": dj.get("indicators", {}).get("fvc_increment", {}).get("value"),
             "headers": {"X-RS-Scope-Mode": resp.headers.get("x-rs-scope-mode"),
                         "X-RS-Scope-Source": resp.headers.get("x-rs-scope-source"),
                         "X-RS-Scope-Mask-Pixels": resp.headers.get("x-rs-scope-mask-pixels")},
             "table_rows": table_zone, "screenshot": shot_zone})
    log["cases"]["zone_success"] = {
        "request": {k: body_req.get(k) for k in ("scope", "project_id", "zone_id", "parcel_id", "indices")},
        "status": resp.status, "scope_mode": dj.get("scope_mode"),
        "scope": dj.get("scope"), "mask_pixels": dj.get("zone_mapping", {}).get("mask_pixels"),
        "fvc_increment": dj.get("indicators", {}).get("fvc_increment", {}).get("value"),
        "headers": {"X-RS-Scope-Mode": resp.headers.get("x-rs-scope-mode"),
                    "X-RS-Scope-Source": resp.headers.get("x-rs-scope-source"),
                    "X-RS-Scope-Mask-Pixels": resp.headers.get("x-rs-scope-mask-pixels")},
        "table_rows": table_zone, "screenshot": shot_zone}

    # ---------- 用例 3：明确全区（scope=full） ----------
    page.select_option("#v2-mr-scope", "full")
    page.fill("#v2-mr-zone", "")
    page.fill("#v2-mr-parcel", "R-UI-FULL")
    with page.expect_response(
            lambda r: "/reclamation/evaluate" in r.url and r.request.method == "POST",
            timeout=30000) as ri2:
        page.click("#v2-mr-eval")
    resp2 = ri2.value
    page.wait_for_function(
        "() => (document.querySelector('#v2-mr-status')?.innerText || '').includes('复垦评价完成')",
        timeout=15000)
    body_req2 = json.loads(resp2.request.post_data or "{}")
    df = resp2.json()
    table_full = page.eval_on_selector_all(
        "#v2-mr-table tr", "els => els.map(e => e.innerText)")
    shot_full = shot(page, "04_full_success.png")
    ok_full = (resp2.status == 200 and body_req2.get("scope") == "full"
               and "zone_id" not in body_req2
               and df.get("scope_mode") == "full_extent"
               and resp2.headers.get("x-rs-scope-mode") == "full_extent"
               and resp2.headers.get("x-rs-scope-source") == "explicit"
               and df.get("zone_mapping", {}).get("explicit_full_extent") is True
               and df.get("indicators", {}).get("fvc_increment", {}).get("value") is not None)
    step("明确全区：页面主动选择 scope=full，200 且标注 explicit_full_extent",
         ok_full, {"status": resp2.status,
                   "request_body_subset": {k: body_req2.get(k) for k in ("scope", "project_id", "zone_id", "parcel_id")},
                   "scope_mode": df.get("scope_mode"), "scope": df.get("scope"),
                   "fvc_increment": df.get("indicators", {}).get("fvc_increment", {}).get("value"),
                   "headers": {"X-RS-Scope-Mode": resp2.headers.get("x-rs-scope-mode"),
                               "X-RS-Scope-Source": resp2.headers.get("x-rs-scope-source")},
                   "table_rows": table_full, "screenshot": shot_full})
    log["cases"]["full_success"] = {
        "request": {k: body_req2.get(k) for k in ("scope", "project_id", "zone_id", "parcel_id", "indices")},
        "status": resp2.status, "scope_mode": df.get("scope_mode"), "scope": df.get("scope"),
        "fvc_increment": df.get("indicators", {}).get("fvc_increment", {}).get("value"),
        "headers": {"X-RS-Scope-Mode": resp2.headers.get("x-rs-scope-mode"),
                    "X-RS-Scope-Source": resp2.headers.get("x-rs-scope-source")},
        "table_rows": table_full, "screenshot": shot_full}

    # 汇总
    n_eval = len(eval_requests)
    step("页面评价请求计数与异常检查", n_eval == 2 and not bad_responses and not console_errors,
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
