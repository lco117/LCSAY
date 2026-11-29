"""开启 VRChat OSC 的图文教程。

三张实机截图并排显示，每张下面一句步骤：按 R 打开圆盘 → 「选项」→「OSC」→
把底部开关拨到「已开启」。这一段是给第一次配置的人看的，看完就关，
所以做成独立的模态窗口，而不是塞进设置页占常驻版面（设置页那一行只留一个入口按钮）。

图片按 1/2 子采样显示：原图各约 520 px，三张并排加间距装不进 1180 宽的窗口。
PhotoImage 必须挂在实例上（self._images），否则窗口一重绘就被 GC 掉变空白 ——
Tk 的图片不参与 Python 的引用计数以外的管理。
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from .i18n import tr
from .paths import asset_path
from .theme import BASE_FONT, RoundButton

#: (文件名, 序号, 说明)。图片和文案都在这里配，加入向导时直接复用。
STEPS: tuple[tuple[str, str, str], ...] = (
    ("1-menu.png", "1", "按 R 打开圆盘，点中间上方的「选项」"),
    ("2-options.png", "2", "在「选项」里点右侧的「OSC」"),
    ("3-osc.png", "3", "点底部开关，等到它变成「已开启」"),
)

_IMAGE_SCALE = 2          # 子采样倍数：528 / 2 = 264 px

#: 两段长文案提成常量：i18n 的 msgid 校验是拿正则扫源码里的 tr 调用，
#: 写在括号里跨行拼接会被截成半句，查不到译文。
SUBTITLE = "VRChat 的 Action Menu 默认按 R 打开；下面三步做完，游戏才会开始接收本程序发出的消息。"
FOOTER_HINT = "开好之后回到「输出」页：勾上「发送到 VRChat chatbox（OSC）」，端口保持 9000。"


def _load(path: Path) -> tk.PhotoImage | None:
    try:
        image = tk.PhotoImage(file=str(path))
    except Exception:
        return None
    return image.subsample(_IMAGE_SCALE) if _IMAGE_SCALE > 1 else image


class OscGuide:
    """模态图文教程窗口；show() 之后阻塞到用户关掉。"""

    def __init__(self, parent: tk.Misc, palette, title: str = "") -> None:
        self.parent = parent
        self.palette = palette
        self.title = title or tr("开启 VRChat 的 OSC")
        self._images: list[tk.PhotoImage] = []
        self._win: tk.Toplevel | None = None

    # ---------- 构建 ----------
    def show(self) -> None:
        palette = self.palette
        win = tk.Toplevel(self.parent)
        self._win = win
        win.withdraw()
        try:
            win.overrideredirect(True)
        except tk.TclError:
            pass
        win.configure(bg=palette.bg)

        card = tk.Frame(win, bg=palette.surface, highlightthickness=1,
                        highlightbackground=palette.border)
        card.pack(fill="both", expand=True)

        tk.Label(card, text=self.title, bg=palette.surface, fg=palette.text,
                 font=(BASE_FONT, 14, "bold"), anchor="w").pack(
            fill="x", padx=26, pady=(20, 6))
        tk.Label(card, text=tr(SUBTITLE),
                 bg=palette.surface, fg=palette.text_dim, font=(BASE_FONT, 10),
                 justify="left", anchor="w", wraplength=900).pack(fill="x", padx=26)

        row = tk.Frame(card, bg=palette.surface)
        row.pack(fill="both", expand=True, padx=20, pady=(16, 6))
        for index, (name, number, caption) in enumerate(STEPS):
            self._build_step(row, index, name, number, caption)

        footer = tk.Frame(card, bg=palette.surface)
        footer.pack(fill="x", padx=26, pady=(6, 20))
        tk.Label(footer, text=tr(FOOTER_HINT),
                 bg=palette.surface, fg=palette.text_dim, font=(BASE_FONT, 10),
                 justify="left", anchor="w", wraplength=780).pack(side="left")
        RoundButton(footer, tr("关闭"), self.close, palette, kind="primary",
                    width=104, height=34, font=(BASE_FONT, 10, "bold"),
                    bg=palette.surface).pack(side="right")

        win.bind("<Escape>", lambda _e: self.close())
        win.bind("<Button-1>", lambda _e: None)
        self._place_over_parent(win)
        win.deiconify()
        win.lift()
        try:
            win.transient(self.parent)
            win.focus_force()      # 无边框窗口不抢焦点的话 Esc 收不到
            win.grab_set()
        except tk.TclError:
            pass
        try:
            self.parent.wait_window(win)   # 模态：调用点后面的代码等关掉再跑
        except tk.TclError:
            pass

    def _build_step(self, parent: tk.Frame, index: int, name: str,
                    number: str, caption: str) -> None:
        palette = self.palette
        column = tk.Frame(parent, bg=palette.surface)
        column.grid(row=0, column=index, padx=10, sticky="n")

        path = asset_path(f"osc/{name}")
        image = _load(path) if path.is_file() else None
        if image is not None:
            self._images.append(image)
            tk.Label(column, image=image, bg=palette.surface,
                     bd=0, highlightthickness=0).pack()
        else:                       # 图丢了也别让整页崩掉，留一块占位
            box = tk.Frame(column, bg=palette.surface_alt, width=256, height=256,
                           highlightthickness=1, highlightbackground=palette.border)
            box.pack()
            box.pack_propagate(False)
            tk.Label(box, text=tr("图片缺失"), bg=palette.surface_alt,
                     fg=palette.text_dim, font=(BASE_FONT, 10)).pack(expand=True)

        head = tk.Frame(column, bg=palette.surface)
        head.pack(fill="x", pady=(10, 2))
        tk.Label(head, text=number, bg=palette.accent, fg=palette.accent_fg,
                 font=(BASE_FONT, 9, "bold"), width=3).pack(side="left")
        tk.Label(head, text=tr(caption), bg=palette.surface, fg=palette.text,
                 font=(BASE_FONT, 10), justify="left", anchor="w",
                 wraplength=236).pack(side="left", padx=(8, 0))

    def _place_over_parent(self, win: tk.Toplevel) -> None:
        win.update_idletasks()
        width, height = win.winfo_width(), win.winfo_height()
        try:
            px, py = self.parent.winfo_rootx(), self.parent.winfo_rooty()
            pw, ph = self.parent.winfo_width(), self.parent.winfo_height()
        except tk.TclError:
            px = py = 0
            pw, ph = self.parent.winfo_screenwidth(), self.parent.winfo_screenheight()
        x = max(8, px + max(0, (pw - width) // 2))
        y = max(8, py + max(0, (ph - height) // 3))
        win.geometry(f"+{x}+{y}")

    # ---------- 关闭 ----------
    def close(self) -> None:
        win, self._win = self._win, None
        self._images.clear()
        if win is None:
            return
        for step in (win.grab_release, win.destroy):
            try:
                step()
            except Exception:
                pass
