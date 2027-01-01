"""图像识别（一次性）：框选 → 识别一次 → 选区旁开一个**全新的**小窗显示原文 / 译文。

无状态、一次性：
每次框选都把上一个窗口整个收掉再新建，并换一个新令牌 —— 上一次还没回来的译文
带着旧令牌，到了也会被丢掉，不会混进这一次的窗口。区域不记忆，每次重新框。
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRect, QTimer
from PySide6.QtGui import QCursor, QGuiApplication

from .. import screen, zhconv
from ..i18n import tr
from ..outputs import set_clipboard
from .context import AppContext
from .ocr_select import RegionPicker, Selection
from .pin_window import PinWindow
from .pins import on_screen
from .theme import Tokens

log = logging.getLogger("ui.ocr")

#: 自动关闭的计时多久走一格
TICK_MS = 500
#: 译文迟迟不齐时，最多多等这么久（本地模型还在加载之类）
TRANSLATE_WAIT_S = 60.0


class OcrController(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window: PinWindow | None = None
        self.picker: RegionPicker | None = None
        self.token = 0
        self._registered = False
        self._closed = False
        self._shot: Any = None
        self._waiting = 0                       # 还有几行译文没到
        self._left = 0.0                        # 再过几秒关窗口
        self._expiry = QTimer(self)
        self._expiry.setInterval(TICK_MS)
        self._expiry.timeout.connect(self._tick_expiry)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.theme_changed.connect(self._on_theme)

    # ---------- 框选 ----------
    def pick(self) -> None:
        """页面上的「框选并识别一次」和全局快捷键都走这里。"""
        if not self.ctx.settings.ocr_enabled:
            self.ctx.flash(tr("屏幕翻译没启用：先在「屏幕翻译」页打开开关"))
            return
        if not screen.CAN_GRAB:
            return
        if self.picker is not None and self.picker.active:
            return                              # 连按快捷键：沿用这一层（重抓会把遮罩抓进去）
        self.picker = RegionPicker(
            self.run_once, on_blind=self._blind if sys.platform == "linux" else None)
        self.picker.start()

    def _blind(self) -> None:
        self.ctx.flash(tr("截不了屏：系统没有允许，或者桌面不支持截图"))

    def run_once(self, selection: Selection) -> None:
        """框好了：小窗先摆到选区旁边，抓屏识别交给后台线程，识别完就停。"""
        self._shot = selection.frame
        self._show_window(selection.logical)
        self._set_last(tr("正在识别这一块…"))
        self.ctx.flash(tr("正在识别选区…"))
        engine = self.ctx.engine
        if engine is None:
            return
        token, post, box = self.token, self.ctx.bridge.post, tuple(selection.physical)
        frame = selection.frame

        def work() -> None:
            try:
                result = engine.ocr_once(box, frame=frame)
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if not result.get("ok"):
                post("ocr_error", {"message": str(result.get("error") or "识别失败"),
                                   "token": token})
                return
            text = (result.get("text") or "").strip()
            if not text:
                post("ocr_empty", {"ms": result.get("ms"), "token": token})
                return
            post("ocr_text", {"text": text, "ms": result.get("ms"), "token": token})

        threading.Thread(target=work, name="ocr-once", daemon=True).start()

    def _save_shot(self) -> None:
        """把框选的那块图存成 PNG（默认放在「图片」文件夹）。"""
        frame = getattr(self, "_shot", None)
        if frame is None:
            self.ctx.flash(tr("这次没有留下图片"))
            return
        import time as _time

        from PySide6.QtCore import QStandardPaths
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QFileDialog

        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        name = f"LCSAY_{_time.strftime('%Y%m%d_%H%M%S')}.png"
        path, _ = QFileDialog.getSaveFileName(None, tr("保存框选的图片"),
                                              str(Path(folder) / name), "PNG (*.png)")
        if not path:
            return
        height, width = frame.shape[:2]
        image = QImage(frame.data, width, height, width * 3, QImage.Format.Format_BGR888).copy()
        if image.save(str(path)):
            self.ctx.flash(tr("已保存：{p}", p=path))
        else:
            self.ctx.flash(tr("保存失败"))

    def _below_or_above(self, area: QRect) -> int:
        """选区下方；快贴到屏幕底部时改放到选区上方。"""
        screen = QGuiApplication.screenAt(area.center()) or QGuiApplication.primaryScreen()
        bottom = screen.availableGeometry().bottom() if screen is not None else 1080
        y = area.bottom() + 6
        if y + 200 > bottom:
            y = max(0, area.top() - 200)
        return y

    def _on_moved(self, x: int, y: int) -> None:
        """固定模式下用户把窗口拖到哪，就记到哪。"""
        self.ctx.settings.ocr_pin_x = int(x)
        self.ctx.settings.ocr_pin_y = int(y)
        self.ctx.schedule_save()

    def _show_window(self, area: QRect) -> None:
        """默认：位置取选区左下角，每次跟着选区走；开了「固定位置」则回到记着的位置。"""
        s = self.ctx.settings
        width = max(320, min(720, area.width()))
        fixed = bool(getattr(s, "ocr_pin_fixed", False))
        if fixed and s.ocr_pin_x >= 0 and s.ocr_pin_y >= 0:
            # 固定模式：每次都回到记着的位置（拖到哪记到哪），不跟选区走
            x, y = on_screen(s.ocr_pin_x, s.ocr_pin_y, width)
        else:
            x, y = area.left(), self._below_or_above(area)
            if fixed:                           # 第一次：先记下，之后固定在这
                s.ocr_pin_x, s.ocr_pin_y = x, y
                self.ctx.schedule_save()
        self.token += 1
        self._drop_window()
        try:
            self.window = PinWindow(self.ctx.tokens, title=tr("图像识别"), x=x, y=y,
                                    lines=4, width=width, stateless=True,
                                    placeholder=tr("正在识别这一块…"), on_close=self._on_closed,
                                    on_move=self._on_moved if fixed else None,
                                    on_save=self._save_shot)
            self.window.set_status(tr("识别中"))
            self.window.show()
        except Exception as exc:                # noqa: BLE001
            log.info("创建图像识别窗口失败：%s", exc)
            self.window = None
            return
        engine = self.ctx.engine
        if engine is not None and not self._registered:
            try:
                engine.router.register("ocr", self._on_pin_text)   # 同一个回调是幂等的
                self._registered = True
            except Exception as exc:            # noqa: BLE001
                log.info("注册图像识别出口失败：%s", exc)

    # ---------- 看完自己关 ----------
    def _arm(self, waiting: int = 0) -> None:
        self._waiting = waiting
        self._left = float(self.ctx.settings.ocr_auto_close_s)
        if waiting:
            self._left += TRANSLATE_WAIT_S
        self._expiry.start()

    def _tick_expiry(self) -> None:
        if self.window is None:
            self._expiry.stop()
            return
        s = self.ctx.settings
        if not s.ocr_auto_close:
            return
        if self.window.frameGeometry().contains(QCursor.pos()):     # 正在看：重新数
            self._left = max(self._left, float(s.ocr_auto_close_s))
            return
        self._left -= TICK_MS / 1000.0
        if self._left <= 0:
            self._drop_window()
            self._unregister()
            self.ctx.bridge.post("refresh_ocr", {})

    def _drop_window(self) -> None:
        self._expiry.stop()
        old, self.window = self.window, None
        if old is not None:
            old.destroy_window()

    def _on_pin_text(self, text: str, meta: dict | None = None) -> None:
        """发布线程里调：只投事件。"""
        self.ctx.bridge.post("ocr_pin_append", {"text": text, "meta": dict(meta or {})})

    def _unregister(self) -> None:
        engine = self.ctx.engine
        if engine is None or not self._registered:
            return
        try:
            engine.router.unregister("ocr", self._on_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("注销图像识别出口失败：%s", exc)
        self._registered = False

    def _on_closed(self) -> None:
        """点了小窗的 ×：只关这个窗口，识别本身照旧可用（再按快捷键会重新建窗）。"""
        self._expiry.stop()
        self.window = None
        self._unregister()
        self.ctx.bridge.post("refresh_ocr", {})
        self.ctx.flash(tr("图像识别窗口已关闭；再按快捷键可以重新框一次"))

    # ---------- 结果 ----------
    def _set_last(self, text: str) -> None:
        """屏幕翻译页那一行「上次识别结果」。"""
        self.ctx.last_ocr_result = text
        self.ctx.bridge.post("refresh_ocr", {})

    def _stale(self, data: dict) -> bool:
        """这条结果属于上一次框选：用户已经框了新的一块，旧结果不再显示。"""
        token = data.get("token")
        return token is not None and token != self.token

    def _on_event(self, name: str, payload: object) -> None:
        if self._closed:
            return
        data = payload if isinstance(payload, dict) else {}
        if name == "pick_ocr_region":
            try:
                self.pick()
            except Exception as exc:            # noqa: BLE001
                log.info("唤起框选失败：%s", exc)
                self.ctx.flash(f"框选失败：{exc}")
        elif name == "ocr_text" and not self._stale(data):
            self._on_text(data)
        elif name == "ocr_error" and not self._stale(data):
            message = str(data.get("message") or "识别失败")
            log.warning("图像识别失败：%s", message)
            self._set_last(tr("上次识别失败：{err}").format(err=message[:80]))
            if self.window is not None:
                self.window.append_error(tr("识别失败：{err}").format(err=message[:120]))
                self._arm()
            self.ctx.flash(tr("图像识别失败：{err}").format(err=message[:80]))
        elif name == "ocr_empty" and not self._stale(data):
            ms = int(data.get("ms") or 0)
            self._set_last(tr("上次识别：没认出文字 · {ms} ms").format(ms=ms))
            log.info("图像识别（一次性）：没认出文字（%d ms）", ms)
            if self.window is not None:
                self.window.append_note(tr("这一块没认出文字（{ms} ms）").format(ms=ms))
                self._arm()
            self.ctx.flash(tr("这一块没认出文字"))
        elif name == "ocr_pin_append":
            meta = dict(data.get("meta") or {})
            if self._stale(meta):
                return                          # 上一次框选迟到的译文：不进新窗口
            text = str(data.get("text") or "")
            if self.window is not None:
                # 译文按原句挂到它那一行下面；翻译没出来时原文行已经在了
                self.window.set_translation(text, meta)
                if self._waiting:
                    self._waiting -= 1
                    if not self._waiting:
                        self._arm()
            s = self.ctx.settings
            if (not meta.get("untranslated") and s.ocr_clipboard
                    and s.ocr_clipboard_mode == "translation"):
                set_clipboard(text)
        elif name == "ocr_disabled":
            self._drop_window()

    def _on_text(self, data: dict) -> None:
        text = zhconv.for_recognized(str(data.get("text") or "").strip(),
                                     self.ctx.settings.ocr_source_lang)
        ms = int(data.get("ms") or 0)
        lines = len(text.splitlines())
        self._set_last(tr("上次识别：{n} 行 · {ms} ms").format(n=lines, ms=ms))
        log.info("图像识别（一次性）：%d 行 / %d ms", lines, ms)
        self.ctx.flash(tr("识别完成：{n} 行 · {ms} ms").format(n=lines, ms=ms))
        s = self.ctx.settings
        if (s.ocr_clipboard and (s.ocr_clipboard_mode or "source") == "source"
                and set_clipboard(text)):
            self.ctx.flash(tr("识别原文已写入剪贴板（{n} 字）").format(n=len(text)))
        translate = bool(getattr(s, "ocr_translate", True))
        # 原文先上窗口，一行一条；要翻译的话这些行等着译文按原句挂到下面
        if self.window is not None:
            self.window.append(text, pairable=translate)
            self._arm(sum(1 for line in text.splitlines() if line.strip()) if translate else 0)
        engine = self.ctx.engine
        if not translate:
            if engine is not None:              # 不翻译也要进统计
                try:
                    engine.record_channel_display("ocr", text)
                except Exception as exc:        # noqa: BLE001
                    log.info("记录图像识别统计失败：%s", exc)
            if self.ctx.session is not None:    # 也要进「本次会话」：译文、耗时列都是 —
                self.ctx.session.add({"dst": "", "src": text, "channel": "ocr",
                                      "ts": time.time(), "stt_ms": None,
                                      "translate_ms": None, "chatbox": [],
                                      "untranslated": True})
            return
        # 每行单独翻：屏幕上多半是菜单 / 说明，一行一句更像话；令牌跟着每一句走到出口
        for line in text.splitlines() or [text]:
            line = line.strip()
            if line and engine is not None:
                try:
                    engine.feed_sentence(line, None, channel="ocr",
                                         meta={"token": self.token})
                except Exception as exc:        # noqa: BLE001
                    log.info("图像识别投递翻译失败：%s", exc)

    def _on_theme(self, tokens: Tokens) -> None:
        if self.window is not None:
            self.window.configure_style(tokens)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for signal, slot in ((self.ctx.bridge.engine_event, self._on_event),
                             (self.ctx.theme_changed, self._on_theme)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if self.picker is not None and self.picker.active:
            self.picker.cancel()
        self._unregister()
        self._drop_window()
