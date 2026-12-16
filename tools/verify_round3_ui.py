# -*- coding: utf-8 -*-
"""第三轮（V2.2 独立复验）真实页面复验：同景同指标两批次确认版下载与摘要比对。

隔离副本（uishow_r3，端口 8899，由 _review_work/round3/ui_server_r3.py 启动）：
- 页面「流程与报告」列表应同时显示 2025-04 第 1 版（原范围）与第 2 版（缩小范围重算）已确认；
- 从页面内读取两份确认报告记录里的 download_url（应绑定各自 run_id）；
- 浏览器真实触发下载两份 FVC 成果，逐个计算 SHA-256 与各自运行不可变目录内文件/清单摘要比对；
- 校验两版摘要不同、缺失版本号下载返回 404。
证据：docs/e2e/ui_real_page_round3_20261216.json + docs/e2e/ui_shots_round3_20261216/。
"""
import hashlib
import json
import os
import time
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8899"
ROOT = r"G:/rs_system/rs-system-optimized"
SHOTS = os.path.join(ROOT, "docs", "e2e", "ui_shots_round3_20261216")
OUT_JSON = os.path.join(ROOT, "docs", "e2e", "ui_real_page_round3_20261216.json")
os.makedirs(SHOTS, exist_ok=True)

log = {"base": BASE, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
       "steps": [], "versions": [], "checks": [], "fail": []}


def step(name, ok, detail):
    log["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
    print(("OK  " if ok else "FAIL") + " " + name + " :: " + str(detail)[:400])
    if not ok:
        log["fail"].append({"step": name, "detail": detail})


def shot(page, name):
    path = os.path.join(SHOTS, name)
    page.screenshot(path=path, full_page=False)
    return os.path.relpath(path, ROOT).replace("\\", "/")


# 等待隔离服务就绪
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
    bad_responses, console_errors = [], []
    expected_probe = {"on": False}
    page.on("dialog", lambda d: d.accept("页面验收员C"))
    # 资源 404 由 bad_responses（真实 HTTP 响应）判定；console 只收集脚本级错误，
    # 避免 Chrome 对预期探针 404 自动打印的 "Failed to load resource" 误报。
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
    shot(page, "01_flow_report_list.png")
    rows = page.eval_on_selector_all(
        "#v2-r-table tr",
        "els => els.map(e => Array.from(e.children).map(c => c.innerText.trim()))")
    body_rows = rows[1:]
    apr_rows = [r for r in body_rows if len(r) >= 4 and "2025-04" in r[1]]
    confirmed = [r for r in apr_rows if "已确认" in r[3]]
    step("流程与报告页显示 2025-04 两版已确认报告",
         len(apr_rows) >= 2 and len(confirmed) >= 2
         and any("第 1 版" in r[2] for r in apr_rows)
         and any("第 2 版" in r[2] for r in apr_rows),
         {"apr_rows": apr_rows, "head": rows[0]})

    # 页面内读取报告列表（走真实浏览器同源请求）
    reports = page.evaluate("""async () => {
        const r = await fetch('/api/reports?period=2025-04');
        const d = await r.json();
        return (d.items || []).map(x => ({report_id: x.report_id, version: x.version,
            status: x.status, confirmed_by: x.confirmed_by, created_by_run: x.created_by_run}));
    }""")
    reports = sorted(reports, key=lambda x: int(x.get("version") or 0))
    step("页面读取到两版确认记录", len(reports) >= 2
         and all(x.get("status") == "confirmed" for x in reports[:2]),
         reports[:3])

    versions = []
    for rep in reports[:2]:
        rid = rep["report_id"]
        detail = page.evaluate("""async (rid) => {
            const r = await fetch('/api/reports/' + encodeURIComponent(rid));
            const d = await r.json();
            return {status: r.status, report_id: d.report_id, version: d.version,
                    status_text: d.status, confirmed_by: d.confirmed_by,
                    run_id: d.created_by_run,
                    fvc: ((d.payload || {}).indices || {}).FVC || null};
        }""", rid)
        fvc = detail.get("fvc") or {}
        url = fvc.get("download_url") or ""
        step(f"第 {detail.get('version')} 版下载链接绑定本版运行号",
             detail.get("status") == 200 and detail.get("version") == rep.get("version")
             and bool(url) and ("run_id=" + str(fvc.get("run_id") or "")) in url
             and "SAMPLE_P4" in url and "/FVC" in url,
             {"report_id": rid, "run_id": fvc.get("run_id"), "download_url": url})

        # 浏览器真实下载（a[download] 点击，走 Content-Disposition 附件）
        with page.expect_download(timeout=30000) as dl_info:
            page.evaluate("""(url) => {
                const a = document.createElement('a');
                a.href = url; a.download = ''; a.style.display = 'none';
                document.body.appendChild(a); a.click(); a.remove();
            }""", url)
        dl = dl_info.value
        dl_path = dl.path()
        with open(dl_path, "rb") as f:
            got = f.read()
        dl_sha = hashlib.sha256(got).hexdigest()
        suggested = dl.suggested_filename

        # 在浏览器内再取一次并计算 SHA-256（与下载文件互证）
        js_hash = page.evaluate("""async (url) => {
            const r = await fetch(url);
            const buf = await r.arrayBuffer();
            const h = await crypto.subtle.digest('SHA-256', buf);
            const hex = Array.from(new Uint8Array(h)).map(b => b.toString(16).padStart(2, '0')).join('');
            return {status: r.status, bytes: buf.byteLength, sha256: hex};
        }""", url)

        # 与服务端不可变运行目录（version_dir）内实际文件摘要比对
        vdir = fvc.get("version_dir") or ""
        tif = fvc.get("tif") or ""
        local_file = os.path.join(vdir, os.path.basename(tif)) if vdir and tif else ""
        local_sha = ""
        if local_file and os.path.isfile(local_file):
            with open(local_file, "rb") as f:
                local_sha = hashlib.sha256(f.read()).hexdigest()
        manifest_ok = False
        mpath = os.path.join(vdir, "manifest.json") if vdir else ""
        if mpath and os.path.isfile(mpath):
            m = json.load(open(mpath, encoding="utf-8"))
            files = ((m.get("manifest") or {}).get("files")
                     or m.get("files") or m.get("artifacts") or [])
            base = os.path.basename(tif)
            for it in files if isinstance(files, list) else []:
                if isinstance(it, dict) and os.path.basename(str(it.get("path") or "")) == base:
                    manifest_ok = (str(it.get("sha256") or "") == dl_sha)
        ok = (len(got) > 1000 and dl_sha == js_hash.get("sha256")
              and js_hash.get("bytes") == len(got)
              and dl_sha == local_sha and local_sha != "")
        step(f"第 {detail.get('version')} 版浏览器下载摘要与本版不可变目录一致",
             ok, {"report_id": rid, "run_id": fvc.get("run_id"),
                  "download_url": url, "suggested_filename": suggested,
                  "bytes": len(got), "download_sha256": dl_sha,
                  "browser_fetch_sha256": js_hash.get("sha256"),
                  "local_version_sha256": local_sha,
                  "manifest_entry_match": manifest_ok,
                  "version_dir": vdir})
        versions.append({
            "report_id": rid, "version": detail.get("version"),
            "status": detail.get("status_text"), "confirmed_by": detail.get("confirmed_by"),
            "run_id": fvc.get("run_id"), "download_url": url,
            "scene_id": fvc.get("scene_id"), "index": "FVC",
            "bytes": len(got), "sha256": dl_sha,
            "browser_fetch_sha256": js_hash.get("sha256"),
            "local_version_sha256": local_sha,
            "manifest_entry_match": manifest_ok,
            "stats": fvc.get("stats"),
            "manifest_digest": fvc.get("manifest_digest"),
            "version_dir": vdir,
        })

    if len(versions) >= 2:
        v1, v2 = versions[0], versions[1]
        step("两版同景同指标摘要不同（确为不同批次成果）",
             v1["sha256"] != v2["sha256"] and v1["run_id"] != v2["run_id"],
             {"v1": {"run_id": v1["run_id"], "sha256": v1["sha256"], "mean": (v1["stats"] or {}).get("mean")},
              "v2": {"run_id": v2["run_id"], "sha256": v2["sha256"], "mean": (v2["stats"] or {}).get("mean")}})
        step("两版统计摘要随各自版本可读",
             isinstance(v1.get("stats"), dict) and isinstance(v2.get("stats"), dict),
             {"v1_mean": (v1.get("stats") or {}).get("mean"),
              "v2_mean": (v2.get("stats") or {}).get("mean")})

    # 页面内请求不存在的版本号 -> 应 404/410（预期探针，不计入异常请求）
    expected_probe["on"] = True
    miss = page.evaluate("""async () => {
        const r = await fetch('/api/download-result/SAMPLE_P4/FVC?run_id=page_nonexistent_batch_0001');
        return {status: r.status, text: (await r.text()).slice(0, 200)};
    }""")
    expected_probe["on"] = False
    step("页面请求不存在版本号返回 404/410", miss.get("status") in (404, 410), miss)
    step("全程无异常请求（4xx/5xx）与页面脚本错误",
         len(bad_responses) == 0 and len(console_errors) == 0,
         {"bad_responses": bad_responses[:10], "console_errors": console_errors[:10]})

    log["versions"] = versions
    log["report_rows"] = apr_rows
    log["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    log["ok"] = len(log["fail"]) == 0
    br.close()

with open(OUT_JSON, "w", encoding="utf-8") as f:
    json.dump(log, f, ensure_ascii=False, indent=2)
print("RESULT ok=%s steps=%d fail=%d" % (log["ok"], len(log["steps"]), len(log["fail"])))
raise SystemExit(0 if log["ok"] else 1)
