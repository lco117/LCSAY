"""本次会话：译文记录（首页表格、统计页的数据源）与实时字幕。

放在 AppContext 上而不是首页里：换界面语言会重建页面，记录不能跟着页面一起没了
。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .speaker_names import label_of


class SessionStore(QObject):
    """`added(item)`：新的一行；`cleared()`：清空了；
    `caption_changed(stable, tentative, final)`。"""

    # 要写 object：写 dict 的话 PySide 会复制一份再发，表格按「是不是同一条」找行就永远找不到
    added = Signal(object)
    relabelled = Signal(object)             # 某一行认出了说话人，或者补上了朗读耗时
    cleared = Signal()
    caption_changed = Signal(str, str, bool)

    def __init__(self, bridge: QObject | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.items: list[dict] = []
        #: 历史句号 → 说话人。认人和翻译谁先回来不一定
        self._speakers: dict[int, str] = {}
        #: 历史句号 → 朗读耗时（毫秒）。朗读和发布谁先好不一定
        self._tts_ms: dict[int, int] = {}
        self.caption: tuple[str, str] = ("", "")
        engine_event = getattr(bridge, "engine_event", None)
        if engine_event is not None:
            engine_event.connect(self._on_event)

    def add(self, item: dict) -> None:
        item = dict(item or {})
        if item.get("line") in self._speakers:
            item["speaker"] = self._speakers[item["line"]]
        if item.get("line") in self._tts_ms:
            item["tts_ms"] = self._tts_ms[item["line"]]
        self.items.append(item)
        self.added.emit(item)

    def clear(self) -> None:
        self.items = []
        self._speakers = {}
        self._tts_ms = {}
        self.cleared.emit()

    def set_caption(self, stable: str, tentative: str = "", final: bool = False) -> None:
        # 定稿之后这句就归翻译了：重建页面时不能再当「正在说」显示
        self.caption = ("", "") if final else (stable, tentative)
        self.caption_changed.emit(stable, tentative, final)

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name in ("published", "untranslated"):
            self.add(data)
        elif name == "speaker_label":
            line = int(data.get("line") or 0)
            label = label_of(data)
            self._speakers[line] = label
            for item in self.items:
                if line and item.get("line") == line:
                    item["speaker"] = label
                    self.relabelled.emit(item)
        elif name == "tts_timed":
            line = int(data.get("line") or 0)
            if line:
                self._tts_ms[line] = int(data.get("ms") or 0)
                for item in self.items:
                    if item.get("line") == line:
                        item["tts_ms"] = self._tts_ms[line]
                        self.relabelled.emit(item)
        elif name == "caption":
            self.set_caption(str(data.get("stable") or ""), str(data.get("tentative") or ""),
                             bool(data.get("final")))
