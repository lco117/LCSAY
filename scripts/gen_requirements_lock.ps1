# 生成 requirements-lock.txt：带 sha256 的完整依赖闭包（runtime + 测试 + 打包 + 构建后端）。
#
# 为什么需要它：requirements*.txt 只钉版本号，而 PyPI 账号被盗后最常见的投毒手法是
# 「重新上传一个同名同版本的 wheel」—— 版本号完全对得上，只有 hash 能发现。所以
# CI 与出包一律走 `pip install --require-hashes -r requirements-lock.txt`。
#
# 用法：
#     pwsh -File scripts/gen_requirements_lock.ps1
# 改过 requirements.txt / requirements-dev.txt 之后必须重跑，并把
# requirements-lock.txt 一起提交 —— 否则 CI 装到的还是 lock 里那些旧版本。
#
# 等价命令（需要 uv，或者 pip-tools 的 pip-compile）：
#     uv pip compile requirements-dev.txt --generate-hashes `
#         --python-version 3.13 --python-platform windows --no-annotate --no-header

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw ("需要 uv（winget install astral-sh.uv）。或者手工跑：python -m piptools compile " +
           "requirements-dev.txt --generate-hashes --no-annotate --no-header")
}

# 目标平台固定：CI 与出包都在 windows-latest / Python 3.13（见 .github/actions/build-win）
$body = & uv pip compile requirements-dev.txt --generate-hashes `
    --python-version 3.13 --python-platform windows --no-annotate --no-header
if ($LASTEXITCODE -ne 0) { throw "uv pip compile 失败（退出码 $LASTEXITCODE）" }

$header = @(
    '# 自动生成，不要手改。改 requirements-dev.txt 后重跑 scripts/gen_requirements_lock.ps1。',
    '#',
    '# 带 sha256 的完整依赖闭包（runtime + 测试 + 打包 + 构建后端），CI 与出包用：',
    '#',
    '#     pip install --require-hashes -r requirements-lock.txt',
    '#     pip install -e . --no-deps --no-build-isolation',
    '#',
    '# 目标平台 windows / Python 3.13（与 .github/actions/build-win 一致）。本地开发',
    '# 直接 pip install -r requirements-dev.txt，不需要这份。',
    ''
)

$target = Join-Path $root "requirements-lock.txt"
$text = (($header + $body) -join "`n") + "`n"
# 不带 BOM 的 UTF-8：pip 读带 BOM 的 requirements 文件会踩到奇怪问题
[System.IO.File]::WriteAllText($target, $text, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已写入 $target（$($body.Count) 行）"

# Linux 版：以刚写好的 Windows 那份为约束，两边共有的包版本相同。
# glibc 2.34 是 PySide6 那个包的要求（Ubuntu 22.04、Fedora 35 起）。
$body = & uv pip compile requirements-dev.txt -c requirements-lock.txt --generate-hashes `
    --python-version 3.13 --python-platform x86_64-manylinux_2_34 --no-annotate --no-header
if ($LASTEXITCODE -ne 0) { throw "uv pip compile（Linux）失败（退出码 $LASTEXITCODE）" }

$header = @(
    '# 自动生成，不要手改。改 requirements-dev.txt 后重跑 scripts/gen_requirements_lock.ps1。',
    '#',
    '# requirements-lock.txt 的 Linux 版（x86_64 / glibc 2.34 以上 / Python 3.13）：',
    '# 生成时以 Windows 那份为约束，两边共有的包版本相同。',
    '#',
    '#     pip install --require-hashes -r requirements-lock-linux.txt',
    '#     pip install -e . --no-deps --no-build-isolation',
    ''
)

$target = Join-Path $root "requirements-lock-linux.txt"
$text = (($header + $body) -join "`n") + "`n"
[System.IO.File]::WriteAllText($target, $text, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已写入 $target（$($body.Count) 行）"
