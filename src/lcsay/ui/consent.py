"""开录音、开认人之前的确认：这两样都会把**别人的声音**存到硬盘上。

没点过「我已了解」就不生效：`Settings.saves_audio` / `saves_voices` 在数据层也拦着，
配置里开关是开的、但没确认过（老版本升级上来的）时一个字节的声音都不落盘。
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
            "保存每句录音：麦克风和扬声器通道听到的每一句话（包括别人说的）会作为音频文件存在这台电脑上，到期或超出容量后自动清理，收藏的会话一直保留。"),  # noqa: E501
    VOICE: ("speaker_id_enabled", "voiceprint_consent",
            "说话人识别：即使没开录音，也会为别人的声音提取声纹，并各留几段最长 8 秒的声音样本；进了声纹库的会一直保留。"),  # noqa: E501
}


def pending(settings: object) -> list[str]:
    """开关开着、却还没确认过的种类。"""
    return [kind for kind, (switch, flag, _text) in KINDS.items()
            if getattr(settings, switch) and not getattr(settings, flag)]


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
    switch, flag, _text = KINDS[kind]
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
        note = QLabel(tr("很多地区规定录音要先征得对方同意。要不要告诉房间里的人、能不能录，由你负责。"), card)  # noqa: E501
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
