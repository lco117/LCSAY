"""历史页各视图共用的操作：取数据、回放、手动标记、人物改名合并删除。"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, QPoint, QStandardPaths, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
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
from ...export import rows_to_srt, transcript
from ...history_store import HistoryStore, read_wav
from ...i18n import tr
from ...speakers import NEW_PERSON, AssignResult
from ...squeeze import SqueezeTask, is_busy
from ...vrchat_photos import Photo, PhotoBook, SteamBook, photo_dir, steam_dirs
from ..context import AppContext
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR, person_color, person_name
from ..widgets.controls import Combo
from ..widgets.search_popup import SearchPopup
from .common import avatar_text, segment_label
from .player import Clip, PlayerBar

if TYPE_CHECKING:
    from ...journal import Journal

log = logging.getLogger("ui.history")

PHOTO_LAG_S = 3.0        # 刚拍的先等 VRChat 把文件写完
AFTER_S = 60.0           # 一场结束后这么久内拍的也算这一场


class Hub(QObject):
    """`changed()`：人物或标记改过了，当前视图该重画。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, bar: PlayerBar, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.bar = bar
        self.book = PhotoBook(photo_dir(Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.PicturesLocation))))
        self.steam_book = SteamBook(steam_dirs())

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

    def photos_of(self, session: dict) -> list[Photo]:
        """这一场期间拍的 VRChat 照片，按时间排好；设置里关了就没有。

        从打开软件算到退出。没记下这两个时刻的（旧会话、软件没正常退出）按第一句到最后一句算。"""
        if not self.ctx.settings.history_photos:
            return []
        stop = time.time() - PHOTO_LAG_S
        if session["id"] != getattr(self.journal, "session", ""):       # 不是正在记的这场
            stop = min(stop, max(session["closed"], session["ended"] + AFTER_S))
        start = session["opened"] or session["started"]
        found = self.book.between(start, stop)
        if self.ctx.settings.history_photos_steam:
            found = sorted(found + self.steam_book.between(start, stop), key=lambda p: p.ts)
        return found

    def deleted(self) -> None:
        """用户删掉了会话、人或声纹样本：每日备份里也清掉，再让界面重画。"""
        if self.journal is not None:
            self.journal.forget_backup()
        self.changed.emit()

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
    def assign(self, line: int, person: int | None, part: int | None = None,
               name: str = "") -> None:
        """后台做（要跑声纹模型），完了发 `history_assigned`。"""
        journal = self.journal
        if journal is not None:
            self._in_background(
                lambda: {"mark": journal.assign(line, person, part=part, name=name)})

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

    # ---------- 存成文字 ----------
    def transcript_text(self, sid: str) -> str:
        """整场会话的文本：我 / 对方起过的名字 / 声音 N。"""
        store = self.store
        if store is None:
            return ""
        people = {p["id"]: person_name(p["name"], p["number"]) for p in store.people()}
        own = {"mic": tr("我"), "ocr": tr("屏幕")}

        def speaker(line: dict) -> str:
            return own.get(line["channel"]) or people.get(line["person"]) or tr("对方")

        return transcript(store.lines(sid), speaker)

    def copy_transcript(self, sid: str) -> bool:
        text = self.transcript_text(sid)
        if not text:
            self.ctx.flash(tr("这场会话里还没有内容"))
            return False
        QApplication.clipboard().setText(text)
        self.ctx.flash(tr("整场会话的文字已复制"))
        return True

    def write_transcript(self, sid: str, path: str) -> bool:
        """按后缀存：.srt 是字幕，别的是文本。"""
        store = self.store
        subtitles = path.lower().endswith(".srt")
        if store is None:
            return False
        text = rows_to_srt(store.lines(sid)) if subtitles else self.transcript_text(sid)
        if not text:
            self.ctx.flash(tr("这场会话里还没有内容"))
            return False
        try:
            # 记事本认得带 BOM 的 UTF-8；字幕软件要不带的
            Path(path).write_text(text, encoding="utf-8" if subtitles else "utf-8-sig")
        except OSError as exc:
            self.ctx.flash(tr("保存失败：{err}", err=str(exc)[:80]))
            return False
        self.ctx.flash(tr("已保存：{path}", path=path))
        return True

    def save_transcript(self, sid: str, parent: QWidget) -> None:
        store = self.store
        row = None if store is None else store.session(sid)
        if row is None:
            return
        name = time.strftime("LCSAY-%Y%m%d-%H%M", time.localtime(row["started"]))
        path, _picked = QFileDialog.getSaveFileName(
            parent, tr("存成文本或字幕"), f"{name}.txt",
            f"{tr('文本')} (*.txt);;SubRip (*.srt)")
        if path:
            self.write_transcript(sid, path)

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
            self.transfer("export", job)

    def import_package(self, path: str) -> None:
        store = self.store
        if store is not None:
            def job(progress: history_io.Progress, cancel: Callable[[], bool]) -> dict:
                found = history_io.import_package(store, path, progress, cancel)
                return {"imported": len(found.imported), "skipped": found.skipped,
                        "failed": len(found.failed), "bad_audio": found.bad_audio,
                        "cancelled": found.cancelled,
                        "reason": found.failed[0][1] if found.failed else ""}
            self.transfer("import", job)

    def squeeze(self, fmt: str) -> SqueezeTask | None:
        """在后台把旧录音压成 `fmt`；正在导出导入时它自己等着。"""
        store = self.store
        running = self.ctx.squeezing
        if store is None or (running is not None and not running.finished):
            return None
        task = self.ctx.squeezing = SqueezeTask(store, fmt, busy=lambda: is_busy(self.ctx.engine),
                                                hold=lambda: self._transferring)
        task.start()
        return task

    def cancel_transfer(self) -> None:
        self._cancel.set()

    def transfer(self, what: str,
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

    # ---------- 重新识别一整场 ----------
    def ask_reidentify(self, sid: str) -> None:
        host = self.ctx.host
        if host is None:
            return
        if not self.ctx.settings.saves_voices:
            self.ctx.flash(tr("先到「扬声器通道」页开启说话人识别"))
            return

        def build(card: QFrame, column: QVBoxLayout) -> None:
            head = QLabel(tr("重新识别这场会话"), card)
            head.setProperty("role", "h2")
            column.addWidget(head)
            text = QLabel(tr("清掉这一场里自动做的标记，只按起过名字、手动标过、声纹库里的人重新认。手动标过的不动，做完可以撤销。"), card)  # noqa: E501
            text.setWordWrap(True)
            column.addWidget(text)
            only = QCheckBox(tr("不标记新人（拿不准的一律不标）"), card)
            only.setObjectName("OnlyKnown")
            only.setChecked(True)
            column.addWidget(only)
            row = QHBoxLayout()
            row.addStretch(1)
            cancel = QPushButton(tr("取消"), card)
            cancel.clicked.connect(host.close_card)
            row.addWidget(cancel)
            ok = QPushButton(tr("开始"), card)
            ok.setObjectName("StartReidentify")
            ok.setProperty("kind", "primary")
            row.addWidget(ok)
            column.addLayout(row)

            def accept() -> None:
                allow_new = not only.isChecked()
                host.close_card()
                self.reidentify(sid, allow_new)

            ok.clicked.connect(accept)

        host.show_card(build, width=460, escape=host.close_card)

    def reidentify(self, sid: str, allow_new: bool) -> None:
        """后台逐句重认；进度和结果用 `history_reidentify` 事件报给页面。和导出导入同时只干一件。"""
        journal = self.journal
        if journal is None:
            return
        if self._transferring:
            self.ctx.flash(tr("正在忙别的，请稍等"))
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
                post("history_reidentify", {"state": "progress", "percent": percent})

        def work() -> None:
            try:
                result = journal.reidentify(sid, allow_new, progress, cancel.is_set)
                payload: dict = ({"state": "need_model"} if result is None else
                                 {"state": "done", "report": result[0], "snapshot": result[1]})
            except Exception as exc:
                log.warning("重新识别失败：%s", exc, exc_info=True)
                payload = {"state": "error", "error": str(exc)}
            post("history_reidentify", payload)

        post("history_reidentify", {"state": "progress", "percent": 0})
        threading.Thread(target=work, name="history-reidentify", daemon=True).start()

    def reidentify_finished(self, data: dict) -> None:
        self._transferring = False
        if data["state"] == "need_model":
            self.ctx.flash(tr("说话人识别模型还没下好，下完再试一次"))
            return
        if data["state"] == "error":
            self.ctx.flash(tr("重新识别失败：{err}", err=str(data.get("error", ""))[:80]))
            return
        report, snapshot = data["report"], data["snapshot"]
        if report.no_reference:
            self.ctx.flash(tr("还没有认定过的人：先给几个声音起名或手动标记"))
        elif report.cancelled:
            self.ctx.flash(tr("已取消，标记保持原样"))
        else:
            text = tr("重新识别完成：认出 {n} 句，没标 {skipped} 句", n=report.marked,
                      skipped=report.unmarked)
            self.ctx.offer(text, tr("撤销"), lambda: self.undo_reidentify(snapshot))

    def undo_reidentify(self, snapshot: object) -> None:
        journal = self.journal
        if journal is not None:
            journal.undo_reidentify(snapshot)          # type: ignore[arg-type]
            self.changed.emit()
            self.ctx.flash(tr("已撤销"))

    def person_menu(self, parent: QWidget, session: str, current: int | None,
                    choose: Callable[..., None], at: QPoint, ts: float | None = None) -> QMenu:
        """「指给…」菜单。"""
        menu = QMenu(parent)
        for person in self.shown_people(session):
            action = menu.addAction(self.look(person)[0])
            action.setCheckable(True)
            action.setChecked(person["id"] == current)
            action.triggered.connect(lambda _c=False, p=person["id"]: choose(p))
        menu.addAction(tr("新建一个人")).triggered.connect(lambda: choose(NEW_PERSON))
        self._room_entries(menu, session, choose, ts)
        if current is not None:
            menu.addAction(tr("取消标记")).triggered.connect(lambda: choose(None))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(at)
        return menu

    def _room_entries(self, menu: QMenu, session: str, choose: Callable[..., None],
                      ts: float | None = None) -> None:
        """VRChat 房间名单：优先用存下的进出记录，回放这句话说出来那一刻房间里有谁
        （人下线了也还在）；没有记录时，正在录的这一场用现在房间里的人。"""
        journal, store = self.journal, self.store
        then = None
        if ts is not None and store is not None and session:
            then = store.present_at(session, ts)
        if then is None and (journal is None or not session or session != journal.session):
            return
        if then is None and not self.ctx.settings.vrchat_roster_enabled:
            menu.addAction(tr("从 VRChat 房间名单里选…")).triggered.connect(self.ask_roster)
            return
        listed = {self.look(p)[0] for p in self.shown_people(session)}
        source = then if then is not None else (
            list(journal.roster.room().players) if journal is not None else [])
        names = [n for n in source if n not in listed]
        if not names:
            menu.addAction(tr("房间名单里没有别人")).setEnabled(False)
            return
        pick = menu.addAction(tr("房间里的人（{n}）…", n=len(names)))
        pick.setObjectName("RoomPick")
        at, parent = QCursor.pos(), menu.parentWidget()     # 先取好：菜单一关就删了
        # 菜单关掉之后再弹：两个弹层叠着，焦点会抢乱
        pick.triggered.connect(lambda: QTimer.singleShot(
            0, self, lambda: self.pick_from_room(parent, names, choose, at)))

    def pick_from_room(self, parent: QWidget | None, names: list[str], choose: Callable[..., None],
                       at: QPoint) -> SearchPopup:
        """房间几十个人：打几个字就能找到。"""
        popup = SearchPopup([(n, "") for n in names], parent)
        popup.picked.connect(lambda i: self._choose_name(names[i], choose))
        popup.open_at(at, at.y(), 260)
        return popup

    def _choose_name(self, name: str, choose: Callable[..., None]) -> None:
        """名单里点的人：已经有同名的就是他，没有就新建一个叫这个名字的。"""
        store = self.store
        if store is None:
            return
        known = next((p["id"] for p in store.people() if p["name"] == name), None)
        if known is None:
            choose(NEW_PERSON, name)
        else:
            choose(known, name)

    def ask_roster(self) -> None:
        def done(value: object) -> None:
            journal = self.journal
            if not value or journal is None:
                return
            self.ctx.settings.vrchat_roster_enabled = True
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("vrchat_roster_enabled")
            journal.roster.sync()
            self.ctx.flash(tr("已开启房间名单，稍等一两秒再点开「这是谁？」"))

        host = self.ctx.host
        if host is not None:
            host.choice("读取 VRChat 房间名单", "只读本机的 VRChat 日志，拿到当前世界和房间里的名字。不联网、不登录，名单不保存；你点选某个名字后，才会按这个名字记下声纹。随时可以在「会话历史 → 记录设置」里关掉。",  # noqa: E501
                        [("取消", False, "ghost"), ("开启", True, "primary")], on_done=done)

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
            names = self.room_names()
            if names:                           # 不用手打：直接选房间里的玩家
                pick = Combo(card)
                pick.setObjectName("RenameRoomPick")
                pick.addItem(tr("从房间名单里选…"), "")
                for name in names:
                    pick.addItem(name, name)
                pick.activated.connect(
                    lambda _i: edit.setText(str(pick.currentData() or edit.text())))
                column.addWidget(pick)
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

    def room_names(self) -> list[str]:
        """当前房间里的玩家名（要开着房间名单；没有就空）。"""
        journal = self.journal
        if journal is None or not self.ctx.settings.vrchat_roster_enabled:
            return []
        try:
            return list(journal.roster.room().players)
        except Exception:  # noqa: BLE001
            return []

    def apply_name(self, pid: int, name: str, vrc: bool = False) -> None:
        """改名；和别人重名就是同一个人，并到一起。`vrc`：这个名字是从房间名单点的，一并绑上。"""
        store = self.store
        if store is None:
            return
        twin = next((p for p in store.people()
                     if name and p["name"] == name and p["id"] != pid), None)
        if twin is not None:
            store.merge_people(pid, twin["id"])
            if vrc:
                store.set_vrc(twin["id"], name)
            self.ctx.flash(tr("已合并到「{name}」", name=name))
        else:
            store.rename_person(pid, name)
            if vrc:
                store.set_vrc(pid, name)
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
        room = [n for n in self.room_names() if n != person["name"]]
        if room:                                # 直接认成房间里的某个人（已有同名就并过去）
            named = menu.addMenu(tr("认成房间里的…"))
            for name in room[:40]:
                named.addAction(name).triggered.connect(
                    lambda _c=False, n=name: self.apply_name(pid, n, vrc=True))
        label = tr("移出声纹库") if person["library"] else tr("加入声纹库")
        menu.addAction(label).triggered.connect(
            lambda: self.set_library(pid, not person["library"]))
        menu.addAction(tr("删除这个人")).triggered.connect(lambda: self.delete_person(pid))
        menu.aboutToHide.connect(menu.deleteLater)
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
                self.deleted()

        self.confirm("删除这个人", "他的声纹和试听片段会删掉，标过他的句子变回未标记。", "删除", done)  # noqa: E501

    def delete_print(self, print_id: int) -> None:
        if self.store is not None:
            self.store.delete_print(print_id)
            self.deleted()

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
            parts = store.world_segments(sid) if store is not None else []
            if parts:
                pick = Combo(card)
                pick.setObjectName("SessionWorld")
                pick.addItem(tr("用去过的世界名…"), "")
                for part in parts:
                    pick.addItem(segment_label(part), part["world"])
                def use(_index: int, box: Combo = pick) -> None:
                    if box.currentData():
                        edit.setText(str(box.currentData()))

                pick.activated.connect(use)
                column.addWidget(pick)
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

        host.show_card(build, width=460, escape=host.close_card)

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
                self.deleted()

        self.confirm("删除这场会话", "文字和录音一起删掉，不能恢复。", "删除", done)

    def confirm(self, title: str, message: str, ok: str,
                done: Callable[[object], None]) -> None:
        host = self.ctx.host
        if host is None:
            return
        host.choice(title, message, [("取消", False, "ghost"), (ok, True, "danger")],
                    on_done=done)
