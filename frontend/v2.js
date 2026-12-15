/* RS-System V2.0 前端工作台
   覆盖：项目管理（M01）、智能选景（M02）、监测模板（M04-04）、
   批处理（M04-05）、流程与报告（M09）、升级维护（V2.0 迁移/回退）。
   复用 app.js 暴露的 apiFetch / readJson / escH 等全局工具，不重复实现。 */
(function () {
  "use strict";

  const q = (s, r = document) => r.querySelector(s);
  const qa = (s, r = document) => Array.from(r.querySelectorAll(s));

  async function api(path, opts = {}) {
    const o = { ...opts };
    if (o.body && typeof o.body !== "string" && !(o.body instanceof FormData)) {
      o.body = JSON.stringify(o.body);
      o.headers = { "Content-Type": "application/json", ...(o.headers || {}) };
    }
    const r = await apiFetch(path, o);
    const d = await readJson(r);
    if (!r.ok) {
      const msg = (d && (d.detail || d.message)) || r.statusText || ("HTTP " + r.status);
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return d;
  }

  function setStatus(sel, msg, isErr) {
    const el = typeof sel === "string" ? q(sel) : sel;
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("err", !!isErr);
  }

  function fmt(v) {
    if (v == null) return "—";
    if (typeof v === "number") return Math.round(v * 1000) / 1000;
    return String(v);
  }

  function pill(text, cls) {
    return `<span class="v2-pill ${escH(cls || "")}">${escH(text ?? "")}</span>`;
  }

  function table(el, cols, rows, emptyText) {
    if (!el) return;
    const head = "<thead><tr>" + cols.map((c) => `<th>${escH(c.t)}</th>`).join("") + "</tr></thead>";
    const body = (rows || []).map((row) => "<tr>" + cols.map((c) => {
      const v = c.r ? c.r(row) : row[c.k];
      return `<td>${c.h ? c.h(row) : escH(fmt(v))}</td>`;
    }).join("") + "</tr>").join("");
    el.innerHTML = head + "<tbody>" + (body || `<tr><td colspan="${cols.length}" class="hint">${escH(emptyText || "暂无数据")}</td></tr>`) + "</tbody>";
  }

  function safeJson(text, fallback) {
    const s = String(text || "").trim();
    if (!s) return fallback;
    return JSON.parse(s);
  }

  /* ================= 项目管理（M01） ================= */
  const PROJ = { list: [], activeId: null, current: null };

  async function loadProjects() {
    const d = await api("/api/projects");
    PROJ.list = d.items || [];
    PROJ.activeId = d.active_project_id;
    if (!PROJ.current || !PROJ.list.some((p) => p.project_id === PROJ.current)) {
      PROJ.current = PROJ.activeId || (PROJ.list[0] && PROJ.list[0].project_id) || null;
    }
    renderProjects();
    if (PROJ.current) await loadProjectDetail(PROJ.current);
  }

  function renderProjects() {
    const cols = [
      { t: "矿名", k: "name" },
      { t: "编号", k: "number" },
      { t: "矿种", k: "mineral" },
      { t: "坐标系", k: "crs" },
      { t: "周期", k: "cycle" },
      { t: "状态", r: (p) => p.project_id === PROJ.activeId
          ? pill("当前", "ok") : (p.archived ? pill("已归档", "warn") : pill("正常", "")) },
      { t: "操作", r: (p) => {
        const id = escH(p.project_id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="p-open" data-id="${id}">查看</button>
          <button class="btn small ghost" data-v2-act="p-switch" data-id="${id}">切换</button>
          <button class="btn small ghost" data-v2-act="p-copy" data-id="${id}">复制</button>
          <button class="btn small ghost" data-v2-act="p-archive" data-id="${id}">归档</button>
          <button class="btn small ghost" data-v2-act="p-restore" data-id="${id}">恢复</button>
          <button class="btn small ghost" data-v2-act="p-delete" data-id="${id}">删除</button>
        </div>`;
      } },
    ];
    table(q("#v2-p-table"), cols, PROJ.list, "暂无项目，请先创建");
  }

  async function loadProjectDetail(projectId) {
    const d = await api(`/api/projects/${encodeURIComponent(projectId)}/summary`);
    const proj = d.project || {};
    q("#v2-p-current").textContent = `${proj.name || ""}（${proj.number || ""}）${d.active ? " · 当前项目" : ""}`;
    const kvs = [
      ["边界总数", d.boundaries], ["分区总数", d.zones],
      ["近似范围数", d.approximate_count], ["关联场景", d.scenes],
      ["关联任务", d.tasks != null ? d.tasks : "—"],
      ["边界分类", Object.entries(d.boundary_by_kind || {}).map(([k, v]) => `${k}:${v}`).join(" / ") || "—"],
      ["分区分类", Object.entries(d.zone_by_type || {}).filter(([, v]) => v).map(([k, v]) => `${k}:${v}`).join(" / ") || "—"],
    ];
    q("#v2-p-summary").innerHTML = kvs.map(([k, v]) =>
      `<div class="v2-kv"><b>${escH(k)}</b><span>${escH(fmt(v))}</span></div>`).join("");

    const [bd, zn] = await Promise.all([
      api(`/api/projects/${encodeURIComponent(projectId)}/boundaries`),
      api(`/api/projects/${encodeURIComponent(projectId)}/zones`),
    ]);
    const bsel = q("#v2-b-kind");
    const curKind = bsel.value;
    bsel.innerHTML = (bd.kinds || []).map((k) => `<option value="${escH(k)}">${escH(k)}</option>`).join("");
    if (curKind && (bd.kinds || []).includes(curKind)) bsel.value = curKind;
    const zsel = q("#v2-z-type");
    const curType = zsel.value;
    zsel.innerHTML = (zn.types || []).map((t) => `<option value="${escH(t)}">${escH(t)}</option>`).join("");
    if (curType && (zn.types || []).includes(curType)) zsel.value = curType;

    table(q("#v2-b-table"), [
      { t: "类型", k: "kind" }, { t: "名称", k: "name" },
      { t: "版本", k: "version" },
      { t: "面积 km²", r: (b) => fmt(b.area_km2) },
      { t: "近似", r: (b) => b.approximate ? pill("近似", "warn") : "否" },
      { t: "生效日期", k: "effective_date" },
      { t: "ID", k: "boundary_id" },
    ], bd.items || [], "暂无边界，请导入或粘贴 GeoJSON");

    table(q("#v2-z-table"), [
      { t: "类型", k: "type" }, { t: "名称", k: "name" },
      { t: "版本", k: "version" },
      { t: "面积 km²", r: (z) => fmt(z.area_km2) },
      { t: "近似", r: (z) => z.approximate ? pill("近似", "warn") : "否" },
      { t: "生效日期", k: "effective_date" },
      { t: "分区 ID", k: "zone_id" },
    ], zn.items || [], "暂无分区");
  }

  async function initProjects() {
    try { await loadProjects(); } catch (e) { setStatus("#v2-p-status", e.message, true); }
  }

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act;
    const id = btn.dataset.id;
    try {
      if (act === "p-create") return;
      if (act === "p-open") { PROJ.current = id; await loadProjectDetail(id); return; }
      if (act === "p-switch") {
        await api(`/api/projects/${encodeURIComponent(id)}/switch`, { method: "POST" });
        PROJ.current = id; await loadProjects();
        setStatus("#v2-p-status", "已切换当前项目");
        return;
      }
      if (act === "p-copy") {
        const number = prompt("复制项目：新编号（必填，唯一）");
        if (!number) return;
        const name = prompt("新项目名称（可留空）") || undefined;
        await api(`/api/projects/${encodeURIComponent(id)}/copy`, { method: "POST", body: { number, name } });
        await loadProjects();
        setStatus("#v2-p-status", "已复制项目（边界/分区不复制）");
        return;
      }
      if (act === "p-archive") {
        await api(`/api/projects/${encodeURIComponent(id)}/archive`, { method: "POST" });
        await loadProjects(); setStatus("#v2-p-status", "已归档");
        return;
      }
      if (act === "p-restore") {
        await api(`/api/projects/${encodeURIComponent(id)}/restore`, { method: "POST" });
        await loadProjects(); setStatus("#v2-p-status", "已恢复");
        return;
      }
      if (act === "p-delete") {
        const imp = await api(`/api/projects/${encodeURIComponent(id)}/impact`);
        const ok = confirm(`删除项目将影响：边界 ${imp.boundaries} 个、分区 ${imp.zones} 个。\n${imp.note || ""}\n\n确认删除？`);
        if (!ok) return;
        await api(`/api/projects/${encodeURIComponent(id)}`, { method: "DELETE" });
        if (PROJ.current === id) PROJ.current = null;
        await loadProjects(); setStatus("#v2-p-status", "已删除项目条目");
      }
    } catch (e) { setStatus("#v2-p-status", e.message, true); }
  });

  q("#v2-p-create") && q("#v2-p-create").addEventListener("click", async () => {
    try {
      await api("/api/projects", { method: "POST", body: {
        name: q("#v2-p-name").value.trim(),
        number: q("#v2-p-number").value.trim(),
        mineral: q("#v2-p-mineral").value.trim() || undefined,
        crs: q("#v2-p-crs").value.trim() || undefined,
        timezone: q("#v2-p-tz").value.trim() || undefined,
        cycle: q("#v2-p-cycle").value.trim() || undefined,
      } });
      setStatus("#v2-p-status", "项目已创建");
      q("#v2-p-name").value = ""; q("#v2-p-number").value = "";
      await loadProjects();
    } catch (e) { setStatus("#v2-p-status", e.message, true); }
  });

  q("#v2-b-add") && q("#v2-b-add").addEventListener("click", async () => {
    if (!PROJ.current) { setStatus("#v2-b-status", "请先选择项目", true); return; }
    const f = q("#v2-b-file").files && q("#v2-b-file").files[0];
    if (!f) { setStatus("#v2-b-status", "请选择边界文件（SHP/ZIP/GeoJSON/KML）", true); return; }
    try {
      const fd = new FormData();
      fd.append("file", f);
      const kind = q("#v2-b-kind").value;
      const name = q("#v2-b-name").value.trim();
      const url = `/api/projects/${encodeURIComponent(PROJ.current)}/boundaries/import?kind=${encodeURIComponent(kind)}`
        + (name ? `&name=${encodeURIComponent(name)}` : "");
      await api(url, { method: "POST", body: fd });
      setStatus("#v2-b-status", "边界已导入");
      q("#v2-b-file").value = "";
      await loadProjectDetail(PROJ.current);
    } catch (e) { setStatus("#v2-b-status", e.message, true); }
  });

  q("#v2-b-add-inline") && q("#v2-b-add-inline").addEventListener("click", async () => {
    if (!PROJ.current) { setStatus("#v2-b-status", "请先选择项目", true); return; }
    try {
      const geojson = safeJson(q("#v2-b-geojson").value, null);
      if (!geojson) throw new Error("请粘贴 GeoJSON");
      await api(`/api/projects/${encodeURIComponent(PROJ.current)}/boundaries`, { method: "POST", body: {
        kind: q("#v2-b-kind").value,
        name: q("#v2-b-name").value.trim() || undefined,
        geojson, crs: "EPSG:4326",
      } });
      setStatus("#v2-b-status", "边界已添加");
      await loadProjectDetail(PROJ.current);
    } catch (e) { setStatus("#v2-b-status", e.message, true); }
  });

  q("#v2-z-add") && q("#v2-z-add").addEventListener("click", async () => {
    if (!PROJ.current) { setStatus("#v2-z-status", "请先选择项目", true); return; }
    try {
      const geojson = safeJson(q("#v2-z-geojson").value, null);
      if (!geojson) throw new Error("请粘贴分区 GeoJSON");
      await api(`/api/projects/${encodeURIComponent(PROJ.current)}/zones`, { method: "POST", body: {
        type: q("#v2-z-type").value,
        name: q("#v2-z-name").value.trim() || undefined,
        geojson, crs: "EPSG:4326",
      } });
      setStatus("#v2-z-status", "分区已添加");
      await loadProjectDetail(PROJ.current);
    } catch (e) { setStatus("#v2-z-status", e.message, true); }
  });

  /* ================= 智能选景（M02） ================= */
  const SEL = { cfg: null, labels: {}, view: null };

  async function loadSelection() {
    const d = await api("/api/selection/config");
    SEL.cfg = d.config || {};
    SEL.labels = d.labels || {};
    renderSelectionConfig();
    const ov = await api("/api/selection/overrides");
    renderOverrides(ov);
  }

  function renderSelectionConfig() {
    const wrap = q("#v2-s-weights");
    if (!wrap) return;
    const w = SEL.cfg.weights || {};
    wrap.innerHTML = Object.keys(SEL.labels).map((k) =>
      `<label>${escH(SEL.labels[k])} 权重 <input type="number" step="0.1" min="0" data-v2-w="${escH(k)}" value="${escH(w[k] ?? "")}"></label>`
    ).join("");
    q("#v2-s-topic").value = SEL.cfg.topic || "ndvi";
    q("#v2-s-date-tol").value = SEL.cfg.date_tolerance_days ?? 30;
    q("#v2-s-pheno").value = SEL.cfg.phenology_window_days ?? 45;
    q("#v2-s-cov").value = SEL.cfg.min_coverage ?? 80;
  }

  function renderOverrides(ov) {
    const cur = (ov && ov.current) || [];
    table(q("#v2-o-table"), [
      { t: "产品编号", k: "product_id" }, { t: "名次", k: "rank" },
      { t: "理由", k: "reason" }, { t: "操作者", k: "operator" }, { t: "日期", k: "ts" },
    ], cur, "暂无人工指定记录");
  }

  function selectionCandidates() {
    let arr = safeJson(q("#v2-s-cands").value, []);
    if (!Array.isArray(arr)) throw new Error("候选必须是 JSON 数组");
    return arr;
  }

  function renderSelectionRows(rows, rejected) {
    const items = (rows || []).map((r) => ({
      product_id: r.product_id,
      total: r.total,
      reject: (r.reject_reasons || []).join("；"),
      verified: r.quality_verified ? "是" : "否",
      per: Object.entries(r.per_item || {}).map(([k, v]) =>
        `${v.label || k} ${v.score == null ? "未知" : v.score}`).join(" / "),
      note: (r.notes || []).join("；"),
      _raw: r,
    }));
    const rej = (rejected || []).map((x) => ({
      product_id: (x.candidate || {}).product_id,
      total: null, reject: x.reason || "", verified: "", per: "", note: "预筛拒绝", _raw: x,
    }));
    table(q("#v2-s-table"), [
      { t: "产品编号", k: "product_id" }, { t: "总分", k: "total" },
      { t: "硬条件拒绝", k: "reject" }, { t: "质量已核实", k: "verified" },
      { t: "逐项得分", k: "per" }, { t: "备注", k: "note" },
    ], items.concat(rej), "暂无结果");
  }

  q("#v2-s-save") && q("#v2-s-save").addEventListener("click", async () => {
    try {
      const weights = {};
      qa("[data-v2-w]").forEach((inp) => { weights[inp.dataset.v2w] = Number(inp.value); });
      await api("/api/selection/config", { method: "PUT", body: {
        weights,
        topic: q("#v2-s-topic").value,
        date_tolerance_days: Number(q("#v2-s-date-tol").value),
        phenology_window_days: Number(q("#v2-s-pheno").value),
        min_coverage: Number(q("#v2-s-cov").value),
      } });
      setStatus("#v2-s-status", "评分配置已保存");
      await loadSelection();
    } catch (e) { setStatus("#v2-s-status", e.message, true); }
  });

  q("#v2-s-prescreen") && q("#v2-s-prescreen").addEventListener("click", async () => {
    try {
      const cands = selectionCandidates();
      const d = await api("/api/selection/prescreen", { method: "POST", body: {
        candidates: cands, config: SEL.cfg,
      } });
      renderSelectionRows(d.kept || [], d.rejected || []);
      setStatus("#v2-s-cand-status", `保留 ${ (d.kept || []).length } 景，拒绝 ${ (d.rejected || []).length } 景`);
    } catch (e) { setStatus("#v2-s-cand-status", e.message, true); }
  });

  q("#v2-s-rank") && q("#v2-s-rank").addEventListener("click", async () => {
    try {
      const cands = selectionCandidates();
      const d = await api("/api/selection/rank", { method: "POST", body: {
        candidates: cands, config: SEL.cfg,
      } });
      renderSelectionRows(d.items || [], []);
      setStatus("#v2-s-cand-status", `已排序 ${ (d.items || []).length } 景`);
    } catch (e) { setStatus("#v2-s-cand-status", e.message, true); }
  });

  q("#v2-o-save") && q("#v2-o-save").addEventListener("click", async () => {
    try {
      const pid = q("#v2-o-pid").value.trim();
      const reason = q("#v2-o-reason").value.trim();
      if (!pid || !reason) throw new Error("产品编号与理由必填");
      const rankRaw = q("#v2-o-rank").value;
      await api("/api/selection/override", { method: "POST", body: {
        product_id: pid, reason, rank: rankRaw ? Number(rankRaw) : null,
      } });
      setStatus("#v2-o-status", "人工指定已记录");
      renderOverrides(await api("/api/selection/overrides"));
    } catch (e) { setStatus("#v2-o-status", e.message, true); }
  });

  async function initSelection() {
    try { await loadSelection(); } catch (e) { setStatus("#v2-s-status", e.message, true); }
  }

  /* ================= 监测模板（M04-04） ================= */
  const TPL = { items: [], current: null, detail: null };

  async function loadTemplates() {
    const inc = q("#v2-t-include-del") && q("#v2-t-include-del").checked;
    const d = await api(`/api/templates${inc ? "?include_deleted=true" : ""}`);
    TPL.items = d.items || [];
    if (!TPL.current || !TPL.items.some((t) => t.id === TPL.current)) {
      TPL.current = TPL.items[0] ? TPL.items[0].id : null;
    }
    renderTemplateList();
    if (TPL.current) await openTemplate(TPL.current);
  }

  function renderTemplateList() {
    table(q("#v2-t-table"), [
      { t: "ID", k: "id" }, { t: "名称", k: "name" },
      { t: "版本", k: "version" },
      { t: "来源", r: (t) => t.builtin ? pill("内置", "ok") : pill("自定义", "") },
      { t: "状态", r: (t) => t.deleted ? pill("已删除", "err") : pill(t.state || "draft", "") },
      { t: "指纹", r: (t) => String(t.spec_hash || "").slice(0, 12) },
      { t: "操作", r: (t) => {
        const id = escH(t.id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="t-open" data-id="${id}">查看</button>
          <button class="btn small ghost" data-v2-act="t-copy" data-id="${id}">复制</button>
          ${t.builtin ? "" : (t.deleted
            ? `<button class="btn small ghost" data-v2-act="t-restore" data-id="${id}">恢复</button>`
            : `<button class="btn small ghost" data-v2-act="t-delete" data-id="${id}">删除</button>`)}
        </div>`;
      } },
    ], TPL.items, "暂无模板");
  }

  async function openTemplate(tid) {
    TPL.current = tid;
    const d = await api(`/api/templates/${encodeURIComponent(tid)}`);
    TPL.detail = d;
    q("#v2-t-current").textContent = `${d.name || tid}（${d.id}）· ${d.builtin ? "内置只读" : "自定义"}`;
    const vers = d.versions || [];
    const vsel = q("#v2-t-version");
    const cur = vsel.value;
    vsel.innerHTML = vers.map((v) =>
      `<option value="${escH(v.version)}">v${escH(v.version)} · ${escH(v.state || "")}${v.deleted ? " · 已删除" : ""}</option>`).join("");
    if (cur && vers.some((v) => String(v.version) === cur)) vsel.value = cur;
    q("#v2-t-json").textContent = JSON.stringify(d, null, 2);
  }

  async function templatePreview() {
    const tid = TPL.current;
    if (!tid) throw new Error("请先选择模板");
    const v = q("#v2-t-version").value || "";
    const sensor = q("#v2-t-sensor").value || "sentinel";
    const d = await api(`/api/templates/${encodeURIComponent(tid)}/preview${v ? "?version=" + encodeURIComponent(v) : ""}${v ? "&" : "?"}sensor=${encodeURIComponent(sensor)}`);
    const rows = [];
    (d.indices || []).forEach((r) => rows.push({ ...r, _opt: false }));
    (d.optional || []).forEach((r) => rows.push({ ...r, _opt: true }));
    table(q("#v2-t-dep-table"), [
      { t: "指数", k: "index" },
      { t: "注册入口", k: "entry" },
      { t: "可选", r: (r) => r._opt ? "是" : "否" },
      { t: "状态", r: (r) => pill(r.status, r.status === "ok" ? "ok" : (r.status === "degraded" ? "warn" : "err")) },
      { t: "原因", r: (r) => (r.reason || "") + (r.missing_bands && r.missing_bands.length ? `（缺 ${r.missing_bands.join(",")}）` : "") },
    ], rows, "无依赖条目");
    setStatus("#v2-t-op-status", `必要波段：${(d.necessary_bands || []).join("、") || "—"}；缺失：${(d.missing_bands || []).join("、") || "无"}`);
    q("#v2-t-json").textContent = JSON.stringify(d, null, 2);
  }

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act;
    const id = btn.dataset.id;
    if (!act.startsWith("t-")) return;
    try {
      if (act === "t-open") { await openTemplate(id); return; }
      if (act === "t-copy") {
        const newId = prompt("复制为自定义模板：新模板 ID（小写字母/数字/下划线）");
        if (!newId) return;
        const newName = prompt("新模板名称") || undefined;
        await api(`/api/templates/${encodeURIComponent(id)}/copy`, { method: "POST", body: { new_id: newId, new_name: newName } });
        setStatus("#v2-t-status", `已复制为 ${newId}`);
        await loadTemplates();
        return;
      }
      if (act === "t-delete") {
        await api(`/api/templates/${encodeURIComponent(id)}`, { method: "DELETE" });
        setStatus("#v2-t-status", "已删除（版本保留，可恢复）");
        await loadTemplates(); return;
      }
      if (act === "t-restore") {
        await api(`/api/templates/${encodeURIComponent(id)}/restore`, { method: "POST" });
        setStatus("#v2-t-status", "已恢复模板");
        await loadTemplates(); return;
      }
    } catch (e) { setStatus("#v2-t-status", e.message, true); }
  });

  q("#v2-t-refresh") && q("#v2-t-refresh").addEventListener("click", () => loadTemplates().catch((e) => setStatus("#v2-t-status", e.message, true)));
  q("#v2-t-include-del") && q("#v2-t-include-del").addEventListener("change", () => loadTemplates().catch(() => {}));
  q("#v2-t-preview") && q("#v2-t-preview").addEventListener("click", async () => {
    try { await templatePreview(); } catch (e) { setStatus("#v2-t-op-status", e.message, true); }
  });
  q("#v2-t-check") && q("#v2-t-check").addEventListener("click", async () => {
    try {
      const indices = q("#v2-t-check-indices").value.split(/[,，\s]+/).filter(Boolean);
      const d = await api("/api/templates/check-selection", { method: "POST", body: {
        template_id: TPL.current, version: q("#v2-t-version").value ? Number(q("#v2-t-version").value) : null,
        indices, sensor: q("#v2-t-sensor").value,
      } });
      setStatus("#v2-t-op-status", d.ok
        ? `选择校验通过${(d.not_applicable || []).length ? "（不适用：" + d.not_applicable.map((x) => x.index).join("、") + "）" : ""}`
        : `选择校验未通过：${d.reason || (d.missing_required || []).join("、")}`, !d.ok);
      q("#v2-t-json").textContent = JSON.stringify(d, null, 2);
    } catch (e) { setStatus("#v2-t-op-status", e.message, true); }
  });
  q("#v2-t-render") && q("#v2-t-render").addEventListener("click", async () => {
    try {
      const d = await api(`/api/templates/${encodeURIComponent(TPL.current)}/render`, { method: "POST", body: {
        version: q("#v2-t-version").value ? Number(q("#v2-t-version").value) : null,
        sensor: q("#v2-t-sensor").value,
      } });
      setStatus("#v2-t-op-status", `已渲染快照：${d.spec_hash || ""}`);
      q("#v2-t-json").textContent = JSON.stringify(d, null, 2);
    } catch (e) { setStatus("#v2-t-op-status", e.message, true); }
  });
  q("#v2-t-freeze") && q("#v2-t-freeze").addEventListener("click", async () => {
    try {
      await api(`/api/templates/${encodeURIComponent(TPL.current)}/freeze`, { method: "POST", body: {
        version: q("#v2-t-version").value ? Number(q("#v2-t-version").value) : null,
      } });
      setStatus("#v2-t-op-status", "版本已冻结");
      await loadTemplates();
    } catch (e) { setStatus("#v2-t-op-status", e.message, true); }
  });
  q("#v2-t-validate") && q("#v2-t-validate").addEventListener("click", async () => {
    try {
      const spec = safeJson(q("#v2-t-new-json").value, null);
      const d = await api("/api/templates/validate", { method: "POST", body: { spec } });
      setStatus("#v2-t-new-status", d.ok ? "校验通过" : `校验失败：${(d.problems || []).join("；")}`, !d.ok);
    } catch (e) { setStatus("#v2-t-new-status", e.message, true); }
  });
  q("#v2-t-create") && q("#v2-t-create").addEventListener("click", async () => {
    try {
      const spec = safeJson(q("#v2-t-new-json").value, null);
      if (!spec) throw new Error("请填写模板 JSON");
      await api("/api/templates", { method: "POST", body: { spec, note: q("#v2-t-new-note").value.trim() } });
      setStatus("#v2-t-new-status", "模板已创建");
      await loadTemplates();
    } catch (e) { setStatus("#v2-t-new-status", e.message, true); }
  });

  async function initTemplates() {
    try { await loadTemplates(); } catch (e) { setStatus("#v2-t-status", e.message, true); }
  }

  /* ================= 批处理（M04-05） ================= */
  const BAT = { items: [], current: null };

  async function loadBatches() {
    const d = await api("/api/batch");
    BAT.items = d.items || [];
    const queue = d.queue || [];
    q("#v2-bt-queue").textContent = queue.length
      ? "队列中：" + queue.map((x) => `${x.name || x.batch_id}（${x.status}）`).join(" → ")
      : "当前队列空闲";
    renderBatchList();
    if (BAT.current) await loadBatchRows(BAT.current).catch(() => {});
  }

  function renderBatchList() {
    table(q("#v2-bt-table"), [
      { t: "批 ID", k: "batch_id" }, { t: "名称", k: "name" },
      { t: "项目", k: "project_id" },
      { t: "状态", r: (b) => pill(b.status_label || b.status, b.status === "success" ? "ok" : (b.status === "failed" ? "err" : "warn")) },
      { t: "进度", r: (b) => {
        const p = b.progress || {};
        return `${p.done ?? p.success ?? 0}/${p.total ?? (b.items || []).length}` + (p.failed ? ` 失败 ${p.failed}` : "");
      } },
      { t: "操作", r: (b) => {
        const id = escH(b.batch_id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="b-rows" data-id="${id}">明细</button>
          <button class="btn small ghost" data-v2-act="b-start" data-id="${id}">开始</button>
          <button class="btn small ghost" data-v2-act="b-cancel" data-id="${id}">取消</button>
          <button class="btn small ghost" data-v2-act="b-retry" data-id="${id}">重试失败</button>
          <button class="btn small ghost" data-v2-act="b-export" data-id="${id}">导出</button>
        </div>`;
      } },
    ], BAT.items, "暂无批处理");
  }

  async function loadBatchRows(id) {
    BAT.current = id;
    const d = await api(`/api/batch/${encodeURIComponent(id)}/rows`);
    q("#v2-bt-current").textContent = id;
    table(q("#v2-bt-rows"), [
      { t: "项目", k: "project_id" }, { t: "期间", k: "period" },
      { t: "场景", k: "scene_id" }, { t: "指数", k: "index" },
      { t: "入口", k: "entry" },
      { t: "状态", r: (r) => pill(r.status, r.status === "success" ? "ok" : (r.status === "failed" ? "err" : "warn")) },
      { t: "错误", k: "error" }, { t: "次数", k: "attempts" },
    ], d.rows || [], "该批暂无子项");
  }

  q("#v2-bt-create") && q("#v2-bt-create").addEventListener("click", async () => {
    try {
      const periods = q("#v2-bt-periods").value.split(/[,，\s]+/).filter(Boolean);
      const indices = q("#v2-bt-indices").value.split(/[,，\s]+/).filter(Boolean);
      if (!periods.length || !indices.length) throw new Error("期间与指数必填");
      const scenes = safeJson(q("#v2-bt-scenes").value, null);
      const pid = q("#v2-bt-project").value.trim();
      await api("/api/batch", { method: "POST", body: {
        name: q("#v2-bt-name").value.trim() || "批处理",
        project_id: pid || undefined,
        projects: pid ? [pid] : undefined,
        periods, indices, scenes_by_period: scenes || undefined,
        run: !!q("#v2-bt-run").checked,
      } });
      setStatus("#v2-bt-status", "批处理已创建并入队");
      await loadBatches();
    } catch (e) { setStatus("#v2-bt-status", e.message, true); }
  });

  q("#v2-bt-refresh") && q("#v2-bt-refresh").addEventListener("click", () => loadBatches().catch((e) => setStatus("#v2-bt-status", e.message, true)));

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act, id = btn.dataset.id;
    if (!act.startsWith("b-")) return;
    try {
      if (act === "b-rows") { await loadBatchRows(id); return; }
      if (act === "b-start") { await api(`/api/batch/${encodeURIComponent(id)}/start`, { method: "POST" }); setStatus("#v2-bt-status", "已入队"); }
      else if (act === "b-cancel") { await api(`/api/batch/${encodeURIComponent(id)}/cancel`, { method: "POST" }); setStatus("#v2-bt-status", "已请求取消（保留已完成项）"); }
      else if (act === "b-retry") {
        const d = await api(`/api/batch/${encodeURIComponent(id)}/retry`, { method: "POST", body: { run: true } });
        setStatus("#v2-bt-status", `已重置失败项 ${d.requeued_count ?? 0} 个并重新入队`);
      } else if (act === "b-export") {
        const d = await api(`/api/batch/${encodeURIComponent(id)}/export`, { method: "POST", body: {} });
        setStatus("#v2-bt-status", `已导出：${d.csv || ""} ${d.json || ""}`.trim());
      }
      await loadBatches();
    } catch (e) { setStatus("#v2-bt-status", e.message, true); }
  });

  async function initBatch() {
    try { await loadBatches(); } catch (e) { setStatus("#v2-bt-status", e.message, true); }
  }

  /* ================= 流程与报告（M09） ================= */
  const FLOW = { items: [], current: null, reports: [] };

  function stepTitle(s) {
    const map = {
      search: "检索", select: "选景", download: "下载", quality: "质量",
      process: "处理", stats: "统计", patches: "图斑", report: "报告",
    };
    return map[s] || s;
  }

  async function loadFlows() {
    const d = await api("/api/flow/runs");
    FLOW.items = d.items || [];
    renderFlowList();
    if (FLOW.current) await openFlow(FLOW.current).catch(() => {});
  }

  function renderFlowList() {
    table(q("#v2-f-table"), [
      { t: "运行 ID", k: "run_id" }, { t: "项目", k: "project_id" },
      { t: "期间", k: "period" }, { t: "周期", k: "cycle" },
      { t: "触发", k: "trigger" },
      { t: "状态", r: (r) => pill(r.status_label || r.status, r.status === "success" ? "ok" : (r.status === "failed" ? "err" : "warn")) },
      { t: "步骤", r: (r) => {
        const s = r.summary || {};
        return `${s.total ?? 0} 步 / 完成 ${s.success ?? (s.ok || 0)} / 失败 ${s.failed ?? 0}`;
      } },
      { t: "操作", r: (r) => {
        const id = escH(r.run_id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="f-open" data-id="${id}">详情</button>
          <button class="btn small ghost" data-v2-act="f-resume" data-id="${id}">恢复</button>
          <button class="btn small ghost" data-v2-act="f-retry" data-id="${id}">重试</button>
          <button class="btn small ghost" data-v2-act="f-cancel" data-id="${id}">取消</button>
        </div>`;
      } },
    ], FLOW.items, "暂无流程运行");
  }

  async function openFlow(runId) {
    FLOW.current = runId;
    const d = await api(`/api/flow/runs/${encodeURIComponent(runId)}`);
    q("#v2-f-current").textContent = `${runId} · ${d.status_label || d.status || ""}`;
    const s = d.summary || {};
    const kvs = [
      ["状态", d.status_label || d.status], ["项目", d.project_id], ["期间", d.period],
      ["模板", (d.template && (d.template.id || d.template)) || "—"],
      ["触发方式", d.trigger], ["步骤统计",
        `共 ${s.total ?? 0} · 完成 ${s.success ?? 0} · 失败 ${s.failed ?? 0} · 跳过 ${s.skipped ?? 0} · 取消 ${s.cancelled ?? 0}`],
      ["缺测", d.missing ? (d.missing.reason || JSON.stringify(d.missing)) : "无"],
      ["耗时 s", s.duration_s], ["备注", d.note || d.reason || ""],
    ];
    q("#v2-f-summary").innerHTML = kvs.map(([k, v]) =>
      `<div class="v2-kv"><b>${escH(k)}</b><span>${escH(fmt(v))}</span></div>`).join("");
    table(q("#v2-f-steps"), [
      { t: "步骤", r: (st) => `${st.step} ${stepTitle(st.step)}` },
      { t: "状态", r: (st) => pill(st.status, st.status === "success" ? "ok" : (st.status === "failed" ? "err" : "warn")) },
      { t: "尝试", k: "attempts" },
      { t: "开始", k: "started_at" }, { t: "结束", k: "finished_at" },
      { t: "耗时 s", k: "duration_s" },
      { t: "失败原因", k: "error" }, { t: "备注", k: "note" },
    ], d.steps || [], "暂无步骤记录");
  }

  q("#v2-f-create") && q("#v2-f-create").addEventListener("click", async () => {
    try {
      const body = {
        project_id: q("#v2-f-project").value.trim(),
        period: q("#v2-f-period").value.trim(),
        template: { id: q("#v2-f-template").value.trim() } ,
        cycle: q("#v2-f-cycle").value,
        force: !!q("#v2-f-force").checked,
        run: !!q("#v2-f-now").checked,
      };
      if (!body.project_id || !body.period || !body.template.id) throw new Error("项目、期间、模板 ID 必填");
      setStatus("#v2-f-status", "正在创建并执行流程…");
      const run = await api("/api/flow/runs", { method: "POST", body });
      FLOW.current = run.run_id;
      setStatus("#v2-f-status", `流程已创建：${run.run_id}（${run.status_label || run.status}）`);
      await loadFlows();
    } catch (e) { setStatus("#v2-f-status", e.message, true); }
  });

  q("#v2-f-refresh") && q("#v2-f-refresh").addEventListener("click", () => loadFlows().catch((e) => setStatus("#v2-f-status", e.message, true)));
  q("#v2-f-export") && q("#v2-f-export").addEventListener("click", async () => {
    try {
      const d = await api("/api/flow/export", { method: "POST", body: {} });
      setStatus("#v2-f-status", `已导出：${d.csv || ""} ${d.json || ""}`.trim());
    } catch (e) { setStatus("#v2-f-status", e.message, true); }
  });

  async function loadReports() {
    const d = await api("/api/reports");
    FLOW.reports = d.items || [];
    renderReportList();
  }

  function renderReportList() {
    table(q("#v2-r-table"), [
      { t: "报告 ID", k: "report_id" }, { t: "项目", k: "project_id" },
      { t: "期间", k: "period" }, { t: "版本", k: "version" },
      { t: "状态", r: (r) => pill(r.status === "confirmed" ? "已确认" : "待复核", r.status === "confirmed" ? "confirmed" : "warn") },
      { t: "标题", k: "title" }, { t: "备注", k: "note" },
      { t: "操作", r: (r) => {
        const id = escH(r.report_id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="r-open" data-id="${id}">查看</button>
          ${r.status === "confirmed" ? "" : `<button class="btn small ghost" data-v2-act="r-confirm" data-id="${id}">确认</button>`}
        </div>`;
      } },
    ], FLOW.reports, "暂无报告");
  }

  q("#v2-r-create") && q("#v2-r-create").addEventListener("click", async () => {
    try {
      const pid = q("#v2-r-project").value.trim();
      const period = q("#v2-r-period").value.trim();
      if (!pid || !period) throw new Error("项目编号与期间必填");
      const payload = safeJson(q("#v2-r-payload").value, {});
      await api("/api/reports/drafts", { method: "POST", body: {
        project_id: pid, period, payload, note: q("#v2-r-note").value.trim(),
      } });
      setStatus("#v2-r-status", "已生成待复核版本");
      await loadReports();
    } catch (e) { setStatus("#v2-r-status", e.message, true); }
  });

  q("#v2-r-refresh") && q("#v2-r-refresh").addEventListener("click", () => loadReports().catch((e) => setStatus("#v2-r-status", e.message, true)));
  q("#v2-r-diff") && q("#v2-r-diff").addEventListener("click", async () => {
    try {
      const a = q("#v2-r-diff-a").value.trim(), b = q("#v2-r-diff-b").value.trim();
      if (!a || !b) throw new Error("请填写两个报告 ID");
      const d = await api(`/api/reports/diff?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
      q("#v2-r-diff-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-r-status", "已生成版本差异");
    } catch (e) { setStatus("#v2-r-status", e.message, true); }
  });

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act, id = btn.dataset.id;
    if (!(act.startsWith("f-") || act.startsWith("r-"))) return;
    try {
      if (act === "f-open") { await openFlow(id); return; }
      if (act === "f-resume") { await api(`/api/flow/runs/${encodeURIComponent(id)}/resume`, { method: "POST" }); setStatus("#v2-f-status", "已断点恢复"); }
      else if (act === "f-retry") { await api(`/api/flow/runs/${encodeURIComponent(id)}/retry`, { method: "POST" }); setStatus("#v2-f-status", "已重试失败步骤"); }
      else if (act === "f-cancel") { await api(`/api/flow/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }); setStatus("#v2-f-status", "已请求取消"); }
      else if (act === "r-open") {
        const d = await api(`/api/reports/${encodeURIComponent(id)}`);
        q("#v2-r-diff-out").textContent = JSON.stringify(d, null, 2);
        return;
      } else if (act === "r-confirm") {
        const reviewer = prompt("复核人（可留空）") || "";
        await api(`/api/reports/${encodeURIComponent(id)}/confirm`, { method: "POST", body: { reviewer } });
        setStatus("#v2-r-status", "报告已确认（确认版不可覆盖）");
        await loadReports();
      }
      await loadFlows();
      await loadReports();
    } catch (e) { setStatus("#v2-f-status", e.message, true); setStatus("#v2-r-status", e.message, true); }
  });

  /* ================= 周期调度（M09-01/02） ================= */
  const SCH = { items: [] };

  function fmtTs(ts) {
    if (!ts) return "—";
    try {
      const d = new Date(Number(ts) * 1000);
      return d.toLocaleString("zh-CN", { hour12: false });
    } catch { return String(ts); }
  }

  async function loadSchedulesV2() {
    const items = await api("/api/schedules");
    SCH.items = Array.isArray(items) ? items : (items.items || []);
    table(q("#v2-sc-table"), [
      { t: "名称", k: "name" },
      { t: "类型", k: "kind" },
      { t: "周期", r: (s) => `${s.cycle || "interval"}${s.cycle === "custom" ? ` (${s.interval_days}天)` : ""}` },
      { t: "时区", k: "tz" },
      { t: "下次执行", r: (s) => fmtTs(s.next_run) },
      { t: "上次结果", r: (s) => (s.last_result || "—").slice(0, 80) },
      { t: "状态", r: (s) => s.paused ? pill("已暂停", "warn") : (s.enabled ? pill("启用", "ok") : pill("停用", "")) },
      { t: "操作", r: (s) => {
        const id = escH(s.id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="s-preview" data-id="${id}">预览</button>
          <button class="btn small ghost" data-v2-act="s-trigger" data-id="${id}">立即触发</button>
          <button class="btn small ghost" data-v2-act="s-pause" data-id="${id}">暂停</button>
          <button class="btn small ghost" data-v2-act="s-resume" data-id="${id}">恢复</button>
          <button class="btn small ghost" data-v2-act="s-delete" data-id="${id}">删除</button>
        </div>`;
      } },
    ], SCH.items, "暂无定时任务");
  }

  q("#v2-sc-add") && q("#v2-sc-add").addEventListener("click", async () => {
    try {
      const kind = q("#v2-sc-kind").value;
      const body = {
        name: q("#v2-sc-name").value.trim() || "周期任务",
        kind,
        cycle: q("#v2-sc-cycle").value,
        tz: q("#v2-sc-tz").value.trim() || "Asia/Shanghai",
        cycle_time: q("#v2-sc-time").value.trim() || "02:00",
        cycle_day: Number(q("#v2-sc-day").value || 1),
        cycle_weekday: Number(q("#v2-sc-weekday").value || 0),
        interval_days: Number(q("#v2-sc-idays").value || 7),
        days: Number(q("#v2-sc-days").value || 30),
        max_cloud: Number(q("#v2-sc-cloud").value || 20),
        min_coverage: Number(q("#v2-sc-cov").value || 100),
        catchup: !!q("#v2-sc-catchup").checked,
        paused: !!q("#v2-sc-paused").checked,
      };
      const pid = q("#v2-sc-project").value.trim();
      const tid = q("#v2-sc-template").value.trim();
      if (pid) body.project_id = pid;
      if (tid) body.template = { id: tid };
      const bbox = splitList(q("#v2-sc-bbox").value).map(Number);
      if (bbox.length === 4 && bbox.every((x) => Number.isFinite(x))) body.bbox = bbox;
      if (kind === "project" && (!pid || !tid)) throw new Error("项目级调度需填写项目编号与模板 ID");
      await api("/api/schedules", { method: "POST", body });
      setStatus("#v2-sc-status", "周期任务已添加");
      await loadSchedulesV2();
    } catch (e) { setStatus("#v2-sc-status", e.message, true); }
  });

  q("#v2-sc-refresh") && q("#v2-sc-refresh").addEventListener("click", () => loadSchedulesV2().catch((e) => setStatus("#v2-sc-status", e.message, true)));

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act, id = btn.dataset.id;
    if (!act.startsWith("s-")) return;
    try {
      if (act === "s-preview") {
        const d = await api(`/api/schedules/${encodeURIComponent(id)}/preview?n=5`);
        q("#v2-sc-out").textContent = JSON.stringify(d, null, 2);
        setStatus("#v2-sc-status", "已生成未来执行时间预览");
        return;
      }
      if (act === "s-trigger") { await api(`/api/schedules/${encodeURIComponent(id)}/trigger`, { method: "POST" }); setStatus("#v2-sc-status", "已请求立即触发"); }
      else if (act === "s-pause") { await api(`/api/schedules/${encodeURIComponent(id)}/pause`, { method: "POST" }); setStatus("#v2-sc-status", "已暂停"); }
      else if (act === "s-resume") { await api(`/api/schedules/${encodeURIComponent(id)}/resume`, { method: "POST" }); setStatus("#v2-sc-status", "已恢复"); }
      else if (act === "s-delete") {
        if (!confirm("确认删除该周期任务？")) return;
        await api(`/api/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });
        setStatus("#v2-sc-status", "已删除");
      }
      await loadSchedulesV2();
    } catch (e) { setStatus("#v2-sc-status", e.message, true); }
  });

  async function initFlow() {
    try { await loadFlows(); await loadReports(); await loadSchedulesV2(); }
    catch (e) { setStatus("#v2-f-status", e.message, true); }
  }

  /* ================= 升级维护 ================= */
  async function loadUpgrade() {
    const d = await api("/api/upgrade/status");
    const kvs = Object.entries(d).filter(([k]) => k !== "backups").map(([k, v]) =>
      `<div class="v2-kv"><b>${escH(k)}</b><span>${escH(fmt(v))}</span></div>`).join("");
    q("#v2-u-status").innerHTML = kvs + `<div class="v2-kv"><b>备份数</b><span>${(d.backups || []).length}</span></div>`;
    const sel = q("#v2-u-backups");
    sel.innerHTML = (d.backups || []).map((b) => `<option value="${escH(b)}">${escH(b)}</option>`).join("");
  }

  q("#v2-u-refresh") && q("#v2-u-refresh").addEventListener("click", () => loadUpgrade().catch((e) => setStatus("#v2-u-op-status", e.message, true)));
  q("#v2-u-backup") && q("#v2-u-backup").addEventListener("click", async () => {
    try {
      setStatus("#v2-u-op-status", "正在备份…");
      const d = await api("/api/upgrade/backup", { method: "POST", body: { note: q("#v2-u-note").value.trim() || "手动备份" } });
      setStatus("#v2-u-op-status", `备份完成：${d.backup || ""}`);
      await loadUpgrade();
    } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  });
  q("#v2-u-migrate") && q("#v2-u-migrate").addEventListener("click", async () => {
    if (!confirm("执行数据迁移？将先自动备份当前 data 目录，迁移幂等可重复。")) return;
    try {
      setStatus("#v2-u-op-status", "正在迁移…");
      const d = await api("/api/upgrade/migrate", { method: "POST", body: { backup_first: true } });
      setStatus("#v2-u-op-status", `迁移完成：${JSON.stringify(d).slice(0, 160)}`);
      await loadUpgrade();
    } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  });
  q("#v2-u-rollback") && q("#v2-u-rollback").addEventListener("click", async () => {
    const b = q("#v2-u-backups").value;
    if (!b) { setStatus("#v2-u-op-status", "没有可用备份", true); return; }
    if (!confirm(`确认回退到备份 ${b}？当前数据将被备份内容替换。`)) return;
    try {
      setStatus("#v2-u-op-status", "正在回退…");
      const d = await api("/api/upgrade/rollback", { method: "POST", body: { backup: b } });
      setStatus("#v2-u-op-status", `回退完成：${JSON.stringify(d).slice(0, 160)}`);
      await loadUpgrade();
    } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  });

  async function initUpgrade() {
    try { await loadUpgrade(); } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  }

  /* ================= 矿山业务（M06/M07/M08 + M10） ================= */
  const MIN = { patches: [], profile: null, report: null };

  function splitList(s) {
    return String(s || "").split(/[,，\s]+/).filter(Boolean);
  }

  function patchView(rows) {
    return (rows || []).map((p) => ({
      patch_id: p.patch_id,
      category: p.category || p.rule || p.type || "",
      area_m2: p.area_m2 ?? p.area ?? null,
      review: p.review_label || p.review_status || "",
      reason: p.review_reason || "",
      history_n: (p.review_history || []).length,
      _raw: p,
    }));
  }

  q("#v2-mz-run") && q("#v2-mz-run").addEventListener("click", async () => {
    try {
      const specs = safeJson(q("#v2-mz-specs").value, null);
      if (!specs) throw new Error("请填写 specs JSON");
      const projectId = q("#v2-mz-project").value.trim();
      if (!projectId) throw new Error("项目编号必填（需要项目下的功能分区）");
      setStatus("#v2-mz-status", "计算中…");
      const d = await api("/api/mining/v15/zonal-stats", { method: "POST", body: {
        project_id: projectId, specs, unit: q("#v2-mz-unit").value,
        summary_mode: q("#v2-mz-summary").value,
        export: !!q("#v2-mz-export").checked,
        formats: q("#v2-mz-export").checked ? ["xlsx", "csv", "shp", "gpkg"] : undefined,
      } });
      q("#v2-mz-out").textContent = JSON.stringify({ summary: d.summary, files: d.files, report: d.report }, null, 2);
      setStatus("#v2-mz-status", d.files ? `完成，已导出 ${Object.keys(d.files).length} 个文件` : "计算完成");
    } catch (e) { setStatus("#v2-mz-status", e.message, true); }
  });

  q("#v2-mp-detect") && q("#v2-mp-detect").addEventListener("click", async () => {
    try {
      const before = q("#v2-mp-before").value.trim();
      const after = q("#v2-mp-after").value.trim();
      const indices = splitList(q("#v2-mp-indices").value);
      if (!before || !after || !indices.length) throw new Error("前期/后期场景与指数必填");
      setStatus("#v2-mp-status", "提取中…");
      const d = await api("/api/mining/v15/patches/detect", { method: "POST", body: {
        before_scene: before, after_scene: after, indices,
        project_id: q("#v2-mp-project").value.trim() || undefined,
      } });
      MIN.patches = d.patches || [];
      MIN.profile = d.profile || null;
      table(q("#v2-mp-table"), [
        { t: "图斑 ID", k: "patch_id" }, { t: "类别", k: "category" },
        { t: "面积 m²", k: "area_m2" }, { t: "复核状态", k: "review" },
        { t: "复核理由", k: "reason" }, { t: "轨迹", k: "history_n" },
      ], patchView(MIN.patches), "未提取到候选图斑");
      q("#v2-mp-out").textContent = JSON.stringify({
        rule_summary: d.rule_summary, disclaimer: d.disclaimer, diagnostics: d.diagnostics,
      }, null, 2);
      setStatus("#v2-mp-status", `提取完成：${MIN.patches.length} 个候选图斑（仅线索，不自动判违规）`);
    } catch (e) { setStatus("#v2-mp-status", e.message, true); }
  });

  q("#v2-mp-review") && q("#v2-mp-review").addEventListener("click", async () => {
    try {
      const pid = q("#v2-mp-pid").value.trim();
      if (!pid) throw new Error("请填写图斑 ID");
      if (!MIN.patches.length) throw new Error("请先提取图斑");
      const reason = q("#v2-mp-reason").value.trim();
      if (!reason) throw new Error("复核必须填写理由");
      const d = await api("/api/mining/v15/patches/review", { method: "POST", body: {
        patches: MIN.patches, patch_id: pid, action: q("#v2-mp-action").value,
        reason, reviewer: q("#v2-mp-reviewer").value.trim(),
      } });
      MIN.patches = d.patches || MIN.patches;
      table(q("#v2-mp-table"), [
        { t: "图斑 ID", k: "patch_id" }, { t: "类别", k: "category" },
        { t: "面积 m²", k: "area_m2" }, { t: "复核状态", k: "review" },
        { t: "复核理由", k: "reason" }, { t: "轨迹", k: "history_n" },
      ], patchView(MIN.patches), "暂无图斑");
      setStatus("#v2-mp-review-status", `已复核；确认面积合计 ${fmt(d.confirmed)} m²`);
    } catch (e) { setStatus("#v2-mp-review-status", e.message, true); }
  });

  q("#v2-mp-export") && q("#v2-mp-export").addEventListener("click", async () => {
    try {
      if (!MIN.patches.length) throw new Error("请先提取图斑");
      if (!MIN.profile) throw new Error("缺少栅格 profile，无法矢量化导出");
      const d = await api("/api/mining/v15/patches/export", { method: "POST", body: {
        patches: MIN.patches, profile: MIN.profile,
        formats: ["gpkg", "shp", "csv"],
      } });
      q("#v2-mp-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-mp-status", "图斑已导出");
    } catch (e) { setStatus("#v2-mp-status", e.message, true); }
  });

  async function reclamationBody() {
    const before = q("#v2-mr-before").value.trim();
    const cur = q("#v2-mr-current").value.trim();
    const indices = splitList(q("#v2-mr-indices").value);
    if (!before && !cur) throw new Error("至少填写前期或后期场景");
    if (!indices.length) throw new Error("指数必填");
    return {
      parcel_id: q("#v2-mr-parcel").value.trim(),
      name: q("#v2-mr-name").value.trim(),
      implementation_date: q("#v2-mr-date").value || undefined,
      indices,
      before: before ? { scene_id: before } : undefined,
      current: cur ? { scene_id: cur } : undefined,
    };
  }

  q("#v2-mr-eval") && q("#v2-mr-eval").addEventListener("click", async () => {
    try {
      setStatus("#v2-mr-status", "评价中…");
      const body = await reclamationBody();
      const d = await api("/api/mining/v15/reclamation/evaluate", { method: "POST", body });
      MIN.report = d;
      q("#v2-mr-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-mr-status", "复垦评价完成");
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  q("#v2-mr-trend") && q("#v2-mr-trend").addEventListener("click", async () => {
    try {
      if (!MIN.report) throw new Error("请先执行复垦评价");
      const d = await api("/api/mining/v15/reclamation/trend", { method: "POST", body: {
        report: MIN.report,
      } });
      q("#v2-mr-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-mr-status", "趋势数据已生成");
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  q("#v2-mt-run") && q("#v2-mt-run").addEventListener("click", async () => {
    try {
      const kind = q("#v2-mt-kind").value;
      const payload = safeJson(q("#v2-mt-payload").value, {});
      const title = q("#v2-mt-title").value.trim();
      if (title && !payload.title) {
        if (kind === "report") payload.report = { ...(payload.report || {}), title };
        else payload.title = title;
      }
      setStatus("#v2-mt-status", "执行中…");
      const d = await api(`/api/reporting/${kind}`, { method: "POST", body: payload });
      q("#v2-mt-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-mt-status", "完成");
    } catch (e) { setStatus("#v2-mt-status", e.message, true); }
  });

  q("#v2-mt-archives") && q("#v2-mt-archives").addEventListener("click", async () => {
    try {
      const d = await api("/api/reporting/archives");
      q("#v2-mt-out").textContent = JSON.stringify(d, null, 2);
      setStatus("#v2-mt-status", `共 ${(d.items || []).length} 个归档包`);
    } catch (e) { setStatus("#v2-mt-status", e.message, true); }
  });

  async function initMiningV15() {
    // 初次进入仅加载归档列表，避免无谓计算
    try {
      const d = await api("/api/reporting/archives");
      setStatus("#v2-mt-status", `已有归档 ${(d.items || []).length} 个`);
    } catch (e) { setStatus("#v2-mt-status", e.message, true); }
  }

  /* ================= 标签切换挂钩 ================= */
  document.addEventListener("click", (ev) => {
    const tab = ev.target.closest && ev.target.closest(".tab[data-tab]");
    if (!tab) return;
    const t = tab.dataset.tab;
    if (t === "projects") initProjects();
    else if (t === "selection") initSelection();
    else if (t === "templates") initTemplates();
    else if (t === "batch") initBatch();
    else if (t === "flow") initFlow();
    else if (t === "upgrade") initUpgrade();
    else if (t === "miningv15") initMiningV15();
  });

  // 暴露给自动化测试（静态校验脚本存在与关键路由覆盖）
  window.__RS_V2__ = {
    version: "2.0",
    refresh: () => ({ projects: initProjects, selection: initSelection, templates: initTemplates,
      batch: initBatch, flow: initFlow, upgrade: initUpgrade, miningv15: initMiningV15 }),
  };
})();
