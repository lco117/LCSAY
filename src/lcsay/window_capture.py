"""向系统要一扇窗口的画面（Windows.Graphics.Capture，录屏软件抓窗口用的也是它）。

有没有边框、被不被别的窗口挡着都一样，盖在上面的字幕和通知不会进来；最小化了就没有画面。
只问系统要，不碰那个程序。用 ctypes 直接调系统自带的接口，不加依赖。

虚函数表里的位置按 Windows SDK 的 windows.graphics.capture.h / d3d11.h 的声明顺序。
"""

from __future__ import annotations

import ctypes
import functools
import logging
import sys
import threading
import time
from ctypes import wintypes

import numpy as np

from .audio_process import _call, _check, _guid, _release

log = logging.getLogger("window.capture")

#: 从这一版系统（Windows 11）起可以不在被抓的窗口四周画黄框；最多等系统答复这么久
BORDERLESS_BUILD, ASK_S = 22000, 2.0
#: 刚开始抓时最多等第一张多久、之后最多等新的一张多久
FIRST_S, NEXT_S = 0.6, 0.15
POLL_S = 0.004
#: 系统那头最多替我们存几张。满了就不再往里放，没人来取时不花力气
BUFFERS = 2

_ITEM = "Windows.Graphics.Capture.GraphicsCaptureItem"
_POOL = "Windows.Graphics.Capture.Direct3D11CaptureFramePool"
_ACCESS = "Windows.Graphics.Capture.GraphicsCaptureAccess"
_IID_ITEM_INTEROP = "{3628E81B-3CAC-4C60-B7F4-23CE0E0C3356}"
_IID_ITEM = "{79C3F95B-31F7-4EC2-A464-632EF5D30760}"
_IID_POOL_STATICS2 = "{589B103F-6BBC-5DF5-A991-02E28B3B66D5}"
_IID_SESSION2 = "{2C39AE40-7D2E-5044-804E-8B6799D4CF9E}"
_IID_SESSION3 = "{F2CDD966-22AE-5EA1-9596-3A289344C3BE}"
_IID_ACCESS = "{743ED370-06EC-5040-A58A-901F0F757095}"
_IID_ASYNC_INFO = "{00000036-0000-0000-C000-000000000046}"
_IID_CLOSABLE = "{30D5A829-7FA4-4026-83BB-D75BAE4EA99E}"
_IID_DXGI_ACCESS = "{A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1}"
_IID_DXGI_DEVICE = "{54EC77FA-1377-44E6-8C32-88FD5F44C84C}"
_IID_RT_DEVICE = "{A37624AB-8D5F-4650-9D3E-9EAE3D9BC670}"
_IID_TEXTURE2D = "{6F15AAF2-D208-4E89-9AB4-489535D34F9C}"
_IID_MULTITHREAD = "{9B7E4E00-342C-4106-A19F-4F2704F689F0}"

_BGRA8 = 87                             # DXGI 与 WinRT 里是同一个编号
_DRIVER_HARDWARE, _BGRA_SUPPORT, _SDK_VERSION = 1, 0x20, 7
_USAGE_STAGING, _CPU_READ, _MAP_READ = 3, 0x20000, 1
_FRAME_BOUNDS = 9                       # DWMWA_EXTENDED_FRAME_BOUNDS
_BORDERLESS, _WAITING, _DONE, _ALLOWED = 0, 0, 1, 4     # 申请哪一项、办到哪一步、答复

_Out = ctypes.POINTER(ctypes.c_void_p)


class _Size(ctypes.Structure):
    _fields_ = [("width", ctypes.c_int32), ("height", ctypes.c_int32)]


class _Box(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint) for name in (
        "left", "top", "front", "right", "bottom", "back")]


class _TextureDesc(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint) for name in (
        "Width", "Height", "MipLevels", "ArraySize", "Format", "SampleCount",
        "SampleQuality", "Usage", "BindFlags", "CPUAccessFlags", "MiscFlags")]


class _Mapped(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("pitch", ctypes.c_uint), ("depth", ctypes.c_uint)]


_factories: dict[str, ctypes.c_void_p] = {}
_factories_lock = threading.Lock()


def _factory(name: str, iid: str) -> ctypes.c_void_p:
    """系统里 `name` 这个类的入口。取一次就一直留着，不用释放。"""
    with _factories_lock:
        if name not in _factories:
            _factories[name] = _load_factory(name, iid)
        return _factories[name]


def _load_factory(name: str, iid: str) -> ctypes.c_void_p:
    combase = ctypes.WinDLL("combase")
    if not _factories:      # 让这些接口在哪个线程里都能用，开和关不在同一个线程也没事
        _check(combase.CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p())), "准备 COM")
    combase.WindowsCreateString.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, _Out]
    combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    combase.RoGetActivationFactory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, _Out]
    text, out = ctypes.c_void_p(), ctypes.c_void_p()
    _check(combase.WindowsCreateString(name, len(name), ctypes.byref(text)), "准备名字")
    try:
        _check(combase.RoGetActivationFactory(text, ctypes.byref(_guid(iid)), ctypes.byref(out)),
               "系统不支持抓窗口，打开接口")
    finally:
        combase.WindowsDeleteString(text)
    return out


def _query(obj: ctypes.c_void_p, iid: str) -> ctypes.c_void_p | None:
    """同一个对象的另一套接口；没有就返回 None。"""
    out = ctypes.c_void_p()
    hr = _call(obj, 0, ctypes.c_void_p, _Out)(ctypes.byref(_guid(iid)), ctypes.byref(out))
    return out if hr >= 0 and out else None


def _need(obj: ctypes.c_void_p, iid: str, what: str) -> ctypes.c_void_p:
    found = _query(obj, iid)
    if found is None:
        raise OSError(f"{what} 失败（没有这个接口）")
    return found


@functools.lru_cache(maxsize=1)
def borderless() -> bool:
    """抓的时候能不能不在窗口四周画黄框。Windows 10 去不掉；Windows 11 要先向系统申请，
    用户在系统设置里关掉过就不许。不会弹窗，问一次就记住。"""
    if sys.platform != "win32" or sys.getwindowsversion().build < BORDERLESS_BUILD:
        return False
    try:
        allowed = _ask_borderless()
    except OSError as exc:
        log.info("问不到能不能去掉黄框：%s", exc)
        return False
    if not allowed:
        log.info("系统不许去掉抓窗口时的黄框")
    return allowed


def _ask_borderless() -> bool:
    asking, step, answer = ctypes.c_void_p(), ctypes.c_int(_WAITING), ctypes.c_int()
    number = ctypes.POINTER(ctypes.c_int)
    _check(_call(_factory(_ACCESS, _IID_ACCESS), 6, ctypes.c_int, _Out)(
        _BORDERLESS, ctypes.byref(asking)), "申请")
    try:
        info = _need(asking, _IID_ASYNC_INFO, "申请")
        try:
            until = time.monotonic() + ASK_S
            while step.value == _WAITING and time.monotonic() < until:
                time.sleep(POLL_S)
                _check(_call(info, 7, number)(ctypes.byref(step)), "等答复")
        finally:
            _release(info)
        if step.value != _DONE:
            return False
        _check(_call(asking, 8, number)(ctypes.byref(answer)), "读答复")
        return answer.value == _ALLOWED
    finally:
        _release(asking)


def _shut(obj: ctypes.c_void_p) -> None:
    """明确告诉系统不用了，再放掉。"""
    if not obj:
        return
    closable = _query(obj, _IID_CLOSABLE)
    if closable is not None:
        _call(closable, 6)()
        _release(closable)
    _release(obj)


class WindowStream:
    """一扇窗口的画面：开着时系统把新的一张放进来，`grab` 取现在的那张。

    同一时间只能一个线程用。换了窗口、窗口大小变了会自己重开；不用了就 `close`。
    """

    def __init__(self) -> None:
        # 没有就是空指针
        self._device = ctypes.c_void_p()
        self._context = ctypes.c_void_p()
        self._rt_device = ctypes.c_void_p()
        self._item = ctypes.c_void_p()                  # 选中的窗口
        self._pool = ctypes.c_void_p()
        self._session = ctypes.c_void_p()
        self._staging = ctypes.c_void_p()               # CPU 读得到的那张
        self._staging_size = (0, 0)
        self._hwnd = 0
        self._size = (0, 0)                             # 整扇窗口，含标题栏和边框
        self._view = np.zeros((0, 0, 4), dtype=np.uint8)

    def grab(self, hwnd: int) -> np.ndarray | None:
        """（高, 宽, 4；BGRA），只有窗口里面那块，不含标题栏和边框。**下一次抓之前有效**。

        没有画面（最小化、刚好在改大小）返回 None；系统不支持、显卡出错抛 `OSError`。
        """
        if hwnd != self._hwnd:
            self._forget()
        while True:
            fresh = not self._session
            if fresh:
                self._start(hwnd)
            frame = self._newest(FIRST_S if fresh else NEXT_S)
            if frame is not None:
                try:
                    if self._read(frame, hwnd):
                        return self._view
                finally:
                    _release(frame)
            # 窗口大小变了，或者一直没有新的一张：重开一次，系统会马上给现在的画面
            self._stop()
            if fresh:
                return None

    # ------------------------------------------------------------ 开和关

    def _open_device(self) -> None:
        create = ctypes.WinDLL("d3d11").D3D11CreateDevice
        create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
                           ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, _Out,
                           ctypes.c_void_p, _Out]
        create.restype = ctypes.c_long
        device, context = ctypes.c_void_p(), ctypes.c_void_p()
        _check(create(None, _DRIVER_HARDWARE, None, _BGRA_SUPPORT, None, 0, _SDK_VERSION,
                      ctypes.byref(device), None, ctypes.byref(context)), "创建 Direct3D 设备")
        self._device, self._context = device, context
        guard = _query(device, _IID_MULTITHREAD)        # 系统那头在别的线程里也用这个设备
        if guard is not None:
            _call(guard, 5, wintypes.BOOL)(True)
            _release(guard)
        dxgi = _need(device, _IID_DXGI_DEVICE, "取显卡接口")
        try:
            wrap = ctypes.WinDLL("d3d11").CreateDirect3D11DeviceFromDXGIDevice
            wrap.argtypes, wrap.restype = [ctypes.c_void_p, _Out], ctypes.c_long
            plain = ctypes.c_void_p()
            _check(wrap(dxgi, ctypes.byref(plain)), "包装 Direct3D 设备")
        finally:
            _release(dxgi)
        try:
            self._rt_device = _need(plain, _IID_RT_DEVICE, "包装 Direct3D 设备")
        finally:
            _release(plain)

    def _select(self, hwnd: int) -> None:
        """选中窗口。系统每选一次要 60 毫秒，还留一个句柄不还，所以同一扇窗口只选一次。"""
        if not self._rt_device:
            self.close()                        # 上次只建成一半的先清掉
            self._open_device()
        item, size = ctypes.c_void_p(), _Size()
        interop = _factory(_ITEM, _IID_ITEM_INTEROP)
        _check(_call(interop, 3, ctypes.c_void_p, ctypes.c_void_p, _Out)(
            hwnd, ctypes.byref(_guid(_IID_ITEM)), ctypes.byref(item)), "选中窗口")
        self._item, self._hwnd = item, hwnd
        _check(_call(item, 7, ctypes.POINTER(_Size))(ctypes.byref(size)), "读窗口大小")
        self._size = (size.width, size.height)

    def _start(self, hwnd: int) -> None:
        if not self._item:
            self._select(hwnd)
        pool, session = ctypes.c_void_p(), ctypes.c_void_p()
        pools = _factory(_POOL, _IID_POOL_STATICS2)
        _check(_call(pools, 6, ctypes.c_void_p, ctypes.c_int, ctypes.c_int32, _Size, _Out)(
            self._rt_device, _BGRA8, BUFFERS, _Size(*self._size), ctypes.byref(pool)), "准备画面")
        self._pool = pool
        _check(_call(pool, 10, ctypes.c_void_p, _Out)(self._item, ctypes.byref(session)),
               "准备抓窗口")
        self._session = session
        for iid in (_IID_SESSION2, _IID_SESSION3):      # 鼠标、黄框都不要；旧系统没有就算了
            more = _query(session, iid)
            if more is not None:
                _call(more, 7, ctypes.c_ubyte)(0)
                _release(more)
        _check(_call(session, 6)(), "开始抓窗口")

    def _stop(self) -> None:
        session, self._session = self._session, ctypes.c_void_p()
        pool, self._pool = self._pool, ctypes.c_void_p()
        _shut(session)
        _shut(pool)

    def _forget(self) -> None:
        """不抓这扇窗口了。"""
        self._stop()
        item, self._item, self._hwnd = self._item, ctypes.c_void_p(), 0
        _release(item)

    def close(self) -> None:
        """不抓了，全部放掉。之前给出去的画面不能再用。"""
        self._forget()
        self._view = np.zeros((0, 0, 4), dtype=np.uint8)
        self._staging_size = (0, 0)
        for name in ("_staging", "_rt_device", "_context", "_device"):
            held = getattr(self, name)
            setattr(self, name, ctypes.c_void_p())
            _release(held)

    # ------------------------------------------------------------ 取画面

    def _next(self) -> ctypes.c_void_p | None:
        frame = ctypes.c_void_p()
        _check(_call(self._pool, 7, _Out)(ctypes.byref(frame)), "取画面")
        return frame if frame else None

    def _newest(self, wait_s: float) -> ctypes.c_void_p | None:
        """现在这一刻的画面。存着的那几张是上次取完就放进来的，都是旧的，丢掉再等新的。"""
        for _ in range(BUFFERS):
            old = self._next()
            if old is None:
                break
            _release(old)
        until = time.monotonic() + wait_s
        while True:
            frame = self._next()
            if frame is not None or time.monotonic() >= until:
                return frame
            time.sleep(POLL_S)

    def _read(self, frame: ctypes.c_void_p, hwnd: int) -> bool:
        """把窗口里面那块读进 `_view`。窗口大小变了返回 False。"""
        size = _Size()
        _check(_call(frame, 8, ctypes.POINTER(_Size))(ctypes.byref(size)), "读画面大小")
        if (size.width, size.height) != self._size:
            self._size = (size.width, size.height)      # 重开时按这个大小准备
            return False
        box = _inside(hwnd, size.width, size.height)
        if box is None:
            return False
        surface, texture = ctypes.c_void_p(), ctypes.c_void_p()
        _check(_call(frame, 6, _Out)(ctypes.byref(surface)), "取画面")
        try:
            access = _need(surface, _IID_DXGI_ACCESS, "取画面")
            try:
                _check(_call(access, 3, ctypes.c_void_p, _Out)(
                    ctypes.byref(_guid(_IID_TEXTURE2D)), ctypes.byref(texture)), "取画面")
            finally:
                _release(access)
        finally:
            _release(surface)
        try:
            self._copy(texture, box)
        finally:
            _release(texture)
        return True

    def _copy(self, texture: ctypes.c_void_p, box: _Box) -> None:
        width, height = box.right - box.left, box.bottom - box.top
        if self._staging_size != (width, height):
            old, self._staging, self._staging_size = self._staging, ctypes.c_void_p(), (0, 0)
            _release(old)
            desc = _TextureDesc(width, height, 1, 1, _BGRA8, 1, 0, _USAGE_STAGING, 0, _CPU_READ, 0)
            made = ctypes.c_void_p()
            _check(_call(self._device, 5, ctypes.POINTER(_TextureDesc), ctypes.c_void_p, _Out)(
                ctypes.byref(desc), None, ctypes.byref(made)), "创建读回纹理")
            self._staging, self._staging_size = made, (width, height)
            self._view = np.empty((height, width, 4), dtype=np.uint8)
        _call(self._context, 46, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
              ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(_Box))(
            self._staging, 0, 0, 0, 0, texture, 0, ctypes.byref(box))
        mapped = _Mapped()
        _check(_call(self._context, 14, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                     ctypes.c_uint, ctypes.POINTER(_Mapped))(
            self._staging, 0, _MAP_READ, 0, ctypes.byref(mapped)), "读取画面")
        try:
            raw = (ctypes.c_ubyte * (mapped.pitch * height)).from_address(mapped.data)
            rows = np.frombuffer(raw, dtype=np.uint8).reshape(height, mapped.pitch)
            np.copyto(self._view, rows[:, :width * 4].reshape(height, width, 4))
        finally:
            _call(self._context, 15, ctypes.c_void_p, ctypes.c_uint)(self._staging, 0)


def _inside(hwnd: int, width: int, height: int) -> _Box | None:
    """窗口里面那块在整扇窗口画面里的位置：去掉标题栏和边框。"""
    user32, handle = ctypes.WinDLL("user32"), ctypes.c_void_p
    user32.GetClientRect.argtypes = [handle, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [handle, ctypes.POINTER(wintypes.POINT)]
    bounds = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute
    bounds.argtypes = [handle, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    inner, corner, outer = wintypes.RECT(), wintypes.POINT(), wintypes.RECT()
    if (not user32.GetClientRect(hwnd, ctypes.byref(inner))
            or not user32.ClientToScreen(hwnd, ctypes.byref(corner))
            or bounds(hwnd, _FRAME_BOUNDS, ctypes.byref(outer), ctypes.sizeof(outer)) < 0):
        return None
    return _crop((corner.x - outer.left, corner.y - outer.top), (inner.right, inner.bottom),
                 (width, height))


def _crop(corner: tuple[int, int], inner: tuple[int, int], whole: tuple[int, int]) -> _Box | None:
    """里面那块从 `corner` 开始、有 `inner` 那么大，超出整张画面的部分不要。"""
    left, top = max(0, corner[0]), max(0, corner[1])
    right, bottom = min(whole[0], left + inner[0]), min(whole[1], top + inner[1])
    if right - left < 8 or bottom - top < 8:
        return None
    return _Box(left, top, 0, right, bottom, 1)
