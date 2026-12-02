"""app 各块共用的常量与纯函数（不依赖 LCSAYApp 实例）。

纯数据与纯函数已搬到 `lcsay.ui_common`（Qt 版也用）；这里只留 Tk 专用的两个控件，
其余名字原样转出，旧的 `from .common import ...` 不用改。
"""

from __future__ import annotations

from tkinter import ttk

from ..i18n import tr
from ..ui_common import *  # noqa: F403
from ..ui_common import (  # noqa: F401  （带下划线的名字 * 不会导出）
    _OVERLAY_HOLD_S,
    STATUS_ERROR_WORDS,
    STATUS_WARN_WORDS,
    _chatbox_badge,
    _clock,
    _mix,
    _row_detail,
    _row_matches,
    _rows_to_csv,
    _rows_to_srt,
    _srt_stamp,
)


class StatusLabel(ttk.Label):
    """底部状态栏：字体跟原来一样，颜色按内容自动分「普通 / 警告 / 错误」。

    调用点太多（`self.status_label.configure(text=...)` 四十多处），逐个改成带
    level 参数的写法既啰嗦又容易漏；这里在控件上判一次，到处都不用动。
    需要强制档位时传 `style=` 或走 `app._flash_status(text, level)`。
    """

    def __init__(self, master, **kw) -> None:
        kw.setdefault("style", "Status.TLabel")
        super().__init__(master, **kw)

    @staticmethod
    def _style_for(text: str) -> str:
        if any(word in text for word in STATUS_ERROR_WORDS):
            return "StatusError.TLabel"
        if any(word in text for word in STATUS_WARN_WORDS):
            return "StatusWarn.TLabel"
        return "Status.TLabel"

    def configure(self, cnf=None, **kw):
        text = kw.get("text")
        if text is not None and "style" not in kw:
            kw["style"] = self._style_for(str(text))
        return super().configure(cnf, **kw)

    config = configure


class _TrLabel:
    """给会动态改文案的 Label 套一层：之后任何 configure(text=…) 都过 tr()。

    为什么不在每个调用点写 tr()：状态栏有十几处 `configure(text="…")`，
    而且还会被 engine 事件直接写。包一层之后新增文案自动走翻译，漏不了。
    """

    def __init__(self, widget) -> None:
        self._widget = widget

    def configure(self, **kw):
        text = kw.get("text")
        if isinstance(text, str) and text:
            kw["text"] = tr(text)
        return self._widget.configure(**kw)

    def __getattr__(self, name):
        return getattr(self._widget, name)


