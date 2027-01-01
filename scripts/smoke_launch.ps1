<#
.SYNOPSIS
  把「打包出来的东西」真的装一遍、跑一遍：能启动、主窗口出得来、再开一个会让位。

.DESCRIPTION
  1.6.1 的安装版一打开就崩（打包时裁掉了单实例要用的 QtNetwork）。源码里的测试和打包时的
  `--smoke-ui` 都没挡住它，所以这里换成「站在用户的位置」检查：
    * zip      解到全新目录，用解出来的 LCSAY.exe 跑；
    * Setup    静默装到全新目录（不装桌面图标、不开统计），再用装出来的跑；
    * Portable 单文件 exe 直接跑。
  每个都做同一组检查（Test-App）：
    1. --version 退出码 0；
    2. --smoke-ui 退出码 0，且日志里有「界面已就绪」（离屏起一遍界面）；
    3. 正常启动：90 秒内数据目录里的 startup.json 写成「已启动」（主窗口真的出来了）；
    4. 再开第二个：它必须自己退出（单实例），第一个仍然活着。
  全程数据目录是全新的临时目录，且 LCSAY_UPDATE_HOME=none：不联网、不往统计里添新安装。
  只结束自己启动的进程（按 PID）。

.PARAMETER Zip       LCSAY-x.y.z-win64.zip
.PARAMETER Setup     LCSAY-x.y.z-win64-Setup.exe（会装到临时目录；别在装着 LCSAY 的开发机上跑，
                     同一个 AppId 会改写你本机的卸载信息）
.PARAMETER Portable  LCSAY-x.y.z-win64-Portable.exe
.PARAMETER AppDir    已经解开的安装目录（里面有 LCSAY.exe）
.PARAMETER Offscreen 正式启动也用离屏平台（CI 的 runner 没有交互桌面时用）
.PARAMETER SkipLaunch 只做 1、2，不做正式启动和双开
#>
param(
    [string]$Zip = "",
    [string]$Setup = "",
    [string]$Portable = "",
    [string]$AppDir = "",
    [switch]$Offscreen,
    [switch]$SkipLaunch
)

$ErrorActionPreference = "Stop"
$failures = New-Object System.Collections.Generic.List[string]
$started = New-Object System.Collections.Generic.List[int]
$tempDirs = New-Object System.Collections.Generic.List[string]

function New-TempDir([string]$Tag) {
    $path = Join-Path ([System.IO.Path]::GetTempPath()) ("lcsay-smoke-$Tag-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $path | Out-Null
    if ([string]::IsNullOrWhiteSpace($path)) { throw "临时目录为空" }
    $tempDirs.Add($path)
    return $path
}

# 只结束自己起的进程，连同它的子进程。
function Stop-Mine([int]$ProcId) {
    try { & taskkill.exe /PID $ProcId /T /F 2>&1 | Out-Null } catch { }
}

function Use-Env([string]$Home_, [bool]$Off) {
    $env:LCSAY_HOME = $Home_
    $env:LCSAY_UPDATE_HOME = "none"
    if ($Off) { $env:QT_QPA_PLATFORM = "offscreen" } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
}

function Read-Marker([string]$Home_) {
    try { return Get-Content -LiteralPath (Join-Path $Home_ "startup.json") -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { return $null }
}

function Test-App([string]$Exe, [string]$Label) {
    Write-Host "== $Label：$Exe" -ForegroundColor Cyan
    if (-not (Test-Path -LiteralPath $Exe)) { throw "$Label：找不到 $Exe" }
    $dir = Split-Path -Parent $Exe

    # 1) --version
    $h = New-TempDir "ver"
    Use-Env $h $true
    $p = Start-Process -FilePath $Exe -ArgumentList "--version" -WorkingDirectory $dir -PassThru -Wait -WindowStyle Hidden
    if ($p.ExitCode -ne 0) { throw "$Label：--version 退出码 $($p.ExitCode)" }

    # 2) --smoke-ui（离屏起界面）
    $h = New-TempDir "ui"
    Use-Env $h $true
    $p = Start-Process -FilePath $Exe -ArgumentList "--smoke-ui" -WorkingDirectory $dir -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit(120000)) { Stop-Mine $p.Id; throw "$Label：--smoke-ui 120 秒没有结束" }
    if ($p.ExitCode -ne 0) {
        $log = Join-Path $h "logs\lcsay.log"
        if (Test-Path $log) { Get-Content $log -Tail 15 | ForEach-Object { Write-Host "  | $_" } }
        throw "$Label：--smoke-ui 退出码 $($p.ExitCode)"
    }
    $logFile = Join-Path $h "logs\lcsay.log"
    if (-not (Test-Path $logFile) -or -not (Select-String -Path $logFile -Pattern "界面已就绪" -Quiet)) {
        throw "$Label：--smoke-ui 退出了，但日志里没有「界面已就绪」"
    }
    if (Select-String -Path $logFile -Pattern "读不了这些图片格式" -Quiet) {
        throw "$Label：打包时丢了图片格式插件，背景选 jpg / webp 会没反应（见 packaging/qt_trim.py）"
    }
    Write-Host "  --version、--smoke-ui 通过" -ForegroundColor Green
    if ($SkipLaunch) { return }

    # 3) 正常启动：等主窗口出来（startup.json 写成「已启动」）
    $h = New-TempDir "run"
    Use-Env $h ([bool]$Offscreen)
    $first = Start-Process -FilePath $Exe -WorkingDirectory $dir -PassThru
    $started.Add($first.Id)
    $deadline = (Get-Date).AddSeconds(90)
    $ok = $false
    while ((Get-Date) -lt $deadline) {
        $m = Read-Marker $h
        if ($m -and $m.state -eq "ok") { $ok = $true; break }
        if ($first.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ok) {
        $why = if ($first.HasExited) { "进程已退出（退出码 $($first.ExitCode)）" } else { "90 秒内没写出「已启动」" }
        $log = Join-Path $h "logs\lcsay.log"
        if (Test-Path $log) { Get-Content $log -Tail 15 | ForEach-Object { Write-Host "  | $_" } }
        Stop-Mine $first.Id
        throw "$Label：正常启动失败，$why"
    }
    Write-Host "  正常启动通过（主窗口已出现）" -ForegroundColor Green

    # 4) 再开第二个：应该叫出第一个、自己退出
    $second = Start-Process -FilePath $Exe -WorkingDirectory $dir -PassThru
    $started.Add($second.Id)
    if (-not $second.WaitForExit(30000)) {
        Stop-Mine $second.Id; Stop-Mine $first.Id
        throw "$Label：第二个实例 30 秒内没有退出（单实例没生效）"
    }
    if ($second.ExitCode -ne 0) { Stop-Mine $first.Id; throw "$Label：第二个实例退出码 $($second.ExitCode)" }
    if ($first.HasExited) { throw "$Label：开第二个实例后，第一个也退出了" }
    Stop-Mine $first.Id
    Write-Host "  单实例通过" -ForegroundColor Green
}

function Invoke-Check([string]$Label, [scriptblock]$Body) {
    try { & $Body } catch {
        $failures.Add("$Label：$($_.Exception.Message)")
        Write-Host "  失败：$($_.Exception.Message)" -ForegroundColor Red
    }
}

$saved = @{ LCSAY_HOME = $env:LCSAY_HOME; LCSAY_UPDATE_HOME = $env:LCSAY_UPDATE_HOME
            QT_QPA_PLATFORM = $env:QT_QPA_PLATFORM }
try {
    if ($AppDir) { Invoke-Check "目录" { Test-App (Join-Path $AppDir "LCSAY.exe") "目录" } }

    if ($Zip) {
        Invoke-Check "zip" {
            $dest = New-TempDir "zip"
            $tar = Join-Path $env:SystemRoot "System32\tar.exe"
            & $tar -xf $Zip -C $dest
            if ($LASTEXITCODE -ne 0) { throw "解压失败" }
            Test-App (Join-Path $dest "LCSAY.exe") "zip"
        }
    }

    if ($Setup) {
        Invoke-Check "Setup" {
            $dest = Join-Path (New-TempDir "setup") "LCSAY"
            $inst = Start-Process -FilePath $Setup -PassThru -Wait -ArgumentList @(
                "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/DIR=`"$dest`"", "/TASKS=`"!usagestats`"")
            if ($inst.ExitCode -ne 0) { throw "静默安装退出码 $($inst.ExitCode)" }
            try { Test-App (Join-Path $dest "LCSAY.exe") "Setup" }
            finally {
                $unins = Get-ChildItem -LiteralPath $dest -Filter "unins*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($unins) { Start-Process -FilePath $unins.FullName -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES" -Wait | Out-Null }
            }
        }
    }

    if ($Portable) {
        Invoke-Check "Portable" {
            $dest = New-TempDir "portable"
            $copy = Join-Path $dest (Split-Path -Leaf $Portable)
            Copy-Item -LiteralPath $Portable -Destination $copy
            Test-App $copy "Portable"
        }
    }
} finally {
    foreach ($id in $started) { Stop-Mine $id }
    $env:LCSAY_HOME = $saved.LCSAY_HOME
    $env:LCSAY_UPDATE_HOME = $saved.LCSAY_UPDATE_HOME
    if ($saved.QT_QPA_PLATFORM) { $env:QT_QPA_PLATFORM = $saved.QT_QPA_PLATFORM } else { Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 800
    foreach ($d in $tempDirs) { Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue }
}

if ($failures.Count -gt 0) {
    Write-Host ""
    Write-Host "打包产物冒烟检查失败：" -ForegroundColor Red
    foreach ($f in $failures) { Write-Host "  - $f" -ForegroundColor Red }
    exit 1
}
Write-Host ""
Write-Host "打包产物冒烟检查全部通过" -ForegroundColor Green
exit 0
