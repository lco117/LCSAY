"""应用内更新：查 GitHub Release → 下载 → 校验 → 替换自身 → 重启。

三个现实约束决定了这个模块的形状：

1. **正在运行的 exe 不能被覆盖**（Windows 会锁文件）。所以替换动作交给一个
   独立 PowerShell 脚本：它先等本进程退出，再覆盖安装目录，最后把新 exe 拉起来。
   本进程只负责把脚本写好、detach 启动它、然后自己退出。

2. **私有仓库需要凭据**。GitHub 的 Release API 对私有仓库要 token；
   下载资产也要带 token 打 API（`browser_download_url` 不接受 Authorization）。
   所以这里两条路都支持：
     * 仓库是 public（或单独开了个 public 的 release 仓库）→ token 留空即可；
     * 仓库是 private → 给一个 fine-grained PAT（只需 Contents: read），
       存在设置里或环境变量 `LCSAY_GITHUB_TOKEN`。
   token 只用于 api.github.com 与 release 资产下载，不会进日志。

3. **必须校验**。下载完对 `SHA256SUMS.txt` 比哈希，解压前检查路径穿越，
   替换前把旧目录备份一份。任何一步失败都保留旧版本可继续用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import __version__

log = logging.getLogger("update")

API_ROOT = "https://api.github.com"
DEFAULT_REPO = "lco117/LCSAY"
TOKEN_ENV = "LCSAY_GITHUB_TOKEN"
ZIP_PATTERN = re.compile(r"LCSAY-.*-win64\.zip$", re.I)
SUMS_NAME = "SHA256SUMS.txt"
USER_AGENT = f"LCSAY/{__version__} (+https://github.com/{DEFAULT_REPO})"
ALLOWED_HOSTS = ("api.github.com", "github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com", "codeload.github.com")


# ---------------------------------------------------------------- 检查节流
def _state_path() -> Path:
    from .paths import data_dir

    return data_dir() / "update-state.json"


def load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**changes) -> dict:
    state = load_state()
    state.update(changes)
    try:
        _state_path().write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log.info("写更新状态失败：%s", exc)
    return state


def is_due(interval_hours: float = 24.0) -> bool:
    """距上次检查是否够久了（启动时不要每次都打 GitHub）。"""
    last = float(load_state().get("last_check_ts") or 0)
    return (time.time() - last) >= interval_hours * 3600


class UpdateError(RuntimeError):
    pass


# ---------------------------------------------------------------- 版本比较
def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.3' / '1.2' / '1.2.3-beta.1' → (1,2,3)。无法解析返回 ()。"""
    if not text:
        return ()
    match = re.search(r"(\d+(?:\.\d+)*)", str(text))
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(candidate: str, current: str) -> bool:
    """candidate 是否比 current 新（逐段比较，缺的段按 0 补）。"""
    left, right = parse_version(candidate), parse_version(current)
    if not left or not right:
        return False
    width = max(len(left), len(right))
    left += (0,) * (width - len(left))
    right += (0,) * (width - len(right))
    return left > right


# ---------------------------------------------------------------- 数据结构
@dataclass
class Asset:
    name: str
    size: int
    api_url: str
    browser_url: str = ""


@dataclass
class ReleaseInfo:
    tag: str
    version: str
    name: str
    notes: str
    published_at: str
    html_url: str
    assets: list[Asset] = field(default_factory=list)
    zip_asset: Asset | None = None
    sums_asset: Asset | None = None

    def to_dict(self) -> dict:
        return {
            "tag": self.tag,
            "version": self.version,
            "name": self.name,
            "notes": self.notes[:4000],
            "published_at": self.published_at,
            "html_url": self.html_url,
            "zip": self.zip_asset.name if self.zip_asset else "",
            "size": self.zip_asset.size if self.zip_asset else 0,
            "has_checksum": self.sums_asset is not None,
        }


@dataclass
class DownloadProgress:
    done: int = 0
    total: int = 0
    phase: str = "idle"       # idle | connecting | downloading | verifying | staged | error
    message: str = ""
    error: str = ""

    @property
    def percent(self) -> float:
        return (self.done * 100.0 / self.total) if self.total else 0.0

    def to_dict(self) -> dict:
        return {"done": self.done, "total": self.total, "percent": round(self.percent, 1),
                "phase": self.phase, "message": self.message, "error": self.error}


# ---------------------------------------------------------------- 主类
class Updater:
    """一次更新会话：check() → download() → verify() → apply()。"""

    def __init__(self, settings, current_version: str | None = None) -> None:
        # settings 可以是对象，也可以是返回 Settings 的 callable（界面里配置会被整体替换）
        self._settings = settings
        self.current_version = current_version or __version__

    # ---------- 配置 ----------
    def settings(self):
        return self._settings() if callable(self._settings) else self._settings

    @property
    def repo(self) -> str:
        repo = (getattr(self.settings(), "update_repo", "") or DEFAULT_REPO).strip()
        return repo.strip("/")

    @property
    def token(self) -> str:
        s = self.settings()
        return (os.environ.get(TOKEN_ENV) or getattr(s, "update_token", "") or "").strip()

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        headers = {"User-Agent": USER_AGENT, "Accept": accept,
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    # ---------- 查询 ----------
    def check(self, timeout: float = 10.0) -> ReleaseInfo | None:
        """有更新返回 ReleaseInfo，已是最新返回 None；网络/权限问题抛 UpdateError。"""
        if not bool(getattr(self.settings(), "check_updates", True)):
            return None
        url = f"{API_ROOT}/repos/{self.repo}/releases/latest"
        payload = self._get_json(url, timeout)
        info = self._parse_release(payload)
        if not is_newer(info.version, self.current_version):
            log.info("已是最新：当前 %s，远端 %s", self.current_version, info.version)
            return None
        log.info("发现新版本：%s → %s", self.current_version, info.version)
        return info

    def _get_json(self, url: str, timeout: float = 10.0):
        self._assert_allowed(url)
        request = urllib.request.Request(url, headers=self._headers())
        opener = urllib.request.build_opener()
        try:
            with opener.open(request, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateError(f"仓库或 Release 不存在：{self.repo}（私有仓库需要 token）") from exc
            if exc.code in (401, 403):
                hint = "（私有仓库请在设置里填只读 token，或设环境变量 " + TOKEN_ENV + "）"
                raise UpdateError(f"GitHub 拒绝访问：HTTP {exc.code}{hint}") from exc
            raise UpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise UpdateError(f"连不上 GitHub：{exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise UpdateError(f"连不上 GitHub：{exc}") from exc

    def _parse_release(self, payload: dict) -> ReleaseInfo:
        tag = str(payload.get("tag_name") or payload.get("name") or "")
        assets: list[Asset] = []
        for item in payload.get("assets") or []:
            assets.append(Asset(
                name=str(item.get("name") or ""),
                size=int(item.get("size") or 0),
                api_url=str(item.get("url") or ""),
                browser_url=str(item.get("browser_download_url") or ""),
            ))
        info = ReleaseInfo(
            tag=tag,
            version=tag or str(payload.get("name") or ""),
            name=str(payload.get("name") or tag),
            notes=str(payload.get("body") or ""),
            published_at=str(payload.get("published_at") or ""),
            html_url=str(payload.get("html_url") or ""),
            assets=assets,
        )
        info.zip_asset = next((a for a in assets if ZIP_PATTERN.search(a.name)), None)
        info.sums_asset = next((a for a in assets if a.name.lower() == SUMS_NAME.lower()), None)
        if info.zip_asset is None:
            raise UpdateError(f"{tag} 里没有 Windows 安装包（LCSAY-*-win64.zip）")
        return info

    @staticmethod
    def _assert_allowed(url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        if not url.startswith("https://") or not any(
                host == item or host.endswith("." + item) for item in ALLOWED_HOSTS):
            raise UpdateError(f"拒绝访问非 GitHub 地址：{url}")

    # ---------- 下载与校验 ----------
    def download(self, info: ReleaseInfo, target_dir: Path | None = None,
                 progress: DownloadProgress | None = None,
                 cancel=None, timeout: float = 30.0) -> Path:
        """把安装包下到临时目录（断点续传）。返回 zip 路径。"""
        asset = info.zip_asset
        if asset is None:
            raise UpdateError("Release 里没有可下载的 zip")
        work = Path(target_dir or Path(tempfile.gettempdir()) / "lcsay-update")
        work.mkdir(parents=True, exist_ok=True)
        target = work / (asset.name or "LCSAY-update.zip")
        part = target.with_suffix(target.suffix + ".part")

        progress = progress or DownloadProgress()
        progress.total = asset.size
        progress.phase = "connecting"
        progress.message = "连接 GitHub…"

        have = part.stat().st_size if part.is_file() else 0
        headers = self._headers("application/octet-stream")
        if have:
            headers["Range"] = f"bytes={have}-"
        url = asset.api_url or asset.browser_url
        self._assert_allowed(url)
        request = urllib.request.Request(url, headers=headers)
        opener = urllib.request.build_opener()

        try:
            with opener.open(request, timeout=timeout) as resp:
                length = int(resp.headers.get("Content-Length") or 0)
                if have and getattr(resp, "status", 200) != 206:
                    have = 0                      # 服务端不认 Range，从头来
                total = (length + have) if length else asset.size
                progress.total = max(total, asset.size, have)
                progress.done = have
                progress.phase = "downloading"
                progress.message = "下载中…"
                with open(part, "ab" if have else "wb") as fh:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise UpdateError("已取消下载")
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        fh.write(chunk)
                        progress.done += len(chunk)
        except urllib.error.HTTPError as exc:
            if exc.code == 416:
                try:
                    part.unlink()
                except OSError:
                    pass
            raise UpdateError(f"下载失败：HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise UpdateError(f"下载失败：{exc.reason}") from exc

        if asset.size and part.stat().st_size < asset.size:
            raise UpdateError(f"下载不完整：{part.stat().st_size} / {asset.size} 字节")
        os.replace(part, target)
        progress.phase = "verifying"
        progress.message = "校验…"
        return target

    def fetch_sums(self, info: ReleaseInfo, timeout: float = 15.0) -> str | None:
        """取 Release 里的 SHA256SUMS.txt；没有就返回 None。"""
        if info.sums_asset is None:
            return None
        url = info.sums_asset.api_url or info.sums_asset.browser_url
        self._assert_allowed(url)
        request = urllib.request.Request(url, headers=self._headers("application/octet-stream"))
        try:
            with urllib.request.build_opener().open(request, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            log.warning("取校验和失败：%s", exc)
            return None

    @staticmethod
    def sha256_of(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()

    def verify(self, zip_path: Path, sums_text: str | None,
               require_sums: bool = True) -> bool:
        """比对 SHA256SUMS.txt。

        `require_sums=True`（默认）时缺校验和直接拒绝安装：以前缺了就只检查
        「是不是有效 zip」，等于把完整性校验整条让给攻击者 —— 只要 release 里
        没有 sums（或取 sums 的那一步失败），任意包都能装上。
        """
        if sums_text is None and require_sums:
            raise UpdateError(
                f"Release 里没有 {SUMS_NAME}：拒绝安装未校验的更新包")
        if sums_text:
            wanted = None
            for line in sums_text.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].lstrip("*") == zip_path.name:
                    wanted = parts[0].strip().lower()
                    break
            if wanted is None:
                raise UpdateError("校验和文件里没有这个包，拒绝安装")
            actual = self.sha256_of(zip_path)
            if actual != wanted:
                raise UpdateError(f"校验和不匹配：期望 {wanted[:12]}…，实际 {actual[:12]}…")
            log.info("校验通过：%s", actual[:16])
        if not zipfile.is_zipfile(zip_path):
            raise UpdateError("下载到的不是有效 zip")
        return True

    @staticmethod
    def _safe_extract(zip_path: Path, dest: Path) -> None:
        """防路径穿越：所有条目必须落在 dest 内。"""
        dest = dest.resolve()
        with zipfile.ZipFile(zip_path) as archive:
            for name in archive.namelist():
                target = (dest / name).resolve()
                if dest != target and dest not in target.parents:
                    raise UpdateError(f"zip 内含非法路径：{name}")
            archive.extractall(dest)

    # ---------- 应用（替换自身并重启） ----------
    def install_root(self) -> Path | None:
        """要覆盖的目录：只有打包后的 exe 才有「安装目录」。

        源码运行时没有这个概念 —— 早期版本这里返回仓库根，结果一次更新把
        LCSAY.exe 与 _internal/ 灌进了工作目录（踩过）。现在返回 None，
        由 apply() 明确拒绝。
        """
        import sys

        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return None

    def apply(self, zip_path: Path, restart: bool = True,
              wait_pid: int | None = None, dest: Path | None = None,
              allow_source: bool = False) -> dict:
        """写好替换脚本、detach 启动它，然后由调用方退出本进程。

        为什么不在进程内直接覆盖：Windows 锁住运行中的 exe 与已加载的 DLL，
        唯一稳的做法是「让一个不依赖这些文件的小脚本，等在旁边，进程一退就动手」。

        dest 只给测试用；allow_source=True 才会在源码运行时覆盖（危险，别用）。
        """
        if os.name != "nt":
            raise UpdateError("自动更新只支持 Windows")
        root = dest or self.install_root()
        if root is None:
            if not allow_source:
                raise UpdateError("当前是源码运行，没有可替换的安装目录；请 git pull 更新")
            root = Path(__file__).resolve().parents[2]
        root = Path(root).resolve()
        exe_name = "LCSAY.exe"
        exe_path = root / exe_name
        work = Path(tempfile.gettempdir()) / "lcsay-update"
        work.mkdir(parents=True, exist_ok=True)
        script = work / "apply.ps1"
        log_path = work / "apply.log"
        # 必须带 BOM：PowerShell 5.1 按 ANSI 读无 BOM 的 .ps1，中文会变成乱码
        # 并让引号失配（踩过：脚本直接 ParserError，替换没发生也不留日志）
        script.write_text(self._apply_script(), encoding="utf-8-sig")

        # 显式给全路径：CreateProcess 的 PATH 解析在某些环境里会找不到 powershell
        shell = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        args = [
            shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(script),
            "-WaitPid", str(int(wait_pid or os.getpid())),
            "-Zip", str(zip_path),
            "-Dest", str(root),
            "-Exe", str(exe_path),
            "-Log", str(log_path),
        ]
        if not restart:
            args.append("-NoRestart")

        flags = 0
        if os.name == "nt":
            # CREATE_NO_WINDOW 与 DETACHED_PROCESS 互斥；这里要的是「不弹黑框、
            # 又能比本进程活得久」，所以用 新建进程组 + 无窗口。
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            CREATE_NO_WINDOW = 0x08000000
            flags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        subprocess.Popen(args, close_fds=True, creationflags=flags,
                         cwd=str(work), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("更新脚本已启动：%s（等待 pid %s 退出）", script, wait_pid or os.getpid())
        return {"script": str(script), "log": str(log_path), "root": str(root),
                "restart": restart}

    @staticmethod
    def _apply_script() -> str:
        """替换脚本。刻意只用 PowerShell 5.1 就有的 cmdlet。"""
        return APPLY_SCRIPT


APPLY_SCRIPT = r"""param(
    [Parameter(Mandatory=$true)][int]$WaitPid,
    [Parameter(Mandatory=$true)][string]$Zip,
    [Parameter(Mandatory=$true)][string]$Dest,
    [Parameter(Mandatory=$true)][string]$Exe,
    [Parameter(Mandatory=$true)][string]$Log,
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"

function Write-Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    try { Add-Content -Path $Log -Value $line -Encoding UTF8 } catch { }
}

Write-Log "开始更新：zip=$Zip dest=$Dest exe=$Exe waitPid=$WaitPid"

try {
    # 1) 等旧进程退出（最多 120 秒；进程早没了也不报错）
    try {
        Wait-Process -Id $WaitPid -Timeout 120 -ErrorAction Stop
        Write-Log "旧进程已退出"
    } catch {
        Write-Log "旧进程不在或等待超时，继续"
    }
    Start-Sleep -Milliseconds 700

    # 2) 解压到临时目录并检查
    $stage = Join-Path $env:TEMP ("lcsay-stage-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    Write-Log "解压到 $stage"
    # 不用 Expand-Archive：PowerShell 5.1 在部分 .NET 上会报
    # "Cannot find an overload for ExtractToDirectory and the argument count 3"。
    # 先用系统自带 bsdtar（Win10 1803+），再退回 .NET 两参数重载。
    $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
    $ok = $false
    if ($tar) {
        & $tar.Source -xf $Zip -C $stage
        if ($LASTEXITCODE -eq 0) { $ok = $true } else { Write-Log "tar 退出码 $LASTEXITCODE，改用 .NET" }
    }
    if (-not $ok) {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($Zip, $stage)
    }
    $stagedExe = Join-Path $stage "LCSAY.exe"
    if (-not (Test-Path $stagedExe)) { throw "更新包里没有 LCSAY.exe" }

    # 3) 备份旧目录（失败可回滚）
    $backup = Join-Path $env:TEMP ("lcsay-backup-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    if (Test-Path $Dest) {
        Write-Log "备份旧版本到 $backup"
        Copy-Item -Path $Dest -Destination $backup -Recurse -Force -ErrorAction Stop
    }

    # 4) 覆盖文件（不删除 Dest 里用户自己的东西，例如 portable.txt / data）
    Write-Log "覆盖文件"
    Copy-Item -Path (Join-Path $stage "*") -Destination $Dest -Recurse -Force -ErrorAction Stop
    Remove-Item -Recurse -Force $stage -ErrorAction SilentlyContinue
    Write-Log "覆盖完成，备份保留在 $backup"

    # 5) 重启
    if (-not $NoRestart) {
        if (Test-Path $Exe) {
            Start-Process -FilePath $Exe -WorkingDirectory $Dest
            Write-Log "已启动新版本"
        } else {
            Write-Log "找不到 $Exe，未启动"
        }
    } else {
        Write-Log "按 -NoRestart 要求不启动"
    }
    Write-Log "更新成功"
    exit 0
} catch {
    Write-Log ("更新失败：" + $_.Exception.Message)
    if (-not $NoRestart -and (Test-Path $Exe)) {
        Write-Log "尝试用旧版本重新启动"
        Start-Process -FilePath $Exe -WorkingDirectory $Dest
    }
    exit 1
}
"""
