"""应用内更新：查 GitHub Release → 下载 → 校验 → 替换自身 → 重启。

三个现实约束决定了这个模块的形状：

1. **正在运行的 exe 不能被覆盖**（Windows 会锁文件）。所以替换动作交给一个
   独立 PowerShell 脚本：它先等本进程退出，再覆盖安装目录，最后把新 exe 拉起来。
   本进程只负责把脚本**渲染成 `-EncodedCommand` 命令行**、detach 启动它、然后退出。
   脚本不落盘：落盘方案在「写文件」与「拉起来」之间留着一个可被同机进程替换的窗口
   （详见 `WORK_PREFIX` 那段注释）。

2. **私有仓库需要凭据**。GitHub 的 Release API 对私有仓库要 token；
   下载资产也要带 token 打 API（`browser_download_url` 不接受 Authorization）。
   所以这里两条路都支持：
     * 仓库是 public（或单独开了个 public 的 release 仓库）→ token 留空即可；
     * 仓库是 private → 给一个 fine-grained PAT（只需 Contents: read），
       存在设置里或环境变量 `LCSAY_GITHUB_TOKEN`。
   token 只用于 api.github.com 与 release 资产下载，不会进日志。

3. **必须校验**。下载完对 `SHA256SUMS.txt` 比哈希，解压前检查路径穿越，
   替换前把旧目录备份一份。任何一步失败都保留旧版本可继续用。

4. **代理全优先，锚是签名。** 字节流（zip）和 release JSON 都可以先走前缀式镜像
   `https://v4.gh-proxy.org/` → `https://gh-proxy.com/` → 直连 —— 国内 `github.com`
   基本不通，这是唯一能用的形状。真正的信任锚是 `SHA256SUMS.txt.sig`：出包时用
   **离机私钥（Ed25519 + ML-DSA-87 双签名）**签 `SHA256SUMS.txt`，公钥编在 `TRUSTED_KEYS` 里。
   签名验不过、或压根没有签名，就拒绝安装（`require_signature=True`）。所以镜像能决定的
   只有「下载快慢」，决定不了「装的是不是原包」。查版本 JSON 因此也回到代理优先。

5. **无签名的发布默认不自动安装**：只打开下载页。想自动装老的无签名包必须显式
   `update_allow_unsigned` / `LCSAY_UPDATE_ALLOW_UNSIGNED=1`，且 JSON 来自官方直连
   （`trusted=True`）或另外信任代理（`can_auto_install()`）。有签名的发布一律验签，
   且签名必须覆盖这个 zip 与它的版本（`verify()`）。校验策略只在 `verify_package()` 一处。

6. **自家入口（lcsay.lamacoco.live）排在最前，只管「查」和「校验文件」。** 查版本 JSON、
   SHA256SUMS.txt、.sig 先问自家的 Cloudflare Worker（它只是 GitHub 的搬运工，信任锚仍是
   签名，所以它被拿下也投不了毒），挂了再回到 v4 → gh-proxy → 直连。大文件 zip 不走它
   （不占自家带宽），在 v4、gh-proxy、直连之间测速挑，见 `download()`。
   Worker 只累加「日期 × 版本号」的计数。

7. **所有读取都有硬上限。** release JSON、SHA256SUMS、.sig 是有界读；zip 以 JSON 里声明的
   `asset.size` 为上限（并且 `asset.size` 本身不得超过 `MAX_PACKAGE_BYTES`），流超过声明
   就中止并换线路。否则被代理喂「无穷数据」会把磁盘打满（TUF 的 endless data attack）。

   前缀式 = `镜像 + 完整原 URL`；两个镜像实测都能透传 api.github.com 与 Range（206）。
   `Authorization` 只发 GitHub 官方域名：镜像转发的是 `github.com/...` 静态路径，
   本来不吃 token，发过去只会白送。

   注意 urllib 会自带系统代理（Windows 读 WinINET）：装了 Clash 之类时「直连」
   其实也走本机代理，实测 1.84 MB/s；同样的机器走 v4 是 18.5 MB/s。
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import mldsa

from . import __version__, ed25519
from .downloader import UnsafeArchive, validate_zip
from .paths import is_appimage, is_onefile
from .update_keys import TRUSTED_KEYS

log = logging.getLogger("update")

API_ROOT = "https://api.github.com"
DEFAULT_REPO = "lco117/LCSAY"
TOKEN_ENV = "LCSAY_GITHUB_TOKEN"
ZIP_PATTERN = re.compile(r"LCSAY-.*-win64\.zip$", re.I)
SUMS_NAME = "SHA256SUMS.txt"
USER_AGENT = f"LCSAY/{__version__} (+https://github.com/{DEFAULT_REPO})"
ALLOWED_HOSTS = ("api.github.com", "github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com", "codeload.github.com")

#: 线路表：查版本时按这个顺序试；下载安装包前会测速重排。
#: 本机 2026-12 实测（同一 zip，5 MiB Range）：
#:   v4.gh-proxy.org   3.35 MB/s   ← 首选
#:   gh-proxy.com      0.26 MB/s
#:   直连 github.com   0 字节 / 12s 超时
#:   api.github.com    JSON 1.0s 可用，资产流 2.4 KB/s（没意义）
DEFAULT_MIRRORS = ("https://v4.gh-proxy.org/", "https://gh-proxy.com/")
MIRROR_ENV = "LCSAY_UPDATE_MIRROR"
MIRROR_OFF = ("none", "off", "direct", "0")
#: 明确信任代理时才会把镜像返回的 release JSON 当校验锚（默认关）
TRUST_PROXY_ENV = "LCSAY_UPDATE_TRUST_PROXY"
#: 允许自动安装**没有签名**的发布（只为 v1.1.0 及更早那批老包）。默认关：签名是唯一
#: 不依赖服务器的锚，默认放开等于 GitHub 账号/CI 被盗时攻击者发个无签名发布就能推给所有人。
ALLOW_UNSIGNED_ENV = "LCSAY_UPDATE_ALLOW_UNSIGNED"

#: 自家入口：Cloudflare Worker，反代 GitHub 的 release JSON 与小文件，并按「日期 × 版本」计数。
#: LCSAY_UPDATE_HOME 或设置里的 update_home 可覆盖；填 none/off/direct/0 关闭。
HOME_DEFAULT = "https://lcsay.lamacoco.live"
HOME_ENV = "LCSAY_UPDATE_HOME"

#: 下载前几条线路同时试下开头这么多，按速度排序
PROBE_BYTES = 1024 * 1024
PROBE_SECONDS = 5.0
#: 下载中连续这么久平均速度低于下限就换下一条
SLOW_SECONDS = 10.0
SLOW_BYTES_PER_SECOND = 100 * 1024

#: 读取上限（endless data）：zip 另以 JSON 声明的 asset.size 为准，且不得超过这个值
MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_SMALL_ASSET_BYTES = 64 * 1024        # SHA256SUMS.txt 与 .sig
MAX_NOTES_BYTES = 20 * 1024              # 单个版本的更新说明
#: 更新包解压后的上限与条目数（zip bomb / 条目轰炸）；包本身另受 MAX_PACKAGE_BYTES 限制
MAX_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024
MAX_ZIP_ENTRIES = 50_000
#: 替换脚本等旧进程退出的秒数；超时就放弃更新（不再硬覆盖还在被使用的文件）
APPLY_WAIT_SECONDS = 120
#: 新版本拉起后，这么多秒内主窗口没出来（写不出「已启动」）就还原旧版本。
#: 比「崩了」宽一些：杀毒软件头一次扫新文件、机械硬盘冷启动都可能慢，别因此误伤。
WATCH_SECONDS = 90
#: 试跑最多等多久。1.6.1 那种缺模块的包会弹出「Unhandled exception」对话框并一直挂着，
#: 所以到点还没起到界面也算失败（宁可回退，也别放过一个起不来的版本）。
APPLY_PROBE_SECONDS = 60

#: 分离签名文件名（作为 release 资产一起上传）
SIG_NAME = "SHA256SUMS.txt.sig"
SIG_FORMAT = "lcsay-sig-v2"
#: ML-DSA 的上下文串：把签名绑定在「lcsay 更新校验和」这个用途上
SIG_CONTEXT = b"lcsay-update-v2"
#: 写在 SHA256SUMS.txt 里的版本行（随校验和一起被签名）：`# lcsay-version: 1.2.0`。
#: 没有它，攻击者能拿「旧版本的合法 sums + sig」配上伪造的新 tag 做回滚/替换。
VERSION_LINE = "# lcsay-version:"

#: 写在 SHA256SUMS.txt 里的吊销行（随校验和一起被签名）：`# lcsay-revoke: 0f805c0f`。
#: 主钥匙泄露/丢失时，用备用钥匙签一个新版本，并在里面吊销主钥匙：客户端验过签名后把它记进
#: 本机状态，之后主钥匙签的任何东西（包括攻击者拿泄露的私钥签的「新版」）一律拒绝。
REVOKE_LINE = "# lcsay-revoke:"

#: 写死在代码里的吊销名单：以后发版时把已作废的 keyid 加进来，新安装/新版本直接不信任它们
#: （不需要等客户端先收到一个带吊销行的更新）。
REVOKED_KEYS: frozenset[str] = frozenset()


# ------------------------------------------------ 私有临时目录（脚本不落盘）
#: 更新会话的临时目录前缀，目录名由 `mkdtemp()` 随机生成。
#:
#: 以前用的是固定的 `%TEMP%/lcsay-update` + 固定文件名（`apply.ps1`、`apply.log`，
#: 连 zip 的名字都由 tag 决定）。`%TEMP%` 对同机同用户（ACL 配坏时甚至其他用户）可写，
#: 于是「写好脚本」到「Popen 拉起它」之间，别人可以把 `apply.ps1` 换成自己的脚本，
#: 我们负责执行 —— 带着本用户权限与 ExecutionPolicy Bypass。三条路一起堵：
#:   1. 替换脚本不再落盘，整段脚本以 `-EncodedCommand`（UTF-16LE + base64）走命令行；
#:   2. 工作目录、日志、zip 一律落在本次调用独有的随机目录里，预埋的路径没有效果；
#:   3. 包名只取 basename，Release 里写 `../../x` 也出不了工作目录。
WORK_PREFIX = "lcsay-update-"


def private_work_dir() -> Path:
    """新建一个本次调用独占、名字不可预测的临时目录。

    `mkdtemp()` 用系统随机源取名并**原子** `mkdir`：名字撞了就换一个，不复用已存在
    的路径。所以「提前建好同名目录/文件，让更新器往里面写」这个手法在这里不成立。
    """
    try:
        return Path(tempfile.mkdtemp(prefix=WORK_PREFIX))
    except OSError as exc:
        # %TEMP% 被策略关掉 / 盘满 / 只读：转成调用方认识的错误，别把裸 OSError
        # 抛到 CLI（那边只 catch UpdateError，会变成 traceback）
        raise UpdateError(f"无法创建更新用临时目录（%TEMP% 不可写？）：{exc}") from exc


def sweep_stale_work_dirs(keep_seconds: float = 7 * 24 * 3600.0,
                          base: Path | None = None) -> int:
    """清掉以前留下的更新工作目录（里面通常只剩一份 apply.log），返回删掉几个。

    只按 mtime 判断，且只动自己前缀的目录：一次更新是秒级的，正在跑的那个不会被误删。
    """
    root = Path(base or tempfile.gettempdir())
    try:
        candidates = list(root.glob(WORK_PREFIX + "*"))
    except OSError:
        return 0
    cutoff = time.time() - keep_seconds
    removed = 0
    for entry in candidates:
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


#: 更新时被别的程序占着、只能先改名让位的旧文件：`msvcp140.dll.lcsay-old-1a2b3c4d`。
ASIDE_MARK = ".lcsay-old-"


def sweep_replaced_files(root: Path | None) -> int:
    """删掉以前更新时改名让位的旧文件（见 `ASIDE_MARK`），返回删掉几个。还被占着的下次再说。"""
    if root is None:
        return 0
    removed = 0
    for folder in (root, root / "_internal"):
        try:
            found = list((folder.rglob if folder != root else folder.glob)(f"*{ASIDE_MARK}*"))
        except OSError:
            continue
        for entry in found:
            try:
                entry.unlink()
                removed += 1
            except OSError:
                continue
    return removed


@contextmanager
def _system_dll_search(root: Path) -> Iterator[dict[str, str]]:
    """让这期间启动的子进程不从安装目录里找 DLL；给出子进程该用的环境变量。

    打包后的启动器会 `SetDllDirectory(_internal)`，子进程会继承；PySide6 的启动钩子还把
    `_internal` 加进 PATH。替换脚本的 powershell 里只要有谁（比如杀毒软件的组件）要用
    msvcp140.dll，就会加载到安装目录里那一份，然后脚本自己覆盖不了它。
    """
    env = dict(os.environ)
    inside = os.path.normcase(str(root))
    kept = []
    for item in env.get("PATH", "").split(os.pathsep):
        norm = os.path.normcase(os.path.normpath(item)) if item else ""
        if norm and norm != inside and not norm.startswith(inside + os.sep):
            kept.append(item)
    env["PATH"] = os.pathsep.join(kept)
    if sys.platform != "win32":
        yield env
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_unicode_buffer(32768)
    before = buffer.value if kernel32.GetDllDirectoryW(len(buffer), buffer) else None
    kernel32.SetDllDirectoryW(None)
    try:
        yield env
    finally:
        if before:
            kernel32.SetDllDirectoryW(ctypes.c_wchar_p(before))


def _is_our_download(path: Path | str) -> bool:
    """这个 zip 是不是我们自己下到私有工作目录里的（是的话可以放心删）。"""
    try:
        candidate = Path(path)
        return candidate.is_file() and candidate.parent.name.startswith(WORK_PREFIX)
    except OSError:
        return False


def _ps_quote(value: Path | str) -> str:
    """PowerShell 单引号字面量：`'` 双写，不做 `$` 展开。

    参数现在内联进脚本（不再走 `-File ... -WaitPid ...` 的参数绑定），
    路径里的特殊字符由这里负责。
    """
    return "'" + str(value).replace("'", "''") + "'"


def render_apply_script(wait_pid: int, zip_path: Path | str, dest: Path | str,
                        exe: Path | str, log_path: Path | str,
                        restart: bool = True, cleanup_zip: bool = False,
                        result_path: Path | str = "",
                        wait_seconds: int = APPLY_WAIT_SECONDS,
                        new_version: str = "", data_dir: Path | str = "",
                        probe: bool = False, watch_seconds: int = 0,
                        probe_seconds: int = APPLY_PROBE_SECONDS) -> str:
    """把「参数」内联进 `APPLY_SCRIPT`，返回可直接交给 `-EncodedCommand` 的脚本。"""
    replacements = {
        "__WAIT_PID__": str(int(wait_pid)),
        "__WAIT_SECS__": str(max(1, int(wait_seconds))),
        "__RESULT__": _ps_quote(result_path),
        "__ZIP__": _ps_quote(zip_path),
        "__DEST__": _ps_quote(dest),
        "__EXE__": _ps_quote(exe),
        "__LOG__": _ps_quote(log_path),
        "__NO_RESTART__": "$false" if restart else "$true",
        "__CLEANUP__": "$true" if cleanup_zip else "$false",
        "__NEW_VERSION__": _ps_quote(new_version),
        "__DATA__": _ps_quote(data_dir),
        "__PROBE__": "$true" if probe else "$false",
        "__WATCH_SECS__": str(max(0, int(watch_seconds))),
        "__ASIDE__": ASIDE_MARK,
        "__PROBE_SECS__": str(max(1, int(probe_seconds))),
    }
    script = APPLY_SCRIPT
    for token, value in replacements.items():
        script = script.replace(token, value)
    return _strip_comments(script)


def _strip_comments(script: str) -> str:
    """去掉整行注释、空行和行首缩进：脚本走 `-EncodedCommand`，命令行总长上限 32767 个字符，
    base64(UTF-16) 会把长度放大到约 2.7 倍，注释留着就逼近上限。脚本里没有 here-string，
    整行以 `#` 开头的一定是注释。"""
    kept = [line.lstrip() for line in script.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    return "\n".join(kept) + "\n"


def encode_command(script: str) -> str:
    """`-EncodedCommand` 要的是 UTF-16LE 的 base64（PowerShell 自己反解）。

    这条路顺手解决了编码问题：以前必须给 .ps1 加 BOM，否则 PowerShell 5.1 按 ANSI 读、
    中文全变乱码；现在字节在命令行里，不经过文件编码。
    """
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


# ---------------------------------------------------------------- 检查节流
def _state_path() -> Path:
    from .paths import data_dir

    return data_dir() / "update-state.json"


def load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


#: 状态文件的读-改-写要整体串行：自动检查、手动检查、「跳过此版本」会从不同线程同时写，
#: 不加锁就是后写的覆盖先写的（丢更新）。
_STATE_LOCK = threading.Lock()


def save_state(**changes) -> dict:
    """合并写入状态文件：加锁 + 先写临时文件再 `os.replace`，读到的永远是完整的旧版或新版。"""
    with _STATE_LOCK:
        state = load_state()
        state.update(changes)
        path = _state_path()
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            log.info("写更新状态失败：%s", exc)
            try:
                tmp.unlink()
            except OSError:
                pass
    return state


def version_from_package_name(name: str) -> str:
    """`LCSAY-1.6.2-win64.zip` → `1.6.2`；认不出来给空串。"""
    match = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3})", name)
    return match.group(1) if match else ""


def bad_versions() -> set[str]:
    """在这台电脑上没能正常启动、已自动回退过的版本（不带 v）：自动更新不再提供它们。"""
    raw = load_state().get("bad_versions")
    return {str(v) for v in raw} if isinstance(raw, list) else set()


def mark_bad_version(version: str) -> None:
    version = version.lstrip("vV")
    if not version:
        return
    save_state(bad_versions=sorted(bad_versions() | {version}))


def backup_user_data() -> Path | None:
    """更新前把历史库和配置备份一份（只留最近一份）：万一新版本改坏了数据，还有得救。

    历史库用 sqlite 的在线备份接口，库正在被写也能拿到一致的副本；录音文件不复制
    （太大，而且新版本不会去动它们）。返回备份目录，失败返回 None。
    """
    import sqlite3

    from .history_store import history_dir
    from .paths import config_path, data_dir

    target = data_dir() / "update-backup"
    try:
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        config = config_path()
        if config.is_file():
            shutil.copy2(config, target / config.name)
        db = history_dir() / "history.db"
        if db.is_file():
            src = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10.0)
            try:
                dst = sqlite3.connect(str(target / "history.db"))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
        (target / "version.txt").write_text(__version__, encoding="utf-8")
    except (OSError, sqlite3.Error) as exc:
        log.warning("更新前备份数据失败（不影响更新）：%s", exc)
        return None
    return target


def update_result_path() -> Path:
    """替换脚本把「这次更新成没成」写在这里，下次启动时读出来告诉用户。"""
    from .paths import data_dir

    return data_dir() / "update-result.json"


def consume_update_result() -> dict | None:
    """读出并删除上一次替换脚本留下的结果；没有（或坏了）返回 None。

    脚本是在本进程之外跑的，失败时用户看到的只是「更新完又是旧版本」。
    这份结果文件让下次启动能说清楚：失败了、为什么、旧版本是否已还原。
    """
    path = update_result_path()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    try:
        path.unlink()
    except OSError:
        pass
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def is_due(interval_hours: float = 24.0, key: str = "last_check_ts") -> bool:
    """状态文件里 key 记的那个时刻，距现在是否够久了。"""
    last = float(load_state().get(key) or 0)
    return (time.time() - last) >= interval_hours * 3600


class UpdateError(RuntimeError):
    pass


class _Cancelled(UpdateError):
    """用户点了取消：换线路也没意义，直接上抛。"""


class _Slow(UpdateError):
    """这条线路太慢：换下一条，已下的部分留着续传。"""


class _Oversize(UpdateError):
    """这条线路给的字节比发布声明的多：丢掉半截包，换线路。"""


def _read_capped(resp, cap: int, what: str = "响应") -> bytes:
    """读 resp，最多 cap 字节；超出直接抛错，不把剩下的读进内存或写进磁盘。"""
    out = bytearray()
    while True:
        chunk = resp.read(64 * 1024)
        if not chunk:
            return bytes(out)
        out += chunk
        if len(out) > cap:
            raise UpdateError(f"{what}超过 {cap} 字节上限：拒绝继续读取")


def _as_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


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


def signed_version(sums_text: str | bytes | None) -> str:
    """取 SHA256SUMS.txt 里被签名的版本行；没有返回空串。"""
    if isinstance(sums_text, bytes):
        sums_text = sums_text.decode("utf-8", "replace")
    for raw in (sums_text or "").splitlines():
        line = raw.strip()
        if line.lower().startswith(VERSION_LINE):
            return line[len(VERSION_LINE):].strip()
    return ""


def same_version(left: str, right: str) -> bool:
    """两个版本串是否同一版（忽略 v 前缀与尾部 .0；解析不出来一律算不同）。"""
    a, b = parse_version(left), parse_version(right)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) == b + (0,) * (width - len(b))


# ---------------------------------------------------------------- 数据结构
@dataclass
class Asset:
    name: str
    size: int
    api_url: str
    browser_url: str = ""
    digest: str = ""        # "sha256:<hex>"，GitHub asset JSON 自带，与下载线路无关

    @property
    def sha256(self) -> str:
        value = (self.digest or "").strip().lower()
        return value.split(":", 1)[1] if value.startswith("sha256:") else ""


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
    sig_asset: Asset | None = None      # SHA256SUMS.txt.sig（Ed25519 分离签名）
    route: str = ""           # 实际命中的线路（镜像域名 / 「直连 host」）
    trusted: bool = False     # JSON 是否来自官方域名：False = 只能发现，不能当校验锚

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
            "digest": bool(self.zip_asset and self.zip_asset.sha256),
            "signed": self.sig_asset is not None,
            "route": self.route,
            "trusted": self.trusted,
        }


@dataclass
class ReleaseNote:
    """一个版本的更新说明（来自本站 /api/v1/releases，或退回当前 release 的 body）。"""

    tag: str
    name: str
    published_at: str
    body: str

    @property
    def date(self) -> str:
        return (self.published_at or "")[:10]


@dataclass
class DownloadProgress:
    done: int = 0
    total: int = 0
    phase: str = "idle"       # idle | connecting | downloading | verifying | staged | error
    message: str = ""
    error: str = ""
    route: str = ""           # 当前线路：v4.gh-proxy.org / 直连 api.github.com

    @property
    def percent(self) -> float:
        return (self.done * 100.0 / self.total) if self.total else 0.0

    def to_dict(self) -> dict:
        return {"done": self.done, "total": self.total, "percent": round(self.percent, 1),
                "phase": self.phase, "message": self.message, "error": self.error,
                "route": self.route}


# ---------------------------------------------------------------- 签名
def _norm_keyid(value: object) -> str:
    return str(value or "").strip().lower()


def revoked_keyids() -> frozenset[str]:
    """已知被吊销的 keyid：代码里写死的 + 本机状态里记下的（收到过带吊销行的签名更新）。"""
    state = load_state().get("revoked_keys")
    learned = {_norm_keyid(k) for k in state} if isinstance(state, list) else set()
    return frozenset({_norm_keyid(k) for k in REVOKED_KEYS} | learned) - {""}


def parse_revocations(sums_text: str | bytes | None) -> list[str]:
    """取 SHA256SUMS.txt 里的吊销行（只认 8 位十六进制 keyid，去重保序）。"""
    if isinstance(sums_text, bytes):
        sums_text = sums_text.decode("utf-8", "replace")
    out: list[str] = []
    for raw in (sums_text or "").splitlines():
        line = raw.strip()
        if not line.lower().startswith(REVOKE_LINE):
            continue
        keyid = _norm_keyid(line[len(REVOKE_LINE):])
        if re.fullmatch(r"[0-9a-f]{8}", keyid) and keyid not in out:
            out.append(keyid)
    return out


def apply_revocations(sums_bytes: bytes, signer_keyid: str) -> list[str]:
    """签名已验过：把这份校验和里的吊销行记进本机状态，返回新增的 keyid。

    规则（防止吊销机制自己变成攻击面）：
    - 只有**未被吊销**的钥匙签的校验和才会走到这里（`verify_sums_signature` 先拒了被吊销的）；
    - 一把钥匙不能吊销**它自己**（否则签错一个版本就把自己锁死、后面谁也发不了新版）；
    - 已记下的永不撤销：回放一份旧的、不带吊销行的合法校验和，不会让被吊销的钥匙「复活」。
    """
    signer = _norm_keyid(signer_keyid)
    known = revoked_keyids()
    added = [k for k in parse_revocations(sums_bytes) if k != signer and k not in known]
    if added:
        merged = sorted(known | set(added))
        save_state(revoked_keys=merged)
        log.warning("签名更新吊销了这些钥匙：%s（签名者 %s）", ", ".join(added), signer)
    return added


def keyid_of(ed_public: bytes, mldsa_public: bytes) -> str:
    """一组钥匙（两把公钥）的短标识。只用来挑钥匙，不承担任何安全判断。"""
    return hashlib.sha256(ed_public + mldsa_public).hexdigest()[:8]


def load_trusted_keys(
        keys: dict[str, tuple[str, str]] | None = None) -> dict[str, tuple[bytes, bytes]]:
    source = TRUSTED_KEYS if keys is None else keys
    out: dict[str, tuple[bytes, bytes]] = {}
    for keyid, value in (source or {}).items():
        try:
            ed_public, mldsa_public = (base64.b64decode(str(part), validate=True)
                                       for part in value)
        except (ValueError, TypeError):
            continue
        out[_norm_keyid(keyid)] = (ed_public, mldsa_public)
    return out


def _parse_signature(sig_text: str) -> tuple[str, bytes, bytes]:
    """拆 `.sig` 文本 → (keyid, Ed25519 签名, ML-DSA-87 签名)。缺任何一项都拒绝。"""
    lines = [line.strip() for line in (sig_text or "").splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if not lines or lines[0] != SIG_FORMAT:
        raise UpdateError(f"{SIG_NAME} 的格式不认识（需要 {SIG_FORMAT}）")
    fields: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        name = name.strip().lower()
        if not sep or name in fields:
            raise UpdateError(f"{SIG_NAME} 有无法识别或重复的行")
        fields[name] = value.strip()
    signatures: list[bytes] = []
    for name in ("ed25519", "mldsa87"):
        try:
            data = base64.b64decode(fields.get(name, ""), validate=True)
        except ValueError:
            raise UpdateError(f"{SIG_NAME} 的 {name} 签名不是合法 base64") from None
        if not data:
            raise UpdateError(f"{SIG_NAME} 里没有 {name} 签名")
        signatures.append(data)
    keyid = _norm_keyid(fields.get("keyid"))
    if not keyid:
        raise UpdateError(f"{SIG_NAME} 里没有 keyid 行")
    return keyid, signatures[0], signatures[1]


def _mldsa_ok(payload: bytes, signature: bytes, public: bytes) -> bool:
    try:
        mldsa.VerificationKey(public, parameters=mldsa.ParameterSet.ML_DSA_87).verify(
            signature, payload, context=SIG_CONTEXT)
    except (mldsa.VerificationError, ValueError):
        return False
    return True


def verify_sums_signature(sums_bytes: bytes, sig_text: str,
                          keys: dict[str, tuple[str, str]] | None = None,
                          revoked: frozenset[str] | set[str] | None = None) -> str:
    """验 `SHA256SUMS.txt` 的分离签名，返回命中的 keyid。

    Ed25519 与 ML-DSA-87（后量子）**两个签名都过**才算数：任一算法单独被攻破，
    都伪造不出可安装的更新。失败一律抛 UpdateError。
    这是整条更新链上唯一一个「不依赖任何服务器」的判断。
    """
    keyid, ed_signature, mldsa_signature = _parse_signature(sig_text)
    trusted = load_trusted_keys(keys)
    if not trusted:
        raise UpdateError("内置公钥表是空的（TRUSTED_KEYS）")
    dead = revoked_keyids() if revoked is None else frozenset(_norm_keyid(k) for k in revoked)
    if keyid in dead:
        raise UpdateError(f"签名用的钥匙 {keyid} 已被吊销：拒绝（用备用钥匙签的版本才可信）")
    if all(k in dead for k in trusted):
        raise UpdateError("内置公钥全部被吊销了：无法验证任何更新")
    if keyid not in trusted:
        raise UpdateError(f"签名用的 keyid {keyid} 不在内置公钥表里（换过 key？）")
    ed_public, mldsa_public = trusted[keyid]
    if not (ed25519.verify(sums_bytes, ed_signature, ed_public)
            and _mldsa_ok(sums_bytes, mldsa_signature, mldsa_public)):
        raise UpdateError("SHA256SUMS.txt 签名验不过：包或校验和被改过")
    return keyid


# ---------------------------------------------------------------- 主类
class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """重定向也要过白名单，并且不把凭据带出原主机。

    `urllib` 默认会无条件跟随 302，而且把 `Authorization` 原样复制到新请求 ——
    于是只在**第一跳**校验域名（`_assert_allowed`）形同虚设：被劫持的跳转可以把客户端带去
    任意主机、降级到 http，还会连同 token 一起发过去。这里每一跳都重新校验
    （https + GitHub 官方域名 + 已登记的镜像/自家入口），跨主机时剥掉凭据类请求头。
    校验失败抛 `UpdateError`，调用方当作「这条线路不行」换下一条。
    """

    #: 换主机时必须丢掉的请求头
    _CREDENTIAL_HEADERS = ("Authorization", "Proxy-Authorization", "Cookie")

    def __init__(self, allowed_prefixes: tuple[str, ...] = ()) -> None:
        self._prefixes = tuple(allowed_prefixes)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        Updater._assert_allowed(newurl, self._prefixes)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old_host = (urlparse(req.full_url).hostname or "").lower()
            new_host = (urlparse(newurl).hostname or "").lower()
            if old_host != new_host:
                for name in self._CREDENTIAL_HEADERS:
                    new.remove_header(name)
        return new


class Updater:
    """一次更新会话：check() → download() → verify() → apply()。"""

    def __init__(self, settings, current_version: str | None = None) -> None:
        # settings 可以是对象，也可以是返回 Settings 的 callable（界面里配置会被整体替换）
        self._settings = settings
        self.current_version = current_version or __version__
        self.last_route = ""        # 最近一次成功的绝对 URL
        self.last_sums_route = ""
        self.no_drafts_listed = False   # 最近一次查的是测试通道，但一个草稿都没列出来
        self._check_kind = ""       # "auto" | "manual" | "poll"：只发给自家入口，poll 不计数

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

    @property
    def mirrors(self) -> list[str]:
        """前缀式镜像，按优先级。update_mirror / LCSAY_UPDATE_MIRROR 覆盖。

        空串 → DEFAULT_MIRRORS（代理优先是默认行为）；
        "none"/"off"/"direct"/"0" → 只用直连；
        其它值 → 当前缀用（逗号或空格分隔多个）。
        """
        raw = (os.environ.get(MIRROR_ENV)
               or getattr(self.settings(), "update_mirror", "") or "").strip()
        if raw.lower() in MIRROR_OFF:
            return []
        items = (raw or " ".join(DEFAULT_MIRRORS)).replace(",", " ").split()
        out: list[str] = []
        for item in items:
            item = item.strip()
            if not item.startswith("https://"):
                continue
            out.append(item if item.endswith("/") else item + "/")
        return out

    @property
    def home(self) -> str:
        """自家入口的根（不带末尾斜杠）；关闭、非 https、或用了别的仓库时返回空串。

        Worker 只反代 lco117/LCSAY 一个仓库，所以换了 update_repo 就不走它。
        """
        raw = (os.environ.get(HOME_ENV)
               or getattr(self.settings(), "update_home", "") or "").strip()
        if raw.lower() in MIRROR_OFF:
            return ""
        raw = raw or HOME_DEFAULT
        if not raw.startswith("https://"):
            return ""
        if self.repo.lower() != DEFAULT_REPO.lower():
            return ""
        return raw.rstrip("/")

    def _prefixes(self) -> tuple[str, ...]:
        """允许访问的非 GitHub 前缀：登记过的镜像 + 自家入口。"""
        out = list(self.mirrors)
        if self.home:
            out.append(self.home + "/")
        return tuple(out)

    def _opener(self) -> urllib.request.OpenerDirector:
        """所有更新相关请求共用的 opener：跟随重定向，但每一跳都过白名单。"""
        return urllib.request.build_opener(_GuardedRedirect(self._prefixes()))

    def _is_home(self, url: str) -> bool:
        home = self.home
        return bool(home) and url.startswith(home + "/")

    @staticmethod
    def _is_github(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == item or host.endswith("." + item) for item in ALLOWED_HOSTS)

    def _routes(self, url: str) -> list[str]:
        """同一个 URL 的候选线路：镜像前缀在前，直连垫底。"""
        seen: set[str] = set()
        unique: list[str] = []
        for item in [prefix + url for prefix in self.mirrors] + [url]:
            if item not in seen:
                seen.add(item)
                unique.append(item)
        return unique

    def _route_label(self, url: str) -> str:
        if not url:
            return ""
        host = (urlparse(url).hostname or "").lower()
        return f"直连 {host}" if self._is_github(url) else (host or "镜像")

    @staticmethod
    def _truthy(raw) -> bool:
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return bool(raw)

    @property
    def allow_unsigned(self) -> bool:
        """是否显式允许自动安装无签名发布（环境变量优先于设置，默认关）。"""
        env = (os.environ.get(ALLOW_UNSIGNED_ENV) or "").strip()
        if env:
            return self._truthy(env)
        return self._truthy(getattr(self.settings(), "update_allow_unsigned", False))

    def can_auto_install(self, info: ReleaseInfo) -> bool:
        """能不能自动替换安装目录。

        1. Release 里有 `SHA256SUMS.txt.sig` → 能验签，JSON 走代理也无所谓（正常路径）；
        2. 没有签名 → 默认**不行**（只给下载页）。显式打开 `update_allow_unsigned` /
           `LCSAY_UPDATE_ALLOW_UNSIGNED=1` 后才允许，且 JSON 要么是官方直连拿到的
           （`info.trusted`），要么用户另外明确信任代理（`update_trust_proxy`）。
        """
        if is_onefile() or is_appimage():       # 没有可以原地覆盖的安装目录
            return False
        if info.sig_asset is not None:
            return True
        if not self.allow_unsigned:
            return False
        if info.trusted:
            return True
        return self._truthy(os.environ.get(TRUST_PROXY_ENV)
                            or getattr(self.settings(), "update_trust_proxy", False))

    def signature_required(self, info: ReleaseInfo) -> bool:
        """这个发布装之前是否必须验签：只有「显式放行的无签名发布」才可以不验。"""
        return not (info.sig_asset is None and self.can_auto_install(info))

    def verify_package(self, info: ReleaseInfo, zip_path: Path) -> bool:
        """取校验和与签名并校验已下载的 zip —— GUI 与 CLI 共用的**唯一**校验入口。

        签名/版本绑定/无签名放行这些策略都收在这里，调用方不再各自拼 `verify()` 的参数
        （此前两处各抄一份，改一处漏一处就是安全洞）。
        """
        sums = self.fetch_sums(info)
        sig = self.fetch_signature(info)
        digest = info.zip_asset.sha256 if info.zip_asset else ""
        if info.sig_asset is None:
            log.warning("%s 没有签名，按显式放行的无签名发布处理", info.tag)
        return self.verify(
            zip_path, sums, expected_sha256=digest, sig_text=sig,
            require_signature=self.signature_required(info), expected_tag=info.tag)

    def _headers(self, accept: str = "application/vnd.github+json",
                 route_url: str = "", check: str = "") -> dict:
        headers = {"User-Agent": USER_AGENT, "Accept": accept,
                   "X-GitHub-Api-Version": "2022-11-28"}
        if check and route_url and self._is_home(route_url):
            headers["X-LCSAY-Check"] = check      # 只发自家入口；GitHub 与镜像不需要
        # token 只发 GitHub 官方域名：镜像转发的是 github.com/... 静态路径，
        # 本来不吃 Authorization，发过去只会白送；私有仓库请走直连。
        if self.token and (not route_url or self._is_github(route_url)):
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    # ---------- 查询 ----------
    def check(self, timeout: float = 10.0, manual: bool = False,
              poll: bool = False) -> ReleaseInfo | None:
        """有更新返回 ReleaseInfo，已是最新返回 None；网络/权限问题抛 UpdateError。"""
        if not manual and not bool(getattr(self.settings(), "check_updates", True)):
            return None
        url = f"{API_ROOT}/repos/{self.repo}/releases/latest"
        self._check_kind = "manual" if manual else "poll" if poll else "auto"
        self.no_drafts_listed = False
        if self.drafts_wanted():
            return self._check_with_drafts(timeout)
        payload = self._get_json(url, timeout)
        info = self._parse_release(payload)
        info.route = self._route_label(self.last_route)
        info.trusted = self._is_github(self.last_route)
        if not info.trusted and info.sig_asset is None:
            log.warning("Release JSON 来自代理（%s）且这个版本没有签名：只提示，不自动安装",
                        info.route)
        if not is_newer(info.version, self.current_version):
            log.info("已是最新：当前 %s，远端 %s", self.current_version, info.version)
            return None
        log.info("发现新版本：%s → %s", self.current_version, info.version)
        return info

    def drafts_wanted(self) -> bool:
        """测试通道：解锁过、打开了、并且有 token 才把草稿算进来（别人的软件永远走不到这里）。"""
        s = self.settings()
        return bool(getattr(s, "dev_unlocked", False) and getattr(s, "update_drafts", False)
                    and self.token)

    def _check_with_drafts(self, timeout: float) -> ReleaseInfo | None:
        """列出最近的发布（含草稿），挑比当前新的里最新的、包已传齐的那个。

        只直连 api.github.com：token 不经任何镜像、也不发给自家入口。草稿里的包照样要过
        双签名校验，和正式版没有区别。
        """
        payload = self._read_json([f"{API_ROOT}/repos/{self.repo}/releases?per_page=15"], timeout)
        items = [x for x in payload if isinstance(x, dict)] if isinstance(payload, list) else []
        # token 没有写权限时 GitHub 不报错，只是不列草稿：记下来，界面好提醒
        self.no_drafts_listed = not any(x.get("draft") for x in items)
        items.sort(key=lambda x: parse_version(str(x.get("tag_name") or "")), reverse=True)
        for item in items:
            tag = str(item.get("tag_name") or "")
            if not is_newer(tag, self.current_version):
                break                               # 排好序了，后面的都不比现在新
            try:
                info = self._parse_release(item)
            except UpdateError as exc:              # 草稿的包还没传完：看下一个
                log.info("测试通道：%s 暂时不能用（%s）", tag, exc)
                continue
            info.route = self._route_label(self.last_route)
            info.trusted = True
            log.info("测试通道：发现 %s%s", info.version, "（草稿）" if item.get("draft") else "")
            return info
        log.info("测试通道：没有比 %s 更新的版本%s", self.current_version,
                 "（一个草稿都没列出来，token 可能没有写权限）" if self.no_drafts_listed else "")
        return None

    def _get_json(self, url: str, timeout: float = 10.0):
        urls = self._routes(url)
        home = self.home
        if home and url.endswith("/releases/latest"):
            urls.insert(0, f"{home}/api/v1/release/latest")      # 自家入口排第一
        return self._read_json(urls, timeout)

    def _read_json(self, urls: list[str], timeout: float = 10.0):
        """按线路表依次取 JSON：镜像优先，直连垫底，全失败才报错。"""
        prefixes = self._prefixes()
        failures: list[str] = []
        codes: set[int] = set()
        for url in urls:
            self._assert_allowed(url, prefixes)
            request = urllib.request.Request(
                url, headers=self._headers(route_url=url, check=self._check_kind))
            try:
                with self._opener().open(request, timeout=timeout) as resp:
                    payload = json.loads(
                        _read_capped(resp, MAX_JSON_BYTES, "Release JSON").decode("utf-8"))
                self.last_route = url
                return payload
            except urllib.error.HTTPError as exc:
                codes.add(exc.code)
                failures.append(f"HTTP {exc.code} @ {self._route_label(url)}")
            except urllib.error.URLError as exc:
                failures.append(f"{exc.reason} @ {self._route_label(url)}")
            except (TimeoutError, OSError, ValueError, UpdateError) as exc:
                failures.append(f"{exc} @ {self._route_label(url)}")
            log.info("取 Release JSON 失败（%s）：%s", self._route_label(url), failures[-1])
        if 404 in codes:
            raise UpdateError(f"仓库或 Release 不存在：{self.repo}（私有仓库需要 token）")
        if codes & {401, 403}:
            code = sorted(codes & {401, 403})[0]
            hint = "（私有仓库请在设置里填只读 token，或设环境变量 " + TOKEN_ENV + "）"
            raise UpdateError(f"GitHub 拒绝访问：HTTP {code}{hint}")
        raise UpdateError(
            f"连不上 GitHub（{len(urls)} 条线路都试过）：" + "；".join(failures))

    def _parse_release(self, payload: dict) -> ReleaseInfo:
        tag = str(payload.get("tag_name") or payload.get("name") or "")
        assets: list[Asset] = []
        for item in payload.get("assets") or []:
            assets.append(Asset(
                name=str(item.get("name") or ""),
                size=_as_int(item.get("size")),
                api_url=str(item.get("url") or ""),
                browser_url=str(item.get("browser_download_url") or ""),
                digest=str(item.get("digest") or ""),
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
        info.sig_asset = next((a for a in assets if a.name.lower() == SIG_NAME.lower()), None)
        if info.zip_asset is None:
            raise UpdateError(f"{tag} 里没有 Windows 安装包（LCSAY-*-win64.zip）")
        # 体积声明必须落在合理范围：下载上限就是它，不设限等于让上游决定我们写多少盘
        if not 0 < info.zip_asset.size <= MAX_PACKAGE_BYTES:
            raise UpdateError(
                f"{tag} 的安装包体积声明不合理（{info.zip_asset.size} 字节）：拒绝这个发布")
        # 校验和与签名都是小文件；声明得过大就当它不存在（回到无签名的降级规则）
        if info.sums_asset is not None and info.sums_asset.size > MAX_SMALL_ASSET_BYTES:
            info.sums_asset = None
        if info.sig_asset is not None and info.sig_asset.size > MAX_SMALL_ASSET_BYTES:
            info.sig_asset = None
        # 版本绑定：包名里的版本必须等于 tag。签名只覆盖 SHA256SUMS.txt、不覆盖 tag，
        # 不绑的话「拿旧包的合法签名 + 谎报新 tag」就能做成回滚安装。
        name_version = parse_version(info.zip_asset.name)
        tag_version = parse_version(tag)
        if name_version and tag_version and name_version != tag_version:
            raise UpdateError(f"{tag} 与包名版本对不上（{info.zip_asset.name}）：拒绝这个发布")
        return info

    @staticmethod
    def _assert_allowed(url: str, allowed_prefixes: tuple[str, ...] = ()) -> None:
        """只放行 https + GitHub 官方域名 + 已登记的前缀式镜像。

        release JSON 的 URL 字段上游可控，不设白名单等于让对方把客户端带去任意主机；
        镜像必须显式登记（来自用户配置或内置表）才放行。
        """
        if not url.startswith("https://"):
            raise UpdateError(f"拒绝访问非 https 地址：{url}")
        if Updater._is_github(url):
            return
        if any(url.startswith(prefix) for prefix in allowed_prefixes):
            return
        raise UpdateError(f"拒绝访问非 GitHub 地址：{url}")

    # ---------- 下载与校验 ----------
    def _rank_routes(self, urls: list[str], size: int, cancel=None) -> list[str]:
        """各线路同时下开头 `PROBE_BYTES`，快的排前面；没试通的按原顺序垫底。

        安装包本来就没比试下的量大多少时不测。
        """
        if len(urls) < 2 or size < PROBE_BYTES * 2:
            return urls
        speeds = [0.0] * len(urls)
        prefixes = self._prefixes()
        stop = threading.Event()

        def probe(index: int, url: str) -> None:
            headers = self._headers("application/octet-stream", route_url=url)
            headers["Range"] = f"bytes=0-{PROBE_BYTES - 1}"
            start = time.monotonic()
            got = 0
            try:
                request = urllib.request.Request(url, headers=headers)
                with self._opener().open(request, timeout=PROBE_SECONDS) as resp:
                    # 不认 Range 的会回整个文件；长度对不上说明回的是别的东西（错误页之类）
                    length = int(resp.headers.get("Content-Length") or 0)
                    if getattr(resp, "status", 200) != 206 and length and length != size:
                        return
                    read = getattr(resp, "read1", resp.read)
                    while got < PROBE_BYTES and not stop.is_set():
                        chunk = read(1024 * 64)
                        if not chunk:
                            speeds[index] = 0.0       # 提前结束：这条给不出完整内容
                            return
                        got += len(chunk)
                        speeds[index] = got / max(time.monotonic() - start, 1e-3)
            except (urllib.error.URLError, http.client.HTTPException, OSError,
                    ValueError) as exc:
                speeds[index] = 0.0
                log.info("试线路 %s 失败：%s", self._route_label(url), exc)

        threads = []
        for index, url in enumerate(urls):
            self._assert_allowed(url, prefixes)
            threads.append(threading.Thread(target=probe, args=(index, url),
                                            name="update-probe", daemon=True))
            threads[-1].start()
        deadline = time.monotonic() + PROBE_SECONDS
        while any(t.is_alive() for t in threads) and time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                break
            time.sleep(0.05)
        stop.set()
        measured = list(speeds)
        order = sorted(range(len(urls)), key=lambda i: -measured[i])
        log.info("线路速度：%s", "，".join(
            f"{self._route_label(urls[i])} {measured[i] / 1024:.0f} KB/s" for i in order))
        return [urls[i] for i in order]

    def download(self, info: ReleaseInfo, target_dir: Path | None = None,
                 progress: DownloadProgress | None = None,
                 cancel=None, timeout: float = 30.0) -> Path:
        """把安装包下到本次调用独有的私有临时目录（多线路；`.part` 只在本次调用内续）。
        返回 zip 路径。

        候选线路：镜像 + browser_url、直连 api 资产地址、直连 browser_url；先测速排序。
        下载中某条线路出错或一直很慢就换下一条，发布带哈希时接着已下的部分续传。
        拼出来的包对不上哈希就丢掉重下，这次不再拼接。太慢的线路排到队尾，
        全都慢时最后还会回到它，不会因为慢而下载失败。
        """
        asset = info.zip_asset
        if asset is None:
            raise UpdateError("Release 里没有可下载的 zip")
        if target_dir:
            work = Path(target_dir)
            work.mkdir(parents=True, exist_ok=True)
        else:
            # 本次调用独有、名字随机的目录：别人没法预埋 zip / .part，也就没法把
            # 我们的写入（os.replace 会跟着硬链接走）引到别处。代价是跨次重跑不再
            # 续传，比「写进一个谁都能指路的路径」值得。
            work = private_work_dir()
            sweep_stale_work_dirs()
            sweep_replaced_files(self.install_root())
        # 包名只取基名：Release JSON 里写 `../../x` 也出不了工作目录
        target = work / (Path(asset.name or "").name or "LCSAY-update.zip")
        part = target.with_suffix(target.suffix + ".part")

        progress = progress or DownloadProgress()
        progress.total = asset.size
        progress.phase = "connecting"
        progress.message = "正在比较几条线路的速度…"

        urls = [prefix + asset.browser_url for prefix in self.mirrors if asset.browser_url]
        if asset.api_url:
            urls.append(asset.api_url)
        if asset.browser_url:
            urls.append(asset.browser_url)
        prefixes = self._prefixes()
        last_error: Exception | None = None
        # 本次下载的硬上限：发布声明的体积（parse 阶段已保证 0 < size <= MAX_PACKAGE_BYTES）
        limit = min(asset.size, MAX_PACKAGE_BYTES) if asset.size > 0 else MAX_PACKAGE_BYTES

        def discard() -> None:
            try:
                part.unlink()
            except OSError:
                pass

        queue = self._rank_routes(urls, asset.size, cancel)
        splice = bool(asset.sha256)      # 没有哈希就发现不了拼坏的包：换线路从头下
        slow: set[str] = set()
        spliced = False
        attempt = 0
        discard()

        while queue:
            if cancel is not None and cancel.is_set():
                raise _Cancelled("已取消下载")
            url = queue.pop(0)
            self._assert_allowed(url, prefixes)
            label = self._route_label(url)
            attempt += 1
            progress.route = label
            progress.message = f"线路 {attempt}：{label}"
            if not splice:
                discard()
            have = part.stat().st_size if part.is_file() else 0
            if have >= limit:
                discard()
                have = 0
            headers = self._headers("application/octet-stream", route_url=url)
            if have:
                headers["Range"] = f"bytes={have}-"
            request = urllib.request.Request(url, headers=headers)
            try:
                with self._opener().open(request, timeout=timeout) as resp:
                    length = int(resp.headers.get("Content-Length") or 0)
                    if have and getattr(resp, "status", 200) != 206:
                        have = 0                      # 服务端不认 Range，从头来
                    ranged = resp.headers.get("Content-Range") or ""
                    if have and ranged and not ranged.startswith(f"bytes {have}-"):
                        discard()
                        raise UpdateError(f"线路续传的位置不对：{ranged}")
                    spliced = have > 0
                    if length and have + length > limit:
                        raise _Oversize(
                            f"线路声称 {have + length} 字节，超过发布声明的 {limit} 字节")
                    total = (length + have) if length else asset.size
                    progress.total = max(total, asset.size, have)
                    progress.done = have
                    progress.phase = "downloading"
                    # read1 来多少给多少：慢线路上 read 要攒满一整块才返回
                    read = getattr(resp, "read1", resp.read)
                    since, got = time.monotonic(), 0
                    with open(part, "ab" if have else "wb") as fh:
                        while True:
                            if cancel is not None and cancel.is_set():
                                raise _Cancelled("已取消下载")
                            chunk = read(1024 * 256)
                            if not chunk:
                                break
                            fh.write(chunk)
                            progress.done += len(chunk)
                            if progress.done > limit:
                                raise _Oversize(
                                    f"下载量超过发布声明的 {limit} 字节：中止这条线路")
                            got += len(chunk)
                            elapsed = time.monotonic() - since
                            if elapsed < SLOW_SECONDS:
                                continue
                            speed = got / max(elapsed, 1e-3)
                            since, got = time.monotonic(), 0
                            left = progress.total - progress.done
                            if (queue and url not in slow and speed < SLOW_BYTES_PER_SECOND
                                    and left > speed * SLOW_SECONDS):
                                raise _Slow(f"只有 {speed / 1024:.0f} KB/s")
                if asset.size and part.stat().st_size < asset.size:
                    raise UpdateError(
                        f"下载不完整：{part.stat().st_size} / {asset.size} 字节")
                if asset.sha256 and self.sha256_of(part) != asset.sha256:
                    discard()
                    if spliced:                       # 不知道是哪一段坏的：整包重来
                        splice = spliced = False
                        queue.insert(0, url)
                    raise UpdateError("下载到的包和发布的哈希对不上")
            except _Cancelled:
                raise
            except _Slow as exc:
                last_error = exc
                slow.add(url)
                queue.append(url)
                log.info("线路 %s 太慢，换下一条：%s", label, exc)
                continue
            except _Oversize as exc:
                last_error = exc
                discard()                             # 超量的字节一个也不留在盘上
                log.warning("线路 %s 被拒：%s", label, exc)
                continue
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code == 416:
                    discard()
                log.info("线路 %s 失败：HTTP %s", label, exc.code)
                continue
            except (urllib.error.URLError, http.client.HTTPException, OSError,
                    UpdateError) as exc:
                last_error = exc
                log.info("线路 %s 失败：%s", label, exc)
                continue
            self.last_route = url
            os.replace(part, target)
            progress.phase = "verifying"
            progress.message = f"校验…（{label}）"
            return target

        raise UpdateError(f"下载失败（{len(urls)} 条线路都试过）：{last_error}")

    def _fetch_asset_bytes(self, asset: Asset | None, timeout: float = 15.0,
                           tag: str = "") -> bytes | None:
        """取一个小资产的原始字节（有界读）：自家入口 → 镜像 → 直连；全失败返回 None。"""
        if asset is None or asset.size > MAX_SMALL_ASSET_BYTES:
            return None
        base = asset.browser_url or asset.api_url
        if not base:
            return None
        urls = self._routes(base)
        home = self.home
        if home and tag and asset.name and "/" not in asset.name:
            urls.insert(0, f"{home}/dl/{tag}/{asset.name}")
        if self.drafts_wanted() and asset.api_url:      # 草稿的直链要登录：走带 token 的接口地址
            urls.append(asset.api_url)
        prefixes = self._prefixes()
        for url in urls:
            self._assert_allowed(url, prefixes)
            request = urllib.request.Request(
                url, headers=self._headers("application/octet-stream", route_url=url))
            try:
                with self._opener().open(request, timeout=timeout) as resp:
                    return _read_capped(resp, MAX_SMALL_ASSET_BYTES, asset.name)
            except (urllib.error.URLError, urllib.error.HTTPError, OSError, UpdateError) as exc:
                log.info("取 %s 失败（%s）：%s", asset.name, self._route_label(url), exc)
        return None

    def fetch_sums(self, info: ReleaseInfo, timeout: float = 15.0) -> str | None:
        """取 Release 里的 SHA256SUMS.txt；没有就返回 None。

        走线路表（代理优先）—— 它现在只是「被签名保护的数据」，从哪条线路来都行，
        签名对不上照样拒装。279 字节的小文件用 browser_url 前缀最快（实测 1.3s）。
        """
        if info.sums_asset is None:
            return None
        raw = self._fetch_asset_bytes(info.sums_asset, timeout, tag=info.tag)
        if raw is None:
            log.warning("所有线路都取不到 %s", SUMS_NAME)
            return None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            log.warning("%s 不是合法 UTF-8，按取不到处理", SUMS_NAME)
            return None

    def fetch_signature(self, info: ReleaseInfo, timeout: float = 15.0) -> str | None:
        """取 SHA256SUMS.txt.sig（同样代理优先，反正要过公钥验签）。"""
        raw = self._fetch_asset_bytes(info.sig_asset, timeout, tag=info.tag)
        if raw is None:
            return None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            log.warning("%s 不是合法 UTF-8", SIG_NAME)
            return None

    def fetch_changelog(self, info: ReleaseInfo, timeout: float = 8.0,
                        limit: int = 10) -> list[ReleaseNote]:
        """从当前版本（不含）到 info 这一版（含）之间每个版本的更新说明，新的在前。

        走自家入口的 /api/v1/releases；取不到就退回只有这一版的 `info.notes`（可能为空列表）。
        这是锦上添花：任何失败都不能影响更新本身，所以绝不抛异常。
        """
        fallback = ([ReleaseNote(info.tag, info.name, info.published_at,
                                 info.notes[:MAX_NOTES_BYTES])]
                    if (info.notes or "").strip() else [])
        home = self.home
        if not home:
            return fallback
        url = f"{home}/api/v1/releases?limit=30"
        try:
            self._assert_allowed(url, self._prefixes())
            request = urllib.request.Request(url, headers=self._headers(route_url=url))
            with self._opener().open(request, timeout=timeout) as resp:
                data = json.loads(_read_capped(resp, MAX_JSON_BYTES, "更新日志").decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError, UpdateError) as exc:
            log.info("取更新日志失败：%s", exc)
            return fallback
        if not isinstance(data, list):
            return fallback
        notes: list[ReleaseNote] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            tag = str(item.get("tag") or "")
            # current < tag <= info.tag
            if not is_newer(tag, self.current_version) or is_newer(tag, info.tag):
                continue
            notes.append(ReleaseNote(tag, str(item.get("name") or tag),
                                     str(item.get("published_at") or ""),
                                     str(item.get("body") or "")[:MAX_NOTES_BYTES]))
        notes.sort(key=lambda n: parse_version(n.tag), reverse=True)
        return notes[:limit] or fallback

    @staticmethod
    def sha256_of(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()

    def verify(self, zip_path: Path, sums_text: str | None,
               require_sums: bool = True, expected_sha256: str = "",
               sig_text: str | None = None, require_signature: bool = True,
               expected_tag: str = "") -> bool:
        """验签名 + 比对 sha256。签名是唯一不依赖服务器的锚。

        顺序：
        1. `SHA256SUMS.txt.sig` 用内置公钥验签（`require_signature=True` 时缺失即拒）；
        2. 从校验和里取本包的期望 sha256（`require_sums=True` 时缺失即拒）；
        3. 实际 sha256 对期望值；release digest 也在就一起比（多一道，不是锚）。

        **签名验过之后，本包必须出现在被签名的校验和里**：否则签名只证明「这是我们签过的某个
        文件」，而没证明「这个 zip 是我们签的」，下面那条无签名的 release digest 就能顶替它。
        传了 `expected_tag` 时，被签名的 `# lcsay-version:` 行还必须与它同版，防回滚/换包。
        """
        sums_bytes = (sums_text.encode("utf-8") if isinstance(sums_text, str)
                      else (sums_text or b""))
        signed = False
        if sig_text:
            keyid = verify_sums_signature(sums_bytes, sig_text)
            signed = True
            log.info("校验和签名通过（keyid %s）", keyid)
            apply_revocations(sums_bytes, keyid)
        elif require_signature:
            raise UpdateError(
                f"没有 {SIG_NAME}：拒绝安装未签名的更新包（程序内置公钥验签）")

        expected = (expected_sha256 or "").strip().lower()
        if expected.startswith("sha256:"):
            expected = expected.split(":", 1)[1]
        wanted = None
        if sums_text:
            for line in sums_text.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].lstrip("*") == zip_path.name:
                    wanted = parts[0].strip().lower()
                    break
        if signed:
            if wanted is None:
                raise UpdateError(
                    f"签名过的 {SUMS_NAME} 里没有 {zip_path.name}：拒绝安装"
                    "（签名没有覆盖这个安装包）")
            if expected_tag:
                version = signed_version(sums_bytes)
                if not version:
                    raise UpdateError(
                        f"签名过的 {SUMS_NAME} 里没有版本行（{VERSION_LINE}）：拒绝安装")
                if not same_version(version, expected_tag):
                    raise UpdateError(
                        f"签名里的版本（{version}）与 Release 标签（{expected_tag}）"
                        "对不上：拒绝安装")
        if not expected and not wanted and require_sums:
            raise UpdateError(
                "Release 里既没有可用签名校验和也没有 asset digest：拒绝安装")
        actual = self.sha256_of(zip_path)
        for label, value in (("release digest", expected), (SUMS_NAME, wanted)):
            if value and actual != value:
                raise UpdateError(
                    f"校验和不匹配（{label}）：期望 {value[:12]}…，实际 {actual[:12]}…")
        if expected and wanted and expected != wanted:
            log.warning("digest 与 %s 不一致：%s ≠ %s", SUMS_NAME, expected[:12], wanted[:12])
        if not zipfile.is_zipfile(zip_path):
            raise UpdateError("下载到的不是有效 zip")
        self._validate_package(zip_path)
        log.info("校验通过：%s", actual[:16])
        return True

    @staticmethod
    def _validate_package(zip_path: Path) -> None:
        """解压（由 PowerShell 脚本做）之前先在这里把整个 zip 检查一遍。

        路径穿越、条目数、解压后总大小、根目录没有 LCSAY.exe 任何一条不合格就整体拒绝。
        脚本里的 tar 虽然自己也会拒绝 `..`，但「没人调用的防护」不算防护 ——
        这是真正执行前的最后一道关，`verify()` 与 `apply()` 都会走它。
        """
        try:
            validate_zip(zip_path, max_total_bytes=MAX_UNPACKED_BYTES,
                         max_entries=MAX_ZIP_ENTRIES)
            with zipfile.ZipFile(zip_path) as archive:
                names = {n.replace("\\", "/") for n in archive.namelist()}
        except UnsafeArchive as exc:
            raise UpdateError(f"更新包不安全：{exc}") from exc
        if "LCSAY.exe" not in names:
            raise UpdateError("更新包里没有 LCSAY.exe（根目录）：拒绝安装")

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
              allow_source: bool = False, version: str = "") -> dict:
        """渲染替换脚本、detach 启动它，然后由调用方退出本进程。

        为什么不在进程内直接覆盖：Windows 锁住运行中的 exe 与已加载的 DLL，
        唯一稳的做法是「让一个不依赖这些文件的小脚本，等在旁边，进程一退就动手」。

        脚本**不落盘**：渲染好的整段脚本以 `-EncodedCommand` 交给 powershell，
        磁盘上既没有 `.ps1` 可以被替换，也不再需要 `-ExecutionPolicy Bypass`。

        替换完脚本会先把新版本以 `--smoke-ui` 在临时数据目录里试跑一次（界面能不能起来），
        不行就当场还原；`restart=True` 时再盯着正式启动的那一次（`WATCH_SECONDS` 秒内要写出
        「已启动」）。结果写进 update-result.json，下次启动时告诉用户。
        `version` 是要装的版本号，不给就从包名里取。

        dest 只给测试用；allow_source=True 才会在源码运行时覆盖（危险，别用）。
        """
        if os.name != "nt":
            raise UpdateError("自动更新只支持 Windows")
        if dest is None and is_onefile():
            raise UpdateError("单文件版没法原地替换自己，请到下载页下载新的 exe")
        root = dest or self.install_root()
        if root is None:
            if not allow_source:
                raise UpdateError("当前是源码运行，没有可替换的安装目录；请 git pull 更新")
            root = Path(__file__).resolve().parents[2]
        root = Path(root).resolve()
        zip_path = Path(zip_path).resolve()
        self._validate_package(zip_path)        # 真正动手前的最后一道关
        exe_path = root / "LCSAY.exe"
        from .paths import data_dir

        new_version = version or version_from_package_name(zip_path.name)
        backup_user_data()                      # 失败只记日志：备份不该挡住更新
        # 随机私有目录：日志落在这里，脚本本身不落盘（见 WORK_PREFIX 段注释）
        work = private_work_dir()
        log_path = work / "apply.log"
        script = render_apply_script(
            wait_pid=wait_pid or os.getpid(), zip_path=zip_path, dest=root,
            exe=exe_path, log_path=log_path, restart=restart,
            cleanup_zip=_is_our_download(zip_path),
            result_path=update_result_path(), new_version=new_version,
            data_dir=data_dir(), probe=True,
            watch_seconds=WATCH_SECONDS if restart else 0)

        # 显式给全路径：CreateProcess 的 PATH 解析在某些环境里会找不到 powershell
        shell = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        # 不给 -ExecutionPolicy Bypass：它是给「运行 .ps1 文件」用的，策略本来就管不到
        # -EncodedCommand（实测 Restricted / AllSigned 下都照跑）。少一个「绕过策略」的
        # 开关，就少一个被别的东西顺手借用的理由。
        args = [shell, "-NoProfile", "-NonInteractive",
                "-EncodedCommand", encode_command(script)]

        flags = 0
        if os.name == "nt":
            # CREATE_NO_WINDOW 与 DETACHED_PROCESS 互斥；这里要的是「不弹黑框、
            # 又能比本进程活得久」，所以用 新建进程组 + 无窗口。
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            CREATE_NO_WINDOW = 0x08000000
            flags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        try:
            with _system_dll_search(root) as env:
                subprocess.Popen(args, close_fds=True, creationflags=flags, env=env,
                                 cwd=str(work), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise UpdateError(f"启动替换脚本失败（{shell}）：{exc}") from exc
        log.info("替换脚本已启动（-EncodedCommand，不落盘）：工作目录 %s，日志 %s，"
                 "等待 pid %s 退出", work, log_path, wait_pid or os.getpid())
        return {"work": str(work), "log": str(log_path), "root": str(root),
                "restart": restart}


APPLY_SCRIPT = r"""# LCSAY 更新脚本 —— 由 update.py 的 render_apply_script() 内联参数后，经
# `powershell -EncodedCommand` 交给系统。磁盘上没有这个文件，要改只能改源码。
#
# 设计原则：**宁可不更新，也不留下半新半旧的安装目录。**
#   1. 先解压到工作目录里的 stage（不碰安装目录），旧进程这时还在跑也无所谓；
#   2. 旧进程在 $WaitSecs 秒内没退出 → 放弃更新，旧版本保持不变（不硬覆盖还在用的文件）；
#   3. 覆盖之前先确认能写安装目录（装在 Program Files 之类没提权就会失败）；
#   4. 只备份「即将被覆盖」的那些文件（不是整个安装目录，也不碰 data\ 里的用户数据）；
#   5. 覆盖中途任何一步失败 → 用备份还原、删掉新增文件，再把旧版本拉起来；
#   6. 成功后删掉 stage / 备份 / 安装包 / 整个工作目录；失败只留日志；
#   7. 结果写进 $Result（JSON），下次启动程序会读出来告诉用户成没成、为什么。
#   8. 覆盖完先把新版本以 --smoke-ui 在临时数据目录里试跑一次：确定起不来（缺模块、缺 DLL
#      这类，退出码非 0）就立刻用备份还原，用户从头到尾没碰过坏版本；试跑超时不算失败。
#   9. 要求重启时，拉起新版本后再盯 $WatchSecs 秒：主窗口出来后程序会在 $DataDir\startup.json
#      写下「已启动」。进程提前退出、或超时仍没有，就结束它、还原备份、重新拉起旧版本。
#      还原时不动用户数据：更新前的历史库与配置副本在 data\update-backup。
#
# 注意：PowerShell 变量名不分大小写，参数名别和脚本里的局部变量撞（`$probe` 曾盖掉 `$Probe`）。
#
# 下面十四行是「参数」，全部是 PowerShell 单引号字面量（不做 $ 展开）或数字/布尔。
$WaitPid = __WAIT_PID__
$WaitSecs = __WAIT_SECS__
$Zip = __ZIP__
$Dest = __DEST__
$Exe = __EXE__
$Log = __LOG__
$Result = __RESULT__
$NoRestart = __NO_RESTART__
$CleanupZip = __CLEANUP__
$NewVersion = __NEW_VERSION__
$DataDir = __DATA__
$TryRun = __PROBE__
$WatchSecs = __WATCH_SECS__
$ProbeSecs = __PROBE_SECS__

$ErrorActionPreference = "Stop"
$Work = Split-Path -Parent $Log
$Stage = Join-Path $Work "stage"
$Backup = Join-Path $Work "backup"
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-Log([string]$Message) {
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    try { Add-Content -LiteralPath $Log -Value $line -Encoding UTF8 } catch { }
}

function Write-Result([bool]$Ok, [string]$Message, [hashtable]$Extra = @{}) {
    if (-not $Result) { return }
    try {
        $payload = @{ ok = $Ok; message = $Message; log = $Log
                      time = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") }
        foreach ($key in $Extra.Keys) { $payload[$key] = $Extra[$key] }
        [System.IO.File]::WriteAllText($Result, ($payload | ConvertTo-Json -Compress), $Utf8)
    } catch {
        Write-Log ("写结果文件失败：" + $_.Exception.Message)
    }
}

function Remove-Quiet([string]$Path) {
    try {
        if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
    } catch {
        Write-Log ("清理失败 " + $Path + "：" + $_.Exception.Message)
    }
}

# 返回新起的进程（没起就是 $null），盯着启动要用。
function Start-App {
    if ($NoRestart) { Write-Log "按 -NoRestart 要求不启动"; return $null }
    if (Test-Path -LiteralPath $Exe) {
        $proc = Start-Process -FilePath $Exe -WorkingDirectory $Dest -PassThru
        Write-Log "已启动 $Exe"
        return $proc
    }
    Write-Log "找不到 $Exe，未启动"
    return $null
}

# 谁加载了这个文件（可能就是本脚本自己）。没权限看的进程跳过，所以可能查不到。
function Get-Users([string]$Path) {
    $names = foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) {
        try {
            if ($p.Modules.FileName -contains $Path) { $p.ProcessName + " pid " + $p.Id }
        } catch { }
    }
    return ($names -join "，")
}

# 覆盖一个文件。别的程序加载着的 DLL 不能写，但可以改名：把旧的挪开，再放新的。
# 挪开的旧文件最后删；还被占着就留到下次更新时由程序清。杀毒软件扫描只占一小会儿，多试几次。
function Copy-Over([string]$From, [string]$To) {
    for ($try = 1; ; $try++) {
        try {
            [System.IO.File]::Copy($From, $To, $true)
            return
        } catch { $err = $_.Exception.Message }
        if (Test-Path -LiteralPath $To -PathType Leaf) {
            $aside = $To + "__ASIDE__" + [guid]::NewGuid().ToString("N").Substring(0, 8)
            $moved = $false
            try {
                [System.IO.File]::Move($To, $aside)
                $moved = $true
                [System.IO.File]::Copy($From, $To, $true)
                $script:asides += $aside
                Write-Log ("被占用，已改名让位：" + $To + "（" + (Get-Users $aside) + "）")
                return
            } catch {
                if ($moved) {
                    Remove-Quiet $To
                    [System.IO.File]::Move($aside, $To)
                }
            }
        }
        if ($try -ge 5) { break }
        Start-Sleep -Milliseconds 500
    }
    $who = Get-Users $To
    if ($who) { $err += "（正在使用它的程序：" + $who + "）" }
    throw $err
}

# 用备份还原：覆盖过的文件换回去，新增的删掉。一个文件失败不影响其余的，最后一起抛异常，
# 由调用方决定留不留备份。
function Restore-Backup {
    $bad = @()
    foreach ($rel in $rels) {
        $bk = Join-Path $Backup $rel
        $dst = Join-Path $Dest $rel
        if (-not (Test-Path -LiteralPath $bk -PathType Leaf)) { continue }
        try { Copy-Over $bk $dst } catch {
            # 大小和修改时间都没变 = 本来就没被改过，不算失败
            $x = Get-Item -LiteralPath $bk -Force
            $y = Get-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue
            if (-not $y -or $x.Length -ne $y.Length -or
                $x.LastWriteTimeUtc -ne $y.LastWriteTimeUtc) {
                $bad += ($rel + "：" + $_.Exception.Message)
            }
        }
    }
    foreach ($rel in $added) {
        $dst = Join-Path $Dest $rel
        if (Test-Path -LiteralPath $dst -PathType Leaf) { Remove-Quiet $dst }
    }
    if ($bad.Count -gt 0) {
        throw ("" + $bad.Count + " 个文件没能还原，" + (($bad | Select-Object -First 3) -join "；"))
    }
}

function Remove-Asides { foreach ($f in $asides) { Remove-Quiet $f } }

# 试跑新版本：--smoke-ui 起界面、两秒后自己退出。临时数据目录 + 不联网 + 离屏，
# 不碰用户的数据，也不会给统计添一个「新安装」。返回空串 = 没问题；否则是失败原因。
# 到点还没结束：日志里已有「界面已就绪」就算通过（只是退得慢）；没有就是失败——
# 缺模块的包会弹错误对话框一直挂着，不能把它当成「没法判断」放过去。
function Test-NewVersion {
    $probeHome = Join-Path $Work "probe-home"
    $saved = @{ LCSAY_HOME = $env:LCSAY_HOME; LCSAY_UPDATE_HOME = $env:LCSAY_UPDATE_HOME
                QT_QPA_PLATFORM = $env:QT_QPA_PLATFORM }
    try {
        New-Item -ItemType Directory -Path $probeHome -Force | Out-Null
        $env:LCSAY_HOME = $probeHome
        $env:LCSAY_UPDATE_HOME = "none"
        $env:QT_QPA_PLATFORM = "offscreen"
        try {
            $p = Start-Process -FilePath (Join-Path $Dest "LCSAY.exe") -ArgumentList "--smoke-ui" `
                -WorkingDirectory $Dest -PassThru -WindowStyle Hidden
        } catch {
            return ("连启动都不行：" + $_.Exception.Message)
        }
        if (-not $p.WaitForExit($ProbeSecs * 1000)) {
            try { & taskkill.exe /PID $p.Id /T /F | Out-Null } catch { }
            $up = $false
            $plog = Join-Path $probeHome "logs\lcsay.log"
            try { $up = Select-String -LiteralPath $plog -Pattern "界面已就绪" -Quiet } catch { }
            if ($up) { Write-Log "试跑起到了界面，只是退得慢，按通过处理"; return "" }
            return ("试跑 " + $ProbeSecs + " 秒内没有起到界面（多半弹出了错误窗口）")
        }
        if ($p.ExitCode -ne 0) { return ("试跑退出码 " + $p.ExitCode) }
        return ""
    } finally {
        $env:LCSAY_HOME = $saved.LCSAY_HOME
        $env:LCSAY_UPDATE_HOME = $saved.LCSAY_UPDATE_HOME
        $env:QT_QPA_PLATFORM = $saved.QT_QPA_PLATFORM
        Remove-Quiet $probeHome
    }
}

function Test-Started {
    try {
        $marker = Join-Path $DataDir "startup.json"
        $m = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
        return ($m.state -eq "ok" -and $m.version -eq $NewVersion)
    } catch { return $false }
}

# 盯新版本的这一次正式启动。返回空串 = 主窗口出来了；否则是失败原因（已结束它的进程）。
function Wait-Started($proc) {
    $deadline = (Get-Date).AddSeconds($WatchSecs)
    while ((Get-Date) -lt $deadline) {
        if (Test-Started) { return "" }
        if ($proc.HasExited) {
            Start-Sleep -Milliseconds 800
            if (Test-Started) { return "" }
            return ("新版本启动后很快退出了（退出码 " + $proc.ExitCode + "），没有出现主窗口")
        }
        Start-Sleep -Milliseconds 500
    }
    try { & taskkill.exe /PID $proc.Id /T /F | Out-Null } catch { }
    return ("新版本在 " + $WatchSecs + " 秒内没有出现主窗口")
}

# 正在运行、且可执行文件正是我们要覆盖的那几个文件的进程（比如另一个 LCSAY.exe 实例）。
function Get-Holders([string[]]$Rels) {
    $prefix = $Dest.TrimEnd('\') + '\'
    $found = @()
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) {
        if ($p.Id -eq $PID) { continue }
        $path = $null
        try { $path = $p.Path } catch { }
        if (-not $path) { continue }
        $cmp = [System.StringComparison]::OrdinalIgnoreCase
        if (-not $path.StartsWith($prefix, $cmp)) { continue }
        if ($Rels -contains $path.Substring($prefix.Length)) { $found += $p }
    }
    return ,$found
}

$ok = $false
$touched = $false        # 已经开始改安装目录了（失败时才需要还原）
$appAlive = $false       # 旧进程没退干净：这时绝不能再拉起第二份
$keepBackup = $false     # 还原失败时留着备份给人手动恢复
$probeFailed = $false    # 新版本试跑确定失败（已还原时才会告诉用户「已回退」）
$rels = @()              # 本次要写入的文件（相对路径）
$added = @()             # 其中安装目录里原本没有的
$asides = @()            # 被占着、改名让位的旧文件

try {
    Write-Log "开始更新：zip=$Zip dest=$Dest exe=$Exe waitPid=$WaitPid wait=${WaitSecs}s"

    # 1) 解压到 stage 并检查。不用 Expand-Archive：PowerShell 5.1 在部分 .NET 上会报
    #    "Cannot find an overload for ExtractToDirectory and the argument count 3"。
    #    tar 用系统目录里的那个（不走 PATH 解析），失败再退回 .NET 两参数重载。
    New-Item -ItemType Directory -Path $Stage -Force | Out-Null
    Write-Log "解压到 $Stage"
    $tar = Join-Path $env:SystemRoot "System32\tar.exe"
    $extracted = $false
    if (Test-Path -LiteralPath $tar) {
        & $tar -xf $Zip -C $Stage
        if ($LASTEXITCODE -eq 0) { $extracted = $true }
        else { Write-Log "tar 退出码 $LASTEXITCODE，改用 .NET" }
    }
    if (-not $extracted) {
        Remove-Quiet $Stage
        New-Item -ItemType Directory -Path $Stage -Force | Out-Null
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($Zip, $Stage)
    }
    if (-not (Test-Path -LiteralPath (Join-Path $Stage "LCSAY.exe"))) {
        throw "更新包里没有 LCSAY.exe"
    }
    # 相对路径靠截掉前缀得到，前缀必须和列出来的 FullName 是同一种写法：%TEMP% 常是
    # 8.3 短路径（C:\Users\ABCDEF~1\...），而 FullName 给的是长路径，两者长度不同。
    $stageRoot = (Get-Item -LiteralPath $Stage -Force).FullName.TrimEnd('\')
    $rels = @(Get-ChildItem -LiteralPath $stageRoot -Recurse -File -Force |
        ForEach-Object { $_.FullName.Substring($stageRoot.Length + 1) })

    # 2) 等旧进程退出。超时 = 放弃更新：旧版本还在跑，硬覆盖会得到一个半新半旧的目录。
    $old = $null
    try { $old = Get-Process -Id $WaitPid -ErrorAction Stop } catch { }
    if ($old) {
        if (-not $old.WaitForExit($WaitSecs * 1000)) {
            $appAlive = $true
            throw ("旧版本程序在 $WaitSecs 秒内没有退出，为避免覆盖还在使用的文件，" +
                   "已取消本次更新（旧版本保持不变）")
        }
        Write-Log "旧进程已退出"
    } else {
        Write-Log "旧进程已不在"
    }
    Start-Sleep -Milliseconds 700

    # 3) 还有别的进程占着要覆盖的文件（比如开了第二个 LCSAY）？再给 30 秒。
    $deadline = (Get-Date).AddSeconds(30)
    $holders = Get-Holders $rels
    while ($holders.Count -gt 0 -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        $holders = Get-Holders $rels
    }
    if ($holders.Count -gt 0) {
        $appAlive = $true
        $names = ($holders | ForEach-Object { $_.ProcessName + " pid " + $_.Id }) -join "，"
        throw "还有程序在使用安装目录里的文件（$names），请先关闭它们再更新（旧版本保持不变）"
    }

    # 4) 能写安装目录吗？装在 Program Files 之类的位置，不提权就写不进去。
    $probe = Join-Path $Dest (".lcsay-write-test-" + [guid]::NewGuid().ToString("N"))
    try {
        [System.IO.File]::WriteAllText($probe, "x")
        Remove-Item -LiteralPath $probe -Force
    } catch {
        throw ("没有权限写入安装目录 $Dest：请以管理员身份运行，" +
               "或把程序装在有写权限的位置（旧版本保持不变）")
    }

    # 5) 备份「即将被覆盖」的文件，并记下哪些是新增的。
    Write-Log "备份将被覆盖的文件（共 $($rels.Count) 个待写入）"
    foreach ($rel in $rels) {
        $dst = Join-Path $Dest $rel
        if (Test-Path -LiteralPath $dst -PathType Leaf) {
            $bk = Join-Path $Backup $rel
            [void][System.IO.Directory]::CreateDirectory((Split-Path -Parent $bk))
            [System.IO.File]::Copy($dst, $bk, $true)
        } else {
            $added += $rel
        }
    }

    # 6) 覆盖（不删除安装目录里用户自己的东西，例如 portable.txt / data）。
    $touched = $true
    Write-Log "覆盖文件"
    foreach ($rel in $rels) {
        $dst = Join-Path $Dest $rel
        [void][System.IO.Directory]::CreateDirectory((Split-Path -Parent $dst))
        Copy-Over (Join-Path $Stage $rel) $dst
    }

    # 7) 试跑新版本：确定起不来就当场还原（走下面的 catch）。
    if ($TryRun) {
        Write-Log "试跑新版本（--smoke-ui）"
        $why = Test-NewVersion
        if ($why) {
            $probeFailed = $true
            throw ("新版本 " + $NewVersion + " 在这台电脑上没能启动（" + $why + "）")
        }
        Write-Log "试跑通过"
    }
    $ok = $true
}
catch {
    $message = $_.Exception.Message
    Write-Log ("更新失败：" + $message)
    $restored = $false
    if ($touched) {
        try {
            Restore-Backup
            Write-Log "已用备份还原到更新前的状态"
            $message += "；已还原到更新前的版本"
            $restored = $true
        } catch {
            $keepBackup = $true
            $message += ("；还原时也失败了（" + $_.Exception.Message + "），备份保留在 " +
                         $Backup + "，可手动复制回安装目录")
            Write-Log ("还原失败：" + $_.Exception.Message)
        }
    }
    if ($probeFailed -and $restored) {
        Write-Result $false $message `
            @{ rolledBack = $true; badVersion = $NewVersion; stage = "probe" }
    } else {
        Write-Result $false $message
    }
}

if ($ok) {
    if ($CleanupZip) { Remove-Quiet $Zip }
    Write-Log "更新成功"
    $app = Start-App
    # 要求重启时盯着这一次正式启动：窗口没出来就还原、重新拉起旧版本。
    if ($app -and $WatchSecs -gt 0 -and $NewVersion -and $DataDir) {
        $watchWhy = Wait-Started $app
        if ($watchWhy) {
            Write-Log ("启动失败：" + $watchWhy)
            try {
                Restore-Backup
                Write-Log "已用备份还原到更新前的状态"
                Write-Result $false ($watchWhy + "；已还原到更新前的版本") `
                    @{ rolledBack = $true; badVersion = $NewVersion; stage = "watch" }
            } catch {
                $keepBackup = $true
                Write-Log ("还原失败：" + $_.Exception.Message)
                Write-Result $false ($watchWhy + "；还原时也失败了（" + $_.Exception.Message +
                    "），备份保留在 " + $Backup + "，可手动复制回安装目录")
            }
            Remove-Asides
            Remove-Quiet $Stage
            if (-not $keepBackup) { Remove-Quiet $Backup }
            $null = Start-App
            exit 1
        }
        Write-Log "新版本已正常启动"
    }
    Write-Result $true "更新成功"
    Remove-Asides
    # 成功就不留任何东西：stage、备份、安装包、日志目录一起删。
    # 进程的当前目录就在工作目录里，Windows 不让删正在当 cwd 的目录，先切走。
    try {
        Set-Location -LiteralPath $env:SystemRoot
        [System.IO.Directory]::SetCurrentDirectory($env:SystemRoot)
    } catch { }
    Remove-Quiet $Work
    exit 0
}

# 失败：只留日志（还原失败时再留备份），其余大头都清掉；旧版本还在的话把它拉起来。
Remove-Asides
Remove-Quiet $Stage
if (-not $keepBackup) { Remove-Quiet $Backup }
if (-not $appAlive) { $null = Start-App }
exit 1
"""
