"""气泡看板里电脑状态和正在播放的音乐从哪来。

读取放在后台线程：有人来要值时才开始采样，一阵子没人要就自己停。任何一项读不到就是
None，由排版那边显示成「—」。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from .board import duration

log = logging.getLogger("board")

SAMPLE_S = 2.0
IDLE_STOP_S = 10.0
_PLAYING = 4                  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing


class CpuMeter:
    """两次取样之间的整机 CPU 占用。"""

    def __init__(self) -> None:
        self._last: tuple[int, int] | None = None

    def read(self) -> float | None:
        import ctypes
        from ctypes import wintypes

        idle, kernel, user = (wintypes.FILETIME() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        ticks = [(t.dwHighDateTime << 32) | t.dwLowDateTime for t in (idle, kernel, user)]
        now = (ticks[0], ticks[1] + ticks[2])          # 内核时间里含空闲
        last, self._last = self._last, now
        if last is None or now[1] <= last[1]:
            return None
        return min(1.0, max(0.0, 1 - (now[0] - last[0]) / (now[1] - last[1])))


def memory() -> tuple[float, float, float] | None:
    """(占用比例, 已用 GB, 总量 GB)。"""
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                    *((name, ctypes.c_ulonglong) for name in
                      ("total", "free", "page_total", "page_free", "virtual_total",
                       "virtual_free", "extended"))]

    status = Status()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) or not status.total:
        return None
    used = status.total - status.free
    return used / status.total, used / 2**30, status.total / 2**30


def cpu_name() -> str:
    """CPU 型号：注册表里就有，不用手填。"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            raw = str(winreg.QueryValueEx(key, "ProcessorNameString")[0])
    except (OSError, ImportError):
        return ""
    for junk in ("(R)", "(TM)", "(tm)", "CPU ", "Processor"):
        raw = raw.replace(junk, "")
    return " ".join(raw.split())


class NvidiaGpu:
    """NVIDIA 显卡走驱动自带的 nvml.dll；没有这张卡就一直返回 None。"""

    def __init__(self) -> None:
        import ctypes

        self._lib: Any = None
        self._handle = ctypes.c_void_p()
        self.name = ""
        try:
            lib = ctypes.WinDLL("nvml.dll")
            if lib.nvmlInit_v2() or lib.nvmlDeviceGetHandleByIndex_v2(
                    0, ctypes.byref(self._handle)):
                return
            buffer = ctypes.create_string_buffer(96)
            if not lib.nvmlDeviceGetName(self._handle, buffer, len(buffer)):
                self.name = buffer.value.decode("utf-8", "replace")
            self._lib = lib
        except (OSError, AttributeError) as exc:
            log.debug("没有 NVML：%s", exc)

    def read(self) -> tuple[float | None, int | None]:
        """(占用比例, 温度)。"""
        import ctypes

        if self._lib is None:
            return None, None
        use = (ctypes.c_uint * 2)()
        heat = ctypes.c_uint()
        load = None if self._lib.nvmlDeviceGetUtilizationRates(self._handle, use) else use[0] / 100
        temp = (None if self._lib.nvmlDeviceGetTemperature(self._handle, 0, ctypes.byref(heat))
                else int(heat.value))
        return load, temp


class EngineCounterGpu:
    """其它显卡的占用：Windows 性能计数器里最忙的那个 3D 引擎（任务管理器同款来源）。"""

    def __init__(self) -> None:
        import ctypes

        self._query = ctypes.c_void_p()
        self._counter = ctypes.c_void_p()
        self._pdh: Any = None
        try:
            pdh = ctypes.WinDLL("pdh.dll")
            path = r"\GPU Engine(*engtype_3D)\Utilization Percentage"
            if (pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._query))
                    or pdh.PdhAddEnglishCounterW(self._query, path, 0,
                                                 ctypes.byref(self._counter))):
                return
            pdh.PdhCollectQueryData(self._query)
            self._pdh = pdh
        except (OSError, AttributeError) as exc:
            log.debug("读不到显卡计数器：%s", exc)

    def read(self) -> float | None:
        import ctypes
        from ctypes import wintypes

        class Value(ctypes.Structure):
            _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]

        class Item(ctypes.Structure):
            _fields_ = [("name", wintypes.LPWSTR), ("data", Value)]

        if self._pdh is None or self._pdh.PdhCollectQueryData(self._query):
            return None
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        fmt = 0x00000200                                        # PDH_FMT_DOUBLE
        self._pdh.PdhGetFormattedCounterArrayW(
            self._counter, fmt, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if self._pdh.PdhGetFormattedCounterArrayW(
                self._counter, fmt, ctypes.byref(size), ctypes.byref(count), buffer):
            return None
        items = ctypes.cast(buffer, ctypes.POINTER(Item))
        totals: dict[str, float] = {}
        for index in range(count.value):                        # 按「哪张卡的哪个引擎」合计各进程
            name = items[index].name or ""
            key = name[name.find("_luid_"):]
            totals[key] = totals.get(key, 0.0) + items[index].data.value
        return min(1.0, max(totals.values(), default=0.0) / 100)


#: 常见播放器在系统媒体控件里的程序名片段（设置里选「只认这个」用）
PLAYERS: tuple[tuple[str, str], ...] = (
    ("cloudmusic", "网易云音乐"), ("spotify", "Spotify"), ("qqmusic", "QQ 音乐"),
    ("soda", "汽水音乐"), ("chrome", "Chrome"), ("msedge", "Edge"), ("firefox", "Firefox"))

#: 播放控制：名字 -> 会话上的方法
_CONTROLS = {"play": "try_play_async", "pause": "try_pause_async",
             "toggle": "try_toggle_play_pause_async", "next": "try_skip_next_async",
             "previous": "try_skip_previous_async"}
_REPEAT = {1: "single", 2: "list"}


def _pretty_app(app_id: str) -> str:
    """`cloudmusic.exe` / `SpotifyAB.SpotifyMusic_xxx!Spotify` 这类程序名变成短名字。"""
    name = app_id.rsplit("!", 1)[-1].rsplit("\\", 1)[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name


def _pick_session(manager: Any, player: str) -> Any:
    """要看的那个会话：没指定就是系统当前的；指定了就找程序名里带这段字的，优先正在放的。"""
    want = player.strip().lower()
    if not want:
        return manager.get_current_session()
    matches = [x for x in manager.get_sessions()
               if want in (x.source_app_user_model_id or "").lower()]
    for session in matches:
        if int(session.get_playback_info().playback_status) == _PLAYING:
            return session
    return matches[0] if matches else None


def list_players() -> list[str]:
    """此刻系统里有媒体会话的程序名（给设置里的下拉用）。会阻塞，只在后台线程调。"""
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
    )

    manager = Manager.request_async().get()
    return [x.source_app_user_model_id for x in manager.get_sessions()
            if x.source_app_user_model_id]


def media_control(action: str, player: str = "") -> bool:
    """给播放器发 暂停/播放/下一曲/上一曲。没有会话或不支持返回 False。会阻塞。"""
    method = _CONTROLS.get(action)
    if method is None or os.name != "nt":
        return False
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
    )

    session = _pick_session(Manager.request_async().get(), player)
    if session is None:
        return False
    return bool(getattr(session, method)().get())


def window_song(player: str = "") -> dict[str, object]:
    """系统媒体控件里没有网易云时的兜底：网易云客户端放歌时，主窗口标题是「歌名 - 歌手」。
    没放（标题是「网易云音乐」）或窗口收进了托盘就没有。只认网易云，别的软件的标题格式不统一。"""
    import re

    from . import audio_process

    want = player.strip().lower()
    if want and want not in "cloudmusic.exe":
        return {}
    try:
        table = audio_process._processes()
        for pid, title in audio_process._window_pids():
            if pid in table and table[pid][1].lower() == "cloudmusic.exe":
                found = re.match(r"^(.+) - ([^-]+)$", title.strip())
                if found:
                    return {"song": found[1].strip(), "artist": found[2].strip(),
                            "player": "cloudmusic"}
    except Exception as exc:  # noqa: BLE001
        log.debug("读网易云窗口标题失败：%s", exc)
    return {}


def now_playing(player: str = "") -> dict[str, object]:
    """系统媒体控件里正在放的那一首；暂停或没有在放返回空字典。会阻塞，只在后台线程调。

    `player` 不空时只看程序名里带这段字的那个播放器（别的软件放的不算）。
    """
    from datetime import datetime, timezone

    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
    )

    session = _pick_session(Manager.request_async().get(), player)
    if session is None or int(session.get_playback_info().playback_status) != _PLAYING:
        return window_song(player)
    media = session.try_get_media_properties_async().get()
    if media is None:
        return window_song(player)
    line = session.get_timeline_properties()
    total = line.end_time.total_seconds()
    found: dict[str, object] = {"song": media.title, "artist": media.artist,
                                "album": media.album_title or "",
                                "album_artist": media.album_artist or "",
                                "player": _pretty_app(session.source_app_user_model_id or "")}
    if media.track_number:
        found["track_no"] = str(media.track_number)
    info = session.get_playback_info()
    if info.is_shuffle_active:
        found["shuffle"] = "on"
    repeat = info.auto_repeat_mode
    if repeat is not None and int(repeat) in _REPEAT:
        found["repeat"] = _REPEAT[int(repeat)]
    if total > 0:
        # 位置只在播放器上报时更新，中间这段自己补上
        age = (datetime.now(timezone.utc) - line.last_updated_time).total_seconds()
        at = min(total, line.position.total_seconds() + max(0.0, age))
        found["song_time"] = f"{duration(at)}/{duration(total)}"
        found["song_bar"] = at / total
        found["song_seconds"] = at
        found["song_total"] = duration(total)
        found["song_left"] = duration(total - at)
    return found


def netease_duration(song: str, artist: str) -> float | None:
    """网易云搜到的这首歌多长（秒）；搜不到或没网返回 None。会阻塞，只在后台线程调。"""
    import httpx

    try:
        resp = httpx.post("https://music.163.com/api/search/get",
                          data={"s": f"{song} {artist}".strip(), "type": 1, "limit": 1,
                                "offset": 0},
                          headers={"Referer": "https://music.163.com/",
                                   "User-Agent": "Mozilla/5.0"}, timeout=6.0)
        songs = ((resp.json() or {}).get("result") or {}).get("songs") or []
        ms = float(songs[0].get("duration") or 0) if songs else 0.0
        return ms / 1000.0 if ms > 0 else None
    except Exception as exc:                    # noqa: BLE001 - 没有也只是不显示进度条
        log.debug("查歌曲时长失败：%s", exc)
        return None


class AudioActivity:
    """听某个程序现在有没有在出声（按进程回环采集，只算音量，不存任何声音）。

    播放器不报播放状态时用它判断暂停：超过 `HOLD_S` 没有声音就算暂停。
    `capturer` / `finder` 给测试替换。"""

    LEVEL = 3e-4            # 约 -70 dBFS 以上才算有声音
    HOLD_S = 1.5            # 安静这么久才算暂停：曲子里短暂的停顿不算

    def __init__(self, exe: str, now=time.monotonic, capturer=None, finder=None) -> None:
        from . import audio_process

        self.exe = exe
        self._now = now
        self._capturer = capturer or audio_process.capture
        self._finder = finder or audio_process.find_pid
        self._heard = 0.0                           # 上次听到声音的时刻
        self._started = now()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="audio-activity", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _on_pcm(self, pcm) -> None:
        if len(pcm) and float((pcm.astype("float64") ** 2).mean() ** 0.5) > self.LEVEL:
            self._heard = self._now()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                pid = self._finder(self.exe)
                if pid is not None:
                    self._capturer(pid, self._on_pcm, self._stop,
                                   lambda p=pid: self._finder(self.exe) == p)
            except Exception as exc:  # noqa: BLE001
                log.debug("听 %s 有没有声音失败：%s", self.exe, exc)
            self._stop.wait(1.0)

    def silent_for(self) -> float:
        """已经安静了多少秒；还没到算暂停的程度（或刚开始听、没有结论）返回 0。"""
        now = self._now()
        if now - self._started < self.HOLD_S + 1.0:
            return 0.0
        quiet = now - max(self._heard, self._started)
        return quiet if quiet > self.HOLD_S else 0.0


class SongClock:
    """播放器不报进度（比如网易云只有歌名）时，自己数已经放了多久。

    暂停时这类播放器的标题会消失：消失期间不计时，回来还是同一首就接着数。
    拖动进度条它看不到，所以只是估计。时长从网易云搜一次、缓存起来；
    不是网易云的歌或搜不到，就只显示已播时间、没有进度条。
    """

    def __init__(self, now=time.monotonic, lookup=netease_duration) -> None:
        self._now = now
        self._lookup = lookup
        self._key: tuple[str, str] | None = None
        self._elapsed = 0.0
        self._since: float | None = None            # 正在计时的起点；暂停时是 None
        self._lengths: dict[tuple[str, str], float | None] = {}
        self._asking: set[tuple[str, str]] = set()

    def pause(self, back: float = 0.0) -> None:
        """`back`：暂停其实是这么多秒之前发生的（听出来要等一会儿），把多数的那段减掉。"""
        if self._since is not None:
            self._elapsed += max(0.0, self._now() - self._since - back)
            self._since = None

    def apply(self, found: dict[str, object], silent: float = 0.0) -> dict[str, object]:
        """`silent`：播放器已经这么多秒没有声音（暂停了，0 = 有声音）：计时冻住，进度条停在那里。"""
        if "song_time" in found or not found.get("song"):
            self.pause() if not found.get("song") else None
            return found                            # 播放器自己报了进度，用它的
        key = (str(found["song"]), str(found.get("artist") or ""))
        now = self._now()
        if key != self._key:
            self._key, self._elapsed, self._since = key, 0.0, now
            self._ask(key)
        elif silent:
            self.pause(silent)
        elif self._since is None:
            self._since = now
        at = self._elapsed + (0.0 if self._since is None else now - self._since)
        total = self._lengths.get(key)
        if total:
            if at >= total and self._since is not None:   # 放完了标题还在：单曲循环，从头再数
                over = at - total
                self._elapsed, self._since = over % total, now
                at = self._elapsed
            found["song_time"] = f"{duration(at)}/{duration(total)}"
            found["song_bar"] = at / total
        else:
            found["song_time"] = duration(at)
        found["song_seconds"] = at                  # 给插件对歌词用的数值（看板自己不显示）
        return found

    def _ask(self, key: tuple[str, str]) -> None:
        if key in self._lengths or key in self._asking:
            return
        self._asking.add(key)

        def work() -> None:
            self._lengths[key] = self._lookup(*key)
            self._asking.discard(key)

        threading.Thread(target=work, name="song-length", daemon=True).start()


class BoardSources:
    """`values()` 立刻返回最近一次采到的值。"""

    def __init__(self, player=lambda: "") -> None:
        self._player = player
        self._lock = threading.Lock()
        self._values: dict[str, object] = {}
        self._wanted = 0.0
        self._thread: threading.Thread | None = None
        self._song_clock = SongClock()
        self._activity: AudioActivity | None = None

    def values(self) -> dict[str, object]:
        with self._lock:
            self._wanted = time.monotonic()
            if os.name == "nt" and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, name="board-sources",
                                                daemon=True)
                self._thread.start()
            return dict(self._values)

    def _run(self) -> None:
        cpu = CpuMeter()
        nvidia = NvidiaGpu()
        other = None if nvidia.name else EngineCounterGpu()
        name = nvidia.name
        cpu_label = cpu_name()
        if not name:
            from .telemetry import gpu_name

            name = gpu_name()
        while True:
            values = self._sample(cpu, nvidia, other)
            if cpu_label:
                values["cpu_name"] = cpu_label
            values["gpu_name"] = name.replace("NVIDIA GeForce ", "").replace(" Laptop GPU", "")
            with self._lock:
                self._values = values
                if time.monotonic() - self._wanted > IDLE_STOP_S:
                    if self._activity is not None:
                        self._activity.stop()
                    self._thread = None
                    self._values = {}
                    return
            time.sleep(SAMPLE_S)

    def _sample(self, cpu: CpuMeter, nvidia: NvidiaGpu,
                other: EngineCounterGpu | None) -> dict[str, object]:
        found: dict[str, object] = {}
        try:
            load = cpu.read()
            if load is not None:
                found["cpu"], found["cpu_bar"] = f"{load:.0%}", load
            ram = memory()
            if ram is not None:
                found["ram"], found["ram_bar"] = f"{ram[0]:.0%}", ram[0]
                found["ram_used"] = f"{ram[1]:.1f}/{ram[2]:.0f}GB"
            use, temp = nvidia.read() if other is None else (other.read(), None)
            if use is not None:
                found["gpu"], found["gpu_bar"] = f"{use:.0%}", use
            if temp is not None:
                found["gpu_temp"] = f"{temp}℃"
        except Exception as exc:                # noqa: BLE001 - 读不到硬件不能停掉看板
            log.debug("读电脑状态失败：%s", exc)
        try:
            playing = now_playing(str(self._player() or ""))
            if playing:
                silent = 0.0
                if playing.get("player") == "cloudmusic" and "song_time" not in playing:
                    if self._activity is None:      # 网易云不报播放状态：听它有没有声音来判断暂停
                        self._activity = AudioActivity("cloudmusic.exe")
                    self._activity.start()
                    silent = self._activity.silent_for()
                playing = self._song_clock.apply(playing, silent)
            else:
                self._song_clock.pause()
            found.update(playing)
        except Exception as exc:                # noqa: BLE001
            log.debug("读媒体信息失败：%s", exc)
        return found
