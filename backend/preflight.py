# -*- coding: utf-8 -*-
"""启动前依赖预检（RS-02）。

背景
----
旧版 `requirements.txt` 漏了 `pyproj`，而 `mining` / `eco` / `projects` /
`spatial_match` 等模块在顶层直接 import pyproj。全新环境只装基础清单时，
主应用会在 import 阶段直接崩掉，且报错是英文的 ModuleNotFoundError，用户
无从判断「是装漏了还是环境坏了」。

本模块在启动时（lifespan 内）做一次快速导入自检，把所有必需的第三方依赖
逐个验证，缺失时给出**中文、可操作**的安装提示并阻止服务以半残状态启动；
可选模型依赖（建筑 SAM / 生态 ML）缺失只记录告警，不影响主流程。

约定
----
* `BASE_MODULES`：基础安装（requirements.txt）必须具备的运行时依赖；
* `MODEL_MODULES`：扩展安装（requirements-buildings.txt 等）的可选依赖；
* `check_imports()` 返回结构化报告，不抛异常（供诊断接口与测试复用）；
* `assert_ready()` 在必需依赖缺失时抛 RuntimeError，供启动钩子调用。
"""
from __future__ import annotations

import importlib
import platform
import sys

# (导入名, 清单声明, 用途说明)
BASE_MODULES: list[tuple[str, str, str]] = [
    ("fastapi", "fastapi>=0.110,<1", "Web 框架"),
    ("uvicorn", "uvicorn[standard]>=0.29,<1", "ASGI 服务"),
    ("rasterio", "rasterio>=1.3.10,<2", "栅格读写与裁剪"),
    ("numpy", "numpy>=1.26,<3", "数组运算"),
    ("scipy", "scipy>=1.13,<2", "空间/统计计算"),
    ("requests", "requests>=2.31,<3", "数据检索与下载"),
    ("shapely", "shapely>=2.0,<3", "矢量几何"),
    ("pyproj", "pyproj>=3.6,<4", "投影转换与测地面积"),
    ("multipart", "python-multipart>=0.0.9,<1", "文件上传"),
]

MODEL_MODULES: list[tuple[str, str, str]] = [
    ("lightgbm", "lightgbm>=4.0,<5", "生态分类机器学习（可选，缺失时其余指数与专题照常可用）"),
    ("samgeo", "segment-geospatial[samgeo]>=1.6,<2", "建筑物提取 SAM（可选，需另装扩展清单）"),
]

_HINTS = {
    "pyproj": 'pip install "pyproj>=3.6,<4"（或重新执行 pip install -r requirements.txt）',
    "shapely": 'pip install "shapely>=2.0,<3"',
    "rasterio": 'pip install "rasterio>=1.3.10,<2"',
    "samgeo": 'pip install -r requirements-buildings.txt',
    "lightgbm": 'pip install "lightgbm>=4.0,<5"',
}


def _version(mod) -> str | None:
    v = getattr(mod, "__version__", None)
    if v:
        return str(v)
    try:                                  # 少数包只有 importlib.metadata 版本
        from importlib.metadata import version as _v
        return _v(str(getattr(mod, "__name__", "")) or "")
    except Exception:
        return None


def _try(name: str) -> dict:
    try:
        mod = importlib.import_module(name)
        return {"module": name, "ok": True, "version": _version(mod), "error": None}
    except Exception as e:                # ImportError / OSError（DLL 加载失败）都算缺失
        msg = f"{type(e).__name__}: {e}"
        hint = _HINTS.get(name)
        if hint is None:
            decl = next((d for m, d, _ in BASE_MODULES + MODEL_MODULES if m == name), "")
            hint = f"pip install \"{decl}\"" if decl else "重新安装依赖"
        return {"module": name, "ok": False, "version": None,
                "error": msg, "hint": hint}


def check_imports() -> dict:
    """逐项验证基础依赖与可选模型依赖；不抛异常。"""
    required = [_try(name) for name, _, _ in BASE_MODULES]
    optional = [_try(name) for name, _, _ in MODEL_MODULES]
    missing = [x for x in required if not x["ok"]]
    return {
        "ok": not missing,
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "platform": platform.platform(),
        "required": required,
        "optional": optional,
        "missing": [x["module"] for x in missing],
        "missing_optional": [x["module"] for x in optional if not x["ok"]],
        "reasons": [
            f"缺少必需依赖 {x['module']}（{x['error']}）→ 请执行：{x['hint']}"
            for x in missing
        ],
    }


def format_report(rep: dict | None = None) -> str:
    """给人看的一行中文摘要（写启动日志）"""
    rep = rep or check_imports()
    if rep["ok"]:
        opt = rep.get("missing_optional") or []
        extra = f"；未安装可选组件：{', '.join(opt)}（不影响基础功能）" if opt else ""
        return (f"依赖预检通过：Python {rep['python']}，"
                f"基础依赖 {len(rep['required'])} 项齐全{extra}")
    return ("依赖预检失败：" + "；".join(rep.get("reasons") or [])
            + "。服务已中止启动，请按提示补齐依赖后重试。")


def assert_ready(rep: dict | None = None) -> dict:
    """必需依赖缺失时抛出中文 RuntimeError，阻止服务半残启动。"""
    rep = rep or check_imports()
    if not rep["ok"]:
        raise RuntimeError(format_report(rep))
    return rep
