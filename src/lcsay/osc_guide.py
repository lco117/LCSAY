"""开启 VRChat OSC 的图文教程。

三张实机截图并排显示，每张下面一句步骤：按 R 打开圆盘 → 「选项」→「OSC」→
把底部开关拨到「已开启」。这一段是给第一次配置的人看的，看完就关，
所以做成独立的模态窗口，而不是塞进设置页占常驻版面（设置页那一行只留一个入口按钮）。

图片按 1/2 子采样显示：原图各约 520 px，三张并排加间距装不进 1180 宽的窗口。
PhotoImage 必须挂在实例上（self._images），否则窗口一重绘就被 GC 掉变空白 ——
Tk 的图片不参与 Python 的引用计数以外的管理。

渲染位置：**主窗口内的浮层**（`OverlayHost`），不是独立 Toplevel。以前是模态
Toplevel + grab_set，切到别的窗口再回来，抓取会留在那个看不见的窗口上，
整个界面就点不动了。
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from .i18n import tr
from .overlay_ui import card_text, card_title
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

#: 向导那一步的正文由这两段拼起来。存的是 **msgid**（中文原文），渲染时才翻译 ——
#: 否则换成别的界面语言后，这段文字还是第一次拼出来的那个语种。
BODY_PARTS = (SUBTITLE, FOOTER_HINT)


def _load(path: Path) -> tk.PhotoImage | None:
    try:
        image = tk.PhotoImage(file=str(path))
    except Exception:  # noqa: BLE001
        return None
    return image.subsample(_IMAGE_SCALE) if _IMAGE_SCALE > 1 else image


class OscGuide:
    """三张实机截图 + 一句一步的说明，画在主窗口里。"""

    def __init__(self, app) -> None:
        self.app = app
        self._images: list[tk.PhotoImage] = []

    def show(self) -> None:
        self._images.clear()
        self.app.host.show(self._build, width=960, anchor="center", dim=True,
                           escape=self.close)

    def close(self) -> None:
        try:
            self.app.host.close()
        except Exception:                       # noqa: BLE001
            pass

    def _build(self, card: tk.Frame) -> None:
        palette = self.app.palette
        card_title(card, palette, tr("开启 VRChat 的 OSC"))
        card_text(card, palette, tr(SUBTITLE), wrap=880)

        row = tk.Frame(card, bg=palette.surface)
        row.pack(fill="both", expand=True, padx=20, pady=(16, 6))
        for index, (name, number, caption) in enumerate(STEPS):
            self._build_step(row, index, name, number, caption)

        footer = tk.Frame(card, bg=palette.surface)
        footer.pack(fill="x", padx=26, pady=(6, 20))
        tk.Label(footer, text=tr(FOOTER_HINT), bg=palette.surface,
                 fg=palette.text_dim, font=(BASE_FONT, 10), justify="left",
                 anchor="w", wraplength=760).pack(side="left")
        RoundButton(footer, tr("关闭"), self.close, palette, kind="primary",
                    width=104, height=34, font=(BASE_FONT, 10, "bold"),
                    bg=palette.surface).pack(side="right")

    def _build_step(self, parent: tk.Frame, index: int, name: str,
                    number: str, caption: str) -> None:
        palette = self.app.palette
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
