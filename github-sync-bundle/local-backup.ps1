<#
.SYNOPSIS
    项目本地归档备份脚本（Windows）—— 每天将工作区交付产物打包备份到 G:\rs_system。

.DESCRIPTION
    与云端自动化（资料库云归档）配套，构成本地备份一侧。
    - 源目录：默认 $env:USERPROFILE\rs-system-optimized（请按本机实际项目副本路径修改 $SourceDir）。
    - 目标目录：G:\rs_system\项目归档-YYYYMMDD，按日期分目录，保留最近 $KeepDays 天。
    - 打包内容：源码 zip、项目文档(*.md)、参数配置(*.yaml, pw-config.json)、测试验证(yuandatan_test)。
    - 排除：.codebuddy、.playwright-cli、rs-system-optimized 源码目录本体(含真实大数据)、临时文件。
    - 生成归档清单(含 MD5)与运行日志。

.PARAMETER SourceDir
    本机项目工作区根目录（含 rs-system-optimized.zip 等产物）。默认 $env:USERPROFILE\rs-system-optimized。

.PARAMETER BackupRoot
    本地备份根目录，默认 G:\rs_system。

.PARAMETER KeepDays
    保留最近多少天的归档目录，默认 30。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\local-backup.ps1
    powershell -ExecutionPolicy Bypass -File .\local-backup.ps1 -SourceDir "D:\work\workspace" -BackupRoot "G:\rs_system"
#>
param(
    [string]$SourceDir  = "$env:USERPROFILE\rs-system-optimized",
    [string]$BackupRoot = "G:\rs_system",
    [int]$KeepDays      = 30
)

$ErrorActionPreference = "Stop"
$stamp  = Get-Date -Format "yyyyMMdd_HHmmss"
$dayDir = Get-Date -Format "yyyyMMdd"
$zipName = "rs-system-全量产物归档-$stamp.zip"
$targetDir = Join-Path $BackupRoot "项目归档-$dayDir"
$zipPath   = Join-Path $targetDir $zipName
$logPath   = Join-Path $BackupRoot "backup.log"

function Write-Log {
    param([string]$Msg)
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Msg"
    Write-Host $line
    Add-Content -Path $logPath -Value $line -Encoding UTF8
}

try {
    if (-not (Test-Path $SourceDir)) { throw "源目录不存在：$SourceDir（请用 -SourceDir 指定本机实际路径）" }
    if (-not (Test-Path $BackupRoot)) { New-Item -ItemType Directory -Path $BackupRoot -Force | Out-Null }
    if (-not (Test-Path $targetDir))  { New-Item -ItemType Directory -Path $targetDir -Force | Out-Null }

    Write-Log "=== 本地归档开始 ==="
    Write-Log "源目录: $SourceDir"
    Write-Log "目标: $zipPath"

    # 收集产物到临时暂存目录
    $tmp = Join-Path $env:TEMP "rs_archive_$stamp"
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    $folders = @("01_源码包","02_项目文档","03_参数配置","04_测试验证")
    foreach ($f in $folders) { New-Item -ItemType Directory -Path (Join-Path $tmp $f) -Force | Out-Null }

    # 01 源码包
    $srcZip = Join-Path $SourceDir "rs-system-optimized.zip"
    if (Test-Path $srcZip) { Copy-Item $srcZip (Join-Path $tmp "01_源码包\") -Force }

    # 02 项目文档
    Get-ChildItem -Path $SourceDir -Filter "*.md" -File | ForEach-Object {
        Copy-Item $_.FullName (Join-Path $tmp "02_项目文档\") -Force
    }

    # 03 参数配置
    Get-ChildItem -Path $SourceDir -Filter "*.yaml" -File | ForEach-Object {
        Copy-Item $_.FullName (Join-Path $tmp "03_参数配置\") -Force
    }
    $pw = Join-Path $SourceDir "pw-config.json"
    if (Test-Path $pw) { Copy-Item $pw (Join-Path $tmp "03_参数配置\") -Force }

    # 04 测试验证
    $testSrc = Join-Path $SourceDir "yuandatan_test"
    if (Test-Path $testSrc) {
        $testDst = Join-Path $tmp "04_测试验证\yuandatan_test"
        New-Item -ItemType Directory -Path $testDst -Force | Out-Null
        Copy-Item (Join-Path $testSrc "*") $testDst -Recurse -Force
    }

    # 归档清单（含 MD5）
    $manifest = @()
    $manifest += "# 全量产物归档清单（本地备份）"
    $manifest += ""
    $manifest += "- 归档时间: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    $manifest += "- 源目录: $SourceDir"
    $manifest += "- 包名: $zipName"
    $manifest += ""
    Get-ChildItem -Path $tmp -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($tmp.Length + 1)
        $hash = (Get-FileHash $_.FullName -Algorithm MD5).Hash.ToLower()
        $manifest += "| $rel | $($_.Length) | $hash |"
    }
    $manifest | Set-Content -Path (Join-Path $tmp "00_归档清单.md") -Encoding UTF8

    # 打包
    Compress-Archive -Path (Join-Path $tmp "*") -DestinationPath $zipPath -CompressionLevel Optimal -Force
    $size = (Get-Item $zipPath).Length
    Write-Log "打包完成: $zipName ($([math]::Round($size/1MB,2)) MB)"

    # 清理暂存
    Remove-Item $tmp -Recurse -Force

    # 保留最近 KeepDays 天
    $cutoff = (Get-Date).AddDays(-$KeepDays)
    Get-ChildItem -Path $BackupRoot -Directory -Filter "项目归档-*" | ForEach-Object {
        $d = $_.Name.Substring(5)  # 去掉 "项目归档-"
        $dt = $null
        if ([datetime]::TryParseExact($d, "yyyyMMdd", $null, [System.Globalization.DateTimeStyles]::None, [ref]$dt)) {
            if ($dt -lt $cutoff) { Remove-Item $_.FullName -Recurse -Force; Write-Log "清理过期归档: $($_.Name)" }
        }
    }

    Write-Log "=== 本地归档完成 ==="
}
catch {
    Write-Log "!!! 归档失败: $($_.Exception.Message)"
    exit 1
}
