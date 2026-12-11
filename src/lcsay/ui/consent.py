"""开录音、开认人之前的确认：这两样都会把**别人的声音**存到硬盘上。

只在新打开开关时问一次，没点「我已了解」开关就开不起来。
读配置时开关本来就开着的（老版本升级上来的）直接算确认过，见 `Settings.from_dict`。
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..i18n import tr
from .context import AppContext

AUDIO, VOICE = "audio", "voice"

#: 种类 -> (功能开关, 确认标记, 这一项会存什么)
KINDS: dict[str, tuple[str, str, str]] = {
    AUDIO: ("history_audio", "record_consent",
            "录音：你和别人说的话都会存在本机，过期或超量自动删，收藏的会话保留。"),
    VOICE: ("speaker_id_enabled", "voiceprint_consent",
            "声纹：即使没开录音，也会存别人的声纹和几段短样本；进声纹库的长期保留。"),
}


def _apply(ctx: AppContext, kinds: Sequence[str], agreed: bool) -> None:
    changed = []
    for kind in kinds:
        switch, flag, _text = KINDS[kind]
        setattr(ctx.settings, switch, agreed)
        if agreed:
            setattr(ctx.settings, flag, True)
        changed.append(switch)
    ctx.schedule_save()
    for key in changed:
        ctx.settings_changed.emit(key)


def guard(ctx: AppContext, kind: str, on: bool) -> None:
    """开关刚被拨动时调用：没确认过就先拨回去，弹窗点了同意才真的打开。"""
    _switch, flag, _text = KINDS[kind]
    if not on or getattr(ctx.settings, flag):
        return
    _apply(ctx, [kind], False)
    ask(ctx, [kind])


def ask(ctx: AppContext, kinds: Sequence[str]) -> None:
    """弹确认框。不同意（含 Esc）就把这几项关掉。"""
    host = ctx.host
    if host is None:
        _apply(ctx, kinds, False)
        return

    def build(card: QFrame, column: QVBoxLayout) -> None:
        def finish(agreed: bool) -> None:
            host.close_card(notify=False)
            _apply(ctx, kinds, agreed)

        head = QLabel(tr("这会保存别人的声音"), card)
        head.setProperty("role", "h2")
        head.setWordWrap(True)
        column.addWidget(head)
        for kind in kinds:
            text = QLabel(tr(KINDS[kind][2]), card)
            text.setProperty("role", "body")
            text.setWordWrap(True)
            column.addWidget(text)
        note = QLabel(tr("很多地区录音须经对方同意，能否录由你负责。"), card)
        note.setProperty("role", "body")
        note.setWordWrap(True)
        column.addWidget(note)
        agree = QCheckBox(tr("我已了解"), card)
        agree.setObjectName("ConsentCheck")
        column.addWidget(agree)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton(tr("不开启"), card)
        cancel.setObjectName("ConsentNo")
        cancel.clicked.connect(lambda _c=False: finish(False))
        row.addWidget(cancel)
        ok = QPushButton(tr("开启"), card)
        ok.setObjectName("ConsentYes")
        ok.setProperty("kind", "danger")
        ok.setEnabled(False)
        ok.clicked.connect(lambda _c=False: finish(True))
        agree.toggled.connect(ok.setEnabled)
        row.addWidget(ok)
        column.addLayout(row)

    def escape() -> None:
        host.close_card(notify=False)
        _apply(ctx, kinds, False)

    host.show_card(build, width=520, escape=escape)
