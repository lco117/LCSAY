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
    except Exception as exc:                    # noqa: BLE001 - 存不了就存明文，别让保存失败
        log.warning("DPAPI 加密失败，这次按明文保存：%s", exc)
        return value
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


def _harden_windows(path: Path) -> None:
    user = (os.environ.get("USERNAME") or "").strip()
    domain = (os.environ.get("USERDOMAIN") or "").strip()
    if not user:
        return
    who = "%s\\%s" % (domain, user) if domain else user
    args = ["icacls", str(path), "/inheritance:r"]
    # 当前用户 + SYSTEM + Administrators；SID 写法避开本地化账户名
    for grant in (f"{who}:F", "*S-1-5-18:F", "*S-1-5-32-544:F"):
        args += ["/grant:r", grant]
    subprocess.run(args, capture_output=True, timeout=20, check=False,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def harden(path: str | Path) -> None:
    """把 ACL 收紧到「只有本人（加 SYSTEM/管理员）能读」；每个路径只做一次。"""
    target = Path(path)
    key = str(target).lower()
    if key in _HARDENED:
        return
    try:
        if not target.exists():
            return
        if os.name == "nt":
            _harden_windows(target)
        else:
            os.chmod(target, 0o700 if target.is_dir() else 0o600)
        _HARDENED.add(key)
    except Exception as exc:                    # noqa: BLE001 - 平台差异/权限受限都不该打断保存
        log.info("收紧 ACL 失败（不影响使用）：%s", exc)
