"""VR 页：SteamVR 叠加层的开关、VR 悬浮条位置、手柄手势。"""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from ...i18n import tr
from ..context import AppContext
from ..forms import Card, FormBuilder
from . import Page, PageSpec


class VrPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self.forms: list[FormBuilder] = []

        card = Card("SteamVR", parent=self)
        form = self._form(card)
        self.enable = form.check("vr_enabled", "启用 SteamVR 叠加层", on_change=self._on_enable)
        self.state_label = form.hint("")
        form.hint("只支持串流到电脑 SteamVR 的头显。",
                  more='只支持串流到电脑 SteamVR 的头显（Pico Connect、Steam Link、Virtual Desktop、Quest Link 等）。开启后检测到 SteamVR 才连接，不会替你启动它。')  # noqa: E501
        form.hint("戴着头显时按系统键打开 SteamVR 仪表盘，选底部的 LCSAY 图标，就能在 VR 里操作这个界面。")  # noqa: E501
        self.body.addWidget(card)

        card = Card("VR 悬浮条", parent=self)
        form = self._form(card)
        form.check("vr_bar_enabled", "在 VR 视野里显示悬浮条")
        form.spin("vr_bar_width", "宽度（米）", 0.2, 1.5, 0.05)
        form.spin("vr_bar_distance", "距离（米）", 0.5, 3.0, 0.1)
        form.spin("vr_bar_drop", "低于视线（米）", -0.8, 0.8, 0.05)
        form.hint("尺寸、主题和透明度跟随「发送与悬浮条」页的底部悬浮条。")
        self.body.addWidget(card)

        card = Card("手柄手势", parent=self)
        form = self._form(card)
        form.check("vr_gesture_enabled", "手柄抬到耳边扣扳机：开始 / 结束说话")
        form.spin("vr_ear_radius", "耳边判定距离（米）", 0.12, 0.4, 0.01)
        form.hint("手柄进到耳边时轻震一下，扣扳机生效时重震一下。游戏同样会收到这次扳机。")
        self.body.addWidget(card)
        self.body.addStretch(1)

        if ctx.vr is not None:
            ctx.vr.changed.connect(self._refresh_state)
        self._refresh_state()

    def _form(self, card: Card) -> FormBuilder:
        form = FormBuilder(self.ctx, card.grid, card)
        self.forms.append(form)
        return form

    def _on_enable(self, _on: bool) -> None:
        self.ctx.save_now()                     # 开关要立刻生效，别等防抖

    def _refresh_state(self) -> None:
        vr = self.ctx.vr
        text = vr.probe.reason if vr is not None else ""
        self.state_label.setText(tr("状态：{state}", state=text) if text else "")
        self.state_label.setVisible(bool(text))

    def on_shown(self) -> None:
        self._refresh_state()
