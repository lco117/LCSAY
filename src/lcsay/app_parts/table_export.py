"""字幕表格、搜索过滤与导出"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog

from ..export import get_exporter
from ..i18n import tr
from ..outputs import set_clipboard
from .common import (
    CHANNEL_LABELS,
    NL,
    TAB,
    _chatbox_badge,
    _clock,
    _row_detail,
    _row_matches,
)

log = logging.getLogger("app")


class TableMixin:
    """字幕表格、搜索过滤与导出（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    def _append_text(self, line: str) -> None:
        """兼容旧调用：一行文字按「译文 (原文)」拆开塞进表格。"""
        dst, _, src = (line or "").partition("  (")
        self._append_row({"dst": dst.strip(), "src": src.rstrip(")").strip()})

    def _insert_row(self, item: dict, index: int) -> str:
        """把一条记录画进表格；index 只用来打隔行底色。"""
        stt = item.get("stt_ms")
        tr_ms = item.get("translate_ms")      # 别叫 tr：那个名字是 i18n 的翻译函数
        tag = "even" if index % 2 == 0 else "odd"
        channel = str(item.get("channel") or "mic")
        row_id = self.table.insert("", "end", values=(
            _clock(item.get("ts")),
            CHANNEL_LABELS.get(channel, tr("麦克风")),
            # 屏幕文字是整块进来的，Treeview 一行放不下换行符：显示时折成 /，
            # 双击展开的详情里仍是原文
            (item.get("src") or "").replace(chr(10), " / "),
            item.get("dst") or "—",
            f"{int(stt)} ms" if stt else "—",
            f"{int(tr_ms)} ms" if tr_ms else "—",
            # 屏幕文字不走 chatbox，这一列对它没有意义
            "—" if channel != "mic" else _chatbox_badge(item.get("chatbox")),
        ), tags=(tag,))
        self._rows[row_id] = item
        return row_id

    def _search_query(self) -> str:
        var = getattr(self, "search_var", None)
        try:
            return (var.get() if var is not None else "").strip().lower()
        except tk.TclError:
            return ""

    def _append_row(self, item: dict) -> None:
        """新的一行：先记进 _items，再看是不是被搜索框过滤掉了。"""
        self._items = getattr(self, "_items", None) or []
        self._items.append(item)
        self._row_index = len(self._items)
        query = self._search_query()
        if not query or _row_matches(item, query):
            self.table.see(self._insert_row(item, self._row_index))
        self._update_table_hint()

    def _filter_rows(self) -> None:
        """按搜索框重建表格。只改显示，「共 N 条」始终报真实总数。"""
        if not hasattr(self, "table"):
            return
        self._hide_detail()
        for row in self.table.get_children():
            self.table.delete(row)
        self._rows = {}
        query = self._search_query()
        shown = 0
        for index, item in enumerate(getattr(self, "_items", []), 1):
            if query and not _row_matches(item, query):
                continue
            self._insert_row(item, index)
            shown += 1
        self._update_table_hint(shown)
        hint = getattr(self, "search_hint", None)
        if hint is not None:
            try:
                hint.configure(text=tr("匹配 {n} 条", n=shown) if query else "")
            except tk.TclError:
                pass

    def _update_table_hint(self, shown: int | None = None) -> None:
        label = getattr(self, "table_hint", None)
        if label is None:
            return
        total = len(getattr(self, "_items", []) or [])
        query = self._search_query()
        try:
            if query and shown is not None:
                label.configure(text=tr("共 {n} 条 · 显示 {m} 条", n=total, m=shown))
            else:
                label.configure(text=tr("共 {n} 条", n=total))
        except tk.TclError:
            pass

    def _visible_items(self) -> list[dict]:
        """当前表格里真正显示着的记录（导出 / 复制都用它）。"""
        rows = getattr(self, "_rows", {})
        return [rows[row] for row in self.table.get_children() if row in rows]

    def _on_copy_shortcut(self, _event=None):
        self._copy_selected()
        return "break"

    def _copy_selected(self) -> None:
        """复制选中的行：一行一句「原文<Tab>译文」，粘进聊天框就能用。"""
        rows = getattr(self, "_rows", {})
        items = [rows[row] for row in self.table.selection() if row in rows]
        if not items:
            focus = self.table.focus()
            if focus and focus in rows:
                items = [rows[focus]]
        if not items:
            self.status_label.configure(text=tr("先选中一行（Ctrl+C 复制选中行）"))
            return
        content = NL.join(
            (item.get("src") or "") + TAB + (item.get("dst") or "") for item in items)
        if set_clipboard(content):
            self.status_label.configure(
                text=tr("已复制 {n} 行（原文 / 译文）", n=len(items)))

    def _export_csv(self) -> None:
        self._export_with("csv")

    def _export_srt(self) -> None:
        self._export_with("srt")

    def _export_with(self, name: str) -> None:
        """按注册表里的导出格式导出（加新格式只要 `register_exporter`，这里不用动）。"""
        exporter = get_exporter(name)
        if exporter is not None:
            self._export_rows(exporter.name, exporter.suffix, exporter.filetypes,
                              exporter.render, exporter.encoding)

    def _export_rows(self, kind: str, suffix: str, filetypes, render,
                     encoding: str = "utf-8") -> None:
        """导出当前显示的行。CSV 走 UTF-8 BOM（Excel 双击不乱码），SRT 走纯 UTF-8。"""
        items = self._visible_items()
        if not items:
            self.status_label.configure(text=tr("表格是空的，没有可导出的内容"))
            return
        default = f"lcsay-{time.strftime('%Y%m%d-%H%M%S')}{suffix}"
        try:
            path = filedialog.asksaveasfilename(
                parent=self.root, title=tr("导出 {kind}", kind=kind.upper()),
                defaultextension=suffix, initialfile=default, filetypes=filetypes)
        except tk.TclError:
            return
        if not path:
            return
        try:
            with open(path, "w", encoding=encoding, newline="") as fh:
                fh.write(render(items))
        except OSError as exc:
            log.warning("导出 %s 失败：%s", kind, exc)
            self.status_label.configure(text=tr("导出失败：{err}", err=str(exc)))
            return
        self.status_label.configure(
            text=tr("已导出 {n} 行到 {name}", n=len(items), name=Path(path).name))

    # ---------- 行展开（表格行高固定、没有 wordwrap，所以展开到表格下方） ----------
    def _on_row_double_click(self, event) -> None:
        row_id = self.table.identify_row(event.y)
        if not row_id:
            return
        if getattr(self, "_detail_open", "") == row_id:
            self._hide_detail()
            return
        item = getattr(self, "_rows", {}).get(row_id)
        if item is not None:
            self._show_detail(row_id, item)

    def _show_detail(self, row_id: str, item: dict) -> None:
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", _row_detail(item))
        self.detail_text.configure(state="disabled")
        if not getattr(self, "_detail_open", ""):
            self.detail_box.pack(side="bottom", fill="x", pady=(8, 0),
                                 before=self.table_box)
        self.detail_box.update_idletasks()
        lines = 6
        try:
            got = self.detail_text.count("1.0", "end", "displaylines")
            lines = int(got[0] if isinstance(got, (tuple, list)) else got)
        except (tk.TclError, TypeError, ValueError):
            pass
        self.detail_text.configure(height=max(4, min(14, lines + 1)))
        self._detail_open = row_id
        self.table.selection_set(row_id)

    def _hide_detail(self) -> None:
        if getattr(self, "_detail_open", ""):
            self._detail_open = ""
            self.detail_box.pack_forget()

    def _clear_text(self) -> None:
        self.pairs = []
        self._row_index = 0
        self._items = []
        for row in self.table.get_children():
            self.table.delete(row)
        if hasattr(self, "_rows"):
            self._rows.clear()
        self._hide_detail()
        self.table_hint.configure(text="")
        if hasattr(self, "search_hint"):
            self.search_hint.configure(text="")

    def _copy_all(self) -> None:
        rows = [self.table.item(row, "values") for row in self.table.get_children()]
        if not rows:
            return
        content = NL.join(TAB.join(str(cell) for cell in row) for row in rows)
        if set_clipboard(content):
            self.status_label.configure(
                text=tr("已复制 {n} 行（TSV，可直接粘进表格）", n=len(rows)))
