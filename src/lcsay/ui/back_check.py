"""「每句都翻回来给我看」：我的话翻完发出去后，把译文再翻回我的语言，在自己的字幕里显示一行。

只有自己看得见。要多发一次翻译请求，所以默认关。说得太快来不及时只翻最新的一句。
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject

from ..i18n import tr
from ..pair_translator import PairTranslator
from ..zhconv import base_lang
from .context import AppContext
from .dialogs.ask_card import my_language, one_translation

log = logging.getLogger("ui.ask")

#: 「好的」「谢谢」这种短句不用核对
MIN_CHARS = 4


class BackChecker(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._translate = PairTranslator(lambda: ctx.settings)
        self._lock = threading.Lock()
        self._next: tuple[str, str] | None = None
        self._busy = False
        ctx.bridge.engine_event.connect(self._on_event)

    def _on_event(self, name: str, payload: object) -> None:
        if name != "published" or not self.ctx.settings.back_check:
            return
        item = payload if isinstance(payload, dict) else {}
        src, dst = str(item.get("src") or "").strip(), one_translation(str(item.get("dst") or ""))
        lang = my_language(self.ctx)
        if (item.get("channel", "mic") != "mic" or len(src) < MIN_CHARS or not dst or dst == src
                or base_lang(lang) == base_lang(self.ctx.settings.target_lang)):
            return
        with self._lock:
            self._next = (dst, lang)
            if self._busy:
                return
            self._busy = True
        threading.Thread(target=self._run, name="back-check", daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._lock:
                job, self._next = self._next, None
                if job is None or self.ctx.closing:
                    self._busy = False
                    return
            try:
                back = self._translate(job[0], "auto", job[1])
            except Exception as exc:            # noqa: BLE001 - 核对不成不打扰
                log.info("译文没翻回来：%s", exc)
                continue
            self.ctx.bridge.post("plugin_note", {"who": tr("翻回来"), "text": back})

    def close(self) -> None:
        self._translate.close()
