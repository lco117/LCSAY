"""历史页各视图共用的操作：取数据、回放、手动标记、人物改名合并删除。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, QPoint, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import history_io
from ...history_store import HistoryStore, read_wav
from ...i18n import tr
from ...speakers import NEW_PERSON, AssignResult
from ..context import AppContext
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR, person_color, person_name
from .common import avatar_text
from .player import Clip, PlayerBar

if TYPE_CHECKING:
    from ...journal import Journal

log = logging.getLogger("ui.history")

class Hub(QObject):
    """`changed()`：人物或标记改过了，当前视图该重画。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, bar: PlayerBar, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.bar = bar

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

    def letter(self, person: dict | None, channel: str = "speaker") -> str:
        """头像里写什么：没起名的声音写编号，没认出来是问号。"""
        name = self.look(person, channel)[0]
        if channel != "mic" and person is not None and name and not person.get("name"):
            return str(person["number"])
        return avatar_text(name)

    # ---------- 回放 ----------
    def line_clip(self, line: dict, label: str) -> tuple[object, Clip]:
        number = line["id"]

        def load() -> np.ndarray | None:
            store = self.store
            return None if store is None else store.load_audio(number)

        return number, (label, load)

    def play_range(self, line: int, start: int, stop: int, label: str,
                   key: object = None) -> None:
        def load() -> np.ndarray | None:
            store = self.store
            pcm = None if store is None else store.load_audio(line)
            return None if pcm is None else pcm[start:stop]

        self.bar.play([(key or ("seg", line, start, stop), (label, load))])

    def play_file(self, relative: str, label: str, key: object) -> None:
        def load() -> np.ndarray | None:
            store = self.store
            if store is None or not relative:
                return None
            try:
                return read_wav(store.file(relative))
            except Exception as exc:            # noqa: BLE001
                log.info("读试听片段失败：%s", exc)
                return None

        self.bar.play([(key, (label, load))])

    def play_person(self, pid: int, label: str) -> None:
        store = self.store
        if store is None:
            return
        clips = [p["audio"] for p in store.prints(pid) if p["audio"]]
        if clips:
            self.play_file(clips[-1], label, ("person", pid))
        else:
            self.ctx.flash(tr("没有可以回放的录音"))

    # ---------- 手动标记 ----------
    def assign(self, line: int, person: int | None, part: int | None = None) -> None:
        """后台做（要跑声纹模型），完了发 `history_assigned`。"""
        journal = self.journal
        if journal is not None:
            self._in_background(lambda: {"mark": journal.assign(line, person, part=part)})

    def mark_done(self, done: AssignResult) -> None:
        """标完只在底部提示一句，旁边给撤销。"""
        if not done.line:
            return
        store = self.store
        person = None if store is None or done.person is None else store.person(done.person)
        text = (tr("已取消标记") if done.person is None
                else tr("已标为 {name}", name=self.look(person)[0]))
        self.ctx.offer(text, tr("撤销"), lambda: self.undo(done))

    def undo(self, done: AssignResult) -> None:
        journal = self.journal
        if journal is not None:
            self._in_background(lambda: {"undone": done, "ok": journal.undo(done)})

    def _in_background(self, job: Callable[[], dict]) -> None:
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                payload = job()
            except Exception as exc:
                log.warning("手动标记失败：%s", exc, exc_info=True)
                payload = {"error": str(exc)}
            post("history_assigned", payload)

        threading.Thread(target=work, name="history-assign", daemon=True).start()

    # ---------- 导出 / 导入 ----------
    _transferring = False
    _cancel = threading.Event()

    def export_sessions(self, sids: list[str], path: str, with_audio: bool) -> None:
        store = self.store
        if store is not None:
            labels = {"me": tr("我"), "other": tr("对方"), "person": tr("说话人"),
                      "session": tr("会话")}
            def job(progress: history_io.Progress, cancel: Callable[[], bool]) -> dict:
                try:
                    count = history_io.export_sessions(store, sids, path, with_audio,
                                                       progress, cancel, labels)
                except history_io.Cancelled:
                    return {"cancelled": True}
                return {"count": count, "name": Path(path).name}
            self._transfer("export", job)

    def import_package(self, path: str) -> None:
        store = self.store
        if store is not None:
            def job(progress: history_io.Progress, cancel: Callable[[], bool]) -> dict:
                found = history_io.import_package(store, path, progress, cancel)
                return {"imported": len(found.imported), "skipped": found.skipped,
                        "failed": len(found.failed), "bad_audio": found.bad_audio,
                        "cancelled": found.cancelled,
                        "reason": found.failed[0][1] if found.failed else ""}
            self._transfer("import", job)

    def cancel_transfer(self) -> None:
        self._cancel.set()

    def _transfer(self, what: str,
                  job: Callable[[history_io.Progress, Callable[[], bool]], dict]) -> None:
        """后台干导出 / 导入；进度和结果用 `history_transfer` 事件报给页面。同时只干一件。"""
        if self._transferring:
            self.ctx.flash(tr("正在导出或导入，请稍等"))
            return
        self._transferring = True
        cancel = threading.Event()
        self._cancel = cancel
        post = self.ctx.bridge.post
        last = [-1]

        def progress(done: int, total: int) -> None:
            percent = done * 100 // max(total, 1)
            if percent != last[0]:
                last[0] = percent
                post("history_transfer", {"what": what, "state": "progress", "percent": percent})

        def work() -> None:
            try:
                payload = {"what": what, "state": "done", **job(progress, cancel.is_set)}
            except Exception as exc:
                log.warning("会话%s失败：%s", what, exc, exc_info=True)
                payload = {"what": what, "state": "error", "error": str(exc)}
            post("history_transfer", payload)

        post("history_transfer", {"what": what, "state": "progress", "percent": 0})
        threading.Thread(target=work, name=f"history-{what}", daemon=True).start()

    def transfer_finished(self) -> None:
        self._transferring = False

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
        menu.popup(at)
        return menu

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

    def rename_session(self, sid: str) -> None:
        store, host = self.store, self.ctx.host
        session = None if store is None else store.session(sid)
        if session is None or host is None:
            return

        def build(card: QFrame, column: QVBoxLayout) -> None:
            head = QLabel(tr("给会话 #{n} 改名", n=session["number"]), card)
            head.setProperty("role", "h2")
            column.addWidget(head)
            hint = QLabel(tr("留空就用自动起的名字。"), card)
            hint.setProperty("role", "hint")
            column.addWidget(hint)
            edit = QLineEdit(session["title"], card)
            edit.setObjectName("SessionName")
            edit.setMaxLength(60)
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
                text = edit.text()
                host.close_card()
                self.apply_title(sid, text)

            ok.clicked.connect(accept)
            edit.returnPressed.connect(accept)
            QTimer.singleShot(0, edit, edit.setFocus)

        host.show_card(build, width=420, escape=host.close_card)

    def apply_title(self, sid: str, title: str) -> None:
        if self.store is not None:
            self.store.rename_session(sid, title)
            self.changed.emit()

    def set_favorite(self, sid: str, on: bool) -> None:
        if self.store is not None:
            self.store.set_pinned(sid, on)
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
