"""气泡看板：聊天框里常驻显示的自定义内容。只管数据和排版，不碰界面和网络。

一套看板是 `{"id", "name", "seconds", "bar", "divider", "pages": [[行, …], …],
"page_seconds": [每页停留秒数, …]}`（0 = 用 seconds；与 pages 等长）。行里的
`{time}` 这类占位符在发送前换成当时的值；占位符一律用英文键，导出给别的语言的人也能用。
"""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
import uuid
from collections.abc import Iterable, Mapping

MAX_CHARS = 144
MAX_LINES = 9
#: VRChat 气泡一行放多少个汉字宽的内容（按游戏里截图估的，英文按半个汉字算）
WRAP_WIDTH = 18
WARN_LINES = 7                   # 估到这么多行就开始提示
LIMIT = 20
PAGE_LIMIT = 10
NAME_MAX = 20
SECONDS_DEFAULT = 8.0
SHARE_KEY = "lcsay_board"
MISSING = "—"

#: 进度条样式：键 -> (填满的字符, 空着的字符)
BARS: dict[str, tuple[str, str]] = {
    "blocks": ("█", "░"),
    "squares": ("▮", "▯"),
    "dots": ("●", "○"),
    "line": ("━", "─"),
}
BAR_WIDTH = 10
DIVIDERS: dict[str, str] = {
    "line": "──────────",
    "double": "══════════",
    "dots": "· · · · · · · ·",
    "star": "✦──────✦",
}

#: 插入菜单里的占位符：(分组, ((键, 中文名), …))
VARIABLES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("时间", (("time", "当前时间"), ("date", "日期"), ("date_full", "完整日期（含年）"),
              ("year", "年"), ("month", "月"), ("day", "日"), ("weekday", "星期"),
              ("hour", "时（24 小时制）"), ("time12", "时间（12 小时制）"),
              ("minute", "分"), ("second", "秒"), ("afk", "挂机时长"),
              ("uptime", "在线时长"), ("countdown:20m", "倒计时（倒数一段时间）"),
              ("countdown:23:00", "倒计时（到几点）"))),
    ("音乐", (("song", "歌名"), ("artist", "歌手"), ("album", "专辑"), ("album_artist", "专辑歌手"),
              ("song_time", "播放时间"), ("song_total", "歌曲总长"), ("song_left", "剩余时间"),
              ("song_bar", "播放进度条"), ("player", "播放器"), ("track_no", "曲目序号"),
              ("shuffle", "随机播放"), ("repeat", "循环方式"), ("song_state", "播放状态"))),
    ("电脑", (("cpu_name", "CPU 型号"), ("cpu", "CPU 占用"), ("cpu_bar", "CPU 进度条"),
            ("ram", "内存占用"),
            ("ram_bar", "内存进度条"), ("ram_used", "已用内存"), ("gpu", "显卡占用"),
              ("gpu_bar", "显卡进度条"), ("gpu_name", "显卡型号"), ("gpu_temp", "显卡温度"))),
    ("VRChat / LCSAY", (("world", "世界名"), ("players", "房间人数"), ("my_lang", "我说的语言"),
                        ("to_lang", "翻译成的语言"), ("said_today", "今天说了几句"))),
)


#: 看板留着时，给下面说的话至少留这么多字、这么多行；看板太长就从最下面一行省起
SAID_CHARS, SAID_LINES = 72, 4
#: 时间、歌曲进度的字数会变，多留几个字：刚好塞满的话，看板多一位数就放不下了
SLACK = 4
#: 只剩这么点地方时，看板最上面那行也不截着放了
FIRST_ROW_MIN = 6


def _kept(above: str) -> list[str]:
    """说长句时看板留哪几行：至少留最上面一行，一行就太长的截短。"""
    rows = above.split("\n") if above else []
    chars, lines = MAX_CHARS - SAID_CHARS - 1 - SLACK, MAX_LINES - SAID_LINES
    while len(rows) > 1 and (len("\n".join(rows)) > chars
                             or visual_lines("\n".join(rows)) > lines):
        rows.pop()
    return [_cut(rows[0], chars)] if len(rows) == 1 else rows


def _cut(row: str, room: int) -> str:
    return row if len(row) <= room else row[:room - 1].rstrip() + "…"


def room(above: str, limit: int) -> tuple[int, int]:
    """上面放着看板时，说的话一页最多几个字、几行。"""
    rows = "\n".join(_kept(above))
    if not rows.strip():
        return limit, MAX_LINES
    return min(limit, MAX_CHARS - len(rows) - 1 - SLACK), MAX_LINES - visual_lines(rows)


def stack(above: str, said: str) -> str:
    """看板在上、说的话在下，合成一条气泡。放不下时从看板最下面一行省起，说的话一个字不少。

    说的话分页时已经按 `room()` 给看板留了地方，所以至少最上面一行一直都在。
    """
    said = said.strip()
    rows = above.split("\n") if above else []
    while rows and said:
        whole = "\n".join([*rows, said])
        if len(whole) <= MAX_CHARS and whole.count("\n") < MAX_LINES:
            return whole
        left = MAX_CHARS - len(said) - 1
        if len(rows) == 1 and left >= FIRST_ROW_MIN and said.count("\n") + 1 < MAX_LINES:
            return f"{_cut(rows[0], left)}\n{said}"
        rows.pop()
    return said


KEYS = frozenset(key.partition(":")[0] for _group, items in VARIABLES for key, _name in items)

_TOKEN = re.compile(r"\{([a-z_]+)(?::([^{}]*))?\}")
_CLOCK = re.compile(r"^([01]?\d|2[0-3])[:：]([0-5]\d)$")
#: 倒数一段时间：`1d2h30m15s`，几个单位随便叠，从大到小写；只写数字算分钟
_SPAN = re.compile(r"^(?:(\d{1,4})\s*(?:days?|d|天|日))?\s*"
                   r"(?:(\d{1,4})\s*(?:hours?|hrs?|h|小时|时))?\s*"
                   r"(?:(\d{1,4})\s*(?:minutes?|mins?|m|分钟|分))?\s*"
                   r"(?:(\d{1,5})\s*(?:seconds?|secs?|s|秒钟|秒))?$", re.IGNORECASE)
_PLAIN = re.compile(r"^\d{1,4}$")
#: 数到几点的倒计时，到点后先停在 0:00 这么久，再开始数明天的
CLOCK_HOLD_S = 600


def duration(seconds: float) -> str:
    """`12:05` 或 `1:02:03`。"""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def bar(ratio: float, style: str) -> str:
    full, empty = BARS.get(style, BARS["blocks"])
    count = round(min(1.0, max(0.0, ratio)) * BAR_WIDTH)
    return full * count + empty * (BAR_WIDTH - count)


def countdown_seconds(target: str) -> int | None:
    """`20m55s`、`1d`、`2小时30分`、`20`（分钟）是倒数多少秒；不是这种写法或是 0 返回 None。"""
    target = target.strip()
    if _PLAIN.match(target):
        return int(target) * 60 or None
    match = _SPAN.match(target)
    if match is None:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds or None


def _left(seconds: float) -> str:
    """倒计时显示的样子：满一天的前面写天数（`1d 02:03:04`）。"""
    days, rest = divmod(max(0, int(seconds)), 86400)
    if not days:
        return duration(rest)
    return f"{days}d {rest // 3600:02d}:{rest // 60 % 60:02d}:{rest % 60:02d}"


def timers(texts: Iterable[str]) -> set[str]:
    """这些字里用到的「倒数一段时间」各是怎么写的（`20m`）。"""
    return {match[2] for text in texts for match in _TOKEN.finditer(text)
            if match[1] == "countdown" and countdown_seconds(match[2] or "")}


def countdown(target: str, now: float, passed: float = 0.0) -> str | None:
    """还剩多久：`HH:MM` 数到那个钟点，`1h20m` 这种从开始那刻数起（passed = 已经过了几秒）。

    写法不对返回 None。数完停在 0:00；数到钟点的停 10 分钟后改数明天的。
    """
    total = countdown_seconds(target)
    if total is not None:
        return _left(math.ceil(total - passed))
    match = _CLOCK.match(target.strip())
    if match is None:
        return None
    local = time.localtime(now)
    goal = int(match[1]) * 3600 + int(match[2]) * 60
    clock = local.tm_hour * 3600 + local.tm_min * 60 + local.tm_sec
    left = (goal - clock) % 86400
    return duration(0 if left > 86400 - CLOCK_HOLD_S else left)


def visual_lines(text: str) -> int:
    """估这段字在 VRChat 气泡里占几行：硬换行加自动折行，空行也占一行。

    只是估算：游戏用的字体不是等宽的，汉字按一格、其余按半格算。
    """
    total = 0
    for line in text.split("\n"):
        width = sum(1.0 if unicodedata.east_asian_width(ch) in "WF" else 0.55 for ch in line)
        total += max(1, math.ceil(width / WRAP_WIDTH - 1e-9))
    return total


def usage(lines: list[str], values: Mapping[str, object], bar_style: str = "blocks",
          divider: str = "line", now: float | None = None) -> tuple[int, int]:
    """这一页真要发的字：(未截断的字数, 估计占的行数)。字数超 144 的部分发不出去。"""
    text = render(lines, values, bar_style, divider, now, clip=False)
    return len(text), (visual_lines(text) if text else 0)


def render(lines: list[str], values: Mapping[str, object], bar_style: str = "blocks",
           divider: str = "line", now: float | None = None, clip: bool = True) -> str:
    """把一页的几行换成要发出去的字。拿不到的值显示「—」，不认识的占位符原样留着。"""
    now = time.time() if now is None else now

    def fill(match: re.Match[str]) -> str:
        key, argument = match[1], match[2]
        if key == "line":
            return DIVIDERS.get(divider, DIVIDERS["line"])
        if key == "countdown":
            running = values.get(match[0][1:-1])         # 正在倒数的由界面那边记着
            return str(running) if running else countdown(argument or "", now) or MISSING
        if key not in KEYS and key not in values:        # 插件加的变量只在装了插件时才有
            return match[0]
        value = values.get(key)
        if value is None or value == "":
            return MISSING
        if key.endswith("_bar") and isinstance(value, (int, float)):
            return bar(float(value), bar_style)
        return str(value)

    text = "\n".join(_TOKEN.sub(fill, line).rstrip() for line in lines[:MAX_LINES])
    text = text.strip("\n")
    return text[:MAX_CHARS] if clip else text


def page_time(item: Mapping[str, object], index: int) -> float:
    """第 index 页停留几秒：单独设过的用单独的，没设（0）用整套的翻页间隔。"""
    extra = item.get("page_seconds")
    own = extra[index] if isinstance(extra, list) and 0 <= index < len(extra) else 0
    return float(own) if own else float(str(item.get("seconds") or SECONDS_DEFAULT))


def page_at(item: Mapping[str, object], elapsed: float) -> int:
    """从开始轮播过去 elapsed 秒，现在该显示第几页（从 0 数）。"""
    count = len(item["pages"])                                  # type: ignore[arg-type]
    times = [page_time(item, i) for i in range(count)]
    left = elapsed % sum(times)
    for index, seconds in enumerate(times):
        if left < seconds:
            return index
        left -= seconds
    return count - 1


def _page_seconds(raw: object, count: int) -> list[float]:
    found: list[float] = []
    for value in raw if isinstance(raw, list) else []:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            seconds = 0.0
        found.append(min(120.0, max(3.0, seconds)) if seconds else 0.0)
    return (found + [0.0] * count)[:count]


def create(name: str, pages: list[list[str]] | None = None) -> dict:
    return {"id": uuid.uuid4().hex[:12], "name": name.strip()[:NAME_MAX],
            "seconds": SECONDS_DEFAULT, "bar": "blocks", "divider": "line",
            "pages": pages or [[""]], "page_seconds": [0.0] * len(pages or [[""]])}


def _pages(raw: object) -> list[list[str]]:
    pages = []
    for page in raw if isinstance(raw, list) else []:
        if isinstance(page, list):
            lines = [str(line).replace("\n", " ")[:MAX_CHARS]
                     for line in page if isinstance(line, str)]
            pages.append(lines[:MAX_LINES])
    return pages[:PAGE_LIMIT] or [[""]]


def _one(item: object) -> dict | None:
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()[:NAME_MAX]
    if not name:
        return None
    try:
        seconds = float(item.get("seconds", SECONDS_DEFAULT))
    except (TypeError, ValueError):
        seconds = SECONDS_DEFAULT
    style, divider = str(item.get("bar")), str(item.get("divider"))
    pages = _pages(item.get("pages"))
    return {"id": str(item.get("id") or ""), "name": name,
            "seconds": min(120.0, max(3.0, seconds)),
            "bar": style if style in BARS else "blocks",
            "divider": divider if divider in DIVIDERS else "line",
            "pages": pages, "page_seconds": _page_seconds(item.get("page_seconds"), len(pages))}


def clean(items: object) -> list[dict]:
    """存档里读出来的列表：坏的、缺 id、重复的丢掉。"""
    found: list[dict] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        board = _one(item)
        if board is None or not board["id"] or board["id"] in seen:
            continue
        seen.add(board["id"])
        found.append(board)
    return found[:LIMIT]


def find(items: list[dict], ident: str) -> dict | None:
    return next((item for item in items if item["id"] == ident), None)


def export_text(board: dict) -> str:
    data = {key: value for key, value in board.items() if key != "id"}
    return json.dumps({SHARE_KEY: 1, **data}, ensure_ascii=False)


def import_text(text: str) -> dict | None:
    """别人分享的一段文字变回看板（换一个新 id）；认不出返回 None。"""
    try:
        data = json.loads(text.strip())
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get(SHARE_KEY) != 1:
        return None
    board = _one(data)
    if board is not None:
        board["id"] = uuid.uuid4().hex[:12]
    return board
