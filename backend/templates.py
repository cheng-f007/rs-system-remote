"""业务模板与版本管理（V1.4 / M04-04）

设计要点：
- 九套内置模板（BUILTIN_SPECS）只读：可提交、可复制，但不可直接改写/删除；
  用户复制后得到自定义模板，编辑即追加新版本（v1 -> v2 ...），旧版本永不覆盖，
  旧任务可凭 ``version`` 按原版本复算（delete 后显式指定版本仍可取到）。
- 模板固定绑定：必选指数、补充指数、公式口径、适用边界、传感器、时间、预处理、
  阈值与输出；依赖预览按传感器真实可用波段判定「可算 / 缺测 / 不适用 / 降级」，
  绝不静默把必选项跳过。
- 基准（period / samples / weights / fitted）与冻结状态按版本存储；
  冻结版本 spec 不再变化，后续编辑自动生成新版本。
- 存储 data/templates.json（原子落盘），内置模板在代码中，不写盘。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import threading
from datetime import datetime

from . import config
from .indices import registry

TEMPLATES_PATH = os.path.join(config.DATA_DIR, "templates.json")
# 内置模板不可改写 spec；干湿边等运行基准单独存放，按模板+版本冻结复用
TVDI_BASELINES_PATH = os.path.join(config.DATA_DIR, "template_baselines.json")
_LOCK = threading.RLock()

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")

TIMES_CYCLE = ("daily", "3day", "weekly", "monthly", "quarterly", "yearly", "custom")
OUTPUT_KINDS = ("tif", "preview", "statistics", "zones", "patches", "map",
                "report", "trend", "export")

# 传感器实际可用逻辑波段（依赖预览与适用性判断的唯一依据）
SENSOR_BANDS = {
    "sentinel": {"blue", "green", "red", "nir", "nir2", "re", "swir1", "swir2", "scl"},
    "landsat": {"blue", "green", "red", "nir", "swir1", "swir2", "st"},
}
SENSOR_LABELS = {"sentinel": "哨兵-2（Sentinel-2）", "landsat": "Landsat 8/9"}
_SENSOR_ALIASES = {
    "s2": "sentinel", "sentinel2": "sentinel", "sentinel-2": "sentinel",
    "sentinel_2": "sentinel", "l8": "landsat", "l9": "landsat",
    "landsat8": "landsat", "landsat9": "landsat", "landsat-8": "landsat",
    "landsat_8": "landsat", "landsat89": "landsat",
}

# 18 个核心指数入口（不含 EVI2/MNDWI/IBI_ASI 三个变体入口）
CORE_INDICES = ["NDVI", "FVC", "SAVI", "EVI", "NDWI", "BSI", "LST", "TVDI",
                "RSEI", "NDBI", "IBI", "UTFVI", "NDMI", "MSAVI2", "NDRE",
                "AWEI", "NDBSI", "WET"]

_DEFAULT_TIME = {"cycle": "monthly", "window_days": 15, "phenology": "same_season"}
_DEFAULT_PREPROCESSING = {"crop": True, "cloud_mask": True, "normalize": False,
                          "level_guard": "BOA", "same_sensor": True}
_DEFAULT_OUTPUTS = ["tif", "statistics", "zones", "map"]
_DEFAULT_THRESHOLDS = {"cloud_max": 20.0, "min_coverage": 80.0, "min_valid_pct": 60.0}


class TemplateError(ValueError):
    """模板校验或状态错误。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_sensor(sensor: str | None) -> str:
    s = str(sensor or "sentinel").strip().lower()
    s = _SENSOR_ALIASES.get(s, s)
    if s not in SENSOR_BANDS:
        raise TemplateError(f"未知传感器：{sensor}")
    return s


# ---------------- 九套内置模板 ----------------
def _mk(tid, name, description, required, *, optional=(), formula=None,
        index_params=None, extra_formulas=None, boundaries=("monitoring",),
        sensors=("sentinel", "landsat"), time=None, preprocessing=None,
        thresholds=None, outputs=None, by_sensor=False, thermal_policy=None):
    return {
        "id": tid, "name": name, "description": description,
        "required_indices": list(required),
        "optional_indices": list(optional),
        "formula": dict(formula or {}),
        "index_params": copy.deepcopy(index_params or {}),
        "extra_formulas": list(extra_formulas or []),
        "boundaries": list(boundaries),
        "sensors": list(sensors),
        "time": dict(_DEFAULT_TIME, **(time or {})),
        "preprocessing": dict(_DEFAULT_PREPROCESSING, **(preprocessing or {})),
        "thresholds": dict(_DEFAULT_THRESHOLDS, **(thresholds or {})),
        "outputs": list(outputs or _DEFAULT_OUTPUTS),
        "by_sensor": bool(by_sensor),
        "thermal_policy": thermal_policy or "",
        "baseline": None,
    }


BUILTIN_SPECS = {
    "veg_restoration": _mk(
        "veg_restoration", "植被恢复",
        "复垦区植被长势与覆盖度监测：按复垦地块与对照区（分区类型 control）汇总 NDVI/FVC/SAVI/NDMI。",
        ["NDVI", "FVC", "SAVI", "NDMI"],
        optional=["EVI2", "NDRE", "MSAVI2"],
        boundaries=["eco_restoration", "monitoring"],
        time={"cycle": "monthly", "window_days": 15},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0,
                    "fvc_change": 0.05, "fvc_margin": 0.03},
        outputs=["tif", "statistics", "zones", "trend", "map", "report"],
    ),
    "land_damage": _mk(
        "land_damage", "土地损毁",
        "联合 BSI/NDBSI/NDVI/FVC 提取疑似新增扰动，生成候选图斑供人工复核。",
        ["BSI", "NDBSI", "NDVI", "FVC"],
        optional=["NDBI", "IBI"],
        boundaries=["mining_right", "monitoring"],
        time={"cycle": "quarterly", "window_days": 20},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0,
                    "ndvi_drop": 0.15, "bsi_rise": 0.10, "min_patch_m2": 500.0},
        outputs=["tif", "statistics", "patches", "zones", "map", "report"],
    ),
    "open_pit": _mk(
        "open_pit", "露天采坑",
        "区分裸土（BSI）与采坑积水（MNDWI）：识别采坑范围、积水面积及变化。",
        ["BSI", "NDVI", "MNDWI"],
        optional=["AWEI", "NDWI"],
        formula={"NDWI": "ndwi"},          # 补充 NDWI 时用 McFeeters 原始式
        index_params={"NDWI": {"water_th": 0.1}},
        boundaries=["mining_right"],
        time={"cycle": "monthly", "window_days": 15},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0,
                    "water_th": 0.10, "min_area_m2": 200.0},
        outputs=["tif", "statistics", "zones", "patches", "map", "report"],
    ),
    "dump_reclamation": _mk(
        "dump_reclamation", "排土场复垦",
        "排土场复垦效果跟踪：FVC/NDVI/BSI/MSAVI2 计算改善、退化及稳定面积。",
        ["FVC", "NDVI", "BSI", "MSAVI2"],
        optional=["NDMI", "SAVI"],
        boundaries=["eco_restoration", "monitoring"],
        time={"cycle": "quarterly", "window_days": 20},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0,
                    "fvc_change": 0.05, "fvc_margin": 0.03, "bsi_margin": 0.05},
        outputs=["tif", "statistics", "zones", "trend", "map", "report"],
    ),
    "tailings_water": _mk(
        "tailings_water", "尾矿库水域",
        "尾矿库水体识别：同批保留 MNDWI、NDWI 两种水体指数及 AWEI 阴影/非阴影两种公式结果。",
        ["MNDWI", "NDWI", "AWEI"],
        optional=["NDMI", "NDBI"],
        formula={"NDWI": "mndwi", "AWEI": "shadow"},
        extra_formulas=[{"index": "AWEI", "formula": "non_shadow"}],
        index_params={"NDWI": {"water_th": 0.1}, "AWEI": {"water_th": 0.0}},
        boundaries=["mining_right", "monitoring"],
        time={"cycle": "monthly", "window_days": 15},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0,
                    "water_th": 0.10},
        outputs=["tif", "statistics", "zones", "map", "report"],
    ),
    "eco_quality": _mk(
        "eco_quality", "生态质量",
        "RSEI 完整评价用四分量（绿度/湿度/干度/热度）；无热红外时另建三分量序列。",
        ["RSEI", "NDVI", "WET", "NDBSI", "LST"],
        optional=["NDMI", "SAVI"],
        index_params={"RSEI": {"allow_no_heat": True, "water_mask": True,
                               "water_th": 0.1}},
        boundaries=["eco_restoration", "monitoring"],
        time={"cycle": "yearly", "window_days": 30, "phenology": "same_season"},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0},
        thermal_policy="degrade_rsei_three_component",
        outputs=["tif", "statistics", "zones", "trend", "map", "report"],
    ),
    "thermal_env": _mk(
        "thermal_env", "矿区热环境",
        "同景热异常（LST/UTFVI）及历史同期温度对照（UTFVI 仅作同景内相对比较）。",
        ["LST", "UTFVI", "NDVI"],
        optional=["NDBSI", "NDMI"],
        index_params={"LST": {"unit": "C", "anomaly": True}},
        boundaries=["mining_right", "monitoring", "buffer"],
        time={"cycle": "monthly", "window_days": 15, "phenology": "same_season"},
        thresholds={"cloud_max": 10.0, "min_coverage": 85.0, "min_valid_pct": 60.0},
        outputs=["tif", "statistics", "zones", "trend", "map", "report"],
    ),
    "mine_drought": _mk(
        "mine_drought", "矿区干旱",
        "TVDI/NDMI/LST 干旱监测：固定干湿边（基准景边线）并记录拟合质量。",
        ["TVDI", "NDMI", "LST"],
        optional=["NDVI", "SAVI"],
        index_params={"TVDI": {"edge_mode": "fixed", "dry_pct": 95, "wet_pct": 5,
                               "fit": "robust"}},
        boundaries=["mining_right", "monitoring", "buffer"],
        time={"cycle": "monthly", "window_days": 15},
        thresholds={"cloud_max": 20.0, "min_coverage": 85.0, "min_valid_pct": 60.0},
        outputs=["tif", "statistics", "zones", "trend", "map", "report"],
    ),
    "annual_comprehensive": _mk(
        "annual_comprehensive", "年度综合",
        "全部适用核心指标按传感器分组执行（哨兵-2 无热红外），"
        "逐传感器列出已算、缺测、不适用及原因。",
        CORE_INDICES,
        optional=[],
        boundaries=["mining_right", "monitoring", "eco_restoration", "buffer"],
        time={"cycle": "yearly", "window_days": 30},
        thresholds={"cloud_max": 25.0, "min_coverage": 80.0, "min_valid_pct": 55.0},
        thermal_policy="degrade_rsei_three_component",
        by_sensor=True,
        outputs=["tif", "statistics", "zones", "patches", "trend", "map", "report"],
    ),
}
BUILTIN_ORDER = list(BUILTIN_SPECS.keys())


# ---------------- 模板字段校验 ----------------
def resolve_index(name: str) -> str | None:
    """把指数名（大小写不敏感，含别名与变体入口）解析为规范入口名。"""
    s = str(name or "").strip()
    if not s:
        return None
    if s in registry.SPECS:
        return s
    up = s.upper()
    if up in registry.SPECS:
        return up
    return registry.search_entry(up) or registry.search_entry(s)


def _index_known(name: str) -> bool:
    return resolve_index(name) is not None


def _formula_keys(index: str) -> list:
    fv = registry.FORMULA_VARIANTS.get(index)
    return list(fv.keys()) if fv else []


def _formula_label(index: str, fk: str) -> str:
    fv = registry.FORMULA_VARIANTS.get(index) or {}
    meta = fv.get(fk) or {}
    return str(meta.get("label") or fk)


def validate_template(spec: dict) -> list:
    """返回模板的所有问题描述（空列表表示合法）。"""
    problems: list = []
    if not isinstance(spec, dict):
        return ["模板必须是对象"]
    tid = spec.get("id")
    if not isinstance(tid, str) or not _ID_RE.match(tid):
        problems.append("模板 id 必须为小写字母开头的英文/数字/下划线（2~48 位）")
    if not str(spec.get("name") or "").strip():
        problems.append("模板名称不能为空")

    req = spec.get("required_indices")
    opt = spec.get("optional_indices") or []
    if not isinstance(req, list) or not req:
        problems.append("必选指数 required_indices 不能为空（不能静默跳过必选项）")
        req = []
    if not isinstance(opt, list):
        problems.append("optional_indices 必须是列表")
        opt = []
    for x in list(req) + list(opt):
        if not isinstance(x, str) or not _index_known(x):
            problems.append(f"未知指数：{x}")
    overlap = set(req) & set(opt)
    if overlap:
        problems.append(f"指数同时出现在必选与补充：{sorted(overlap)}")

    formula = spec.get("formula") or {}
    if not isinstance(formula, dict):
        problems.append("formula 必须是 {指数: 公式口径} 对象")
        formula = {}
    declared = set(req) | set(opt)
    for idx, fk in formula.items():
        if idx not in declared:
            problems.append(f"formula 指定的指数未在必选/补充中：{idx}")
        keys = _formula_keys(idx)
        if not keys:
            problems.append(f"指数 {idx} 没有公式变体，不能指定 formula")
        elif fk not in keys:
            problems.append(f"指数 {idx} 的公式口径非法：{fk}（可选 {keys}）")

    for ex in spec.get("extra_formulas") or []:
        if not isinstance(ex, dict) or not ex.get("index") or not ex.get("formula"):
            problems.append(f"extra_formulas 项需含 index 与 formula：{ex}")
            continue
        keys = _formula_keys(ex["index"])
        if ex["formula"] not in keys:
            problems.append(f"extra_formulas 中 {ex['index']} 的公式口径非法：{ex['formula']}")
        if ex["index"] not in declared:
            problems.append(f"extra_formulas 的指数未在必选/补充中：{ex['index']}")

    ip = spec.get("index_params") or {}
    if not isinstance(ip, dict):
        problems.append("index_params 必须是 {指数: 参数} 对象")
    else:
        for idx, p in ip.items():
            if idx not in declared:
                problems.append(f"index_params 指定了未在必选/补充中的指数：{idx}")
            if not isinstance(p, dict):
                problems.append(f"index_params[{idx}] 必须是对象")

    try:
        from . import projects as _projects
        valid_boundaries = set(_projects.BOUNDARY_KINDS)
    except Exception:               # pragma: no cover - 防御性
        valid_boundaries = {"mining_right", "monitoring", "buffer", "eco_restoration"}
    for b in spec.get("boundaries") or []:
        if b not in valid_boundaries:
            problems.append(f"未知边界类型：{b}")

    sensors = spec.get("sensors")
    if not isinstance(sensors, list) or not sensors:
        problems.append("至少指定一个传感器")
    else:
        for s in sensors:
            if s not in SENSOR_BANDS:
                problems.append(f"未知传感器：{s}")

    tm = spec.get("time") or {}
    if not isinstance(tm, dict):
        problems.append("time 必须是对象")
    else:
        if tm.get("cycle") not in TIMES_CYCLE:
            problems.append(f"周期非法：{tm.get('cycle')}（可选 {list(TIMES_CYCLE)}）")
        wd = tm.get("window_days", 0)
        if not isinstance(wd, (int, float)) or not (0 <= float(wd) <= 366):
            problems.append("time.window_days 必须在 0~366 之间")

    th = spec.get("thresholds") or {}
    if not isinstance(th, dict):
        problems.append("thresholds 必须是对象")
    else:
        for k, v in th.items():
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
                problems.append(f"阈值 {k} 必须是有限数值：{v!r}")

    pre = spec.get("preprocessing") or {}
    if not isinstance(pre, dict):
        problems.append("preprocessing 必须是对象")

    outs = spec.get("outputs")
    if not isinstance(outs, list) or not outs:
        problems.append("至少指定一种输出")
    else:
        for o in outs:
            if o not in OUTPUT_KINDS:
                problems.append(f"未知输出类型：{o}")

    return problems


def _assert_valid(spec: dict) -> None:
    probs = validate_template(spec)
    if probs:
        raise TemplateError("模板不合法：" + "；".join(probs))


# ---------------- 存储层 ----------------
def _empty_store() -> dict:
    return {"version": 1, "templates": {}}


def _load_unlocked() -> dict:
    if not os.path.exists(TEMPLATES_PATH):
        return _empty_store()
    try:
        with open(TEMPLATES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("templates"), dict):
            return _empty_store()
        base = _empty_store()
        base.update(data)
        return base
    except Exception:
        return _empty_store()


def _save_unlocked(data: dict) -> None:
    os.makedirs(os.path.dirname(TEMPLATES_PATH) or ".", exist_ok=True)
    tmp = TEMPLATES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, TEMPLATES_PATH)


# spec 本体（存储版）只保留声明字段，运行态元数据另放版本记录
_SPEC_FIELDS = ("id", "name", "description", "required_indices", "optional_indices",
                "formula", "index_params", "extra_formulas", "boundaries", "sensors",
                "time", "preprocessing", "thresholds", "outputs", "by_sensor",
                "thermal_policy", "baseline")


def _clean_spec(spec: dict) -> dict:
    """去掉运行态字段，补默认值，返回纯 spec。"""
    if not isinstance(spec, dict):
        raise TemplateError("模板必须是对象")
    s = {k: copy.deepcopy(spec[k]) for k in _SPEC_FIELDS if k in spec}
    s.setdefault("description", "")
    s.setdefault("optional_indices", [])
    # 规范化：必选与补充重叠时以必选为准（编辑界面勾选必选即从补充移除）
    _req = list(s.get("required_indices") or [])
    s["optional_indices"] = [x for x in s["optional_indices"] if x not in _req]
    s.setdefault("formula", {})
    s.setdefault("index_params", {})
    s.setdefault("extra_formulas", [])
    s.setdefault("boundaries", ["monitoring"])
    s.setdefault("sensors", ["sentinel", "landsat"])
    s.setdefault("time", dict(_DEFAULT_TIME))
    s.setdefault("preprocessing", dict(_DEFAULT_PREPROCESSING))
    s.setdefault("thresholds", dict(_DEFAULT_THRESHOLDS))
    s.setdefault("outputs", list(_DEFAULT_OUTPUTS))
    s.setdefault("by_sensor", False)
    s.setdefault("thermal_policy", "")
    s.setdefault("baseline", None)
    return s


def template_hash(spec: dict) -> str:
    """模板内容指纹（用于调度执行标识与任务快照比对）。"""
    core = _clean_spec(spec)
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _builtin_view(tid: str) -> dict:
    spec = copy.deepcopy(BUILTIN_SPECS[tid])
    spec.update({"builtin": True, "version": 1, "state": "published",
                 "saved_at": None, "note": "内置模板（只读）",
                 "versions_count": 1, "deleted": False,
                 "copied_from": None, "spec_hash": template_hash(spec)})
    return spec


def _version_view(rec: dict, ver: dict) -> dict:
    spec = copy.deepcopy(ver["spec"])
    spec.update({"builtin": False, "version": int(ver["version"]),
                 "state": ver.get("state", "draft"),
                 "saved_at": ver.get("saved_at"), "note": ver.get("note", ""),
                 "frozen_at": ver.get("frozen_at"),
                 "versions_count": len(rec.get("versions") or []),
                 "deleted": bool(rec.get("deleted")),
                 "deleted_at": rec.get("deleted_at"),
                 "copied_from": copy.deepcopy(rec.get("copied_from")),
                 "created_at": rec.get("created_at"),
                 "updated_at": rec.get("updated_at"),
                 "spec_hash": template_hash(spec)})
    return spec


def _find_version(rec: dict, version: int | None) -> dict:
    versions = rec.get("versions") or []
    if not versions:
        raise TemplateError("模板没有可用版本")
    if version is None:
        return versions[-1]
    for v in versions:
        if int(v.get("version")) == int(version):
            return v
    raise TemplateError(f"模板版本不存在：{version}")


def get_template(tid: str, version: int | None = None, *,
                 include_deleted: bool = True) -> dict:
    """取模板（version=None 取最新版本）。已删除模板需显式指定版本才能取到。"""
    tid = str(tid or "").strip()
    if tid in BUILTIN_SPECS:
        if version in (None, 1):
            return _builtin_view(tid)
        raise TemplateError(f"内置模板只有 v1：{tid}")
    with _LOCK:
        store = _load_unlocked()
    rec = store["templates"].get(tid)
    if not rec:
        raise TemplateError(f"模板不存在：{tid}")
    if rec.get("deleted"):
        if not include_deleted:
            raise TemplateError(f"模板已删除：{tid}")
        if version is None:
            raise TemplateError(f"模板已删除（{tid}）；按原版本复算请显式指定 version")
    ver = _find_version(rec, version)
    return _version_view(rec, ver)


def list_templates(include_deleted: bool = False) -> list:
    """内置 + 自定义模板的最新版本列表。"""
    out = [_builtin_view(t) for t in BUILTIN_ORDER]
    with _LOCK:
        store = _load_unlocked()
    for tid, rec in store["templates"].items():
        if rec.get("deleted") and not include_deleted:
            continue
        vers = rec.get("versions") or []
        if not vers:
            continue
        out.append(_version_view(rec, vers[-1]))
    return out


def list_versions(tid: str) -> list:
    tid = str(tid or "").strip()
    if tid in BUILTIN_SPECS:
        return [{"version": 1, "state": "published", "saved_at": None,
                 "note": "内置模板（只读）", "note_frozen_at": None,
                 "spec_hash": template_hash(BUILTIN_SPECS[tid])}]
    with _LOCK:
        store = _load_unlocked()
    rec = store["templates"].get(tid)
    if not rec:
        raise TemplateError(f"模板不存在：{tid}")
    return [{"version": int(v["version"]), "state": v.get("state", "draft"),
             "saved_at": v.get("saved_at"), "note": v.get("note", ""),
             "frozen_at": v.get("frozen_at"),
             "spec_hash": template_hash(v["spec"]),
             "deleted": bool(rec.get("deleted"))}
            for v in sorted(rec.get("versions") or [],
                            key=lambda x: int(x.get("version", 0)))]


def _assert_custom(tid: str, action: str = "修改") -> None:
    if tid in BUILTIN_SPECS:
        raise TemplateError(
            f"内置模板不可{action}（{tid}）；请先 copy_template 复制为自定义模板再{action}")


def _add_version(store: dict, tid: str, spec: dict, *, note: str = "",
                 copied_from: dict | None = None) -> dict:
    rec = store["templates"].get(tid)
    now = _now()
    spec = _clean_spec(spec)
    spec["id"] = tid
    _assert_valid(spec)
    if rec is None:
        rec = {"id": tid, "created_at": now, "updated_at": now,
               "deleted": False, "deleted_at": None,
               "copied_from": copy.deepcopy(copied_from),
               "versions": []}
        store["templates"][tid] = rec
        next_ver = 1
    else:
        if rec.get("deleted"):
            raise TemplateError(f"模板已删除，不能继续编辑：{tid}")
        next_ver = max(int(v["version"]) for v in rec["versions"]) + 1
    rec["versions"].append({"version": next_ver, "saved_at": now, "note": note,
                            "state": "draft", "spec": spec})
    rec["updated_at"] = now
    return rec["versions"][-1]


def create_template(spec: dict, note: str = "") -> dict:
    """新建自定义模板（v1）。id 已存在时拒绝，改用 update_template。"""
    s = _clean_spec(spec)
    tid = str(s.get("id") or "").strip()
    if not tid:
        raise TemplateError("模板缺少 id")
    _assert_custom(tid, "创建/覆盖")
    _assert_valid(s)
    with _LOCK:
        store = _load_unlocked()
        if tid in store["templates"]:
            raise TemplateError(f"模板 id 已存在：{tid}（编辑请用 update_template）")
        rec = _add_version(store, tid, s, note=note)
        _save_unlocked(store)
        return _version_view(store["templates"][tid], rec)


def update_template(tid: str, patch: dict, note: str = "") -> dict:
    """编辑自定义模板：追加新版本（旧版本保持不变）。"""
    tid = str(tid or "").strip()
    _assert_custom(tid, "修改")
    if not isinstance(patch, dict):
        raise TemplateError("patch 必须是对象")
    if "id" in patch and patch["id"] != tid:
        raise TemplateError("不能修改模板 id")
    current = get_template(tid)
    merged = _clean_spec(current)
    merged.update({k: copy.deepcopy(v) for k, v in patch.items() if k in _SPEC_FIELDS})
    merged["id"] = tid
    # 未提供 baseline 时保留既有基准（patch 里显式 baseline 才覆盖）
    if "baseline" not in patch:
        merged["baseline"] = copy.deepcopy(current.get("baseline"))
    # 合并后再规范化一次（例如 patch 把某指数从补充改勾为必选）
    merged = _clean_spec(merged)
    merged["id"] = tid
    _assert_valid(merged)
    with _LOCK:
        store = _load_unlocked()
        rec = store["templates"].get(tid)
        if not rec or rec.get("deleted"):
            raise TemplateError(f"模板不存在或已删除：{tid}")
        # 内容指纹与最新版本一致 -> 不产生新版本
        if template_hash(rec["versions"][-1]["spec"]) == template_hash(merged):
            return _version_view(rec, rec["versions"][-1])
        ver = _add_version(store, tid, merged, note=note or "编辑保存")
        _save_unlocked(store)
        return _version_view(store["templates"][tid], ver)


def copy_template(src_id: str, *, new_name: str | None = None,
                  new_id: str | None = None, source_version: int | None = None,
                  note: str = "") -> dict:
    """复制模板（内置或自定义）为新的自定义模板 v1。"""
    src = get_template(src_id, source_version)
    spec = _clean_spec(src)
    spec["baseline"] = copy.deepcopy(src.get("baseline"))
    if new_id:
        tid = str(new_id).strip()
    else:
        base = re.sub(r"[^a-z0-9_]", "_", str(src_id).lower())[:40]
        with _LOCK:
            store = _load_unlocked()
            tid = base + "_copy"
            n = 2
            while tid in BUILTIN_SPECS or tid in store["templates"]:
                tid = f"{base}_copy{n}"
                n += 1
    if tid in BUILTIN_SPECS:
        raise TemplateError(f"不能使用内置模板 id：{tid}")
    spec["id"] = tid
    if new_name:
        spec["name"] = new_name
    else:
        spec["name"] = f"{src.get('name', src_id)}（副本）"
    _assert_valid(spec)
    with _LOCK:
        store = _load_unlocked()
        if tid in store["templates"]:
            raise TemplateError(f"模板 id 已存在：{tid}")
        ver = _add_version(store, tid, spec, note=note or "复制模板",
                           copied_from={"id": src_id, "version": src.get("version"),
                                        "name": src.get("name")})
        _save_unlocked(store)
        return _version_view(store["templates"][tid], ver)


def delete_template(tid: str) -> dict:
    """删除自定义模板（标记删除，版本历史保留供旧任务按原版本复算）。"""
    tid = str(tid or "").strip()
    _assert_custom(tid, "删除")
    with _LOCK:
        store = _load_unlocked()
        rec = store["templates"].get(tid)
        if not rec:
            raise TemplateError(f"模板不存在：{tid}")
        if rec.get("deleted"):
            raise TemplateError(f"模板已删除：{tid}")
        rec["deleted"] = True
        rec["deleted_at"] = _now()
        rec["updated_at"] = rec["deleted_at"]
        _save_unlocked(store)
    return {"deleted": True, "template_id": tid, "deleted_at": rec["deleted_at"],
            "versions_kept": [int(v["version"]) for v in rec["versions"]]}


def restore_template(tid: str) -> dict:
    """恢复已删除的自定义模板。"""
    tid = str(tid or "").strip()
    _assert_custom(tid, "恢复")
    with _LOCK:
        store = _load_unlocked()
        rec = store["templates"].get(tid)
        if not rec:
            raise TemplateError(f"模板不存在：{tid}")
        rec["deleted"] = False
        rec["deleted_at"] = None
        rec["updated_at"] = _now()
        _save_unlocked(store)
        return _version_view(rec, rec["versions"][-1])


# ---------------- 依赖预览与适用性 ----------------
def _params_for(index: str, spec: dict, formula_override: str | None = None) -> dict:
    p = copy.deepcopy((spec.get("index_params") or {}).get(index) or {})
    fk = formula_override if formula_override is not None else \
        (spec.get("formula") or {}).get(index)
    if fk:
        p["formula"] = fk
    return p


def _entry_for(index: str, spec: dict, formula_override: str | None = None) -> str:
    p = _params_for(index, spec, formula_override)
    try:
        return registry.output_name(index, p)
    except Exception:
        return index


def _classify(index: str, spec: dict, sensor: str,
              formula_override: str | None = None) -> dict:
    """单个指数在给定传感器下的可算性判定。

    判定顺序：
      1. 热红外需求（registry thermal=True 或 needs 含 st）而传感器无 st：
         RSEI 允许降级为三分量（degraded，显式原因）；其余热红外指数 not_applicable；
      2. 反射率波段缺失：not_applicable 并写明缺哪些波段。
    """
    sensor = _norm_sensor(sensor)
    avail = SENSOR_BANDS[sensor]
    p = _params_for(index, spec, formula_override)
    entry = _entry_for(index, spec, formula_override)
    try:
        bands = list(registry.needs_for(index, p))
    except Exception:
        bands = list((registry.SPECS.get(index) or {}).get("needs") or [])
    spec_entry = registry.SPECS.get(entry) or registry.SPECS.get(index) or {}
    thermal = bool(spec_entry.get("thermal")) or ("st" in bands)
    missing = [b for b in bands if b not in avail]
    fk = p.get("formula") or ""
    row = {
        "index": index,
        "formula": fk,
        "formula_label": _formula_label(index, fk) if fk else "",
        "entry": entry,
        "bands": bands,
        "missing_bands": missing,
        "status": "ok",
        "reason": "",
    }

    # 1) 热红外需求
    if thermal and "st" not in avail:
        if "st" not in missing:
            missing = missing + ["st"]
            row["missing_bands"] = missing
        if index == "RSEI":
            allow = (spec.get("index_params") or {}).get("RSEI", {}).get(
                "allow_no_heat", True)
            if allow:
                row["status"] = "degraded"
                row["reason"] = ("该传感器无热红外波段：RSEI 按三分量（绿度/湿度/干度）"
                                 "执行，与四分量结果不可混比，需单独成序列")
            else:
                row["status"] = "not_applicable"
                row["reason"] = "RSEI 缺热红外波段且模板禁止无热红外降级"
            return row
        row["status"] = "not_applicable"
        row["reason"] = (f"缺少热红外波段 st（{SENSOR_LABELS[sensor]} 不提供），"
                         f"该指数在本传感器上不适用")
        return row

    # 2) 反射率波段
    if not missing:
        return row
    row["status"] = "not_applicable"
    labels = "、".join(missing)
    row["reason"] = (f"缺少波段 {labels}（{SENSOR_LABELS[sensor]} 不提供），"
                     f"该指数在本传感器上不适用")
    return row


def preview_dependencies(spec, version: int | None = None,
                         sensor: str = "sentinel") -> dict:
    """依赖预览：逐指数给出可算 / 降级 / 不适用及原因，汇总必要波段。"""
    if isinstance(spec, str):
        spec = get_template(spec, version)
    spec = _clean_spec(spec)
    sensor = _norm_sensor(sensor)
    rows = []
    for idx in spec.get("required_indices") or []:
        rows.append(_classify(idx, spec, sensor))
    for ex in spec.get("extra_formulas") or []:
        rows.append(_classify(ex["index"], spec, sensor, ex.get("formula")))
    # 补充指数：单列，标注 optional=True
    optional_rows = []
    for idx in spec.get("optional_indices") or []:
        r = _classify(idx, spec, sensor)
        r["optional"] = True
        optional_rows.append(r)

    usable = [r for r in rows if r["status"] in ("ok", "degraded")]
    necessary = sorted({b for r in usable for b in r["bands"] if b not in r["missing_bands"]})
    missing_all = sorted({b for r in rows for b in r.get("missing_bands") or []})
    return {
        "template_id": spec.get("id"),
        "sensor": sensor,
        "sensor_label": SENSOR_LABELS[sensor],
        "indices": rows,
        "optional": optional_rows,
        "necessary_bands": necessary,
        "missing_bands": missing_all,
        "ok": [r["entry"] for r in rows if r["status"] == "ok"],
        "degraded": [{"index": r["index"], "entry": r["entry"], "reason": r["reason"]}
                     for r in rows if r["status"] == "degraded"],
        "not_applicable": [{"index": r["index"], "entry": r["entry"],
                            "reason": r["reason"]}
                           for r in rows if r["status"] == "not_applicable"],
    }


def preview_all_sensors(spec, version: int | None = None) -> dict:
    """按模板允许的传感器逐一给出依赖预览（年度综合模板按传感器分组）。"""
    if isinstance(spec, str):
        spec = get_template(spec, version)
    spec = _clean_spec(spec)
    groups = {}
    for s in spec.get("sensors") or ["sentinel"]:
        groups[s] = preview_dependencies(spec, sensor=s)
    return {"template_id": spec.get("id"), "by_sensor": bool(spec.get("by_sensor")),
            "groups": groups}


def check_selection(tid_or_spec, version: int | None = None, *,
                    indices=None, sensor: str = "sentinel") -> dict:
    """提交前核对：必选指数是否被静默跳过。

    - 给出的 indices 缺必选指数时：若该指数在本传感器下「不适用」，归入
      not_applicable（带原因，允许继续并按不适用记录）；否则归入 missing_required，
      ok=False —— 不允许静默跳过必选项。
    """
    if isinstance(tid_or_spec, str):
        spec = get_template(tid_or_spec, version)
    else:
        spec = _clean_spec(tid_or_spec)
    sensor = _norm_sensor(sensor)
    wanted = [str(x).strip() for x in (indices or []) if str(x).strip()]
    wanted_set = {resolve_index(x) or x.upper() for x in wanted}
    missing_required, not_applicable, skipped = [], [], []
    for idx in spec.get("required_indices") or []:
        cls = _classify(idx, spec, sensor)
        entry = cls["entry"]
        if entry in wanted_set or idx.upper() in wanted_set:
            continue
        if cls["status"] == "not_applicable":
            not_applicable.append({"index": idx, "reason": cls["reason"]})
        else:
            missing_required.append(idx)
            skipped.append(idx)
    required = list(spec.get("required_indices") or [])
    required_entries = {_classify(i, spec, sensor)["entry"] for i in required}
    extra = [x for x in wanted if (resolve_index(x) or x.upper()) not in required_entries]
    return {"ok": not missing_required,
            "required": required,
            "selected": wanted,
            "missing_required": missing_required,
            "not_applicable": not_applicable,
            "extra": extra,
            "reason": ("缺少必选指数：" + "、".join(missing_required))
            if missing_required else ""}


# ---------------- 基准拟合与冻结 ----------------
def fit_baseline(tid: str, version: int | None = None, *, period: str,
                 samples, weights=None, note: str = "") -> dict:
    """基准拟合：把基准期、样本、权重与拟合统计写入模板新版本。

    samples: 数值列表（基准期样本值，如 NDVI/FVC 像元值或端元样本）
    weights: {分量: 权重} 或 数值列表；归一化后保存
    """
    tid = str(tid or "").strip()
    _assert_custom(tid, "拟合基准")
    if not str(period or "").strip():
        raise TemplateError("基准期 period 不能为空")
    vals = samples
    if isinstance(samples, dict):
        vals = samples.get("values", [])
    if not isinstance(vals, (list, tuple)) or not vals:
        raise TemplateError("基准样本 samples 不能为空")
    nums = []
    for v in vals:
        try:
            fv = float(v)
        except (TypeError, ValueError):
            raise TemplateError(f"基准样本含非法值：{v!r}")
        if not math.isfinite(fv):
            raise TemplateError(f"基准样本含非有限值：{v!r}")
        nums.append(fv)
    nums_sorted = sorted(nums)
    n = len(nums_sorted)
    mean = sum(nums_sorted) / n
    var = sum((x - mean) ** 2 for x in nums_sorted) / n

    def _pct(q: float) -> float:
        if n == 1:
            return nums_sorted[0]
        pos = q * (n - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return nums_sorted[lo]
        return nums_sorted[lo] + (nums_sorted[hi] - nums_sorted[lo]) * (pos - lo)

    fitted = {"count": n, "mean": round(mean, 6),
              "std": round(math.sqrt(var), 6),
              "min": round(nums_sorted[0], 6), "max": round(nums_sorted[-1], 6),
              "p02": round(_pct(0.02), 6), "p50": round(_pct(0.50), 6),
              "p98": round(_pct(0.98), 6)}

    norm_weights = None
    if weights is not None:
        if isinstance(weights, dict):
            witems = {str(k): float(v) for k, v in weights.items()}
        elif isinstance(weights, (list, tuple)):
            witems = {str(i): float(v) for i, v in enumerate(weights)}
        else:
            raise TemplateError("weights 必须是对象或列表")
        if not witems or any((not math.isfinite(v)) or v < 0 for v in witems.values()):
            raise TemplateError("权重必须非负且为有限数值")
        total = sum(witems.values())
        if total <= 0:
            raise TemplateError("权重之和必须大于 0")
        norm_weights = {k: round(v / total, 6) for k, v in witems.items()}
        norm_weights["_sum"] = 1.0

    current = get_template(tid, version)
    patch = {"baseline": {
        "period": str(period).strip(),
        "samples": [round(x, 6) for x in nums],
        "weights": norm_weights,
        "fitted": fitted,
        "fitted_at": _now(),
        "fitted_by_version": int(current.get("version")),
    }}
    return update_template(tid, patch,
                           note=note or f"基准拟合（{period}，n={n}）")


def freeze_template(tid: str, version: int | None = None, note: str = "") -> dict:
    """冻结模板版本：spec 不可再变，后续编辑自动生成新版本。"""
    tid = str(tid or "").strip()
    _assert_custom(tid, "冻结")
    with _LOCK:
        store = _load_unlocked()
        rec = store["templates"].get(tid)
        if not rec or rec.get("deleted"):
            raise TemplateError(f"模板不存在或已删除：{tid}")
        ver = _find_version(rec, version)
        if ver.get("state") != "frozen":
            ver["state"] = "frozen"
            ver["frozen_at"] = _now()
            if note:
                ver["note"] = note
            rec["updated_at"] = ver["frozen_at"]
            _save_unlocked(store)
        return _version_view(rec, ver)


def _load_tvdi_baselines() -> dict:
    if not os.path.exists(TVDI_BASELINES_PATH):
        return {}
    try:
        with open(TVDI_BASELINES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_tvdi_baselines(data: dict) -> None:
    os.makedirs(os.path.dirname(TVDI_BASELINES_PATH) or ".", exist_ok=True)
    tmp = TVDI_BASELINES_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, TVDI_BASELINES_PATH)


def _valid_edge_fixed(edge: dict) -> dict:
    if not isinstance(edge, dict):
        raise TemplateError("干湿边基准必须是 {dry:[截距,斜率], wet:[截距,斜率], ndvi:[lo,hi]}")
    try:
        dry = [float(v) for v in edge["dry"]]
        wet = [float(v) for v in edge["wet"]]
        ndvi = [float(v) for v in edge["ndvi"]]
        if len(dry) != 2 or len(wet) != 2 or len(ndvi) != 2:
            raise ValueError("长度必须为 2")
    except Exception as e:
        raise TemplateError(f"干湿边基准格式不正确：{e}")
    if not (ndvi[1] > ndvi[0]):
        raise TemplateError("干湿边基准 ndvi 上界必须大于下界")
    if all(math.isfinite(v) for v in dry + wet + ndvi) is False:
        raise TemplateError("干湿边基准含非有限数值")
    if (dry[0] + dry[1] * ndvi[1]) <= (wet[0] + wet[1] * ndvi[1]):
        raise TemplateError("干湿边基准在 NDVI 上界处干边必须高于湿边")
    return {"dry": dry, "wet": wet, "ndvi": ndvi}


def fit_tvdi_baseline(scene_id: str, *, bbox=None, clip=None, params=None,
                      gopts=None) -> dict:
    """选择基准景拟合并返回 TVDI 固定干湿边系数（不写盘、不改模板）。"""
    from .indices import pipeline, registry
    from .indices.tvdi import run_tvdi
    scene = config.get_scene(scene_id)
    if not scene:
        raise TemplateError(f"基准景不存在：{scene_id}")
    gol = registry.clean_global(gopts or {})
    p = registry.clean_params("TVDI", dict(params or {}, edge_mode="per_scene"))
    p["edge_mode"] = "per_scene"
    try:
        ctx = pipeline._prepare(scene, tuple(bbox) if bbox else None, gol,
                                {"TVDI": p}, clip)
        res = run_tvdi(ctx, save=False)
        ex = (res or {}).get("extra") or {}
        edge = {"dry": list(ex.get("dry_edge_coeff") or []),
                "wet": list(ex.get("wet_edge_coeff") or []),
                "ndvi": list(ex.get("ndvi_range") or [])}
        edge = _valid_edge_fixed(edge)
    except TemplateError:
        raise
    except Exception as e:
        raise TemplateError(f"基准景干湿边拟合失败：{type(e).__name__}: {e}")
    return {
        "scene_id": scene_id,
        "scene_date": scene.get("date") or "",
        "edge_fixed": edge,
        "fit_r2": ex.get("fit_r2"),
        "edge_pct": ex.get("edge_pct"),
        "dry_edge": ex.get("dry_edge"),
        "wet_edge": ex.get("wet_edge"),
        "note": ex.get("note") or "",
    }


def set_tvdi_baseline(tid: str, version: int | None = None, *,
                      scene_id: str | None = None, edge_fixed: dict | None = None,
                      bbox=None, clip=None, params=None, note: str = "") -> dict:
    """拟合/写入模板版本的 TVDI 干湿边基准并冻结参数，供跨期复用。"""
    tpl = get_template(tid, version)
    ver = int(tpl.get("version") or 1)
    if edge_fixed is None:
        if not scene_id:
            raise TemplateError("需提供基准景 scene_id 或 edge_fixed 系数")
        fitted = fit_tvdi_baseline(scene_id, bbox=bbox, clip=clip, params=params)
        edge = fitted["edge_fixed"]
        rec = {
            "template_id": tid, "version": ver,
            "scene_id": scene_id, "scene_date": fitted.get("scene_date"),
            "edge_fixed": edge, "fit_r2": fitted.get("fit_r2"),
            "edge_pct": fitted.get("edge_pct"),
            "dry_edge": fitted.get("dry_edge"), "wet_edge": fitted.get("wet_edge"),
            "fitted_at": _now(), "note": note or "选择基准景拟合干湿边并冻结",
        }
    else:
        rec = {
            "template_id": tid, "version": ver, "scene_id": scene_id,
            "edge_fixed": _valid_edge_fixed(edge_fixed),
            "fitted_at": _now(), "note": note or "手动写入干湿边基准并冻结",
        }
    with _LOCK:
        data = _load_tvdi_baselines()
        data[f"{tid}@{ver}"] = rec
        _save_tvdi_baselines(data)
    return rec


def get_tvdi_baseline(tid: str, version: int | None = None) -> dict | None:
    """取模板版本的 TVDI 干湿边基准（无则返回 None）。"""
    try:
        tpl = get_template(tid, version)
    except TemplateError:
        return None
    ver = int(tpl.get("version") or 1)
    with _LOCK:
        data = _load_tvdi_baselines()
    rec = data.get(f"{tid}@{ver}")
    if rec and rec.get("edge_fixed"):
        return copy.deepcopy(rec["edge_fixed"])
    base = tpl.get("baseline") or {}
    if isinstance(base, dict):
        if base.get("edge_fixed"):
            return copy.deepcopy(base["edge_fixed"])
        if base.get("tvdi_edge_fixed"):
            return copy.deepcopy(base["tvdi_edge_fixed"])
    return None


def render_template(tid: str, version: int | None = None, *,
                    overrides: dict | None = None,
                    sensor: str | None = None) -> dict:
    """渲染提交快照：模板版本 + 内容指纹 + 依赖预览，供任务/历史/调度绑定。"""
    base = get_template(tid, version)
    spec = _clean_spec(base)
    if overrides:
        if not isinstance(overrides, dict):
            raise TemplateError("overrides 必须是对象")
        for k in ("time", "thresholds", "preprocessing", "index_params"):
            if k in overrides:
                if not isinstance(overrides[k], dict):
                    raise TemplateError(f"overrides.{k} 必须是对象")
                spec[k] = dict(spec.get(k) or {}, **overrides[k])
    # overrides 之后重新校验（阈值等不能改坏）
    spec["id"] = base["id"]
    _assert_valid(spec)
    deps = (preview_dependencies(spec, sensor=sensor) if sensor
            else preview_all_sensors(spec))
    return {
        "template_id": base["id"],
        "template_name": base.get("name"),
        "template_version": int(base.get("version") or 1),
        "template_state": base.get("state"),
        "spec_hash": template_hash(spec),
        "spec": spec,
        "dependencies": deps,
        "rendered_at": _now(),
    }
