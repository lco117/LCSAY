"""更新提示的界面零件：更新说明摘要、简易 markdown、进度条、「更新内容」对话框。

纯函数（`plain_summary` / `parse_blocks` / `inline_segments`）不碰 Tk，可以直接单测；
`ProgressBar` 与 `ChangelogDialog` 只负责画。release 说明来自网络，所以一律当**纯文本**
渲染到 `tk.Text`：没有 HTML、没有超链接执行，最多把 `[文字](url)` 显示成「文字」。
"""

from __future__ import annotations

import re
import tkinter as tk
import webbrowser
from collections.abc import Callable
from tkinter import ttk

from .i18n import tr
from .theme import BASE_FONT, Palette, RoundButton
from .update import ReleaseNote

_FENCE = re.compile(r"^\s*```")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")
_INLINE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\))")
_LINK = re.compile(r"\[([^\]]+)\]\([^)\s]+\)")


def strip_inline(text: str) -> str:
    """去掉 markdown 行内标记，只留文字。"""
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def version_arrow(current: str, target: str) -> str:
    """「1.1.0 → 1.2.0」：两边都去掉 v 前缀，所有地方显示一致。"""
    return f"{str(current).lstrip('vV')} → {str(target).lstrip('vV')}"


#: 只读文本框里仍然放行的按键：复制/全选/插入键复制，以及翻页滚动用的导航键。
_READONLY_NAV_KEYS = frozenset({"Up", "Down", "Left", "Right", "Prior", "Next", "Home", "End"})


def readonly_key_blocked(state: int, keysym: str) -> bool:
    """只读文本框要不要吞掉这次按键（True = 吞掉）。

    以前是「只要按着 Ctrl 就放行」，结果 Ctrl+V / Ctrl+X / Ctrl+Z 照样改得动内容。
    现在只放行 Ctrl+C、Ctrl+A、Ctrl+Insert（复制）和导航键，其余一律吞掉。
    """
    ctrl = bool(int(state) & 0x4)
    key = (keysym or "").lower()
    if keysym in _READONLY_NAV_KEYS:
        return False
    return not (ctrl and key in ("c", "a", "insert"))


def plain_summary(markdown: str, limit: int = 110) -> str:
    """取更新说明的第一段正文（跳过标题、表格、代码块），去掉标记，截断到 limit 字。"""
    in_code = False
    paragraph: list[str] = []
    for raw in (markdown or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not line:
            if paragraph:
                break
            continue
        if _HEADING.match(line) or line.startswith("|") or line.startswith("---"):
            if paragraph:
                break
            continue
        if line.startswith(">"):
            line = line.lstrip("> ").strip()
            if not line:
                continue
        bullet = _BULLET.match(line)
        if bullet:
            line = bullet.group(2)
        paragraph.append(line)
        if bullet:
            break                       # 说明直接以列表开头：取第一条
    text = strip_inline(" ".join(paragraph))
    if len(text) > limit:
        text = text[:limit].rstrip("，,、；; ") + "…"
    return text


def inline_segments(text: str) -> list[tuple[str, str]]:
    """把一行拆成 (样式, 文字)：样式是 ""、"bold"、"code"。链接只留文字。"""
    out: list[tuple[str, str]] = []
    pos = 0
    for match in _INLINE.finditer(text):
        if match.start() > pos:
            out.append(("", text[pos:match.start()]))
        token = match.group(0)
        if token.startswith("**"):
            out.append(("bold", token[2:-2]))
        elif token.startswith("`"):
            out.append(("code", token[1:-1]))
        else:
            out.append(("", _LINK.sub(r"\1", token)))
        pos = match.end()
    if pos < len(text):
        out.append(("", text[pos:]))
    return out


def parse_blocks(markdown: str) -> list[tuple[str, str]]:
    """极简 markdown → [(kind, text)]。kind：h1 h2 h3 bullet quote table code para blank。"""
    blocks: list[tuple[str, str]] = []
    lines = (markdown or "").replace("\r", "").split("\n")
    in_code = False
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        i += 1
        if _FENCE.match(line):
            in_code = not in_code
            continue
        if in_code:
            blocks.append(("code", raw))
            continue
        if not line.strip():
            if blocks and blocks[-1][0] != "blank":
                blocks.append(("blank", ""))
            continue
        heading = _HEADING.match(line)
        if heading:
            level = min(len(heading.group(1)), 3)
            blocks.append((f"h{level}", heading.group(2)))
            continue
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if _TABLE_SEP.match(line) and all(set(c) <= set(":- ") for c in cells):
                continue                # 分隔行
            blocks.append(("table", "  │  ".join(strip_inline(c) for c in cells)))
            continue
        if line.lstrip().startswith(">"):
            blocks.append(("quote", line.lstrip().lstrip(">").strip()))
            continue
        bullet = _BULLET.match(line)
        if bullet:
            blocks.append(("bullet", bullet.group(2)))
            continue
        blocks.append(("para", line.strip()))
    while blocks and blocks[-1][0] == "blank":
        blocks.pop()
    return blocks


# ------------------------------------------------------------------ 进度条
class ProgressBar(tk.Canvas):
    """细进度条（圆角轨道 + 填充），0.0~1.0。"""

    def __init__(self, parent, palette: Palette, height: int = 6, bg: str | None = None) -> None:
        super().__init__(parent, height=height, bg=bg or palette.surface,
                         highlightthickness=0, bd=0)
        self._p = palette
        self._h = height
        self._fraction = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set(self, fraction: float) -> None:
        self._fraction = max(0.0, min(1.0, float(fraction)))
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 2)
        self._pill(0, width, self._p.track)
        filled = width * self._fraction
        if filled > 1:
            self._pill(0, max(filled, self._h), self._p.accent)

    def _pill(self, x0: float, x1: float, color: str) -> None:
        r = self._h / 2
        self.create_oval(x0, 0, x0 + self._h, self._h, fill=color, outline=color)
        self.create_oval(x1 - self._h, 0, x1, self._h, fill=color, outline=color)
        self.create_rectangle(x0 + r, 0, x1 - r, self._h, fill=color, outline=color)


# ------------------------------------------------------------------ 「更新内容」对话框
class ChangelogDialog:
    """从当前版本到新版本之间所有版本的更新说明，可滚动、可直接点「下载并安装」。"""

    def __init__(self, root: tk.Tk | tk.Toplevel, palette: Palette, current: str, target_tag: str,
                 web_url: str, on_install: Callable[[], None] | None,
                 on_retry: Callable[[], None] | None = None) -> None:
        self.palette = palette
        self._on_install = on_install
        self._on_retry = on_retry
        self._web_url = web_url
        p = palette
        self.win = tk.Toplevel(root)
        self.win.title(tr("更新内容"))
        self.win.configure(bg=p.bg)
        self.win.transient(root)
        self.win.geometry("660x600")
        self.win.minsize(460, 380)

        head = tk.Frame(self.win, bg=p.bg)
        head.pack(fill="x", padx=22, pady=(18, 10))
        tk.Label(head, text=tr("更新内容"), bg=p.bg, fg=p.text,
                 font=(BASE_FONT, 14, "bold")).pack(side="left")
        tk.Label(head, text=version_arrow(current, target_tag), bg=p.surface_alt,
                 fg=p.accent, font=(BASE_FONT, 10, "bold"), padx=10, pady=2).pack(
                     side="left", padx=12)

        # 按钮行先 pack 到底部：pack 按顺序分配空间，文本框再大也挤不掉它
        row = tk.Frame(self.win, bg=p.bg)
        row.pack(side="bottom", fill="x", padx=22, pady=14)

        body = tk.Frame(self.win, bg=p.surface, highlightthickness=1,
                        highlightbackground=p.border)
        body.pack(fill="both", expand=True, padx=22)
        self.text = tk.Text(body, wrap="word", bg=p.surface, fg=p.text, relief="flat",
                            bd=0, highlightthickness=0, padx=18, pady=14, height=1,
                            font=(BASE_FONT, 10), spacing1=2, spacing3=2,
                            insertwidth=0, cursor="arrow")
        bar = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self._configure_tags()
        # 只读：屏蔽键盘输入（含 Ctrl+V/X/Z），但保留选中、复制与导航键
        self.text.bind("<Key>", lambda e: "break" if readonly_key_blocked(
            int(e.state), e.keysym) else None)
        for virtual in ("<<Paste>>", "<<Cut>>", "<<Undo>>", "<<Redo>>", "<<Clear>>"):
            self.text.bind(virtual, lambda _e: "break")

        if on_install is not None:
            RoundButton(row, tr("下载并安装"), self._install, p, kind="primary", width=132,
                        height=34, radius=9, font=(BASE_FONT, 10, "bold"), bg=p.bg).pack(
                            side="left")
        if web_url:
            RoundButton(row, tr("在网页查看"), self._open_web, p, kind="secondary", width=104,
                        height=34, radius=9, font=(BASE_FONT, 10), bg=p.bg).pack(
                            side="left", padx=8)
        self._retry_btn = RoundButton(
            row, tr("重试"), self._retry, p, kind="secondary", width=76, height=34,
            radius=9, font=(BASE_FONT, 10), bg=p.bg)          # 平时不显示，加载失败才 pack
        RoundButton(row, tr("关闭"), self.close, p, kind="ghost", width=76, height=34,
                    radius=9, font=(BASE_FONT, 10), bg=p.bg).pack(side="right")
        self.win.bind("<Escape>", lambda _e: self.close())
        self.set_loading()

    # ---------- 渲染 ----------
    def _configure_tags(self) -> None:
        p = self.palette
        t = self.text
        t.tag_configure("ver", font=(BASE_FONT, 13, "bold"), foreground=p.accent,
                        spacing1=14, spacing3=2)
        t.tag_configure("date", font=(BASE_FONT, 9), foreground=p.text_dim)
        t.tag_configure("h1", font=(BASE_FONT, 12, "bold"), spacing1=10)
        t.tag_configure("h2", font=(BASE_FONT, 11, "bold"), spacing1=10)
        t.tag_configure("h3", font=(BASE_FONT, 10, "bold"), spacing1=6)
        t.tag_configure("bullet", lmargin1=14, lmargin2=28)
        t.tag_configure("quote", foreground=p.text_dim, lmargin1=12, lmargin2=12)
        t.tag_configure("table", font=("Consolas", 9), foreground=p.text_dim, lmargin1=8,
                        lmargin2=8)
        t.tag_configure("codeblock", font=("Consolas", 9), background=p.surface_alt,
                        lmargin1=8, lmargin2=8)
        t.tag_configure("bold", font=(BASE_FONT, 10, "bold"))
        t.tag_configure("code", font=("Consolas", 9), background=p.surface_alt)
        t.tag_configure("dim", foreground=p.text_dim)
        t.tag_configure("rule", foreground=p.border)

    def _write(self, text: str, *tags: str) -> None:
        self.text.insert("end", text, tags)

    def _write_inline(self, text: str, *tags: str) -> None:
        for style, chunk in inline_segments(text):
            self._write(chunk, *tags, *( (style,) if style else () ))

    def set_loading(self) -> None:
        self._retry_btn.pack_forget()
        self.text.delete("1.0", "end")
        self._write(tr("正在加载更新内容…"), "dim")

    def set_error(self, reason: str) -> None:
        """取更新说明失败：说清楚是「没取到」（而不是「没写说明」），并给重试。"""
        self.text.delete("1.0", "end")
        self._write(tr("更新内容加载失败：{reason}", reason=reason or tr("网络不可用")), "dim")
        if self._on_retry is not None:
            self._retry_btn.pack(side="left", padx=8)

    def _retry(self) -> None:
        if self._on_retry is not None:
            self.set_loading()
            self._on_retry()

    def set_notes(self, notes: list[ReleaseNote]) -> None:
        self._retry_btn.pack_forget()
        self.text.delete("1.0", "end")
        if not notes:
            self._write(tr("这个版本没有填写更新说明。"), "dim")
            return
        for index, note in enumerate(notes):
            if index:
                self._write("\n")
            same = not note.name or note.name == note.tag
            title = note.tag if same else f"{note.tag}  {note.name}"
            self._write(title, "ver")
            if note.date:
                self._write(f"   {note.date}", "date")
            self._write("\n")
            for kind, text in parse_blocks(note.body):
                if kind == "blank":
                    continue
                if kind in ("h1", "h2", "h3"):
                    self._write_inline(text, kind)
                elif kind == "bullet":
                    self._write("•  ", "bullet")
                    self._write_inline(text, "bullet")
                elif kind == "quote":
                    self._write_inline(text, "quote")
                elif kind == "table":
                    self._write(text, "table")
                elif kind == "code":
                    self._write(text, "codeblock")
                else:
                    self._write_inline(text)
                self._write("\n")
        self.text.yview_moveto(0)

    # ---------- 动作 ----------
    def _install(self) -> None:
        self.close()
        if self._on_install is not None:
            self._on_install()

    def _open_web(self) -> None:
        try:
            webbrowser.open(self._web_url)
        except Exception:  # noqa: BLE001
            pass

    def lift(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def close(self) -> None:
        try:
            self.win.destroy()
        except tk.TclError:
            pass
