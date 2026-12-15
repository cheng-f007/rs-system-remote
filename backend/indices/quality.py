"""V1.4 跨期质量控制：共同有效区 / FVC 端元基准 / 差值一致性 / 质量报告（M05-03~07）

本模块只依赖 numpy 与项目内 utils/geom，不碰 pipeline / app；对外的每个函数
都由主代理在 pipeline.py / app.py 中显式接入（接入点见交付报告）。
"""
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# 三态：阻断 / 警告 / 可用
BLOCK, WARN, OK = "BLOCK", "WARN", "OK"
_LEVEL_RANK = {OK: 0, WARN: 1, BLOCK: 2}


# =====================================================================
# M05-03 共同有效区（多期掩膜交集）
# =====================================================================
@dataclass
class CommonValidity:
    """两期共同有效区统计（示例：A 有效 80、B 有效 70、重合 60 → 只用 60 对比）"""

    comparable: np.ndarray          # True=两期均有效，可对比
    non_comparable: np.ndarray      # True=不可比（含单期有效与两期都无效）
    a_valid_pct: float
    b_valid_pct: float
    comparable_pct: float
    a_only_pct: float
    b_only_pct: float
    both_invalid_pct: float
    non_comparable_pct: float
    comparable_px: int
    total_px: int
    block_reason: str | None = None

    def summary(self) -> dict:
        """可序列化的统计摘要（不含数组）"""
        return {
            "a_valid_pct": self.a_valid_pct, "b_valid_pct": self.b_valid_pct,
            "comparable_pct": self.comparable_pct,
            "a_only_pct": self.a_only_pct, "b_only_pct": self.b_only_pct,
            "both_invalid_pct": self.both_invalid_pct,
            "non_comparable_pct": self.non_comparable_pct,
            "comparable_px": self.comparable_px, "total_px": self.total_px,
            "block_reason": self.block_reason,
            "note": ("跨期对比只用共同有效像元；单期覆盖率仍按各自有效像元"
                     "独立显示，不可比区不参与差值统计"),
        }


def common_valid_area(mask_a, mask_b, min_coverage_pct: float = 0.0) -> CommonValidity:
    """求两期有效掩膜交集：对比只用交集，其余一律标不可比。

    min_coverage_pct>0 且交集占比不足时给出 block_reason（由调用方决定阻断）。
    """
    a = np.asarray(mask_a, bool)
    b = np.asarray(mask_b, bool)
    if a.shape != b.shape:
        raise ValueError(f"两期有效掩膜尺寸不同：{a.shape} vs {b.shape}")
    n = int(a.size)
    if n == 0:
        raise ValueError("有效掩膜为空")
    common = a & b
    reason = None
    k = int(common.sum())
    pct = k / n * 100.0
    if k == 0:
        reason = "两期没有共同有效像元，无法跨期比较"
    elif pct < float(min_coverage_pct):
        reason = (f"共同有效像元仅 {pct:.1f}%，低于要求 "
                  f"{float(min_coverage_pct):.1f}%，跨期结论不可发布")
    return CommonValidity(
        comparable=common, non_comparable=~common,
        a_valid_pct=round(float(a.mean()) * 100, 2),
        b_valid_pct=round(float(b.mean()) * 100, 2),
        comparable_pct=round(pct, 2),
        a_only_pct=round(float((a & ~b).mean()) * 100, 2),
        b_only_pct=round(float((~a & b).mean()) * 100, 2),
        both_invalid_pct=round(float((~a & ~b).mean()) * 100, 2),
        non_comparable_pct=round(float((~common).mean()) * 100, 2),
        comparable_px=k, total_px=n, block_reason=reason)


# =====================================================================
# M05-04 FVC 统一端元 / 基准期估计 / 版本锁定
# =====================================================================
def validate_endmembers(soil: float, veg: float) -> tuple:
    """物理约束：有限、植被端元严格大于裸土端元（间隔 ≥0.01）"""
    s, v = float(soil), float(veg)
    if not (np.isfinite(s) and np.isfinite(v)):
        raise ValueError("FVC 端元必须是有限数值")
    if v - s < 0.01:
        raise ValueError(f"植被端元必须大于裸土端元（收到 soil={s:.4f}, veg={v:.4f}）")
    return s, v


@dataclass(frozen=True)
class FvcEndmemberSpec:
    """版本化端元：换端元即生成新版本，并要求整序列重算"""

    soil: float
    veg: float
    version: str
    method: str = "baseline-fixed"
    baseline_scene_id: str = ""
    samples: dict = field(default_factory=dict)

    def __post_init__(self):
        validate_endmembers(self.soil, self.veg)
        if not str(self.version).strip():
            raise ValueError("FVC 端元版本不能为空")

    def to_dict(self) -> dict:
        return {"soil": self.soil, "veg": self.veg, "version": self.version,
                "method": self.method, "baseline_scene_id": self.baseline_scene_id,
                "samples": dict(self.samples)}


def make_endmember_version(soil: float, veg: float, method: str = "baseline-fixed",
                           baseline_scene_id: str = "") -> str:
    """端元数据决定版本号（同数据必得同版本，换端元必换版本）"""
    payload = json.dumps([round(float(soil), 6), round(float(veg), 6),
                          str(method), str(baseline_scene_id)],
                         ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:8]
    return f"fvc-em-{digest}"


def estimate_fvc_endmembers(ndvi: np.ndarray, method: str = "percentile",
                            soil_pct: float = 5.0, veg_pct: float = 98.0,
                            baseline_scene_id: str = "",
                            samples: dict | None = None) -> FvcEndmemberSpec:
    """从基准期 NDVI 估计端元并锁定版本（默认 P5/P98 + 物理约束）"""
    v = np.asarray(ndvi, dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        raise ValueError("基准期 NDVI 无有效像元，无法估计端元")
    if str(method).lower() == "fixed":
        raise ValueError("fixed 模式请直接用 FvcEndmemberSpec 指定端元")
    soil = float(np.percentile(v, soil_pct))
    veg = float(np.percentile(v, veg_pct))
    if soil < 0.03:
        soil = 0.03
    soil, veg = validate_endmembers(soil, max(veg, soil + 0.15))
    version = make_endmember_version(soil, veg, method, baseline_scene_id)
    return FvcEndmemberSpec(soil, veg, version, method=method,
                            baseline_scene_id=baseline_scene_id,
                            samples=dict(samples or {}))


def fvc_from_ndvi(ndvi: np.ndarray, spec: FvcEndmemberSpec) -> np.ndarray:
    """像元二分法：FVC = clip((NDVI - soil) / (veg - soil), 0, 1)"""
    s, v = validate_endmembers(spec.soil, spec.veg)
    a = np.asarray(ndvi, dtype=np.float32)
    out = np.clip((a - s) / (v - s), 0.0, 1.0).astype(np.float32)
    out[~np.isfinite(a)] = np.nan
    return out


def endmember_change_note(old: FvcEndmemberSpec, new: FvcEndmemberSpec) -> str | None:
    """端元变更提示：新旧版本不同必须整序列重算，禁止混用"""
    if old.version == new.version and abs(old.soil - new.soil) < 1e-9 \
            and abs(old.veg - new.veg) < 1e-9:
        return None
    return (f"FVC 端元已变更（{old.version} → {new.version}，"
            f"soil {old.soil:.3f}→{new.soil:.3f}、veg {old.veg:.3f}→{new.veg:.3f}）："
            "历史序列必须用新端元做整序列重算，新旧版本结果不可混比")


def save_endmember_spec(spec: FvcEndmemberSpec, path) -> str:
    """把锁定端元写到版本文件（路径由调用方给定，模块不猜项目目录）"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(spec.to_dict(), ensure_ascii=False, indent=2),
                 encoding="utf-8")
    return str(p)


def load_endmember_spec(path) -> FvcEndmemberSpec:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return FvcEndmemberSpec(soil=float(d["soil"]), veg=float(d["veg"]),
                            version=str(d["version"]),
                            method=str(d.get("method", "baseline-fixed")),
                            baseline_scene_id=str(d.get("baseline_scene_id", "")),
                            samples=dict(d.get("samples") or {}))


# =====================================================================
# M05-06 差值与时序一致性：统一公式/参数快照/分级色带/统计
# =====================================================================
DIFF_FORMULA_VERSION = "v1.4-subtract-b-minus-a"
CHANGE_GRADES = ((-1e9, -0.40, "显著下降", "#2166ac"),
                 (-0.40, -0.20, "明显下降", "#67a9cf"),
                 (-0.20, -0.05, "轻微下降", "#d1e5f0"),
                 (-0.05, 0.05, "基本不变", "#f7f7f7"),
                 (0.05, 0.20, "轻微上升", "#fddbc7"),
                 (0.20, 0.40, "明显上升", "#ef8a62"),
                 (0.40, 1e9, "显著上升", "#b2182b"))


def stable_signature(obj) -> str:
    """参数快照的稳定哈希（同参数必同签名，用于判定公式/参数是否一致）"""
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class DiffSnapshot:
    """一次差值的公式与参数快照：时序与差值必须共用同一快照"""

    index: str
    grid_name: str
    grid_signature: str
    formula_version: str = DIFF_FORMULA_VERSION
    norm_method: str = "none"
    norm_signature: str = ""
    grade_scheme: str = "v1.4-change-7"
    color_ramp: str = "RdBu-reversed"

    def to_dict(self) -> dict:
        return {"index": self.index, "grid_name": self.grid_name,
                "grid_signature": self.grid_signature,
                "formula_version": self.formula_version,
                "norm_method": self.norm_method,
                "norm_signature": self.norm_signature,
                "grade_scheme": self.grade_scheme,
                "color_ramp": self.color_ramp}

    def same_as(self, other: "DiffSnapshot") -> bool:
        return self.to_dict() == other.to_dict()


def make_diff_snapshot(index: str, grid, norm_method: str = "none",
                       norm_params: dict | None = None) -> DiffSnapshot:
    """由标准网格 + 归一化参数生成快照（grid 可为 StandardGrid 或 dict）"""
    if hasattr(grid, "to_dict"):
        g = grid.to_dict()
    else:
        g = dict(grid)
    return DiffSnapshot(
        index=str(index).upper(), grid_name=str(g.get("name", "unknown")),
        grid_signature=stable_signature(g), norm_method=str(norm_method),
        norm_signature=stable_signature(norm_params or {}))


def grade_change(arr: np.ndarray, breaks=None) -> np.ndarray:
    """按统一分级/色带把差值分级（返回 int 类别，0 为无效）"""
    b = [g[1] for g in CHANGE_GRADES[:-1]] if breaks is None else list(breaks)
    out = np.zeros(np.asarray(arr).shape, np.int8)
    finite = np.isfinite(arr)
    out[finite] = np.digitize(np.asarray(arr)[finite], b) + 1
    return out


def diff_arrays(a, b, mask_a=None, mask_b=None, interval_days=None,
                snapshot: DiffSnapshot | None = None,
                pixel_area_km2: float | None = None) -> dict:
    """B − A，只在共同有效区计算；统计逐期覆盖率/有效率/缺测比例/时间间隔。

    相同输入差值为零、交换期次符号反转；无有效像元时统计为空（mean=None）。
    """
    x = np.asarray(a, dtype=np.float32)
    y = np.asarray(b, dtype=np.float32)
    if x.shape != y.shape:
        raise ValueError(f"差值两期尺寸不同：{x.shape} vs {y.shape}")
    if mask_a is None:
        ma = np.isfinite(x)
    else:
        ma = np.asarray(mask_a, bool) & np.isfinite(x)
    if mask_b is None:
        mb = np.isfinite(y)
    else:
        mb = np.asarray(mask_b, bool) & np.isfinite(y)
    cv = common_valid_area(ma, mb)
    out = np.full(x.shape, np.nan, np.float32)
    out[cv.comparable] = y[cv.comparable] - x[cv.comparable]
    n = int(cv.comparable_px)
    stats = {
        "a_valid_pct": cv.a_valid_pct, "b_valid_pct": cv.b_valid_pct,
        "common_valid_pct": cv.comparable_pct,
        "missing_pct": cv.non_comparable_pct,
        "valid_px": n, "total_px": cv.total_px,
        "interval_days": (None if interval_days is None
                          else float(interval_days)),
        "formula_version": DIFF_FORMULA_VERSION,
        "snapshot": snapshot.to_dict() if snapshot else None,
    }
    if pixel_area_km2 is not None:
        px = float(pixel_area_km2)
        stats["pixel_area_km2"] = px
        stats["a_valid_km2"] = round(int(ma.sum()) * px, 4)
        stats["b_valid_km2"] = round(int(mb.sum()) * px, 4)
        stats["common_km2"] = round(float(n) * px, 4)
        stats["missing_km2"] = round(float(cv.total_px - n) * px, 4)
    if n == 0:
        stats.update({"empty": True, "mean": None, "std": None,
                      "min": None, "max": None, "pct_valid": 0.0})
    else:
        v = out[cv.comparable]
        stats.update({"empty": False, "mean": round(float(np.mean(v)), 6),
                      "std": round(float(np.std(v)), 6),
                      "min": round(float(np.min(v)), 6),
                      "max": round(float(np.max(v)), 6),
                      "pct_valid": cv.comparable_pct})
    return {"arr": out, "stats": stats, "common_validity": cv,
            "grades": grade_change(out)}


def utfvi_temperature_note(index: str) -> str | None:
    """UTFVI 是相对热岛指标，禁止作为跨景绝对温度比较依据（M05-06）"""
    if str(index).upper() == "UTFVI":
        return ("UTFVI 为归一化相对热岛指数，仅反映像元与场景均温的相对关系；"
                "禁止用它做跨景绝对地温比较，绝对温度请用 LST（K/℃）")
    return None


# =====================================================================
# M05-07 质量报告：BLOCK / WARN / OK 三态，单一处理标志
# =====================================================================
@dataclass
class QualityIssue:
    level: str
    code: str
    message: str
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"level": self.level, "code": self.code,
                "message": self.message, "detail": dict(self.detail)}


# 严格模式下由 WARN 升级为 BLOCK 的代码（模型回退/传感器差异/网格偏移等）
STRICT_BLOCK_CODES = frozenset({
    "model_fallback", "sensor_diff", "grid_shift", "grid_blocked",
    "data_level_mismatch", "common_valid_insufficient",
})


class QualityReport:
    """每次分析输出一份；预览/统计文件/Excel/地图/报告共用 flags()。"""

    def __init__(self, scene_id: str = "", index: str = "", strict: bool = False):
        self.scene_id = str(scene_id)
        self.index = str(index)
        self.strict = bool(strict)
        self.issues: list[QualityIssue] = []

    def add(self, level: str, code: str, message: str,
            strict_block: bool = False, **detail) -> "QualityReport":
        level = str(level).upper()
        if level not in _LEVEL_RANK:
            raise ValueError(f"未知质量状态：{level}（应为 BLOCK/WARN/OK）")
        if self.strict and strict_block and level == WARN:
            level = BLOCK
            message = f"[严格模式] {message}"
        self.issues.append(QualityIssue(level, code, str(message), detail))
        return self

    def block(self, code: str, message: str, **detail) -> "QualityReport":
        return self.add(BLOCK, code, message, **detail)

    def warn(self, code: str, message: str, strict_block: bool = False,
             **detail) -> "QualityReport":
        return self.add(WARN, code, message, strict_block=strict_block, **detail)

    def ok(self, code: str, message: str, **detail) -> "QualityReport":
        return self.add(OK, code, message, **detail)

    def require(self, condition: bool, code: str, message: str,
                level: str = BLOCK, **detail) -> bool:
        if not condition:
            self.add(level, code, message, **detail)
        return bool(condition)

    @property
    def status(self) -> str:
        if not self.issues:
            return OK
        return max((i.level for i in self.issues), key=lambda x: _LEVEL_RANK[x])

    @property
    def publishable(self) -> bool:
        """严格模式下存在 BLOCK 项即不得发布合格结论"""
        return not any(i.level == BLOCK for i in self.issues)

    def flags(self) -> dict:
        """所有输出通道共用的处理标志（预览/统计/Excel/地图/报告取同一份）"""
        status = self.status
        return {
            "status": status,
            "publishable": self.publishable,
            "processing_flag": {OK: "ok", WARN: "warning", BLOCK: "blocked"}[status],
            "strict": self.strict,
            "n_block": sum(i.level == BLOCK for i in self.issues),
            "n_warn": sum(i.level == WARN for i in self.issues),
            "codes": [i.code for i in self.issues],
            "warnings": [i.message for i in self.issues if i.level == WARN],
            "blocks": [i.message for i in self.issues if i.level == BLOCK],
        }

    def to_dict(self) -> dict:
        return {"scene_id": self.scene_id, "index": self.index,
                "flags": self.flags(),
                "issues": [i.to_dict() for i in self.issues]}


def check_missing_bands(report: QualityReport, scene: dict, needed) -> QualityReport:
    have = set((scene.get("bands") or {}).keys())
    missing = [k for k in needed if k not in have]
    if missing:
        report.block("missing_band", f"缺少必需波段：{', '.join(map(str, missing))}",
                     missing=missing)
    else:
        report.ok("missing_band", "必需波段齐全")
    return report


def check_grid(report: QualityReport, alignment: dict) -> QualityReport:
    """对齐记录来自 geom.align_to_standard / check_alignment"""
    if not alignment:
        return report
    if str(alignment.get("status")) == "BLOCK":
        report.block("grid_blocked", str(alignment.get("reason", "网格无法配准")),
                     strict_block=True)
    elif alignment.get("action") == "reproject":
        report.warn("grid_shift", str(alignment.get("reason", "跨 CRS 重投影")),
                    strict_block=True)
    elif alignment.get("action") == "resample":
        report.warn("grid_shift", "网格分辨率/偏移不一致，已按重采样口径处理",
                    strict_block=True)
    elif alignment.get("action") == "reindex":
        report.warn("grid_shift", "检测到整像元平移，已按地理坐标重排",
                    strict_block=True)
    return report


def check_data_level(report: QualityReport, level_a: str, level_b: str,
                     allow_mixed: bool = False) -> QualityReport:
    la, lb = str(level_a).upper(), str(level_b).upper()
    if la != lb and not allow_mixed:
        report.block("data_level_mismatch",
                     f"两期数据级别不一致（{la} vs {lb}）：TOA 与 BOA 禁止直接相减",
                     strict_block=True, level_a=la, level_b=lb)
    elif la != lb:
        report.warn("data_level_diff", f"两期数据级别不同（{la} vs {lb}），已按显式授权比较")
    return report


def check_masks(report: QualityReport, validity: CommonValidity,
                min_coverage_pct: float = 30.0) -> QualityReport:
    if validity.block_reason:
        report.block("common_valid_insufficient", validity.block_reason,
                     strict_block=True)
    elif validity.comparable_pct < min_coverage_pct:
        report.warn("mask_coverage",
                    f"共同有效区仅 {validity.comparable_pct}%，结果代表性有限")
    else:
        report.ok("mask_coverage", f"共同有效区 {validity.comparable_pct}%")
    return report


def check_resample(report: QualityReport, rec) -> QualityReport:
    """记录降采样与放大口径；放大不得被标记为真实分辨率提升"""
    if rec is None:
        return report
    d = rec.to_dict() if hasattr(rec, "to_dict") else dict(rec)
    method = str(d.get("method", "none"))
    if method in ("average", "bilinear"):
        report.warn("resample", f"重采样方法 {method}（缩放 {d.get('scale')}）："
                    + str(d.get("note", "")), scale=d.get("scale"), method=method)
    return report


def check_distribution(report: QualityReport, arr: np.ndarray) -> QualityReport:
    v = np.asarray(arr, dtype=float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        report.block("empty_result", "结果无有效像元")
    elif float(np.std(v)) < 1e-6:
        report.warn("flat_distribution", "数值几乎无起伏（标准差≈0），可能为均匀地表或过度掩膜")
    else:
        report.ok("distribution", "数值分布正常")
    return report


def check_model_fallback(report: QualityReport, fallback: str | None) -> QualityReport:
    if fallback:
        report.warn("model_fallback", f"模型/参数发生回退：{fallback}", strict_block=True)
    return report


def check_sensor_diff(report: QualityReport, source_a: str, source_b: str) -> QualityReport:
    if str(source_a).lower() != str(source_b).lower():
        report.warn("sensor_diff",
                    f"跨传感器比较（{source_a} → {source_b}）：需确认已做归一化与共同有效区",
                    strict_block=True, source_a=source_a, source_b=source_b)
    return report


def build_quality_report(scene_id: str = "", index: str = "", strict: bool = False,
                         **checks) -> QualityReport:
    """一次性组装报告：checks 可含 scene/needed/alignment/level_a/level_b/..."""
    r = QualityReport(scene_id, index, strict)
    scene, needed = checks.get("scene"), checks.get("needed")
    if scene and needed:
        check_missing_bands(r, scene, needed)
    if checks.get("alignment"):
        check_grid(r, checks["alignment"])
    if checks.get("level_a") and checks.get("level_b"):
        check_data_level(r, checks["level_a"], checks["level_b"],
                         bool(checks.get("allow_mixed", False)))
    if checks.get("validity"):
        check_masks(r, checks["validity"],
                    float(checks.get("min_coverage_pct", 30.0)))
    if checks.get("resample"):
        check_resample(r, checks["resample"])
    if "arr" in checks:
        check_distribution(r, checks["arr"])
    if checks.get("fallback"):
        check_model_fallback(r, checks["fallback"])
    if checks.get("source_a") and checks.get("source_b"):
        check_sensor_diff(r, checks["source_a"], checks["source_b"])
    return r


def _finite_ratio(arr) -> float:
    a = np.asarray(arr)
    return float(np.isfinite(a).mean()) if a.size else 0.0


__all__ = [
    "BLOCK", "WARN", "OK", "CommonValidity", "common_valid_area",
    "validate_endmembers", "FvcEndmemberSpec", "make_endmember_version",
    "estimate_fvc_endmembers", "fvc_from_ndvi", "endmember_change_note",
    "save_endmember_spec", "load_endmember_spec",
    "DIFF_FORMULA_VERSION", "CHANGE_GRADES", "stable_signature", "DiffSnapshot",
    "make_diff_snapshot", "grade_change", "diff_arrays", "utfvi_temperature_note",
    "QualityIssue", "STRICT_BLOCK_CODES", "QualityReport",
    "check_missing_bands", "check_grid", "check_data_level", "check_masks",
    "check_resample", "check_distribution", "check_model_fallback",
    "check_sensor_diff", "build_quality_report",
]
