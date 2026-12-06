<#
.SYNOPSIS
    打 release 包：便携 zip（含一键安装）+ 可选 Setup.exe（Inno Setup）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.0.0
    powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -SkipBuild
#>
param(
    [string]$Version = "",
    [switch]$SkipBuild,
    [switch]$SkipZip,
    [switch]$Portable,
    # 分阶段（给 SignPath 代码签名插手用，见 docs/RELEASE.md「Authenticode 代码签名」）：
    #   all     默认，一口气做完（本机出包照旧）
    #   package 只打 zip 与 Setup.exe，不算校验和、不签名
    #   sums    只对 dist\ 里现有的 zip/exe 算 SHA256SUMS 并签名
    # 代码签名会改变 exe 的字节，所以校验和必须在所有 exe 签完之后才算。
    [ValidateSet("all", "package", "sums")]
    [string]$Stage = "all"
)

# 让中文在 PowerShell 5.1 窗口里正常显示
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $Version) {
    $initPy = Get-Content (Join-Path $root "src\lcsay\__init__.py") -Raw
    if ($initPy -match '(?m)^__version__\s*=\s*"([^"]+)"') { $Version = $Matches[1] }
}
if (-not $Version) { throw "无法确定版本号，请用 -Version 指定" }
Write-Host "版本：$Version" -ForegroundColor Cyan

if ($Stage -ne "sums" -and -not $SkipBuild) {
    & (Join-Path $PSScriptRoot "build_exe.ps1")
    if ($LASTEXITCODE -ne 0) { throw "构建失败" }
    if ($Portable) {
        & (Join-Path $PSScriptRoot "build_portable.ps1") -Version $Version
        if ($LASTEXITCODE -ne 0) { throw "Portable 构建失败" }
    }
}

$dist = Join-Path $root "dist"
$appDir = Join-Path $dist "LCSAY"
if ($Stage -ne "sums" -and -not (Test-Path (Join-Path $appDir "LCSAY.exe"))) { throw "缺少 dist\LCSAY\LCSAY.exe" }

if ($Stage -ne "sums") {
# 便携包：exe + 一键安装脚本 + 文档
foreach ($doc in @("README.md", "README_CN.md", "LICENSE", "THIRD_PARTY_NOTICES.md")) {
    Copy-Item (Join-Path $root $doc) $appDir -Force
}
Copy-Item (Join-Path $root "installer\install.bat") $appDir -Force
Copy-Item (Join-Path $root "installer\install.ps1") $appDir -Force

$zip = Join-Path $dist "LCSAY-$Version-win64.zip"
if (-not $SkipZip) {
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Write-Host "打包 $zip" -ForegroundColor Cyan
    Compress-Archive -Path (Join-Path $appDir "*") -DestinationPath $zip -CompressionLevel Optimal
    $mb = (Get-Item $zip).Length / 1MB
    Write-Host ("  {0:N1} MB" -f $mb) -ForegroundColor Green
}

# Setup.exe（装了 Inno Setup 6 才会编）
# winget 装的是用户级目录，Program Files 下没有，所以三个位置都看
$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}

if ($iscc) {
    Write-Host "编译安装程序（$iscc）" -ForegroundColor Cyan
    & $iscc "/DMyAppVersion=$Version" (Join-Path $root "installer\LCSAY.iss")
    if ($LASTEXITCODE -ne 0) { Write-Host "Inno Setup 编译失败" -ForegroundColor Red }
} else {
    Write-Host "未找到 Inno Setup 6，跳过 Setup.exe（只有 zip）" -ForegroundColor Yellow
}
}

# 校验和（不依赖 Get-FileHash：受限环境里那个 cmdlet 可能不存在）
function Get-Sha256([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        return (($sha.ComputeHash($stream) | ForEach-Object { $_.ToString("x2") }) -join "")
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

if ($Stage -eq "package") {
    Write-Host "已打包（Stage=package）：校验和与签名留给后续的 -Stage sums" -ForegroundColor Green
    exit 0
}

$sums = Join-Path $dist "SHA256SUMS.txt"
# 直接用行数组拼换行：走 Out-String 会混入 CRLF，sha256sum -c 第一行就报
# "No such file or directory"（文件名末尾带 CR）。不写 BOM 同理。
# 第一行是版本行：跟校验和一起被签名，客户端用它确认「zip 属于这个版本」（防回滚/换包）。
$sumLines = @(
    "# lcsay-version: $Version"
    Get-ChildItem $dist -File | Where-Object { $_.Name -match '\.(zip|exe)$' } | ForEach-Object {
        "$(Get-Sha256 $_.FullName)  $($_.Name)"
    }
)
[System.IO.File]::WriteAllText($sums, (($sumLines -join "`n") + "`n"),
    (New-Object System.Text.UTF8Encoding($false)))
Write-Host "校验和：$sums" -ForegroundColor Green

# 6) 分离签名（Ed25519 + ML-DSA-87，私钥离机）。更新客户端只认签名：没有 .sig 的包会被拒装，
#    所以这里找不到私钥必须大声告警，别静默发出去。
$keyPath = Join-Path $env:USERPROFILE ".lcsay-signing\v2\main\lcsay-update.key"
if ($env:LCSAY_SIGNING_KEY -or (Test-Path $keyPath)) {
    $signer = Join-Path $root "scripts\sign_release.py"
    $py = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    & $py $signer --sums $sums
    if ($LASTEXITCODE -ne 0) { throw "签名失败（sign_release.py 退出码 $LASTEXITCODE）" }
} else {
    Write-Host "警告：没找到签名私钥 $keyPath" -ForegroundColor Yellow
    Write-Host "      这版更新包会被客户端验签拒装；把离线 key 放回该路径或设 LCSAY_SIGNING_KEY 后重跑。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "产物：" -ForegroundColor Green
Get-ChildItem $dist -File | Where-Object { $_.Name -match '\.(zip|exe|txt)$' } |
    Select-Object Name, @{n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } } |
    Format-Table -AutoSize
