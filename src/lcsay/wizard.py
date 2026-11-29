"""首次运行向导：五步把最容易走错的地方串一遍，全部画在主窗口里。

为什么要有：第一次打开时满屏都是设置项 —— 界面语言在哪、VRChat 那边要先开 OSC、
麦克风选哪支、常开监听还是按热键、目标语言是哪个，任何一项没设对，表现都是
「按了没反应」。光靠问号气泡解释不完，所以第一次进来就走一遍。

形态是一张**浮在主窗口底部的卡片**（`OverlayHost`，不是独立窗口、不是模态）：
每一步都真的把页签切过去、用红框把目标控件圈出来，用户看到的是「这一步就在讲这一行」。
模态窗口会把要指的控件挡住，而且多一个 Toplevel 就多一份切窗口后抓取跑偏的风险。

语言策略：第一步（选界面语言）**固定英文** —— 那时用户还没选过语言；从第二步起
跟着刚选的语言走。这个切换由 `tr_in()` 完成，不动全局语言状态。
"""

from __future__ import annotations

import logging
import tkinter as tk

from .i18n import tr, tr_in
from .osc_guide import BODY_PARTS, STEPS, _load
from .paths import asset_path
from .theme import BASE_FONT, RoundButton

log = logging.getLogger("wizard")

CARD_WIDTH = 940
CARD_PAD = 26
#: 圈住目标控件的方框（4 条细 Frame 拼成，红色最显眼）
RING_PAD = 5
RING_THICK = 2


class FirstRunWizard:
    """steps 由 App 给：{title, body, tab, anchor, images}。"""

    def __init__(self, app, steps: list[dict]) -> None:
        self.app = app
        self.steps = steps or []
        self.index = 0
        #: 第一步固定英文；离开第一步之后跟着界面语言走
        self.english_first = True
        self._images: list[tk.PhotoImage] = []
        self._ring: list[tk.Frame] = []
        self._closed = False

    # ---------- 文案 ----------
    def _t(self, text: str, **kw) -> str:
        if self.english_first and self.index == 0:
            return tr_in(text, "en", **kw)
        return tr(text, **kw)

    # ---------- 对外 ----------
    def show(self) -> None:
        self.render()

    def render(self) -> None:
        """（重）画整个浮层。换语言、换主题之后由 App 再调一次。"""
        if self._closed or not self.steps:
            return
        self.app.host.show(self._build, width=CARD_WIDTH, anchor="bottom",
                           dim=False, escape=lambda: self.close(skipped=True))
        self._goto_tab()
        self._place_ring()
        self.app.host.lift_card()

    def close(self, skipped: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        self._clear_ring()
        self._images.clear()
        try:
            self.app.host.close(notify=False)
        except Exception:                       # noqa: BLE001
            pass
        callback = getattr(self.app, "_on_wizard_done", None)
        if callable(callback):
            callback(bool(skipped))

    # ---------- 内容 ----------
    def _build(self, card: tk.Frame) -> None:
        self._images.clear()
        palette = self.app.palette
        step = self.steps[self.index]

        head = tk.Frame(card, bg=palette.surface)
        head.pack(fill="x", padx=CARD_PAD, pady=(18, 0))
        tk.Label(head, text=self._t("首次设置"), bg=palette.surface,
                 fg=palette.accent, font=(BASE_FONT, 9, "bold"),
                 anchor="w").pack(side="left")
        tk.Label(head, text=self._t("第 {n} / {total} 步", n=self.index + 1,
                                    total=len(self.steps)),
                 bg=palette.surface, fg=palette.text_dim,
                 font=(BASE_FONT, 9)).pack(side="left", padx=(8, 0))
        close_btn = tk.Label(head, text="✕", bg=palette.surface, fg=palette.text_dim,
                             font=(BASE_FONT, 11), cursor="hand2")
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.close(skipped=True))

        tk.Label(card, text=self._t(step["title"]), bg=palette.surface, fg=palette.text,
                 font=(BASE_FONT, 13, "bold"), anchor="w").pack(
            fill="x", padx=CARD_PAD, pady=(6, 4))
        tk.Label(card, text=self._body_text(step), bg=palette.surface,
                 fg=palette.text_dim, font=(BASE_FONT, 10), justify="left",
                 anchor="w", wraplength=CARD_WIDTH - 2 * CARD_PAD).pack(
            fill="x", padx=CARD_PAD)

        images = step.get("images") or []
        if images:
            self._build_images(card, images)

        buttons = tk.Frame(card, bg=palette.surface)
        buttons.pack(fill="x", padx=CARD_PAD, pady=(14, 18))
        last = self.index >= len(self.steps) - 1
        RoundButton(buttons, self._t("完成") if last else self._t("下一步"),
                    lambda: self._advance(1), palette, kind="primary", width=112,
                    height=34, radius=9, font=(BASE_FONT, 10, "bold"),
                    bg=palette.surface).pack(side="right")
        RoundButton(buttons, self._t("上一步"), lambda: self._advance(-1), palette,
                    kind="secondary", width=96, height=34, radius=9,
                    font=(BASE_FONT, 10), bg=palette.surface).pack(
            side="right", padx=(0, 8))
        RoundButton(buttons, self._t("跳过向导"), lambda: self.close(skipped=True),
                    palette, kind="ghost", width=104, height=34, radius=9,
                    font=(BASE_FONT, 10), bg=palette.surface).pack(side="left")

    def _body_text(self, step: dict) -> str:
        """正文：字符串直接翻；给了 msgid 片段列表就逐段翻再拼（换语言时才对得上）。"""
        body = step.get("body") or ""
        if isinstance(body, (list, tuple)):
            return " ".join(self._t(part) for part in body if part)
        return self._t(body)

    def _build_images(self, card: tk.Frame, spec: list[tuple[str, str]]) -> None:
        """教程截图行（OSC 那一步用 osc_guide 里的三张实机图）。"""
        palette = self.app.palette
        row = tk.Frame(card, bg=palette.surface)
        row.pack(fill="x", padx=CARD_PAD, pady=(12, 0))
        for name, caption in spec:
            column = tk.Frame(row, bg=palette.surface)
            column.pack(side="left", padx=(0, 14), anchor="n")
            path = asset_path(f"osc/{name}")
            image = _load(path) if path.is_file() else None
            if image is not None:
                self._images.append(image)
                tk.Label(column, image=image, bg=palette.surface, bd=0,
                         highlightthickness=0).pack()
            tk.Label(column, text=self._t(caption), bg=palette.surface,
                     fg=palette.text, font=(BASE_FONT, 9), justify="left",
                     anchor="w", wraplength=280).pack(fill="x", pady=(6, 0))

    # ---------- 步骤切换 ----------
    def _advance(self, delta: int) -> None:
        target = self.index + delta
        if target < 0:
            return
        if target >= len(self.steps):
            self.close(skipped=False)
            return
        self.index = target
        if target > 0:
            self.english_first = False      # 走过的第一步：之后跟界面语言走
        self.render()

    def _goto_tab(self) -> None:
        """切到这一步对应的页签，并把目标控件滚进视野。"""
        step = self.steps[self.index]
        tab = step.get("tab")
        if tab is not None:
            try:
                self.app._switch_tab(int(tab))
            except Exception as exc:            # noqa: BLE001
                log.info("向导切页失败：%s", exc)
        widget = self._resolve(step.get("anchor"))
        reveal = getattr(self.app, "_wizard_reveal", None)
        if widget is not None and callable(reveal):
            reveal(widget)

    # ---------- 红色高亮框 ----------
    @staticmethod
    def _resolve(anchor):
        return anchor() if callable(anchor) else anchor

    def _clear_ring(self) -> None:
        for frame in self._ring:
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self._ring = []

    def _place_ring(self) -> None:
        self._clear_ring()
        step = self.steps[self.index]
        widget = self._resolve(step.get("anchor"))
        if widget is None:
            return
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            root = self.app.root
            x = widget.winfo_rootx() - root.winfo_rootx() - RING_PAD
            y = widget.winfo_rooty() - root.winfo_rooty() - RING_PAD
            width = widget.winfo_width() + RING_PAD * 2
            height = widget.winfo_height() + RING_PAD * 2
        except tk.TclError:
            return
        colour = self.app.palette.danger          # 红色：一眼能看到「就是这一行」
        spots = [(x, y, width, RING_THICK),
                 (x, y + height - RING_THICK, width, RING_THICK),
                 (x, y, RING_THICK, height),
                 (x + width - RING_THICK, y, RING_THICK, height)]
        for left, top, w, h in spots:
            try:
                frame = tk.Frame(self.app.root, bg=colour)
                frame.place(x=left, y=top, width=w, height=h)
                frame.lift()
                self._ring.append(frame)
            except tk.TclError:
                continue


def osc_step_images() -> list[tuple[str, str]]:
    """OSC 那一步要显示的三张图 + 每张下面一句话。"""
    return [(name, caption) for name, _number, caption in STEPS]


def osc_step_body() -> list[str]:
    """OSC 那一步的正文：两段 msgid，交给向导在渲染时按当前语言翻译。"""
    return list(BODY_PARTS)
