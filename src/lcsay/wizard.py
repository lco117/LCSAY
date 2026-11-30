"""首次运行向导：八步把最容易走错的地方串一遍，全部画在主窗口里。

为什么要有：第一次打开时满屏都是设置项 —— 界面语言在哪、VRChat 那边要先开 OSC、
麦克风选哪支、常开监听还是按热键、目标语言是哪个，任何一项没设对，表现都是
「按了没反应」。光靠问号气泡解释不完，所以第一次进来就走一遍。
后面三步（统计、底部悬浮条、热键）是「用过之后才会想去调」的三处：把它们也放进来，
用户第一次就知道用量存在本地、悬浮条在输出页最下面能整条关掉、热键可以自己录一个。

形态是一张**浮在主窗口底部的卡片**（`OverlayHost`，不是独立窗口、不是模态）：
每一步都真的把页签切过去、用红框把目标控件圈出来，用户看到的是「这一步就在讲这一行」。
模态窗口会把要指的控件挡住，而且多一个 Toplevel 就多一份切窗口后抓取跑偏的风险。

语言策略：卡片文字永远跟**当前界面语言**走（界面语言默认就是英文）。用户在第一步
换成别的语言时，`_apply_theme` 会重建界面，App 再调一次 `render()`，整张卡片连同
后面的步骤立刻跟着变 —— 不需要为第一步单独锁语种。
"""

from __future__ import annotations

import logging
import tkinter as tk

from .i18n import tr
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
        self._images: list[tk.PhotoImage] = []
        self._ring: list[tk.Frame] = []
        self._ring_box: tuple[int, int, int, int] | None = None
        self._card_side = "bottom"          # 卡片贴着哪一头：bottom / top
        self._closed = False

    # ---------- 文案 ----------
    def _t(self, text: str, **kw) -> str:
        """永远用当前界面语言。换语言时 App 会重建界面并让本卡片重画。"""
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
        self._card_side = "bottom"
        try:
            # 卡片刚 place 上去，winfo_height 还是 1：不等这一拍就量不准挡多高，
            # 滚动定位会当它不存在，红框随后被真身盖住
            self.app.root.update_idletasks()
        except tk.TclError:
            pass
        self._goto_tab()
        self._draw_ring()
        self.app.host.lift_card()

    def _draw_ring(self, attempt: int = 0) -> None:
        """画红框：画不出来（刚切页签，控件还没真 map）就等一拍再试。

        「上一步 / 下一步」是切页签 + 重建卡片两步，目标控件这时候可能还停在
        「存在但没 map」的状态：量到的是 1×1，红框要么画在角落要么干脆没有。
        所以这里给几次重试，而不是一次量不准就拉倒。
        """
        if self._closed:                        # 重试还没跑，向导已经被关掉了
            return
        self._place_ring()
        if self._ring_box is None and attempt < 4:
            try:
                self.app.root.after(25, lambda: self._draw_ring(attempt + 1))
            except tk.TclError:
                pass
            return
        if self._hug_card():
            return
        if self._ring_covered():
            self._flip_card()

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
        self.render()

    def _goto_tab(self) -> None:
        """切到这一步对应的页签，并把目标控件滚进视野。"""
        step = self.steps[self.index]
        tab = step.get("tab")
        if tab is not None:
            try:
                # 名字优先：分页数量一变，硬编码的数字就会把用户送到错误的页
                if isinstance(tab, str):
                    self.app._switch_tab(self.app._tab_index(tab))
                else:
                    self.app._switch_tab(int(tab))
            except Exception as exc:            # noqa: BLE001
                log.info("向导切页失败：%s", exc)
        widgets = self._widgets(self._resolve(step.get("anchor")))
        reveal = getattr(self.app, "_wizard_reveal", None)
        if widgets and callable(reveal):
            # 卡片压在哪一头，滚动就给它留出那一头（否则红框看不见）
            reveal(widgets, bottom_margin=self._card_margin(),
                   top_margin=self._card_reserve())
            try:
                self.app.root.update_idletasks()   # 让红框按滚动后的位置落点
            except tk.TclError:
                pass

    def _card_height(self) -> int:
        card = getattr(getattr(self.app, "host", None), "card", None)
        if card is None:
            return 0
        try:
            if not card.winfo_exists():
                return 0
            return int(card.winfo_height())
        except (tk.TclError, ValueError):
            return 0

    def _card_margin(self) -> int:
        """卡片压在窗口底部时占的高度：滚动定位要把它让出来。"""
        if getattr(self, "_card_side", "bottom") != "bottom":
            return 0
        # 卡片本身就摆在距底 34 px：这里多留的余量越小，红框就越贴着卡片，
        # 用户的视线不用在「框里的控件」和「下面的说明」之间跳。
        return self._card_height() + 20

    def _card_reserve(self) -> int:
        """卡片挪到顶部时占的高度（顶栏 + 外边距）。"""
        if getattr(self, "_card_side", "bottom") != "top":
            return 0
        return self._card_height() + 24

    # ---------- 卡片压住红框时换边 ----------
    def _ring_covered(self) -> bool:
        """红框和卡片有没有重叠（重叠 = 这一步讲的东西被挡住了）。"""
        box = getattr(self, "_ring_box", None)
        card = getattr(getattr(self.app, "host", None), "card", None)
        if not box or card is None:
            return False
        try:
            if not card.winfo_exists():
                return False
            root = self.app.root
            card_box = (card.winfo_rootx() - root.winfo_rootx(),
                        card.winfo_rooty() - root.winfo_rooty(),
                        card.winfo_width(), card.winfo_height())
        except tk.TclError:
            return False
        x, y, w, h = box
        cx, cy, cw, ch = card_box
        overlap_x = min(x + w, cx + cw) - max(x, cx)
        overlap_y = min(y + h, cy + ch) - max(y, cy)
        return overlap_x > 0 and overlap_y > 0

    def _hug_card(self) -> bool:
        """把卡片挪到红框正下方（离 12 px）：红框在上面、说明紧跟下面，眼睛不用来回找。

        页面内容很短时（图像识别页就一个开关），卡片贴窗口底部会离红框几百像素远，
        看起来像在讲别的东西。放不下就返回 False，走原来的「贴底 / 翻顶」逻辑。
        """
        box = getattr(self, "_ring_box", None)
        place_at = getattr(getattr(self.app, "host", None), "place_card_at", None)
        if not box or not callable(place_at):
            return False
        try:
            root = self.app.root
            ring_bottom = box[1] + box[3]
            height = self._card_height() or 240
            if ring_bottom + 12 + height > root.winfo_height() - 8:
                return False
            place_at(ring_bottom + 12, CARD_WIDTH)
            root.update_idletasks()
        except tk.TclError:
            return False
        self._card_side = "bottom"
        return True

    def _flip_card(self) -> None:
        """把卡片挪到窗口顶部再画一遍。

        统计页那一整块（标题 + 八张卡片 + 两张图 + 底部汇总）比「底部卡片让出来的
        空间」还高，卡片放下面必然压住红框的下半截。挪到顶部只盖住顶栏下面那块
        空白，红框就完整了。两头都压住（窗口极矮）时退回底部，不来回跳。
        """
        self._card_side = "top"
        try:
            self.app.host.place_card(CARD_WIDTH, "top")
            self.app.root.update_idletasks()
        except tk.TclError:
            self._card_side = "bottom"
            return
        self._goto_tab()
        self._place_ring()
        if self._ring_covered():
            self._card_side = "bottom"
            try:
                self.app.host.place_card(CARD_WIDTH, "bottom")
                self.app.root.update_idletasks()
            except tk.TclError:
                return
            self._goto_tab()
            self._place_ring()

    # ---------- 红色高亮框 ----------
    @staticmethod
    def _resolve(anchor):
        return anchor() if callable(anchor) else anchor

    @staticmethod
    def _widgets(anchor) -> list:
        """一步的 anchor 可以是一个控件，也可以是一组。

        一组的时候红框画它们的并集：统计页那种「卡片 + 两张图 + 底部一行」的
        区域只框住其中一块，用户会以为向导只讲那一块。
        """
        if anchor is None:
            return []
        if isinstance(anchor, (list, tuple, set)):
            return [item for item in anchor if item is not None]
        return [anchor]

    def _clear_ring(self) -> None:
        for frame in self._ring:
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self._ring = []

    def _place_ring(self) -> None:
        self._clear_ring()
        self._ring_box = None
        step = self.steps[self.index]
        widgets = self._widgets(self._resolve(step.get("anchor")))
        if not widgets:
            return
        try:
            root = self.app.root
            root.update_idletasks()          # 刚切完页签：先把几何算出来
            boxes = []
            for widget in widgets:
                if not widget.winfo_exists() or not widget.winfo_ismapped():
                    continue
                boxes.append((widget.winfo_rootx() - root.winfo_rootx(),
                              widget.winfo_rooty() - root.winfo_rooty(),
                              widget.winfo_width(), widget.winfo_height()))
        except tk.TclError:
            return
        if not boxes:
            return
        # 并集：这一步讲的是「这一整块」，不是其中某一行
        box_left = min(box[0] for box in boxes)
        box_top = min(box[1] for box in boxes)
        box_right = max(box[0] + box[2] for box in boxes)
        box_bottom = max(box[1] + box[3] for box in boxes)
        x = box_left - RING_PAD
        y = box_top - RING_PAD
        width = box_right - box_left + RING_PAD * 2
        height = box_bottom - box_top + RING_PAD * 2
        self._ring_box = (x, y, width, height)
        colour = self.app.palette.danger          # 红色：一眼能看到「就是这一块」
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
