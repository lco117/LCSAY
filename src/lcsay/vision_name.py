"""看 VRChat 画面里的名牌，认出「正在说话的是谁」。

VRChat 会把正在说话的人的名牌边框点亮（好友黄色，其他人青色），不说话就灭。对方说话时
隔一会儿截一张 VRChat 窗口，先按颜色找亮着的框，没有就不往下做；有就只把框里的字读出来，
和房间名单（VRChat 日志，见 `vrchat_log.py`）里的名字对。同时亮着几块时按声音方向挑近的。
一句话里截到的几张一起投票，拿不准就不标。

局限：
- 名牌关掉了、被挡住时读不到，就不标；太远太小的不看：字多半读不清，读出来的也多半是别人；
- 开着麦有杂音的人框会一直亮着：没人说话时看一眼记下来，之后要声音方向正对着他才算他说的；
- 说话的人离得近，自己的名牌在画面外，亮着的是他身后的人：这个声音一再和他自己的名牌对上过，
  才听声音的，不然分不出来；
- 没有 3D 位置的声音（录像里自己的麦克风、平面播放的视频）不去对名牌；
- 房间里只有我和另一个人时不用对，听到的就算他说的（见 `NameWatch.only`）；
- VR 里看的是桌面上的镜像窗口，和头显里的视角不完全一样。

截图只在内存里用一下，不存盘、不上传。
"""

from __future__ import annotations

import difflib
import logging
import math
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import numpy as np

from .ocr import Box, _components
from .screen import WindowGrabber, window_grabber, window_of

if TYPE_CHECKING:
    from .linux.screen import WindowGrabber as LinuxGrabber

log = logging.getLogger("vision.name")

GAME = "VRChat.exe"
#: 只听其中一个时，看它的窗口（放 VRChat 录像）。别的程序的窗口一律不看
PLAYERS = frozenset({
    "vlc.exe", "mpv.exe", "mpvnet.exe", "mpc-hc.exe", "mpc-hc64.exe", "mpc-be.exe", "mpc-be64.exe",
    "potplayer.exe", "potplayer64.exe", "potplayermini.exe", "potplayermini64.exe",
    "wmplayer.exe", "microsoft.media.player.exe"})
#: VRChat 桌面默认竖直视野（度），水平视野按窗口宽高比算（16:9 约 91°）
VERTICAL_FOV = 60.0
#: 声像 ±1 对应的方位角（度）：等功率声像里 ±1 是正左 / 正右
PAN_TO_DEG = 90.0
#: 亮着的名牌离声音方向多远就掉分（高斯的宽度，占画面宽度）。实录里只有一块牌子亮着时，
#: 三分之二的时候离声音方向不到 0.12
SIGMA = 0.16
#: 只有一块牌子亮着：没有别人可混，方向差得远一点也算他说的
SIGMA_ALONE = 0.22
#: 裁下来的牌子最长边缩到这么多像素再找字：牌子里字就几个，再大只是更慢
DETECT_SIDE = 384
#: 同一块牌子上读出的几块字（图标、等级、拆开的名字）横向相差不到这么多
SAME_PLATE = 0.06
#: 不说话时牌子也亮着的人（开着麦有杂音）：框亮说明不了什么，要声音方向正对着他才算
SIGMA_NOISY = 0.09
#: 找亮框时先缩小这么多倍；框（缩小后）至少这么宽、这么高才读得清字；一张图最多读几块
SHRINK, RING_W, RING_H, MAX_RINGS = 2, 50, 14, 3
#: 读过的牌子记这么久；样子至少这么像才是同一块。实录里同一块牌子 96% 的时候在 0.8 以上，
#: 大小差不多的两个不同名字只有千分之一
KEEP_S, SAME_LOOK = 8.0, 0.8
#: 名字上方和下方，至少这么大比例的列上有亮边，才算这块牌子亮着
RING_COVER = 0.6
#: 名字相似度下限（OCR 会读错字）
MIN_MATCH = 0.7
#: 亮框中间这块地方，亮点最多占这么多才像边框（叠着两块牌子时会高一点）
HOLLOW = 0.12
#: 有人亮着的那些图里平均至少拿到这么多分，并且是第二名的这么多倍才认；
#: 有人亮着的图还要占到看过的这么大比例，免得别人咳一声就算他说的
MIN_SCORE, MARGIN, MIN_SEEN = 0.4, 1.4, 0.3
#: 开口这么久后截第一张；之后至少隔这么久，识别慢的机器隔得更久；一句最多截几张
#: （隔多久用户可以调，见 `spatial_name_every_s`；`REST` 是歇的时间至少是看一眼的几倍）
FIRST_S, EVERY_S, REST, MAX_SHOTS = 0.2, 0.4, 4.0, 12
#: 一句里看过这么多张以后，隔平时的这么多倍才再看一张
SETTLED_SHOTS, SETTLED_TIMES = 3, 5.0
#: 声纹和名字对上过这么多句，才信「这个声音就是这个人」；信了以后隔这么久才核对一眼
TRUST_LINES, RECHECK_S = 2, 20.0
#: 听着是他、亮着的却总是另一个人：连着这么多句才承认当初认错了
WRONG_LINES = 3
#: 这个声音和他自己的名牌对上过这么多句，才不怕只亮着别人一块牌子
SOLID_LINES = 3
#: 安静这么久后看一眼，有人亮着就再等这么久看第二眼。这么长时间里两次没人说话他都亮着，就是
#: 开着麦有杂音，再记他这么久。只看一眼不行，话说到一半停一下，牌子还没灭
QUIET_S, NOISY_S = 0.8, 30.0
#: 每看一眼的结果。每句话写一行进日志，停止听时再写个总数：没标出名字时看得出卡在哪一步。
#: 日志里不写名字
OUTCOMES = {"matched": "对上名单", "unmatched": "和名单对不上", "aside": "名单里有但方向不对",
            "unread": "名牌上读不出字", "dark": "没有亮着的名牌", "far": "亮着的名牌都太小",
            "outside": "声音在画面外",
            "frame": "拿不到画面", "engine": "图像识别模型没装", "roster": "房间名单是空的",
            "failed": "出错"}


@dataclass(frozen=True)
class Tag:
    """画面里读到的一块文字：中心横坐标（0..1，相对画面宽度）与内容。"""

    x: float
    text: str


def pan_to_x(pan: float, aspect: float = 16 / 9) -> float | None:
    """声像 → 画面横向位置（0..1）。声音在视野之外返回 None。"""
    azimuth = max(-1.0, min(1.0, pan)) * PAN_TO_DEG
    half = math.tan(math.radians(VERTICAL_FOV / 2)) * aspect
    if abs(azimuth) >= math.degrees(math.atan(half)):
        return None
    return 0.5 + 0.5 * math.tan(math.radians(azimuth)) / half


def _norm(text: str) -> str:
    # 去掉字母上的附加符号：名字里爱用 Į、Ł 这类花字母，识别出来是普通字母
    split = unicodedata.normalize("NFKD", (text or "").casefold().replace("ł", "l"))
    folded = unicodedata.normalize("NFC", "".join(c for c in split if not unicodedata.combining(c)))
    return "".join(ch for ch in folded if ch.isalnum())


@lru_cache(maxsize=8192)
def similarity(seen: str, name: str) -> float:
    """读到的文字和名单里的名字有多像（0..1）。同一块牌子每眼都要比一遍名单，记着省事。"""
    a, b = _norm(seen), _norm(name)
    if not a or not b:
        # 名字全是符号：只认原样
        return 1.0 if seen.strip() and seen.strip() == name.strip() else 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 3:
        return 0.0                              # 一两个字的名字差一个字就是别人
    ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    # 只读到一截，或者前后粘了图标、等级：占到大半才算，「the」不能认成「TheFox」
    if (a in b or b in a) and min(len(a), len(b)) >= 0.6 * max(len(a), len(b)):
        ratio = max(ratio, 0.85)
    return ratio


def cut_name(seen: str, roster: Sequence[str]) -> str:
    """名牌被挡住、出了画面，只读到名字的开头或结尾：名单里只有一个人对得上才算他。"""
    def plain(text: str) -> str:
        return _norm(text).replace("0", "o")    # 识别分不清 0 和 O

    part = plain(seen)
    need = 4 if part.isascii() else 2
    if len(part) < need:
        return ""
    fits = [name for name in roster
            if (whole := plain(name)).startswith(part) or whole.endswith(part)]
    # 占不到四成的不算：「chan」「the」这类词太常见
    return fits[0] if len(fits) == 1 and len(part) >= 0.4 * len(_norm(fits[0])) else ""


def score_names(tags: Sequence[Tag], roster: Sequence[str], want_x: float | None,
                noisy: Collection[str] = ()) -> dict[str, float]:
    """这一张图里，名单上的人各得几分：名字越像、离声音方向越近越高。
    `noisy` 里的人不说话时牌子也亮着，方向要对得更准。`want_x` 为空表示不管方向。"""
    out: dict[str, float] = {}
    whole = any(similarity(piece, name) >= MIN_MATCH for tag in tags
                for piece in (tag.text, *tag.text.split()) for name in roster)
    alone = max((tag.x for tag in tags), default=0.0) - min((tag.x for tag in tags),
                                                            default=0.0) < SAME_PLATE
    for tag in tags:
        apart = tag.x - want_x if want_x is not None else 0.0
        near, exact = (math.exp(-(apart / wide) ** 2)
                       for wide in (SIGMA_ALONE if alone else SIGMA, SIGMA_NOISY))
        if near < 0.02:
            continue
        pieces = {tag.text, *tag.text.split()}
        rated = [(max(similarity(p, name) for p in pieces), name) for name in roster]
        best = max(rated, default=(0.0, ""))
        if best[0] < MIN_MATCH:
            # 有别的字对得上整个名字时不猜：这块可能是名字下面的状态文字
            name = "" if whole else cut_name(tag.text, roster)
            if name:
                got = MIN_MATCH * (exact if name in noisy else near)
                out[name] = max(out.get(name, 0.0), got)
            continue
        for like, name in rated:                # 一块文字像两个人的名字（一字之差）就都给分
            if like >= MIN_MATCH and like >= best[0] - 0.05:
                got = like * (exact if name in noisy else near)
                out[name] = max(out.get(name, 0.0), got)
    return out


def tags_from_pieces(pieces: Sequence, left: int, width: int) -> list[Tag]:
    """识别出的小块文字 → 带横向位置的标签。`left` 是裁剪的起点，`width` 是整幅画面的宽。

    名字里有空格时会被拆成两块，挨着的两块再合起来多试一次。
    """
    tags = [Tag((left + (box.left + box.right) / 2) / width, text) for box, text in pieces if text]
    for box, text in pieces:
        for other, tail in pieces:
            gap = other.left - box.right
            if (text and tail and 0 <= gap <= 1.2 * box.height
                    and abs(other.top - box.top) <= box.height // 2):
                tags.append(Tag((left + (box.left + other.right) / 2) / width, f"{text} {tail}"))
    return tags


def glow_mask(frame: np.ndarray) -> np.ndarray:
    """名牌亮边的颜色（青 / 黄），缩小 `SHRINK` 倍的布尔图。`frame` 是 BGR 或 BGRA。"""
    small = frame[::SHRINK, ::SHRINK]
    blue, red = small[..., 0], small[..., 2]
    # 先用便宜的条件筛一遍，剩下的点（通常百分之几）再细看
    rows, cols = np.nonzero((small[..., 1] > 135)
                            & (np.maximum(blue, red) - np.minimum(blue, red) > 60))
    b, g, r = small[rows, cols, :3].astype(np.int16).T
    cyan = (g > 170) & (b > 180) & (b - r > 60) & (abs(g - b) < 45)
    yellow = (r > 190) & (r - b > 90) & (g - b > 50) & (r - g < 95)
    out, lit = np.zeros(blue.shape, dtype=bool), cyan | yellow
    out[rows[lit], cols[lit]] = True
    return out


def lit_boxes(mask: np.ndarray) -> list[Box]:
    """亮边围出来的块（缩小后的坐标）。两块牌子叠着时会连成一块，由 `is_lit` 再分。"""
    out = []
    for runs in _components(mask):
        left, right = min(s for _y, s, _e in runs), max(e for _y, _s, e in runs)
        top, bottom = runs[0][0], runs[-1][0] + 1
        wide, high = right - left, bottom - top
        filled = sum(e - s for _y, s, e in runs) / max(1, wide * high)
        if wide >= RING_W and high >= RING_H and 1.5 * high <= wide <= 6 * high and filled < 0.45:
            out.append(Box(left, top, right, bottom))
    return out


def is_hollow(mask: np.ndarray, box: Box) -> bool:
    """中间是空的，像一圈边框；蓝天白云也会围出块来，但中间到处是亮点。"""
    third, side = box.height // 3, box.width // 6
    middle = mask[box.top + third:box.bottom - third, box.left + side:box.right - side]
    return not middle.size or float(middle.mean()) <= HOLLOW


def look_of(crop: np.ndarray, wide: int = 96, high: int = 24) -> np.ndarray:
    """牌子的样子：缩成小灰度图，去掉整体明暗；两块的点积就是有多像（1 = 一样）。"""
    gray = crop.min(axis=2).astype(np.float32)      # 字是白的，边框是彩色的：取最暗的通道只留字
    ys, xs = (np.arange(n) * size // n for n, size in zip((high, wide), gray.shape, strict=True))
    small = np.add.reduceat(np.add.reduceat(gray, ys, axis=0), xs, axis=1)
    small /= np.outer(np.diff(ys, append=gray.shape[0]), np.diff(xs, append=gray.shape[1]))
    small -= small.mean()
    return small / max(float(np.linalg.norm(small)), 1e-6)


def is_lit(mask: np.ndarray, text: Box) -> bool:
    """这行名字的上面和下面是不是都有亮边（`text` 是缩小后的坐标）。"""
    high = max(2, text.height)
    above = mask[max(0, text.top - round(3.2 * high)):max(0, text.top), text.left:text.right]
    below = mask[text.bottom:text.bottom + round(3.2 * high), text.left:text.right]
    return all(side.size and float(side.any(axis=0).mean()) >= RING_COVER
               for side in (above, below))


class LitReader:
    """把亮着的名牌里的字读出来；没有亮着的就不做识别。

    同一块牌子（位置大小没怎么变、样子也一样）刚读过就直接用上次的字，只看它现在亮不亮。
    只看位置不行：转头去看下一个人，他的牌子正好落在上一个人那里。
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 smallest: Callable[[], float] = lambda: 0.0) -> None:
        """`smallest`：牌子至少占画面高度的多少（0~1）才看，离得远的人牌子小。"""
        self._clock, self._smallest = clock, smallest
        #: (读的时刻, 框, 样子, 字和相对位置)
        self._seen: list[tuple[float, Box, np.ndarray, list[Tag]]] = []
        self.rings = 0                          # 刚才那张图里有几块亮着的牌子（不算太小的）
        self.small = 0                          # 太小、没去看的有几块

    def read(self, engine: Any, frame: np.ndarray, want_x: float = 0.5) -> list[Tag]:
        mask, width, now = glow_mask(frame), frame.shape[1], self._clock()
        self._seen = [item for item in self._seen if now - item[0] < KEEP_S]
        # 像边框的先读，再按离声音方向的远近：一片天空会冒出好几块假的，别把真名牌挤掉
        lit, least = lit_boxes(mask), self._smallest() * frame.shape[0] / SHRINK
        boxes = sorted((b for b in lit if b.height >= least), key=lambda b: (
            not is_hollow(mask, b), abs((b.left + b.right) / 2 * SHRINK / width - want_x)))
        self.rings, self.small = len(boxes), len(lit) - len(boxes)
        out: list[Tag] = []
        for box in boxes[:MAX_RINGS]:
            middle = (box.left + box.right) / 2 * SHRINK / width
            look = look_of(frame[box.top * SHRINK:box.bottom * SHRINK,
                                 box.left * SHRINK:box.right * SHRINK, :3])
            known = next((tags for _at, old, had, tags in self._seen if _same_place(old, box)
                          and float((had * look).sum()) >= SAME_LOOK), None)
            if known is None:
                known = [Tag(tag.x - middle, tag.text)
                         for tag in self._read_box(engine, frame, mask, box)]
                if known:
                    self._seen.append((now, box, look, known))
            out += [Tag(middle + tag.x, tag.text) for tag in known]
        return out

    @staticmethod
    def _read_box(engine: Any, frame: np.ndarray, mask: np.ndarray, box: Box) -> list[Tag]:
        left, top = box.left * SHRINK, box.top * SHRINK
        crop = frame[top:box.bottom * SHRINK, left:box.right * SHRINK, :3]

        def lit(line: Box) -> bool:
            return is_lit(mask, Box((line.left + left) // SHRINK, (line.top + top) // SHRINK,
                                    (line.right + left) // SHRINK, (line.bottom + top) // SHRINK))

        pieces = engine.recognize(np.ascontiguousarray(crop), want=lit).pieces
        return tags_from_pieces(pieces, left, frame.shape[1])


def _same_place(old: Box, new: Box) -> bool:
    """还是那块牌子：大小差不多，挪动不超过自己宽度的一小截。"""
    near = 0.15 * old.width
    return (abs(old.width - new.width) <= near and abs(old.height - new.height) <= 0.25 * old.height
            and abs(old.left - new.left) <= near and abs(old.top - new.top) <= near)


class GameView:
    """VRChat（或放录像的播放器）窗口现在的画面。"""

    def __init__(self) -> None:
        self._grabber: WindowGrabber | LinuxGrabber | None = None
        self.reset()

    def reset(self) -> None:
        self.how: Counter[str] = Counter()      # 每一次是怎么抓到的、为什么没抓到
        self._said = ""

    def grab(self, program: str = GAME) -> np.ndarray | None:
        """没开、最小化、抓不到返回 None。给出的画面下一次抓之前有效。"""
        from .audio_process import pids_of

        hwnd = window_of(pids_of(program))
        frame, how = None, "没有窗口或最小化了"
        if hwnd is not None:
            if self._grabber is None:
                self._grabber = window_grabber()
            frame, how = self._grabber.grab(hwnd), self._grabber.how
        self.how[how] += 1
        if how != self._said:                   # 变了才写：看得出是从什么时候开始的
            self._said = how
            size = "" if frame is None else f"，{frame.shape[1]}×{frame.shape[0]}"
            log.info("名牌画面：%s，%s%s", program, how, size)
        return frame

    def close(self) -> None:
        if self._grabber is not None:
            self._grabber.close()


@dataclass
class _Sentence:
    """一句话里截到的几张图加起来的分。"""

    began: float | None = None
    shots: int = 0
    lit: int = 0                                # 其中有几张有人亮着
    scores: dict[str, float] = field(default_factory=dict)
    closed: tuple[int, str] | None = None       # 说完了：（句号, 原文）
    #: 每张图里亮着的牌子：(牌子, 画面宽高比, 其中是开麦杂音的人)。几个人同时说话时分头认
    seen: list[tuple[list[Tag], float, set[str]]] = field(default_factory=list)
    #: 几个人同时说话、按方向分开的各句：(句号, 原文, 声像)
    parts: list[tuple[int, str, float]] = field(default_factory=list)
    person: int = 0                             # 声纹认出是第几号人（0 = 还没认出）
    doubt: bool = False                         # 名牌和这个声音以前的名字对不上：接着看清楚
    guessed: bool = False                       # 说话途中报过名字：说完一定要给个结果，好撤掉它
    notes: list[str] = field(default_factory=list)      # 每看一眼的结果，写日志用
    others: bool = False                        # 有哪张图里亮着不止一块牌子，或者亮着的不知道是谁
    only: str = ""                              # 房间里除了我只有他
    placed: int = 0                             # 听到几小段有位置的声音
    flat: int = 0                               # 几小段没位置的（多半是视频、旁白）

    def open_mics(self) -> set[str]:
        """看这句的时候，已经知道是一直开着麦的人：他的牌子亮着，证明不了是他在说。"""
        return set().union(*(noisy for _tags, _aspect, noisy in self.seen))

    def rated(self) -> dict[str, float]:
        """方向对得上的人平均每张得几分。"""
        return {name: total / max(1, self.lit) for name, total in self.scores.items()}

    def winner(self) -> str:
        ranked = sorted(self.scores.items(), key=lambda item: -item[1])
        if not ranked:
            return ""
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        name, total = ranked[0]
        sure = (self.lit >= MIN_SEEN * self.shots and total >= MIN_SCORE * self.lit
                and total >= MARGIN * second)
        return name if sure else ""

    def alone(self) -> str:
        """从头到尾只亮着一块牌子，是谁的；不是这样就是空的。"""
        name = self.winner()
        return (name if len(self.scores) == 1 and not self.others and not self.parts
                and name not in self.open_mics() else "")


@dataclass
class _Voice:
    """一个声音对应的名牌。"""

    name: str
    lines: int = 1                              # 有几句对得上
    checked: float = -math.inf                  # 上次看名牌核对的时刻
    bound: bool = False                         # 会话历史里就记着这个声音是他：改不改由那边定
    against: tuple[str, int] = "", 0            # 听着是他，亮着的却连着几句都是谁
    agreed: int = 0                             # 这次听下来，有几句看到他自己的牌子亮着


class NameWatch:
    """对方说话时隔一会儿看一眼名牌。`hear` 由采集线程一直喊，重活都在后台线程里。

    `emit` 收到 `speaker_name_guess`：说话中途的猜测 `final` 为假，名字为空表示撤回；
    说完给一次最终结果，名字为空表示拿不准。

    声纹也在认人时用它省事：同一个声音有两句都对上同一块名牌后，再听到这个声音就直接用
    那个名字，不看画面，只隔一阵核对一眼。核对时亮着的是别人，还是听声音的：说话的人离得近，
    自己的名牌常在画面外，后面亮着的是别人。连着几句都是另一个人亮着，才算当初认错了。
    但从头到尾只亮着一块牌子时听名牌的，除非这个声音和他自己的牌子对上过好几句。
    """

    def __init__(self, engine: Callable[[], Any], roster: Callable[[], Sequence[str]],
                 emit: Callable[[str, dict], None],
                 grab: Callable[[], np.ndarray | None],
                 clock: Callable[[], float] = time.monotonic,
                 release: Callable[[], None] | None = None,
                 every: Callable[[], float] = lambda: EVERY_S,
                 named: Callable[[int, str, bool, Mapping[str, float], str, bool],
                                 None] | None = None,
                 smallest: Callable[[], float] = lambda: 0.0) -> None:
        """`every`：隔几秒看一次。`smallest`：见 `LitReader`。`named`：一句说完了（句号, 名字,
        能不能证明这个声音是他, 方向对得上的人各有多少分, 从头到尾只亮着谁一块牌子,
        房间里是不是除了我只有他）；拿不准时名字是空的。"""
        self._engine, self._roster, self._emit = engine, roster, emit
        self._grab, self._clock, self._release = grab, clock, release
        self._every, self._named = every, named or (lambda *_got: None)
        self._looking = threading.Lock()        # 画面是共用的一块内存，同时只能有一个人在看
        self._free_due = False                  # 不听了：等手上那一眼看完就放掉画面
        self._reader = LitReader(clock, smallest)
        self._lock = threading.Lock()
        self._voices: dict[int, _Voice] = {}
        self._tags: tuple[list[Tag], float] = ([], 1.0)     # 最近一张图里亮着的牌子
        self._unnamed: tuple[int, str] | None = None    # 太短、没来得及认的上一句
        self.looks = 0                                  # 一共看了几次画面
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._now = _Sentence()
            self._working: _Sentence | None = None
            self._next = 0.0
            self._pan = 0.0
            self._voice_at: float | None = None     # 上次有人说话；安静时看过一眼后清空
            self._noisy: dict[str, float] = {}      # 没人说话也亮着的人 -> 算到什么时候
            self._tally: Counter[str] = Counter()   # 每一眼的结果各有几次，见 `OUTCOMES`
            self._flat_s = 0.0                      # 听到多少秒没有位置的声音（不看名牌）
            self._glanced = False                   # 这次安静下来，已经看过第一眼了
            self._idle: dict[str, float] = {}       # 没人说话时谁的牌子亮着 -> 上次看到的时刻

    def close(self) -> None:
        """不听了，放掉画面占的内存。正看着一眼就让它看完自己放，不在这里等：
        游戏卡住时那一眼要等到游戏恢复，会把停止和按键说话一起拖住。"""
        self.reset()
        self._free_due = True
        self._free()

    def _free(self) -> None:
        if not self._free_due or not self._looking.acquire(blocking=False):
            return                              # 有人在看：他看完会再来
        try:
            if self._free_due and self._release is not None:
                self._release()
            self._free_due = False
        finally:
            self._looking.release()

    def hear(self, pan: float) -> None:
        """这会儿有人在说话，声音在 `pan` 方向。"""
        with self._lock:
            now, sentence = self._clock(), self._now
            self._pan, self._voice_at = pan, now
            self._glanced = False
            sentence.placed += 1
            if sentence.began is None:
                sentence.began = now
            if (self._working is not None or now < self._next or sentence.shots >= MAX_SHOTS
                    or now - sentence.began < self._first_wait(sentence, now)):
                return
            self._working = sentence
        threading.Thread(target=self._look, args=(sentence,), name="name-tags",
                         daemon=True).start()

    def flat(self, seconds: float) -> None:
        """这会儿的声音没有位置，不去对名牌；只记一下有多久。"""
        self._flat_s += seconds
        self._now.flat += 1

    def only(self, name: str) -> None:
        """房间里除了我只有 `name`：这会儿说话的就是他，一开口就标上，不用等看清名牌。"""
        with self._lock:
            sentence = self._now
            if not name or sentence.only == name or sentence.flat > sentence.placed:
                return
            sentence.only, sentence.guessed = name, True
        self._emit("speaker_name_guess", {"name": name, "line": 0, "src": "", "final": False})

    @property
    def guessing(self) -> bool:
        """正在说的这句已经报过名字：说完一定要给个结果。"""
        return self._now.guessed

    def summary(self) -> str:
        """这次听下来看名牌看得怎么样，写进日志用。"""
        with self._lock:
            tally, stuck = Counter(self._tally), self._working is not None
        looks = sum(tally[key] for key in OUTCOMES)
        parts = [f"{text} {tally[key]}" for key, text in OUTCOMES.items() if tally[key]]
        return (f"看了 {looks} 次画面（{'，'.join(parts) or '一次都没看'}），"
                f"标出名字 {tally['named']} 句，拿不准 {tally['unsure']} 句，"
                f"后来按声音补上 {tally['late']} 句，"
                f"没有位置的声音 {self._flat_s:.0f} 秒{'，最后一眼还没看完' if stuck else ''}")

    def _first_wait(self, sentence: _Sentence, now: float) -> float:
        """这一句开口多久以后才看画面。声音认得、最近又核对过的，不用看。"""
        voice = self._trusted(sentence.person)
        if (voice is not None and not sentence.doubt and voice.agreed >= TRUST_LINES
                and now - voice.checked < RECHECK_S):
            return float("inf")
        return FIRST_S                          # 不等声纹：短句等它听够，话早说完了

    def _trusted(self, person: int) -> _Voice | None:
        voice = self._voices.get(person)
        return voice if voice is not None and voice.lines >= TRUST_LINES else None

    def _bind(self, person: int, name: str) -> None:
        """（持锁）会话历史里这个声音已经有 VRChat 名字了：不用从头攒。"""
        known = self._voices.get(person)
        if person and name and (known is None or known.name != name or not known.bound):
            self._voices[person] = _Voice(name, TRUST_LINES, bound=True)

    def voice(self, person: int, name: str = "") -> None:
        """声纹认出这会儿说话的是第几号人；0 = 换人了，还不知道是谁。`name`：会话历史里
        记着的 VRChat 名字，没有就空着。"""
        with self._lock:
            self._bind(person, name)
            sentence = self._now
            sentence.person, sentence.doubt = person, False
            voice = self._trusted(person)
            # 换成了不认识的声音，刚才又只凭声音报过名字：撤回
            take_back = (voice is None and sentence.guessed and not sentence.shots
                         and not sentence.only)
            sentence.guessed = voice is not None or (sentence.guessed and not take_back)
        if voice is not None or take_back:
            self._emit("speaker_name_guess", {"name": voice.name if voice is not None else "",
                                              "line": 0, "src": "", "final": False})

    def label(self, line: int, src: str, person: int, name: str = "") -> None:
        """定稿后声纹才认出是谁：句子太短、当时没认出名字的，这时补上。"""
        with self._lock:
            self._bind(person, name)
            voice = self._trusted(person)
            if voice is None or self._unnamed != (line, src):
                return
            self._unnamed = None
        self._tally["late"] += 1
        self._emit("speaker_name_guess", {"name": voice.name, "line": line, "src": src,
                                          "final": True})
        self._named(line, voice.name, False, {}, "", False)

    def drop(self) -> None:
        """刚才那段没认出字（笑声、杂音）：攒的票和正在看的那一眼都作废，下一句重新算。"""
        with self._lock:
            old = self._now
            if old.began is None and not old.guessed:
                return
            # 声音是谁由声纹那边随时更新，留着；凭声音报的名字也还算数
            known = self._trusted(old.person) is not None
            self._now = _Sentence(person=old.person, guessed=old.guessed and known)
            if self._working is old:
                self._working = None
            self._hurry()
        if old.guessed and not known:           # 猜的名字可能还挂着，等着标给下一行
            self._emit("speaker_name_guess", {"name": "", "line": 0, "src": "", "final": False})

    def quiet(self) -> None:
        """这会儿没人说话。安静够久就看一眼谁的框还亮着。"""
        with self._lock:
            if (self._voice_at is None or self._working is not None
                    or self._clock() - self._voice_at < QUIET_S):
                return
            self._voice_at = None
            idle = self._working = _Sentence()
        threading.Thread(target=self._look, args=(idle, True), name="name-tags",
                         daemon=True).start()

    def cut(self) -> _Sentence:
        """一句说完了，字还没认出来：先把这一句收起来，等 `finish(sentence=…)` 再给结果。
        没认出字的不用管它。"""
        with self._lock:
            sentence, self._now = self._now, _Sentence()
            self._hurry()
            return sentence

    def _hurry(self) -> None:
        """换下一句了：上一句说得久、看得稀，别让下一句跟着干等。"""
        self._next = min(self._next, self._clock() + self._every())

    def finish(self, line: int, src: str, pan: float | None = None, more: bool = False,
               sentence: _Sentence | None = None, only: str = "") -> None:
        """一句说完。还有一张没认完就等它，认完再给结果。`sentence`：之前 `cut` 收起来的那句。

        几个人同时说话、按方向分开成几句时，每句带上自己的 `pan`；`more` = 后面还有一句。
        `only`：说这句的时候，房间里除了我只有他。
        """
        with self._lock:
            if pan is not None:
                self._now.parts.append((line, src, pan))
                if more:
                    return
            if sentence is None:
                sentence, self._now = self._now, _Sentence()
                self._hurry()
            sentence.closed = (line, src)
            sentence.only = only if sentence.flat <= sentence.placed else ""
            waiting = self._working is sentence
        if not waiting:
            self._report(sentence)

    def _look(self, sentence: _Sentence, idle: bool = False) -> None:
        began = self._clock()
        found: dict[str, float] | None = None
        note = OUTCOMES["failed"]
        try:
            with self._looking:
                note, found = self._read(idle)
        except Exception as exc:  # noqa: BLE001
            self._tally["failed"] += 1
            if self._tally["failed"] == 1:      # 每一眼都会错的话，一次就够看清是什么问题
                log.warning("认名牌失败：%r", exc)
        self._free()
        with self._lock:
            if self._working is not sentence:
                return                          # 中途停了通道，或者这段话作废了
            self._working = None
            now, every = self._clock(), self._every()
            rest = min(REST, REST * every / EVERY_S) * (now - began)    # 调得越勤，歇得越少
            if sentence is self._now and sentence.shots + 1 >= SETTLED_SHOTS:
                every *= SETTLED_TIMES
            self._next = max(began + every, now + rest)
            self.looks += 1
            if idle:
                if found is None or self._voice_at is not None:
                    return                      # 没看成，或者看的时候又有人开口了
                self._noisy.update({name: now + NOISY_S for name in found
                                    if now - self._idle.get(name, -math.inf) <= NOISY_S})
                self._idle.update(dict.fromkeys(found, now))
                if found and not self._glanced:
                    self._glanced, self._voice_at = True, now       # 过会儿再看一眼
                return
            sentence.notes.append(note)
            if found is not None:
                sentence.shots += 1
                sentence.lit += bool(found)
                tags, aspect = self._tags
                glowing = self._reader.rings + self._reader.small
                sentence.others |= glowing > 1 or (glowing == 1 and not found)
                sentence.seen.append((tags, aspect,
                                      {name for name, at in self._noisy.items() if at > now}))
                for name, score in found.items():
                    sentence.scores[name] = sentence.scores.get(name, 0.0) + score
                voice = self._trusted(sentence.person)
                if voice is not None and not sentence.doubt:
                    # 核对：他自己的牌子亮着、或者谁都没亮（在画面外），都算没问题
                    if found and voice.name not in found:
                        sentence.doubt = True
                    else:
                        voice.checked = now
        self._report(sentence)

    def _report_parts(self, sentence: _Sentence) -> None:
        """分开的几句各找自己方向上亮着的那块牌子。同时说话的不会是同一个人：
        两句都像他时，只标给更像的那句。"""
        roster = [name for name in self._roster() if name]
        #: (得分, 名字, 句号, 原文, 方向对得上的人各有多少分)
        got: list[tuple[float, str, int, str, dict[str, float]]] = []
        for line, src, pan in sentence.parts:
            one = _Sentence(shots=sentence.shots)
            for tags, aspect, noisy in sentence.seen:
                want = pan_to_x(pan, aspect)
                found = score_names(tags, roster, want, noisy) if want is not None else {}
                one.lit += bool(found)
                for name, score in found.items():
                    one.scores[name] = one.scores.get(name, 0.0) + score
            name = one.winner()
            got.append((one.scores.get(name, 0.0), name, line, src, one.rated()))
        best = {name: score for score, name, *_rest in sorted(got, key=lambda item: item[0])}
        for score, name, line, src, lit in got:
            name = name if score == best[name] else ""
            self._note(name, line, sentence)
            self._tell(name, line, src, name not in sentence.open_mics(), lit, "", False)

    @staticmethod
    def _note(name: str, line: int, sentence: _Sentence) -> None:
        """每句一行：没标出名字时，对着录像就能查出是哪一步没成。"""
        looks = "；".join(sentence.notes) or (
            "认得声音，没看画面" if name else "没看画面，太短或者声音没有位置")
        log.info("名牌 第 %d 句%s：%s", line, "标出来了" if name else "没标", looks)

    def _tell(self, name: str, line: int, src: str, seen: bool, lit: Mapping[str, float],
              alone: str, only: bool) -> None:
        """一句说完后的结果：是谁；拿不准是空的。`seen`：名字是从画面上看到的，不是凭声音。
        拿不准也告诉会话历史那边谁亮着：它有声纹，合起来可能就认得出。"""
        self._tally["named" if name else "unsure"] += 1
        self._emit("speaker_name_guess", {"name": name, "line": line, "src": src, "final": True})
        if name or lit:
            self._named(line, name, seen, lit, alone, only)

    def _report(self, sentence: _Sentence) -> None:
        if sentence.closed is not None and sentence.parts:
            self._report_parts(sentence)
            return
        name = self._name_of(sentence)
        only = sentence.only if sentence.closed is not None else ""
        if only and name != only:       # 没有第三个人：名牌没看清、声音不认得，说话的也是他
            name = only
            sentence.notes.append("房间里没有别人")
        if sentence.closed is not None:
            self._note(name, sentence.closed[0], sentence)
            if not name:
                with self._lock:
                    self._unnamed = sentence.closed
        if not sentence.shots and not name and not sentence.guessed:
            return
        if sentence.closed is None:
            if name and sentence is self._now:
                sentence.guessed = True
                self._emit("speaker_name_guess", {"name": name, "line": 0, "src": "",
                                                  "final": False})
            return
        proof = bool(name) and name == sentence.winner() and name not in sentence.open_mics()
        self._tell(name, *sentence.closed, seen=proof, lit=sentence.rated(),
                   alone=sentence.alone(), only=bool(only))

    def _name_of(self, sentence: _Sentence) -> str:
        """这一句是谁：声音信得过就用它的名字，否则看名牌；说完时顺便记住声音和名字的对应。"""
        with self._lock:
            voice, name = self._trusted(sentence.person), sentence.winner()
            if sentence.closed is None:
                return name if voice is None else self._over(voice, sentence)
            if voice is not None:
                return self._stand_by(voice, name, sentence)
            if name and sentence.person:
                known = self._voices.get(sentence.person)
                if known is not None and known.name == name:
                    known.lines += 1
                    known.agreed += 1
                    known.checked = self._clock()
                else:                               # 头一回，或者和以前的不是一个人：从头记
                    self._voices[sentence.person] = _Voice(name, checked=self._clock(), agreed=1)
            return name

    def _stand_by(self, voice: _Voice, name: str, sentence: _Sentence) -> str:
        """（持锁）听着是 `voice`，名牌上看到的是 `name`：听声音的，连着几句都对不上才改。"""
        if voice.name in sentence.scores:
            voice.lines += 1
            voice.agreed += 1
            voice.against = "", 0
        elif sentence.seen and not voice.bound:
            wrong = name if name not in sentence.open_mics() else ""
            voice.against = wrong, voice.against[1] + 1 if voice.against[0] == wrong else 1
            if wrong and voice.against[1] >= max(WRONG_LINES, voice.lines):
                self._voices[sentence.person] = _Voice(name, checked=self._clock(), agreed=1)
                return name
        return self._over(voice, sentence)

    @staticmethod
    def _over(voice: _Voice, sentence: _Sentence) -> str:
        """听着是 `voice`；从头到尾只亮着别人一块牌子、这个声音又没怎么对上过，就是那个人。"""
        return (voice.agreed < SOLID_LINES and sentence.alone()) or voice.name

    def _read(self, idle: bool = False) -> tuple[str, dict[str, float] | None]:
        """看一眼：（写日志的一句话，各人得分）。没法看（不在房间、没有窗口、声音在画面外）
        得分是 None。

        `idle`：没人说话，看的是谁的牌子一直亮着，和刚才的声音在哪边没关系，亮着的都算。
        """
        outcome, found = self._try_read(idle)
        if not idle:                            # 安静时那一眼不是为了认人，不计
            self._tally[outcome] += 1
        lit = "" if found is None else f"亮着 {self._reader.rings} 块，"
        return f"{OUTCOMES[outcome]}（{lit}声音 {self._pan:+.2f}）", found

    def _try_read(self, idle: bool) -> tuple[str, dict[str, float] | None]:
        """（结果，见 `OUTCOMES`；各人得分）。"""
        roster = [name for name in self._roster() if name]
        if not roster:
            return "roster", None
        engine = self._engine()
        if engine is None:
            return "engine", None
        frame = self._grab()
        if frame is None:
            return "frame", None
        height, width = frame.shape[:2]
        want = None if idle else pan_to_x(self._pan, width / height)
        if want is None and not idle:
            return "outside", None
        tags = self._reader.read(engine, frame, 0.5 if want is None else want)
        self._tags = (tags, width / height)
        with self._lock:
            now = self._clock()
            noisy = {name for name, at in self._noisy.items() if at > now}
        found = score_names(tags, roster, want, noisy)
        if found:
            return "matched", found
        if not tags:
            return ("unread" if self._reader.rings else
                    "far" if self._reader.small else "dark"), found
        return "aside" if score_names(tags, roster, None) else "unmatched", found
