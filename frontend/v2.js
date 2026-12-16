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

  /* ---------- 界面中文标签（后端枚举值 → 中文） ---------- */
  const LBL = {
    kind: { mining_right: "矿权范围", monitoring: "监测范围", buffer: "外围缓冲区",
            eco_restoration: "生态修复责任范围" },
    zone: { pit: "采坑", dump: "排土场", industrial_square: "工业广场", tailings: "尾矿库",
            road: "道路", reclaimed: "已复垦", to_reclaim: "待复垦", control: "对照区", custom: "自定义" },
    cycle: { daily: "每天", "3day": "每 3 天", weekly: "每周", monthly: "每月", quarterly: "每季",
             yearly: "每年", custom: "自定义间隔", interval: "按小时间隔" },
    trigger: { manual: "手动发起", schedule: "周期调度", api: "接口调用" },
    runKind: { project: "项目级全链路", optical: "光学检索与指数" },
    status: { pending: "待执行", queued: "排队中", running: "运行中", success: "已完成", failed: "失败",
              partial_success: "部分成功", cancelled: "已取消", paused: "已暂停", skipped: "已跳过",
              blocked: "已阻塞", missing: "缺测", degraded: "降级使用", not_applicable: "不适用", ok: "可用",
              draft: "草稿", published: "已发布", frozen: "已冻结", archived: "已归档",
              confirmed: "已确认", rejected: "已驳回", field_check: "需现场核查" },
    band: { blue: "蓝波段", green: "绿波段", red: "红光波段", coastal: "海岸波段", nir: "近红外波段",
            nir2: "红边近红外波段", swir1: "短波红外 1", swir2: "短波红外 2", st: "热红外波段",
            re: "红边波段", re2: "红边波段 2", re3: "红边波段 3", pan: "全色波段" },
    tz: { "Asia/Shanghai": "北京时间", "UTC": "世界协调时" },
    crs: { "EPSG:4326": "经纬度（WGS84）", "EPSG:4490": "2000 国家大地坐标系", "EPSG:3857": "网络墨卡托" },
    tpl: { veg_restoration: "植被恢复", land_damage: "土地损毁", open_pit: "露天采坑",
           dump_reclamation: "排土场复垦", tailings_water: "尾矿库水体", eco_quality: "生态质量",
           thermal_env: "矿区热环境", mine_drought: "矿区干旱", annual_comprehensive: "年度综合" },
    upgrade: { schema_version: "当前数据版本", target_version: "目标版本",
               needs_migration: "是否需要迁移", files: "元数据文件", has_backup: "是否已有备份" },
  };

  function lbl(group, code, fallback) {
    const g = LBL[group] || {};
    if (code == null || code === "") return fallback || "—";
    return Object.prototype.hasOwnProperty.call(g, code) ? g[code] : (fallback || String(code));
  }

  function projName(id) {
    if (!id) return "—";
    const p = (PROJ.list || []).find((x) => x.project_id === id);
    return p ? (p.name || p.number || id) : id;
  }

  function tplName(id) {
    if (!id) return "—";
    const t = (TPL.items || []).find((x) => x.id === id);
    if (t && t.name) return t.name;
    return LBL.tpl[id] || id;
  }

  function renderKvs(el, pairs) {
    const box = typeof el === "string" ? q(el) : el;
    if (!box) return;
    box.innerHTML = (pairs || []).map(([k, v]) =>
      `<div class="v2-kv"><b>${escH(k)}</b><span>${escH(fmt(v))}</span></div>`).join("");
  }

  function statusPill(code, labelText) {
    const cls = (code === "success" || code === "ok" || code === "confirmed" || code === "published")
      ? "ok" : ((code === "failed" || code === "blocked" || code === "not_applicable"
        || code === "cancelled" || code === "rejected") ? "err" : "warn");
    return pill(labelText || lbl("status", code), cls);
  }

  function sceneLabel(s) {
    const src = { landsat: "陆地卫星", sentinel: "哨兵-2 号", gf: "高分" }[s.source] || "影像";
    return `${s.date || "—"} · ${src} · ${String(s.name || s.scene_id || "").slice(0, 30)}`;
  }

  let SCENE_CACHE = null;

  async function fillScenePicker(sel, store) {
    if (!sel) return [];
    if (!SCENE_CACHE) {
      const list = await api("/api/scenes");
      SCENE_CACHE = Array.isArray(list) ? list : (list.items || []);
    }
    const arr = SCENE_CACHE.slice();
    if (store) store.scenes = arr;
    const cur = Array.from(sel.selectedOptions || []).map((o) => o.value);
    sel.innerHTML = arr.map((s) =>
      `<option value="${escH(s.scene_id)}">${escH(sceneLabel(s))}</option>`).join("");
    Array.from(sel.options).forEach((o) => { if (cur.includes(o.value)) o.selected = true; });
    return arr;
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
      { t: "坐标系", r: (p) => lbl("crs", p.crs) },
      { t: "监测周期", r: (p) => (p.cycle ? lbl("cycle", p.cycle) : "—") },
      { t: "状态", h: (p) => p.project_id === PROJ.activeId
          ? pill("当前", "ok") : (p.archived ? pill("已归档", "warn") : pill("正常", "")) },
      { t: "操作", h: (p) => {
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
    q("#v2-p-current").textContent = `${proj.name || ""}${d.active ? " · 当前项目" : ""}`;
    const kvs = [
      ["边界总数", d.boundaries], ["分区总数", d.zones],
      ["近似范围数", d.approximate_count], ["关联场景", d.scenes],
      ["关联任务", d.tasks != null ? d.tasks : "—"],
      ["边界分类", Object.entries(d.boundary_by_kind || {}).filter(([, v]) => v)
        .map(([k, v]) => `${lbl("kind", k)} ${v}`).join(" / ") || "—"],
      ["分区分类", Object.entries(d.zone_by_type || {}).filter(([, v]) => v)
        .map(([k, v]) => `${lbl("zone", k)} ${v}`).join(" / ") || "—"],
    ];
    renderKvs(q("#v2-p-summary"), kvs);

    const [bd, zn] = await Promise.all([
      api(`/api/projects/${encodeURIComponent(projectId)}/boundaries`),
      api(`/api/projects/${encodeURIComponent(projectId)}/zones`),
    ]);
    const bsel = q("#v2-b-kind");
    const curKind = bsel.value;
    bsel.innerHTML = (bd.kinds || []).map((k) => `<option value="${escH(k)}">${escH(lbl("kind", k))}</option>`).join("");
    if (curKind && (bd.kinds || []).includes(curKind)) bsel.value = curKind;
    const zsel = q("#v2-z-type");
    const curType = zsel.value;
    zsel.innerHTML = (zn.types || []).map((t) => `<option value="${escH(t)}">${escH(lbl("zone", t))}</option>`).join("");
    if (curType && (zn.types || []).includes(curType)) zsel.value = curType;

    table(q("#v2-b-table"), [
      { t: "类型", r: (b) => lbl("kind", b.kind) }, { t: "名称", k: "name" },
      { t: "版本", r: (b) => `第 ${fmt(b.version)} 版` },
      { t: "面积（平方千米）", r: (b) => fmt(b.area_km2) },
      { t: "是否近似", h: (b) => b.approximate ? pill("近似", "warn") : "否" },
      { t: "生效日期", k: "effective_date" },
    ], bd.items || [], "暂无边界，请上传边界文件");

    table(q("#v2-z-table"), [
      { t: "类型", r: (z) => lbl("zone", z.type) }, { t: "名称", k: "name" },
      { t: "版本", r: (z) => `第 ${fmt(z.version)} 版` },
      { t: "面积（平方千米）", r: (z) => fmt(z.area_km2) },
      { t: "是否近似", h: (z) => z.approximate ? pill("近似", "warn") : "否" },
      { t: "生效日期", k: "effective_date" },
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
    if (!f) { setStatus("#v2-b-status", "请先选择边界文件", true); return; }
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
      if (!geojson) throw new Error("请粘贴边界数据");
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
      if (!geojson) throw new Error("请粘贴分区数据");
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
  const SEL = { cfg: null, labels: {}, view: null, scenes: [] };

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
    const sel = q("#v2-s-cands");
    const ids = sel ? Array.from(sel.selectedOptions || []).map((o) => o.value) : [];
    if (!ids.length) throw new Error("请先选择候选场景");
    return ids.map((sid) => {
      const s0 = (SEL.scenes || []).find((x) => x.scene_id === sid) || { scene_id: sid };
      return { product_id: sid, cloud: s0.cloud == null ? 0 : s0.cloud,
               coverage: 100, date: s0.date || "", source: s0.source || "" };
    });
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
    try {
      await loadSelection();
      await fillScenePicker(q("#v2-s-cands"), SEL);
    } catch (e) { setStatus("#v2-s-cand-status", e.message, true); }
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
      { t: "模板名称", k: "name" },
      { t: "版本", r: (t) => `第 ${fmt(t.version)} 版` },
      { t: "来源", h: (t) => t.builtin ? pill("内置", "ok") : pill("自定义", "") },
      { t: "状态", h: (t) => t.deleted ? pill("已删除", "err") : pill(lbl("status", t.state || "draft"), "") },
      { t: "操作", h: (t) => {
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
    q("#v2-t-current").textContent = `${d.name || ""} · ${d.builtin ? "内置只读" : "自定义"}`;
    const vers = d.versions || [];
    const vsel = q("#v2-t-version");
    const cur = vsel.value;
    vsel.innerHTML = vers.map((v) =>
      `<option value="${escH(v.version)}">第 ${escH(v.version)} 版 · ${escH(lbl("status", v.state || "draft"))}${v.deleted ? " · 已删除" : ""}</option>`).join("");
    if (cur && vers.some((v) => String(v.version) === cur)) vsel.value = cur;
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
      { t: "是否补充项", r: (r) => r._opt ? "补充" : "必选" },
      { t: "可用情况", h: (r) => statusPill(r.status) },
      { t: "说明", r: (r) => (r.reason || "") + (r.missing_bands && r.missing_bands.length
          ? `（缺少${r.missing_bands.map((b) => lbl("band", b)).join("、")}）` : "") },
    ], rows, "无依赖条目");
    setStatus("#v2-t-op-status", `所需波段：${(d.necessary_bands || []).map((b) => lbl("band", b)).join("、") || "—"}；缺少波段：${(d.missing_bands || []).map((b) => lbl("band", b)).join("、") || "无"}`);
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
    } catch (e) { setStatus("#v2-t-op-status", e.message, true); }
  });
  q("#v2-t-render") && q("#v2-t-render").addEventListener("click", async () => {
    try {
      const d = await api(`/api/templates/${encodeURIComponent(TPL.current)}/render`, { method: "POST", body: {
        version: q("#v2-t-version").value ? Number(q("#v2-t-version").value) : null,
        sensor: q("#v2-t-sensor").value,
      } });
      setStatus("#v2-t-op-status", "已生成模板快照，可用于流程与周期任务");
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
      if (!spec) throw new Error("请先填写模板定义");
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
      ? "队列中：" + queue.map((x) => `${x.name || "批处理"}（${lbl("status", x.status)}）`).join(" → ")
      : "当前队列空闲";
    renderBatchList();
    if (BAT.current) await loadBatchRows(BAT.current).catch(() => {});
  }

  function renderBatchList() {
    table(q("#v2-bt-table"), [
      { t: "名称", k: "name" },
      { t: "所属项目", r: (b) => projName(b.project_id) },
      { t: "状态", h: (b) => statusPill(b.status, b.status_label) },
      { t: "进度", r: (b) => {
        const p = b.progress || {};
        return `${p.done ?? p.success ?? 0}/${p.total ?? (b.items || []).length}` + (p.failed ? ` 失败 ${p.failed}` : "");
      } },
      { t: "操作", h: (b) => {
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
    q("#v2-bt-current").textContent = "";
    table(q("#v2-bt-rows"), [
      { t: "项目", r: (r) => projName(r.project_id) }, { t: "期间", k: "period" },
      { t: "场景", r: (r) => String(r.scene_id || "—").slice(0, 26) }, { t: "指数", k: "index" },
      { t: "状态", h: (r) => statusPill(r.status) },
      { t: "失败原因", k: "error" }, { t: "执行次数", k: "attempts" },
    ], d.rows || [], "该批暂无子项");
  }

  q("#v2-bt-create") && q("#v2-bt-create").addEventListener("click", async () => {
    try {
      const periods = q("#v2-bt-periods").value.split(/[,，\s]+/).filter(Boolean);
      const indices = q("#v2-bt-indices").value.split(/[,，\s]+/).filter(Boolean);
      if (!periods.length || !indices.length) throw new Error("期间与指数必填");
      const pid = q("#v2-bt-project").value.trim();
      await api("/api/batch", { method: "POST", body: {
        name: q("#v2-bt-name").value.trim() || "批处理",
        project_id: pid || undefined,
        projects: pid ? [pid] : undefined,
        periods, indices,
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
        setStatus("#v2-bt-status", "已导出统计表与数据文件");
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
      { t: "项目", r: (r) => projName(r.project_id) },
      { t: "期间", k: "period" }, { t: "周期", r: (r) => lbl("cycle", r.cycle) },
      { t: "触发方式", r: (r) => lbl("trigger", r.trigger) },
      { t: "状态", h: (r) => statusPill(r.status, r.status_label) },
      { t: "步骤", r: (r) => {
        const s = r.summary || {};
        return `共 ${s.total ?? 0} 步 / 完成 ${s.success ?? (s.ok || 0)} / 失败 ${s.failed ?? 0}`;
      } },
      { t: "操作", h: (r) => {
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
    q("#v2-f-current").textContent = d.status_label || lbl("status", d.status) || "";
    const s = d.summary || {};
    const tplId = d.template && (d.template.id || d.template);
    const kvs = [
      ["状态", d.status_label || lbl("status", d.status)], ["项目", projName(d.project_id)], ["期间", d.period || "—"],
      ["监测模板", tplName(tplId)],
      ["触发方式", lbl("trigger", d.trigger)], ["步骤统计",
        `共 ${s.total ?? 0} 步 · 完成 ${s.success ?? 0} · 失败 ${s.failed ?? 0} · 跳过 ${s.skipped ?? 0} · 取消 ${s.cancelled ?? 0}`],
      ["缺测情况", d.missing ? (d.missing.reason || "存在缺测") : "无"],
      ["耗时（秒）", s.duration_s], ["备注", d.note || d.reason || ""],
    ];
    renderKvs(q("#v2-f-summary"), kvs);
    table(q("#v2-f-steps"), [
      { t: "步骤", r: (st) => stepTitle(st.step) },
      { t: "状态", h: (st) => statusPill(st.status) },
      { t: "执行次数", k: "attempts" },
      { t: "开始时间", k: "started_at" }, { t: "结束时间", k: "finished_at" },
      { t: "耗时（秒）", k: "duration_s" },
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
      if (!body.project_id || !body.period || !body.template.id) throw new Error("项目、期间、监测模板必填");
      setStatus("#v2-f-status", "正在创建并执行流程…");
      const run = await api("/api/flow/runs", { method: "POST", body });
      FLOW.current = run.run_id;
      setStatus("#v2-f-status", `流程已创建，当前状态：${run.status_label || lbl("status", run.status)}`);
      await loadFlows();
    } catch (e) { setStatus("#v2-f-status", e.message, true); }
  });

  q("#v2-f-refresh") && q("#v2-f-refresh").addEventListener("click", () => loadFlows().catch((e) => setStatus("#v2-f-status", e.message, true)));
  q("#v2-f-export") && q("#v2-f-export").addEventListener("click", async () => {
    try {
      const d = await api("/api/flow/export", { method: "POST", body: {} });
      setStatus("#v2-f-status", "运行记录已导出");
    } catch (e) { setStatus("#v2-f-status", e.message, true); }
  });

  async function loadReports() {
    const d = await api("/api/reports");
    FLOW.reports = d.items || [];
    renderReportList();
  }

  function reportText(d) {
    const lines = [];
    lines.push(`项目：${projName(d.project_id)}`);
    lines.push(`期间：${d.period || "—"}`);
    lines.push(`版本：第 ${d.version ?? "—"} 版`);
    lines.push(`状态：${d.status === "confirmed" ? "已确认" : "待复核"}`);
    if (d.report_id) lines.push(`报告编号：${d.report_id}`);
    if (d.created_by_run) lines.push(`运行编号：${d.created_by_run}`);
    if (d.title) lines.push(`标题：${d.title}`);
    if (d.confirmed_by) lines.push(`复核人：${d.confirmed_by}`);
    if (d.confirmed_at) lines.push(`确认时间：${d.confirmed_at}`);
    if (d.note) lines.push(`备注：${d.note}`);
    (d.change_log || []).slice(-6).forEach((c, i) => {
      const what = { created: "生成", confirmed: "确认", superseded: "被取代" }[c.event] || "变更";
      lines.push(`记录 ${i + 1}（${what}）${c.at || ""} ${c.note || ""}${c.summary ? "；" + c.summary : ""}`);
    });
    return lines.join("\n");
  }

  function reportDetail(d) {
    const box = q("#v2-r-detail"), actBox = q("#v2-r-detail-actions");
    if (!box || !actBox) return;
    const inds = (d.payload && d.payload.indices) || {};
    const names = Object.keys(inds).filter((k) => inds[k] && inds[k].status !== "failed");
    const title = q("#v2-r-detail-title");
    if (title) {
      title.textContent = `${d.project_id || ""} · ${d.period || ""} · 第 ${d.version ?? "?"} 版`
        + ` · ${d.status === "confirmed" ? "已确认" : "待复核"} · ${d.report_id || ""}`;
    }
    const parts = [];
    const mk = (href, label, kind, idx, cls) =>
      `<a class="btn small ${cls || "ghost"}" data-v2-act="r-dl" data-kind="${escH(kind)}"`
      + ` data-index="${escH(idx)}" href="${escH(href)}" download>${escH(label)}</a>`;
    names.forEach((idx) => {
      const row = inds[idx] || {};
      const base = row.download_url || "";
      const urls = row.download_urls || {};
      if (!base) return;
      const orig = urls.original || base;
      const clsUrl = urls.class || (base.includes("?") ? base + "&kind=class" : base + "?kind=class");
      const prevUrl = urls.preview || (base.includes("?") ? base + "&kind=preview" : base + "?kind=preview");
      parts.push(mk(orig, `下载 ${idx} 原始 GeoTIFF`, "original", idx, "primary"));
      parts.push(mk(clsUrl, `下载 ${idx} 分类图`, "class", idx, "ghost"));
      parts.push(mk(prevUrl, `下载 ${idx} 预览图`, "preview", idx, "ghost"));
    });
    const rd = d.created_by_run || (d.payload && d.payload.run_id) || "";
    actBox.innerHTML = parts.length
      ? parts.join("")
      : `<span class="hint">该版本报告无可下载的指数成果（运行编号：${escH(rd || "—")}）</span>`;
    box.style.display = "";
  }

  function diffText(d) {
    const lines = [];
    const a = d.a || {}, b = d.b || {};
    lines.push(`对比：第 ${a.version ?? "?"} 版 → 第 ${b.version ?? "?"} 版（${d.same_period ? "同一期间" : "跨期间"}）`);
    lines.push(d.summary && typeof d.summary === "string" ? `差异概览：${d.summary}` : "差异概览：无变化");
    const ic = d.indices || {};
    Object.entries(ic.changed || {}).forEach(([k, ch]) => {
      const ms = Object.entries(ch || {}).map(([m, v]) =>
        `${m}：${v.a} → ${v.b}${v.delta != null ? `（变化 ${v.delta}）` : ""}`).join("；");
      lines.push(`指数 ${k} 变化：${ms}`);
    });
    if ((ic.added || []).length) lines.push(`新增指数：${ic.added.join("、")}`);
    if ((ic.removed || []).length) lines.push(`移除指数：${ic.removed.join("、")}`);
    const pt = d.patches || {};
    lines.push(`图斑变化：新增 ${(pt.added || []).length} 个、减少 ${(pt.removed || []).length} 个、修改 ${(pt.changed || []).length} 个，面积差 ${pt.area_delta_m2 ?? 0} 平方米`);
    const ar = d.areas || {};
    Object.entries(ar.changed || {}).forEach(([k, v]) => {
      lines.push(`面积指标 ${k}：${v.a} → ${v.b}`);
    });
    return lines.join("\n");
  }

  function renderReportList() {
    table(q("#v2-r-table"), [
      { t: "项目", r: (r) => projName(r.project_id) },
      { t: "期间", k: "period" }, { t: "版本", r: (r) => `第 ${fmt(r.version)} 版` },
      { t: "状态", h: (r) => pill(r.status === "confirmed" ? "已确认" : "待复核",
          r.status === "confirmed" ? "confirmed" : "warn") },
      { t: "标题", k: "title" }, { t: "备注", k: "note" },
      { t: "操作", h: (r) => {
        const id = escH(r.report_id);
        return `<div class="v2-table-actions">
          <button class="btn small ghost" data-v2-act="r-open" data-id="${id}">查看</button>
          ${r.status === "confirmed" ? "" : `<button class="btn small ghost" data-v2-act="r-confirm" data-id="${id}">确认</button>`}
        </div>`;
      } },
    ], FLOW.reports, "暂无报告");
    [q("#v2-r-diff-a"), q("#v2-r-diff-b")].forEach((sel) => {
      if (!sel) return;
      const cur = sel.value;
      sel.innerHTML = FLOW.reports.map((r) =>
        `<option value="${escH(r.report_id)}">${escH(`${projName(r.project_id)} · ${r.period} · 第 ${r.version} 版（${r.status === "confirmed" ? "已确认" : "待复核"}）`)}</option>`).join("");
      if (cur) sel.value = cur;
    });
  }

  q("#v2-r-create") && q("#v2-r-create").addEventListener("click", async () => {
    try {
      const pid = q("#v2-r-project").value.trim();
      const period = q("#v2-r-period").value.trim();
      if (!pid || !period) throw new Error("项目编号与期间必填");
      await api("/api/reports/drafts", { method: "POST", body: {
        project_id: pid, period, payload: {}, note: q("#v2-r-note").value.trim(),
      } });
      setStatus("#v2-r-status", "已生成待复核版本");
      await loadReports();
    } catch (e) { setStatus("#v2-r-status", e.message, true); }
  });

  q("#v2-r-refresh") && q("#v2-r-refresh").addEventListener("click", () => loadReports().catch((e) => setStatus("#v2-r-status", e.message, true)));
  q("#v2-r-diff") && q("#v2-r-diff").addEventListener("click", async () => {
    try {
      const a = q("#v2-r-diff-a").value.trim(), b = q("#v2-r-diff-b").value.trim();
      if (!a || !b) throw new Error("请填写要对比的两个版本编号");
      const d = await api(`/api/reports/diff?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
      q("#v2-r-diff-out").textContent = diffText(d);
      setStatus("#v2-r-status", "已生成版本差异");
    } catch (e) { setStatus("#v2-r-status", e.message, true); }
  });

  document.addEventListener("click", async (ev) => {
    const btn = ev.target.closest && ev.target.closest("[data-v2-act]");
    if (!btn) return;
    const act = btn.dataset.v2Act, id = btn.dataset.id;
    if (!(act.startsWith("f-") || act.startsWith("r-"))) return;
    if (act === "r-dl") return;   // 原生下载链接：交给浏览器按 href 下载
    try {
      if (act === "f-open") { await openFlow(id); return; }
      if (act === "f-resume") { await api(`/api/flow/runs/${encodeURIComponent(id)}/resume`, { method: "POST" }); setStatus("#v2-f-status", "已断点恢复"); }
      else if (act === "f-retry") { await api(`/api/flow/runs/${encodeURIComponent(id)}/retry`, { method: "POST" }); setStatus("#v2-f-status", "已重试失败步骤"); }
      else if (act === "f-cancel") { await api(`/api/flow/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }); setStatus("#v2-f-status", "已请求取消"); }
      else if (act === "r-open") {
        const d = await api(`/api/reports/${encodeURIComponent(id)}`);
        q("#v2-r-diff-out").textContent = reportText(d);
        reportDetail(d);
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
      { t: "任务名称", k: "name" },
      { t: "任务类型", r: (s) => lbl("runKind", s.kind) },
      { t: "执行周期", r: (s) => {
        const c0 = s.cycle || "interval";
        if (c0 === "custom") return `每 ${s.interval_days ?? "—"} 天`;
        return lbl("cycle", c0);
      } },
      { t: "时区", r: (s) => lbl("tz", s.tz) },
      { t: "下次执行", r: (s) => fmtTs(s.next_run) },
      { t: "上次结果", r: (s) => (s.last_result || "—").slice(0, 80) },
      { t: "运行状态", h: (s) => s.paused ? pill("已暂停", "warn") : (s.enabled ? pill("启用", "ok") : pill("停用", "")) },
      { t: "操作", h: (s) => {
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
      if (kind === "project" && (!pid || !tid)) throw new Error("项目级调度需填写项目编号并选择监测模板");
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
        const lines = (d.next || []).map((x, i) =>
          `第 ${i + 1} 次：${x.iso || fmtTs(x.ts)}${x.period ? `（期次 ${x.period}）` : ""}`);
        q("#v2-sc-out").textContent = lines.length ? lines.join("\n") : "暂无后续执行时间";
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

  async function fillTemplateSelects() {
    try {
      const d = await api("/api/templates");
      TPL.items = d.items || [];
      [q("#v2-f-template"), q("#v2-sc-template")].forEach((sel) => {
        if (!sel) return;
        const cur = sel.value;
        sel.innerHTML = TPL.items.map((t) => `<option value="${escH(t.id)}">${escH(t.name)}</option>`).join("");
        if (cur && TPL.items.some((t) => t.id === cur)) sel.value = cur;
      });
    } catch (e) { /* 模板加载失败时保留空列表 */ }
  }

  async function initFlow() {
    try {
      if (!PROJ.list.length) await loadProjects().catch(() => {});
      await fillTemplateSelects();
      await loadFlows(); await loadReports(); await loadSchedulesV2();
    } catch (e) { setStatus("#v2-f-status", e.message, true); }
  }

  /* ================= 升级维护 ================= */
  function backupLabel(name) {
    const m = String(name || "").match(/backup_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})/);
    return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}` : String(name || "");
  }

  async function loadUpgrade() {
    const d = await api("/api/upgrade/status");
    const kvs = [["当前数据版本", d.schema_version], ["目标版本", d.target_version],
      ["是否需要迁移", d.needs_migration ? "是" : "否"],
      ["元数据文件数", Array.isArray(d.files) ? d.files.length : d.files],
      ["是否已有备份", d.has_backup ? "是" : "否"],
      ["可用备份包数", (d.backups || []).length]];
    renderKvs(q("#v2-u-status"), kvs);
    const sel = q("#v2-u-backups");
    sel.innerHTML = (d.backups || []).map((b) =>
      `<option value="${escH(b)}">${escH(backupLabel(b))}</option>`).join("");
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
    if (!confirm("确认执行数据迁移？迁移前会自动备份当前数据，可重复执行。")) return;
    try {
      setStatus("#v2-u-op-status", "正在迁移…");
      const d = await api("/api/upgrade/migrate", { method: "POST", body: { backup_first: true } });
      setStatus("#v2-u-op-status", "迁移完成，数据版本已更新");
      await loadUpgrade();
    } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  });
  q("#v2-u-rollback") && q("#v2-u-rollback").addEventListener("click", async () => {
    const b = q("#v2-u-backups").value;
    if (!b) { setStatus("#v2-u-op-status", "没有可用备份", true); return; }
    if (!confirm(`确认回退到备份（${backupLabel(b)}）？当前数据将被备份内容替换。`)) return;
    try {
      setStatus("#v2-u-op-status", "正在回退…");
      const d = await api("/api/upgrade/rollback", { method: "POST", body: { backup: b } });
      setStatus("#v2-u-op-status", "回退完成，数据已恢复至所选备份");
      await loadUpgrade();
    } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  });

  async function initUpgrade() {
    try { await loadUpgrade(); } catch (e) { setStatus("#v2-u-op-status", e.message, true); }
  }

  /* ================= 矿山业务（M06/M07/M08 + M10） ================= */
  const MIN = { patches: [], profile: null, report: null, parcel: null };

  function splitList(s) {
    return String(s || "").split(/[,，\s]+/).filter(Boolean);
  }

  function patchView(rows) {
    const PATCH_STATUS = {
      pending: "待复核", confirmed: "已确认", rejected: "已驳回", field_check: "需现场核查",
    };
    return (rows || []).map((p) => ({
      patch_id: p.patch_id,
      category: p.rule_label || "待判定",
      date: p.date || "",
      area_m2: p.area_m2 ?? p.area ?? null,
      review: PATCH_STATUS[p.review_status] || p.review_label
        || lbl("status", p.review_status || "pending"),
      reason: p.review_reason || "",
      history_n: (p.review_history || []).length,
      _raw: p,
    }));
  }

  q("#v2-mz-run") && q("#v2-mz-run").addEventListener("click", async () => {
    try {
      const projectId = q("#v2-mz-project").value.trim();
      if (!projectId) throw new Error("请填写项目编号");
      const sceneIds = Array.from((q("#v2-mz-scenes") || {}).selectedOptions || []).map((o) => o.value);
      if (!sceneIds.length) throw new Error("请先选择参与统计的场景");
      const indices = splitList(q("#v2-mz-indices").value);
      if (!indices.length) throw new Error("请填写至少一个指数");
      const periodName = (q("#v2-mz-period") || {}).value || "";
      const specs = sceneIds.map((sid, i) => ({
        period: periodName.trim() || `第 ${i + 1} 期`, scene_id: sid, indices }));
      setStatus("#v2-mz-status", "计算中…");
      const d = await api("/api/mining/v15/zonal-stats", { method: "POST", body: {
        project_id: projectId, specs, unit: q("#v2-mz-unit").value,
        summary_mode: q("#v2-mz-summary").value,
        export: !!q("#v2-mz-export").checked,
        formats: q("#v2-mz-export").checked ? ["xlsx", "csv", "shp", "gpkg"] : undefined,
      } });
      const n = d.files ? Object.keys(d.files).length : 0;
      setStatus("#v2-mz-status", n ? `计算完成，已导出 ${n} 个成果文件` : "计算完成");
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
        { t: "出现日期", k: "date" },
        { t: "面积 m²", k: "area_m2" }, { t: "复核状态", k: "review" },
        { t: "复核理由", k: "reason" }, { t: "轨迹", k: "history_n" },
      ], patchView(MIN.patches), "未提取到候选图斑");
      q("#v2-mp-out").textContent = d.disclaimer || "";
      setStatus("#v2-mp-status", `提取完成：共 ${MIN.patches.length} 个候选图斑（仅为线索，不自动判定违规）`);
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
        project_id: q("#v2-mp-project").value.trim() || undefined,
      } });
      MIN.patches = d.patches || MIN.patches;
      table(q("#v2-mp-table"), [
        { t: "图斑 ID", k: "patch_id" }, { t: "类别", k: "category" },
        { t: "出现日期", k: "date" },
        { t: "面积 m²", k: "area_m2" }, { t: "复核状态", k: "review" },
        { t: "复核理由", k: "reason" }, { t: "轨迹", k: "history_n" },
      ], patchView(MIN.patches), "暂无图斑");
      const conf = (d.confirmed && typeof d.confirmed === "object")
        ? d.confirmed.confirmed_area : d.confirmed;
      setStatus("#v2-mp-review-status", `已复核；确认面积合计 ${fmt(conf)} m²`);
    } catch (e) { setStatus("#v2-mp-review-status", e.message, true); }
  });

  q("#v2-mp-export") && q("#v2-mp-export").addEventListener("click", async () => {
    try {
      if (!MIN.patches.length) throw new Error("请先提取图斑");
      if (!MIN.profile) throw new Error("缺少图斑对应的栅格范围信息，无法导出矢量");
      await api("/api/mining/v15/patches/export", { method: "POST", body: {
        patches: MIN.patches, profile: MIN.profile,
        formats: ["gpkg", "shp", "csv"],
      } });
      setStatus("#v2-mp-status", "图斑已导出为矢量成果（GPKG / SHP / CSV）");
    } catch (e) { setStatus("#v2-mp-status", e.message, true); }
  });

  function renderLinks(sel, items) {
    const box = q(sel);
    if (!box) return;
    box.textContent = "";
    const arr = (items || []).filter((x) => x && x.url);
    if (!arr.length) { box.textContent = "（无下载链接）"; return; }
    arr.forEach((x) => {
      const a = document.createElement("a");
      a.href = x.url;
      a.target = "_blank";
      a.rel = "noopener";
      a.className = "btn ghost";
      a.textContent = x.label || "下载";
      box.appendChild(a);
      box.appendChild(document.createTextNode(" "));
    });
  }

  function sceneDateOf(sid) {
    const arr = SCENE_CACHE || [];
    const s = arr.find((x) => String(x.scene_id) === String(sid));
    return (s && (s.date || s.acquisition_date)) || String(sid);
  }

  function trendTextView(tr) {
    if (!tr) return "暂无趋势数据";
    const curve = (tr.trend_curve || []).map((x) =>
      `${x.period || "?"}：${x.value == null ? "缺测" : fmt(x.value)}（${x.source || ""}）`);
    const stacks = (tr.grade_stacks || []).map((x) =>
      `${x.period || "?"}：` + (x.grades || []).map((g) => `L${g.level}=${g.pixels}px`).join(" "));
    return "年度趋势曲线：\n" + (curve.length ? curve.join("\n") : "（无序列数据）")
      + "\n\n等级面积堆叠：\n" + (stacks.length ? stacks.join("\n") : "（无序列数据）")
      + (tr.disclaimer ? "\n\n" + tr.disclaimer : "");
  }

  function reclamationBody() {
    const before = q("#v2-mr-before").value.trim();
    const after = (q("#v2-mr-after") || {}).value ? q("#v2-mr-after").value.trim() : "";
    const cur = q("#v2-mr-current").value.trim();
    const ctrl = (q("#v2-mr-control") || {}).value ? q("#v2-mr-control").value.trim() : "";
    const indices = splitList(q("#v2-mr-indices").value);
    if (!before && !cur) throw new Error("至少填写前期或当前场景");
    if (!indices.length) throw new Error("指数必填");
    const projId = ((q("#v2-mr-project") || {}).value || "").trim();
    const scopeSel = ((q("#v2-mr-scope") || {}).value || "zone").trim();
    const zoneId = ((q("#v2-mr-zone") || {}).value || "").trim();
    const geoTxt = ((q("#v2-mr-geo") || {}).value || "").trim();
    const parcelId = q("#v2-mr-parcel").value.trim();
    const body = {
      project_id: projId || undefined,
      parcel_id: parcelId || undefined,
      name: q("#v2-mr-name").value.trim(),
      implementation_date: q("#v2-mr-date").value || undefined,
      indices,
      before: before ? { scene_id: before, date: sceneDateOf(before) } : undefined,
      after: after ? { scene_id: after, date: sceneDateOf(after) } : undefined,
      current: cur ? { scene_id: cur, date: sceneDateOf(cur) } : undefined,
    };
    if (scopeSel === "full") {
      body.scope = "full";
    } else if (scopeSel === "geometry") {
      if (!geoTxt) throw new Error("范围模式为显式几何时必须填写评价范围 GeoJSON");
      try { body.geometry = JSON.parse(geoTxt); }
      catch (e) { throw new Error("评价范围几何不是合法 JSON：" + e.message); }
      body.scope = "geometry";
      const geoCrs = ((q("#v2-mr-geo-crs") || {}).value || "").trim();
      if (geoCrs) body.geometry_crs = geoCrs;
    } else {
      // R4-02 收尾：显式分区模式前后端独立校验 project_id 与 zone_id，parcel_id 不得静默代填
      if (!projId) throw new Error("按项目分区评价时须填写项目编号");
      if (!zoneId) throw new Error("按项目分区评价时须填写分区编号（不能用地块编号代替）");
      body.scope = "zone";
      body.project_id = projId;
      body.zone_id = zoneId;
    }
    // 项目参数快照：页面显式选择的 FVC 端元/参数随请求送达实际计算；未选“跟随项目”时提交 options.params
    const emMode = ((q("#v2-mr-em-mode") || {}).value || "project").trim();
    if (emMode && emMode !== "project") {
      const fvc = { endmember: emMode };
      if (emMode === "fixed") {
        const soil = parseFloat((q("#v2-mr-em-soil") || {}).value);
        const veg = parseFloat((q("#v2-mr-em-veg") || {}).value);
        if (!Number.isFinite(soil) || !Number.isFinite(veg)) {
          throw new Error("固定端元须填写有效的 soil 与 veg 数值");
        }
        fvc.soil = soil;
        fvc.veg = veg;
      }
      body.options = Object.assign({}, body.options || {}, { params: { FVC: fvc } });
    }
    if (((q("#v2-mr-params-save") || {}).checked)) body.save_project_params = true;
    if (ctrl) {
      const c = { scene_id: ctrl, date: sceneDateOf(ctrl) };
      const geoTxt = ((q("#v2-mr-control-geo") || {}).value || "").trim();
      if (geoTxt) {
        try { c.geojson = JSON.parse(geoTxt); }
        catch (e) { throw new Error("对照区几何不是合法 JSON：" + e.message); }
      }
      const cCrs = ((q("#v2-mr-control-crs") || {}).value || "").trim();
      if (cCrs) c.geometry_crs = cCrs;
      body.control = c;
    }
    const seriesSel = q("#v2-mr-series");
    const seriesIds = seriesSel ? Array.from(seriesSel.selectedOptions || []).map((o) => o.value) : [];
    if (seriesIds.length) {
      body.series = seriesIds.map((sid) => ({ scene_id: sid, date: sceneDateOf(sid) }));
    }
    return body;
  }

  function indicatorValueText(val) {
    if (val == null) return "";
    if (typeof val === "object") {
      if ("meet_ratio" in val) {
        return `达标占比 ${fmt(val.meet_ratio)}，最长连续达标 ${val.longest_consecutive} 期，波动 ${fmt(val.fluctuation)}`;
      }
      return Object.keys(val).map((k) => `${k}=${typeof val[k] === "object" ? JSON.stringify(val[k]) : val[k]}`).join("，");
    }
    return fmt(val);
  }

  q("#v2-mr-eval") && q("#v2-mr-eval").addEventListener("click", async () => {
    try {
      setStatus("#v2-mr-status", "评价中…");
      const body = await reclamationBody();
      const d = await api("/api/mining/v15/reclamation/evaluate", { method: "POST", body });
      MIN.report = d;
      MIN.parcel = body;
      const inds = d.indicators || {};
      const rows = Object.keys(inds).map((k) => {
        const v = inds[k] || {};
        const computed = v.computed !== false && v.value != null;
        return {
          label: v.label || "指标",
          value: computed ? indicatorValueText(v.value) + (v.unit ? ` ${v.unit}` : "") : "无法计算",
          quality: v.quality_label || "—",
          reason: v.reason || "",
        };
      });
      table(q("#v2-mr-table"), [
        { t: "指标", k: "label" }, { t: "数值", k: "value" },
        { t: "质量", k: "quality" }, { t: "说明", k: "reason" },
      ], rows, "暂无指标结果");
      q("#v2-mr-out").textContent = d.disclaimer || "";
      if (q("#v2-mr-params-out")) {
        const ps = d.params_snapshot || {};
        const parts = [`参数快照 ${ps.version || "-"}：${ps.method_label || "默认参数"}（来源 ${ps.source || "-"}）`];
        const resolved = ps.resolved_endmembers || {};
        Object.keys(resolved).forEach((k) => {
          const x = resolved[k] || {};
          parts.push(`${k}:${x.scene_id || "-"} soil=${x.soil} veg=${x.veg} ${x.method || ""} (${x.version || "-"})`);
        });
        q("#v2-mr-params-out").textContent = parts.join("；");
      }
      if (d.trend) {
        q("#v2-mr-trend-out").textContent = trendTextView(d.trend);
      }
      const nOk = rows.filter((r) => r.value !== "无法计算").length;
      setStatus("#v2-mr-status", `复垦评价完成：${nOk}/${rows.length} 项可计算（含对照区/序列/趋势）；参数版本 ${d.params_version || "-"}`);
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  q("#v2-mr-report") && q("#v2-mr-report").addEventListener("click", async () => {
    try {
      if (!MIN.report) throw new Error("请先执行复垦评价");
      setStatus("#v2-mr-status", "生成复垦报告…");
      const ps = MIN.report.params_snapshot || {};
      const pid = (MIN.parcel || {}).project_id || ((q("#v2-mr-project") || {}).value || "").trim();
      const period = ((q("#v2-mr-date") || {}).value || "").trim() || (ps.version || "复垦评价");
      const title = ((q("#v2-mr-name") || {}).value || "").trim() + "复垦监测报告";
      const report = {
        title,
        project: { name: pid || "复垦评价", period, batch_id: ps.version || "-" },
        overview: `复垦评价报告；参数快照版本 ${ps.version || "-"}，端元方法 ${ps.method_label || "-"}。`,
        data_inventory: [], methods: [], quality: {}, thematic_results: [],
        zoning_stats: [], cross_period_stats: [], reclamation: MIN.report,
        params_snapshot: ps, patches: [], limitations: ["遥感结果仅作线索，未经现场核查不得宣称成因或治理验收"],
        review_opinion: "", attachment_index: [],
      };
      const d = await api("/api/reporting/report", { method: "POST", body: {
        project_id: pid || undefined, params_snapshot: ps, report,
      } });
      MIN.reportFile = d;
      const links = [];
      if (d.docx_url) links.push({ label: "复垦报告 Word", url: d.docx_url });
      if (d.pdf_url) links.push({ label: "复垦报告 PDF", url: d.pdf_url });
      renderLinks("#v2-mr-links", links);
      setStatus("#v2-mr-status", `复垦报告已生成：参数版本 ${d.params_version || ps.version || "-"}`);
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  q("#v2-mr-archive") && q("#v2-mr-archive").addEventListener("click", async () => {
    try {
      if (!MIN.report) throw new Error("请先执行复垦评价");
      setStatus("#v2-mr-status", "归档复垦成果…");
      const ps = MIN.report.params_snapshot || {};
      const pid = (MIN.parcel || {}).project_id || ((q("#v2-mr-project") || {}).value || "").trim();
      const period = ((q("#v2-mr-date") || {}).value || "").trim() || (ps.version || "复垦评价");
      const items = [];
      if (MIN.reportFile && MIN.reportFile.docx) {
        items.push({ id: "report_docx", category: "10监测报告", src: MIN.reportFile.docx });
      }
      if (MIN.reportFile && MIN.reportFile.pdf) {
        items.push({ id: "report_pdf", category: "10监测报告", src: MIN.reportFile.pdf });
      }
      const d = await api("/api/reporting/archive", { method: "POST", body: {
        meta: { project: pid || undefined, period, params_version: ps.version || "-",
                params_snapshot: ps, archive_mode: "full_batch" },
        reclamation: MIN.report, params_snapshot: ps, items,
      } });
      const links = [];
      if (d.download_url) links.push({ label: "复垦归档包 ZIP", url: d.download_url });
      renderLinks("#v2-mr-links", links);
      setStatus("#v2-mr-status", `复垦成果已归档：参数版本 ${ps.version || d.params_version || "-"}`);
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  q("#v2-mr-trend") && q("#v2-mr-trend").addEventListener("click", async () => {
    try {
      if (!MIN.report) throw new Error("请先执行复垦评价");
      const d = await api("/api/mining/v15/reclamation/trend", { method: "POST", body: {
        report: MIN.report, parcel: MIN.parcel || {},
      } });
      q("#v2-mr-trend-out").textContent = trendTextView(d);
      setStatus("#v2-mr-status", `趋势数据已生成：${(d.trend_curve || []).length} 期趋势、`
        + `${(d.grade_stacks || []).length} 期等级堆叠`);
    } catch (e) { setStatus("#v2-mr-status", e.message, true); }
  });

  function resultText(d) {
    const lines = [];
    if (d.report_id) lines.push("报告版本：" + d.report_id + (d.version ? " v" + d.version : ""));
    if (d.status) lines.push("状态：" + d.status);
    ["png", "pdf", "docx", "zip"].forEach((k) => { if (d[k]) lines.push(k.toUpperCase() + "：" + d[k]); });
    if (d.files && typeof d.files === "object") {
      Object.keys(d.files).forEach((k) => { if (d.files[k]) lines.push(k + "：" + d.files[k]); });
    }
    if (d.count != null) lines.push("数量：" + d.count);
    if (d.items && d.items.length != null) lines.push("条目：" + d.items.length);
    if (d.run_ids && d.run_ids.length) lines.push("运行编号：" + d.run_ids.join("、"));
    if (d.paper && d.orientation) lines.push("版式：" + d.paper + " " + d.orientation);
    if (!lines.length) lines.push("已完成");
    return lines.join("\n");
  }

  q("#v2-mt-run") && q("#v2-mt-run").addEventListener("click", async () => {
    try {
      const kind = q("#v2-mt-kind").value;
      const title = q("#v2-mt-title").value.trim();
      const proj = ((q("#v2-mt-project") || {}).value || "").trim();
      const period = ((q("#v2-mt-period") || {}).value || "").trim();
      const runId = ((q("#v2-mt-runid") || {}).value || "").trim();
      const layer = ((q("#v2-mt-index") || {}).value || "").trim();
      const reportId = ((q("#v2-mt-reportid") || {}).value || "").trim();
      const maptype = ((q("#v2-mt-maptype") || {}).value) || "single";
      const basePeriod = ((q("#v2-mt-baseperiod") || {}).value || "").trim();
      const zone = ((q("#v2-mt-zone") || {}).value || "").trim();
      const paper = ((q("#v2-mt-paper") || {}).value) || "A4";
      const orientation = ((q("#v2-mt-orient") || {}).value) || "landscape";
      let payload = {};
      if (kind === "map") {
        if (!proj && !runId) throw new Error("出图需先选择项目与期次（或运行编号），系统从运行记录取图层");
        if (maptype === "compare" || maptype === "difference") {
          if (!basePeriod) throw new Error("多期对比/差值必须填写对比基准期");
        }
        payload = {
          project_id: proj || undefined, period: period || undefined,
          run_id: runId || undefined, index: layer || undefined,
          kind: maptype, base_period: basePeriod || undefined,
          zone_id: zone || undefined, paper, orientation,
          title: title || undefined,
        };
      } else if (kind === "report") {
        if (reportId) payload = { report_id: reportId, title: title || undefined };
        else if (proj || runId) {
          payload = { project_id: proj || undefined, period: period || undefined,
                      run_id: runId || undefined, report: { title: title || undefined } };
        } else payload = { report: { title: title || undefined } };
      } else if (kind === "gis-bundle") {
        if (!proj && !runId) throw new Error("成果打包需先选择项目与期次（或运行编号）");
        payload = { project_id: proj || undefined, period: period || undefined,
                    run_id: runId || undefined, bundle_name: title || "gis_bundle" };
      } else if (kind === "archive") {
        payload = { meta: { project: proj || undefined, period: period || undefined,
                            metric: layer || undefined, title: title || undefined },
                    items: [] };
      }
      setStatus("#v2-mt-status", "执行中…");
      renderLinks("#v2-mt-links", []);
      q("#v2-mt-out").textContent = "";
      let url = `/api/reporting/${kind}`;
      if (kind === "archive") {
        let rid = reportId;
        if (!rid && proj) {
          const qs = new URLSearchParams({ project_id: proj });
          if (period) qs.set("period", period);
          const lr = await api(`/api/reports?${qs.toString()}`);
          const items = (lr.items || []).slice().sort((a, b) => (b.version || 0) - (a.version || 0));
          if (items.length) rid = items[0].report_id;
        }
        if (rid) url = `/api/reports/${encodeURIComponent(rid)}/archive`;
      }
      const d = await api(url, { method: "POST", body: payload });
      const links = [];
      if (d.png_url) links.push({ label: "PNG 专题图", url: d.png_url });
      if (d.pdf_url) links.push({ label: "PDF 专题图", url: d.pdf_url });
      if (d.docx_url) links.push({ label: "Word 报告", url: d.docx_url });
      if (d.download_url) links.push({ label: "下载成果包", url: d.download_url });
      renderLinks("#v2-mt-links", links);
      q("#v2-mt-out").textContent = resultText(d);
      const ridMsg = d.report_id ? `，报告版本 ${d.report_id}` : "";
      setStatus("#v2-mt-status", links.length ? `已完成，可下载 ${links.length} 个文件${ridMsg}` : `已完成${ridMsg}`);
    } catch (e) {
      renderLinks("#v2-mt-links", []);
      q("#v2-mt-out").textContent = "";
      setStatus("#v2-mt-status", e.message, true);
    }
  });

  q("#v2-mt-archives") && q("#v2-mt-archives").addEventListener("click", async () => {
    try {
      const d = await api("/api/reporting/archives");
      const items = d.items || [];
      const names = items.map((x) => (typeof x === "string" ? x : (x.name || x.file || ""))).filter(Boolean);
      q("#v2-mt-out").textContent = names.length ? "归档包：\n" + names.join("\n") : "暂无归档包";
      renderLinks("#v2-mt-links", names.map((n) => ({
        label: n, url: `/api/reporting/file?path=${encodeURIComponent("archives/" + n)}`,
      })));
      setStatus("#v2-mt-status", `共 ${items.length} 个归档包`);
    } catch (e) { setStatus("#v2-mt-status", e.message, true); }
  });

  async function initMiningV15() {
    // 初次进入仅加载场景候选与归档列表，避免无谓计算
    try {
      await fillScenePicker(q("#v2-mz-scenes"), null);
      await fillScenePicker(q("#v2-mp-before"));
      await fillScenePicker(q("#v2-mp-after"));
      await fillScenePicker(q("#v2-mr-before"));
      await fillScenePicker(q("#v2-mr-after"));
      await fillScenePicker(q("#v2-mr-current"));
      await fillScenePicker(q("#v2-mr-control"));
      await fillScenePicker(q("#v2-mr-series"));
      if (!PROJ.list.length) await loadProjects().catch(() => {});
    } catch (e) { /* 场景加载失败不影响后续 */ }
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
