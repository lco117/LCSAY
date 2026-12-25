"""「存成网页」：挑要不要带名字和照片，后台写成一个 .html（内容见 `history_page.py`）。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtGui import QImageReader, QImageWriter
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ...history_page import Cancelled, Item, Place, Said, Shot, Words, write_page
from ...i18n import current_language, tr
from ..speaker_names import ME_COLOR, UNKNOWN_COLOR
from .common import avatar_text, line_people, segment_label, session_name
from .hub import Hub

#: 照片缩到长边这么多像素再放进网页：全屏看够清楚，一张约两三百 KB
PHOTO_SIDE = 1600
JPEG_QUALITY = 82


def photo_jpeg(path: Path) -> bytes | None:
    """照片缩小后转成 JPEG；读不出来返回 None。可以在后台线程里调。"""
    reader = QImageReader(str(path))
    size = reader.size()
    side = max(size.width(), size.height())
    if side > PHOTO_SIDE:
        reader.setScaledSize(QSize(max(1, size.width() * PHOTO_SIDE // side),
                                   max(1, size.height() * PHOTO_SIDE // side)))
    image = reader.read()
    if image.isNull():
        return None
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buffer, b"jpg")
    writer.setQuality(JPEG_QUALITY)
    return bytes(buffer.data().data()) if writer.write(image) else None


class PageCard:
    def __init__(self, hub: Hub, sid: str) -> None:
        self.hub = hub
        self.sid = sid
        store = hub.store
        assert store is not None
        self.session = store.session(sid) or {}
        self.lines = [line for line in store.lines(sid) if line["src"] or line["dst"]]
        self.photos = hub.photos_of(self.session) if self.session else []

    # ---------- 弹窗 ----------
    def build(self, card: QFrame, column: QVBoxLayout) -> None:
        host = self.hub.ctx.host
        assert host is not None
        head = QLabel(tr("把这场会话存成网页"), card)
        head.setProperty("role", "h2")
        column.addWidget(head)
        text = QLabel(tr("存成一个文件，双击用浏览器打开，不联网也能看，里面能搜字。"), card)
        text.setWordWrap(True)
        column.addWidget(text)
        self.names = QCheckBox(tr("写上说话人的名字"), card)
        self.names.setChecked(True)
        column.addWidget(self.names)
        self.shots = QCheckBox(tr("放进那时候拍的 {n} 张照片", n=len(self.photos)), card)
        self.shots.setChecked(False)            # 照片里常有别人的名牌：要放自己勾
        self.shots.setVisible(bool(self.photos))
        column.addWidget(self.shots)
        hint = QLabel(tr("里面有别人说的话，照片里也可能有名牌，发给别人之前先看一眼。"), card)
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(hint)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("取消"), card)
        cancel.clicked.connect(host.close_card)
        row.addWidget(cancel)
        ok = QPushButton(tr("存到…"), card)
        ok.setProperty("kind", "primary")
        ok.clicked.connect(self.ask_path)
        row.addWidget(ok)
        column.addLayout(row)

    def ask_path(self) -> None:
        host = self.hub.ctx.host
        name = time.strftime("LCSAY-%Y%m%d-%H%M.html", time.localtime(self.session["started"]))
        path, _picked = QFileDialog.getSaveFileName(
            self.names.window(), tr("存成网页"), name, f"{tr('网页')} (*.html)")
        if not path:
            return
        named, shots = self.names.isChecked(), self.shots.isChecked()
        if host is not None:
            host.close_card()
        self.write(path, named, shots)

    # ---------- 内容 ----------
    def items(self, named: bool, shots: bool) -> list[Item]:
        """没写名字时头像里是 A、B、C：看得出是几个人在说，看不出是谁。"""
        store = self.hub.store
        if store is None:
            return []
        people = {p["id"]: p for p in store.people() if p["number"]}
        codes: dict[int, str] = {}
        out: list[Item] = [Place(part["start"], segment_label(part))
                           for part in store.world_segments(self.sid)]
        if shots:
            out += [Shot(photo.ts, photo.path, tr("我"), tr("我"), ME_COLOR)
                    for photo in self.photos]
        for line in self.lines:
            channel = line["channel"]
            who, letter, color = "", "?", UNKNOWN_COLOR
            found = [p for p in line_people(line, people) if p]
            if channel == "mic":
                who, letter, color = tr("我"), tr("我"), ME_COLOR
            elif channel == "ocr":
                who = tr("屏幕")
                letter = avatar_text(who)
            elif found:
                first = people[found[0]]
                color = self.hub.look(first)[1]
                if named:
                    who = "、".join(self.hub.look(people[p])[0] for p in found)
                    letter = self.hub.letter(first)
                else:
                    letter = codes.setdefault(found[0], chr(ord("A") + len(codes) % 26))
            out.append(Said(line["ts"], who, letter, color, channel == "mic",
                            str(line["src"]).strip(), str(line["dst"] or "").strip(),
                            bool(line["star"])))
        return out

    def title(self, named: bool) -> str:
        store = self.hub.store
        names = ([p["name"] for p in store.session_people(self.sid, self.lines) if p["name"]]
                 if named and store is not None else [])
        return session_name(self.session, names, [line["src"] for line in self.lines[:20]])

    def subtitle(self, shots: bool) -> str:
        def when(ts: float, form: str) -> str:
            return time.strftime(form, time.localtime(ts))

        start, stop = self.session["started"], self.session["ended"]
        parts = [f"{when(start, '%Y-%m-%d %H:%M')}–{when(stop, '%H:%M')}",
                 tr("{n} 句", n=len(self.lines))]
        if shots and self.photos:
            parts.append(tr("照片 {n}", n=len(self.photos)))
        return " · ".join(parts)

    def write(self, path: str, named: bool, shots: bool) -> None:
        items, title, sub = self.items(named, shots), self.title(named), self.subtitle(shots)
        words = Words(tr("搜索"), tr("双语"), tr("原文"), tr("译文"), tr("没有找到"))
        lang = current_language()

        def job(progress: Callable[[int, int], None], cancel: Callable[[], bool]) -> dict:
            try:
                write_page(path, lang=lang, title=title, sub=sub, items=items, words=words,
                           load=photo_jpeg, progress=progress, cancel=cancel)
            except Cancelled:
                return {"cancelled": True}
            return {"path": path}

        self.hub.transfer("page", job)


def show_page_card(hub: Hub, sid: str) -> PageCard | None:
    host = hub.ctx.host
    if host is None or hub.store is None:
        return None
    card = PageCard(hub, sid)
    if not card.lines:
        hub.ctx.flash(tr("这场会话里还没有内容"))
        return None
    host.show_card(card.build, width=460, escape=host.close_card)
    return card
