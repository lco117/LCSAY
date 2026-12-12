"""「正在保存别人的声音」的小字提示：开着录音或认人时显示在说话人识别卡片里。"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ...i18n import tr
from ..context import AppContext


class RecordBadge(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        dot = QLabel("●", self)
        dot.setProperty("role", "recordDot")
        row.addWidget(dot)
        self.text = QLabel("", self)
        self.text.setProperty("role", "hint")
        row.addWidget(self.text)
        button = QPushButton(tr("记录设置"), self)
        button.setProperty("kind", "link")
        button.clicked.connect(lambda _c=False: ctx.navigate.emit("history/setup"))
        row.addWidget(button)
        row.addStretch(1)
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
            self.text.setText(tr("正在保存录音（含别人的声音）"))
        elif voice:
            self.text.setText(tr("别人的声音样本会存到本机"))
        self.setVisible(audio or voice)
