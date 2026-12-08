<#
.SYNOPSIS
    用 PyInstaller 构建单文件 Portable 版（一个 exe，双击即用）。

.DESCRIPTION
    和 build_exe.ps1 并行，互不影响：
      - build_exe.ps1      → dist\LCSAY\LCSAY.exe（单目录，打 zip）
      - build_portable.ps1 → dist\LCSAY-<ver>-win64-Portable.exe（单文件）

    代价见 lcsay-portable.spec 的注释：冷启动多 3~5 秒、杀软更敏感。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scriptsuild_portable.ps1 -Version 1.1.7
    powershell -NoProfile -ExecutionPolicy Bypass -File scriptsuild_portable.ps1 -Version 1.1.7 -SkipDeps
#>
param(
    [string]$Version = "",
    [switch]$SkipDeps,
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $Version) {
    $initPy = Get-Content (Join-Path $root "src\lcsay\__init__.py") -Raw
    if ($initPy -match '(?m)^__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] }
}
if (-not $Version) { throw "无法确定版本号，请用 -Version 指定" }

function Resolve-Python {
    param([string]$Hint)
    if ($Hint) {
        if (Test-Path $Hint) { return $Hint }
        $cmd = Get-Command $Hint -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
        throw "找不到 Python：$Hint"
    }
    $venv = Join-Path $root ".venv\Scripts\python.exe"
    if (Test-Path $venv) { return $venv }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "找不到 Python"
}

$python = Resolve-Python -Hint $PythonExe
Write-Host "版本：$Version" -ForegroundColor Cyan
Write-Host "解释器：$python" -ForegroundColor DarkGray

if (-not $SkipDeps) {
    Write-Host "[1/3] 安装依赖" -ForegroundColor Cyan
    & $python -m pip install -q --upgrade pip
    & $python -m pip install -q -r requirements-dev.txt
    & $python -m pip install -q -e .
} else {
    Write-Host "[1/3] 跳过依赖安装（-SkipDeps）" -ForegroundColor DarkGray
}

Write-Host "[2/3] 构建单文件" -ForegroundColor Cyan
$distDir = Join-Path $root "dist-portable"
$workDir = Join-Path $root "build-portable"
& $python -m PyInstaller --noconfirm --clean `
    --distpath $distDir --workpath $workDir `
    lcsay-portable.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

$built = Join-Path $distDir "LCSAY.exe"
if (-not (Test-Path $built)) { throw "找不到 $built" }

$target = Join-Path $root "dist\LCSAY-$Version-win64-Portable.exe"
if (-not (Test-Path (Join-Path $root "dist"))) { New-Item -ItemType Directory (Join-Path $root "dist") | Out-Null }
Copy-Item $built $target -Force

$mb = (Get-Item $target).Length / 1MB
Write-Host ("[3/3] 完成：{0}  {1:N1} MB" -f $target, $mb) -ForegroundColor Green

# 冒烟：打包后的 exe 能不能起来、界面能不能开出来。窗口程序直接用 & 调用不会等它
# 退出，$LASTEXITCODE 也不是它的，必须 Start-Process -Wait -PassThru。
$saved = @{ LCSAY_HOME = $env:LCSAY_HOME; QT_QPA_PLATFORM = $env:QT_QPA_PLATFORM
            LCSAY_UPDATE_HOME = $env:LCSAY_UPDATE_HOME }
# 冒烟起的是打包版、数据目录每次全新：不关掉联网，统计会把每次打包算成一个新用户
$env:LCSAY_UPDATE_HOME = "none"
$env:LCSAY_HOME = Join-Path ([System.IO.Path]::GetTempPath()) ("lcsay-smoke-" + [guid]::NewGuid())
$env:QT_QPA_PLATFORM = "offscreen"
try {
    foreach ($flag in "--version", "--smoke-ui") {
        $run = Start-Process -FilePath $target -ArgumentList $flag -Wait -PassThru
        if ($run.ExitCode -ne 0) { throw "打包后的 exe 冒烟失败（$flag，退出码 $($run.ExitCode)）" }
    }
} finally {
    Remove-Item -Recurse -Force $env:LCSAY_HOME -ErrorAction SilentlyContinue
    $env:LCSAY_HOME = $saved.LCSAY_HOME
    $env:QT_QPA_PLATFORM = $saved.QT_QPA_PLATFORM
    $env:LCSAY_UPDATE_HOME = $saved.LCSAY_UPDATE_HOME
}
Write-Host "冒烟测试通过" -ForegroundColor Green
