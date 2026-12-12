"""VR 页：SteamVR 叠加层的开关、VR 悬浮条位置、手柄手势。"""

from __future__ import annotations

from PySide6.QtWidgets import QPushButton, QWidget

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
        self.anchors["steamvr"] = self.enable
        self.state_label = form.hint("")
        form.hint("只支持串流到电脑 SteamVR 的头显。",
                  more='只支持串流到电脑 SteamVR 的头显（Pico Connect、Steam Link、Virtual Desktop、Quest Link 等）。开启后检测到 SteamVR 才连接，不会替你启动它。')  # noqa: E501
        form.hint("戴着头显时按系统键打开 SteamVR 仪表盘，选底部的 LCSAY 图标，就能在 VR 里操作这个界面。")  # noqa: E501
        self.body.addWidget(card)

        card = Card("VR 悬浮条", parent=self)
        form = self._form(card)
        form.check("vr_bar_enabled", "在 VR 视野里显示悬浮条")
        form.spin("vr_bar_width", "宽度", 0.2, 1.5, 0.05, unit="米")
        form.spin("vr_bar_distance", "距离", 0.5, 3.0, 0.1, unit="米")
        form.spin("vr_bar_drop", "低于视线", -0.8, 0.8, 0.05, unit="米")
        form.hint("尺寸、主题和透明度跟随「发送与悬浮条」页的底部悬浮条。")
        self.body.addWidget(card)

        card = Card("手柄手势", parent=self)
        form = self._form(card)
        form.check("vr_gesture_enabled", "手柄抬到耳边扣扳机：开始 / 结束说话")
        form.spin("vr_ear_radius", "耳边判定距离", 0.12, 0.4, 0.01, unit="米")
        form.hint("手柄进到耳边时轻震一下，扣扳机生效时重震一下。游戏同样会收到这次扳机。")
        self.body.addWidget(card)

        card = Card("手柄射线", parent=self)
        form = self._form(card)
        form.slider("vr_aim_up", "上下微调", -20.0, 20.0, 0.5, lambda v: f"{v:+.1f}°")
        form.slider("vr_aim_out", "左右微调", -20.0, 20.0, 0.5, lambda v: f"{v:+.1f}°")
        form.hint("圆点和游戏里的激光对不齐时调：往右拖是往上 / 往外。叫出软件窗口后指着它，一边看圆点一边调。")  # noqa: E501
        self.body.addWidget(card)

        card = Card("游戏里叫出窗口", parent=self)
        form = self._form(card)
        form.check("vr_window_pull", "双手扣住扳机拉开：展开软件窗口；合拢：收起")
        form.check("vr_window_overhead", "手柄举过头顶扣扳机：叫出 / 收起软件窗口")
        form.hint("不用开 SteamVR 菜单。两手靠拢扣住扳机往两边拉，拉多开窗口就多大；两手分开扣住往中间合就收起。指着扣扳机点按，按住上下拖可以滚动。游戏同样会收到这些扳机。")  # noqa: E501
        self.body.addWidget(card)

        card = Card("VR 里的译译", parent=self)
        form = self._form(card)
        form.check("vr_pet_enabled", "在视野里常驻吉祥物译译（只有自己看得到）")
        # 默认值在每条滑块的正中间，两头都能调
        form.slider("vr_pet_x", "左右位置", -0.7, 1.6, 0.05, lambda v: f"{v:+.2f} m")
        form.slider("vr_pet_drop", "低于视线", -0.4, 0.8, 0.05, lambda v: f"{v:+.2f} m")
        form.slider("vr_pet_size", "大小", 0.05, 0.45, 0.01, lambda v: f"{v:.2f} m")
        form.hint("气泡里留着最后一句译文。要不要气泡、要不要显示对方的话，跟随「桌宠」页的设置。")
        self.body.addWidget(card)

        card = Card("VR 框选翻译", parent=self)
        form = self._form(card)
        form.check("vr_ocr_enabled", "手柄举到额头前扣住扳机半秒：框选画面里的文字翻译")
        form.spin("vr_ocr_radius", "额头前判定距离", 0.08, 0.3, 0.01, unit="米")
        form.combo("vr_ocr_view", "译文显示方式", [
            ("overlay", "贴在原文上"), ("panel", "浮窗列表（不挡原文）")])
        form.check("vr_ocr_panel_follow", "浮窗跟着头走")
        form.hint("用同一只手柄指着扣住扳机拖一个框，松开就识别。结果下面有两个按钮：切换贴原文 / 浮窗、关闭；指着扣扳机点。额头前再扣住一次扳机也能关掉。")  # noqa: E501
        form.hint("用的是「屏幕翻译」页的识别模型和源语言，没下载模型时先去那里下载。")
        self.body.addWidget(card)

        card = Card("VR 扬声器窗口", parent=self)
        form = self._form(card)
        form.combo("vr_speaker_mode", "显示位置", [
            ("off", "不显示"), ("wrist", "挂在左手腕上"), ("head", "视野右下（跟着头）"),
            ("body", "跟着身体（低头抬头不动）"), ("world", "固定在空间里")])
        form.slider("vr_speaker_width", "大小", 0.15, 1.2, 0.05, lambda v: f"{v:.2f} m")
        recenter = QPushButton(tr("叫到面前"), card)
        recenter.clicked.connect(self._recenter)
        form.add_row("固定在空间里时", recenter, stretch=False)
        reset = QPushButton(tr("恢复默认位置"), card)
        reset.clicked.connect(self._reset_pose)
        form.add_row("拖乱了", reset, stretch=False)
        form.hint("打开 SteamVR 菜单，用激光指着这个窗口按住扳机拖走，松手就记住位置。")
        form.hint("扬声器通道在听、或 SteamVR 菜单开着时显示，内容和电脑上的扬声器窗口一样。")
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

    def _recenter(self) -> None:
        if self.ctx.vr is not None:
            self.ctx.vr.recenter_speaker()

    def _reset_pose(self) -> None:
        if self.ctx.vr is not None:
            self.ctx.vr.reset_speaker_pose()

    def _refresh_state(self) -> None:
        vr = self.ctx.vr
        text = vr.probe.reason if vr is not None else ""
        self.state_label.setText(tr("状态：{state}", state=text) if text else "")
        self.state_label.setVisible(bool(text))

    def on_shown(self) -> None:
        self._refresh_state()
