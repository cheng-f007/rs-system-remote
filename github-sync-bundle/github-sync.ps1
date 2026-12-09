<#
.SYNOPSIS
    GitHub 产物同步脚本（Windows）—— 纯 REST API，无需安装 git。

.DESCRIPTION
    直接调用 GitHub REST API（Git Data API）把本机交付产物同步到 GitHub 仓库。
    - 不依赖 git 命令、不 clone 仓库（解决本机未安装 git 的问题）。
    - 认证：环境变量 $env:GH_PAT（Classic Token 需 repo 权限；Fine-grained Token 需 Contents: read/write）。
    - 源目录：默认 G:\rs_system（项目地址，含全部交付产物）。
    - 同步范围：脱敏源码 zip、全量归档包、项目文档(*.md)、配置(*.yaml, pw-config.json)、
                本机脚本(*.ps1)、.gitignore、测试验证(yuandatan_test)。
    - 安全红线：严禁同步 rs-system-optimized.zip（含凭据/密钥/真实影像，仓库已公开）。
    - 单次原子提交；内容无变化时跳过，避免空提交。

.PARAMETER WorkspaceDir
    本机项目根目录（含交付产物）。默认 G:\rs_system。

.PARAMETER Owner
    GitHub 仓库所有者。默认 cheng-f007。

.PARAMETER Repo
    GitHub 仓库名。默认 rs-system-remote。

.PARAMETER Branch
    推送分支。默认 main。

.EXAMPLE
    $env:GH_PAT = "ghp_xxxxxxxxxxxxxxxx"
    powershell -ExecutionPolicy Bypass -File .\github-sync.ps1
#>
param(
    [string]$WorkspaceDir = "G:\rs_system",
    [string]$Owner        = "cheng-f007",
    [string]$Repo         = "rs-system-remote",
    [string]$Branch       = "main"
)

$ErrorActionPreference = "Stop"

# --- 强制 TLS 1.2（PowerShell 5.1 默认可能是 TLS 1.0，GitHub 已拒绝） ---
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {
    [Net.ServicePointManager]::SecurityProtocol = [Enum]::ToObject([Net.SecurityProtocolType], 3072)
}

$ApiBase = "https://api.github.com"
$LogFile = Join-Path $WorkspaceDir "github-sync.log"

function Write-Log {
    param([string]$Msg)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Msg
    Write-Host $line
    try {
        Add-Content -Path $LogFile -Value $line -Encoding UTF8
    } catch { }
}

# --- 通用 API 调用 ---
function Invoke-GhApi {
    param(
        [string]$Method,
        [string]$Endpoint,
        $Body = $null
    )
    $headers = @{
        "Authorization" = "Bearer $script:Token"
        "User-Agent"    = "rs-system-github-sync"
        "Accept"        = "application/vnd.github+json"
        "X-GitHub-Api-Version" = "2022-11-28"
    }
    $params = @{
        Method     = $Method
        Uri        = "$script:ApiBase$Endpoint"
        Headers    = $headers
        TimeoutSec = 300
    }
    if ($null -ne $Body) {
        $params.Body = ($Body | ConvertTo-Json -Depth 30 -Compress)
        $params.ContentType = "application/json; charset=utf-8"
    }
    return Invoke-RestMethod @params
}

# --- 1. 校验 Token ---
$Token = $env:GH_PAT
if ([string]::IsNullOrWhiteSpace($Token)) {
    Write-Log "ERROR: 未设置环境变量 GH_PAT。请先执行：[Environment]::SetEnvironmentVariable('GH_PAT','你的Token','User')，然后新开 PowerShell。"
    exit 1
}

# --- 2. 校验源目录 ---
if (-not (Test-Path -LiteralPath $WorkspaceDir)) {
    Write-Log "ERROR: 源目录不存在：$WorkspaceDir"
    exit 1
}

# --- 3. 收集待推文件（白名单 + 递归测试目录） ---
# 产物可能直接放在项目根目录，也可能仍在解压出的 github-sync-bundle 子目录；两处都找。
$searchDirs = @($WorkspaceDir)
$bundleDir = Join-Path $WorkspaceDir "github-sync-bundle"
if (Test-Path -LiteralPath $bundleDir) { $searchDirs += $bundleDir }

$candidates = New-Object System.Collections.Generic.List[object]
$seenRel = @{}

function Add-Candidate {
    param([string]$FullPath, [string]$RelPath)
    if ($script:seenRel.ContainsKey($RelPath)) { return }
    if (-not (Test-Path -LiteralPath $FullPath -PathType Leaf)) { return }
    $script:seenRel[$RelPath] = $true
    $script:candidates.Add([pscustomobject]@{ Full = $FullPath; Rel = $RelPath })
}

foreach ($dir in $searchDirs) {
    # 3a. 顶层白名单
    $patterns = @(
        "rs-system-source-clean.zip",
        "rs-system-全量产物归档-*.zip",
        "*.md",
        "*.yaml",
        "pw-config.json",
        "*.ps1",
        ".gitignore"
    )
    foreach ($pattern in $patterns) {
        Get-ChildItem -LiteralPath $dir -Filter $pattern -File -ErrorAction SilentlyContinue | ForEach-Object {
            $name = $_.Name
            # 双重保险：含密源码包绝不入库（仓库已公开）
            if ($name -eq "rs-system-optimized.zip") {
                Write-Log "WARN: 跳过含密源码包 rs-system-optimized.zip（内含凭据/密钥/真实影像，禁止入库公开仓库）。"
                return
            }
            # 跳过本脚本自身生成的日志
            if ($name -eq "github-sync.log") { return }
            Add-Candidate -FullPath $_.FullName -RelPath $name
        }
    }
    # 3b. 仓库专用 README（REPO_README.md 上传后命名为 README.md）
    $repoReadme = Join-Path $dir "REPO_README.md"
    if (Test-Path -LiteralPath $repoReadme) {
        Add-Candidate -FullPath $repoReadme -RelPath "README.md"
    }
    # 3c. 递归测试验证目录
    $testDir = Join-Path $dir "yuandatan_test"
    if (Test-Path -LiteralPath $testDir) {
        Get-ChildItem -LiteralPath $testDir -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
            $rel = "yuandatan_test/" + ($_.FullName.Substring($testDir.Length).TrimStart('\', '/') -replace '\\','/')
            Add-Candidate -FullPath $_.FullName -RelPath $rel
        }
    }
}

if ($candidates.Count -eq 0) {
    Write-Log "ERROR: 未找到任何待推产物。请确认产物已解压到 $WorkspaceDir 或其 github-sync-bundle 子目录。"
    exit 1
}
Write-Log ("收集到 {0} 个待推文件。" -f $candidates.Count)

# --- 4. 读取当前分支 HEAD 与 tree（仓库为空时容错） ---
$headSha = $null
$baseTreeSha = $null
$remoteSha = @{}
try {
    $ref = Invoke-GhApi -Method Get -Endpoint "/repos/$Owner/$Repo/git/ref/heads/$Branch"
    $headSha = $ref.object.sha
    $commit = Invoke-GhApi -Method Get -Endpoint "/repos/$Owner/$Repo/git/commits/$headSha"
    $baseTreeSha = $commit.tree.sha
    $curTree = Invoke-GhApi -Method Get -Endpoint "/repos/$Owner/$Repo/git/trees/$baseTreeSha`?recursive=1"
    foreach ($item in $curTree.tree) {
        if ($item.type -eq "blob") { $remoteSha[$item.path] = $item.sha }
    }
    Write-Log "已读取远端 $Branch 分支（$($candidates.Count) 个本地文件待比对）。"
} catch {
    # 区分「权限/Token 问题」与「空仓库」，避免误导排查方向
    $statusCode = $null
    try {
        $statusCode = [int]$_.Exception.Response.StatusCode
    } catch { }
    if ($statusCode -eq 401 -or $statusCode -eq 403) {
        Write-Log "ERROR: Token 鉴权失败（HTTP $statusCode）。请确认 GH_PAT 有效且具备 repo（Classic）或 Contents: read/write（Fine-grained）权限。"
        exit 1
    }
    if ($statusCode -eq 404) {
        Write-Log "远端分支为空（HTTP 404），将创建初始提交。"
        $headSha = $null
        $baseTreeSha = $null
        $remoteSha = @{}
    } else {
        Write-Log "ERROR: 读取远端分支失败（HTTP $statusCode）：$($_.Exception.Message)"
        exit 1
    }
}

# --- 5. 逐个创建 blob（base64 上传二进制） ---
$treeItems = New-Object System.Collections.Generic.List[object]
foreach ($f in $candidates) {
    try {
        $bytes = [IO.File]::ReadAllBytes($f.Full)
        $b64 = [Convert]::ToBase64String($bytes)
        $blob = Invoke-GhApi -Method Post -Endpoint "/repos/$Owner/$Repo/git/blobs" -Body @{
            content  = $b64
            encoding = "base64"
        }
        $treeItems.Add([ordered]@{
            path = $f.Rel
            mode = "100644"
            type = "blob"
            sha  = $blob.sha
        })
        Write-Log ("UPLOAD {0} ({1:N0} KB)" -f $f.Rel, ($bytes.Length / 1KB))
    } catch {
        Write-Log ("ERROR: 上传失败 {0} : {1}" -f $f.Rel, $_.Exception.Message)
        exit 1
    }
}

# --- 6. 无变化判断：本地所有 blob sha 与远端一致则跳过 ---
$changed = $false
if ($null -eq $baseTreeSha) {
    $changed = $true
} else {
    foreach ($it in $treeItems) {
        if (-not $remoteSha.ContainsKey($it.path) -or $remoteSha[$it.path] -ne $it.sha) {
            $changed = $true
            break
        }
    }
}
if (-not $changed) {
    Write-Log "产物无变化，跳过提交。"
    exit 0
}

# --- 7. 创建 tree / commit / 更新 ref（单次原子提交） ---
try {
    $treeBody = @{ tree = @($treeItems) }
    if ($null -ne $baseTreeSha) { $treeBody.base_tree = $baseTreeSha }
    $newTree = Invoke-GhApi -Method Post -Endpoint "/repos/$Owner/$Repo/git/trees" -Body $treeBody

    $commitBody = @{
        message = "自动同步产物 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
        tree    = $newTree.sha
    }
    if ($null -ne $headSha) { $commitBody.parents = @($headSha) }
    $newCommit = Invoke-GhApi -Method Post -Endpoint "/repos/$Owner/$Repo/git/commits" -Body $commitBody

    if ($null -ne $headSha) {
        Invoke-GhApi -Method Patch -Endpoint "/repos/$Owner/$Repo/git/refs/heads/$Branch" -Body @{
            sha   = $newCommit.sha
            force = $false
        } | Out-Null
    } else {
        Invoke-GhApi -Method Post -Endpoint "/repos/$Owner/$Repo/git/refs" -Body @{
            ref = "refs/heads/$Branch"
            sha = $newCommit.sha
        } | Out-Null
    }
} catch {
    Write-Log ("ERROR: 提交失败：{0}" -f $_.Exception.Message)
    exit 1
}

Write-Log "同步完成：已推送 $($candidates.Count) 个文件到 https://github.com/$Owner/$Repo ($Branch)。"
