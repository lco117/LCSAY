"""扬声器通道的另一种来源：只采某一个程序发出的声音（Windows 的按进程回环）。

走 `ActivateAudioInterfaceAsync("VAD\\Process_Loopback")`，连同子进程一起采，
不用装虚拟声卡，也和声音实际输出到哪个设备无关。Windows 10 2004（19041）起可用。

记住的是可执行文件名（如 `VRChat.exe`）而不是进程号：程序没开就等着，退出重开自动接上。
可以同时听几个程序（`ProcessMixStream`）：各采各的，混成一路再送出去。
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
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from ctypes import wintypes
from typing import Any

import numpy as np

from .audio import TARGET_SR, StreamResampler
from .audio_loop import SilenceFiller, chunk_stream, downmix
from .spatial import SpatialTracker, side_of, stereo_split
from .voice_split import StereoTap

log = logging.getLogger("audio_process")

MIN_BUILD = 19041
RATE = 48000
CHANNELS = 2
#: 设置里几个程序名之间的分隔符：Windows 文件名里不能有它
APP_SEP = "|"
MIX_WAIT_S = 0.15                 # 混音时最多等落后的那路这么久
MIX_MAX_BLOCKS = 8                # 一路最多攒这么多块（约 0.5 秒），再多丢最老的
FIND_INTERVAL_S = 1.0             # 目标程序没开时多久找一次

_IID_AUDIO_CLIENT = "{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}"
_IID_CAPTURE_CLIENT = "{C8ADBD64-E71E-48A0-A4DE-185C395CD317}"
#: 完成回调要应答的几个接口：IUnknown、IActivateAudioInterfaceCompletionHandler、IAgileObject
_HANDLER_IIDS = ("{00000000-0000-0000-C000-000000000046}",
                 "{41D949AB-9862-444A-80F6-C261334DA5EB}",
                 "{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")


def can_relay() -> bool:
    """能不能把别的程序的声音转送进 VB-CABLE：只有 Windows 上有。"""
    return os.name == "nt" and sys.getwindowsversion().build >= MIN_BUILD


def supported() -> bool:
    if sys.platform == "linux":
        from .linux import pulse

        return pulse.available()
    return can_relay()


def split_apps(text: str) -> list[str]:
    """设置里存的程序名（可能有几个）→ 列表；去空、去重（不分大小写）。"""
    found: dict[str, str] = {}
    for part in (text or "").split(APP_SEP):
        if part.strip():
            found.setdefault(part.strip().lower(), part.strip())
    return list(found.values())


def join_apps(exes: Iterable[str]) -> str:
    return APP_SEP.join(split_apps(APP_SEP.join(exes)))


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
    """进程号 → (父进程号, 可执行文件名)。Linux 上按名字录，用不着父进程，一律写 0。"""
    if sys.platform == "linux":
        from .linux.process import process_table

        return {pid: (0, name) for pid, name in process_table().items()}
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
    if not roots and sys.platform == "linux":
        roots = _sounding(exe)
    return min(roots) if roots else None


def _sounding(exe: str) -> set[int]:
    """进程表里对不上名字、但正以这个名字出声的程序（Flatpak 里的进程号也对不上）。"""
    from .linux import pulse

    with suppress(Exception):
        return {stream.pid for stream in pulse.streams() if stream.app.lower() == exe.lower()}
    return set()


def pids_of(exe: str) -> set[int]:
    """叫这个名字的所有进程号。声音从最上面那个进程采，窗口却可能是它的子进程开的。"""
    return {pid for pid, (_p, name) in _processes().items() if name.lower() == exe.lower()}


def find_pid_among(exe: str, exes: Iterable[str]) -> int | None:
    """同 `find_pid`，但它已经在另一个选中程序的进程树里时返回 None：
    采集连子进程一起采（Steam 开的游戏就在 Steam 的树里），再单独采一遍会叠出两份。"""
    pid = find_pid(exe)
    if pid is None:
        return None
    others = {p for p in (find_pid(e) for e in exes if e.lower() != exe.lower())
              if p is not None}
    return None if under_any(_processes(), pid, others) else pid


def under_any(table: dict[int, tuple[int, str]], pid: int, roots: set[int]) -> bool:
    """pid 的上级进程里有没有 `roots` 中的某一个（不算它自己）。"""
    seen = {pid}
    while pid in table:
        pid = table[pid][0]
        if pid in seen:
            return False
        if pid in roots:
            return True
        seen.add(pid)
    return False


def _window_pids() -> list[tuple[int, str]]:
    """任务栏上能看到的窗口（含最小化的）：(进程号, 标题)。收进托盘的不算。"""
    user, dwm = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi")
    visit = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [visit, wintypes.LPARAM]
    user.EnumChildWindows.argtypes = [wintypes.HWND, visit, wintypes.LPARAM]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetWindow.restype = wintypes.HWND
    user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                                          wintypes.DWORD]

    def read(func, hwnd) -> str:
        buffer = ctypes.create_unicode_buffer(256)
        func(hwnd, buffer, len(buffer))
        return buffer.value

    def owner_pid(hwnd) -> int:
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def hosted_pid(frame) -> int:
        """应用商店程序的外框属于系统进程，里面那个子窗口才是它自己的；找不到返回 0。"""
        found: list[int] = []

        def child(hwnd, _param) -> bool:
            if read(user.GetClassNameW, hwnd) == "Windows.UI.Core.CoreWindow":
                found.append(owner_pid(hwnd))
            return True

        user.EnumChildWindows(frame, visit(child), 0)
        return found[0] if found else 0

    out: list[tuple[int, str]] = []

    def top(hwnd, _param) -> bool:
        title = read(user.GetWindowTextW, hwnd).strip()
        if not title or not user.IsWindowVisible(hwnd):
            return True
        style = user.GetWindowLongW(hwnd, -20)                  # GWL_EXSTYLE
        # 工具窗口、没要求上任务栏的从属窗口（弹框之类）
        if style & 0x80 or (user.GetWindow(hwnd, 4) and not style & 0x40000):
            return True
        cloaked = wintypes.DWORD()
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        kind = read(user.GetClassNameW, hwnd)
        if cloaked.value or kind in ("Progman", "WorkerW"):     # 别的虚拟桌面 / 挂起的、桌面本身
            return True
        pid = hosted_pid(hwnd) if kind == "ApplicationFrameWindow" else owner_pid(hwnd)
        if pid:
            out.append((pid, title))
        return True

    user.EnumWindows(visit(top), 0)
    return out


def list_window_apps() -> list[tuple[str, str]]:
    """现在开着窗口的程序：(程序名, 一个窗口标题)，按名字排、不含自己。拿不到返回空列表。

    Linux 上列的是正开着声音的程序：Wayland 不让看别的程序的窗口。"""
    if not supported():
        return []
    try:
        if sys.platform == "linux":
            from .linux import pulse

            playing = {stream.app.lower(): (stream.app, stream.title)
                       for stream in pulse.streams()}
            return [playing[key] for key in sorted(playing)]
        table = _processes()
        mine = root_of(table, os.getpid())
        apps: dict[str, tuple[str, str]] = {}
        for pid, title in _window_pids():
            if pid in table and root_of(table, pid) != mine:
                exe = table[pid][1]
                apps.setdefault(exe.lower(), (exe, title))      # 靠前的窗口是最近用过的
        return [apps[key] for key in sorted(apps)]
    except Exception as exc:  # noqa: BLE001
        log.info("列举开着窗口的程序失败：%s", exc)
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


def capture(pid: int, on_packet: Callable[[np.ndarray], None], stop: threading.Event,
            alive: Callable[[], bool]) -> None:
    """阻塞采集 pid 的声音，每个数据包回调一次（48 kHz 交错双声道 float32）。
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
                        raw = np.zeros(frames.value * CHANNELS, dtype=np.float32)
                    else:
                        raw = np.frombuffer(ctypes.string_at(data, frames.value * align),
                                            dtype=np.float32)
                    done(frames.value)
                    on_packet(raw)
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


def _capturer_for(exe: str) -> Callable[..., None]:
    """Linux 上按程序名录，不按进程号：Proton、Flatpak 报给声音服务的进程号未必对得上。"""
    if sys.platform == "linux":
        from .linux import pulse

        return lambda _pid, on_packet, stop, alive: pulse.capture(exe, on_packet, stop, alive)
    return capture


class ProcessStream:
    """只听某个程序。`capturer` / `finder` 给测试替换。"""

    def __init__(self, exe: str, on_chunk: Callable[[np.ndarray], None],
                 blocksize_16k: int = 1024, target_sr: int = TARGET_SR,
                 finder: Callable[[str], int | None] = find_pid,
                 capturer: Callable[..., None] | None = None) -> None:
        if not supported():
            raise RuntimeError(
                "只听指定程序要用 pactl 和 parec（pulseaudio-utils）" if sys.platform == "linux"
                else "这个 Windows 版本不支持只听指定程序（需要 Windows 10 2004 以上）")
        self.exe = exe
        self.on_chunk = on_chunk
        self.block = int(blocksize_16k)
        self.error = ""
        self.attached = False                    # 现在有没有接上目标程序
        #: 下混之前量一遍左右声道（空间音频用）；由引擎在 start() 前挂上，没挂就不量
        self.spatial: SpatialTracker | None = None
        #: 另存一份左右声道（按方向分人用）；没挂就不存
        self.tap: StereoTap | None = None
        self._finder, self._capturer = finder, capturer or _capturer_for(exe)
        self._res = StreamResampler(RATE, int(target_sr))
        #: 系统 10 毫秒给一包。下游一次要 `block` 个点，攒够再一起算：少跑六倍的小计算，
        #: 出块的时刻不变
        self._packets: list[np.ndarray] = []
        self._held, self._batch = 0, self.block * RATE // int(target_sr)
        self._buf = np.zeros(0, dtype=np.float32)
        self._emit_lock = threading.Lock()
        self._filler = SilenceFiller(lambda chunk: self.on_chunk(chunk), self.block, target_sr)
        self._closing = threading.Event()
        self._threads: list[threading.Thread] = []

    def _packet(self, raw: np.ndarray) -> None:
        """采集线程：一包交错的双声道数据。"""
        with self._emit_lock:
            self._filler.mark(time.monotonic())
            self._packets.append(raw)
            self._held += raw.size // CHANNELS
            if self._held + self._buf.size * self._batch // self.block >= self._batch:
                self._flush()

    def _flush(self) -> None:
        raw = self._packets[0] if len(self._packets) == 1 else np.concatenate(self._packets)
        self._packets, self._held = [], 0
        self._measure(raw)
        chunks, self._buf = chunk_stream(self._res.process(downmix(raw, CHANNELS)), self._buf,
                                         self.block)
        for chunk in chunks:
            self.on_chunk(chunk)

    def _measure(self, raw: np.ndarray) -> None:
        if self.tap is not None:
            self.tap.feed(raw, CHANNELS, RATE)
        if self.spatial is not None:
            self.spatial.feed(*stereo_split(raw, CHANNELS), raw.size / CHANNELS / RATE,
                              side_of(raw, CHANNELS))

    def _run(self) -> None:
        while not self._closing.is_set():
            try:
                pid = self._finder(self.exe)
                if pid is not None:
                    self.attached = True
                    log.info("开始只听 %s（进程 %d）", self.exe, pid)
                    self._capturer(pid, self._packet, self._closing,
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

    def signal_stop(self) -> None:
        self._closing.set()

    def stop(self) -> None:
        self.signal_stop()
        for thread in self._threads:
            thread.join(timeout=4.0)
        self._threads = []


class ChunkMixer:
    """把几路等长的块加成一路。没声音的那路不送块，所以只等最近还在送的，且最多等一小会儿。"""

    def __init__(self, count: int, emit: Callable[[np.ndarray], None],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._emit, self._clock = emit, clock
        self._queues: list[deque[np.ndarray]] = [deque() for _ in range(count)]
        self._seen = [float("-inf")] * count
        self._lock = threading.Lock()

    def push(self, index: int, chunk: np.ndarray) -> None:
        with self._lock:
            now = self._clock()
            self._seen[index] = now
            self._queues[index].append(chunk)
            while any(self._queues):
                if any(not queue and now - seen < MIX_WAIT_S
                       for queue, seen in zip(self._queues, self._seen, strict=True)):
                    break
                blocks = [queue.popleft() for queue in self._queues if queue]
                self._emit(blocks[0] if len(blocks) == 1
                           else np.clip(np.sum(blocks, axis=0), -1.0, 1.0).astype(np.float32))
            for queue in self._queues:
                while len(queue) > MIX_MAX_BLOCKS:
                    queue.popleft()


class ProcessMixStream:
    """同时听几个程序，混成一路。契约同 `ProcessStream`。"""

    def __init__(self, exes: list[str], on_chunk: Callable[[np.ndarray], None],
                 blocksize_16k: int = 1024, target_sr: int = TARGET_SR,
                 finder: Callable[[str], int | None] | None = None,
                 capturer: Callable[..., None] | None = None) -> None:
        # Linux 上只录同名的声音，不带子进程，不会叠出两份
        find = finder or (find_pid if sys.platform == "linux"
                          else lambda exe: find_pid_among(exe, exes))
        mixer = ChunkMixer(len(exes), on_chunk)
        self.streams = [
            ProcessStream(exe, lambda chunk, i=index: mixer.push(i, chunk),  # type: ignore[misc]
                          blocksize_16k, target_sr, finder=find, capturer=capturer)
            for index, exe in enumerate(exes)]

    @property
    def spatial(self) -> SpatialTracker | None:
        return self.streams[0].spatial

    @spatial.setter
    def spatial(self, tracker: SpatialTracker | None) -> None:
        """几路量到同一处：声像按能量加权，自然偏向正在出声、更响的那个程序。"""
        for stream in self.streams:
            stream.spatial = tracker

    @property
    def error(self) -> str:
        return next((stream.error for stream in self.streams if stream.error), "")

    @property
    def attached(self) -> bool:
        return any(stream.attached for stream in self.streams)

    def start(self) -> None:
        for stream in self.streams:
            stream.start()

    def stop(self) -> None:
        for stream in self.streams:         # 先一起通知，再逐个等，不用一个个排队
            stream.signal_stop()
        for stream in self.streams:
            stream.stop()
