# -*- coding: utf-8 -*-
"""第四轮 R3-04 真实页面补证：使用产品原生控件选择两版确认报告并下载 FVC。

隔离副本 uishow_r4（端口 8901，_review_work/round4/ui_server_r4.py 启动），
浏览器为 Edge headless（Playwright）。
操作全部通过产品页面原生控件完成：
  1) 打开“流程与报告”页签 → 报告（待复核/确认版）表格；
  2) 点击第 1 版确认报告行的“查看”按钮 → 页面出现“报告成果下载”原生按钮；
  3) 点击“下载 FVC 原始 GeoTIFF”原生链接，由浏览器真实下载；
  4) 对第 2 版确认报告重复上述操作；
  5) 比对两版下载文件 SHA-256、运行编号、清单摘要，并落盘脱敏文件/清单/截图。
所有证据路径均使用相对仓库根目录的相对路径，不引用临时工作目录。
"""
import hashlib
import json
import os
import time
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8901"
ROOT = r"G:/rs_system/rs-system-optimized"
EVID = os.path.join(ROOT, "docs", "e2e", "round4_ui_evidence")
OUT_JSON = os.path.join(ROOT, "docs", "e2e", "ui_real_page_round4_20261216.json")
os.makedirs(EVID, exist_ok=True)


def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


log = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
       "mode": "native_page_controls_only", "steps": [], "versions": [],
       "checks": [], "fail": []}


def step(name, ok, detail):
    log["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
    print(("OK  " if ok else "FAIL") + " " + name + " :: " + str(detail)[:400])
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
    ctx = br.new_context(viewport={"width": 1500, "height": 1000},
                         accept_downloads=True)
    page = ctx.new_page()
    bad_responses, console_errors = [], []
    expected_probe = {"on": False}
    page.on("dialog", lambda d: d.accept("页面验收员D"))
    page.on("console", lambda m: console_errors.append(m.text)
            if m.type == "error" and not str(m.text).startswith("Failed to load resource")
            and not expected_probe["on"] else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    page.on("response", lambda r: bad_responses.append({"status": r.status, "url": r.url})
            if r.status >= 400 and not expected_probe["on"] else None)

    page.goto(BASE + "/", wait_until="networkidle", timeout=45000)
    page.click('button.tab[data-tab="flow"]')
    page.wait_for_function(
        "() => document.querySelectorAll('#v2-r-table tr').length >= 3", timeout=20000)
    page.locator("#v2-r-table").scroll_into_view_if_needed()
    shot_main = shot(page, "01_report_list.png")

    rows_text = page.eval_on_selector_all(
        "#v2-r-table tr",
        "els => els.map(e => Array.from(e.children).map(c => c.innerText.trim()))")
    body_rows = rows_text[1:]
    apr = [r for r in body_rows if len(r) >= 4 and "2025-04" in r[1] and "已确认" in r[3]]
    step("报告页原生表格显示 2025-04 两版已确认报告",
         len(apr) >= 2 and any("第 1 版" in r[2] for r in apr)
         and any("第 2 版" in r[2] for r in apr),
         {"apr_rows": apr, "head": rows_text[0]})

    target_versions = []
    for ver in (1, 2):
        row = page.locator("#v2-r-table tr").filter(
            has_text=f"第 {ver} 版").filter(has_text="2025-04").first
        btn = row.locator('button[data-v2-act="r-open"]')
        rid = btn.get_attribute("data-id") or ""
        btn.click()
        page.wait_for_selector("#v2-r-detail", state="visible", timeout=10000)
        page.wait_for_function(
            "(v) => (document.querySelector('#v2-r-detail-title')?.innerText || '').includes('第 ' + v + ' 版')",
            arg=ver, timeout=10000)
        page.locator("#v2-r-detail").scroll_into_view_if_needed()
        # 原生结果下载按钮：每个指数应有原始/分类/预览三个按钮
        fvc_orig = page.locator(
            '#v2-r-detail-actions a[data-v2-act="r-dl"]'
            '[data-index="FVC"][data-kind="original"]')
        fvc_cls = page.locator(
            '#v2-r-detail-actions a[data-v2-act="r-dl"]'
            '[data-index="FVC"][data-kind="class"]')
        fvc_prev = page.locator(
            '#v2-r-detail-actions a[data-v2-act="r-dl"]'
            '[data-index="FVC"][data-kind="preview"]')
        n_btns = page.locator('#v2-r-detail-actions a[data-v2-act="r-dl"]').count()
        href = fvc_orig.get_attribute("href") or ""
        step(f"第 {ver} 版报告详情出现原生 FVC 下载按钮",
             fvc_orig.count() == 1 and fvc_cls.count() == 1 and fvc_prev.count() == 1
             and n_btns >= 9 and "/api/download-result/SAMPLE_P4/FVC" in href
             and "run_id=" in href and "kind=" not in href,
             {"report_id": rid, "href": href, "native_download_buttons": n_btns})
        shot_detail = shot(page, f"0{ver + 1}_report_v{ver}_detail.png")

        detail = page.evaluate("""async (rid) => {
            const r = await fetch('/api/reports/' + encodeURIComponent(rid));
            const d = await r.json();
            const fvc = ((d.payload || {}).indices || {}).FVC || {};
            return {status: r.status, report_id: d.report_id, version: d.version,
                    report_status: d.status, confirmed_by: d.confirmed_by,
                    run_id: d.created_by_run || (d.payload || {}).run_id,
                    fvc: fvc};
        }""", rid)
        fvc = detail.get("fvc") or {}
        rid_ok = bool(fvc.get("run_id")) and f"run_id={fvc['run_id']}" in href

        # 真实点击产品原生下载按钮（a[download] href 由页面渲染，未注入临时链接）
        out_name = f"v{ver}_FVC.tif"
        out_path = os.path.join(EVID, out_name)
        with page.expect_download(timeout=30000) as dl_info:
            fvc_orig.click()
        dl = dl_info.value
        dl.save_as(out_path)
        got = open(out_path, "rb").read()
        dl_sha = hashlib.sha256(got).hexdigest()
        suggested = dl.suggested_filename

        # 从该版本不可变目录读取清单并落盘脱敏摘录（仅相对名/大小/SHA-256）
        vdir = fvc.get("version_dir") or ""
        mf = json.load(open(os.path.join(vdir, "manifest.json"), encoding="utf-8"))
        files_ex = [{"rel": x.get("rel"), "bytes": x.get("size"),
                     "sha256": x.get("sha256")}
                    for x in (mf.get("manifest") or {}).get("files") or []]
        man_entry = next((x for x in files_ex if x["rel"] == "FVC.tif"), {})
        excerpt = {
            "run_id": mf.get("run_id"), "project_id": mf.get("project_id"),
            "scene_id": mf.get("scene_id"), "index": mf.get("index"),
            "report_id": rid, "report_version": detail.get("version"),
            "manifest_digest": mf.get("digest"), "files": files_ex,
        }
        excerpt_name = f"v{ver}_manifest_excerpt.json"
        excerpt_path = os.path.join(EVID, excerpt_name)
        with open(excerpt_path, "w", encoding="utf-8") as f:
            json.dump(excerpt, f, ensure_ascii=False, indent=2)

        ok_dl = (len(got) > 1000 and rid_ok
                 and dl_sha == man_entry.get("sha256")
                 and fvc.get("manifest_digest") == mf.get("digest"))
        step(f"第 {ver} 版经页面原生按钮下载 FVC 成功且与不可变清单一致",
             ok_dl,
             {"report_id": rid, "run_id": fvc.get("run_id"),
              "href": href, "suggested_filename": suggested,
              "bytes": len(got), "sha256": dl_sha,
              "manifest_sha256": man_entry.get("sha256"),
              "manifest_digest": mf.get("digest"),
              "saved_as": rel(out_path), "manifest_excerpt": rel(excerpt_path)})
        target_versions.append({
            "report_id": rid, "version": detail.get("version"),
            "status": detail.get("report_status"),
            "confirmed_by": detail.get("confirmed_by"),
            "run_id": fvc.get("run_id"), "scene_id": fvc.get("scene_id"),
            "index": "FVC", "download_href": href,
            "bytes": len(got), "sha256": dl_sha,
            "suggested_filename": suggested,
            "manifest_sha256": man_entry.get("sha256"),
            "manifest_digest": mf.get("digest"),
            "file": rel(out_path),
            "manifest_excerpt": rel(excerpt_path),
            "detail_screenshot": shot_detail,
            "stats": fvc.get("stats"),
        })

    if len(target_versions) == 2:
        v1, v2 = target_versions
        step("两版确认报告下载的 FVC 为不同批次成果",
             v1["sha256"] != v2["sha256"] and v1["run_id"] != v2["run_id"]
             and v1["report_id"] != v2["report_id"],
             {"v1": {"run_id": v1["run_id"], "sha256": v1["sha256"],
                     "mean": (v1.get("stats") or {}).get("mean")},
              "v2": {"run_id": v2["run_id"], "sha256": v2["sha256"],
                     "mean": (v2.get("stats") or {}).get("mean")}})
        log["summary"] = {
            "reports": [{"report_id": v["report_id"], "version": v["version"],
                         "run_id": v["run_id"], "file": v["file"],
                         "sha256": v["sha256"]} for v in target_versions],
            "screenshot_report_list": shot_main,
        }

    # 预期探针：不存在版本返回 404/410（仅页面 fetch 读取状态，不作下载）
    expected_probe["on"] = True
    miss = page.evaluate("""async () => {
        const r = await fetch('/api/download-result/SAMPLE_P4/FVC?run_id=page_nonexistent_r4');
        return {status: r.status, text: (await r.text()).slice(0, 160)};
    }""")
    expected_probe["on"] = False
    step("页面请求不存在版本返回 404/410", miss.get("status") in (404, 410), miss)
    step("全程无异常请求（4xx/5xx）与页面脚本错误",
         len(bad_responses) == 0 and len(console_errors) == 0,
         {"bad_responses": bad_responses[:10], "console_errors": console_errors[:10]})

    log["versions"] = target_versions
    log["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    log["ok"] = len(log["fail"]) == 0
    br.close()

with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(log, f, ensure_ascii=False, indent=2)
print("RESULT ok=%s steps=%d fail=%d" % (log["ok"], len(log["steps"]), len(log["fail"])))
raise SystemExit(0 if log["ok"] else 1)
