"""热词与规则页：识别阶段的偏置词表，加发送前的文字规则。"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import hotword_marks
from ...cloud_asr import takes_hotwords
from ...i18n import tr
from ...models import NEMOTRON_NAMES
from ...settings import (
    CLOUD_ASR,
    HOTWORD_EXAMPLE,
    HOTWORD_MAX,
    HOTWORD_MAX_CHARS,
    HOTWORD_WARN,
    parse_hotwords,
    split_hotwords,
)
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..widgets.hotword_chips import ChipBox
from ..widgets.rules_card import RulesCard
from . import Page, PageSpec

log = logging.getLogger("ui.hotwords")


class HotwordsPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        # 关闭状态这一页只有开关本身（和屏幕翻译页一个规矩）
        head = Card(parent=self)
        head_form = FormBuilder(ctx, head.grid, head)
        self.enable_switch = head_form.check("hotword_enabled", "启用热词表",
                                             on_change=lambda _v: self._apply_visibility())
        # 选了 SenseVoice / Edge：没有塞词表的入口，开关置灰并说明（不假装生效）
        self.backend_note = head_form.hint("")
        self.backend_note.setWordWrap(True)
        self.body.addWidget(head)

        card = Card(parent=self)
        self.detail_card = card
        form = FormBuilder(ctx, card.grid, card)
        self.form = form
        self._prompt_hint = form.hint("只决定识别成哪个写法，不改变翻译。",
                  more='热词只作用于识别阶段：它决定 ASR 把你的口语听成哪个写法（小玲 → 小绫、同古何人 → 桐谷和人），不改变翻译层怎么译。')  # noqa: E501
        self.input = QLineEdit(card)
        self.input.setPlaceholderText(tr("输入一个词，回车添加"))
        self.input.returnPressed.connect(self._add_from_input)
        self.input.installEventFilter(self)
        add = QPushButton(tr("添加"), card)
        add.setProperty("kind", "primary")
        add.clicked.connect(self._add_from_input)
        row = QWidget(card)
        row.setLayout(hbox(self.input, add))
        form.add_full(row)
        self.chips = ChipBox(card)
        self.chips.removed.connect(self.remove)
        form.add_full(self.chips)
        self.count_label = QLabel("", card)
        form.add_full(self.count_label)
        self.state_label = QLabel("", card)
        self.state_label.setProperty("role", "hint")
        self.state_label.setWordWrap(True)
        form.add_full(self.state_label)
        example = QPushButton(tr("填入示例"), card)
        example.clicked.connect(lambda: self.add(HOTWORD_EXAMPLE))
        self.clear_btn = QPushButton(tr("清空"), card)
        self.clear_btn.setProperty("kind", "ghost")
        self.clear_btn.clicked.connect(self._clear)
        # 改动立即生效，清空找不回来：要连点两下
        self._disarm = QTimer(self)
        self._disarm.setSingleShot(True)
        self._disarm.setInterval(3000)
        self._disarm.timeout.connect(lambda: self.clear_btn.setText(tr("清空")))
        holder = QWidget(card)
        holder.setLayout(hbox(example, self.clear_btn, -1))
        form.add_full(holder)
        self._prefill_hint = form.hint("只放名词，建议 60 条以内。",
                  more='一次可以粘进多个，用逗号或顿号分开；排在前面的更优先。建议 40~60 条以内。实测 cpu 后端每多 1 条约 +45 ms 预填充：10 条 1.56 s、40 条 2.89 s、120 条 8.8 s（裸跑 1.43 s，4.3 s 音频）；vulkan 后端几乎不涨。超过 {max} 条只取前 {max} 条，单条超过 40 字会被丢掉。',  # noqa: E501
                  max=HOTWORD_MAX)
        self.body.addWidget(card)
        self.rules_card = RulesCard(ctx, self)
        self.body.addWidget(self.rules_card)
        self._build_marks_card()
        self.body.addStretch(1)

        self._show_chips()
        self._apply_visibility()

    # ---------- 热词标记反馈 ----------
    def _build_marks_card(self) -> None:
        card = Card(parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.hint("在会话历史里右键含热词的句子，可以标记「确认是口述热词」或「热词不是我说的」。")
        self.marks_label = QLabel("", card)
        self.marks_label.setProperty("role", "hint")
        form.add_full(self.marks_label)
        self.export_btn = QPushButton(tr("导出热词标记…"), card)
        self.export_btn.clicked.connect(self._export_marks)
        holder = QWidget(card)
        holder.setLayout(hbox(self.export_btn, -1))
        form.add_full(holder)
        self.body.addWidget(card)

    def _store(self):
        engine = self.ctx.engine
        journal = getattr(engine, "journal", None)
        try:
            return None if journal is None else journal.store
        except Exception as exc:                # noqa: BLE001
            log.info("打开会话历史失败：%s", exc)
            return None

    def _refresh_marks(self) -> None:
        store = self._store()
        spoken, echo = hotword_marks.count_marks(store) if store is not None else (0, 0)
        self.marks_label.setText(
            tr("已标记：确认是口述 {a} 句，不是我说的 {b} 句", a=spoken, b=echo))
        self.export_btn.setEnabled(spoken + echo > 0)

    def _export_marks(self) -> None:
        store = self._store()
        if store is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("导出热词标记"))
        column = QVBoxLayout(dialog)
        column.addWidget(QLabel(tr("导出内容：标记过的句子的原文、译文、时长和热词。"), dialog))
        audio = QCheckBox(tr("同时导出这些句子的录音（含你的声音，可取消勾选）"), dialog)
        audio.setChecked(True)
        column.addWidget(audio)
        hint = QLabel(tr("说话人、声纹和批注不会导出。"), dialog)
        hint.setProperty("role", "dim")
        column.addWidget(hint)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("取消"), dialog)
        ok = QPushButton(tr("导出…"), dialog)
        ok.setDefault(True)
        cancel.clicked.connect(dialog.reject)
        ok.clicked.connect(dialog.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        column.addLayout(row)
        if not dialog.exec():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出热词标记"), f"lcsay-hotword-marks-{time.strftime('%Y%m%d-%H%M%S')}.zip",
            f"{tr('热词标记包')} (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            count = hotword_marks.export_marks(store, path, audio.isChecked())
        except OSError as exc:
            self.ctx.flash(tr("导出失败：{err}", err=str(exc)[:80]))
            return
        self.ctx.flash(tr("已导出 {n} 句热词标记", n=count))

    def _apply_visibility(self) -> None:
        backend = self.ctx.settings.asr_backend
        cloud = backend in CLOUD_ASR and not takes_hotwords(self.ctx.settings)
        nemotron = backend in ("cpu", "vulkan") and self.ctx.settings.asr_model in NEMOTRON_NAMES
        unsupported = backend in ("sensevoice", "edge") or cloud
        self.enable_switch.setEnabled(not unsupported)
        self.backend_note.setVisible(unsupported or nemotron)
        self._prompt_hint.setVisible(not nemotron)
        self._prefill_hint.setVisible(not nemotron)
        if self.ctx.settings.english_only_asr:
            self.backend_note.setText(tr("Nemotron 3 仅识别英语。热词在识别后纠正英文写法，例如把 V R Chat 改成 VRChat。"))  # noqa: E501
        elif nemotron:
            self.backend_note.setText(tr("Nemotron 在识别后纠正文字，再送入字幕、听写和翻译。每行填一个标准写法，例如 VRChat 或小绫。"))  # noqa: E501
        elif backend == "edge":
            self.backend_note.setText(tr("当前识别后端是 Edge 在线识别，它不支持热词：这张表现在不会生效（内容保留）。到「语音识别」页换回 Qwen3-ASR 就恢复。"))  # noqa: E501
        elif cloud:
            self.backend_note.setText(tr("当前的云端识别不支持热词：这张表现在不会生效（内容保留）。换成阿里 Fun-ASR 里的 Qwen-Audio 模型，或本机的 Qwen3-ASR，就恢复。"))  # noqa: E501
        elif unsupported:
            self.backend_note.setText(tr("当前识别后端是 SenseVoice，它不支持热词：这张表现在不会生效（内容保留）。到「语音识别」页换回 Qwen3-ASR 就恢复。"))  # noqa: E501
        self.detail_card.setVisible(bool(self.ctx.settings.hotword_enabled))
        self.refresh_status()

    # ---------- 增删 ----------
    def add(self, text: str) -> bool:
        """加一个或几个（逗号、顿号、换行分开）。原有内容照旧，重复的不再加。"""
        new = split_hotwords(text)
        if any(len(term) > HOTWORD_MAX_CHARS for term in new):
            self.ctx.flash(tr("单条最多 40 个字，热词只放名词"))
            return False
        pieces = split_hotwords(self.ctx.settings.hotwords)
        seen = {piece.casefold() for piece in pieces}
        for term in new:
            if term.casefold() not in seen:
                seen.add(term.casefold())
                pieces.append(term)
        self._write(pieces)
        return bool(new)

    def remove(self, term: str) -> None:
        key = term.casefold()
        self._write([piece for piece in split_hotwords(self.ctx.settings.hotwords)
                     if piece.casefold() != key])

    def _add_from_input(self) -> None:
        if self.add(self.input.text()):
            self.input.clear()
        self.input.setFocus()

    def _clear(self) -> None:
        if not self._disarm.isActive():
            self.clear_btn.setText(tr("再点一次清空"))
            self._disarm.start()
            return
        self._disarm.stop()
        self.clear_btn.setText(tr("清空"))
        self._write([])

    def eventFilter(self, watched, event) -> bool:
        # 单行框粘贴多行会把词粘成一个，换行先换成逗号
        if (watched is self.input and event.type() == QEvent.Type.KeyPress
                and event.matches(QKeySequence.StandardKey.Paste)):
            self.input.insert("，".join(QApplication.clipboard().text().splitlines()))
            return True
        return super().eventFilter(watched, event)

    def _write(self, pieces: list[str]) -> None:
        """存盘并推给已加载的会话：不用重载模型，下一轮解码就用新表。"""
        self.ctx.settings.hotwords = "\n".join(pieces)
        self.ctx.save_now()
        engine = self.ctx.engine
        if engine is not None:
            try:
                engine.apply_hotwords()
            except Exception as exc:            # noqa: BLE001
                log.info("推送热词表失败：%s", exc)
        self._show_chips()
        self.refresh_status()

    def _show_chips(self) -> None:
        unique: dict[str, str] = {}
        for piece in split_hotwords(self.ctx.settings.hotwords):
            unique.setdefault(piece.casefold(), piece)
        if list(unique.values()) != self.chips.terms():
            self.chips.set_terms(list(unique.values()))

    def refresh_status(self) -> None:
        count = len(self.chips.terms())
        s = self.ctx.settings
        nemotron = s.asr_backend in ("cpu", "vulkan") and s.asr_model in NEMOTRON_NAMES
        if count > HOTWORD_WARN and not nemotron:
            text = tr("已输入 {n} 条 · 偏多：建议 40~60 条以内（cpu 后端每多一条约 +45 ms 预填充）", n=count)  # noqa: E501
            self.count_label.setProperty("role", "danger")
        else:
            text = tr("已输入 {n} 条 · 建议 40~60 条以内", n=count)
            self.count_label.setProperty("role", "hint")
        extra = tr("实际生效 {n} 条", n=min(count, HOTWORD_MAX)) if count > HOTWORD_MAX else ""
        self.count_label.setText(" · ".join(x for x in (text, extra) if x))
        style = self.count_label.style()
        style.unpolish(self.count_label)
        style.polish(self.count_label)

        engine = self.ctx.engine
        asr = engine.asr if engine is not None else None
        if nemotron and s.hotword_enabled:
            state = tr("本地文本纠正已开启，词表共 {n} 条，修改从下一句生效。", n=len(parse_hotwords(s.hotwords)))  # noqa: E501
        elif self.ctx.settings.asr_backend == "sensevoice":
            state = tr("SenseVoice 不支持热词，这张表现在不生效。")
        elif self.ctx.settings.asr_backend == "edge":
            state = tr("Edge 在线识别不支持热词，这张表现在不生效。")
        elif (self.ctx.settings.asr_backend in CLOUD_ASR
              and not takes_hotwords(self.ctx.settings)):
            state = tr("当前的云端识别不支持热词，这张表现在不生效。")
        elif not self.ctx.settings.hotword_enabled:
            state = tr("已关闭：整张表不生效（内容保留，勾上就恢复）。")
        elif asr is None:
            state = tr("模型未加载：下次加载时带上这张表。")
        elif getattr(asr, "supports_vocabulary", False):
            state = tr("已生效：当前会话在用 {n} 条热词，改完直接热更新，不用重载模型。",
                       n=len(asr.hotwords))
        else:
            state = tr("当前模型没有 vocabulary 能力，热词表不会生效（换支持该能力的模型才会变）。")
        self.state_label.setText(state)

    def on_shown(self) -> None:
        self._refresh_marks()
        self._show_chips()
        self._apply_visibility()
