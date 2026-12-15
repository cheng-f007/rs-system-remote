"""五期：LightGBM 机器学习分类（训练 / 推理 / 模型管理 / 与决策树对比）

专家裁决要点：
  - 优雅降级：lightgbm 缺失时 LGB_AVAILABLE=False，API 报 503 而非启动崩溃；
  - 缺失特征填 NaN（features_ml 已完成），LightGBM 原生处理；
  - 结果写独立目录 results/<sid>/ECO_ML/，meta 带 method=lgbm，不污染 ECO.tif；
  - 训练异步（app 层用 tasks.create_task），本模块 update(p,msg) 回调进度；
  - 精度评价纯 numpy（accuracy.py），空间分块 holdout；
  - 决策树 vs ML 对比走 McNemar + 混淆矩阵 + 面积差。

依赖：lightgbm + numpy + scipy(可选)；不引 sklearn。
"""
import importlib
import json
import os
import uuid
from datetime import datetime

import numpy as np

# RS-10：保留导入期异常对象，status() 才能区分「未安装」与「动态库加载失败」。
_LGB_IMPORT_ERROR: Exception | None = None
try:
    import lightgbm as lgb
    LGB_AVAILABLE = True
    LGB_VERSION = getattr(lgb, "__version__", "unknown")
except Exception as e:
    _LGB_IMPORT_ERROR = e
    lgb = None
    LGB_AVAILABLE = False
    LGB_VERSION = None

from ..config import DATA_DIR
from .features_ml import build_feature_arrays, stack_matrix, FEATURE_ORDER
from . import accuracy as acc
from . import samples as smp
from .samples import CLASS_NAMES, CLASSES
from .rules import ECO_CLASSES

MODELS_DIR = os.path.join(DATA_DIR, "models", "eco_ml")
ACTIVE_FILE = os.path.join(MODELS_DIR, "active.json")

# LightGBM 默认参数（专家裁决：抗伪标签噪声 = 浅树 + min_data_in_leaf + L1/L2）
DEFAULT_PARAMS = {
    "objective": "multiclass",
    "num_class": 7,
    "metric": "multi_logloss",
    "learning_rate": 0.05,
    "num_leaves": 31,
    "min_data_in_leaf": 100,
    "feature_fraction": 0.85,
    "bagging_fraction": 0.85,
    "bagging_freq": 1,
    "lambda_l1": 0.1,
    "lambda_l2": 1.0,
    "verbosity": -1,
    "num_threads": 0,
    "seed": 42,
}
DEFAULT_ROUNDS = 300


class MLError(RuntimeError):
    """ML 模块错误（缺依赖 / 无样本 / 无模型）"""


# ---------------- RS-10 依赖诊断（纯函数式，可注入 importer 模拟失败） ----------------
def _looks_like_dll_error(exc: BaseException) -> bool:
    """Windows 上 DLL 加载失败既可能是 OSError 也可能是 ImportError，按文案兜底。"""
    msg = str(exc).lower()
    return ("dll load failed" in msg or "winerror 126" in msg
            or "winerror 127" in msg or "winerror 193" in msg
            or "cannot open shared object file" in msg)


def _classify_lgb_error(exc: BaseException) -> tuple[str, str]:
    if _looks_like_dll_error(exc) or isinstance(exc, OSError):
        return "dll_load_failed", (
            "LightGBM 动态库加载失败（Windows 常见：缺 Visual C++ 运行库、"
            "CPU 指令集/系统版本不兼容）。请安装 VC++ 2015-2022 运行库，"
            "必要时重装匹配本机的 lightgbm 轮子，并重启后端服务。"
            "二至四期决策树分析不受影响，仅五期 ML 分类不可用。")
    if isinstance(exc, (ModuleNotFoundError, ImportError)):
        missing = getattr(exc, "name", None) or ""
        tail = f"（缺失模块：{missing}）" if missing else ""
        return "not_installed", (
            f"lightgbm 未安装或依赖缺失{tail}：请在部署环境执行 pip install lightgbm，"
            "安装完成后需重启后端服务才能生效（依赖在启动时加载）。"
            "requirements.txt 已包含该依赖；二至四期决策树分析不受影响，仅五期 ML 分类不可用。")
    return "runtime_error", (
        f"LightGBM 初始化时发生运行时错误：{exc}。请检查运行环境与版本兼容性后重启后端。")


def _default_lgb_importer():
    """默认 importer：复用启动期导入结果；否则重新 importlib 试探。"""
    if LGB_AVAILABLE and lgb is not None:
        return lgb
    if _LGB_IMPORT_ERROR is not None:
        raise _LGB_IMPORT_ERROR
    return importlib.import_module("lightgbm")


def diagnose_lightgbm(*, importer=None) -> dict:
    """LightGBM 依赖诊断。importer 可注入 mock，不触发 pip / 下载。

    返回 {available, kind, reason, detail}；kind ∈ ok/not_installed/
    dll_load_failed/runtime_error。
    """
    importer = importer or _default_lgb_importer
    try:
        mod = importer()
    except Exception as e:
        kind, reason = _classify_lgb_error(e)
        return {"available": False, "kind": kind, "reason": reason,
                "detail": f"{type(e).__name__}: {e}"}
    if mod is None:
        kind, reason = _classify_lgb_error(ModuleNotFoundError("lightgbm"))
        return {"available": False, "kind": kind, "reason": reason,
                "detail": "importer 返回 None"}
    version = getattr(mod, "__version__", "unknown")
    return {"available": True, "kind": "ok",
            "reason": f"LightGBM 依赖就绪（version={version}）",
            "detail": f"version={version}"}


def _require_lgb():
    if not LGB_AVAILABLE or lgb is None:
        raise MLError(diagnose_lightgbm()["reason"])


def status() -> dict:
    """依赖状态 + 当前激活模型（供前端 /api/eco/ml/status，HTTP 200 降级）。

    RS-10：kind 细分 lightgbm 未安装 / 动态库加载失败；
    RS-11：显式回传活动模型的 validation_method / validation_label。
    """
    diag = diagnose_lightgbm()
    active = active_model()
    active_meta = active.get("meta") if active else None
    return {
        "available": diag["available"],
        "kind": diag["kind"],
        "lightgbm_version": LGB_VERSION,
        "reason": diag["reason"],
        "detail": diag["detail"],
        "active_model": active.get("version") if active else None,
        "active_meta": active_meta,
        "validation_method": (active_meta or {}).get("validation_method"),
        "validation_label": (active_meta or {}).get("validation_label"),
        "model_count": len(list_models()),
        "feature_order": list(FEATURE_ORDER),
        "classes": ECO_CLASSES,
    }


# ---------------- 模型持久化 ----------------
def _ensure_models_dir():
    os.makedirs(MODELS_DIR, exist_ok=True)


def list_models() -> list[dict]:
    _ensure_models_dir()
    out = []
    for name in sorted(os.listdir(MODELS_DIR), reverse=True):
        d = os.path.join(MODELS_DIR, name)
        if not os.path.isdir(d) or not os.path.isfile(os.path.join(d, "meta.json")):
            continue
        try:
            with open(os.path.join(d, "meta.json"), "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            continue
        out.append({"version": name,
                    "created": meta.get("created"),
                    "source": meta.get("source"),
                    "n_samples": meta.get("n_samples"),
                    "accuracy": meta.get("accuracy"),
                    "feature_count": len(meta.get("feature_order") or [])})
    return out


def active_model() -> dict | None:
    _ensure_models_dir()
    if not os.path.isfile(ACTIVE_FILE):
        return None
    try:
        with open(ACTIVE_FILE, "r", encoding="utf-8") as f:
            ptr = json.load(f)
        version = ptr.get("version")
        d = os.path.join(MODELS_DIR, version or "")
        if not version or not os.path.isfile(os.path.join(d, "model.txt")):
            return None
        with open(os.path.join(d, "meta.json"), "r", encoding="utf-8") as f:
            meta = json.load(f)
        return {"version": version, "model_path": os.path.join(d, "model.txt"),
                "meta": meta}
    except Exception:
        return None


def set_active(version: str) -> dict:
    _ensure_models_dir()
    d = os.path.join(MODELS_DIR, version)
    if not os.path.isfile(os.path.join(d, "model.txt")):
        raise MLError(f"模型版本 {version} 不存在")
    tmp = ACTIVE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": version, "set": datetime.now().isoformat(timespec="seconds")}, f)
    os.replace(tmp, ACTIVE_FILE)
    return {"version": version, "ok": True}


def _new_version_id() -> str:
    """RS-11：秒级时间戳 + 4 位唯一后缀，避免连续两次训练同秒重名。"""
    base = "eco_v" + datetime.now().strftime("%Y%m%d_%H%M%S")
    for _ in range(100):
        version = f"{base}_{uuid.uuid4().hex[:4]}"
        if not os.path.exists(os.path.join(MODELS_DIR, version)):
            return version
    return f"{base}_{uuid.uuid4().hex}"   # 极端碰撞兜底


# ---------------- RS-11 验证口径 ----------------
VALIDATION_LABELS = {
    "spatial-holdout": "空间分块留出验证（真实坐标 64px 块，防空间自相关泄漏）",
    "stratified-random": "分层随机验证（按类别分层随机划分，存在空间自相关泄漏风险）",
}
MIN_SAMPLES_FOR_SPATIAL = 500
MIN_CLASSES_FOR_SPATIAL = 3
MIN_VAL_PIXELS = 20


def plan_validation(y: np.ndarray, rows: np.ndarray, cols: np.ndarray, *,
                    val_frac: float = 0.2, strict_mode: bool = False,
                    min_samples: int = MIN_SAMPLES_FOR_SPATIAL,
                    min_classes: int = MIN_CLASSES_FOR_SPATIAL) -> tuple:
    """划分训练/验证索引并返回显式验证口径。

    返回 (tr, va, info)；info 固定含 validation_method、validation_label、
    degraded、degradation_reason、sample_advice、split_method。
    strict_mode=True 时样本不足 / 空间块类别不全直接抛 MLError 提示补样，
    不做静默降级（RS-11 验收点）。
    """
    y = np.asarray(y)
    rows, cols = np.asarray(rows), np.asarray(cols)
    n = int(y.size)
    classes_present = np.unique(y)
    rng = np.random.default_rng(42)

    def _stratified():
        tr_list, va_list = [], []
        for c in classes_present:
            idx = np.flatnonzero(y == c)
            rng.shuffle(idx)
            nv = max(1, int(len(idx) * val_frac))
            va_list.append(idx[:nv])
            tr_list.append(idx[nv:])
        return np.concatenate(tr_list), np.concatenate(va_list)

    reasons = []
    if n < min_samples:
        reasons.append(f"有效样本 {n} < {min_samples}")
    if len(classes_present) < min_classes:
        reasons.append(f"类别数 {len(classes_present)} < {min_classes}")
    advice = ("建议补充样本至 ≥%d 像元且覆盖 ≥%d 类后重训，以启用空间分块留出验证"
              % (min_samples, min_classes))

    if reasons:
        why = "；".join(reasons)
        if strict_mode:
            raise MLError(f"严格验收模式：样本不满足空间分块验证要求（{why}）。{advice}")
        tr, va = _stratified()
        method = "stratified-random"
        split_method = f"stratified-random (样本不足降级：{why})"
    else:
        tr, va, _ = acc.spatial_holdout(rows, cols, val_frac=val_frac,
                                        block_size=64, seed=42)
        tr, va = np.asarray(tr), np.asarray(va)
        method = "spatial-holdout"
        split_method = "spatial-holdout (真实坐标 64px 块)"
        if va.size < MIN_VAL_PIXELS or len(np.unique(y[va])) < len(classes_present):
            why = (f"空间块验证集仅 {va.size} 像元 / {len(np.unique(y[va]))} 类，"
                   f"全样本 {len(classes_present)} 类")
            if strict_mode:
                raise MLError(
                    f"严格验收模式：{why}，空间分块验证不可用。"
                    "建议补样、缩小 block_size 或提高 val_frac 后重训，勿改为随机划分。")
            tr, va = _stratified()
            method = "stratified-random"
            split_method = f"stratified-random (空间块类别不全降级：{why})"

    degraded = method != "spatial-holdout"
    degrade_reason = None
    if degraded:
        degrade_reason = (reasons[0] if reasons
                          else split_method.split("：", 1)[-1].rstrip(")"))
    info = {
        "validation_method": method,
        "validation_label": VALIDATION_LABELS[method],
        "validation_degraded": degraded,
        "validation_degradation_reason": degrade_reason,
        "validation_sample_advice": advice if degraded else None,
        "strict_mode": bool(strict_mode),
        "n_samples": n,
        "n_classes": int(len(classes_present)),
        "n_train": int(tr.size),
        "n_val": int(va.size),
        "split_method": split_method,
    }
    return tr, va, info


# ---------------- 训练 ----------------
def train(scene_ids: list[str], *, source: str = "tree", label_path: str | None = None,
          params: dict | None = None, num_boost_round: int = DEFAULT_ROUNDS,
          min_conf: float = 0.7, max_per_class: int = 20000,
          target_size: tuple | None = None, val_frac: float = 0.2,
          strict_mode: bool = False, update=None) -> dict:
    """异步训练（update(p,msg) 回调进度）。

    多景训练：逐景抽样本 → 拼特征矩阵 → 空间分块 holdout → LightGBM → 精度评价 → 落盘。
    target_size: 推理栅格尺寸 (H,W)，用于从本地标签定位；None 时取首景尺寸。
    strict_mode: 严格验收模式，样本不足时提示补样而非静默降级（RS-11）。
    """
    _require_lgb()
    if not scene_ids:
        raise MLError("请提供至少 1 景训练场景")
    update = update or (lambda p, m: None)
    update(0.02, "构建训练样本…")

    X_parts, y_parts, row_parts, col_parts = [], [], [], []
    meta_first = None
    for i, sid in enumerate(scene_ids):
        # 1) 样本索引
        if source == "tree":
            s = smp.samples_from_tree(sid, min_conf=min_conf,
                                      max_per_class=max_per_class)
        elif source == "local":
            if not label_path:
                raise MLError("本地标签模式需提供 label_path")
            feats0, prof0, _ = build_feature_arrays(sid)
            shape = target_size or (prof0["height"], prof0["width"])
            s = smp.samples_from_local(label_path, shape, prof0["transform"],
                                       prof0.get("crs"), max_per_class=max_per_class)
        else:
            raise MLError(f"未知样本来源: {source}")
        if s["rows"].size == 0:
            update(0.05, f"场景 {sid} 无有效样本，跳过")
            continue
        # 2) 特征矩阵
        feats, prof, fnames = build_feature_arrays(sid)
        X = stack_matrix(feats, s["rows"], s["cols"], fnames)
        X_parts.append(X)
        y_parts.append(s["y"])
        row_parts.append(np.asarray(s["rows"]))
        col_parts.append(np.asarray(s["cols"]))
        if meta_first is None:
            meta_first = {"profile": prof, "feature_order": fnames,
                          "shape": (prof["height"], prof["width"]),
                          "sensor": prof.get("_sensor")}
        update(0.05 + 0.35 * (i + 1) / len(scene_ids),
               f"场景 {sid} 采样 {s['rows'].size} 像元")
    if not X_parts:
        raise MLError("所有场景均无有效训练样本（可提高决策树置信容忍度或改用本地标签）")

    X = np.concatenate(X_parts, axis=0)
    y = np.concatenate(y_parts, axis=0).astype(np.int64)
    rows_all = np.concatenate(row_parts)
    cols_all = np.concatenate(col_parts)
    # LightGBM 原生处理 NaN：只剔除"所有特征均 NaN"的无效行，
    # 不能要求全部有限（四波段传感器 LST/MNDWI/BSI 恒为 NaN，全列过滤会清空样本）。
    any_finite = np.isfinite(X).any(axis=1)
    X, y = X[any_finite], y[any_finite]
    rows_all, cols_all = rows_all[any_finite], cols_all[any_finite]
    if X.shape[0] < 50:
        raise MLError(f"有效样本仅 {X.shape[0]} (<50)，无法训练")
    n = X.shape[0]
    update(0.42, f"样本 {n} 像元 / {X.shape[1]} 特征，验证划分中…")

    # 3) 验证集划分（RS-11）：空间分块与分层随机分开标注，严格模式不静默降级
    tr, va, val_info = plan_validation(
        y, rows_all, cols_all, val_frac=val_frac, strict_mode=strict_mode)
    update(0.45, f"{val_info['validation_label']}：train={val_info['n_train']} / val={val_info['n_val']}")

    # 4) 训练
    p = dict(DEFAULT_PARAMS)
    p.update(params or {})
    dtrain = lgb.Dataset(X[tr], label=y[tr],
                         feature_name=list(FEATURE_ORDER), free_raw_data=False)
    update(0.5, "LightGBM 训练中…")
    booster = lgb.train(p, dtrain, num_boost_round=int(num_boost_round))
    update(0.82, "精度评价…")

    # 5) 精度评价（纯 numpy）
    yhat = booster.predict(X[va])
    ypred = np.argmax(yhat, axis=1).astype(np.int64)
    M = acc.confusion_matrix(y[va], ypred, 7)
    report = acc.accuracy_report(M, CLASS_NAMES)
    # 面积校正估计（以验证样本类比例为参考面积权重）
    area_est = acc.area_adjusted_estimate(M, 100.0)

    # 6) 落盘（model.txt + meta.json），active 首个模型自动激活
    version = _new_version_id()
    d = os.path.join(MODELS_DIR, version)
    _ensure_models_dir()
    os.makedirs(d, exist_ok=True)
    booster.save_model(os.path.join(d, "model.txt"))
    # 激活条件：仅当前无有效活动模型时自动激活首版；后续版本需显式 activate。
    # 注意 meta.json 尚未写出，active_model() 此刻读不到本版本，直接用 prior/version 判定。
    prior = active_model()
    activated = False
    if not prior:
        set_active(version)
        activated = True
    active_version = version if activated else (prior["version"] if prior else None)
    meta = {
        "version": version, "created": datetime.now().isoformat(timespec="seconds"),
        "source": source, "label_path": label_path,
        "scene_ids": list(scene_ids), "n_samples": int(n),
        "per_class": {str(k): v for k, v in smp_class_counts(y).items()},
        "feature_order": list(FEATURE_ORDER), "params": p,
        "num_boost_round": int(num_boost_round),
        "best_iteration": booster.current_iteration(),
        "accuracy": report, "area_adjusted": area_est,
        "sensor": meta_first.get("sensor"),
        "method": "lgbm", "rules_version": "ml-v1",
        **val_info,
        "activated": activated, "active_version": active_version,
        "boundary_note": (f"伪标签训练，精度为{val_info['validation_label']}内精度，"
                          "非独立实地验证；跨传感器/跨期需同模型同特征"),
    }
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    if activated:
        update(0.98, f"模型 {version} 已保存并激活（当前活动版本 {active_version}）")
    else:
        update(0.98, f"模型 {version} 已保存（活动版本仍为 {active_version}，"
                     f"如需切换请激活 {version}）")
    return {"version": version, "meta": meta, "accuracy": report,
            "validation_method": val_info["validation_method"],
            "validation_label": val_info["validation_label"],
            "active_version": active_version, "activated": activated,
            "note": (f"伪标签训练；{val_info['validation_label']}内精度仅作参考，"
                     "非独立实地验证")}


def smp_class_counts(y: np.ndarray) -> dict:
    return {int(c): int((y == c).sum()) for c in smp.CLASSES}


def ptr_active_matches(version: str) -> bool:
    a = active_model()
    return bool(a and a["version"] == version)


# ---------------- 推理 ----------------
def predict(scene_id: str, version: str | None = None, bbox=None,
            clip=None, gopts=None, adjust=None, update=None) -> dict:
    """对场景推理，结果写 results/<sid>/ECO_ML/（codes.tif + conf.tif + meta）。"""
    _require_lgb()
    update = update or (lambda p, m: None)
    act = active_model()
    if version:
        d = os.path.join(MODELS_DIR, version)
        if not os.path.isfile(os.path.join(d, "model.txt")):
            raise MLError(f"模型版本 {version} 不存在")
        model_path = os.path.join(d, "model.txt")
    else:
        if not act:
            raise MLError("无激活模型，请先训练或激活一个模型")
        model_path = act["model_path"]
        version = act["version"]
    update(0.05, "计算特征…")
    feats, prof, fnames = build_feature_arrays(scene_id, bbox, gopts, adjust, clip)
    # 严格复用模型特征顺序
    model_order = list(FEATURE_ORDER)
    if fnames != model_order:
        raise MLError("特征顺序与模型不一致")
    H, W = prof["height"], prof["width"]
    update(0.2, "模型推理（分块）…")
    booster = lgb.Booster(model_file=model_path)
    codes = np.zeros((H, W), np.uint8)
    conf = np.zeros((H, W), np.float32)
    CH = 512
    for r0 in range(0, H, CH):
        r1 = min(r0 + CH, H)
        rr = np.repeat(np.arange(r0, r1), W)
        cc = np.tile(np.arange(W), r1 - r0)
        X = stack_matrix(feats, rr, cc, model_order)
        valid_row = np.isfinite(X).any(axis=1)   # 全特征 NaN = nodata，不应输出类别
        proba = booster.predict(X[valid_row])
        pred = np.argmax(proba, axis=1).astype(np.uint8)
        # nodata 区写 0（未分类）且置信度 0，避免把无效区当有效类别统计面积
        block_pred = np.zeros(rr.size, np.uint8)
        block_conf = np.zeros(rr.size, np.float32)
        block_pred[valid_row] = pred
        block_conf[valid_row] = proba.max(axis=1).astype(np.float32)
        codes[r0:r1] = block_pred.reshape(r1 - r0, W)
        conf[r0:r1] = block_conf.reshape(r1 - r0, W)
        update(0.2 + 0.7 * r1 / H, f"推理 {r1}/{H} 行")
        del X, proba
    # 落盘独立目录
    out_dir = _eco_ml_dir(scene_id)
    os.makedirs(out_dir, exist_ok=True)
    _save_codes_codes(codes, prof, os.path.join(out_dir, "codes.tif"))
    _save_codes_conf(conf, prof, os.path.join(out_dir, "conf.tif"))
    from .stats import area_stats
    stats = area_stats(codes, prof)
    meta = {
        "scene_id": scene_id, "method": "lgbm", "model_version": version,
        "feature_order": model_order, "generated": datetime.now().isoformat(timespec="seconds"),
        "sensor": prof.get("_sensor"), "classes": ECO_CLASSES, "stats": stats,
    }
    with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    update(1.0, "推理完成")
    return {"scene_id": scene_id, "out_dir": out_dir,
            "codes_tif": os.path.join(out_dir, "codes.tif"),
            "conf_tif": os.path.join(out_dir, "conf.tif"),
            "meta": os.path.join(out_dir, "meta.json"),
            "model_version": version,
            "active_version": (active_model() or {}).get("version"),
            "classes": stats["classes"], "stats": stats,
            "note": "LightGBM 伪标签模型推理，独立于决策树结果"}


def _eco_ml_dir(scene_id: str) -> str:
    from ..indices.pipeline import results_dir
    return os.path.join(results_dir(scene_id), "ECO_ML")


def _save_codes_codes(codes: np.ndarray, prof: dict, path: str):
    import rasterio as rio
    from affine import Affine
    t = prof["transform"]
    tr = t if hasattr(t, "a") else Affine(*t[:6])
    with rio.open(path, "w", driver="GTiff", width=int(prof["width"]),
                  height=int(prof["height"]), count=1, dtype="uint8",
                  crs=prof.get("crs"), transform=tr, nodata=0,
                  compress="deflate", tiled=True, blockxsize=512,
                  blockysize=512) as dst:
        dst.write(codes, 1)


def _save_codes_conf(conf: np.ndarray, prof: dict, path: str):
    import rasterio as rio
    from affine import Affine
    t = prof["transform"]
    tr = t if hasattr(t, "a") else Affine(*t[:6])
    with rio.open(path, "w", driver="GTiff", width=int(prof["width"]),
                  height=int(prof["height"]), count=1, dtype="float32",
                  crs=prof.get("crs"), transform=tr, nodata=float("nan"),
                  compress="deflate", tiled=True, blockxsize=512,
                  blockysize=512, predictor=3) as dst:
        dst.write(conf.astype(np.float32), 1)


def compare(scene_id: str, version: str | None = None) -> dict:
    """决策树 ECO.tif vs ML ECO_ML/codes.tif 对比：OA/Kappa + 混淆矩阵 + 面积差。

    两栅格须同网格（shape/transform），否则抛 MLError 由 API 转 409。
    """
    import rasterio as rio
    from .codes import load_codes
    tree_codes, prof, _ = load_codes(scene_id)     # 决策树结果（不存在抛 EcoAlignmentError）
    ml_dir = _eco_ml_dir(scene_id)
    ml_path = os.path.join(ml_dir, "codes.tif")
    if not os.path.isfile(ml_path):
        raise MLError("该场景尚无 ML 分类结果，请先执行 ML 预测")
    # RS-11：对比必须显式声明所用 ML 模型版本，并与请求版本核对，防止版本错配。
    ml_model_version = None
    meta_path = os.path.join(ml_dir, "meta.json")
    if os.path.isfile(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                ml_model_version = json.load(f).get("model_version")
        except Exception:
            ml_model_version = None
    if version and ml_model_version and version != ml_model_version:
        raise MLError(f"指定版本 {version} 与该场景 ML 预测所用版本 "
                      f"{ml_model_version} 不一致，请先用该版本重新预测再对比")
    with rio.open(ml_path) as ds:
        if (ds.height, ds.width) != (prof["height"], prof["width"]):
            raise MLError("ML 与决策树栅格尺寸不一致，无法对比")
        if tuple(ds.transform) != tuple(prof["transform"]):
            raise MLError("ML 与决策树地理变换不一致，无法对比")
        ml_codes = ds.read(1).astype(np.uint8)
    valid = (tree_codes > 0) & (ml_codes > 0)
    M = acc.confusion_matrix(tree_codes[valid], ml_codes[valid], 7)
    report = acc.accuracy_report(M, CLASS_NAMES)   # 以决策树为参考
    # 面积差（km²）
    from .stats import pixel_km2
    px = pixel_km2(prof)
    area_rows = []
    for c in CLASSES[1:]:
        nt = int((tree_codes == c).sum())
        nm = int((ml_codes == c).sum())
        area_rows.append({"code": c, "label": ECO_CLASSES[c],
                          "tree_km2": round(nt * px, 4),
                          "ml_km2": round(nm * px, 4),
                          "delta_km2": round((nm - nt) * px, 4)})
    return {"scene_id": scene_id, "reference": "决策树 ECO.tif",
            "comparison": "ML ECO_ML/codes.tif", "agree_pixels": int(valid.sum()),
            "ml_model_version": ml_model_version,
            "active_version": (active_model() or {}).get("version"),
            "accuracy": report, "area": area_rows,
            "note": "以决策树为参考计算一致性，非绝对精度；两者均为像素级分类"}
