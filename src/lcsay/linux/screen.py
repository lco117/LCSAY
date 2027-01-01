"""截屏：X11 桌面直接读屏幕；Wayland 桌面上整个屏幕要请桌面截（`portal`）。

抓 VRChat 的窗口两边一样：Proton 游戏走 XWayland，它的画面能单独读，被挡住也不影响。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Mapping
from pathlib import Path

import numpy as np

from . import x11
from .process import PROC

log = logging.getLogger("linux.screen")

Box = tuple[int, int, int, int]


def is_wayland(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"


def desktop() -> np.ndarray | None:
    """整个桌面，（高, 宽, 3）的 BGR，可写。

    Wayland 上它的大小可能和 X11 报的不一样（缩放过的屏幕），用的时候按比例换算。
    """
    if is_wayland():
        from .portal import screenshot

        return screenshot()
    return grab(x11.screen_area())


def grab(area: Box) -> np.ndarray | None:
    """X11 桌面上的一块 (左, 上, 宽, 高)。"""
    left, top, width, height = area
    if width <= 0 or height <= 0:
        return None
    reply = x11.root_pixels(left, top, width, height)
    return None if reply is None else np.ascontiguousarray(
        _picture(reply, width, height)[:, :, :3])


def region(box: Box) -> np.ndarray | None:
    """桌面上的一块 (左, 上, 右, 下)，按 X11 的坐标。"""
    left, top, right, bottom = box
    if not is_wayland():
        return grab((left, top, right - left, bottom - top))
    whole = desktop()
    if whole is None:
        return None
    sx, sy = scale_of(whole, x11.screen_area())
    return whole[round(top * sy):round(bottom * sy), round(left * sx):round(right * sx)].copy()


def scale_of(frame: np.ndarray, area: Box) -> tuple[float, float]:
    """X11 的一个像素在 `frame` 里是几个像素。"""
    _left, _top, width, height = area
    if width <= 0 or height <= 0:
        return 1.0, 1.0
    return frame.shape[1] / width, frame.shape[0] / height


def _picture(reply: bytes, width: int, height: int) -> np.ndarray:
    return np.frombuffer(reply, np.uint8, width * height * 4, 32).reshape(height, width, 4)


def _all_pids(pids: Collection[int], proc: Path = PROC) -> set[int]:
    """加上它们在容器里的进程号：Flatpak 的 Steam 里，窗口上写的是容器里那个。"""
    found = set(pids)
    for pid in pids:
        try:
            status = (proc / str(pid) / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in status.splitlines():
            if line.startswith("NSpid:"):
                found.update(int(value) for value in line.split()[1:])
    return found


def window_of(pids: Collection[int]) -> int | None:
    """这些进程开的窗口里最大、看得见的那扇。"""
    if not pids:
        return None
    return x11.largest_window(_all_pids(pids))


class WindowGrabber:
    """抓一扇窗口现在的画面；用法和 Windows 的 `screen.WindowGrabber` 一样。"""

    def __init__(self) -> None:
        self._display: x11.Display | None = None    # 自己一条连接：一张图十几 MB，别堵着热键
        self.how = ""

    def grab(self, window: int) -> np.ndarray | None:
        """（高, 宽, 4；BGRX），只读。拿不到或是一片纯色返回 None。"""
        from ..screen import blank

        try:
            if self._display is None or self._display.broken:
                self.close()
                self._display = x11.Display()
            _left, _top, width, height = self._display.area(window)
            if width < 8 or height < 8:
                self.how = "没有窗口"
                return None
            frame = _picture(self._display.pixels(window, 0, 0, width, height), width, height)
        except (OSError, AttributeError) as exc:    # 窗口刚关、刚改大小、有一截在屏幕外
            self.how = f"X11 没给（{exc}）"
            return None
        if blank(frame):
            self.how = "要来的是空画面"
            return None
        self.how = "X11 给的"
        return frame

    def close(self) -> None:
        display, self._display = self._display, None
        if display is not None:
            display.close()
