"""气泡模板旁边的小预览：用示例句子排一遍，语言和读音可以随手换着看。

这里的选项只管预览，不改任何设置。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QBoxLayout,
    QGridLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ... import bubble_layout, chunking, ja_dict
from ...i18n import tr
from ...settings import LANG_LABELS
from ...zhconv import base_lang
from ..context import AppContext
from ..theme import current_tokens
from .chatbox import ChatboxBubble
from .controls import Combo, ToggleSwitch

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
#: 中文、日语那两句的读音（预览不靠词典，也不用等它加载）
SAMPLE_PINYIN = "jīntiān tiānqì zhēn hǎo"
SAMPLE_ROMAJI = "kyō wa ii tenki desu ne"
SAMPLE_KANA = "きょうはいいてんきですね"
#: 现在取不到值（没在放歌、没进房间）时，预览里拿来占位的
STAND_INS = {"song": "夜に駆ける", "artist": "YOASOBI", "album": "THE BOOK",
             "world": "The Black Cat", "players": "12"}
PANEL_W = 380


class SmallBubble(ChatboxBubble):
    """和气泡看板那只一个样子，小一号，只看不改。"""

    box_h, box_max_w, fonts = 100, PANEL_W, (16, 15, 14, 13, 12, 11, 10, 9, 8)

    raw = 0                              # 没截断时的字数：超出 144 的部分发不出去

    def show_text(self, text: str) -> None:
        self.raw = len(text)
        self.state.message = (text, 1, 1, "") if text else None
        self._sync()
        self.update()

    def count_of(self, view) -> int:
        return self.raw if view.text else 0

    def _clickable(self, point) -> bool:
        return False


class BubblePreview(QWidget):
    #: 预览选的语言、读音开关变了：输入框里显示的模板要跟着换
    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._custom = ""                  # 手写过的模板；空 = 按按钮拼
        self._shown = ""                   # 这会儿排的是哪个
        self.setFixedWidth(PANEL_W)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)

        self.bubble = SmallBubble("—", self)
        box.addWidget(self.bubble)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        languages = [(code, tr(name)) for code, name in LANG_LABELS.items()]
        self.source = self._combo(grid, 0, 0, "我说", languages)
        self.first = self._combo(grid, 0, 1, "译成", languages)
        self.second = self._combo(grid, 1, 0, "第二种", [("", tr("无")), *languages])
        self.ja_style = self._combo(grid, 1, 1, "日语读法",
                                    [("romaji", tr("罗马字")), ("kana", tr("平假名"))])
        box.addLayout(grid)
        checks = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        checks.setSpacing(6)
        self.reading = ToggleSwitch(tr("译文读音"), self)
        self.source_reading = ToggleSwitch(tr("原文读音"), self)
        self.reading.toggled.connect(
            lambda on: self._switch(("pinyin_enabled", "ja_bubble_enabled"), on))
        self.source_reading.toggled.connect(
            lambda on: self._switch(("pinyin_source_enabled", "ja_bubble_source_enabled"), on))
        for check in (self.reading, self.source_reading):
            check.ensurePolished()
            checks.addWidget(check)
        wide = self.reading.sizeHint().width() + self.source_reading.sizeHint().width()
        if wide + checks.spacing() > PANEL_W:      # 德语这样的长文字：一行一个
            checks.setDirection(QBoxLayout.Direction.TopToBottom)
        else:
            checks.addStretch(1)
        link = (f'<a href="ja_dict" style="color: {current_tokens().accent}">'
                f'{tr("日语词典")}</a>')
        # 缺词典的提示固定在气泡左下角（尾巴左边那块本来就空着）
        self.note = QLabel(tr("缺{link}", link=link), self.bubble)
        self.note.setProperty("role", "hint")
        self.note.setToolTip(tr("这里用示例读音预览；实际发送日语读音要先下载词典。"))
        self.note.linkActivated.connect(self._open_dictionary)
        box.addLayout(checks)

    def _combo(self, grid: QGridLayout, row: int, column: int, text: str,
               options: list[tuple[str, str]]) -> Combo:
        label = QLabel(tr(text), self)
        label.setProperty("role", "hint")
        combo = Combo(self)
        for key, name in options:
            combo.addItem(name, key)
        combo.currentIndexChanged.connect(lambda _i: self._picked(combo))
        grid.addWidget(label, row, column * 2)
        grid.addWidget(combo, row, column * 2 + 1)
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

    def _store(self, changed: dict[str, object]) -> None:
        s = self.ctx.settings
        for name, value in changed.items():
            if getattr(s, name) != value:
                setattr(s, name, value)
                self.ctx.settings_changed.emit(name)
        self.ctx.schedule_save()

    def _switch(self, names: tuple[str, ...], on: bool) -> None:
        """读音开关是真开关：和「注音」页是同一份设置。"""
        self._store(dict.fromkeys(names, bool(on)))
        self.changed.emit()

    def _picked(self, combo: Combo) -> None:
        if combo is self.ja_style:              # 读法是真设置；几个语言下拉只管预览
            self._store({"ja_reading": str(combo.currentData())})
        self.changed.emit()

    def set_custom(self, template: str) -> None:
        self._custom = template
        # 手写的排法里读音看框里的变量，开关管不到它
        for widget in (self.reading, self.source_reading, self.ja_style):
            widget.setEnabled(not template)
        self.show_template(self.current_template())

    def show_template(self, template: str) -> None:
        self._shown = template
        self.refresh()

    # ---------- 排一遍 ----------
    def _picks(self) -> tuple[str, list[str]]:
        first = str(self.first.currentData())
        second = str(self.second.currentData() or "")
        return str(self.source.currentData()), [first, *([second] if second not in ("", first)
                                                          else [])]

    def separator_field(self) -> str:
        """「中间怎么隔」现在改的是哪一项：看预览里选没选第二种语言。"""
        return bubble_layout.separator_field(len(self._picks()[1]) > 1)

    def preset(self, content: str = "", separator: str | None = None,
               reading_separator: str | None = None) -> str:
        """按钮拼出来的模板，语言用预览里选的。"""
        spoken, translations = self._picks()
        return bubble_layout.preset(self.ctx.settings, content, separator, translations, spoken,
                                    reading_separator)

    def current_template(self) -> str:
        return self._custom or self.preset()

    def _sample(self, code: str) -> str:
        return SAMPLES.get(code) or f"({tr(LANG_LABELS.get(code, code))})"

    def _readings(self, code: str, prefix: str) -> dict[str, str]:
        """示例句子的读音：写好的，不需要日语词典。"""
        lang = base_lang(code)
        if lang == "zh":
            return {prefix + "pinyin_reading": SAMPLE_PINYIN}
        if lang == "ja":
            return {prefix + "romanized_reading": SAMPLE_ROMAJI,
                    prefix + "hiragana_reading": SAMPLE_KANA}
        return {}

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
        template = self._shown
        if not template:
            return ""
        spoken, translations = self._picks()
        source = self._sample(spoken)
        translated = "\n".join(self._sample(code) for code in translations)
        if not chunking.has_translation(template):              # 只发原文：发的就是原话
            translated = source
        named: dict[str, str] = {}
        for code in translations:
            named.update(self._readings(code, ""))
        roman = chunking.PerLine([], named)
        source_roman = chunking.PerLine([], self._readings(spoken, bubble_layout.ORIGINAL))
        return chunking.format_pair(translated, source, True, roman, False, source_roman,
                                    template=template, extras=self._extras(template))

    def refresh(self) -> None:
        try:
            text = self.render_text()
        except Exception as exc:  # noqa: BLE001 - 预览出错不能影响页面
            log.info("气泡预览失败：%s", exc)
            text = ""
        self.bubble.show_text(text)
        _spoken, translations = self._picks()
        japanese = "ja" in [_spoken, *translations]
        wanted = "romanized_reading" in self._shown or "hiragana_reading" in self._shown
        self.note.setVisible(japanese and wanted and not ja_dict.installed())
        self.note.adjustSize()
        self.note.move(0, self.bubble.height() - self.note.height())

    def _open_dictionary(self, _link: str) -> None:
        self.ctx.navigate.emit("annotate/ja_dict")
