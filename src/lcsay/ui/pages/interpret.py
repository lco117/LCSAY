"""同声传译页：把你说话的译文读给对方听。"""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from ..context import AppContext
from ..widgets.tts_card import TtsCard
from . import Page, PageSpec


class InterpretPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.tts_card = TtsCard(ctx, self)
        for card in (self.tts_card, self.tts_card.voice_card, self.tts_card.listen_card,
                     self.tts_card.advanced):
            self.body.addWidget(card)
        self.body.addStretch(1)

    def on_shown(self) -> None:
        self.tts_card.reload_choices()          # 语音和设备可能变过
