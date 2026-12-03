"""本次会话：译文记录（首页表格、统计页的数据源）与实时字幕。

放在 AppContext 上而不是首页里：换界面语言会重建页面，记录不能跟着页面一起没了
。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class SessionStore(QObject):
    """`added(item)`：新的一行；`cleared()`：清空了；
    `caption_changed(stable, tentative, final)`。"""

    added = Signal(dict)
    cleared = Signal()
    caption_changed = Signal(str, str, bool)

    def __init__(self, bridge: QObject | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.items: list[dict] = []
        self.caption: tuple[str, str] = ("", "")
        engine_event = getattr(bridge, "engine_event", None)
        if engine_event is not None:
            engine_event.connect(self._on_event)

    def add(self, item: dict) -> None:
        item = dict(item or {})
        self.items.append(item)
        self.added.emit(item)

    def clear(self) -> None:
        self.items = []
        self.cleared.emit()

    def set_caption(self, stable: str, tentative: str = "", final: bool = False) -> None:
        # 定稿之后这句就归翻译了：重建页面时不能再当「正在说」显示
        self.caption = ("", "") if final else (stable, tentative)
        self.caption_changed.emit(stable, tentative, final)

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name in ("published", "untranslated"):
            self.add(data)
        elif name == "caption":
            self.set_caption(str(data.get("stable") or ""), str(data.get("tentative") or ""),
                             bool(data.get("final")))
