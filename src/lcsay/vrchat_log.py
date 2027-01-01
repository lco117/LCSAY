"""只读 VRChat 自己写的日志，得到「现在在哪个世界、房间里有谁」。

不联网、不登录、不改 VRChat 的任何东西。名单只放在内存里（别人的进出要另开
`vrchat_events_enabled` 才记进会话历史）；日志内容和里面的名字不写进本程序的日志。
默认关（`vrchat_roster_enabled`）。
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("vrchat_log")

POLL_S = 2.0
#: 日志这么久没动过，当作 VRChat 已经不在跑（崩了或被杀时不会写退出行）
STALE_S = 600.0
CHUNK = 1 << 20
MAX_LINE = 4096
NAME_MAX = 40
WORLD_MAX = 60
#: 到达房间后这么多秒内冒出来的人算「本来就在」，不算新加入
SETTLE_S = 5.0
#: 有人进出以后，过了这么多秒才开口的话，才按「只剩我们两个」算：日志的时间只记到秒，
#: 刚走的人最后一句也还在路上
ONLY_AFTER_S = 1.5
MAX_EVENTS = 2000

#: 只认行首时间戳后面紧跟的 [Behaviour] 行：别的内容里夹着同样的字不算
_LINE = re.compile(
    r"^(?P<ts>\d{4}\.\d\d\.\d\d \d\d:\d\d:\d\d) \w+\s+-\s+"
    r"(?:\[Behaviour\] (?P<body>.*)|(?P<quit>VRCApplication: (?:HandleApplicationQuit|OnApplicationQuit)).*)$")  # noqa: E501
_PLAYER = re.compile(r"^OnPlayer(?P<what>Joined|Left) (?P<name>.+?)(?: \((?P<uid>usr_[^)]*)\))?$")
_LOCAL = re.compile(r'^Initialized PlayerAPI "(?P<name>.*)" is local$')
_ENTER = "Entering Room: "


def log_dir() -> Path:
    if sys.platform == "linux":
        from .linux.paths import vrchat_log_dir

        return vrchat_log_dir()
    base = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(base) / "AppData" / "LocalLow" / "VRChat" / "VRChat"


@dataclass(frozen=True)
class Room:
    world: str = ""
    players: tuple[str, ...] = ()       # 不含自己，按名字排好
    arrived_at: float = 0.0             # 真正进到房间的时刻；还在加载为 0
    present: int = 0                    # 进房时本来就在的人数
    changed_at: float = field(default=0.0, compare=False)      # 上次有别人进出的时刻

    def only(self, began: float) -> str:
        """从 `began` 到现在，房间里一直只有我和另一个人：返回他的名字，不是就返回空串。

        刚走的人说的「拜拜」常在他走了以后才定稿，不能算到留下的那个人头上。"""
        steady = max(self.arrived_at, self.changed_at) + ONLY_AFTER_S
        alone = self.arrived_at > 0 and len(self.players) == 1 and began >= steady
        return self.players[0] if alone else ""


#: (时刻, "join" / "leave", 名字)
Event = tuple[float, str, str]


def _stamp(text: str) -> float:
    try:
        return time.mktime(time.strptime(text, "%Y.%m.%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return 0.0


class RoomState:
    """一行一行喂日志，攒出当前房间。"""

    def __init__(self) -> None:
        self.events: deque[Event] = deque(maxlen=MAX_EVENTS)
        self.reset()

    def drain(self) -> list[Event]:
        out = list(self.events)
        self.events.clear()
        return out

    def reset(self) -> None:
        self.world = ""
        self.me = ""
        self.arrived_at = self.changed_at = 0.0
        self.present = 0
        self._players: dict[str, str] = {}      # usr id（没有就用名字）-> 名字

    def _leave_room(self) -> None:
        self.world = ""
        self.arrived_at = self.changed_at = 0.0
        self.present = 0
        self._players.clear()

    def feed(self, line: str) -> None:
        found = _LINE.match(line.rstrip("\r\n"))
        if found is None:
            return
        if found["quit"]:
            self._leave_room()
            return
        body = found["body"]
        if body.startswith(_ENTER):
            self._leave_room()
            self.world = body[len(_ENTER):].strip()[:WORLD_MAX]
        elif body == "OnLeftRoom":
            self._leave_room()
        elif player := _PLAYER.match(body):
            name = player["name"].strip()
            key = player["uid"] or name
            short = name[:NAME_MAX]
            if player["what"] == "Joined":
                new = key not in self._players
                self._players[key] = short
                if self.arrived_at:
                    at = self.changed_at = _stamp(found["ts"])
                    if at - self.arrived_at <= SETTLE_S:
                        self.present = len(self._others())
                    elif new and short != self.me:
                        self.events.append((at, "join", short))
            # 自己退房时日志会把所有人再报一遍离开：名单已清空，pop 不到就不记
            elif self._players.pop(key, None) and self.arrived_at and short != self.me:
                self.changed_at = _stamp(found["ts"])
                self.events.append((self.changed_at, "leave", short))
        elif local := _LOCAL.match(body):
            self.me = local["name"].strip()[:NAME_MAX]
            if self.world and not self.arrived_at:
                self.arrived_at = _stamp(found["ts"])
                self.present = len(self._others())

    def _others(self) -> set[str]:
        return {n for n in self._players.values() if n and n != self.me}

    def room(self) -> Room:
        return Room(self.world, tuple(sorted(self._others(), key=str.casefold)),
                    self.arrived_at, self.present, self.changed_at)


def game_running() -> bool:
    """VRChat 还开着没有。"""
    if sys.platform == "linux":
        from .linux.process import process_table

        return "vrchat.exe" in process_table().values()
    if sys.platform != "win32":
        return False
    from .audio_process import pids_of

    return bool(pids_of("VRChat.exe"))


class LogTail:
    """跟着最新的一份日志读；换了新文件或文件变短就从头来。"""

    def __init__(self, folder: Path, running: Callable[[], bool] = game_running) -> None:
        self.folder, self._running = folder, running
        self.state = RoomState()
        self.path: Path | None = None
        self._offset = 0
        self._rest = b""
        self._mtime = 0.0

    def _newest(self) -> Path | None:
        # 文件名带启动时刻，按名字取最后一个就是最新的那次
        return max(self.folder.glob("output_log_*.txt"), key=lambda p: p.name, default=None)

    def poll(self, should_stop: Callable[[], bool] = lambda: False) -> None:
        path = self._newest()
        if path is None:
            self.path = None
            self.state.reset()
            return
        info = path.stat()
        if path != self.path or info.st_size < self._offset:
            self.path, self._offset, self._rest = path, 0, b""
            self.state.reset()
        self._mtime = info.st_mtime
        if info.st_size <= self._offset:
            return
        with path.open("rb") as handle:
            handle.seek(self._offset)
            while not should_stop():
                block = handle.read(CHUNK)
                if not block:
                    break
                self._offset += len(block)
                *lines, self._rest = (self._rest + block).split(b"\n")
                self._rest = self._rest[:MAX_LINE]
                for raw in lines:
                    if b"[Behaviour]" in raw or b"VRCApplication" in raw:
                        self.state.feed(raw[:MAX_LINE].decode("utf-8", "replace"))

    def room(self, now: float | None = None) -> Room:
        quiet = (time.time() if now is None else now) - self._mtime
        # 房间里人少又安静时，日志本来就能好几分钟不动：游戏还开着就不算退出
        if self.path is None or (quiet > STALE_S and not self._running()):
            return Room()
        return self.state.room()


#: 换麦克风时 VRChat 写的两种行
_MIC = re.compile(rb"(?:Microphone device changing to|uSpeak: SetInputDevice \d+ \(\d+ total\)) "
                  rb"'(.*)'\s*$")


class MicTail:
    """VRChat 现在用哪个麦克风（从它自己的日志里读）。"""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder
        self.name = ""
        self.path: Path | None = None
        self._offset = 0
        self._rest = b""

    def current(self, now: float | None = None) -> str:
        """读新增的部分；VRChat 没在跑或读不到就返回空串。"""
        try:
            folder = self.folder or log_dir()
            path = max(folder.glob("output_log_*.txt"), key=lambda p: p.name, default=None)
            if path is None:
                return ""
            info = path.stat()
            if (time.time() if now is None else now) - info.st_mtime > STALE_S:
                return ""
            if path != self.path or info.st_size < self._offset:
                self.path, self._offset, self._rest, self.name = path, 0, b"", ""
            if info.st_size > self._offset:
                with path.open("rb") as handle:
                    handle.seek(self._offset)
                    while block := handle.read(CHUNK):
                        self._offset += len(block)
                        *lines, self._rest = (self._rest + block).split(b"\n")
                        self._rest = self._rest[:MAX_LINE]
                        for line in lines:
                            if b"VRCApplication: " in line and b"ApplicationQuit" in line:
                                self.name = ""      # 退出了：别再按它提醒
                            elif found := _MIC.search(line[:MAX_LINE]):
                                self.name = found[1].decode("utf-8", "replace")
        except OSError as exc:
            log.debug("读 VRChat 日志失败：%s", exc)
            return ""
        return self.name


def everyone(folder: Path | None = None) -> tuple[str, ...]:
    """本机还留着的 VRChat 日志里出现过的所有人：放录像时用，那时的房间早就散了。"""
    names: set[str] = set()
    for path in (folder or log_dir()).glob("output_log_*.txt"):
        state = RoomState()
        with path.open("rb") as handle:
            for raw in handle:
                if b"[Behaviour]" in raw or b"VRCApplication" in raw:
                    state.feed(raw[:MAX_LINE].decode("utf-8", "replace"))
                    names |= state._others()
    return tuple(sorted(names))


class VRChatRoster:
    """开关开着时在后台跟日志；`room()` 随时给一份快照。"""

    def __init__(self, enabled: Callable[[], bool], folder: Path | None = None,
                 on_update: Callable[[Room, list[Event]], None] | None = None) -> None:
        self._enabled = enabled
        self._on_update = on_update
        self._folder = folder
        self._lock = threading.Lock()
        self._room = Room()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def sync(self) -> None:
        """按开关起停读日志的线程。"""
        if not self._enabled():
            self.stop()
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            stop = self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(stop,), name="vrchat-log",
                                            daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._thread = None
            self._room = Room()

    def room(self) -> Room:
        if not self._enabled():
            return Room()
        with self._lock:
            return self._room

    def _run(self, stop: threading.Event) -> None:
        tail = LogTail(self._folder or log_dir())
        while not stop.is_set() and self._enabled():
            try:
                tail.poll(stop.is_set)
                room = tail.room()
                events = tail.state.drain()
            except OSError as exc:
                log.debug("读 VRChat 日志失败：%s", type(exc).__name__)
                room, events = Room(), []
            with self._lock:
                if stop.is_set():
                    break
                self._room = room
            if self._on_update is not None:
                try:
                    self._on_update(room, events)
                except Exception as exc:  # noqa: BLE001 - 记录失败不能停掉名单
                    log.warning("记录房间变化失败：%s", type(exc).__name__)
            stop.wait(POLL_S)
