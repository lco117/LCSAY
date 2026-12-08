"""会话表导出：CSV / SRT，以及可登记的导出格式注册表。

纯函数、不依赖界面。界面（首页按钮）只认注册表里的
`Exporter`：想加一种导出格式（TXT、JSON、WebVTT……）就写一个 `render(items) -> str`，
再 `register_exporter(Exporter(...))`，按钮与「导出」流程自动带上，不用改界面代码。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: 导出的 CSV 表头（数据，不参与界面翻译）
CSV_COLUMNS = ("时间", "原文", "译文", "STT (ms)", "翻译 (ms)", "chatbox")


#: 换行与制表符写成常量：拼 CSV/SRT 时按块拼接，不靠字符串转义
NL = chr(10)


TAB = chr(9)


def clock(ts) -> str:
    """时间戳 -> HH:MM:SS。"""
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "—"


def rows_to_csv(items) -> str:
    """会话表 -> CSV 文本。csv.writer 默认就是 CRLF，Excel 双击打开列才对齐。"""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for item in items:
        stt = item.get("stt_ms")
        tr_ms = item.get("translate_ms")
        payloads = item.get("chatbox") or []
        writer.writerow([
            clock(item.get("ts")),
            item.get("src") or "",
            item.get("dst") or "",
            int(stt) if stt else "",
            int(tr_ms) if tr_ms else "",
            len(payloads) or "",
        ])
    return buf.getvalue()


def transcript(items, speaker: Callable[[dict], str]) -> str:
    """一场会话 -> 人读的文本：时间、谁说的、原文，下一行是译文。"""
    out = []
    for item in items:
        src, dst = str(item.get("src") or ""), str(item.get("dst") or "")
        if not (src or dst):
            continue
        out.append(f"[{clock(item.get('ts'))}] {speaker(item)}: {src}")
        if dst and dst != src:
            out.append(f"    → {dst}")
    return NL.join(out) + NL if out else ""


def srt_stamp(seconds: float) -> str:
    """秒 -> SRT 的 HH:MM:SS,mmm。"""
    total = max(0, round(float(seconds or 0) * 1000))
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def rows_to_srt(items, max_seconds: float = 8.0, min_seconds: float = 1.0) -> str:
    """会话表 -> SRT 字幕。时间戳整体平移到 00:00:00，播放器才从头上开始放。

    每条字幕的结束时间取「下一条的开始」，夹在 min/max 之间：一句译文的朗读
    时长本来就跟下一句的间隔差不多，比固定 3 秒贴合得多。
    """
    rows = [item for item in items if (item.get("dst") or item.get("src"))]
    if not rows:
        return ""
    starts = []
    for item in rows:
        try:
            starts.append(float(item.get("ts") or 0.0))
        except (TypeError, ValueError):
            starts.append(0.0)
    if all(not value for value in starts):      # 没有时间戳（旧数据）：按 4 秒一句排
        starts = [index * 4.0 for index in range(len(rows))]
    base = starts[0]
    blocks = []
    for index, item in enumerate(rows):
        begin = starts[index] - base
        span = (starts[index + 1] - starts[index]
                if index + 1 < len(rows) else max_seconds)
        span = min(max(span, min_seconds), max_seconds)
        text = item.get("dst") or ""
        source = item.get("src") or ""
        if source and source != text:
            text = (text + NL + source) if text else source
        blocks.append(f"{index + 1}{NL}{srt_stamp(begin)} --> "
                      f"{srt_stamp(begin + span)}{NL}{text}{NL}")
    return NL.join(blocks)


@dataclass(frozen=True)
class Exporter:
    """一种导出格式。"""

    name: str                               # 内部键，如 "csv"
    button: str                             # 首页按钮文字（界面里会过 tr()），如「导出 CSV」
    suffix: str                             # 文件后缀，如 ".csv"
    filetypes: tuple[tuple[str, str], ...]  # 保存对话框的文件类型
    render: Callable[[Sequence[dict]], str]
    encoding: str = "utf-8"                 # CSV 用 utf-8-sig：Excel 双击才不乱码


_EXPORTERS: dict[str, Exporter] = {}


def register_exporter(exporter: Exporter) -> None:
    """登记一种导出格式；同名覆盖。"""
    if not exporter.name or not exporter.suffix.startswith("."):
        raise ValueError(f"导出格式需要名字和以 . 开头的后缀：{exporter!r}")
    _EXPORTERS[exporter.name] = exporter


def unregister_exporter(name: str) -> None:
    if name not in ("csv", "srt"):          # 内置的两个不给撤
        _EXPORTERS.pop(name, None)


def exporters() -> list[Exporter]:
    """登记顺序。"""
    return list(_EXPORTERS.values())


def get_exporter(name: str) -> Exporter | None:
    return _EXPORTERS.get(name)


register_exporter(Exporter("csv", "导出 CSV", ".csv", (("CSV", "*.csv"),),
                           rows_to_csv, encoding="utf-8-sig"))
register_exporter(Exporter("srt", "导出 SRT", ".srt", (("SubRip", "*.srt"),), rows_to_srt))
