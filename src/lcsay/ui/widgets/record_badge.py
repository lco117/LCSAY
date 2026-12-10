"""「正在保存别人的声音」的红色提示条：开着录音或认人时一直挂在首页和扬声器页顶上。"""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from ...i18n import tr
from ..context import AppContext


class RecordBadge(QFrame):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setProperty("role", "recording")
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 8, 6)
        row.setSpacing(8)
        dot = QLabel("●", self)
        dot.setProperty("role", "recordDot")
        row.addWidget(dot)
        self.text = QLabel("", self)
        self.text.setWordWrap(True)
        row.addWidget(self.text, 1)
        button = QPushButton(tr("记录设置"), self)
        button.setProperty("kind", "link")
        button.clicked.connect(lambda _c=False: ctx.navigate.emit("history/setup"))
        row.addWidget(button)
        ctx.settings_changed.connect(self._on_setting)
        ctx.saved.connect(self.refresh)
        self.refresh()

    def _on_setting(self, _key: str) -> None:
        self.refresh()

    def refresh(self) -> None:
        s = self.ctx.settings
        audio = s.history_enabled and s.saves_audio
        voice = s.history_enabled and s.saves_voices
        if audio:
            self.text.setText(tr("正在保存录音：识别到的每一句话（包括别人的）都会存到本机"))
        elif voice:
            self.text.setText(tr("说话人识别开着：会保存别人的声音样本"))
        self.setVisible(audio or voice)
