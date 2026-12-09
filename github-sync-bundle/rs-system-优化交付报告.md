# RS-System 整体优化交付报告

> **交付物**：`/workspace/rs-system-optimized/`（在原系统基础上整体优化的完整可运行副本）
> **优化范围**：此前分析报告识别的 P0/P1/P2 全部约 50 项，5 位领域专家（后端架构+安全 / 遥感算法 / InSAR / 前端 / 测试+文档）按文件独占边界并行实施
> **变更规模**：48 个文件，约 +2,800 行 / -1,100 行
> **配套文档**：《rs-system-系统优化分析总结.md》（问题依据）

---

## 一、交付概览

| 项目 | 结果 |
|---|---|
| Python 全量编译 + 模块导入 | ✅ 通过 |
| 前端 JS 语法检查（node --check） | ✅ 通过 |
| pytest 测试 | ✅ **69 passed, 0 failed, 0 skipped**（原基线 28 个可收集用例，多数不执行） |
| InSAR 闭环自检（verify_insar.py） | ✅ corr=0.9892 / std=1.13mm / 峰值偏差 2.2%，**优于原基线**（0.98 / 1.5mm / 2.6%） |
| 服务冒烟测试（uvicorn 启动） | ✅ 首页与关键 API 全部 200 |
| 安全实测 | ✅ 凭据泄露 404 / 敏感目录 403 / SSRF 内网 400 |
| 敏感数据 | ✅ 原系统真实凭据与运行时数据已全部剔除，data/ 交付为空骨架 |

---

## 二、批次一（P0）— 安全阻断与数据正确性，5/5 完成

| # | 问题 | 修复 |
|---|---|---|
| 1 | `/static` 挂载 data 目录泄露明文凭据 | 删除挂载（app.py），实测 `GET /static/credentials.json` 返回 404 |
| 2 | 上传文件名未净化可删库/任意写 | basename 净化 + mkstemp 随机临时名 + stem 白名单 + realpath 限制（app.py） |
| 3 | Landsat `name` 参数路径穿越 | 新增 `_safe_dir_name()` 全链路消毒，非法回退 entity_id（landsat.py） |
| 4 | 差值图地理配准错配 | 新增 `_align_pair`：bbox 交集 + `rasterio.warp.reproject` 地理对齐，返回正确 profile（indices/pipeline.py） |
| 5 | 解压炸弹无限额 | 条目数 20000 / 总量 8GB / 压缩比 300:1 三重限额，Zip Slip 反斜杠归一化防护（archive.py） |

## 三、批次二（P1）— 稳定性、精度与体验，30 项完成

**安全与数据治理（8 项）**：轻量本地认证（默认宽松开箱可用，`RS_AUTH=1` 强制，token 0o600 落盘）；Host 校验仅本机；SSRF 防护（scheme 白名单 + DNS 解析拒绝内网/回环/链路本地 IP，实测内网 URL 被拒）；fs 浏览拒绝 `/etc`、`/.ssh` 等敏感目录（实测 403，保留跨盘浏览功能）；凭据原子写 + 0o600；6S/快视图缓存治理；`.gitignore` 新建。

**后端架构（8 项）**：`TaskCancelled` 在所有重试分支前透传（取消即时生效）；场景注册表整锁原子化（新增 `update_scenes(fn)`）；裸 daemon 线程改有界 `ThreadPoolExecutor`（`RS_MAX_WORKERS` 默认 4，lifespan 优雅关闭）；调度器到期任务投递任务池 + 链式守护加容错日志；FTP timeout 元组 bug 修复；Pydantic 全参数约束（实测越界 422）；`on_event` 改 lifespan + 统一 logging（脱敏 + 轮转）；时序/差值统计加降采样与错误保护（API 契约不变）。

**遥感算法（7 项）**：负反射率不再裁 0（保留为诊断信息，占比如实入报告）；FVC 端元改软约束（稀疏植被不再系统性低估）；S2 BOA 偏移后统一无效判定；降采样 nodata 不再计入均值（masked+nanmean）；6S AOD 反演观测与暗端元同一 DDV 掩膜自洽迭代；云掩膜失败不再静默（写入 quality.warnings）；SWIR 双线性重采样消除块状光谱。

**InSAR（8 项）**：FFT 加速配准（与原实现偏移差 <1e-13）；标准 Goldstein 棋盘+频域 γ^β 滤波（相位 std 0.677→0.452）；三次重采样 + 有效 mask + nodata；SLC 分块读取恒定 ~16MB 内存（与全读逐位一致）；降采样后 transform 按比例写回（GeoTIFF 恢复地理参考）；去趋势系数回写 report；新增垂直形变产品（`d_vert=d_los/cos(θ)`，实测比值 1.2208=1/cos35°）；解缠残差门控 `low_confidence` 标记。

**前端（12 项）**：凭据不再回填 placeholder；Leaflet/shpjs 本地化到 `frontend/vendor/`（离线可用，删除未用 leaflet-draw）；AOI 框选单一状态机（pointerup/Esc 收尾）；bbox 改循环遍历（大矢量不再栈溢出）；坐标统一校验；默认底图改无偏移 ESRI；全选剔除 SAR 场景；结果表实现批量下载；轮询按可见性降频；历史差量渲染保留勾选/展开态；长操作统一 `requestWithProgress`（超时/计时/取消）；快视图图层状态与按钮同步。

**测试体系（5 项）**：17 个脚本化测试重构为 69 个可收集 pytest 用例；彻底移除真实网络/绝对路径/真实账号依赖；新增 `conftest.py`（tmp 路径隔离 + TestClient + 合成数据 fixture）；HTTP 测试改进程内 TestClient。

## 四、批次三（P2）— 增强打磨，15 项完成

6S 年积日语义修正、AOD 查表外钳制告警、RSEI 水体先剔除后归一化、TVDI MAD 稳健拟合 + 分箱边界修复 + 自适应降箱、分级边界闭合方向统一（栅格/lyrx/qml 一致）、数值稳健性加固；波长/频率单位联合判定、相干性偏差校正、符号约定统一 + 新增符号单元测试；XSS 全量转义（escH 扩展 + safeUrl 协议白名单）、差值色带动态刻度、时序分布带分段绘制、InSAR 主题变量化、模态/文件上传/灯箱无障碍（ARIA/Esc/焦点管理）、多场景并发加载（限 6）+ 重试；README 新增「数据合规」与「测试」章节。

## 五、集成阶段处理事项

| 事项 | 处理 |
|---|---|
| `test_preprocess.py` 2 个旧断言失败 | 旧断言"输出无负值"与新行为"保留负值"冲突 → 更新为"输出与报告 neg_pct 一致性"断言 |
| `test_security.py` 2 个 skip | 探测函数名与实际实现不匹配（`_guard_fs_path`/`_AUTH_ENABLED`）→ 修正探测条件，测试真实执行 |
| InSAR 自检副产物 22MB | 已清理，data/ 恢复空骨架 |
| 各类 `__pycache__`/`.pytest_cache`/日志 | 已清理 |

## 六、已知折中与遗留事项

1. **时序/差值/预处理仍为同步计算**：仅加内部降采样与错误保护，未改异步任务模式——因前端依赖现有返回结构，改造需前后端联动，避免破坏可用性。
2. **认证默认宽松**：保证开箱可用；生产/共享环境建议设 `RS_AUTH=1`，前端已预留 token 注入通道（localStorage）。
3. **fs 浏览采用"敏感目录拒绝列表 + 可选白名单"**：保留跨磁盘选择器功能，如需更严可设 `RS_FS_ALLOW_ROOTS`。
4. **弹窗焦点陷阱未做 Tab 循环锁定**（已做焦点归还/Esc）。
5. **InSAR 仍为快视级定位**：地形相位未扣除（report 已记录 `bperp`/入射角/去趋势系数供后续两轨差分），毫米级定量需外部 DEM 与 SNAPHU。
6. **vendor 未加 SRI**：本地文件无篡改风险，可选增强。

## 七、使用说明

```bash
cd rs-system-optimized
python -m pip install -r requirements.txt   # 已含 pytest
python -m pytest tests/ -q                  # 69 用例全量回归
python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
# 浏览器访问 http://127.0.0.1:8000；需要强制认证时：RS_AUTH=1 启动
```

---

> **下一步建议**：可将本副本替换现有部署（建议先在测试环境验证一轮真实数据下载与处理流程）；将本报告与《优化分析总结》上传项目资料库；按批次创建回归验证事项分配给对应负责人；涉及上线切换决策请与负责人确认。
