"""首次运行向导：五步把最容易走错的地方串一遍。

为什么要有：这个程序第一次打开时是一片设置页 —— 界面语言在哪、VRChat 那边要
先开 OSC、麦克风选哪支、常开监听还是按热键、目标语言是哪个，任何一项没设对，
表现都是「按了没反应」。光靠问号气泡解释不完，所以第一次进来就走一遍。

形态是一张**浮在主窗口底部的卡片**（不是模态对话框）：每一步都真的把页签切过去、
把目标控件圈出来，用户看到的是「这一步就在讲这一行」。模态窗口会把界面挡住，
反而看不见在讲哪里。

卡片活得比主题重建久：用户在第一步改界面语言时 `_apply_theme` 会重建整个界面，
所以这里提供 `refresh()`，由 App 在重建后调用 —— 卡片本身不重建，只重画内容。
"""

from __future__ import annotations

import logging
import tkinter as tk

from .i18n import tr
from .osc_guide import STEPS, _load, SUBTITLE
from .paths import asset_path
from .theme import BASE_FONT, RoundButton

log = logging.getLogger("wizard")

CARD_WIDTH = 940
CARD_PAD = 26
#: 圈住目标控件的方框（用 4 条细 Frame 拼，避免再开一个 Toplevel 去抢焦点）
RING_PAD = 5
RING_THICK = 2


class FirstRunWizard:
    """step 列表由 App 给：{title, body, tab, anchor, images}。"""

    def __init__(self, app, steps: list[dict]) -> None:
        self.app = app
        self.steps = steps or []
        self.index = 0
        self.win: tk.Toplevel | None = None
        self._images: list[tk.PhotoImage] = []
        self._ring: list[tk.Frame] = []
        self._closed = False
        self._pos_job = None
        self._placing = False
        self._bind_id = None

    # ---------- 对外 ----------
    def show(self) -> None:
        if self.win is not None or not self.steps:
            return
        self._build()
        self._goto(0)

    def refresh(self) -> None:
        """主题/语言重建之后重画内容（卡片本身不销毁）。"""
        if self.win is None:
            return
        self._rebuild_body()
        self._goto(self.index)

    def close(self, skipped: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        if self._pos_job is not None:
            try:
                self.app.root.after_cancel(self._pos_job)
            except Exception:                   # noqa: BLE001
                pass
            self._pos_job = None
        self._clear_ring()
        if self._bind_id is not None:
            try:
                self.app.root.unbind("<Configure>", self._bind_id)
            except Exception:                   # noqa: BLE001
                pass
            self._bind_id = None
        win, self.win = self.win, None
        self._images.clear()
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        callback = getattr(self.app, "_on_wizard_done", None)
        if callable(callback):
            callback(bool(skipped))

    # ---------- 构建 ----------
    def _build(self) -> None:
        palette = self.app.palette
        win = tk.Toplevel(self.app.root)
        self.win = win
        win.withdraw()
        try:
            win.overrideredirect(True)
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.configure(bg=palette.bg)

        self.card = tk.Frame(win, bg=palette.surface, highlightthickness=1,
                             highlightbackground=palette.accent)
        self.card.pack(fill="both", expand=True)
        self.body = tk.Frame(self.card, bg=palette.surface)
        self.body.pack(fill="both", expand=True)
        self._rebuild_body()
        win.bind("<Escape>", lambda _e: self.close(skipped=True))
        self._bind_id = self.app.root.bind("<Configure>", self._on_root_configure,
                                           add="+")

    def _rebuild_body(self) -> None:
        """（重）画卡片内容：标题、正文、可选的教程截图、按钮行。"""
        palette = self.app.palette
        for child in list(self.body.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        self._images.clear()
        step = self.steps[self.index]

        head = tk.Frame(self.body, bg=palette.surface)
        head.pack(fill="x", padx=CARD_PAD, pady=(18, 0))
        tk.Label(head, text=tr("首次设置"), bg=palette.surface, fg=palette.accent,
                 font=(BASE_FONT, 9, "bold"), anchor="w").pack(side="left")
        tk.Label(head, text=tr("第 {n} / {total} 步", n=self.index + 1,
                               total=len(self.steps)),
                 bg=palette.surface, fg=palette.text_dim,
                 font=(BASE_FONT, 9)).pack(side="left", padx=(8, 0))
        close_btn = tk.Label(head, text="✕", bg=palette.surface, fg=palette.text_dim,
                             font=(BASE_FONT, 11), cursor="hand2")
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.close(skipped=True))

        tk.Label(self.body, text=tr(step["title"]), bg=palette.surface, fg=palette.text,
                 font=(BASE_FONT, 13, "bold"), anchor="w").pack(
            fill="x", padx=CARD_PAD, pady=(6, 4))
        tk.Label(self.body, text=tr(step["body"]), bg=palette.surface,
                 fg=palette.text_dim, font=(BASE_FONT, 10), justify="left",
                 anchor="w", wraplength=CARD_WIDTH - 2 * CARD_PAD).pack(
            fill="x", padx=CARD_PAD)

        images = step.get("images") or []
        if images:
            self._build_images(images)

        buttons = tk.Frame(self.body, bg=palette.surface)
        buttons.pack(fill="x", padx=CARD_PAD, pady=(14, 18))
        last = self.index >= len(self.steps) - 1
        RoundButton(buttons, tr("完成") if last else tr("下一步"),
                    lambda: self._advance(1), palette, kind="primary", width=112,
                    height=34, radius=9, font=(BASE_FONT, 10, "bold"),
                    bg=palette.surface).pack(side="right")
        RoundButton(buttons, tr("上一步"), lambda: self._advance(-1), palette,
                    kind="secondary", width=96, height=34, radius=9,
                    font=(BASE_FONT, 10), bg=palette.surface).pack(
            side="right", padx=(0, 8))
        RoundButton(buttons, tr("跳过向导"), lambda: self.close(skipped=True),
                    palette, kind="ghost", width=104, height=34, radius=9,
                    font=(BASE_FONT, 10), bg=palette.surface).pack(side="left")

    def _build_images(self, spec: list[tuple[str, str]]) -> None:
        """教程截图行（OSC 那一步用 osc_guide 里的三张实机图）。"""
        palette = self.app.palette
        row = tk.Frame(self.body, bg=palette.surface)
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
            tk.Label(column, text=tr(caption), bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 9), justify="left", anchor="w",
                     wraplength=280).pack(fill="x", pady=(6, 0))

    # ---------- 步骤切换 ----------
    def _advance(self, delta: int) -> None:
        target = self.index + delta
        if target < 0:
            return
        if target >= len(self.steps):
            self.close(skipped=False)
            return
        self.index = target            # 先改 index，再重画 —— 反了会重画上一步
        self._rebuild_body()           # 标题/按钮/图片都跟着步骤换
        self._goto(target)

    def _goto(self, index: int) -> None:
        if not self.steps:
            return
        self.index = min(max(0, index), len(self.steps) - 1)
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
            reveal(widget)                       # 页面能滚：先把目标滚到看得见的地方
        if self.win is None:
            return
        self._place_card()
        self._place_ring(widget)

    # ---------- 定位 ----------
    def _on_root_configure(self, event=None) -> None:
        """主窗口动了就跟着动。

        两道闸必须有：`bind("<Configure>")` 挂在 root 上，**任何子控件**改尺寸都会
        冒泡上来；而放卡片、画圈本身又会触发新的 Configure —— 不拦的话就是
        「摆位置 → 触发事件 → 再摆位置」的无限递归（实测直接把主线程转死）。
        所以：只认顶层窗口自己的事件，而且合并成一次 after 去摆。
        """
        if event is not None and getattr(event, "widget", None) is not self.app.root:
            return
        if self.win is None or self._pos_job is not None:
            return
        try:
            self._pos_job = self.app.root.after(80, self._reposition)
        except tk.TclError:
            self._pos_job = None

    def _reposition(self) -> None:
        self._pos_job = None
        if self.win is None or not self.steps:
            return
        self._place_card()
        self._place_ring(self._resolve(self.steps[self.index].get("anchor")))

    def _place_card(self) -> None:
        win = self.win
        if win is None or self._placing:
            return
        self._placing = True
        try:
            win.update_idletasks()
            height = win.winfo_reqheight()
            width = max(600, min(CARD_WIDTH, self.app.root.winfo_width() - 40))
            x = self.app.root.winfo_rootx() + (self.app.root.winfo_width() - width) // 2
            y = (self.app.root.winfo_rooty() + self.app.root.winfo_height()
                 - height - 34)
            win.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
            win.deiconify()
            win.lift()
        except tk.TclError:
            pass
        finally:
            self._placing = False

    # ---------- 高亮圈 ----------
    @staticmethod
    def _resolve(anchor):
        return anchor() if callable(anchor) else anchor

    def _highlight(self, anchor) -> None:
        self._place_ring(anchor)

    def _clear_ring(self) -> None:
        for frame in self._ring:
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self._ring = []

    def _place_ring(self, anchor) -> None:
        self._clear_ring()
        widget = anchor() if callable(anchor) else anchor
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
        colour = self.app.palette.accent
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


def osc_step_body() -> str:
    """OSC 那一步的正文：沿用 osc_guide 里已经翻译过的那两段长文案。"""
    tail = tr("开好之后回到「输出」页：勾上「发送到 VRChat chatbox（OSC）」，端口保持 9000。")
    return f"{tr(SUBTITLE)} {tail}"
