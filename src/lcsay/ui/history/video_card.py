"""「给录像配字幕」：选一个录像，把那段时间里说过的话做成同名的 .srt。"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ... import video_subs
from ...history_store import HistoryStore
from ...i18n import tr
from ...video_time import SUFFIXES, Recording, VideoError, probe
from ..context import AppContext
from ..speaker_names import person_name
from ..widgets.controls import Combo

log = logging.getLogger("ui.history")

SHOW = ((video_subs.BOTH, "双语"), (video_subs.MINE, "只要我的语言"),
        (video_subs.THEIRS, "只要对方的语言"))
NUDGE_MAX_S = 60.0


def ask_video(ctx: AppContext, parent: QWidget) -> None:
    folder = ctx.settings.video_dir or QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.MoviesLocation)
    kinds = " ".join(f"*{suffix}" for suffix in SUFFIXES)
    path, _picked = QFileDialog.getOpenFileName(
        parent, tr("选一个录像"), folder, f"{tr('录像')} ({kinds})")
    if path:
        ctx.settings.video_dir = str(Path(path).parent)
        ctx.schedule_save()
        show_video(ctx, Path(path))


def show_video(ctx: AppContext, path: Path) -> None:
    host = ctx.host
    journal = getattr(ctx.engine, "journal", None)
    if host is None or journal is None:
        return
    try:
        recording = probe(path)
    except VideoError as exc:
        log.info("读录像 %s 失败：%s", path.name, exc)
        ctx.flash(tr("读不出这个录像的时间：{name}", name=path.name))
        return
    host.show_card(VideoCard(ctx, journal.store, recording).build, width=500,
                   escape=host.close_card)


def _length(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes}:{rest:02d}"


class VideoCard:
    def __init__(self, ctx: AppContext, store: HistoryStore, recording: Recording) -> None:
        self.ctx = ctx
        self.store = store
        self.recording = recording
        self.target = recording.path.with_suffix(".srt")
        stop = recording.start + recording.seconds
        self.lines = [line for line in store.lines_between(recording.start, stop)
                      if line["channel"] in ("mic", "speaker") and (line["src"] or line["dst"])]

    def build(self, card: QFrame, column: QVBoxLayout) -> None:
        head = QLabel(tr("给录像配字幕"), card)
        head.setProperty("role", "h2")
        column.addWidget(head)
        name = QLabel(card)
        name.setText(name.fontMetrics().elidedText(
            self.recording.path.name, Qt.TextElideMode.ElideMiddle, 440))
        name.setToolTip(str(self.recording.path))
        column.addWidget(name)
        began = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.recording.start))
        self._say(card, column, tr("{when} 开始录，长 {length}，这段时间里说了 {n} 句",
                                   when=began, length=_length(self.recording.seconds),
                                   n=len(self.lines)))
        if not self.recording.sure:
            self._say(card, column, tr("这个文件被改动过，开始时间是估的。字幕对不上时，在下面整体挪一挪再生成一次。"))  # noqa: E501
        if not self.lines:
            self._say(card, column, tr("会话历史里没有这段时间的记录，做不了字幕。录像的时候要开着软件和会话历史。"))  # noqa: E501
        else:
            self._options(card, column)
        self._buttons(card, column)

    @staticmethod
    def _say(card: QFrame, column: QVBoxLayout, text: str) -> None:
        label = QLabel(text, card)
        label.setProperty("role", "hint")
        label.setWordWrap(True)
        column.addWidget(label)

    def _options(self, card: QFrame, column: QVBoxLayout) -> None:
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("字幕内容"), card))
        self.show = Combo(card)
        for key, label in SHOW:
            self.show.addItem(tr(label), key)
        row.addWidget(self.show)
        row.addStretch(1)
        column.addLayout(row)
        self.names = QCheckBox(tr("标出说话人的名字（起过名字的）"), card)
        self.names.setChecked(True)
        column.addWidget(self.names)
        self.own = QCheckBox(tr("我说的话也放进去"), card)
        self.own.setChecked(True)
        self.own.setVisible(any(line["channel"] == "mic" for line in self.lines))
        column.addWidget(self.own)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("整体挪动"), card))
        self.nudge = QDoubleSpinBox(card)
        self.nudge.setRange(-NUDGE_MAX_S, NUDGE_MAX_S)
        self.nudge.setSingleStep(0.5)
        self.nudge.setDecimals(1)
        self.nudge.setSuffix(" " + tr("秒"))
        row.addWidget(self.nudge)
        hint = QLabel(tr("字幕出得太早就调大，太晚就调小"), card)
        hint.setProperty("role", "hint")
        row.addWidget(hint, 1)
        column.addLayout(row)
        self._say(card, column, tr("存成 {name}，放在录像旁边。播放器打开录像时会自动带上，剪辑软件也能导入。",  # noqa: E501
                                   name=self.target.name))
        if self.target.exists():
            self._say(card, column, tr("那里已经有一个同名的字幕文件，生成时会覆盖它。"))

    def _buttons(self, card: QFrame, column: QVBoxLayout) -> None:
        host = self.ctx.host
        assert host is not None
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("取消") if self.lines else tr("关闭"), card)
        cancel.clicked.connect(host.close_card)
        row.addWidget(cancel)
        if self.lines:
            ok = QPushButton(tr("生成字幕"), card)
            ok.setProperty("kind", "primary")
            ok.clicked.connect(self.write)
            row.addWidget(ok)
        column.addLayout(row)

    def text(self) -> str:
        people = {p["id"]: person_name(p["name"], p["number"])
                  for p in self.store.people() if p["name"]}

        def who(line: dict) -> str:
            if line["channel"] == "mic":
                return tr("我")
            return people.get(line["person"], "")

        own = self.own.isChecked()
        found = video_subs.cues(
            [line for line in self.lines if own or line["channel"] != "mic"],
            self.recording.start, self.recording.seconds, str(self.show.currentData()),
            who if self.names.isChecked() else None, self.store.dated_since, self.nudge.value())
        return video_subs.to_srt(found)

    def write(self) -> None:
        text = self.text()
        host = self.ctx.host
        if host is not None:
            host.close_card()
        if not text:
            self.ctx.flash(tr("这段时间里没有能放进字幕的话"))
            return
        try:
            self.target.write_text(text, encoding="utf-8")
        except OSError as exc:
            self.ctx.flash(tr("保存失败：{err}", err=str(exc)[:80]))
            return
        self.ctx.flash(tr("字幕已生成：{path}", path=self.target))
