"""日志页"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from ..i18n import tr
from ..paths import logs_dir
from ..theme import (
    BASE_FONT,
    IconButton,
    RoundButton,
)
from .common import (
    LOG_TAIL_LINES,
)

log = logging.getLogger("app")


class LogMixin:
    """日志页（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 日志页 ----------
    def _log_file(self) -> Path:
        return logs_dir() / "lcsay.log"

    def _build_log(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        head = ttk.Frame(parent)
        head.grid(row=0, column=0, sticky="we", pady=(0, 8))
        self.log_hint = ttk.Label(head, text="", style="Dim.TLabel")
        self.log_hint.pack(side="left")
        # 刷新 / 打开文件夹改成图标按钮：这两个动作一天点不了几次，占着一整条
        # 文字按钮反而把日志正文挤窄了；含义靠 hover 提示补足。
        IconButton(head, "refresh", lambda: self._refresh_log(force=True),
                   self.palette, size=30, bg=self.palette.bg,
                   tooltip=tr("刷新")).pack(side="right")
        IconButton(head, "folder", self._open_logs_dir, self.palette, size=30,
                   bg=self.palette.bg,
                   tooltip=tr("所在文件夹")).pack(side="right", padx=6)
        RoundButton(head, "打开日志", lambda: self._open(self._log_file()), self.palette,
                    kind="secondary", width=104, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="right", padx=6)

        box = tk.Frame(parent, bg=self.palette.surface, highlightthickness=1,
                       highlightbackground=self.palette.border)
        box.grid(row=1, column=0, sticky="nsew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.log_text = tk.Text(box, wrap="none", bd=0, highlightthickness=0,
                                padx=10, pady=8,
                                bg=self.palette.surface, fg=self.palette.text,
                                selectbackground=self.palette.border,
                                font=("Consolas", 10), state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        vbar = ttk.Scrollbar(box, orient="vertical", command=self.log_text.yview)
        vbar.grid(row=0, column=1, sticky="ns")
        hbar = ttk.Scrollbar(box, orient="horizontal", command=self.log_text.xview)
        hbar.grid(row=1, column=0, sticky="we")
        self.log_text.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)

        self._log_stamp = None
        self._log_last = 0.0
        self._refresh_log(force=True)

    def _open_logs_dir(self) -> None:
        self._open(logs_dir())

    def _refresh_log(self, force: bool = False) -> None:
        """把 lcsay.log 的尾巴倒进日志页。

        只在文件变了才重画（mtime+size 做戳），所以"自动刷新"开着也不吃 CPU；
        手动点刷新用 force=True 强制读一次。
        """
        path = self._log_file()
        stat = None
        try:
            stat = path.stat()
        except OSError:
            pass
        stamp = (stat.st_mtime_ns, stat.st_size) if stat is not None else None
        if not force and stamp is not None and stamp == getattr(self, "_log_stamp", None):
            self._log_last = time.time()
            return
        self._log_stamp = stamp
        self._log_last = time.time()

        if stat is None:
            body = (
                "还没有日志文件：" + str(path) + chr(10)
                + "（第一次写盘时创建；打包成窗口程序后日志也在这里）"
            )
            hint = f"日志文件：{path}（尚未创建）"
        else:
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raw = f"读取失败：{exc}"
            lines = raw.splitlines()
            tail = lines[-LOG_TAIL_LINES:]
            body = chr(10).join(tail)
            hint = f"{path} · 共 {len(lines)} 行 · 切到本页时自动刷新"
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", body)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")            # 永远跟随最新，不再给开关
        self.log_hint.configure(text=hint)
