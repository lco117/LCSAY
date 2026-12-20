"""记录设置里的「VRChat 房间」卡：读房间名单、把房间里的人记进会话历史（两项默认都开）。"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QWidget

from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder


class RoomCard(Card):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("VRChat 房间", parent=parent)
        self.ctx = ctx
        form = FormBuilder(ctx, self.grid, self)
        self.roster_switch = form.check(
            "vrchat_roster_enabled", "读取 VRChat 房间名单（标记说话人时直接选名字）",
            on_change=lambda _on: self._roster_changed())
        form.hint("只读本机的 VRChat 日志，不联网、不登录。",
                  more='读 VRChat 写在本机的日志文件，拿到当前世界和房间里的名字：点「这是谁？」可以直接选；会话历史里标出换世界的时刻，会话没手动起名时用世界名。别人的名字只在你点选过、或打开下面的进出记录后才会存下来。进出记录开着时，指认「这是谁」能选当时在场、后来已下线的人；从名单点过名字的声音绑在这个名字上，他不在房间时，声音再像也不会被认成他。')  # noqa: E501
        start = self.grid.count()
        self.events_switch = form.check("vrchat_events_enabled",
                                        "把房间里的人记进会话历史（名单和进出）")
        form.hint("别人的名字和进出时间存在本机，导出会话时不带。")
        #: 第二个开关和它的说明：第一个开关开着才出现
        self.events_rows = form.widgets_since(start)
        self.room = QLabel("", self)
        self.room.setProperty("role", "hint")
        self.room.setWordWrap(True)
        form.add_full(self.room)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.show_room)
        self._timer.start()
        ctx.saved.connect(self.show_room)
        self.show_room()

    def _roster_changed(self) -> None:
        s = self.ctx.settings
        if not s.vrchat_roster_enabled and s.vrchat_events_enabled:   # 名单关了，记录跟着关
            s.vrchat_events_enabled = False
            self.events_switch.setChecked(False)
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("vrchat_events_enabled")
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is not None:
            journal.roster.sync()
        self.show_room()

    def show_room(self) -> None:
        on = self.ctx.settings.vrchat_roster_enabled
        for widget in self.events_rows:
            widget.setVisible(on)
        journal = getattr(self.ctx.engine, "journal", None)
        if not on or journal is None:
            self.room.setText(tr("打开后这里显示当前世界和人数"))
            return
        room = journal.roster.room()
        if room.world:
            text = tr("当前世界：{world} · 另有 {n} 人", world=room.world, n=len(room.players))
        else:
            text = tr("还没读到房间（VRChat 没在运行时就是这样）")
        self.room.setText(text)
