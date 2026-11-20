<#
.SYNOPSIS
    便携版一键安装（由 install.bat 调用）。

    做四件事：复制到 %LOCALAPPDATA%\Programs\LCSAY、建开始菜单与桌面快捷方式、
    可选下载识别模型、可选立即启动。全部是当前用户范围，不需要管理员权限。

.PARAMETER NoModel
    跳过模型下载（想稍后自己在程序里点「下载模型」时用）。
.PARAMETER NoLaunch
    装完不自动启动。
.PARAMETER Dir
    自定义安装目录。
#>
param(
    [switch]$NoModel,
    [switch]$NoLaunch,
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
if (Test-Path $Dir) { Remove-Item -Recurse -Force $Dir }
New-Item -ItemType Directory -Path $Dir -Force | Out-Null
Copy-Item -Path (Join-Path $source "*") -Destination $Dir -Recurse -Force
Write-Host "  [1/4] 文件已复制" -ForegroundColor Green

# 2) 快捷方式
$exe = Join-Path $Dir "LCSAY.exe"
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
Write-Host "  [2/4] 快捷方式已创建（桌面 + 开始菜单）" -ForegroundColor Green

# 3) 模型
if (-not $NoModel) {
    Write-Host "  [3/4] 检查识别模型（约 811 MB，支持断点续传）" -ForegroundColor Cyan
    & $exe --fetch-model
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  模型没下载成功，程序首次启动时会再问你一次。" -ForegroundColor Yellow
    }
} else {
    Write-Host "  [3/4] 跳过模型下载（首次启动时程序会提示）" -ForegroundColor Yellow
}

# 4) 启动
if (-not $NoLaunch) {
    Start-Process -FilePath $exe -WorkingDirectory $Dir
    Write-Host "  [4/4] 已启动" -ForegroundColor Green
} else {
    Write-Host "  [4/4] 不自动启动" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "  安装完成。卸载：删除 $Dir 和两个快捷方式即可。" -ForegroundColor Green
Write-Host ""
