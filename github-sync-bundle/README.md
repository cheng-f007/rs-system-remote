# RS-System 交付产物仓库

本仓库用于同步「遥感检索 · 指数处理 · 专题应用」本地单机 Web 系统的**交付产物**，与资料库云归档、`G:\rs_system` 本地备份共同构成三处留档。

> 仓库当前为**公开**状态。已建立敏感数据红线，**不含任何账号、密码、Token、密钥与真实影像**。

## 目录内容

| 文件 | 说明 |
|---|---|
| `rs-system-source-clean.zip` | **脱敏源码包**：完整前后端/测试/工具源码，已剔除 `data/`（凭据、密钥、数据库、真实影像）与缓存 |
| `rs-system-全量产物归档-*.zip` | 全量产物归档包（已核验无敏感项） |
| `rs-system-*.md` | 项目文档：优化交付、算法研讨、增强评估、真实数据测试、系统分析等 |
| `*.yaml` / `pw-config.json` | 浏览器验证快照与 Playwright 配置 |
| `*.ps1` | 本机脚本：云/本地归档、GitHub 同步、任务计划注册 |
| `.gitignore` | 同步忽略规则与安全红线 |

## 安全红线（重要）

以下文件**严禁入库本公开仓库**：

- `data/credentials.json`、`data/.cred_key`、`data/.local_token` —— 加密凭据与密钥
- `data/tasks.sqlite3`、`*.jsonl` —— 运行数据与审计日志
- `data/downloads/`、`data/uploads/`、`data/results/` —— 真实影像与处理结果
- 含密源码包 `rs-system-optimized.zip`（已由 `.gitignore` 排除）

如需源码，请使用脱敏包 `rs-system-source-clean.zip`；本机同步脚本已内置该红线校验。

## 同步机制

- **云端**：每天 12:00 / 16:00 自动归档到项目资料库（WorkBuddy automation）。
- **本地**：`local-backup.ps1` + 任务计划，每天 12:00 / 16:00 备份到 `G:\rs_system`。
- **GitHub**：`github-sync.ps1` + 任务计划，增量同步交付产物到本仓库（需本机设置 `GH_PAT`）。

## 系统简介

本地单机 Web 系统：检索/下载哨兵-2 与 Landsat 8/9 影像，处理 NDVI/FVC/SAVI/EVI/NDWI/BSI/LST/TVDI/RSEI 指数，并提供 InSAR 形变、矿山专题、生态监测（含 LightGBM 机器学习分类）、时序分析、自动任务与历史重跑。启动与参数详见源码包内 `README.md`。
