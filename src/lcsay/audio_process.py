"""扬声器通道的另一种来源：只采某一个程序发出的声音（Windows 的按进程回环）。

走 `ActivateAudioInterfaceAsync("VAD\\Process_Loopback")`，连同子进程一起采，
不用装虚拟声卡，也和声音实际输出到哪个设备无关。Windows 10 2004（19041）起可用。

记住的是可执行文件名（如 `VRChat.exe`）而不是进程号：程序没开就等着，退出重开自动接上。
对外契约和 `audio_loop.LoopbackStream` 一致：`start()` / `stop()` / `error`，
回调送 1024 点、16 kHz、单声道、float32 的块；没声音时补静音，好让最后一句能定稿。
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from ctypes import wintypes
from typing import Any

import numpy as np

from .audio import TARGET_SR, StreamResampler
from .audio_loop import SilenceFiller, chunk_stream, downmix

log = logging.getLogger("audio_process")

MIN_BUILD = 19041
RATE = 48000
CHANNELS = 2
FIND_INTERVAL_S = 1.0             # 目标程序没开时多久找一次

_CLSID_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_SESSION_MANAGER2 = "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}"
_IID_SESSION_CONTROL2 = "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}"
_IID_AUDIO_CLIENT = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
_IID_CAPTURE_CLIENT = "{C8ADBD64-E71E-48A0-A4DE-185C395CD317}"
#: 完成回调要应答的几个接口：IUnknown、IActivateAudioInterfaceCompletionHandler、IAgileObject
_HANDLER_IIDS = ("{00000000-0000-0000-C000-000000000046}",
                 "{41D949AB-9862-444A-80F6-C261334DA5EB}",
                 "{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")


def supported() -> bool:
    return os.name == "nt" and sys.getwindowsversion().build >= MIN_BUILD


# ---------------------------------------------------------------- COM 小工具

class _Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]


def _guid(text: str) -> _Guid:
    value = _Guid()
    ctypes.OleDLL("ole32").CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(value))
    return value


def _call(obj: ctypes.c_void_p, index: int, *argtypes: Any) -> Callable[..., int]:
    """调 COM 对象虚表里第 index 个方法。"""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    func = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])
    return lambda *args: func(obj, *args)


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} 失败（0x{hr & 0xFFFFFFFF:08X}）")


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        _call(obj, 2)()


@contextmanager
def _com() -> Iterator[None]:
    started = ctypes.windll.ole32.CoInitializeEx(None, 0) in (0, 1)
    try:
        yield
    finally:
        if started:
            ctypes.windll.ole32.CoUninitialize()


# ---------------------------------------------------------------- 进程

class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


def _processes() -> dict[int, tuple[int, str]]:
    """进程号 → (父进程号, 可执行文件名)。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    out: dict[int, tuple[int, str]] = {}
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            out[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            ok = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return out


def root_of(table: dict[int, tuple[int, str]], pid: int) -> int:
    """沿父进程往上找同名的最老一个：浏览器、Discord 的声音在子进程里，从根上采才全。"""
    seen = {pid}
    while pid in table:
        parent, exe = table[pid]
        if parent in seen or parent not in table or table[parent][1].lower() != exe.lower():
            break
        seen.add(parent)
        pid = parent
    return pid


def find_pid(exe: str) -> int | None:
    """叫这个名字的程序的根进程号；没在运行返回 None。多开时取进程号最小的那棵。"""
    table = _processes()
    roots = {root_of(table, pid) for pid, (_p, name) in table.items()
             if name.lower() == exe.lower()}
    return min(roots) if roots else None


def _session_pids() -> list[int]:
    """所有播放设备上开着声音会话的进程号。"""
    pids: list[int] = []
    ole32 = ctypes.OleDLL("ole32")
    with _com():
        enumerator = ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_ENUMERATOR)), None, 23,
                               ctypes.byref(_guid(_IID_ENUMERATOR)), ctypes.byref(enumerator))
        devices = ctypes.c_void_p()
        try:
            _check(_call(enumerator, 3, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)(
                0, 1, ctypes.byref(devices)), "EnumAudioEndpoints")
            count = ctypes.c_uint()
            _call(devices, 3, ctypes.c_void_p)(ctypes.byref(count))
            for d in range(count.value):
                device, manager, sessions = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
                try:
                    _call(devices, 4, ctypes.c_uint, ctypes.c_void_p)(d, ctypes.byref(device))
                    if _call(device, 3, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                             ctypes.c_void_p)(ctypes.byref(_guid(_IID_SESSION_MANAGER2)), 23,
                                              None, ctypes.byref(manager)) < 0:
                        continue
                    if _call(manager, 5, ctypes.c_void_p)(ctypes.byref(sessions)) < 0:
                        continue
                    total = ctypes.c_int()
                    _call(sessions, 3, ctypes.c_void_p)(ctypes.byref(total))
                    for n in range(total.value):
                        control, control2 = ctypes.c_void_p(), ctypes.c_void_p()
                        try:
                            _call(sessions, 4, ctypes.c_int, ctypes.c_void_p)(
                                n, ctypes.byref(control))
                            if _call(control, 0, ctypes.c_void_p, ctypes.c_void_p)(
                                    ctypes.byref(_guid(_IID_SESSION_CONTROL2)),
                                    ctypes.byref(control2)) < 0:
                                continue
                            pid = wintypes.DWORD()
                            _call(control2, 14, ctypes.c_void_p)(ctypes.byref(pid))
                            if pid.value:                 # 0 是系统提示音
                                pids.append(pid.value)
                        finally:
                            _release(control2)
                            _release(control)
                finally:
                    _release(sessions)
                    _release(manager)
                    _release(device)
        finally:
            _release(devices)
            _release(enumerator)
    return pids


def list_audio_apps() -> list[str]:
    """现在开着声音会话的程序名（去重、按名字排），不含自己。拿不到返回空列表。"""
    if not supported():
        return []
    try:
        table = _processes()
        mine = root_of(table, os.getpid())
        names: dict[str, str] = {}
        for pid in _session_pids():
            if pid in table and root_of(table, pid) != mine:
                names.setdefault(table[pid][1].lower(), table[pid][1])
        return sorted(names.values(), key=str.lower)
    except Exception as exc:  # noqa: BLE001
        log.info("列举发声的程序失败：%s", exc)
        return []


# ---------------------------------------------------------------- 采集

class _ActivationParams(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("pid", wintypes.DWORD), ("mode", ctypes.c_int)]


class _PropVariantBlob(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("size", ctypes.c_ulong), ("data", ctypes.c_void_p)]


class _WaveFormat(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_ushort), ("channels", ctypes.c_ushort),
                ("rate", ctypes.c_uint), ("bytes_per_s", ctypes.c_uint),
                ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("extra", ctypes.c_ushort)]


class _CompletionHandler:
    """`ActivateAudioInterfaceAsync` 要的回调对象：手搭一张虚表，完成时置事件。"""

    def __init__(self) -> None:
        self.done = threading.Event()
        iids = [bytes(_guid(t).data) for t in _HANDLER_IIDS]
        qi_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_void_p))
        ref_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        done_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)

        def query(this, riid, out) -> int:
            if ctypes.string_at(riid, 16) in iids:
                out[0] = this
                return 0
            out[0] = None
            return -2147467262                      # E_NOINTERFACE

        def completed(_this, _operation) -> int:
            self.done.set()
            return 0

        self._funcs = (qi_type(query), ref_type(lambda _t: 1), ref_type(lambda _t: 1),
                       done_type(completed))
        self._table = (ctypes.c_void_p * 4)(*[ctypes.cast(f, ctypes.c_void_p)
                                              for f in self._funcs])
        self._object = ctypes.c_void_p(ctypes.addressof(self._table))
        self.pointer = ctypes.addressof(self._object)


def _activate(pid: int) -> ctypes.c_void_p:
    """拿到只采 pid 这棵进程树的 IAudioClient。"""
    params = _ActivationParams(1, pid, 0)           # PROCESS_LOOPBACK, INCLUDE_TREE
    prop = _PropVariantBlob(65, 0, 0, 0, ctypes.sizeof(params), ctypes.addressof(params))
    handler = _CompletionHandler()
    operation = ctypes.c_void_p()
    activate = ctypes.WinDLL("mmdevapi").ActivateAudioInterfaceAsync
    activate.restype = ctypes.c_long
    activate.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p]
    _check(activate("VAD\\Process_Loopback", ctypes.byref(_guid(_IID_AUDIO_CLIENT)),
                    ctypes.byref(prop), handler.pointer, ctypes.byref(operation)),
           "ActivateAudioInterfaceAsync")
    try:
        if not handler.done.wait(3.0):
            raise OSError("等系统激活采集接口超时")
        result, client = ctypes.c_long(), ctypes.c_void_p()
        _check(_call(operation, 3, ctypes.c_void_p, ctypes.c_void_p)(
            ctypes.byref(result), ctypes.byref(client)), "GetActivateResult")
        _check(result.value, "激活按程序采集")
        return client
    finally:
        _release(operation)


def capture(pid: int, on_pcm: Callable[[np.ndarray], None], stop: threading.Event,
            alive: Callable[[], bool]) -> None:
    """阻塞采集 pid 的声音，每个数据包回调一次（48 kHz 单声道 float32）。
    `stop` 置位或 `alive()` 变假就返回。"""
    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    with _com():
        client = _activate(pid)
        service = ctypes.c_void_p()
        event = kernel.CreateEventW(None, False, False, None)
        try:
            align = CHANNELS * 4
            fmt = _WaveFormat(3, CHANNELS, RATE, RATE * align, align, 32, 0)    # 浮点
            # 共享模式；回环 | 事件回调 | 自动换算格式
            _check(_call(client, 3, ctypes.c_int, wintypes.DWORD, ctypes.c_longlong,
                         ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p)(
                0, 0x00020000 | 0x00040000 | 0x80000000, 2_000_000, 0,
                ctypes.byref(fmt), None), "IAudioClient.Initialize")
            _check(_call(client, 13, wintypes.HANDLE)(event), "SetEventHandle")
            _check(_call(client, 14, ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.byref(_guid(_IID_CAPTURE_CLIENT)), ctypes.byref(service)), "GetService")
            _check(_call(client, 10)(), "Start")
            next_size = _call(service, 5, ctypes.c_void_p)
            get = _call(service, 3, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_void_p)
            done = _call(service, 4, ctypes.c_uint)
            checked = time.monotonic()
            while not stop.is_set():
                kernel.WaitForSingleObject(event, 100)
                packet = ctypes.c_uint()
                _check(next_size(ctypes.byref(packet)), "GetNextPacketSize")
                while packet.value and not stop.is_set():
                    data, frames, flags = ctypes.c_void_p(), ctypes.c_uint(), wintypes.DWORD()
                    _check(get(ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags),
                               None, None), "GetBuffer")
                    if flags.value & 2:                  # AUDCLNT_BUFFERFLAGS_SILENT
                        pcm = np.zeros(frames.value, dtype=np.float32)
                    else:
                        raw = ctypes.string_at(data, frames.value * align)
                        pcm = downmix(np.frombuffer(raw, dtype=np.float32), CHANNELS)
                    done(frames.value)
                    on_pcm(pcm)
                    _check(next_size(ctypes.byref(packet)), "GetNextPacketSize")
                if time.monotonic() - checked > FIND_INTERVAL_S:
                    checked = time.monotonic()
                    if not alive():
                        break
            _call(client, 11)()
        finally:
            _release(service)
            _release(client)
            kernel.CloseHandle(event)


class ProcessStream:
    """只听某个程序。`capturer` / `finder` 给测试替换。"""

    def __init__(self, exe: str, on_chunk: Callable[[np.ndarray], None],
                 blocksize_16k: int = 1024, target_sr: int = TARGET_SR,
                 finder: Callable[[str], int | None] = find_pid,
                 capturer: Callable[..., None] = capture) -> None:
        if not supported():
            raise RuntimeError("这个 Windows 版本不支持只听指定程序（需要 Windows 10 2004 以上）")
        self.exe = exe
        self.on_chunk = on_chunk
        self.block = int(blocksize_16k)
        self.error = ""
        self.attached = False                    # 现在有没有接上目标程序
        self._finder, self._capturer = finder, capturer
        self._res = StreamResampler(RATE, int(target_sr))
        self._buf = np.zeros(0, dtype=np.float32)
        self._emit_lock = threading.Lock()
        self._filler = SilenceFiller(lambda chunk: self.on_chunk(chunk), self.block, target_sr)
        self._closing = threading.Event()
        self._threads: list[threading.Thread] = []

    def _emit(self, pcm: np.ndarray) -> None:
        with self._emit_lock:
            self._filler.mark(time.monotonic())
            chunks, self._buf = chunk_stream(self._res.process(pcm), self._buf, self.block)
            for chunk in chunks:
                self.on_chunk(chunk)

    def _run(self) -> None:
        while not self._closing.is_set():
            try:
                pid = self._finder(self.exe)
                if pid is not None:
                    self.attached = True
                    log.info("开始只听 %s（进程 %d）", self.exe, pid)
                    self._capturer(pid, self._emit, self._closing,
                                   lambda p=pid: self._finder(self.exe) == p)
                    self.error = ""
            except Exception as exc:  # noqa: BLE001
                if str(exc) != self.error:
                    log.warning("只听 %s 失败：%s", self.exe, exc)
                self.error = str(exc)
            self.attached = False
            self._closing.wait(FIND_INTERVAL_S)

    def _fill_silence(self) -> None:
        while not self._closing.wait(0.05):
            with suppress(Exception), self._emit_lock:
                self._filler.tick(time.monotonic())

    def start(self) -> None:
        self._closing.clear()
        self._threads = [threading.Thread(target=self._run, name="process-loopback", daemon=True),
                         threading.Thread(target=self._fill_silence, name="process-silence",
                                          daemon=True)]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._closing.set()
        for thread in self._threads:
            thread.join(timeout=4.0)
        self._threads = []
