"""本机接口的开关：按设置起停服务，把引擎事件转给订阅者，替它做翻译。"""

from __future__ import annotations

import copy
import logging
import threading
from functools import cached_property
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from ..i18n import tr
from ..settings import LANG_NAMES
from ..translator import Translator, build_translator
from .context import AppContext

if TYPE_CHECKING:
    from .. import local_api  # 运行时用到才导入：默认关，别让每次启动都带上 http.server

log = logging.getLogger("ui.local_api")

#: 接口里的动作名 -> 总线事件
CONTROL_EVENTS = {"say": "api_say", "toggle_mic": "toggle", "toggle_speaker": "toggle_speaker",
                  "toggle_tts": "tts_toggle", "stop_speaking": "tts_stop"}

#: 这些设置变了，缓存着的翻译器就得重建
TRANSLATOR_KEYS = ("engine", "base_url", "model", "api_key", "deepl_api_key", "google_api_key",
                   "user_agent", "timeout_s", "translate_proxy", "active_style", "bili_mode")


class ApiTranslator:
    """给接口用的翻译器：语言对按请求来，其余沿用用户的翻译设置。请求线程里调。"""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._cache: dict[tuple, Translator] = {}

    def __call__(self, text: str, source: str, target: str) -> str:
        if target not in LANG_NAMES or (source != "auto" and source not in LANG_NAMES):
            raise ValueError("unsupported language")
        translator = self._get(source, target)
        out = []
        for line in text.split("\n"):
            if not line.strip():
                out.append("")
                continue
            pair = translator.translate_window(line)
            if pair is None:
                raise RuntimeError(translator.last_window_reason or "failed")
            out.append(pair[1])
        return "\n".join(out)

    def _get(self, source: str, target: str) -> Translator:
        settings = self.ctx.settings
        key = (source, target, *(str(getattr(settings, k, "")) for k in TRANSLATOR_KEYS))
        with self._lock:
            found = self._cache.get(key)
            if found is None:
                if len(self._cache) >= 4:       # 语言对不多；超了就丢最早建的
                    self._cache.pop(next(iter(self._cache))).close()
                mine = copy.copy(settings)
                mine.source_lang, mine.target_lang = source, target
                found = self._cache[key] = build_translator(mine)
            return found

    def close(self) -> None:
        with self._lock:
            cache, self._cache = self._cache, {}
        for translator in cache.values():
            translator.close()


class LocalApiController(QObject):
    """`changed()`：开了、关了或开不起来。`error` 非空就是开不起来的原因。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.translator = ApiTranslator(ctx)
        self.server: local_api.ApiServer | None = None
        self.error = ""
        self._running_as: tuple | None = None
        ctx.bridge.engine_event.connect(self._on_event)

    @cached_property
    def feed(self) -> local_api.LiveFeed:
        from .. import local_api

        return local_api.LiveFeed()

    @property
    def running(self) -> bool:
        return self.server is not None

    def base_url(self) -> str:
        from .. import local_api

        port = self.server.port if self.server else self.ctx.settings.api_port
        return f"http://{local_api.HOST}:{port}"

    def overlay_url(self) -> str:
        return f"{self.base_url()}/overlay?token={self.ctx.settings.api_token}"

    def ensure_token(self) -> None:
        from .. import local_api

        if len(self.ctx.settings.api_token) < 16:
            self.ctx.settings.api_token = local_api.new_token()
            self.ctx.schedule_save()

    def sync(self) -> None:
        """按开关、端口、口令起停。设置没变就什么都不做。"""
        s = self.ctx.settings
        if not s.api_enabled:
            if self.server is not None or self.error:
                self.stop()
                self.changed.emit()
            return
        self.ensure_token()
        wanted = (s.api_port, s.api_token)
        if self.server is not None and wanted == self._running_as:
            return
        self.stop()
        from .. import local_api

        server = local_api.ApiServer(
            self.feed, s.api_token, translate=self.translator, history=self._history,
            history_allowed=lambda: bool(self.ctx.settings.api_history),
            control=self._control,
            control_allowed=lambda: bool(self.ctx.settings.api_control))
        try:
            server.start(s.api_port)
        except OSError as exc:
            self.error = tr("端口 {port} 打不开，换一个试试", port=s.api_port)
            log.warning("本机接口开不起来：%s", exc)
            self.ctx.flash(self.error)
        else:
            self.server, self._running_as, self.error = server, wanted, ""
        self.changed.emit()

    def stop(self) -> None:
        server, self.server = self.server, None
        self._running_as, self.error = None, ""
        if server is not None:
            server.stop()

    def close(self) -> None:
        self.stop()
        self.translator.close()

    def _control(self, action: str, data: dict) -> None:
        """请求线程里调：只往总线上丢一条事件，真正的动作在界面线程做（和热键同一套）。"""
        log.info("本机接口控制：%s", action)
        self.ctx.bridge.post(CONTROL_EVENTS[action], data)

    def _history(self):
        journal = getattr(self.ctx.engine, "journal", None)
        return None if journal is None else journal.store

    def _on_event(self, name: str, payload: object) -> None:
        if self.server is None or not isinstance(payload, dict):
            return
        if name in ("published", "untranslated"):
            self.feed.publish("translation", str(payload.get("channel") or "mic"),
                              text=str(payload.get("src") or ""),
                              translation=str(payload.get("dst") or "")
                              if name == "published" else "")
        elif name == "partial_translation":
            self.feed.publish("partial", str(payload.get("channel") or "mic"),
                              text=str(payload.get("src") or ""),
                              translation=str(payload.get("dst") or ""))
        elif name in ("caption", "speaker_caption"):
            stable = str(payload.get("stable") or "")
            self.feed.publish("caption", "mic" if name == "caption" else "speaker",
                              text=stable + str(payload.get("tentative") or ""),
                              final=bool(payload.get("final")))
