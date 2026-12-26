"""记录设置：记不记、存不存录音、保留多久。"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from .. import consent
from ..forms import Card, FormBuilder, hbox
from ..widgets.room_card import RoomCard
from .common import ScrollBody, icon_button
from .hub import Hub


class SetupView(QWidget):
    back = Signal()

    def __init__(self, hub: Hub, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hub = hub
        ctx = hub.ctx
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        head = QHBoxLayout()
        back = icon_button("back", tr("返回会话列表"), self)
        back.clicked.connect(self.back)
        head.addWidget(back)
        title = QLabel(tr("记录设置"), self)
        title.setProperty("role", "h1")
        head.addWidget(title)
        head.addStretch(1)
        column.addLayout(head)
        scroll = self.area = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = ScrollBody(scroll)
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)
        scroll.setWidget(inner)
        column.addWidget(scroll, 1)

        record = Card("会话历史", "每次启动算一场会话。麦克风和扬声器通道的识别结果会记下来，图像识别不记。", parent=inner)  # noqa: E501
        form = FormBuilder(ctx, record.grid, record)
        form.check("history_enabled", "记录会话历史")
        form.check("history_audio", "保存每句录音（用于回放）",
                   on_change=lambda on: consent.guard(ctx, consent.AUDIO, bool(on)))
        form.check("history_audio_self", "也保存我自己的声音")
        form.check("history_photos", "聊天记录里插入那时候拍的 VRChat 照片",
                   on_change=lambda _on: self._photos_changed())
        start = record.grid.count()
        form.hint("只读取这个文件夹里的照片，不改动、不上传：{path}", path=str(hub.book.root),
                  more="会显示：在 VRChat 里用相机拍的照片。拍的时候要开着 LCSAY，而且那次打开期间至少识别到一句话。改过文件名的认不出来。\n按 F12 用 Steam 截的图存在另一个文件夹里，打开这一项后，下面会多一个开关可以选。\n导出会话时不带照片；存成网页、做成图片时，你勾了才放进去。")  # noqa: E501
        form.check("history_photos_steam", "也显示按 F12 用 Steam 截的图",
                   tip="只读 VRChat 这一个游戏的截图，别的游戏的不读。拍的时候同样要开着 LCSAY。",
                   on_change=lambda _on: self._photos_changed())
        self._photo_rows = form.widgets_since(start)
        start = record.grid.count()
        steam = "\n".join(map(str, hub.steam_book.folders))
        if steam:
            form.hint("只读取这个文件夹里的照片，不改动、不上传：{path}", path=steam)
        else:
            form.hint("没找到 Steam 存 VRChat 截图的文件夹。")
        self._steam_rows = form.widgets_since(start)
        self._show_photo_rows()
        form.spin("history_keep_days", "录音保留天数（0 = 永久）", 0, 3650, 1)
        form.spin("history_max_gb", "录音容量上限 GB", 0.1, 200.0, 0.5)
        form.spin("unnamed_voices_keep_days", "没起名的声音保留天数（0 = 不自动清）", 0, 3650, 1)
        form.hint("过期录音自动清理，文字记录不删。",
                  more='超出天数或容量的录音在下次启动或继续录制时清理，文字记录不删；收藏的会话不清理。回放时扬声器通道会暂时静音，免得把回放又认一遍。')
        body.addWidget(record)
        self.rooms = RoomCard(ctx, inner)
        body.addWidget(self.rooms)

        moved = Card("说话人识别", "已移到「扬声器通道」页。", parent=inner)
        self.moved_btn = QPushButton(tr("前往扬声器通道"), moved)
        self.moved_btn.clicked.connect(lambda: ctx.navigate.emit("speaker/voice_id"))
        holder = QWidget(moved)
        holder.setLayout(hbox(self.moved_btn, -1))
        moved.grid.addWidget(holder, 0, 0, 1, 2)
        body.addWidget(moved)
        body.addStretch(1)

    def to_top(self) -> None:
        """从别处跳过来时：记录开关在最上面。"""
        self.area.verticalScrollBar().setValue(0)

    def _photos_changed(self) -> None:
        self._show_photo_rows()
        self.hub.changed.emit()

    def _show_photo_rows(self) -> None:
        """开关没开时，只留开关和第一行说明；读哪个文件夹打开前就看得到。"""
        s = self.hub.ctx.settings
        for widget in self._photo_rows[1:]:
            widget.setVisible(s.history_photos)
        for widget in self._steam_rows:
            widget.setVisible(s.history_photos and s.history_photos_steam)
