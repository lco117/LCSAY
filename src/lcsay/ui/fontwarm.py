"""在后台线程里把 Qt 的字体库填满，主线程同时去导入界面模块、建引擎。

Qt 第一次遇到主字体里没有的字（符号、别的语种），或者字体是一串字体名时，会把系统里每个
字体家族都读一遍，看各自支持哪些文字。字体装得多的机器上要一两秒，原来就卡在建主窗口那一步。

这活可以放到别的线程（Qt 的字体库自带锁，字体引擎数据按线程分开），可经 PySide 调用时一直
攥着 GIL，主线程照样干等。所以用 ctypes 直接调 Qt6Gui.dll 导出的
`QFontDatabase::writingSystems()`：它会逐个填满所有字体家族，而 ctypes 调用期间放开 GIL。
主线程第一次用到字体时要是还没填完，会在 Qt 的锁上等它，结果不变。

只在 x64 的 Windows 上做（按值返回的约定是 x64 的）；找不到这个导出（换了 Qt 版本）就什么都不做。

在那之前要知道某个字体装没装，用 `installed()` 问 GDI，别去碰 Qt 的字体库（会在锁上等后台）。
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections.abc import Iterable
from ctypes import wintypes

log = logging.getLogger("ui.fonts")

#: `QList<QFontDatabase::WritingSystem> QFontDatabase::writingSystems()` 的 MSVC 修饰名
SYMBOL = "?writingSystems@QFontDatabase@@SA?AV?$QList@W4WritingSystem@QFontDatabase@@@@XZ"
#: 放返回值的地方：QList 本身 24 字节，多给一些
RESULT_BYTES = 64
#: 后台填字体库花了多久（毫秒）；没填完是 None。主窗口第一次用字要等它，写进启动日志
fill_ms: float | None = None


def _exported():
    """取到导出函数；不在 x64 Windows 上、或 Qt6Gui 里没有它时返回 None。"""
    if os.name != "nt" or "AMD64" not in sys.version:
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        handle = kernel32.GetModuleHandleW("Qt6Gui.dll")    # PySide6.QtGui 已经把它装进来了
        if not handle:
            return None
        fn = getattr(ctypes.WinDLL("Qt6Gui.dll", handle=handle), SYMBOL)
    except (OSError, AttributeError):
        return None
    fn.restype = ctypes.c_void_p
    fn.argtypes = [ctypes.c_void_p]             # 按值返回的类由调用方给地方，是隐藏的第一个参数
    return fn


def warm_in_background() -> threading.Thread | None:
    """开线程去填字体库。要在 QApplication 建好之后调；做不了返回 None。"""
    fn = _exported()
    if fn is None:
        return None

    def work() -> None:
        started = time.perf_counter()
        result = ctypes.create_string_buffer(RESULT_BYTES)
        try:
            fn(result)      # 返回的列表只有几十个枚举值，不去析构它，只漏这一小块
        except OSError as exc:
            log.info("后台填字体库失败：%s", exc)
            return
        global fill_ms
        fill_ms = (time.perf_counter() - started) * 1000

    thread = threading.Thread(target=work, name="font-warm", daemon=True)
    thread.start()
    return thread


class _LogFont(ctypes.Structure):
    _fields_ = [("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG),
                ("lfEscapement", wintypes.LONG), ("lfOrientation", wintypes.LONG),
                ("lfWeight", wintypes.LONG), ("lfItalic", wintypes.BYTE),
                ("lfUnderline", wintypes.BYTE), ("lfStrikeOut", wintypes.BYTE),
                ("lfCharSet", wintypes.BYTE), ("lfOutPrecision", wintypes.BYTE),
                ("lfClipPrecision", wintypes.BYTE), ("lfQuality", wintypes.BYTE),
                ("lfPitchAndFamily", wintypes.BYTE), ("lfFaceName", wintypes.WCHAR * 32)]


_DEFAULT_CHARSET = 1


def installed(families: Iterable[str]) -> set[str] | None:
    """这些字体族里哪些装在本机上（问 GDI，一个一毫秒上下）。不是 Windows 返回 None。"""
    if os.name != "nt":
        return None
    try:
        user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        user32.GetDC.restype = wintypes.HDC
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                           wintypes.DWORD, wintypes.LPARAM)
        gdi32.EnumFontFamiliesExW.restype = ctypes.c_int
        gdi32.EnumFontFamiliesExW.argtypes = [wintypes.HDC, ctypes.POINTER(_LogFont),
                                              callback_type, wintypes.LPARAM, wintypes.DWORD]
    except (OSError, AttributeError):
        return None
    found: set[str] = set()
    current = [""]

    def seen(_font, _metric, _kind, _param) -> int:
        found.add(current[0])
        return 0                                # 有一个就够了，别再列

    callback = callback_type(seen)
    dc = user32.GetDC(None)
    try:
        for family in families:
            if not family or len(family) >= 32:
                continue
            current[0] = family
            query = _LogFont(lfCharSet=_DEFAULT_CHARSET, lfFaceName=family)
            gdi32.EnumFontFamiliesExW(dc, ctypes.byref(query), callback, 0, 0)
    finally:
        user32.ReleaseDC(None, dc)
    return found
