"""三张小弹窗：「讲解这句」「翻得对不对」「总结这场会话」。都在后台线程里联网，关掉就作废。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import explain
from ...i18n import current_language, tr
from ...langguess import matches
from ...outputs import set_clipboard
from ...pair_translator import PairTranslator
from ..context import AppContext
from ..speaker_names import person_name

if TYPE_CHECKING:
    from ..history.hub import Hub

log = logging.getLogger("ui.ask")

WIDTH = 520
SUMMARY_WIDTH = 620


def _label(text: str, role: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setProperty("role", role)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)     # 别人说的话、模型写的字，不当 HTML
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class Job(QWidget):
    """在后台跑一件事，回到界面线程交结果。卡片一关，它跟着销毁，结果没人收也不会出错。"""

    done = Signal(object)
    failed = Signal(str)
    step = Signal(int, int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.hide()
        self.stop = threading.Event()
        # 不能连自己的方法：到那时对象已经没了
        self.destroyed.connect(partial(_set, self.stop))

    def start(self, work: Callable[[Job], object]) -> None:
        def run() -> None:
            try:
                result = work(self)
            except explain.Stopped:
                return
            except explain.CannotAsk:
                self._tell(self.failed, tr("现在选的翻译服务只会翻译，不会讲解和总结。到「翻译服务」页换成默认引擎，或 OpenAI 兼容端点。"))  # noqa: E501
                return
            except Exception as exc:            # noqa: BLE001 - 联网的事什么错都可能有
                log.info("没问到：%s", exc)
                self._tell(self.failed, tr("没成功：{err}", err=str(exc)[:160]))
                return
            self._tell(self.done, result)

        threading.Thread(target=run, name="ask", daemon=True).start()

    def _tell(self, signal, *values: object) -> None:
        if self.stop.is_set():
            return
        try:
            signal.emit(*values)
        except RuntimeError:                    # 刚好在这时关了
            pass


def _set(event: threading.Event, _gone: object = None) -> None:
    event.set()


def _buttons(ctx: AppContext, card: QFrame, column: QVBoxLayout) -> tuple[QHBoxLayout, QPushButton]:
    host = ctx.host
    assert host is not None
    row = QHBoxLayout()
    row.addStretch(1)
    close = QPushButton(tr("关闭"), card)
    close.clicked.connect(lambda: host.close_card())
    row.addWidget(close)
    column.addSpacing(4)
    column.addLayout(row)
    return row, close


def _head(text: str, card: QFrame, column: QVBoxLayout) -> None:
    head = QLabel(text, card)
    head.setProperty("role", "h2")
    column.addWidget(head)


# ---------------------------------------------------------------- 讲解一句
def show_explain(ctx: AppContext, src: str, dst: str = "") -> Job | None:
    """`src` 是对方说的原话。"""
    host = ctx.host
    if host is None or not src.strip():
        return None
    made: list[Job] = []

    def build(card: QFrame, column: QVBoxLayout) -> None:
        _head(tr("讲解这句"), card, column)
        column.addWidget(_label(src, "h3", card))
        if dst and dst != src:
            column.addWidget(_label(dst, "hint", card))
        answer = _label(tr("正在想…"), "body", card)
        column.addWidget(answer)
        hint = _label(tr("由翻译用的大模型写的，可能有错。"), "hint", card)
        column.addWidget(hint)
        row, _close = _buttons(ctx, card, column)
        copy = QPushButton(tr("复制"), card)
        copy.setEnabled(False)
        row.insertWidget(1, copy)
        job = Job(card)
        made.append(job)

        def show(text: object) -> None:
            answer.setText(str(text))
            copy.setEnabled(True)
            copy.clicked.connect(lambda: _copied(ctx, f"{src}\n\n{text}"))
            host.refit()

        def fail(why: str) -> None:
            answer.setText(why)
            hint.hide()
            host.refit()

        job.done.connect(show)
        job.failed.connect(fail)

    host.show_card(build, width=WIDTH, escape=host.close_card)
    settings, lang = ctx.settings, current_language()

    def work(_job: Job) -> str:
        asker = explain.Asker(settings)
        try:
            return asker.explain(src, lang)
        finally:
            asker.close()

    made[0].start(work)
    return made[0]


def _copied(ctx: AppContext, text: str) -> None:
    if set_clipboard(text):
        ctx.flash(tr("已复制"))


# ---------------------------------------------------------------- 翻得对不对
def my_language(ctx: AppContext) -> str:
    """翻回来用哪种语言：我说话的语言；设成「自动」时用界面语言。"""
    lang = ctx.settings.source_lang
    return current_language() if lang == "auto" else lang


def one_translation(dst: str) -> str:
    """开着「同时发第二种语言」时译文有两行：只核对第一种。"""
    return dst.strip().split("\n")[0].strip()


def show_back(ctx: AppContext, src: str, dst: str) -> Job | None:
    """把译文翻回我的语言，三行摆在一起自己比。"""
    host = ctx.host
    dst = one_translation(dst)
    if host is None or not dst:
        return None
    made: list[Job] = []

    def again() -> None:
        host.close_card()
        ctx.edit_requested.emit(src)

    def build(card: QFrame, column: QVBoxLayout) -> None:
        _head(tr("翻得对不对"), card, column)
        for title, text in ((tr("我说的"), src), (tr("对方看到的"), dst)):
            column.addWidget(_label(title, "hint", card))
            column.addWidget(_label(text, "body", card))
        column.addWidget(_label(tr("把译文再翻回来"), "hint", card))
        answer = _label(tr("正在翻…"), "h3", card)
        column.addWidget(answer)
        column.addWidget(_label(tr("和你的意思差不多就没问题。差得远的话，换个说法、把话说完整再发一次。"), "hint", card))  # noqa: E501
        row, _close = _buttons(ctx, card, column)
        edit = QPushButton(tr("改一改再发"), card)
        edit.setProperty("kind", "primary")
        edit.clicked.connect(again)
        row.addWidget(edit)
        job = Job(card)
        made.append(job)

        def show(text: object) -> None:
            answer.setText(str(text))
            host.refit()

        job.done.connect(show)
        job.failed.connect(show)

    host.show_card(build, width=WIDTH, escape=host.close_card)
    settings, lang = ctx.settings, my_language(ctx)

    def work(_job: Job) -> str:
        translate = PairTranslator(lambda: settings)
        try:
            return translate(dst, "auto", lang)
        finally:
            translate.close()

    made[0].start(work)
    return made[0]


# ---------------------------------------------------------------- 总结一场会话
def talks_of(hub: Hub, sid: str) -> list[explain.Talk]:
    """我和对方说的话；屏幕翻译认出来的字不算聊天。"""
    store = hub.store
    if store is None:
        return []
    people = {p["id"]: person_name(p["name"], p["number"]) for p in store.people()}
    return [explain.Talk(line["ts"], "" if line["channel"] == "mic"
                         else people.get(line["person"]) or tr("对方"), str(line["src"]),
                         line["person"] in people)
            for line in store.lines(sid)
            if line["channel"] != "ocr" and str(line["src"]).strip()]


def written(parts: list[explain.Part]) -> str:
    """只有一段就不写时间。"""
    def when(ts: float) -> str:
        return time.strftime("%H:%M", time.localtime(ts))

    if len(parts) == 1:
        return parts[0].text
    return "\n\n".join(f"{when(p.start)}–{when(p.stop)}\n{p.text}" for p in parts)


class SummaryCard:
    def __init__(self, hub: Hub, sid: str) -> None:
        self.hub, self.sid = hub, sid
        self.talks = talks_of(hub, sid)
        store = hub.store
        session = store.session(sid) if store is not None else None
        self.saved = str((session or {}).get("summary") or "")
        self.job: Job | None = None

    def build(self, card: QFrame, column: QVBoxLayout) -> None:
        self.card = card
        _head(tr("总结这场会话"), card, column)
        self.note = _label("", "hint", card)
        column.addWidget(self.note)
        self.text = QPlainTextEdit(card)
        self.text.setReadOnly(True)
        self.text.setMinimumHeight(260)
        column.addWidget(self.text)
        row, _close = _buttons(self.hub.ctx, card, column)
        self.copy = QPushButton(tr("复制"), card)
        self.copy.clicked.connect(lambda: _copied(self.hub.ctx, self.text.toPlainText()))
        row.insertWidget(1, self.copy)
        self.go = QPushButton(card)
        self.go.setProperty("kind", "primary")
        self.go.clicked.connect(self.start)
        row.addWidget(self.go)
        self.show_saved()

    def show_saved(self) -> None:
        self.text.setPlainText(self.saved)
        for widget in (self.text, self.copy):
            widget.setVisible(bool(self.saved))
        self.go.setText(tr("重新总结") if self.saved else tr("开始总结"))
        self.go.setEnabled(bool(self.talks))
        self.note.setText(
            tr("由翻译用的大模型写的，可能漏掉或写错，细节以原话为准。") if self.saved else
            tr("把这场的 {n} 句话发给你选的翻译服务，写成几条要点：聊了什么、约了什么、要记住什么。只发文字，说话人的名字换成编号再发。结果存在这场会话里。",  # noqa: E501
               n=len(self.talks)))

    def start(self) -> None:
        hub, sid, talks = self.hub, self.sid, self.talks
        settings, lang, me = hub.ctx.settings, current_language(), tr("我")
        self.go.setEnabled(False)
        self.note.setText(tr("正在总结…"))
        job = self.job = Job(self.card)

        def work(one: Job) -> str:
            asker = explain.Asker(settings)
            try:
                parts = asker.summarize(talks, lang, me, stopped=one.stop.is_set,
                                        progress=lambda at, n: one._tell(one.step, at, n))
            finally:
                asker.close()
            text = written(parts)
            if parts and parts[0].start > talks[0].ts:
                text = tr("（太长了，只总结了 {when} 之后的）", when=time.strftime(
                    "%H:%M", time.localtime(parts[0].start))) + "\n\n" + text
            if text and hub.store is not None:
                hub.store.set_summary(sid, text)
            return text

        job.step.connect(lambda at, n: self.note.setText(
            tr("正在总结… {i} / {n}", i=at + 1, n=n)))
        job.done.connect(self._finished)
        job.failed.connect(self._failed)
        job.start(work)

    def _finished(self, text: object) -> None:
        self.saved = str(text)
        self.show_saved()
        self._refit()

    def _failed(self, why: str) -> None:
        self.go.setEnabled(True)
        self.note.setText(why)
        self._refit()

    def _refit(self) -> None:
        if self.hub.ctx.host is not None:
            self.hub.ctx.host.refit()


def show_summary(hub: Hub, sid: str) -> SummaryCard | None:
    host = hub.ctx.host
    if host is None or hub.store is None:
        return None
    made = SummaryCard(hub, sid)
    if not made.talks and not made.saved:
        hub.ctx.flash(tr("这场会话里还没有内容"))
        return None
    host.show_card(made.build, width=SUMMARY_WIDTH, escape=host.close_card)
    return made


# ---------------------------------------------------------------- 右键菜单
def add_line_actions(ctx: AppContext, menu: QMenu, mine: bool, src: str, dst: str) -> None:
    """首页表格、会话历史里一句话的右键菜单：我说的能核对译文，对方说的能讲解。"""
    src, dst = src.strip(), dst.strip()
    if mine and src and dst and dst != src:
        menu.addAction(tr("看看翻得对不对")).triggered.connect(
            lambda _c=False: show_back(ctx, src, dst))
    elif not mine and src and (dst != src if dst else not matches(src, current_language())):
        menu.addAction(tr("讲解这句")).triggered.connect(
            lambda _c=False: show_explain(ctx, src, dst))
