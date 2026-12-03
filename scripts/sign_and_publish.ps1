<#
.SYNOPSIS
    本机补签：把 CI 建好的「草稿 Release」签上名并公开发布。

.DESCRIPTION
    适用于 CI 没有签名 secret（或手动触发时勾了 skip_ci_signing）的情况：
    CI 只建草稿（zip + SHA256SUMS.txt，没有 .sig，用户和更新接口都看不到）。
    本脚本在有离线私钥的机器上：
      1. 取草稿里的 SHA256SUMS.txt（zip 与校验和始终出自同一次 CI 构建）
      2. 核对版本行与 Tag 一致、zip 的 sha256 与 GitHub 上的实际文件一致
      3. 用私钥签名（sign_release.py 会再用客户端内置公钥自检）
      4. 上传 SHA256SUMS.txt.sig，并把 Release 转为公开

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\sign_and_publish.ps1 -Tag v1.2.0
    powershell -ExecutionPolicy Bypass -File scripts\sign_and_publish.ps1 -Tag v1.2.0 -NoPublish
#>
param(
    [Parameter(Mandatory = $true)][string]$Tag,
    [string]$Key = "",          # 私钥文件；默认 ~/.lcsay-signing/v2/main/lcsay-update.key，或环境变量 LCSAY_SIGNING_KEY
    [string]$Repo = "",         # owner/repo；默认取当前目录的仓库
    [switch]$NoPublish,         # 只上传 .sig，不转正（想先去网页上确认一眼）
    [string[]]$Revoke = @()     # 要吊销的 keyid（主钥匙泄露时：用备用钥匙签，并吊销主钥匙）
)

try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw "需要 GitHub CLI（gh），并已 gh auth login" }
$repoArgs = @()
if ($Repo) { $repoArgs = @("--repo", $Repo) } else { $Repo = (gh repo view --json nameWithOwner -q .nameWithOwner) }

$rel = gh release view $Tag @repoArgs --json isDraft,assets | ConvertFrom-Json
if (-not $rel.isDraft) {
    throw "$Tag 已经公开发布，不能再补签（已发布的资产不要改）。要重发请先删掉这个 Release 让 CI 重建草稿。"
}
$sumsAsset = $rel.assets | Where-Object { $_.name -eq "SHA256SUMS.txt" }
$zipAsset = $rel.assets | Where-Object { $_.name -match '^LCSAY-.*-win64\.zip$' } | Select-Object -First 1
if (-not $sumsAsset -or -not $zipAsset) { throw "草稿里缺 SHA256SUMS.txt 或 LCSAY-*-win64.zip，CI 构建是否完整？" }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("lcsay-sign-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    gh release download $Tag @repoArgs -p "SHA256SUMS.txt" -D $tmp
    $sums = Join-Path $tmp "SHA256SUMS.txt"
    $text = [IO.File]::ReadAllText($sums)

    # 版本行必须与 Tag 一致：它随校验和一起被签名，客户端据此防回滚/换包
    if ($text -notmatch '(?m)^# lcsay-version:\s*(\S+)') { throw "SHA256SUMS.txt 里没有 '# lcsay-version:' 行" }
    if ($Matches[1].TrimStart('v') -ne $Tag.TrimStart('v')) {
        throw "版本行（$($Matches[1])）与 Tag（$Tag）对不上，不签"
    }

    # zip 的 sha256 要和 GitHub 上那个文件的 digest 一致（拿得到才比，gh/GitHub 老的话跳过）
    $line = ($text -split "`n") | Where-Object { $_ -match [regex]::Escape($zipAsset.name) } | Select-Object -First 1
    $want = ($line -split '\s+')[0]
    try {
        $digest = gh api "repos/$Repo/releases/assets/$($zipAsset.id)" --jq .digest
    } catch { $digest = "" }
    if ($digest -and $digest -ne "null") {
        if ($digest.Split(':')[-1].ToLower() -ne $want.ToLower()) {
            throw "草稿里的 $($zipAsset.name) 与 SHA256SUMS.txt 对不上（GitHub $digest ≠ sums $want）：不签"
        }
        Write-Host "zip 摘要核对通过：$($want.Substring(0, 16))…" -ForegroundColor Green
    } else {
        Write-Host "（GitHub 没返回 digest，跳过 zip 摘要核对）" -ForegroundColor Yellow
    }

    $py = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    $signArgs = @("scripts\sign_release.py", "--sums", $sums)
    if ($Key) { $signArgs += @("--key", $Key) }
    foreach ($id in $Revoke) { $signArgs += @("--revoke", $id) }
    & $py @signArgs
    if ($LASTEXITCODE -ne 0) { throw "签名失败（sign_release.py 退出码 $LASTEXITCODE）" }

    # 吊销行写进了 SHA256SUMS.txt（它被签名覆盖），所以这时必须把改过的校验和一并传上去，
    # 否则线上的校验和与签名对不上，所有客户端都会拒装。
    if ($Revoke.Count -gt 0) { gh release upload $Tag @repoArgs $sums --clobber }
    gh release upload $Tag @repoArgs "$sums.sig" --clobber
    if ($NoPublish) {
        Write-Host "已上传 .sig，$Tag 仍是草稿。确认后：gh release edit $Tag --draft=false" -ForegroundColor Yellow
    } else {
        gh release edit $Tag @repoArgs --draft=false
        Write-Host "已发布 $Tag（已签名）" -ForegroundColor Green
    }
} finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
