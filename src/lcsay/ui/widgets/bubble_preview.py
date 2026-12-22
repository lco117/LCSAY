"""气泡模板旁边的小预览：用示例句子排一遍，语言和读音可以随手换着看。

这里的选项只管预览，不改任何设置。
"""

from __future__ import annotations

import copy
import logging
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ... import chunking, ja_dict, romanize
from ...i18n import tr
from ...settings import LANG_LABELS
from ..context import AppContext
from .controls import Combo

log = logging.getLogger("lcsay.ui.preview")

#: 同一句话的各种语言版本：原文和译文都从这里挑
SAMPLES = {
    "zh": "今天天气真好", "zh-Hant": "今天天氣真好", "en": "The weather is nice today",
    "ja": "今日はいい天気ですね", "ko": "오늘 날씨 정말 좋네요", "es": "Hoy hace muy buen tiempo",
    "fr": "Il fait très beau aujourd'hui", "de": "Heute ist das Wetter schön",
    "ru": "Сегодня отличная погода", "pt": "O tempo está ótimo hoje",
    "it": "Oggi il tempo è bellissimo", "th": "วันนี้อากาศดีจัง", "vi": "Hôm nay trời đẹp quá",
    "id": "Cuaca hari ini bagus sekali", "ar": "الطقس جميل اليوم", "tr": "Bugün hava çok güzel",
    "pl": "Dzisiaj jest piękna pogoda", "nl": "Het is mooi weer vandaag",
    "uk": "Сьогодні чудова погода", "hi": "आज मौसम बहुत अच्छा है",
}
#: 现在取不到值（没在放歌、没进房间）时，预览里拿来占位的
STAND_INS = {"song": "夜に駆ける", "artist": "YOASOBI", "album": "THE BOOK",
             "world": "The Black Cat", "players": "12"}
PANEL_W = 300


class BubblePreview(QWidget):
    warmed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._template = ""
        self._warming = False
        self.setFixedWidth(PANEL_W)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)

        stage = QFrame(self)
        stage.setObjectName("bubbleStage")
        stage.setStyleSheet(
            "#bubbleStage { border-radius: 10px; background: qlineargradient(x1:0, y1:0, x2:0, "
            "y2:1, stop:0 #5a7aa8, stop:1 #2b3548); }")
        stage.setMinimumHeight(120)
        inner = QVBoxLayout(stage)
        self.bubble = QLabel(stage)
        self.bubble.setWordWrap(True)
        self.bubble.setTextFormat(Qt.TextFormat.PlainText)
        self.bubble.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bubble.setFixedWidth(PANEL_W - 50)
        self.bubble.setStyleSheet("background: #ffffff; color: #111111; border-radius: 12px;"
                                  " padding: 7px 10px;")
        self.count = QLabel(stage)
        self.count.setStyleSheet("color: #dbe4ee; background: transparent;")
        inner.addStretch(1)
        inner.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)
        inner.addStretch(1)
        inner.addWidget(self.count, 0, Qt.AlignmentFlag.AlignRight)
        box.addWidget(stage)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        languages = [(code, tr(name)) for code, name in LANG_LABELS.items()]
        self.source = self._combo(grid, 0, 0, "我说", languages)
        self.first = self._combo(grid, 0, 1, "译成", languages)
        self.second = self._combo(grid, 1, 0, "第二种", [("", tr("无")), *languages])
        self.ja_style = self._combo(grid, 1, 1, "日语读法",
                                 [("romaji", tr("罗马字")), ("kana", tr("平假名"))])
        box.addLayout(grid)
        checks = QHBoxLayout()
        self.reading = QCheckBox(tr("译文读音"), self)
        self.source_reading = QCheckBox(tr("原文读音"), self)
        for check in (self.reading, self.source_reading):
            check.toggled.connect(lambda _on: self.refresh())
            checks.addWidget(check)
        checks.addStretch(1)
        box.addLayout(checks)
        self.note = QLabel(self)
        self.note.setProperty("role", "hint")
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        self.warmed.connect(self._on_warmed)

    def _combo(self, grid: QGridLayout, row: int, column: int, text: str,
               options: list[tuple[str, str]]) -> Combo:
        label = QLabel(tr(text), self)
        label.setProperty("role", "hint")
        combo = Combo(self)
        for key, name in options:
            combo.addItem(name, key)
        combo.currentIndexChanged.connect(lambda _i: self.refresh())
        grid.addWidget(label, row * 2, column)
        grid.addWidget(combo, row * 2 + 1, column)
        return combo

    def follow_settings(self) -> None:
        """选项回到当前设置的样子。"""
        s = self.ctx.settings
        picks = ((self.source, s.source_lang, "zh"), (self.first, s.target_lang, "en"),
                 (self.second, s.second_target, ""), (self.ja_style, s.ja_reading, "romaji"))
        for combo, value, fallback in picks:
            at = combo.findData(value)
            combo.blockSignals(True)
            combo.setCurrentIndex(at if at >= 0 else combo.findData(fallback))
            combo.blockSignals(False)
        for check, on in ((self.reading, s.pinyin_enabled or s.ja_bubble_enabled),
                          (self.source_reading,
                           s.pinyin_source_enabled or s.ja_bubble_source_enabled)):
            check.blockSignals(True)
            check.setChecked(bool(on))
            check.blockSignals(False)
        self.refresh()

    def set_template(self, template: str) -> None:
        self._template = template
        self.refresh()

    # ---------- 排一遍 ----------
    def _sample(self, code: str) -> str:
        return SAMPLES.get(code) or f"({tr(LANG_LABELS.get(code, code))})"

    def _view(self) -> object:
        """当前设置的副本，换上预览里选的语言和读音开关。"""
        view = copy.copy(self.ctx.settings)
        second = str(self.second.currentData() or "")
        view.source_lang = str(self.source.currentData())
        view.target_lang = str(self.first.currentData())
        view.second_lang_enabled = bool(second)
        if second:
            view.second_target_lang = second
        view.translate_enabled = True
        view.pinyin_enabled = view.ja_bubble_enabled = self.reading.isChecked()
        view.pinyin_source_enabled = self.source_reading.isChecked()
        view.ja_bubble_source_enabled = self.source_reading.isChecked()
        view.ja_reading = str(self.ja_style.currentData())
        return view

    def _extras(self, template: str) -> dict[str, str]:
        tokens = chunking.extra_tokens(template)
        board = self.ctx.board
        if not tokens or board is None:
            return {}
        found = board.bubble_values(tokens)
        for name, value in STAND_INS.items():
            if name in found and not found[name]:
                found[name] = value
        return found

    def render_text(self) -> str:
        template = self._template
        if not template:
            return ""
        view = self._view()
        source = self._sample(view.source_lang)                   # type: ignore[attr-defined]
        second = view.second_target                               # type: ignore[attr-defined]
        translated = self._sample(view.target_lang)               # type: ignore[attr-defined]
        if second:
            translated += "\n" + self._sample(second)
        if not chunking.has_translation(template):                # 只发原文：发的就是原话
            translated = source
            view.translate_enabled = False                        # type: ignore[attr-defined]
        annotate = romanize.for_channel(view, "mic")
        spoken = romanize.for_spoken(view)
        roman = annotate(translated) if annotate else ""
        source_roman = spoken(source) if spoken else ""
        # 和发送时一样：按钮拼得出的默认排法走原来的排版，其余按模板
        show_source, source_first = True, False
        if template == "{translation}":
            show_source, template = False, ""
        elif template in ("{translation} ({original})", "{original} ({translation})"):
            source_first, template = template.startswith("{original}"), ""
        return chunking.format_pair(translated, source, show_source, roman, source_first,
                                    source_roman, template=template,
                                    extras=self._extras(self._template))

    def refresh(self) -> None:
        if ja_dict.pending() and (self.reading.isChecked() or self.source_reading.isChecked()):
            self._warm()
        try:
            text = self.render_text()
        except Exception as exc:  # noqa: BLE001 - 预览出错不能影响页面
            log.info("气泡预览失败：%s", exc)
            text = ""
        self.bubble.setText(text or "—")
        self.bubble.adjustSize()
        self.count.setText(f"{len(text)} / 144")
        japanese = "ja" in (self.source.currentData(), self.first.currentData(),
                            self.second.currentData())
        wanted = self.reading.isChecked() or self.source_reading.isChecked()
        missing = japanese and wanted and not ja_dict.installed()
        self.note.setText(tr("日语读音要先在「注音」页下载词典。") if missing else "")
        self.note.setVisible(missing)

    def _warm(self) -> None:
        """首次加载词典要几秒，放后台，页面照常能点。"""
        if self._warming:
            return
        self._warming = True

        def work() -> None:
            ja_dict.tokenizer()
            self.warmed.emit()

        threading.Thread(target=work, name="ja-dict-load", daemon=True).start()

    def _on_warmed(self) -> None:
        self._warming = False
        self.refresh()
