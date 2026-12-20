"""老用户更新后弹一次：建议把声纹模型换成「中英通用」。

画在主窗口的浮层里（模态：弹着的时候点不到别的），两张小卡对比新旧模型，
按钮只有「下载并切换模型」和「取消」。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...i18n import tr
from ..context import AppContext
from ..controllers import voice_models
from ..theme import current_tokens

WIDTH = 480
TITLE = "说话人识别有更准的声纹模型"
MESSAGE = ("原来的声纹模型主要为中文训练，听英文对谈时经常把不同的人当成同一个。"
           "换成「中英通用」后，英文的说话人分离会准很多，中文不受影响；"
           "大小和速度和原来一样（约 28 MB），已存的声纹会用留着的试听片段自动重算。")

#: (名字, 标记, 中文 0~1, 英文 0~1, 一句话)
CARDS = (
    ("中文（原有）", "当前", 0.9, 0.45, "听英文对谈经常分不开"),
    ("中英通用", "推荐", 0.9, 0.85, "中文不掉，英文准很多"),
)


class _Bar(QWidget):
    """一条细横杠：灰底、前面一段按比例涂色。"""

    def __init__(self, fraction: float, color: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._fraction, self._color = fraction, color
        self.setFixedHeight(6)
        self.setMinimumWidth(96)

    def sizeHint(self) -> QSize:
        return QSize(120, 6)

    def paintEvent(self, _event) -> None:
        t = current_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.track))
        painter.drawRoundedRect(QRectF(self.rect()), 3, 3)
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(QRectF(0, 0, self.width() * self._fraction, self.height()), 3, 3)


def _card(parent: QWidget, name: str, mark: str, zh: float, en: float, note: str,
          recommended: bool) -> QFrame:
    t = current_tokens()
    frame = QFrame(parent)
    border = t.accent if recommended else t.border
    fill = t.accent_soft if recommended else t.alt
    frame.setStyleSheet(f"QFrame#UpgradeCard {{ background: {fill}; border: 1.5px solid "
                        f"{border}; border-radius: 10px; }}")
    frame.setObjectName("UpgradeCard")
    column = QVBoxLayout(frame)
    column.setContentsMargins(12, 10, 12, 10)
    column.setSpacing(4)
    head = QHBoxLayout()
    title = QLabel(tr(name), frame)
    title.setProperty("role", "h3")
    head.addWidget(title)
    chip = QLabel(tr(mark), frame)
    chip.setProperty("role", "chip" if recommended else "hint")
    chip.setContentsMargins(8, 0, 8, 0)
    head.addWidget(chip)
    head.addStretch(1)
    column.addLayout(head)
    color = t.accent if recommended else t.dim
    for label, value in (("中文", zh), ("英文", en)):
        row = QHBoxLayout()
        row.setSpacing(8)
        caption = QLabel(tr(label), frame)
        caption.setProperty("role", "hint")
        caption.setFixedWidth(30)
        row.addWidget(caption)
        row.addWidget(_Bar(value, color, frame), 1)
        column.addLayout(row)
    hint = QLabel(tr(note), frame)
    hint.setProperty("role", "hint")
    hint.setWordWrap(True)
    column.addWidget(hint)
    return frame


def _comparison(card: QFrame, column: QVBoxLayout) -> None:
    row = QHBoxLayout()
    row.setSpacing(10)
    for index, (name, mark, zh, en, note) in enumerate(CARDS):
        row.addWidget(_card(card, name, mark, zh, en, note, index == 1), 1)
    column.addLayout(row)


def due(ctx: AppContext) -> bool:
    """还在用原来的中文版、开着说话人识别、而且没回答过这个提示。"""
    s = ctx.settings
    return bool(s.speaker_embed_prompt and s.speaker_embed == "zh" and s.speaker_id_enabled)


def show_voice_upgrade(ctx: AppContext) -> None:
    host = ctx.host
    if host is None or not due(ctx):
        return

    def answered(value: object) -> None:
        s = ctx.settings
        s.speaker_embed_prompt = False            # 问过一次就不再弹；设置里的下拉还在
        if value is True:
            s.speaker_embed = "zhen"
        ctx.schedule_save()
        if value is True:
            ctx.settings_changed.emit("speaker_embed")
            voice_models(ctx).switched()

    host.when_free(lambda: host.choice(
        TITLE, MESSAGE,
        [("取消", False, ""), ("下载并切换模型", True, "primary")],
        on_done=answered, width=WIDTH, extra=_comparison))
