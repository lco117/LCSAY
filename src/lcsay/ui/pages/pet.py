"""桌宠页：开关、预览、尺寸和习性。"""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QMouseEvent, QPainter
from PySide6.QtWidgets import QGridLayout, QPushButton, QWidget

from ...avatar_state import ACT_S, ACTS
from ...i18n import current_language, tr
from ...pet_brain import PetBrain
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..pet import art
from ..pet.controller import SIZE_LABELS
from . import Page, PageSpec


class PetPreview(QWidget):
    """页面里那只不会跑的：点一下换个表情，看看它都会什么。"""

    SHOW = ("wave", "listening", "thinking", "said", "petted", "cheer", "error", "sleeping")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(150, 178)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tr("点一下换个表情"))
        self.brain = PetBrain(time.monotonic())
        self.brain.wander = False
        self._next = 0
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self.update)

    def showEvent(self, event) -> None:
        self.brain.wake(time.monotonic())
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()                      # 看不见就不画
        super().hideEvent(event)

    def next_mood(self) -> str:
        mood = self.SHOW[self._next % len(self.SHOW)]
        self._next += 1
        now = time.monotonic()
        brain = self.brain
        brain._until.clear()
        brain.wake(now)
        {"wave": lambda: brain.wave(now), "listening": lambda: brain.caption(now),
         "thinking": lambda: brain.caption(now, final=True),
         "said": lambda: brain.translated(now, "mic"), "petted": lambda: brain.pet(now),
         "cheer": lambda: brain.cheer(now), "error": lambda: brain.error(now),
         "sleeping": lambda: brain.sleep_now(now)}[mood]()
        self.update()
        return mood

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.next_mood()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        art.draw(painter, QRectF(self.rect()), self.brain.pose(time.monotonic()))
        painter.end()


ACT_COLUMNS = 6


def _percent(value: float) -> str:
    return f"{round(value * 100)}%"


class PetPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._hinted = False
        card = Card("译译", "让吉祥物待在桌面上：听你说话、替你念译文、陪着你。默认关闭。",
                    parent=self)
        form = self.form = FormBuilder(ctx, card.grid, card)
        self.preview = PetPreview(card)
        self.switch = form.check("pet_enabled", "显示译译", on_change=lambda _on: self._sync())
        self.try_btn = QPushButton(tr("让它说句话"), card)
        self.try_btn.clicked.connect(self._try)
        holder = QWidget(card)
        holder.setLayout(hbox(self.preview, 18, self.try_btn, -1))
        form.add_full(holder)
        form.combo("pet_size", "大小", list(SIZE_LABELS), width=160,
                   on_change=lambda _v: self._sync())
        form.check("pet_bubble", "气泡里显示译文", on_change=lambda _on: self._sync())
        form.hint("默认和 VRChat 气泡一致，只放你发出去的话。")
        form.check("pet_bubble_speaker", "也显示别人说的话（扬声器通道）")
        form.check("pet_bubble_errors", "也显示报错和警告")
        form.check("pet_walk", "到处走走", on_change=lambda _on: self._sync())
        form.check("pet_gravity", "站在任务栏上", on_change=lambda _on: self._sync())
        form.hint("关掉后拖到哪儿就停在哪儿。")
        form.check("pet_hide_fullscreen", "有程序全屏时躲起来",
                   on_change=lambda _on: self._sync())
        self.body.addWidget(card)

        card = Card("动作和表情", "点一下，桌面和 VR 里的译译、还有 VRChat 模型上的一起做。",
                    parent=self)
        holder = QWidget(card)
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.act_buttons: list[QPushButton] = []
        for index, (_name, label) in enumerate(ACTS):
            button = QPushButton(tr(label), holder)
            button.clicked.connect(lambda _c=False, i=index: self.play(i))
            grid.addWidget(button, index // ACT_COLUMNS, index % ACT_COLUMNS)
            self.act_buttons.append(button)
        card.grid.addWidget(holder, 0, 0, 1, 2)
        self.body.addWidget(card)

        card = Card("VRChat 里的模型", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        form.check("osc_avatar_state", "把翻译状态发给模型（LCSAY_State）")
        form.hint("做了对应动画的模型会跟着做反应；没做的模型不受影响。",
                  more="在模型的 Expression Parameters 里加一个 Int 参数 LCSAY_State（勾上同步，别人才看得到），FX 层按它的数值切动画：0 空闲、1 在听你说话、2 翻译中、3 发出去了、4 朗读中、5 听到对方说话、6 失败；上面「动作和表情」里点的是 100～129（按按钮从左到右、从上到下的顺序）。VRChat 里要打开 OSC；换过参数的模型先在 Action Menu → Options → OSC 里 Reset Config。")  # noqa: E501
        self.body.addWidget(card)

        card = Card("甩和弹", parent=self)
        form = self.physics = FormBuilder(ctx, card.grid, card)
        form.slider("pet_bounce", "弹性", 0.0, 0.95, 0.05, _percent)
        form.slider("pet_inertia", "惯性", 0.0, 1.0, 0.05, _percent)
        form.slider("pet_weight", "重力", 0.2, 2.5, 0.1, _percent)
        form.check("pet_hit_windows", "撞到别的窗口会弹开", on_change=lambda _on: self._sync())
        form.hint("打开后也能站在别的窗口顶上。")
        form.spin("pet_wraps", "穿越次数", 0, 20, unit="次",
                  on_change=lambda _v: self._sync())
        form.hint("掉出屏幕底、从顶上出来这么多次，才落到地面或窗口上；拖拽松手、甩出去、自由落体都算；0 是不穿越。")  # noqa: E501
        drop = QPushButton(tr("自由落体"), card)
        drop.clicked.connect(self._drop)
        holder = QWidget(card)
        holder.setLayout(hbox(drop, -1))
        form.add_full(holder)
        self.body.addWidget(card)

        card = Card("和它玩", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        for text in ("拖着走，松手会按手速飞出去；右键可以让它自由落体。",
                     "单击戳它一下；在它头上左右蹭是摸头。",
                     "双击打开主窗口；右键有开始说话、扬声器通道和各种开关。",
                     "天线灯亮红色是麦克风在听，亮白色是扬声器通道开着。好一会儿没事做它会睡着。"):
            form.hint(text)
        self.body.addWidget(card)
        self.body.addStretch(1)

    def play(self, index: int) -> None:
        """让页面里的预览、桌面 / VR 里的译译和模型一起做第 `index` 个动作。"""
        name = ACTS[index][0]
        self.preview.brain.act(name, time.monotonic(), ACT_S)
        self.preview.update()
        pet = self.ctx.pet
        if pet is not None and pet.brain is not None:
            pet.brain.act(name, pet.clock(), ACT_S)
        link = self.ctx.avatar_link
        if link is not None and not link.play(index) and not self._hinted:
            self._hinted = True         # 只提示一次
            self.ctx.flash(tr("打开下面的「把翻译状态发给模型」，VRChat 里的模型也会跟着做"))

    def _sync(self) -> None:
        if self.ctx.pet is not None:
            self.ctx.pet.sync()

    def _drop(self) -> None:
        pet = self.ctx.pet
        if pet is None or pet.window is None:
            self.ctx.flash(tr("先打开「显示译译」"))
            return
        pet.free_fall()

    def _try(self) -> None:
        self.preview.next_mood()
        pet = self.ctx.pet
        if pet is None or pet.window is None:
            self.ctx.flash(tr("先打开「显示译译」"))
            return
        pet.brain.translated(pet.clock(), "mic")
        # 当成刚说完的一句话来摆：排法和 VRChat 气泡一样（跟「翻译服务」页的格式开关走）
        src = tr("你好呀！我会在这里陪你聊天。")
        dst = ("こんにちは！ここでおしゃべりに付き合います。" if current_language() == "en"
               else "Hi! I'll keep you company.")
        pet.say(pet.chatbox_text({"src": src, "dst": dst}), "", "mic")
