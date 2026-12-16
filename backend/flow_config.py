"""项目级流程的统一配置解析（手动页面与周期调度共用）。

职责：
1. 按项目时区与期次生成检索起止日期（period_window）；
2. 按期次选择生效边界（effective_date <= 期次结束日），保留带孔原始几何与版本；
3. 渲染模板版本快照（spec_hash、依赖可用性、公式变体入口与参数、阈值）；
4. 在创建运行记录之前汇总所有缺条件提示（可操作、逐条列出），不静默降级；
5. 为调度与手动请求生成完全一致的 config / template 快照。
"""
from __future__ import annotations

import calendar
import copy
from datetime import date, datetime, timedelta

from . import cycle as cycle_mod
from . import projects as projects_mod
from . import templates as templates_mod

# 模板边界优先级兜底（模板未声明或项目缺少该类型时）
_DEFAULT_KIND_ORDER = ["monitoring", "mining_right", "eco_restoration", "buffer"]


class FlowConfigError(ValueError):
    """流程配置缺条件/非法；problems 为逐条可操作提示。"""

    def __init__(self, problems, message: str | None = None):
        self.problems = list(problems or [])
        msg = message or ("；".join(self.problems) or "流程配置不完整")
        super().__init__(msg)


def _parse_period_window(period: str, cycle: str = "monthly"):
    p = str(period or "").strip()
    cyc = str(cycle or "monthly").lower()
    # 1) 显式日期
    if len(p) == 10 and p[4] == "-" and p[7] == "-":
        d = date.fromisoformat(p)
        return d, d
    # 2) 3 天周期：YYYY-3Dnnn
    if "-3d" in p.lower():
        try:
            y_s, k_s = p.split("-", 1)
            k = int(k_s[2:])
            d0 = date(int(y_s), 1, 1)   # 占位，下面按锚点重算
            from .cycle import _ANCHOR_3DAY
            # 该年的 3D 序号以锚点起算，直接按编号反推并确认年份
            d = _ANCHOR_3DAY + timedelta(days=k * 3)
            return d, d + timedelta(days=2)
        except Exception:
            pass
    # 3) 周：YYYY-Www
    if "-w" in p.lower():
        try:
            y_s, w_s = p.split("-", 1)
            y = int(y_s)
            w = int(w_s[1:])
            d1 = date.fromisocalendar(y, w, 1)
            return d1, d1 + timedelta(days=6)
        except Exception:
            pass
    # 4) 季度：YYYY-Qn
    if "-q" in p.lower():
        try:
            y_s, q_s = p.split("-", 1)
            y = int(y_s)
            q = int(q_s[1:])
            m1 = (q - 1) * 3 + 1
            d1 = date(y, m1, 1)
            m3 = m1 + 2
            d2 = date(y, m3, calendar.monthrange(y, m3)[1])
            return d1, d2
        except Exception:
            pass
    # 5) 年月：YYYY-MM
    if len(p) == 7 and p[4] == "-":
        try:
            y, m = int(p[:4]), int(p[5:7])
            d1 = date(y, m, 1)
            d2 = date(y, m, calendar.monthrange(y, m)[1])
            return d1, d2
        except Exception:
            pass
    # 6) 年：YYYY
    if len(p) == 4 and p.isdigit():
        y = int(p)
        return date(y, 1, 1), date(y, 12, 31)
    raise FlowConfigError([f"期次格式无法解析：{period!r}（支持 2025-01、2025-Q1、2025、2025-W07、2025-01-15）"])


def period_window(period: str, cycle: str = "monthly", tz: str = "Asia/Shanghai") -> dict:
    """按项目业务时区解析期次起止日期（含起止，YYYY-MM-DD）。"""
    d1, d2 = _parse_period_window(period, cycle)
    return {"period": str(period), "cycle": cycle, "tz": tz or "Asia/Shanghai",
            "start": d1.isoformat(), "end": d2.isoformat()}


def _date_str(value) -> str:
    return str(value or "")[:10]


def resolve_boundary(project_id: str, template_spec: dict, period_end: str,
                     allow_future: bool | None = None) -> dict:
    """按期次选择生效边界：effective_date <= 期次结束日；同类取最新生效/最高版本。

    N02 修复：没有当期有效边界时默认阻断并提示补录，禁止静默套用未来版本。
    只有业务显式选择回溯（allow_future=True，或 template_spec.boundary_retrospective）
    才允许用未来版本，并在返回值标注 retrospective 与计算口径，供报告单列说明。
    """
    bnds = projects_mod.list_boundaries(project_id)
    if not bnds:
        raise FlowConfigError([
            "项目缺少边界（bbox），无法检索：请先在「项目与边界」上传"
            "监测范围（monitoring）等完整几何边界"])
    end_s = _date_str(period_end)
    applicable = [b for b in bnds
                  if (not b.get("effective_date")) or _date_str(b.get("effective_date")) <= end_s]
    retrospective = False
    notice = ""
    if not applicable:
        future = sorted(bnds, key=lambda b: (_date_str(b.get("effective_date")),
                                             int(b.get("version") or 1)))
        dates = ", ".join(sorted({_date_str(b.get("effective_date"))
                                  for b in future if b.get("effective_date")})) or "未标注生效日"
        if allow_future is None:
            allow_future = bool(template_spec.get("boundary_retrospective"))
        if not allow_future:
            raise FlowConfigError([
                f"期次结束日 {end_s} 没有已生效的监测边界（现有版本生效日：{dates}），"
                "无法用未来边界计算历史期次：请补录当期有效边界，或在明确知悉口径后"
                "选择“允许现状边界回溯”（单列计算依据写入报告）"])
        applicable = future
        retrospective = True
        notice = (f"期次 {end_s} 无当期生效边界，按显式选择回溯使用未来版本"
                  f"（生效日 {dates}）；计算口径：以现状边界近似历史范围，"
                  "结果仅供回溯参考，须在报告单列说明")
    order = list(template_spec.get("boundaries") or []) + _DEFAULT_KIND_ORDER
    seen = []
    for k in order:
        if k not in seen:
            seen.append(k)
    chosen = None
    for kind in seen:
        cands = [b for b in applicable if b.get("kind") == kind]
        if not cands:
            continue
        cands.sort(key=lambda b: (_date_str(b.get("effective_date")),
                                  int(b.get("version") or 1),
                                  str(b.get("created") or "")))
        chosen = cands[-1]
        break
    if chosen is None:
        raise FlowConfigError(["项目边界类型与模板要求不匹配：请上传模板适用的边界类型"])
    if not chosen.get("geojson"):
        raise FlowConfigError([
            f"生效边界「{chosen.get('name') or chosen.get('kind')}」为旧版近似记录"
            "（仅有外包框），缺少完整几何：请重新上传完整边界后再发起流程"])
    clip = {
        "name": chosen.get("name") or chosen.get("kind"),
        "bbox": chosen.get("bbox"),
        "area_km2": chosen.get("area_km2"),
        "geojson": chosen.get("geojson"),
        "all_touched": False,
        "boundary_id": chosen.get("boundary_id"),
        "boundary_version": chosen.get("version"),
        "kind": chosen.get("kind"),
        "effective_date": chosen.get("effective_date"),
    }
    if retrospective:
        clip["retrospective"] = True
        clip["calculation_note"] = notice
    return {"boundary": chosen, "clip": clip,
            "retrospective": retrospective, "notice": notice}


def _template_ref(template_ref, project: dict):
    ref = template_ref
    if ref in (None, "", {}):
        ref = project.get("template")
    if isinstance(ref, str):
        return {"id": ref}
    if isinstance(ref, dict):
        return {"id": ref.get("id") or ref.get("template_id"),
                "version": ref.get("version")}
    return {"id": None}


def _resolve_tvdi_baseline(tid: str, version, tpl: dict, params: dict) -> list[str]:
    """检查模板中 TVDI 固定干湿边是否有基准；无则注入已冻结基准或返回提示。"""
    problems = []
    tv = params.get("TVDI")
    if not isinstance(tv, dict) or str(tv.get("edge_mode") or "") != "fixed":
        return problems
    if tv.get("edge_fixed"):
        return problems
    stored = None
    try:
        stored = templates_mod.get_tvdi_baseline(tid, version)
    except Exception:
        stored = None
    if not stored:
        base = ((tpl.get("spec") or {}).get("baseline") or {})
        stored = base.get("edge_fixed") or base.get("tvdi_edge_fixed")
    if stored:
        tv = dict(tv)
        tv["edge_fixed"] = copy.deepcopy(stored)
        params["TVDI"] = tv
        return problems
    problems.append(
        "模板「矿区干旱」的 TVDI 固定干湿边尚未标定：请先在「监测模板」选择"
        "基准景拟合干湿边并冻结基准（或在模板基准中写入 dry/wet/ndvi 系数），"
        "系统不会静默切换为逐景拟合")
    return problems


def build_project_run_config(project_id: str, period: str, template_ref=None, *,
                             cycle: str | None = None, source: str | None = None,
                             overrides: dict | None = None,
                             item: dict | None = None) -> dict:
    """解析项目+期间+模板 → 统一运行配置与模板快照（不落盘、不创建运行）。"""
    item = item or {}
    overrides = overrides or {}
    problems: list[str] = []
    if not str(project_id or "").strip():
        raise FlowConfigError(["project_id 不能为空"])
    project = projects_mod.get_project(project_id)
    if not project:
        raise FlowConfigError([f"项目不存在：{project_id}"])

    tz = (overrides.get("tz") or item.get("tz") or project.get("timezone")
          or cycle_mod.DEFAULT_TZ)
    cyc = (cycle or overrides.get("cycle") or item.get("cycle")
           or project.get("cycle") or "monthly")
    try:
        win = period_window(period, cyc, tz)
    except FlowConfigError as e:
        raise e

    ref = _template_ref(template_ref, project)
    tid = str(ref.get("id") or "").strip()
    if not tid:
        raise FlowConfigError(["缺少监测模板：请选择项目监测模板后再发起流程"])
    src = (source or overrides.get("source") or item.get("source")
           or project.get("default_source") or "sentinel")
    src = str(src).strip().lower()
    if src not in ("sentinel", "landsat"):
        raise FlowConfigError([
            f"数据源 {src} 不支持项目级流程自动检索：仅支持 sentinel（哨兵-2）或 landsat（Landsat 8/9）"])

    try:
        tpl = templates_mod.render_template(
            tid, ref.get("version"), overrides=overrides.get("template_overrides"),
            sensor=src)
    except Exception as e:
        raise FlowConfigError([f"监测模板不可用（{tid}）：{e}"])
    spec = tpl["spec"]
    deps = tpl["dependencies"]
    entries, params, unavailable = [], {}, []
    for row in deps.get("indices") or []:
        if row.get("status") in ("ok", "degraded"):
            e = row["entry"]
            if e not in entries:
                entries.append(e)
            p = copy.deepcopy((spec.get("index_params") or {}).get(row["index"]) or {})
            if row.get("formula"):
                p["formula"] = row["formula"]
            params[e] = p
        else:
            unavailable.append({"index": row.get("index"), "entry": row.get("entry"),
                                "status": row.get("status"), "reason": row.get("reason")})
    if not entries:
        detail = "；".join(f"{x['index']}：{x['reason']}" for x in unavailable[:3])
        raise FlowConfigError([
            f"模板「{tpl.get('template_name') or tid}」在数据源 {src} 下没有可执行指数"
            + (f"（{detail}）" if detail else "")])

    problems.extend(_resolve_tvdi_baseline(tid, ref.get("version"), tpl, params))

    # N02：回溯使用未来边界必须显式声明（overrides/条目/模板三处任一开启），
    # 否则无当期有效边界时直接阻断；开启后计算口径写入配置与报告。
    allow_future = overrides.get("boundary_retrospective")
    if allow_future is None:
        allow_future = item.get("boundary_retrospective")
    try:
        bres = resolve_boundary(project_id, spec, win["end"],
                                allow_future=allow_future)
    except FlowConfigError as e:
        problems.extend(e.problems)
        bres = None

    # 期间窗口作用于检索与场景日期校验
    th = spec.get("thresholds") or {}
    tcfg = spec.get("time") or {}
    days = item.get("days") if item.get("days") is not None else None
    days = days if days is not None else overrides.get("days")
    if days is None:
        days = int(tcfg.get("window_days") or 30)
    max_cloud = item.get("max_cloud") if item.get("max_cloud") is not None else None
    if max_cloud is None:
        max_cloud = overrides.get("max_cloud", th.get("cloud_max", 20))
    min_cov = item.get("min_coverage") if item.get("min_coverage") is not None else None
    if min_cov is None:
        min_cov = overrides.get("min_coverage", th.get("min_coverage", 80))
    limit = item.get("limit") if item.get("limit") is not None else None
    if limit is None:
        limit = overrides.get("limit", 10)

    pre = copy.deepcopy(spec.get("preprocessing") or {})
    gopts = copy.deepcopy(spec.get("preprocessing") or {})
    if pre.get("cloud_mask") is False:
        gopts["mask"] = "none"

    if bres:
        clip = bres["clip"]
        bbox = clip.get("bbox")
        bver = clip.get("boundary_version")
        bid = clip.get("boundary_id")
        boundary_notice = bres.get("notice") or ""
    else:
        clip, bbox, bver, bid, boundary_notice = None, None, None, None, ""

    cfg = {
        "bbox": bbox, "clip": clip,
        "days": int(days or 30),
        "source": src, "limit": int(limit),
        "max_cloud": float(max_cloud if max_cloud is not None else 20),
        "min_coverage": float(min_cov if min_cov is not None else 80),
        "indices": entries, "params": params,
        "gopts": gopts,
        "format": _default_format(src),
        "period": str(period), "cycle": cyc, "timezone": tz,
        "period_window": win,
        "boundary_id": bid, "boundary_version": bver,
        "boundary_retrospective": bool(bres and bres.get("retrospective")),
        "boundary_notice": boundary_notice,
        "unavailable": unavailable,
        "template_id": tid,
    }
    template_snap = {
        "id": tpl["template_id"], "version": tpl["template_version"],
        "spec_hash": tpl["spec_hash"],
        "name": tpl.get("template_name"),
    }
    if problems:
        raise FlowConfigError(problems)
    return {"config": cfg, "template": template_snap, "period_window": win,
            "boundary": bres["boundary"] if bres else None, "params": params,
            "entries": entries, "unavailable": unavailable, "project": project,
            "cycle": cyc, "tz": tz, "source": src, "template_render": tpl}


def _default_format(source: str) -> str:
    try:
        from .config import get_default_format
        return get_default_format(source)
    except Exception:
        return "bands"


def create_project_flow_run(project_id: str, period: str, template_ref=None, *,
                            trigger: str = "manual", cycle: str | None = None,
                            source: str | None = None,
                            overrides: dict | None = None,
                            policy: dict | None = None, force: bool = False,
                            item: dict | None = None):
    """先用统一解析器校验/生成快照，再创建运行记录；缺条件在创建前拒绝。"""
    resolved = build_project_run_config(
        project_id, period, template_ref, cycle=cycle, source=source,
        overrides=overrides, item=item)
    from . import flow
    run = flow.create_run(
        project_id, period, template=resolved["template"],
        cycle=resolved["cycle"], boundary_version=resolved["config"].get("boundary_version"),
        params=resolved["params"], config=resolved["config"],
        policy=policy, trigger=trigger, force=force)
    return run, resolved
