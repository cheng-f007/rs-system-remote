# GitHub 同步 · 本机操作指引

> 项目地址：`G:\rs_system`
> 仓库：`https://github.com/cheng-f007/rs-system-remote`（已公开）
> 生成时间：2026-12-04
> 同步方式：**纯 REST API**（不依赖 git、不 clone 仓库）

---

## 本次修复：不再需要 git

上一版脚本每一步都调用 `git` 命令，你本机未安装 Git（或不在 PATH），
所以在clone 第一步就报 **`无法将 "git" 项识别为 cmdlet`**。

本版脚本已改为**直接调用 GitHub REST API** 上传文件：

| 对比项 | 旧版（git CLI） | 新版（REST API） |
|---|---|---|
| 是否依赖 git | ❌ 必须安装 git | ✅ 完全不需要 |
| 是否 clone 仓库 | ❌ 首次要 clone | ✅ 不 clone |
| 认证方式 | git + Token | `GH_PAT` 直接调 API |
| 推送粒度 | add/commit/push | 单次原子提交（tree/commit/ref） |
| 无变化检测 | git status | 比对 blob SHA，无变化跳过 |

---

## 操作步骤（只需 3 步）

### 1. 解压产物到 `G:\rs_system`

解压 `github-sync-bundle.zip`，把里面的**文件**放到 `G:\rs_system` 根目录：

```
G:\rs_system\
├─ github-sync.ps1              ← 新版（无需 git）
├─ register-github-sync-task.ps1
├─ local-backup.ps1
├─ register-backup-task.ps1
├─ .gitignore
├─ pw-config.json
├─ *.yaml  *.md
├─ rs-system-source-clean.zip
├─ rs-system-全量产物归档-*.zip
└─ yuandatan_test\
```

> 脚本会在 `G:\rs_system` 及其 `github-sync-bundle\` 子目录查找产物，
> 只取白名单顶层文件 + `yuandatan_test\` 目录，不影响你的项目文件。

### 2. 确认 GH_PAT 已设置（你之前已设，无需重设）

你之前已把 `GH_PAT` 设为**用户级变量**，本脚本继续使用它。新开 PowerShell 验证：

```powershell
echo $env:GH_PAT
```

> 若为空，重新设置（Classic Token 勾选 `repo`；Fine-grained Token 需 `Contents: read/write`）：
> ```powershell
> [Environment]::SetEnvironmentVariable("GH_PAT", "你的Token", "User")
> ```
> 然后**重新打开** PowerShell 再验证。

### 3. 运行同步

```powershell
powershell -ExecutionPolicy Bypass -File G:\rs_system\github-sync.ps1
```

脚本会逐个上传产物 → 单次提交 → 更新 `main` 分支。日志写入 `G:\rs_system\github-sync.log`。

> 也可传参指定其他路径/仓库（一般不需要）：
> ```powershell
> powershell -ExecutionPolicy Bypass -File .\github-sync.ps1 -WorkspaceDir "G:\rs_system" -Owner "cheng-f007" -Repo "rs-system-remote" -Branch "main"
> ```

---

## 验证推送结果

浏览器打开 `https://github.com/cheng-f007/rs-system-remote`，确认出现：

- `README.md`（仓库说明与安全红线）
- `rs-system-source-clean.zip`、`rs-system-全量产物归档-*.zip`
- `rs-system-*.md`、`*.yaml`、`pw-config.json`、`*.ps1`、`.gitignore`
- `yuandatan_test\`

并确认**没有** `rs-system-optimized.zip`、`credentials.json` 等含密文件。

---

## 核心：配置每天 12:00 / 16:00 自动推送（配一次，以后自动跑）

> 这是本方案的重点。定时任务由 **Windows 任务计划**触发，不依赖 WorkBuddy 云端连接器（云端够不到本机产物和 Token）。

### A. 前提（一次性确认）

1. `github-sync.ps1` 已是**新版 REST API**（无需 git）——本包内即是。
2. `GH_PAT` 已设为**用户级**环境变量（定时任务以你的身份运行时能读到）：
   ```powershell
   [Environment]::GetEnvironmentVariable("GH_PAT", "User")
   ```
   有输出即 OK；为空则重设（见第 2 步）并**新开 PowerShell**。

### B. 先手动跑通一次（关键，别跳过）

```powershell
powershell -ExecutionPolicy Bypass -File G:\rs_system\github-sync.ps1
```

看到 `同步完成：已推送 ...` 且仓库出现产物，说明链路通了。**这一步不成功，注册定时任务也没用。**

### C. 注册定时任务（管理员 PowerShell）

以**管理员身份**打开 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File G:\rs_system\register-github-sync-task.ps1
```

会注册两个任务：`RS项目GitHub同步-1200`、`RS项目GitHub同步-1600`。

### D. 验证任务已生效

```powershell
Get-ScheduledTask | Where-Object TaskName -like 'RS项目GitHub同步-*' | Select-Object TaskName, State
Get-ScheduledTaskInfo -TaskName 'RS项目GitHub同步-1200' | Select-Object NextRunTime, LastRunTime
```

`State` 为 `Ready`、`NextRunTime` 有值即注册成功。

### E.（可选）立即手动触发一次任务测试

```powershell
Start-ScheduledTask -TaskName 'RS项目GitHub同步-1200'
```

触发后查看推送日志末尾（每次运行自动追加）：

```powershell
Get-Content G:\rs_system\github-sync.log -Tail 20
```

> 脚本内置"无变化自动跳过"：产物没变时日志会显示"产物无变化，跳过提交"，这是正常的，不会产生空提交。

---

## 安全处置（已完成）

| 项 | 处置 |
|---|---|
| 含密源码包 `rs-system-optimized.zip` | ❌ 严禁入库（含 `credentials.json`/`.cred_key`/`tasks.sqlite3`/真实影像） |
| 脱敏源码包 `rs-system-source-clean.zip` | ✅ 已生成，剔除全部 `data/` 与缓存 |
| `github-sync.ps1` | ✅ 改为 REST API；白名单仅脱敏包；双重保险拒绝含密包 |
| `.gitignore` | ✅ 排除 `rs-system-optimized.zip` 与 `rs-system-remote/` |
| 同步包整体 | ✅ 复查无凭据/密钥/数据库/TIF |

---

## 常见问题

- **报 `无法将 "git" 项识别为 cmdlet`**：这是旧版脚本的症状。请用本包内的**新版** `github-sync.ps1`（不调用 git）。
- **报 `Token 鉴权失败（HTTP 401/403）`**：GH_PAT 无效或权限不足。确认 Token 未过期、勾选 `repo`（或 Fine-grained 的 `Contents: read/write`），且已重新打开 PowerShell。
- **报 `读取远端分支失败`**：检查网络能否访问 `api.github.com`，仓库名是否为 `rs-system-remote`。
- **报 `MissingEndCurlyBrace`（缺少右大括号）**：脚本编码问题。Windows PowerShell 5.1 会按 GBK 解码无 BOM 的 UTF-8 中文脚本，导致引号/花括号错配。本包脚本已加 **UTF-8 BOM**。若用记事本编辑后另存，**务必选「UTF-8（带 BOM）」**，推荐用 VS Code。
- **仓库里出现含密文件**：立即删除并吊销相关 Token；检查 `github-sync.ps1` 白名单是否被改回含密包。
- **想让仓库轻量**：编辑 `github-sync.ps1` 的 `$patterns` 数组，删除 `"rs-system-全量产物归档-*.zip"` 那一行即可跳过全量包。

---

## 同步后建议

- 将本指引与 `github-sync-bundle.zip` 上传到项目资料库，形成统一上下文。
- 在项目中创建「GitHub 基线推送」事项，附上本指引，指派给负责本机环境的同学并邀请相关角色关注；完成后回传推送结果截图作为验收凭证。
