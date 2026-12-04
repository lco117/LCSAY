"""历史页各视图共用的操作：取数据、回放、手动标记、人物改名合并删除。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, QPoint, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...history_store import HistoryStore, read_wav
from ...i18n import tr
from ...speakers import NEW_PERSON
from ..context import AppContext
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR, person_color, person_name
from .common import icon_button

if TYPE_CHECKING:
    from ...journal import Journal
    from ...playback import Player

log = logging.getLogger("ui.history")

#: (显示的名字, 取音频)
Clip = tuple[str, Callable[[], "np.ndarray | None"]]

PLAY_POLL_MS = 100

#: 手动标记没能充实声纹时告诉用户为什么
ENRICH_REASONS = {
    "multi": "已标记；这段里不止一个人，没有加进声纹",
    "short": "已标记；这段人声不足 1.5 秒，没有加进声纹",
    "noaudio": "已标记；这句没有保存录音，没法加进声纹",
    "nomodel": "已标记；说话人识别模型没下载，没法加进声纹",
}


class PlayerBar(QFrame):
    """底部播放条：放一段或连续放一串；没在放就整条收起。"""

    playing_changed = Signal(object)        # 正在放的那一项的键（None = 停了）

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setProperty("role", "player")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(10)
        stop = icon_button("stop", tr("停止"), self)
        stop.clicked.connect(self.stop)
        row.addWidget(stop)
        self.who = QLabel("", self)
        row.addWidget(self.who)
        self.progress = QProgressBar(self)
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(6)
        row.addWidget(self.progress, 1)
        self.time = QLabel("", self)
        self.time.setProperty("role", "dim")
        row.addWidget(self.time)
        self._queue: list[tuple[object, Clip]] = []
        self.timer = QTimer(self)
        self.timer.setInterval(PLAY_POLL_MS)
        self.timer.timeout.connect(self._tick)
        self.hide()

    @property
    def player(self) -> Player | None:
        return getattr(self.ctx.engine, "player", None)

    def play(self, clips: Sequence[tuple[object, Clip]]) -> None:
        """打断正在放的，改放这一串。取不到音频的跳过。"""
        self._queue = list(clips)
        if not self._next():
            self.stop()
            self.ctx.flash(tr("没有可以回放的录音"))

    def _next(self) -> bool:
        player = self.player
        while self._queue and player is not None:
            key, (label, load) = self._queue.pop(0)
            pcm = load()
            if pcm is None or not len(pcm):
                continue
            if not player.play(pcm):
                self.ctx.flash(tr("打开播放设备失败"))
                return False
            self.who.setText(label)
            self.show()
            self.timer.start()
            self.playing_changed.emit(key)
            return True
        return False

    def _tick(self) -> None:
        player = self.player
        if player is None:
            self.stop()
            return
        total = max(0.001, player.duration)
        self.progress.setValue(round(min(1.0, player.position / total) * 1000))
        self.time.setText(f"{player.position:.1f} / {player.duration:.1f} s")
        if not player.playing and not self._next():
            self.stop()

    def stop(self) -> None:
        self._queue = []
        self.timer.stop()
        player = self.player
        if player is not None:
            player.stop()
        self.hide()
        self.playing_changed.emit(None)


class Hub(QObject):
    """`changed()`：人物或标记改过了，当前视图该重画。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, bar: PlayerBar, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.bar = bar
        #: 手动标记时「同时用来充实声纹」的勾选，一次启动内记住
        self.enrich = True

    # ---------- 数据 ----------
    @property
    def journal(self) -> Journal | None:
        return getattr(self.ctx.engine, "journal", None)

    @property
    def store(self) -> HistoryStore | None:
        journal = self.journal
        if journal is None:
            return None
        try:
            return journal.store
        except Exception as exc:                # noqa: BLE001 - 库坏了页面也得能开
            log.warning("打开会话历史失败：%s", exc)
            return None

    def shown_people(self, session: str = "") -> list[dict]:
        """可以指认的人：声纹库里的，加上这一场出现过的。"""
        store = self.store
        if store is None:
            return []
        here = {p["id"] for p in store.session_people(session)} if session else set()
        return [p for p in store.people()
                if p["number"] and (p["library"] or p["id"] in here or p["session"] == session)]

    def look(self, person: dict | None, channel: str = "speaker") -> tuple[str, str]:
        """(称呼, 颜色)。"""
        if channel == "mic":
            return tr("我"), ME_COLOR
        if person is None or not person.get("number"):
            return "", UNKNOWN_COLOR
        return (person_name(person.get("name", ""), person["number"]),
                person_color(person["number"]))

    # ---------- 回放 ----------
    def line_clip(self, line: dict, label: str) -> tuple[object, Clip]:
        number = line["id"]

        def load() -> np.ndarray | None:
            store = self.store
            return None if store is None else store.load_audio(number)

        return number, (label, load)

    def play_range(self, line: int, start: int, stop: int, label: str) -> None:
        def load() -> np.ndarray | None:
            store = self.store
            pcm = None if store is None else store.load_audio(line)
            return None if pcm is None else pcm[start:stop]

        self.bar.play([(line, (label, load))])

    def play_file(self, relative: str, label: str) -> None:
        def load() -> np.ndarray | None:
            store = self.store
            if store is None or not relative:
                return None
            try:
                return read_wav(store.file(relative))
            except Exception as exc:            # noqa: BLE001
                log.info("读试听片段失败：%s", exc)
                return None

        self.bar.play([(None, (label, load))])

    def play_person(self, pid: int, label: str) -> None:
        store = self.store
        if store is None:
            return
        clips = [p["audio"] for p in store.prints(pid) if p["audio"]]
        if clips:
            self.play_file(clips[-1], label)
        else:
            self.ctx.flash(tr("没有可以回放的录音"))

    # ---------- 手动标记 ----------
    def assign(self, line: int, person: int | None, part: int | None = None,
               span: tuple[int, int] | None = None) -> None:
        """后台做（要跑声纹模型，可能还要重识别），完了发 `history_assigned`。"""
        journal = self.journal
        if journal is None:
            return
        enrich = self.enrich
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                result = journal.assign(line, person, part=part, span=span, enrich=enrich)
            except Exception as exc:
                log.warning("手动标记失败：%s", exc, exc_info=True)
                post("history_assigned", {"error": str(exc)})
                return
            post("history_assigned", {
                "why": result.why if enrich and person is not None else "",
                "enriched": result.enriched, "backfilled": result.backfilled})

        threading.Thread(target=work, name="history-assign", daemon=True).start()

    def person_menu(self, parent: QWidget, session: str, current: int | None,
                    choose: Callable[[int | None], None], at: QPoint) -> QMenu:
        """「指给…」菜单。"""
        menu = QMenu(parent)
        for person in self.shown_people(session):
            action = menu.addAction(self.look(person)[0])
            action.setCheckable(True)
            action.setChecked(person["id"] == current)
            action.triggered.connect(lambda _c=False, p=person["id"]: choose(p))
        menu.addAction(tr("新建一个人")).triggered.connect(lambda: choose(NEW_PERSON))
        if current is not None:
            menu.addAction(tr("取消标记")).triggered.connect(lambda: choose(None))
        menu.addSeparator()
        toggle = QAction(tr("同时用来充实声纹"), menu)
        toggle.setCheckable(True)
        toggle.setChecked(self.enrich)
        toggle.toggled.connect(self._set_enrich)
        menu.addAction(toggle)
        menu.popup(at)
        return menu

    def _set_enrich(self, on: bool) -> None:
        self.enrich = bool(on)

    # ---------- 人物 ----------
    def rename(self, pid: int) -> None:
        store, host = self.store, self.ctx.host
        person = None if store is None else store.person(pid)
        if store is None or person is None or host is None:
            return

        def build(card: QFrame, column: QVBoxLayout) -> None:
            head = QLabel(tr("给这个声音起名"), card)
            head.setProperty("role", "h2")
            column.addWidget(head)
            hint = QLabel(tr("起了名字的人会进声纹库，以后的会话里也能认出来。"), card)
            hint.setProperty("role", "hint")
            hint.setWordWrap(True)
            column.addWidget(hint)
            edit = QLineEdit(person["name"], card)
            edit.setMaxLength(40)
            column.addWidget(edit)
            row = QHBoxLayout()
            row.addStretch(1)
            cancel = QPushButton(tr("取消"), card)
            cancel.clicked.connect(host.close_card)
            row.addWidget(cancel)
            ok = QPushButton(tr("确定"), card)
            ok.setProperty("kind", "primary")
            row.addWidget(ok)
            column.addLayout(row)

            def accept() -> None:
                text = edit.text().strip()
                host.close_card()
                self.apply_name(pid, text)

            ok.clicked.connect(accept)
            edit.returnPressed.connect(accept)
            QTimer.singleShot(0, edit, edit.setFocus)

        host.show_card(build, width=420, escape=host.close_card)

    def apply_name(self, pid: int, name: str) -> None:
        """改名；和别人重名就是同一个人，并到一起。"""
        store = self.store
        if store is None:
            return
        twin = next((p for p in store.people()
                     if name and p["name"] == name and p["id"] != pid), None)
        if twin is not None:
            store.merge_people(pid, twin["id"])
            self.ctx.flash(tr("已合并到「{name}」", name=name))
        else:
            store.rename_person(pid, name)
        self.changed.emit()

    def more_menu(self, parent: QWidget, pid: int, session: str, at: QPoint) -> QMenu | None:
        store = self.store
        person = None if store is None else store.person(pid)
        if store is None or person is None:
            return None
        menu = QMenu(parent)
        others = [p for p in self.shown_people(session) if p["id"] != pid]
        if others:
            merge = menu.addMenu(tr("合并到…"))
            for other in others:
                merge.addAction(self.look(other)[0]).triggered.connect(
                    lambda _c=False, t=other["id"]: self.merge(pid, t))
        label = tr("移出声纹库") if person["library"] else tr("加入声纹库")
        menu.addAction(label).triggered.connect(
            lambda: self.set_library(pid, not person["library"]))
        menu.addAction(tr("删除这个人")).triggered.connect(lambda: self.delete_person(pid))
        menu.popup(at)
        return menu

    def merge(self, source: int, target: int) -> None:
        if self.store is not None:
            self.store.merge_people(source, target)
            self.changed.emit()

    def set_library(self, pid: int, on: bool) -> None:
        if self.store is not None:
            self.store.set_library(pid, on)
            self.changed.emit()

    def delete_person(self, pid: int) -> None:
        def done(value: object) -> None:
            if value and self.store is not None:
                self.store.delete_person(pid)
                self.changed.emit()

        self.confirm("删除这个人", "他的声纹和试听片段会删掉，标过他的句子变回未标记。", "删除", done)  # noqa: E501

    def delete_print(self, print_id: int) -> None:
        if self.store is not None:
            self.store.delete_print(print_id)
            self.changed.emit()

    def delete_session(self, sid: str, after: Callable[[], None] | None = None) -> None:
        def done(value: object) -> None:
            if value and self.store is not None:
                self.bar.stop()
                self.store.delete_session(sid)
                if after is not None:
                    after()
                self.changed.emit()

        self.confirm("删除这场会话", "文字和录音一起删掉，不能恢复。", "删除", done)

    def confirm(self, title: str, message: str, ok: str,
                done: Callable[[object], None]) -> None:
        host = self.ctx.host
        if host is None:
            return
        host.choice(title, message, [("取消", False, "ghost"), (ok, True, "danger")],
                    on_done=done)
