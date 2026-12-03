"""更新说明的纯函数：摘要、简易 markdown 分块、版本箭头。

release 说明来自网络，一律当**纯文本**处理：没有 HTML、没有超链接执行，
最多把 `[文字](url)` 显示成「文字」。这里不碰任何界面库，可以直接单测。
"""

from __future__ import annotations

import re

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
