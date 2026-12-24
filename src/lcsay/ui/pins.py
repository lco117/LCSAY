"""浮动小窗的控制器：扬声器窗口（常驻、可记位置与样式）。

流程：
- 窗口的译文出口注册到 `engine.router`（"speaker"）；出口回调在发布线程里跑，只投事件
- 扬声器热键第一次按：先把窗口摆出来再开始听；再按：只停识别，窗口留着写「已暂停」
- 点窗口的 ×：窗口收掉，并且把扬声器识别整条通道关掉
- 齿轮面板 / 拖边框改的样式写回设置，扬声器通道页那几项跟着刷新
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QPoint
from PySide6.QtGui import QGuiApplication

from ..i18n import tr
from ..pin_model import PinStyle
from .context import AppContext
from .pin_window import PinFeed, PinWindow
from .speaker_names import label_of, person_color
from .subtitle import preview_entries
from .theme import Tokens

log = logging.getLogger("ui.pins")

#: 改了这些设置就要把窗口重新对一遍
PIN_KEYS = ("speaker_pin_font_size", "speaker_pin_line_height", "speaker_pin_opacity",
            "speaker_pin_show_time", "speaker_pin_show_scrollbar", "speaker_pin_theme",
            "speaker_pin_history_limit", "speaker_pin_width", "speaker_pin_height", "speaker_view",
            "speaker_show_name", "speaker_show_lang", "speaker_pin_color_text")


def pin_style_from(settings) -> PinStyle:
    """设置 → `PinStyle`。窗口、齿轮面板、设置页读的是同一份。"""
    s = settings
    return PinStyle(
        font_size=int(s.speaker_pin_font_size), line_height=int(s.speaker_pin_line_height),
        opacity=float(s.speaker_pin_opacity), show_time=bool(s.speaker_pin_show_time),
        show_scrollbar=bool(s.speaker_pin_show_scrollbar), theme=str(s.speaker_pin_theme),
        show_speaker=bool(s.speaker_show_name), show_lang=bool(s.speaker_show_lang),
        color_text=bool(s.speaker_pin_color_text),
        history_limit=int(s.speaker_pin_history_limit), width=int(s.speaker_pin_width),
        height=int(s.speaker_pin_height),
    ).normalized()


def on_screen(x: int, y: int, width: int = 200) -> tuple[int, int]:
    """上次的位置如果已经不在任何屏幕上（拔了副屏），拉回主屏左上角。"""
    probe = QPoint(int(x) + min(40, width // 2), int(y) + 12)
    if QGuiApplication.screenAt(probe) is not None:
        return int(x), int(y)
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return 16, 16
    area = screen.availableGeometry()
    return area.x() + 16, area.y() + 16


def feed_pin(window: PinWindow | PinFeed, name: str, payload: object,
             append: str = "pin_append", mine: bool = False) -> bool:
    """把一个扬声器通道事件写进窗口；不是这几种事件返回 False。

    桌面的扬声器窗口和 VR 里那一块都走这里（`append` 是各自出口投回来的事件名）。
    """
    data = payload if isinstance(payload, dict) else {}
    if name in ("published", "untranslated"):       # 麦克风那一路：开了才收，打字发的不算
        if not (mine and data.get("channel") == "mic" and not data.get("typed")):
            return False
        notes = data.get("window") or {}
        window.add_mine(str(data.get("src") or ""), str(data.get("dst") or ""),
                        str(notes.get("roman") or ""), data.get("ts"),
                        str(notes.get("src_roman") or ""), bool(notes.get("inline")))
    elif name == append:
        # 译文补在它那一句 ASR 下面（不是简单追加到末尾）
        window.set_translation(str(data.get("text") or ""), dict(data.get("meta") or {}))
    elif name == "speaker_label":
        many = bool(data.get("also"))           # 「多人」和有名字的一样算准，名牌不能改成一个人
        number = 0 if many else int(data.get("number") or 0)
        if number and data.get("name"):
            window.know_person(label_of(data), str(data.get("vrc") or ""), person_color(number))
        window.set_speaker(str(data.get("src") or ""), label_of(data),
                           person_color(number), int(data.get("line") or 0),
                           named=many or bool(data.get("name")))
    elif name == "speaker_called":
        window.set_called(str(data.get("src") or ""), int(data.get("line") or 0),
                          bool(data.get("final")))
    elif name == "plugin_note":
        window.add_note(str(data.get("who") or ""), str(data.get("text") or ""))
    elif name == "speaker_overlap":
        window.set_crowd(str(data.get("src") or ""), int(data.get("line") or 0))
    elif name == "speaker_provisional":
        number = int(data.get("number") or 0)
        if number and data.get("name"):
            window.know_person(label_of(data), str(data.get("vrc") or ""), person_color(number))
        window.set_provisional(label_of(data) if number else "", person_color(number),
                               named=bool(number and data.get("name")))
    elif name == "speaker_spatial":
        window.set_spatial(float(data.get("pan") or 0.0), str(data.get("dist") or ""),
                           int(data.get("line") or 0), str(data.get("src") or ""),
                           bool(data.get("final")))
    elif name == "speaker_name_guess":
        window.set_name_guess(str(data.get("name") or ""), int(data.get("line") or 0),
                              str(data.get("src") or ""), bool(data.get("final")))
    elif name == "speaker_source":
        window.add_source(str(data.get("text") or ""), int(data.get("line") or 0))
    elif name == "speaker_caption":
        if data.get("final"):
            # 定稿：那一行从「正在确定」变成正式字幕，留在历史里等译文
            window.finish_caption(str(data.get("stable") or ""), int(data.get("line") or 0))
        else:
            window.update_caption(str(data.get("stable") or ""),
                                  str(data.get("tentative") or ""))
    elif name == "partial_translation" and data.get("channel") == "speaker":
        window.draft_translation(str(data.get("dst") or ""))
    else:
        return False
    return True


class SpeakerPinController(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window: PinWindow | None = None
        self.sample: PinWindow | None = None    # 预览用的示例窗口
        self._registered = False
        assert ctx.speaker is not None
        ctx.speaker.pin_requested.connect(self.open)
        ctx.speaker.listening_changed.connect(self._on_listening)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.theme_changed.connect(self._on_theme)
        ctx.saved.connect(self.sync)
        ctx.settings_changed.connect(self._on_setting)

    # ---------- 窗口 ----------
    def open(self) -> None:
        """把扬声器窗口叫出来（没有就建，有就显示）。"""
        s = self.ctx.settings
        if not s.speaker_pin:
            s.speaker_pin = True
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("speaker_pin")
        if s.speaker_view == "subtitle":        # 屏幕字幕样式由 ui/subtitle.py 接手
            self._drop()
            return
        if self.window is not None:
            self._register()
            self.window.show()
            return
        style = pin_style_from(s)
        x, y = on_screen(s.speaker_pin_x, s.speaker_pin_y, style.width)
        try:
            self.window = PinWindow(
                self.ctx.tokens, title=tr("扬声器通道"), x=x, y=y, style=style,
                on_move=self._on_moved, on_close=self._on_closed,
                on_style_change=self._on_style_change, on_mine=self._on_mine)
            self.window.set_show_mine(s.speaker_show_mic)
        except Exception as exc:                # noqa: BLE001
            log.info("创建扬声器通道窗口失败：%s", exc)
            self.window = None
            return
        if not s.speaker_pin_height:            # 第一次：按实测行高算出来的高度记下来
            s.speaker_pin_height = self.window.height()
        self._register()
        active = self.ctx.speaker.active() if self.ctx.speaker is not None else False
        self.window.set_status(tr("识别中") if active else tr("已暂停"))
        self.window.show()

    def hide(self) -> None:
        if self.window is not None:
            self.window.hide()

    def _drop(self) -> None:
        """换成屏幕字幕：聊天窗口整个收掉，不动任何设置。"""
        self._unregister()
        window, self.window = self.window, None
        if window is not None:
            window.destroy_window()

    def _register(self) -> None:
        engine = self.ctx.engine
        if engine is None or self._registered:
            return
        try:
            engine.router.register("speaker", self._on_pin_text)
            self._registered = True
        except Exception as exc:                # noqa: BLE001
            log.info("注册扬声器窗口出口失败：%s", exc)

    def _unregister(self) -> None:
        engine = self.ctx.engine
        if engine is None or not self._registered:
            return
        try:
            engine.router.unregister("speaker", self._on_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("注销扬声器通道出口失败：%s", exc)
        self._registered = False

    def _on_pin_text(self, text: str, meta: dict | None = None) -> None:
        """发布线程里调：只投事件，窗口在主线程画。时间戳跟着一起递。"""
        info = dict(meta or {})
        info.setdefault("ts", time.time())
        self.ctx.bridge.post("pin_append", {"text": text, "meta": info})

    # ---------- 事件 ----------
    def _on_event(self, name: str, payload: object) -> None:
        if self.window is not None:
            feed_pin(self.window, name, payload, mine=self.ctx.settings.speaker_show_mic)

    def _on_mine(self, on: bool) -> None:
        self.ctx.settings.speaker_show_mic = bool(on)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_show_mic")

    def _on_listening(self, on: bool) -> None:
        if on and self.ctx.settings.speaker_pin:
            self.open()
        if self.window is None:
            return
        self.window.set_status(tr("识别中") if on else tr("已暂停"))
        if not on:
            self.window.drop_caption()          # 停止时不留下半句「正在确定」的行

    def _on_theme(self, tokens: Tokens) -> None:
        for window in (self.window, self.sample):
            if window is not None:
                window.configure_style(tokens)

    def _on_setting(self, key: str) -> None:
        if key == "speaker_show_mic" and self.window is not None:
            self.window.set_show_mine(self.ctx.settings.speaker_show_mic)
        if key in ("speaker_pin", "speaker_preview") or key in PIN_KEYS:
            self.sync()

    # ---------- 预览 ----------
    def _sync_sample(self) -> None:
        """调样式时的示例窗口：和真窗口同一套样式、同一个位置。"""
        s = self.ctx.settings
        if not self.ctx.speaker_preview or s.speaker_view != "window":
            sample, self.sample = self.sample, None
            if sample is not None:
                sample.destroy_window()
                if self.window is not None and s.speaker_pin:
                    self.window.show()
            return
        style = pin_style_from(s)
        if self.sample is not None:
            if style.to_dict() != self.sample.pin_style.to_dict():
                self.sample.apply_style(style)
            return
        x, y = on_screen(s.speaker_pin_x, s.speaker_pin_y, style.width)
        self.sample = PinWindow(
            self.ctx.tokens, title=tr("扬声器通道"), x=x, y=y, style=style,
            on_move=self._on_moved, on_style_change=self._on_style_change,
            on_close=lambda: self.ctx.set_speaker_preview(False))
        lines = preview_entries(max(4, s.subtitle_lines), True, False)
        for number, entry in enumerate(lines, 1):
            self.sample.add_source(entry.extra, number)
            self.sample.set_translation(entry.text, {"src": entry.extra})
            self.sample.set_speaker(entry.extra, entry.speaker, entry.color, number)
        self.sample.set_status(tr("预览"))
        if self.window is not None:
            self.window.hide()
        self.sample.show()

    def sync(self) -> None:
        """设置 → 窗口：显隐与样式跟着设置（窗口自己改的已经一致，不会来回打架）。

        还没出现过的窗口只在扬声器通道开着时才建：启动后随便一次存盘不该把它弹出来。
        """
        s = self.ctx.settings
        self._sync_sample()
        if s.speaker_view == "subtitle":
            self._drop()
            return
        if self.sample is not None:
            return
        if not s.speaker_pin:
            self.hide()
            return
        if self.window is None or not self.window.isVisible():
            if self.ctx.speaker is not None and self.ctx.speaker.active():
                self.open()
            return
        style = pin_style_from(s)
        if style.to_dict() != self.window.pin_style.to_dict():
            self.window.apply_style(style)

    # ---------- 窗口回调 ----------
    def _on_moved(self, x: int, y: int) -> None:
        self.ctx.settings.speaker_pin_x = int(x)
        self.ctx.settings.speaker_pin_y = int(y)
        self.ctx.schedule_save()

    def _on_style_change(self, style: PinStyle) -> None:
        """窗口那边改了（齿轮面板 / 拖边框）：写回设置，并让设置页那几项跟着变。"""
        s = self.ctx.settings
        s.speaker_pin_font_size = int(style.font_size)
        s.speaker_pin_line_height = int(style.line_height)
        s.speaker_pin_opacity = float(style.opacity)
        s.speaker_pin_show_time = bool(style.show_time)
        s.speaker_pin_show_scrollbar = bool(style.show_scrollbar)
        s.speaker_pin_theme = str(style.theme)
        s.speaker_show_name = bool(style.show_speaker)
        s.speaker_show_lang = bool(style.show_lang)
        s.speaker_pin_color_text = bool(style.color_text)
        s.speaker_pin_history_limit = int(style.history_limit)
        s.speaker_pin_width = int(style.width)
        s.speaker_pin_height = int(style.height)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin_font_size")

    def _on_closed(self) -> None:
        """点了 ×：窗口收掉，并且把扬声器识别整条通道关掉。"""
        self.window = None
        self._unregister()
        if self.ctx.speaker is not None:
            self.ctx.speaker.close_window()

    def close(self) -> None:
        """退出程序：窗口收掉，不改任何设置。"""
        ctx = self.ctx
        pairs = [(ctx.bridge.engine_event, self._on_event), (ctx.theme_changed, self._on_theme),
                 (ctx.saved, self.sync), (ctx.settings_changed, self._on_setting)]
        if ctx.speaker is not None:
            pairs += [(ctx.speaker.pin_requested, self.open),
                      (ctx.speaker.listening_changed, self._on_listening)]
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._unregister()
        for window in (self.window, self.sample):
            if window is not None:
                window.destroy_window()
        self.window = self.sample = None
