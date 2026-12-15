"""桌宠控制器：按设置起停，把软件里发生的事告诉它，让它动起来。"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QScreen
from PySide6.QtWidgets import QMenu

from ... import phrases
from ...i18n import tr
from ...pet_brain import Area, PetBrain
from ..context import AppContext
from . import winrects
from .window import SIZES, PetBubble, PetWindow

log = logging.getLogger("ui.pet")

# 一帧只画不到 1 ms，所以帧率不用省。注意：Windows 上普通定时器按 15.6 ms 的格子走，
# 33 ms 会被取整成约 47 ms（只有 21 帧），所以下面这个定时器必须设成精确定时器
FLY_MS = 16             # 拖着、飞着
FAST_MS = 16            # 走着
IDLE_MS = 33            # 站着呼吸
SLEEP_MS = 100
CHECK_S = 2.0           # 全屏、换世界这些慢事情多久看一次
#: 别的窗口多久重新看一次：飞着时勤一点
WINDOWS_FLY_S = 0.1
WINDOWS_IDLE_S = 0.4
MILESTONES = (50, 100, 200, 500, 1000)
KEYS = ("pet_enabled", "pet_size", "pet_walk", "pet_gravity", "pet_bubble",
        "pet_hide_fullscreen", "pet_bounce", "pet_inertia", "pet_weight",
        "pet_hit_windows", "pet_wraps")
SIZE_LABELS = (("small", "小"), ("medium", "中"), ("large", "大"))


def fullscreen_busy() -> bool:
    """有程序在全屏（游戏、演示）：这时候别挡着。问的是系统自己的通知状态。"""
    if os.name != "nt":
        return False
    try:
        import ctypes

        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value in (2, 3, 4)         # BUSY / D3D 全屏 / 演示模式
    except Exception:                           # noqa: BLE001
        return False


def bubble_seconds(text: str) -> float:
    return min(10.0, 3.0 + len(text) / 9.0)


def chatbox_text(ctx: AppContext, item: dict) -> str:
    """这一句在 VRChat 里实际显示的那串字（和首页气泡同一个取法）。"""
    boxes = [b for b in item.get("chatbox") or [] if isinstance(b, dict) and b.get("args")]
    if boxes:                                   # 翻页时屏幕上停着的是最后一页
        return str(boxes[-1]["args"][0])
    src, dst = str(item.get("src") or ""), str(item.get("dst") or "")
    preview = ctx.engine.preview_messages([(dst, src)]) if ctx.engine is not None else []
    return preview[-1] if preview else dst


class PetController(QObject):
    #: 右键菜单、双击要用到的外部动作
    open_window = Signal()

    def __init__(self, ctx: AppContext, clock: Callable[[], float] = time.monotonic,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.clock = clock
        self.brain = PetBrain(clock())
        self.window: PetWindow | None = None
        self.bubble: PetBubble | None = None
        self._bubble_until = 0.0
        self._last_tick = clock()
        self._checked = 0.0
        self._hidden = False
        self._moved = False
        self._world = ""
        self._said = 0
        self._drag_at = 0.0
        self._windows_at = 0.0
        self._screen_now: QScreen | None = None
        self._closed = False                    # 软件在退出：别再把窗口建回来
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.tick)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.bridge.state.connect(self._on_state)
        ctx.settings_changed.connect(self._on_setting)
        ctx.saved.connect(self.sync)
        if ctx.speaker is not None:
            ctx.speaker.listening_changed.connect(self._on_speaker)

    # ---------- 起停 ----------
    def sync(self) -> None:
        """按设置建 / 收窗口、改尺寸和习性。"""
        s = self.ctx.settings
        if self._closed:
            return
        if not s.pet_enabled:
            self.close_pet()
            return
        self.brain.wander = bool(s.pet_walk)
        self.brain.gravity = bool(s.pet_gravity)
        self.brain.bounce = float(s.pet_bounce)
        self.brain.inertia = float(s.pet_inertia)
        self.brain.weight = float(s.pet_weight)
        self.brain.wraps = int(s.pet_wraps)
        if not s.pet_hit_windows:
            self.brain.obstacles = []
        if self.window is None:
            self._create()
            return
        self.window.set_size(s.pet_size, self._screen_now)
        self.brain.size = (self.window.width(), self.window.height())
        if not s.pet_bubble:
            self.say("")

    def _create(self) -> None:
        s = self.ctx.settings
        window = self.window = PetWindow(s.pet_size)
        self.bubble = PetBubble()
        window.clicked.connect(lambda: self.brain.poke(self.clock()))
        window.petted.connect(lambda: self.brain.pet(self.clock()))
        window.double_clicked.connect(self.open_window)
        window.drag_started.connect(self._drag_start)
        window.dragged.connect(self._drag)
        window.drag_finished.connect(self._drag_end)
        window.menu_requested.connect(self._menu)
        self.brain.size = (window.width(), window.height())
        self._screen_now = None
        self.brain.x, self.brain.y = self._start_position()
        now = self.clock()
        self._last_tick, self._checked = now, now
        self.brain.wake(now)
        self.brain.wave(now)
        window.move(int(self.brain.x), int(self.brain.y))
        window.show()
        self._timer.start(FAST_MS)

    def _start_position(self) -> tuple[float, float]:
        """上次的位置；没记过或那块屏幕不在了就放主屏右下角。"""
        s = self.ctx.settings
        assert self.window is not None
        w, h = self.window.width(), self.window.height()
        # 主屏左边、上边的副屏坐标是负数：只有 (-1, -1) 才表示没记过
        recorded = (s.pet_x, s.pet_y) != (-1, -1)
        if recorded and QGuiApplication.screenAt(QPoint(s.pet_x + w // 2, s.pet_y + h // 2)):
            return float(s.pet_x), float(s.pet_y)
        screen = QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        return float(area.right() - w - 60), float(area.bottom() - h + 1)

    def close_pet(self) -> None:
        self._timer.stop()
        for widget in (self.window, self.bubble):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.window = self.bubble = None
        self._hidden = False
        self._screen_now = None

    def close(self) -> None:
        """退出软件时调。之后的存盘还会触发 `sync`，那时不能复活。"""
        self._closed = True
        if self.window is not None:
            self._remember()
        self.close_pet()

    # ---------- 每帧 ----------
    def _screen(self) -> QScreen | None:
        assert self.window is not None
        center = QPoint(int(self.brain.x) + self.window.width() // 2,
                        int(self.brain.y) + self.window.height() // 2)
        found = QGuiApplication.screenAt(center)
        if found is not None:
            self._screen_now = found
        # 穿越时它在屏幕上下沿外面：还算原来那块屏
        return found or self._screen_now or QGuiApplication.primaryScreen()

    def _area(self) -> Area:
        assert self.window is not None
        screen = self._screen()
        self.window.set_size(self.ctx.settings.pet_size, screen)    # 换屏幕：大小跟着屏幕走
        self.brain.size = (self.window.width(), self.window.height())
        rect = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        return Area(rect.left(), rect.top(), rect.left() + rect.width() - self.window.width(),
                    rect.top() + rect.height() - self.window.height())

    def _watch_windows(self, now: float) -> None:
        """开着「撞窗口」时记下别的窗口在哪。"""
        if not self.ctx.settings.pet_hit_windows or self.window is None:
            return
        every = WINDOWS_FLY_S if self.brain.moving else WINDOWS_IDLE_S
        if now - self._windows_at < every:
            return
        self._windows_at = now
        screen = self._screen()
        if screen is not None:
            box = screen.geometry()
            self.brain.obstacles = winrects.obstacles(
                box.left(), box.top(), box.width(), box.height(), screen.devicePixelRatio(),
                {int(self.window.winId())})

    def tick(self) -> None:
        window = self.window
        if window is None:
            return
        now = self.clock()
        dt, self._last_tick = now - self._last_tick, now
        if now - self._checked >= CHECK_S:
            self._checked = now
            self._slow_checks(now)
        if self._hidden:
            return
        before = (int(self.brain.x), int(self.brain.y))
        self._watch_windows(now)
        self.brain.tick(now, dt, self._area())
        after = (int(self.brain.x), int(self.brain.y))
        if after != (window.x(), window.y()):
            window.move(*after)
        if (self._moved and after == before and not self.brain.dragging
                and not self.brain.moving):
            self._moved = False
            self._remember()
        window.set_pose(self.brain.pose(now, self._look()))
        self._place_bubble(now)
        mood = self.brain.mood(now)
        wanted = (FLY_MS if mood == "dragged" or self.brain.moving
                  else FAST_MS if mood in ("falling", "walking", "poked")
                  else SLEEP_MS if mood == "sleeping" else IDLE_MS)
        if self._timer.interval() != wanted:
            self._timer.setInterval(wanted)

    def _look(self) -> tuple[float, float]:
        """眼睛跟着鼠标。"""
        assert self.window is not None
        delta = QCursor.pos() - self.window.geometry().center()
        distance = max(1.0, (delta.x() ** 2 + delta.y() ** 2) ** 0.5)
        reach = min(1.0, distance / 160.0)
        return delta.x() / distance * reach, delta.y() / distance * reach

    def _slow_checks(self, now: float) -> None:
        assert self.window is not None
        hide = self.ctx.settings.pet_hide_fullscreen and fullscreen_busy()
        if hide != self._hidden:
            self._hidden = hide
            self.window.setVisible(not hide)
            if hide and self.bubble is not None:
                self.bubble.hide()
        self._watch_world()

    def _watch_world(self) -> None:
        """开着房间名单时，换了世界招招手。话泡只放发出去的话，所以不出声。"""
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is None or not self.ctx.settings.vrchat_roster_enabled:
            return
        room = journal.roster.room()
        if not room.arrived_at or room.world == self._world:
            return
        self._world = room.world
        self.brain.wave(self.clock())

    # ---------- 气泡 ----------
    def say(self, text: str, sub: str = "", channel: str = "note",
            seconds: float | None = None) -> None:
        bubble = self.bubble
        if bubble is None:
            return
        if not text or not self.ctx.settings.pet_bubble or self._hidden:
            self._bubble_until = 0.0
            bubble.hide()
            return
        self._bubble_until = self.clock() + (seconds or bubble_seconds(text))
        bubble.show_text(text, sub, channel)
        self._place_bubble(self.clock())
        bubble.show()

    def _place_bubble(self, now: float) -> None:
        bubble = self.bubble
        if bubble is None or self.window is None or bubble.isHidden():
            return
        if now >= self._bubble_until:
            bubble.hide()
            return
        screen = self._screen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
        bubble.place(self.window.geometry(), area)

    # ---------- 软件里发生的事 ----------
    def _on_event(self, name: str, payload: object) -> None:
        if self.window is None:
            return
        data = payload if isinstance(payload, dict) else {}
        now = self.clock()
        if name in ("caption", "speaker_caption"):
            self.brain.caption(now, bool(data.get("final")))
        elif name == "published":
            dst, src = str(data.get("dst") or ""), str(data.get("src") or "")
            channel = str(data.get("channel") or "mic")
            if channel == "mic":                # 和首页、VRChat 里是同一串字，不另加原文小字
                shown = self.chatbox_text(data)
                self.brain.translated(now, channel, bubble_seconds(shown))
                self.say(shown, "", channel)
            else:                               # 别人说的话：默认只做动作，不进话泡
                self.brain.translated(now, channel, bubble_seconds(dst))
                if self.ctx.settings.pet_bubble_speaker:
                    self.say(f"{dst} ({src})" if src else dst, "", channel)
            self._count()
        elif name == "chatbox_page":
            if int(data.get("pages") or 1) > 1:   # 翻页：话泡和 VRChat 一页一页换
                shown = str(data.get("text") or "")
                self.say(shown, "", "mic", seconds=bubble_seconds(shown))
        elif name == "chatbox_live":
            live = str(data.get("text") or "")
            if live:                            # 边说边翻：VRChat 里此刻显示什么，这里就是什么
                self.say(live, "", "mic", seconds=4.0)
        elif name in ("untranslated", "error"):
            self.brain.error(now)               # 默认只做表情：报错文字在状态栏，别像是发出去了
            if (name == "error" and data.get("message")
                    and self.ctx.settings.pet_bubble_errors):
                self.say(str(data["message"])[:120], seconds=5.0)

    def chatbox_text(self, item: dict) -> str:
        return chatbox_text(self.ctx, item)

    def _count(self) -> None:
        self._said += 1
        if self._said in MILESTONES:
            self.brain.cheer(self.clock())

    def _on_state(self, state: dict) -> None:
        if self.window is not None:
            self.brain.set_mic(state.get("phase") == "recording", self.clock(),
                               float(state.get("level") or 0.0))

    def _on_speaker(self, on: bool) -> None:
        self.brain.set_speaker(bool(on), self.clock())

    def _on_setting(self, key: str) -> None:
        if key in KEYS:
            self.sync()

    # ---------- 拖拽与菜单 ----------
    def _drag_start(self) -> None:
        self._drag_at = self.clock()
        self.brain.drag_start(self._drag_at)
        self._timer.setInterval(FLY_MS)

    def _drag(self, x: int, y: int) -> None:
        now = self.clock()
        self.brain.drag_to(float(x), float(y), now - self._drag_at)
        self._drag_at = now
        if self.window is not None:
            self.window.move(x, y)

    def _drag_end(self) -> None:
        now = self.clock()
        self.brain.drag_end(now, still=now - self._drag_at > 0.1)
        self._last_tick = now
        self._windows_at = 0.0
        self._moved = True
        self._timer.setInterval(FLY_MS)

    def _remember(self) -> None:
        s = self.ctx.settings
        x, y = int(self.brain.x), int(self.brain.y)
        if (x, y) != (s.pet_x, s.pet_y):
            s.pet_x, s.pet_y = x, y
            self.ctx.schedule_save()

    def _set(self, key: str, value: object) -> None:
        setattr(self.ctx.settings, key, value)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit(key)

    def _say_phrase(self, text: str) -> None:
        engine = self.ctx.engine
        if engine is None:
            return
        try:
            engine.say_text(text)
        except Exception as exc:                # noqa: BLE001
            log.warning("发常用语失败：%s", exc)
            self.ctx.flash(tr("发送失败：{err}", err=str(exc)[:60]))

    def free_fall(self) -> None:
        if self.window is None:
            return
        self._windows_at = 0.0
        self._watch_windows(self.clock())
        self.brain.free_fall(self.clock(), self._area())
        self._moved = True
        self._timer.setInterval(FLY_MS)

    def build_menu(self) -> QMenu:
        s = self.ctx.settings
        menu = QMenu()
        post = self.ctx.bridge.post
        menu.addAction(tr("开始 / 结束说话")).triggered.connect(lambda: post("toggle", {}))
        menu.addAction(tr("打字说话")).triggered.connect(lambda: post("quick_input", {}))
        saved = phrases.clean(s.phrases)
        if saved:
            sub_menu = menu.addMenu(tr("常用语"))
            for text in saved:
                short = text if len(text) <= 20 else text[:19] + "…"
                sub_menu.addAction(short.replace("&", "&&")).triggered.connect(
                    lambda _c=False, t=text: self._say_phrase(t))
        speaker = self.ctx.speaker
        if speaker is not None:
            label = tr("停止扬声器通道") if speaker.active() else tr("打开扬声器通道")
            menu.addAction(label).triggered.connect(lambda: speaker.toggle())
        menu.addAction(tr("打开主窗口")).triggered.connect(self.open_window)
        menu.addSeparator()
        menu.addAction(tr("自由落体")).triggered.connect(self.free_fall)
        sizes = menu.addMenu(tr("大小"))
        for key, text in SIZE_LABELS:
            action = sizes.addAction(tr(text))
            action.setCheckable(True)
            action.setChecked(s.pet_size == key)
            action.triggered.connect(lambda _c=False, k=key: self._set("pet_size", k))
        for key, text in (("pet_walk", "到处走走"), ("pet_gravity", "站在任务栏上"),
                          ("pet_hit_windows", "撞到别的窗口会弹开"),
                          ("pet_bubble", "气泡里显示译文")):
            action = menu.addAction(tr(text))
            action.setCheckable(True)
            action.setChecked(bool(getattr(s, key)))
            action.triggered.connect(lambda on, k=key: self._set(k, bool(on)))
        menu.addSeparator()
        menu.addAction(tr("睡一会儿")).triggered.connect(
            lambda: self.brain.sleep_now(self.clock()))
        menu.addAction(tr("收起译译")).triggered.connect(
            lambda: self._set("pet_enabled", False))
        return menu

    def _menu(self, where: QPoint) -> None:
        self._open_menu = self.build_menu()     # 留个引用，否则弹出来就被回收
        self._open_menu.popup(where)
        if os.name == "nt":
            # 桌宠不抢焦点，菜单弹出时我们不在前台：不拉过来的话点别处它不会收
            try:
                import ctypes

                ctypes.windll.user32.SetForegroundWindow(int(self._open_menu.winId()))
            except Exception:                   # noqa: BLE001
                pass


assert set(SIZES) == {key for key, _label in SIZE_LABELS}
