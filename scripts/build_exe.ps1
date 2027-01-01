<#
.SYNOPSIS
    用 PyInstaller 构建 LCSAY.exe（单目录，不含模型）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scriptsuild_exe.ps1
    powershell -ExecutionPolicy Bypass -File scriptsuild_exe.ps1 -Clean
    # CI：依赖已装在当前解释器里，不另建 venv
    powershell -ExecutionPolicy Bypass -File scriptsuild_exe.ps1 -SkipDeps
#>
param(
    [switch]$Clean,
    [switch]$SkipDeps,
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Resolve-Python {
    param([string]$Hint, [ref]$Created)
    if ($Hint) {
        if (Test-Path $Hint) { return $Hint }
        $cmd = Get-Command $Hint -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
        throw "找不到 Python：$Hint"
    }
    $venv = Join-Path $root ".venv\Scripts\python.exe"
    if (Test-Path $venv) { return $venv }
    if ($SkipDeps) {
        # CI 场景：setup-python 已经把依赖装进当前解释器，不能再建一个空 venv
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) {
            Write-Host "[1/4] 使用当前解释器：$($cmd.Source)" -ForegroundColor Cyan
            return $cmd.Source
        }
    }
    Write-Host "[1/4] 创建 venv .venv" -ForegroundColor Cyan
    python -m venv .venv
    if (-not (Test-Path $venv)) { throw "创建 venv 失败" }
    $Created.Value = $true
    return $venv
}

$created = $false
$python = Resolve-Python -Hint $PythonExe -Created ([ref]$created)

# 新建的 venv 一定是空的，这时 -SkipDeps 不能生效
if ((-not $SkipDeps) -or $created) {
    Write-Host "[2/4] 安装依赖" -ForegroundColor Cyan
    & $python -m pip install -q --upgrade pip
    & $python -m pip install -q -r requirements-dev.txt
    & $python -m pip install -q -e .
} else {
    Write-Host "[2/4] 跳过依赖安装（-SkipDeps）" -ForegroundColor DarkGray
}

Write-Host "[3/4] 生成图标" -ForegroundColor Cyan
& $python scripts\make_icon.py

if ($Clean) {
    Write-Host "[4/4] 清理旧产物并构建" -ForegroundColor Cyan
    Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
} else {
    Write-Host "[4/4] 构建" -ForegroundColor Cyan
}

& $python -m PyInstaller --noconfirm --clean lcsay.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败" }

$exe = Join-Path $root "dist\LCSAY\LCSAY.exe"
if (-not (Test-Path $exe)) { throw "找不到 $exe" }
$ttsDll = Join-Path $root "dist\LCSAY\_internal\lcsay\assets\chibi_tts_ffi.dll"
if (-not (Test-Path $ttsDll)) { throw "产物里没有 $ttsDll" }

Write-Host ""
Write-Host "构建完成：$exe" -ForegroundColor Green
$size = (Get-ChildItem -Recurse (Join-Path $root "dist\LCSAY") | Measure-Object Length -Sum).Sum
Write-Host ("体积：{0:N1} MB（不含模型）" -f ($size / 1MB))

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
        $run = Start-Process -FilePath $exe -ArgumentList $flag -Wait -PassThru
        if ($run.ExitCode -ne 0) { throw "打包后的 exe 冒烟失败（$flag，退出码 $($run.ExitCode)）" }
    }
} finally {
    Remove-Item -Recurse -Force $env:LCSAY_HOME -ErrorAction SilentlyContinue
    $env:LCSAY_HOME = $saved.LCSAY_HOME
    $env:QT_QPA_PLATFORM = $saved.QT_QPA_PLATFORM
    $env:LCSAY_UPDATE_HOME = $saved.LCSAY_UPDATE_HOME
}
Write-Host "冒烟测试通过" -ForegroundColor Green
