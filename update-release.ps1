# 更新插件并同步到 GitHub
#
# 用法：
#   .\update-release.ps1                    # 检查 + 提交 + 推送
#   .\update-release.ps1 -Message "fix: xx" # 指定提交信息
#   .\update-release.ps1 -DryRun            # 只看要提交什么，不真跑
#
# 说明：
#   你机器上 git 装在 E:\Git（非默认路径），有些终端里 PATH 里没有 git，
#   所以这个脚本会自己找 git，不依赖 PATH。

param(
    [string]$Message = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

# ---------- 1. 找到 git ----------
function Find-Git {
    $cmd = Get-Command git -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @(
            "E:\Git\cmd\git.exe",
            "C:\Program Files\Git\cmd\git.exe",
            "C:\Program Files (x86)\Git\cmd\git.exe",
            "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe")) {
        if (Test-Path $p) { return $p }
    }
    throw "找不到 git。请确认已安装 Git，或把安装路径加到脚本的候选列表里。"
}

$Git = Find-Git
Write-Host "使用 git: $Git" -ForegroundColor DarkGray
Write-Host "版本: $(& $Git --version)" -ForegroundColor DarkGray

# ---------- 2. 定位仓库根 ----------
$RepoRoot = $PSScriptRoot
if (-not (Test-Path (Join-Path $RepoRoot ".git"))) {
    throw "当前目录不是 git 仓库：$RepoRoot"
}
Set-Location $RepoRoot
Write-Host "仓库: $RepoRoot" -ForegroundColor DarkGray

# ---------- 3. 提交前安全检查 ----------
Write-Host "`n[1/5] 提交前安全检查" -ForegroundColor Cyan
$checker = Join-Path $RepoRoot "tests\check_before_commit.py"
if (Test-Path $checker) {
    $py = Get-Command python -ErrorAction SilentlyContinue
    if ($py) {
        & $py.Source $checker
        if ($LASTEXITCODE -ne 0) {
            throw "安全检查未通过，已中止。请先处理上面的问题。"
        }
    }
    else {
        Write-Host "  跳过（没找到 python）" -ForegroundColor Yellow
    }
}
else {
    Write-Host "  跳过（没有 $checker）" -ForegroundColor Yellow
}

# ---------- 4. 清理运行期产物 ----------
Write-Host "`n[2/5] 清理运行期产物" -ForegroundColor Cyan
# 只针对仓库内这几个已知目录，逐个用 .NET API 删，避免误伤
$junk = @("data", ".ruff_cache", ".pytest_cache", ".test_sandbox", "__pycache__")
$removed = 0
foreach ($name in $junk) {
    $targets = Get-ChildItem -LiteralPath $RepoRoot -Recurse -Directory -Filter $name -Force -ErrorAction SilentlyContinue
    foreach ($t in $targets) {
        if (-not $t.FullName.StartsWith($RepoRoot, [StringComparison]::OrdinalIgnoreCase)) {
            continue
        }
        try {
            [System.IO.Directory]::Delete($t.FullName, $true)
            Write-Host "  已删 $($t.FullName.Replace($RepoRoot, '.'))" -ForegroundColor DarkGray
            $removed++
        }
        catch {
            Write-Host "  跳过（占用中）: $($t.FullName.Replace($RepoRoot, '.'))" -ForegroundColor Yellow
        }
    }
}
Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -Filter "*.pyc" -Force -ErrorAction SilentlyContinue |
    ForEach-Object { try { [System.IO.File]::Delete($_.FullName) } catch { } }
if ($removed -eq 0) {
    Write-Host "  没有需要清理的" -ForegroundColor DarkGray
}

# ---------- 5. 看改动 ----------
Write-Host "`n[3/5] 当前改动" -ForegroundColor Cyan
$status = & $Git status --short
if (-not $status) {
    Write-Host "  没有任何改动，无需提交。" -ForegroundColor Green
    return
}
$status | ForEach-Object { Write-Host "  $_" }

# 提交前再核一遍：不该出现的文件
$bad = $status | Where-Object {
    $_ -match "data/|__pycache__|\.pyc$|\.ruff_cache|random_tasks\.json|\.zip$|\.env$|id_rsa"
}
if ($bad) {
    Write-Host "`n检测到不该提交的文件：" -ForegroundColor Red
    $bad | ForEach-Object { Write-Host "  $_" -ForegroundColor Red }
    throw "已中止。请把这些加到 .gitignore，或用 git rm --cached 取消追踪。"
}

if ($DryRun) {
    Write-Host "`n-DryRun：到此为止，没有执行提交。" -ForegroundColor Yellow
    return
}

# ---------- 6. 提交 ----------
Write-Host "`n[4/5] 提交" -ForegroundColor Cyan
& $Git add -A
if (-not $Message) {
    $Message = "chore: 更新插件"
}
& $Git commit -m $Message
if ($LASTEXITCODE -ne 0) {
    throw "提交失败。"
}

# ---------- 7. 推送 ----------
Write-Host "`n[5/5] 推送到 GitHub" -ForegroundColor Cyan
& $Git push
if ($LASTEXITCODE -ne 0) {
    throw "推送失败。如果是认证问题，请先在 Git 凭据管理器里登录 GitHub。"
}

& $Git log --oneline -1
Write-Host "`n完成。" -ForegroundColor Green
Write-Host "如果这次是功能更新，别忘了同步版本号并打 tag：" -ForegroundColor Yellow
Write-Host "  metadata.yaml 的 version、main.py 的 PLUGIN_VERSION、CHANGELOG.md" -ForegroundColor DarkGray
Write-Host "  .\update-release.ps1 -Message `"feat: 说明 (v1.1.1)`"" -ForegroundColor DarkGray
Write-Host "  & $Git tag v1.1.1; & $Git push --tags" -ForegroundColor DarkGray
