<#
.SYNOPSIS
    编译本机小模型朗读用的 chibi_tts_ffi.dll，放进 src\lcsay\assets。

.DESCRIPTION
    源码钉死在一个提交上，依赖按它自带的 Cargo.lock。已经编过同一个提交就跳过。
    仓库里不放编好的 DLL：发版时在 CI 上现编；开发机要试朗读时手动跑一次。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_tts_native.ps1
#>
param([int]$Jobs = 4)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$repo = "https://github.com/kevinzhow/chibi_tts_flutter.git"
$commit = "025bf301ebbef8c6393328d8d6e7eb2060763461"
$rust = "1.97.1"

$work = Join-Path $root "build-tts-native"
$dll = Join-Path $root "src\lcsay\assets\chibi_tts_ffi.dll"
$stamp = "$dll.commit"
if ((Test-Path $dll) -and (Test-Path $stamp) -and ((Get-Content $stamp -Raw).Trim() -eq $commit)) {
    Write-Host "chibi_tts_ffi.dll 已是 $($commit.Substring(0, 8))，跳过" -ForegroundColor DarkGray
    exit 0
}

function Invoke-Native([string]$What, [scriptblock]$Command) {
    # git / cargo 把进度写到 stderr：PowerShell 5.1 会当成错误，只看退出码
    $ErrorActionPreference = "Continue"
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What 失败（退出码 $LASTEXITCODE）" }
}

if (-not (Test-Path (Join-Path $work ".git"))) {
    Invoke-Native "git init" { git init -q $work }
}
Invoke-Native "取源码" { git -C $work fetch -q --depth 1 $repo $commit }
Invoke-Native "检出源码" { git -C $work checkout -q --force $commit }
$head = (git -C $work rev-parse HEAD).Trim()
if ($head -ne $commit) { throw "源码不是钉死的提交：$head" }

# 上游的 rust-toolchain.toml 会让 rustup 去装十几个平台的标准库，这里指定工具链绕开
$have = (& rustc --version) 2>$null
if ($have -match [regex]::Escape($rust)) {
    $env:RUSTUP_TOOLCHAIN = ((rustup show active-toolchain) -split " ")[0]
} else {
    $env:RUSTUP_TOOLCHAIN = "$rust-x86_64-pc-windows-msvc"
    Invoke-Native "安装 Rust $rust" { rustup toolchain install $env:RUSTUP_TOOLCHAIN --profile minimal }
}
Push-Location (Join-Path $work "rust")
try {
    Invoke-Native "编译" { cargo build --release --locked -j $Jobs }
} finally {
    Pop-Location
    Remove-Item Env:RUSTUP_TOOLCHAIN -ErrorAction SilentlyContinue
}
Copy-Item (Join-Path $work "rust\target\release\chibi_tts_ffi.dll") $dll -Force
Set-Content -Path $stamp -Value $commit -Encoding ascii
Write-Host ("chibi_tts_ffi.dll：{0:N1} MB" -f ((Get-Item $dll).Length / 1MB)) -ForegroundColor Green
