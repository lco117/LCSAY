"""敏感字段的本地保护：Windows DPAPI 加密 + 配置文件 ACL 收紧。

为什么不是「自己写个 AES + 固定 key」：那只是把明文换了个壳，key 就在同一个
仓库里，任何人拿到配置文件都能解开。DPAPI 把密钥交给操作系统、绑定当前用户
账户，换台机器或换个用户就解不开 —— 这才是「落盘加密」应有的强度。

两个入口：
- `protect()` / `unprotect()`：给 settings 存盘/读盘用。密文带 `dpapi:` 前缀，
  老版本留下的明文（无前缀）原样返回，升级后第一次存盘自动转成密文。
- `harden()`：把文件/目录的 ACL 收到「当前用户 + SYSTEM + Administrators」，
  去掉 Users 与 Everyone 的继承项。`%LOCALAPPDATA%` 默认是同机用户可读的，
  配置文件里既然有 API key 与 GitHub token，就该只给本人。
"""

from __future__ import annotations

import base64
import ctypes
import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("secrets")

PREFIX = "dpapi:"
ENTROPY = b"LCSAY/config/v1"
_UI_FORBIDDEN = 0x01
_HARDENED: set[str] = set()
_CHECKED: set[str] = set()
_SID: str | None = None
#: 加密失败时通知界面的回调（可能在任意线程里被调用，回调自己负责切回界面线程）。
_FAILURE_HANDLER = None


def set_failure_handler(handler) -> None:
    """注册「加密失败」回调：参数是错误说明。传 None 取消。"""
    global _FAILURE_HANDLER
    _FAILURE_HANDLER = handler


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.c_void_p)), buffer


def _crypt(data: bytes, encrypt: bool) -> bytes:
    """CryptProtectData / CryptUnprotectData 的一次调用。"""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 不声明签名的话 ctypes 按 32 位 int 传指针，64 位下必然 OverflowError
    blob_ptr = ctypes.POINTER(_DataBlob)
    for name in ("CryptProtectData", "CryptUnprotectData"):
        func = getattr(crypt32, name)
        func.argtypes = [blob_ptr, ctypes.c_wchar_p, blob_ptr, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_uint32, blob_ptr]
        func.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    data_in, _keep1 = _blob(data)
    entropy, _keep2 = _blob(ENTROPY)
    data_out = _DataBlob()
    func = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = func(ctypes.byref(data_in), None, ctypes.byref(entropy), None, None,
              _UI_FORBIDDEN, ctypes.byref(data_out))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(data_out.pbData)


def encrypt_available() -> bool:
    """当前平台能不能加密（非 Windows 直接不加壳，别假装安全）。"""
    return os.name == "nt"


def protect(value: str) -> str:
    """明文 → `dpapi:<base64>`；空值、已加密、非 Windows 都原样返回。"""
    if not value:
        return ""
    if value.startswith(PREFIX):
        return value
    if not encrypt_available():
        return value
    try:
        blob = _crypt(value.encode("utf-8"), True)
    except Exception as exc:                    # noqa: BLE001 - 加密失败：不落明文
        # 以前这里退回「按明文保存」：用户以为密钥受保护，磁盘上其实是明文。
        # 现在宁可不存：本次运行内存里的值照常能用，只是下次启动要重新填；
        # 同时通知界面告诉用户，别悄悄吞掉。
        log.warning("DPAPI 加密失败，这个密钥没有写入配置文件：%s", exc)
        handler = _FAILURE_HANDLER
        if handler is not None:
            try:
                handler(str(exc))
            except Exception:                   # noqa: BLE001
                pass
        return ""
    return PREFIX + base64.b64encode(blob).decode("ascii")


def unprotect(value: str) -> str:
    """`dpapi:<base64>` → 明文；无前缀的老明文原样返回；解不开返回空。"""
    if not value:
        return ""
    if not value.startswith(PREFIX):
        return value
    if not encrypt_available():
        return ""
    try:
        raw = base64.b64decode(value[len(PREFIX):], validate=True)
        return _crypt(raw, False).decode("utf-8")
    except Exception as exc:                    # noqa: BLE001 - 换机器/换账户就会到这儿
        log.warning("DPAPI 解密失败（换了机器或账户就会这样，请重新填一次）：%s", exc)
        return ""


def _icacls(args: list[str]) -> bool:
    """跑一次 icacls；返回是否成功（不抛异常，失败只记日志）。"""
    try:
        result = subprocess.run(
            ["icacls", *args], capture_output=True, timeout=30, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:                    # noqa: BLE001
        log.info("icacls 调用失败：%s", exc)
        return False
    if result.returncode != 0:
        detail = (result.stdout or b"") + (result.stderr or b"")
        log.info("icacls 返回 %s：%s", result.returncode,
                 detail.decode("mbcs", "replace").strip()[:200])
        return False
    return True


def current_user_sid() -> str:
    r"""当前用户 SID（`S-1-5-21-…`）。用 SID 而不是 `域\用户名` 去 icacls。

    名字解析受本地化、微软账户、域环境影射影响，解析失败时 icacls 会把目标账户
    的 ACE 整个丢掉 —— 那正是「收紧 ACL」反而把人自己锁在门外的成因。
    """
    global _SID
    if _SID is not None:
        return _SID
    _SID = ""
    try:
        out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for field in (out.stdout or "").replace('"', "").split(","):
            field = field.strip()
            if field.upper().startswith("S-1-"):
                _SID = field
                break
    except Exception as exc:                    # noqa: BLE001
        log.info("取 SID 失败：%s", exc)
    return _SID


def replace_keeping_acl(source: str | Path, target: str | Path) -> bool:
    """用 source 换掉已存在的 target 并保留 target 的权限（ReplaceFileW）。

    `os.replace` 换上来的是带继承权限的新文件。做不到（目标不存在、非 Windows、
    文件系统不支持）返回 False，调用方自己换。
    """
    if os.name != "nt" or not Path(target).is_file():
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        func = kernel32.ReplaceFileW
        func.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                         ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        func.restype = ctypes.c_int
        return bool(func(str(target), str(source), None, 0, None, None))
    except OSError:
        return False


def harden(path: str | Path, force: bool = False) -> None:
    """把**文件**的 ACL 收紧到「本账户 + SYSTEM + Administrators」。

    只处理文件。目录一律跳过：`icacls 目录 /inheritance:r /grant:r X:F` 里的
    `/grant:r` 不带 (OI)(CI) 时只作用于目录本身，子目录会因此失去全部继承项、
    变成空 DACL —— 1.0.1 就踩了这个坑（`logs/`、`models/` 全部不可访问，
    第二次启动直接 PermissionError）。目录的权限交给 ensure_writable() 兜底。
    """
    target = Path(path)
    key = str(target).lower()
    if (key in _HARDENED and not force) or not target.exists():
        return
    if target.is_dir():
        log.debug("跳过目录 ACL 收紧（只收紧文件）：%s", target)
        return
    try:
        if os.name == "nt":
            sid = current_user_sid()
            args = [str(target), "/inheritance:r"]
            if sid:
                args += ["/grant:r", f"*{sid}:F"]
            args += ["/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"]   # SYSTEM / Administrators
            if not _icacls(args):
                return
        else:
            os.chmod(target, 0o600)
        _HARDENED.add(key)
    except Exception as exc:                    # noqa: BLE001
        log.info("收紧 ACL 失败（不影响使用）：%s", exc)


def repair_dir(path: str | Path) -> bool:
    """给目录补上可继承的权限（本账户 + SYSTEM + 管理员），并递归修子项。"""
    target = Path(path)
    if not target.exists():
        return False
    if os.name != "nt":
        try:
            os.chmod(target, 0o700)
            return True
        except OSError:
            return False
    sid = current_user_sid()
    args = [str(target), "/T", "/C", "/grant"]
    if sid:
        args.append(f"*{sid}:(OI)(CI)F")
    args += ["/grant", "*S-1-5-18:(OI)(CI)F", "/grant", "*S-1-5-32-544:(OI)(CI)F"]
    ok = _icacls(args)
    if ok:
        log.warning("已修复目录权限：%s", target)
    return ok


def ensure_writable(path: str | Path) -> bool:
    """探测目录是否可写；不可写就尝试修复一次。

    1.0.1 的教训：ACL 收紧一旦把目录写挂，程序第二次启动就起不来（日志都写不了）。
    所以每个要写的目录在用到之前先探一下，坏了自己修。
    """
    target = Path(path)
    key = str(target).lower()
    if key in _CHECKED:
        return True
    try:
        probe = target / ".lcsay-write-probe"
        probe.write_bytes(b"")
        probe.unlink()
        _CHECKED.add(key)
        return True
    except OSError:
        pass
    if not repair_dir(target):
        return False
    try:
        probe = target / ".lcsay-write-probe"
        probe.write_bytes(b"")
        probe.unlink()
        _CHECKED.add(key)
        return True
    except OSError as exc:
        log.error("目录仍不可写：%s（%s）", target, exc)
        return False
