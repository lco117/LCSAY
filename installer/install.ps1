<#
.SYNOPSIS
    便携版一键安装（由 install.bat 调用）。

    只做三件事：复制到 %LOCALAPPDATA%\Programs\LCSAY、建开始菜单与桌面快捷方式、
    可选立即启动。全部是当前用户范围，不需要管理员权限。

    识别模型**不在安装过程里下载**：装完启动程序，首次运行会问你要不要下
    （24 路并发 + 断点续传），之后也能在设置页点「下载模型」。
    真要在这儿下就显式加 -Model，进度条会打在当前控制台里。

.PARAMETER Model
    装完后在控制台里下载识别模型（默认不做，交给程序界面）。
.PARAMETER NoLaunch
    装完不自动启动。
.PARAMETER Dir
    自定义安装目录。
.PARAMETER NoShortcut
    不建快捷方式。
#>
param(
    [switch]$Model,
    [switch]$NoLaunch,
    [switch]$NoShortcut,
    [string]$Dir
)

# 让中文在 PowerShell 5.1 窗口里正常显示
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }

$ErrorActionPreference = "Stop"
$source = $PSScriptRoot   # install.bat / LCSAY.exe 与本脚本同目录
if (-not $Dir) { $Dir = Join-Path $env:LOCALAPPDATA "Programs\LCSAY" }

Write-Host ""
Write-Host "  LCSAY 一键安装" -ForegroundColor Cyan
Write-Host "  源目录：$source"
Write-Host "  安装到：$Dir"
Write-Host ""

if (-not (Test-Path (Join-Path $source "LCSAY.exe"))) {
    throw "找不到 LCSAY.exe，请把 install.bat 和 LCSAY.exe 放在同一个目录里。"
}
if ($source -eq $Dir) { throw "源目录和安装目录相同，请把压缩包解压到别处再运行 install.bat。" }

# 1) 复制文件（正在运行就提示先退出）
$running = Get-Process -Name "LCSAY" -ErrorAction SilentlyContinue
if ($running) {
    Write-Host "  检测到 LCSAY 正在运行，先关掉它…" -ForegroundColor Yellow
    $running | Stop-Process -Force
    Start-Sleep -Milliseconds 800
}
# 覆盖安装只换程序文件：data\（配置、日志、模型、历史）和 portable.txt 原样留着。
$keep = @("data", "portable.txt")
if (Test-Path $Dir) {
    $old = @(Get-ChildItem -LiteralPath $Dir -Force)
    if ($old.Count -gt 0 -and -not (Test-Path (Join-Path $Dir "LCSAY.exe")) -and
        @($old | Where-Object { $keep -notcontains $_.Name }).Count -gt 0) {
        throw "安装目录不是空的，里面也没有 LCSAY：$Dir 。请换一个空目录，免得删掉别的文件。"
    }
    $old | Where-Object { $keep -notcontains $_.Name } |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
}
New-Item -ItemType Directory -Path $Dir -Force | Out-Null
Get-ChildItem -LiteralPath $source -Force | Where-Object {
    -not ($keep -contains $_.Name -and (Test-Path (Join-Path $Dir $_.Name)))
} | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $Dir -Recurse -Force }

# 便携数据标记：程序见到 exe 旁的 portable.txt 就把 data/（配置、日志、模型）
# 放在安装目录下，而不是 %LOCALAPPDATA%\LCSAY —— 装到哪个盘，模型就落哪个盘。
$portable = Join-Path $Dir "portable.txt"
if (-not (Test-Path $portable)) {
    [System.IO.File]::WriteAllText($portable,
        "LCSAY 便携数据目录标记：配置、日志、模型都放在本目录的 data 下。" + [Environment]::NewLine,
        (New-Object System.Text.UTF8Encoding($false)))
}
Write-Host "  [1/3] 文件已复制（数据目录：$Dir\data）" -ForegroundColor Green

# 2) 快捷方式
$exe = Join-Path $Dir "LCSAY.exe"
if (-not $NoShortcut) {
$icon = $exe
$shell = New-Object -ComObject WScript.Shell
$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\LCSAY.lnk"
$lnk = $shell.CreateShortcut($startMenu)
$lnk.TargetPath = $exe
$lnk.WorkingDirectory = $Dir
$lnk.IconLocation = $icon
$lnk.Description = "LCSAY 实时语音翻译"
$lnk.Save()

$desktop = [Environment]::GetFolderPath("Desktop")
$deskLnk = $shell.CreateShortcut((Join-Path $desktop "LCSAY.lnk"))
$deskLnk.TargetPath = $exe
$deskLnk.WorkingDirectory = $Dir
$deskLnk.IconLocation = $icon
$deskLnk.Description = "LCSAY 实时语音翻译"
$deskLnk.Save()
Write-Host "  [2/3] 快捷方式已创建（桌面 + 开始菜单）" -ForegroundColor Green
}

# 3) 启动（模型在程序里下）
if ($Model) {
    Write-Host "  按 -Model 要求，在控制台里下载识别模型（约 811 MiB，24 路并发，可断点续传）" -ForegroundColor Cyan
    & $exe --fetch-model
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  这次没下成，程序首次启动时会再问你一次。" -ForegroundColor Yellow
    }
}
if (-not $NoLaunch) {
    Start-Process -FilePath $exe -WorkingDirectory $Dir
    Write-Host "  [3/3] 已启动（首次运行会问是否下载识别模型）" -ForegroundColor Green
} else {
    Write-Host "  [3/3] 不自动启动；识别模型在程序里下（首次运行会问）" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "  安装完成。数据（含模型）在 $Dir\data；卸载：删除 $Dir 和两个快捷方式即可。" -ForegroundColor Green
Write-Host ""
