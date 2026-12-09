<#
.SYNOPSIS
    注册 GitHub 产物同步的 Windows 任务计划（每天 12:00 / 16:00）。

.DESCRIPTION
    以管理员身份运行本脚本，注册两个任务计划：
      - RS项目GitHub同步-1200  （每天 12:00）
      - RS项目GitHub同步-1600  （每天 16:00）
    任务触发 github-sync.ps1，将本机工作区产物增量同步到 GitHub 仓库（当前为公开）。

    前置条件：
      1. 已设置用户级环境变量 GH_PAT（GitHub Personal Access Token，需 repo 权限）：
         [Environment]::SetEnvironmentVariable("GH_PAT", "ghp_xxx", "User")
      2. 已确认 github-sync.ps1 中 $WorkspaceDir 与本机项目路径一致（默认 G:\rs_system）。
         新版脚本走 REST API，无需 git、无需 clone，也无需 $RepoDir / $RepoUrl。
      3. 本脚本需以管理员身份运行（注册任务计划需要提权）。

.EXAMPLE
    以管理员打开 PowerShell，执行：
    powershell -ExecutionPolicy Bypass -File .\register-github-sync-task.ps1
#>
param(
    [string]$ScriptDir = $PSScriptRoot
)

$ErrorActionPreference = "Stop"

# 检查管理员权限
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "ERROR: 请以管理员身份运行本脚本（注册任务计划需要提权）。" -ForegroundColor Red
    exit 1
}

# 检查 GH_PAT 是否已设置为用户级环境变量
if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable("GH_PAT", "User"))) {
    Write-Host "WARN: 未检测到用户级环境变量 GH_PAT。任务运行时将无法认证。" -ForegroundColor Yellow
    Write-Host "      请先执行：[Environment]::SetEnvironmentVariable('GH_PAT','你的Token','User')" -ForegroundColor Yellow
}

$syncScript = Join-Path $ScriptDir "github-sync.ps1"
if (-not (Test-Path $syncScript)) {
    Write-Host "ERROR: 未找到 github-sync.ps1，路径：$syncScript" -ForegroundColor Red
    exit 1
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$syncScript`""

foreach ($time in @("12:00", "16:00")) {
    $taskName = "RS项目GitHub同步-" + ($time -replace ":", "")
    $trigger = New-ScheduledTaskTrigger -Daily -At $time
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    }
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
        -Settings $settings -Description "每天 $time 将工作区产物同步到 GitHub 仓库" | Out-Null
    Write-Host "已注册任务计划：$taskName（每天 $time）" -ForegroundColor Green
}

Write-Host "完成。可在 taskschd.msc 中查看。" -ForegroundColor Green
