"""主窗口内的浮层：确认框、输入框、向导卡片、OSC 教程、问号气泡全画在这里。

为什么不再开 Toplevel
----------------------
1. 主窗口是无边框窗口（`winhost` 用 WM_NCCALCSIZE 吃掉非客户区）。再叠 Toplevel 之后，
   切到别的窗口再切回来，Tk 会把输入抓取（grab）留在那个**看不见的**对话框上 ——
   主窗口看起来还在，但点任何地方都没反应。这一条踩过两次，表现就是「点了添加语言，
   切出去再回来，整个界面点不动」。
2. 下拉框的弹出列表本身就是个 Toplevel。界面上 Toplevel 一多，切窗口时重绘就会闪。

所以这里的原则很简单：**除了屏幕底部那条悬浮字幕，一切都画在主窗口里**。
浮层是一层 Frame（`place` 铺满主窗口）+ 一张卡片，不用 grab、不用独立窗口，
点空白处就等于取消 —— 想卡住界面都难。

键盘：Escape / Return 用 root 上的临时绑定（关掉浮层就 unbind），不依赖焦点在哪个控件上。
"""

from __future__ import annotations

import logging
import tkinter as tk

from .theme import BASE_FONT, _blend

log = logging.getLogger("overlay")


class OverlayHost:
    """一次只浮一个东西；`show()` 会自动收掉上一个。"""

    def __init__(self, app) -> None:
        self.app = app
        self.layer: tk.Frame | None = None
        self.card: tk.Frame | None = None
        self._binds: list[tuple[str, str]] = []
        self._on_escape = None
        self._on_return = None
        self._on_close = None
        self._keep_card_above_ring = False

    # ---------- 基本属性 ----------
    @property
    def root(self) -> tk.Misc:
        return self.app.root

    @property
    def palette(self):
        return self.app.palette

    def is_open(self) -> bool:
        """浮层是否还开着。向导没有铺底层（dim=False），所以看卡片而不是看 layer。"""
        try:
            return self.card is not None and self.card.winfo_exists()
        except tk.TclError:
            return False

    # ---------- 显示 ----------
    def show(self, build, *, width: int = 560, anchor: str = "center",
             dim: bool = True, escape=None, enter=None, on_close=None) -> tk.Frame:
        """开一层浮层。

        build(card) 往卡片里画内容；escape/enter 是按键回调（None = 不响应）；
        on_close 在浮层被收掉时调用（无论怎么收的）。
        """
        self.close(notify=False)
        p = self.palette
        # dim=True（对话框 / 教程）：铺一层不透明底，把底下的界面整个盖住，
        #   点空白处 = 取消，也不会误点到被挡住的控件。
        # dim=False（向导卡片）：不铺底，卡片直接贴在主窗口上 —— 底下的界面照常
        #   可见可点，向导只是浮在底部讲这一步。铺了底会把整页涂黑（踩过）。
        layer: tk.Frame | None = None
        parent: tk.Misc = self.root
        if dim:
            # 压暗而不是涂黑：跟窗口底色混一半黑，深色主题下仍能看出「后面是界面」
            layer = tk.Frame(self.root, bg=_blend(p.bg, "#000000", 0.5),
                             bd=0, highlightthickness=0)
            layer.place(x=0, y=0, relwidth=1, relheight=1)
            layer.lift()
            parent = layer
        card = tk.Frame(parent, bg=p.surface, highlightthickness=1,
                        highlightbackground=p.border)
        self.layer, self.card = layer, card
        self._on_close = on_close
        self._on_escape = escape
        self._on_return = enter
        try:
            build(card)
        except Exception as exc:                # noqa: BLE001
            log.warning("浮层内容构建失败：%s", exc, exc_info=True)
        self.place_card(width, anchor)
        if dim and layer is not None:
            # 顶栏（图标 + 标题 + 三个按钮）留在浮层上面：窗口身份看得见，
            # 用户一眼就知道这个对话框是**这个窗口**里的，不是又冒出来一个窗口。
            bar = getattr(getattr(self.app, "chrome", None), "bar", None)
            if bar is not None:
                try:
                    bar.lift()
                except tk.TclError:
                    pass
            self.lift_card()
            # 点卡片外面 = 取消（没有 grab，也照样点不到底下的控件）
            layer.bind("<Button-1>", lambda _e: self._fire(self._on_escape))
        self._bind("<Escape>", lambda _e: self._fire(self._on_escape))
        self._bind("<Return>", lambda _e: self._fire(self._on_return))
        return card

    def place_card(self, width: int | None = None, anchor: str = "center") -> None:
        card = self.card
        if card is None:
            return
        try:
            card.update_idletasks()
        except tk.TclError:
            return
        width = int(width or card.winfo_reqwidth())
        if anchor == "bottom":
            card.place(relx=0.5, rely=1.0, y=-34, anchor="s", width=width)
        elif anchor == "top":
            # 挂在顶栏下面：要框的那块在页面底部时，卡片压在上面才不挡它
            chrome = getattr(self.app, "chrome", None)
            bar = int(getattr(chrome, "height", 0) or 0)
            card.place(relx=0.5, rely=0.0, y=bar + 14, anchor="n", width=width)
        else:
            # 视觉居中：客户区里还要算上顶栏那一条，否则卡片会偏低半个顶栏
            chrome = getattr(self.app, "chrome", None)
            bar = int(getattr(chrome, "height", 0) or 0)
            card.place(relx=0.5, rely=0.5, y=bar // 2, anchor="center", width=width)
        card.lift()

    def place_card_at(self, y: int, width: int | None = None) -> None:
        """把卡片摆到窗口里的某个 y（顶边对齐）。向导用它把卡片贴到红框下面。"""
        card = self.card
        if card is None:
            return
        try:
            card.update_idletasks()
        except tk.TclError:
            return
        width = int(width or card.winfo_reqwidth())
        # rely 必须显式归零：上一次贴底时留的 rely=1 会跟 y 相加，卡片直接飞出屏幕
        card.place(relx=0.5, rely=0.0, y=max(0, int(y)), anchor="n", width=width)
        card.lift()

    def lift_card(self) -> None:
        if self.card is not None:
            try:
                self.card.lift()
            except tk.TclError:
                pass

    # ---------- 关闭 ----------
    def _fire(self, callback) -> None:
        if callable(callback):
            try:
                callback()
            except Exception as exc:            # noqa: BLE001
                log.info("浮层回调失败：%s", exc)

    def close(self, notify: bool = True) -> None:
        for seq, funcid in self._binds:
            try:
                self.root.unbind(seq, funcid)
            except Exception:                   # noqa: BLE001
                pass
        self._binds = []
        layer, self.layer = self.layer, None
        card, self.card = self.card, None
        callback, self._on_close = self._on_close, None
        self._on_escape = None
        self._on_return = None
        # 卡片和铺底层都要显式销毁：dim=False（向导）时没有 layer，
        # 只删 layer 会把上一张卡片留在窗口里（踩过：两步的卡片叠在一起）
        for widget in (card, layer):
            if widget is None:
                continue
            try:
                widget.destroy()
            except tk.TclError:
                pass
        if notify and callable(callback):
            try:
                callback()
            except Exception as exc:            # noqa: BLE001
                log.info("浮层关闭回调失败：%s", exc)

    # ---------- 内部 ----------
    def _bind(self, sequence: str, handler) -> None:
        try:
            funcid = self.root.bind(sequence, handler, add="+")
            self._binds.append((sequence, funcid))
        except tk.TclError:
            pass


def card_title(card: tk.Frame, palette, text: str, *, wrap: int | None = None) -> None:
    """浮层卡片的标题（对话框、教程共用一套排版）。"""
    label = tk.Label(card, text=text, bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 13, "bold"), anchor="w")
    if wrap:
        label.configure(wraplength=wrap, justify="left")
    label.pack(fill="x", padx=26, pady=(20, 8))


def card_text(card: tk.Frame, palette, text: str, *, wrap: int = 520,
              dim: bool = True) -> tk.Label:
    label = tk.Label(card, text=text, bg=palette.surface,
                     fg=palette.text_dim if dim else palette.text,
                     font=(BASE_FONT, 10), justify="left", anchor="w",
                     wraplength=wrap)
    label.pack(fill="x", padx=26)
    return label
