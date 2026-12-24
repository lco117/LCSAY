"""「把这段对话做成图片」：选前后带几句、露不露名字、带不带照片，复制或存成 PNG。"""

from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...vrchat_photos import Photo
from ..dialogs.image_panel import ImagePanel
from ..recap_card import WIDTH as IMAGE_W
from ..speaker_names import ME_COLOR
from ..talk_card import MARGIN, Talk, render
from .common import line_people
from .hub import Hub

WIDTH = 720
PREVIEW_W, PREVIEW_H = 340, 480
BEFORE, AFTER = 2, 3            # 一开始前后各带几句
MOST = 20                       # 一边最多带几句：再长图就没法看了
PHOTO_NEAR_S = 180.0            # 这段对话前后这么久内拍的照片可以放进来


class TalkPanel(ImagePanel):
    def __init__(self, hub: Hub, sid: str, number: int, parent: QWidget | None = None) -> None:
        super().__init__(hub.ctx, parent)
        self.hub = hub
        store = hub.store
        assert store is not None
        self.session = store.session(sid) or {}
        self.lines = [x for x in store.lines(sid) if str(x["src"]).strip()]
        self.at = next((i for i, x in enumerate(self.lines) if x["id"] == number), 0)
        self.shown = {p["id"]: p for p in store.people() if p["number"]}
        self.photos = hub.photos_of(self.session) if self.session else []
        self._photo: tuple[Photo, QImage] | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(22)
        area = QScrollArea(self)                # 对话可能很长：预览按宽度缩，上下滚着看
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFixedSize(PREVIEW_W + 14, PREVIEW_H)
        area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        area.setWidget(self.preview)
        row.addWidget(area)
        side = QVBoxLayout()
        side.setSpacing(12)
        row.addLayout(side, 1)
        self.before = self._count(side, "前面带几句", min(BEFORE, self.at), self.at)
        rest = len(self.lines) - 1 - self.at
        self.after = self._count(side, "后面带几句", min(AFTER, max(0, rest)), rest)
        self.add_switch(side, "names", "显示名字", False)
        self.add_switch(side, "dst", "显示译文", True)
        self.add_switch(side, "place", "显示世界名和日期", False)
        self.add_switch(side, "photo", "放上那时候拍的照片", False)
        self.add_foot(side)
        self.redraw()

    def _count(self, column: QVBoxLayout, label: str, value: int, most: int) -> QSpinBox:
        line = QHBoxLayout()
        line.addWidget(QLabel(tr(label), self), 1)
        box = QSpinBox(self)
        box.setRange(0, max(0, min(MOST, most)))
        box.setValue(value)
        box.setAccessibleName(tr(label))
        box.valueChanged.connect(lambda _v: self.redraw())
        line.addWidget(box)
        column.addLayout(line)
        return box

    # ---------- 内容 ----------
    def chosen(self) -> list[dict]:
        return self.lines[self.at - self.before.value():self.at + self.after.value() + 1]

    def talks(self) -> list[Talk]:
        """没开名字时，头像里写 A、B、C，看得出是几个人在说，看不出是谁。"""
        named = self.switches["names"].isChecked()
        out: list[Talk] = []
        codes: dict[object, str] = {}
        for line in self.chosen():
            mine = line["channel"] == "mic"
            found = [] if mine else [p for p in line_people(line, self.shown) if p]
            person = self.shown.get(found[0]) if found else None
            name, color = self.hub.look(person, line["channel"])
            who: object = "me" if mine else (person["id"] if person else "?")
            if mine or person is None or named:
                letter = self.hub.letter(person, line["channel"])
            else:
                letter = codes.setdefault(who, chr(ord("A") + len(codes) % 26))
            dst = str(line["dst"] or "").strip() if self.switches["dst"].isChecked() else ""
            src = str(line["src"]).strip()
            out.append(Talk(who, mine, "" if mine else name, letter,       # 「我」头像里写过了
                            ME_COLOR if mine else color, src, "" if dst == src else dst))
        return out

    def photo(self) -> QImage | None:
        """离这句最近的一张；读一次就留着，换别的开关不用再读。"""
        lines = self.chosen()
        near = [p for p in self.photos if lines
                and lines[0]["ts"] - PHOTO_NEAR_S <= p.ts <= lines[-1]["ts"] + PHOTO_NEAR_S]
        self.switches["photo"].setEnabled(bool(near))
        if not near or not self.switches["photo"].isChecked():
            return None
        best = min(near, key=lambda p: abs(p.ts - self.lines[self.at]["ts"]))
        if self._photo is None or self._photo[0] != best:
            reader = QImageReader(str(best.path))
            width = round(IMAGE_W - 2 * MARGIN)
            reader.setScaledSize(QSize(width, round(width * best.height / best.width)))
            self._photo = (best, reader.read())
        image = self._photo[1]
        return None if image.isNull() else image

    def place(self) -> str:
        if not self.switches["place"].isChecked() or not self.lines:
            return ""
        ts = self.lines[self.at]["ts"]
        store = self.hub.store
        visits = [] if store is None else store.world_segments(self.session["id"])
        world = next((v["world"] for v in reversed(visits) if v["start"] <= ts),
                     str(self.session.get("world") or ""))
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))      # 图会留着看，不写「今天」
        return f"{world} · {when}" if world else when

    # ---------- 图 ----------
    def fit(self, image: QImage, ratio: float) -> QImage:
        small = image.scaledToWidth(round(PREVIEW_W * ratio),
                                    Qt.TransformationMode.SmoothTransformation)
        self.preview.setFixedSize(PREVIEW_W, round(small.height() / ratio))
        return small

    def redraw(self) -> None:
        if not self.lines:
            self.blank(tr("这场会话里没有能放进图片的话"))
            return
        photo = self.photo()
        self.put(render(self.talks(), self.ctx.tokens, names=self.switches["names"].isChecked(),
                        place=self.place(), photo=photo))

    def file_name(self) -> str:
        ts = self.lines[self.at]["ts"] if self.lines else time.time()
        return time.strftime("LCSAY-%Y%m%d-%H%M%S.png", time.localtime(ts))


def show_talk_image(hub: Hub, sid: str, number: int) -> TalkPanel | None:
    host = hub.ctx.host
    if host is None or hub.store is None:
        return None
    made: list[TalkPanel] = []

    def build(card: QFrame, column: QVBoxLayout) -> None:
        head = QHBoxLayout()
        title = QLabel(tr("把这段对话做成图片"), card)
        title.setProperty("role", "h2")
        close = QPushButton(tr("关闭"), card)
        close.clicked.connect(lambda: host.close_card())
        head.addWidget(title, 1)
        head.addWidget(close)
        column.addLayout(head)
        made.append(TalkPanel(hub, sid, number, card))
        column.addWidget(made[0])

    host.show_card(build, width=WIDTH, escape=host.close_card)
    return made[0]
