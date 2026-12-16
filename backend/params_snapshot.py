"""项目参数快照（R4-02 收尾 / 参数版本贯通）

把一次评价实际采用的参数固化成可审计快照，供接口 JSON、页面、报告与归档共用：

    {
      "schema": "rs-system-params-snapshot-v1",
      "version": "ps-xxxxxxxxxxxx",          # 参数内容的稳定哈希，同参数必同版本
      "project_id": "P...",                   # 可选
      "source": "project|project_override|request|defaults",
      "method": "auto|percentile|fixed",      # FVC 端元确定方式（如请求含 FVC）
      "method_label": "自动端元（P5/P98 分位 + 物理约束）",
      "methods": {"FVC": {...}, "BSI": {...}},
      "indices": {"FVC": {"endmember": ...}, ...},
      "global": {...}
    }

约定：
- 端元方式与数值不是全局硬编码：项目未配置时使用指数注册表默认值（FVC 默认自动端元），
  固定端元（如 soil=0.05 / veg=0.85）只在请求或项目参数显式指定 fixed 时生效。
- 版本 hash 只由规范化后的参数内容决定，不含时间/随机数，便于跨端核对同一参数版本。
- 自动端元各期实际采用的分位端元在评价响应中另记 `resolved_endmembers`（含每期版本），
  不与参数快照版本混淆。
"""
from __future__ import annotations

import copy
import hashlib
import json

from .indices import registry

SNAPSHOT_SCHEMA = "rs-system-params-snapshot-v1"
_RESERVED = {"schema", "version", "snapshot_version", "project_id", "source",
             "method", "method_label", "methods", "indices", "global", "gopts",
             "saved_at", "updated_at", "resolved_endmembers"}


def _upper_key(key: str) -> str:
    k = str(key or "").strip()
    return k.upper() if k and k.upper() in registry.SPECS else k


def normalize_params(raw) -> dict:
    """把项目/请求参数规范化为 {INDEX: {参数}}。

    兼容：直接 {FVC: {...}}、或带 params/indices 包装的对象；忽略快照元字段。
    """
    if not isinstance(raw, dict):
        return {}
    src = raw
    for wrap in ("indices", "params"):
        if isinstance(raw.get(wrap), dict) and (
                wrap == "params" or set(raw.keys()) <= _RESERVED | {wrap}):
            src = raw[wrap]
            break
    out = {}
    for k, v in src.items():
        if str(k) in _RESERVED or k in ("indices", "params"):
            continue
        if not isinstance(v, dict):
            continue
        out[_upper_key(k)] = copy.deepcopy(v)
    return out


def clean_index_params(index: str, params: dict | None) -> dict:
    idx = _upper_key(index)
    if idx in registry.SPECS:
        return registry.clean_params(idx, params or {})
    return copy.deepcopy(params or {})


def _fvc_method(p: dict) -> tuple[str, str, dict]:
    mode = str(p.get("endmember", "auto"))
    if mode == "fixed":
        soil, veg = p.get("soil", 0.05), p.get("veg", 0.85)
        detail = {"mode": "fixed", "soil": soil, "veg": veg,
                  "label": f"固定端元（soil={soil}, veg={veg}）"}
    elif mode == "percentile":
        detail = {"mode": "percentile", "soil_pct": 5.0, "veg_pct": 95.0,
                  "label": "纯分位端元（P5/P95）"}
    else:
        detail = {"mode": "auto", "soil_pct": 5.0, "veg_pct": 98.0,
                  "constraints": "soil>=0.03; veg>=soil+0.15; P95<0.55 时用 P99",
                  "label": "自动端元（P5/P98 分位 + 物理约束）"}
    return detail["mode"], detail["label"], detail


def signature(indices: dict, global_opts: dict | None = None) -> str:
    payload = {"schema": SNAPSHOT_SCHEMA,
               "indices": indices or {},
               "global": global_opts or {}}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return "ps-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def resolve_params_snapshot(project_id: str | None = None, *,
                            request_params: dict | None = None,
                            indices: list | None = None,
                            gopts: dict | None = None,
                            project_params: dict | None = None,
                            source_label: str | None = None) -> tuple[dict, dict]:
    """解析本次实际生效参数，返回 (snapshot, effective_params)。

    - 项目 params 作为基线（若提供 project_id 且未显式给 project_params）；
    - 请求/运行的 params 按指数浅合并覆盖（同一指数内仅覆盖给出的键）；
    - 未给出的参数取注册表默认值，不把样例固定端元强加给所有矿区。
    """
    base = normalize_params(project_params)
    if project_params is None and project_id and not source_label:
        try:
            from . import projects as _projects
            proj = _projects.get_project(project_id) or {}
            base = normalize_params(proj.get("params"))
        except Exception:
            base = {}
    req = normalize_params(request_params)

    merged = copy.deepcopy(base)
    for idx, vals in req.items():
        cur = dict(merged.get(idx) or {})
        cur.update(vals or {})
        merged[idx] = cur

    idx_set = []
    for x in (indices or []):
        u = _upper_key(x)
        if u and u not in idx_set:
            idx_set.append(u)
    for k in list(merged.keys()):
        if k not in idx_set and merged.get(k):
            idx_set.append(k)

    cleaned = {}
    methods = {}
    for idx in idx_set:
        p = clean_index_params(idx, merged.get(idx))
        cleaned[idx] = p
        if idx == "FVC":
            mode, label, detail = _fvc_method(p)
            methods[idx] = {"method": mode, "label": label, **detail,
                            "params": copy.deepcopy(p)}
        else:
            has_params = bool(merged.get(idx))
            exp = registry.SPECS.get(idx) if idx in registry.SPECS else None
            methods[idx] = {
                "method": "explicit" if has_params else "defaults",
                "label": ("显式参数" if has_params else "默认参数"),
                "params": copy.deepcopy(p),
                "formula": (exp or {}).get("formula", ""),
            }

    g = copy.deepcopy(gopts or {})
    if base and not req and source_label is None:
        source = "project"
    elif base and req:
        source = "project" if merged == base else "project_override"
    elif req:
        source = "request"
    else:
        source = "defaults"
    if source_label:
        source = source_label
    version = signature(cleaned, g)
    fvc = methods.get("FVC") or {}
    snap = {
        "schema": SNAPSHOT_SCHEMA,
        "version": version,
        "project_id": project_id,
        "source": source,
        "method": fvc.get("method"),
        "method_label": fvc.get("label"),
        "methods": methods,
        "indices": cleaned,
        "global": g,
    }
    return snap, cleaned


def snapshot_lines(snapshot: dict | None) -> list[str]:
    """报告中展示的“方法/版本”文本行（同参数版本跨端可搜索）。"""
    if not isinstance(snapshot, dict) or not snapshot:
        return []
    lines = [f"参数快照版本：{snapshot.get('version') or '-'}"
             f"（来源 {snapshot.get('source') or '-'}，规范 {snapshot.get('schema') or SNAPSHOT_SCHEMA}）"]
    for idx, meta in (snapshot.get("methods") or {}).items():
        p = meta.get("params") if isinstance(meta, dict) else None
        detail = ""
        if isinstance(p, dict) and p:
            detail = "，".join(f"{k}={v}" for k, v in sorted(p.items()))
        label = (meta or {}).get("label") if isinstance(meta, dict) else ""
        lines.append(f"{idx} 参数：{label or '默认参数'}"
                     + (f"（{detail}）" if detail else ""))
    return lines
