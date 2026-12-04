<#
.SYNOPSIS
    注册 Windows 任务计划：每天 12:00、16:00 自动执行本地归档备份。

.DESCRIPTION
    以管理员身份运行本脚本，会在任务计划程序中创建两个任务：
      - RS项目归档备份-1200  （每天 12:00）
      - RS项目归档备份-1600  （每天 16:00）
    两者均调用同目录的 local-backup.ps1，备份到 G:\rs_system。

    与云端自动化（每天12:00/16:00归档到资料库）配合，形成"云归档 + 本地备份"双保险。

.EXAMPLE
    以管理员身份打开 PowerShell，执行：
    powershell -ExecutionPolicy Bypass -File .\register-backup-task.ps1
#>
$ErrorActionPreference = "Stop"

$scriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$backupScript = Join-Path $scriptDir "local-backup.ps1"
$taskName1200 = "RS项目归档备份-1200"
$taskName1600 = "RS项目归档备份-1600"

if (-not (Test-Path $backupScript)) { throw "找不到备份脚本：$backupScript" }

# 检查管理员权限
$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Warning "建议以管理员身份运行，否则任务计划可能创建失败或权限不足。"
}

function Register-DailyTask {
    param([string]$Name, [string]$Time, [string]$Script)
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`""
    $trigger = New-ScheduledTaskTrigger -Daily -At $Time
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
    if (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    }
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Settings $settings `
        -Description "每天 $Time 将项目产物本地备份到 G:\rs_system" | Out-Null
    Write-Host "已注册任务: $Name （每天 $Time）"
}

Register-DailyTask -Name $taskName1200 -Time "12:00" -Script $backupScript
Register-DailyTask -Name $taskName1600 -Time "16:00" -Script $backupScript

Write-Host ""
Write-Host "完成。可用以下命令查看："
Write-Host "  Get-ScheduledTask | Where-Object TaskName -like 'RS项目归档备份-*'"
Write-Host "如需修改源目录/备份路径，请编辑 local-backup.ps1 顶部参数或在任务操作里追加 -SourceDir / -BackupRoot 参数。"
