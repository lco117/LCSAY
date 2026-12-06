<#
.SYNOPSIS
    清理本地可再生的构建产物与缓存（默认只列出，不删；加 -Apply 才真删）。

.DESCRIPTION
    只动这些「重新生成就有」的东西：
      build / build-portable / dist / dist-portable、各级 __pycache__、
      .pytest_cache / .ruff_cache / .mypy_cache。
    不碰：.venv、_tmp、scratch、_wiz、_release_dl（里面可能有你要留的探针与下载）。
    加 -IncludeScratch 才会把这四个也列进来（仍需 -Apply 才删）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\clean.ps1
    powershell -ExecutionPolicy Bypass -File scripts\clean.ps1 -Apply
#>
param(
    [switch]$Apply,
    [switch]$IncludeScratch
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$targets = @("build", "build-portable", "dist", "dist-portable",
             ".pytest_cache", ".ruff_cache", ".mypy_cache")
if ($IncludeScratch) { $targets += @("_tmp", "scratch", "_wiz", "_release_dl") }

$paths = @()
foreach ($t in $targets) {
    $p = Join-Path $root $t
    if (Test-Path $p) { $paths += Get-Item $p }
}
# __pycache__ 到处都有，但不进 .venv
$paths += Get-ChildItem $root -Recurse -Directory -Filter "__pycache__" -Force |
    Where-Object { $_.FullName -notlike (Join-Path $root ".venv*") }

$total = 0
foreach ($p in $paths) {
    $size = (Get-ChildItem $p.FullName -Recurse -File -Force -ErrorAction SilentlyContinue |
             Measure-Object Length -Sum).Sum
    $total += [long]$size
    "{0,9:N1} MB  {1}" -f ($size / 1MB), $p.FullName.Substring($root.Length + 1)
}
"合计 {0:N1} MB，{1} 个目录" -f ($total / 1MB), $paths.Count

if ($Apply) {
    foreach ($p in $paths) { Remove-Item $p.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host "已删除。" -ForegroundColor Green
} else {
    Write-Host "（只列出，没有删除；确认后加 -Apply）" -ForegroundColor Yellow
}
