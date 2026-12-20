"""按声音的方向，在屏幕上认出「正在说话的是谁」（初步版）。

思路：混音的左右声像告诉我们声音在你视野的哪个方向；VRChat 里每个人头上都有名牌。
把画面里读到的文字按位置排开，挑出

  1. 和房间名单（日志里读到的进出房间的人，见 `vrchat_log.py`）对得上的，
  2. 横向位置离「声音方向」最近的那一块，

就当作是说话的人。两个条件都要：只有名单没有位置会乱认，只有位置没有名单会把世界里的
招牌也认成人。认不准就不给——宁可不标，也不标错。

局限（诚实写在这里）：
- 声像只有左右，没有前后。声音在你背后时，声像和正前方一样，所以名牌必须在画面里才认；
- VRChat 的名牌可能被关掉、被别人挡住、离太远太小，认不到时就是空；
- 同时几个人说话，声像是最响那个的；
- 画面从桌面抓（`screen.grab`），VR 里要开着桌面镜像，且头显视角和桌面窗口一致才有意义。
"""

from __future__ import annotations

import difflib
import logging
import math
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("vision.name")

#: 水平视野（度）。VRChat 桌面默认约 60°，VR 约 100°；取折中值，用户可以改设置时再接
DEFAULT_FOV = 90.0
#: 声像 ±1 对应的方位角（度）：等功率声像里 ±1 是正左 / 正右
PAN_TO_DEG = 90.0
#: 名牌横向位置与声音方向相差超过画面宽度这么多就不认
MAX_OFFSET = 0.28
#: 名字相似度下限（OCR 会读错字、名牌会被截断）
MIN_MATCH = 0.62


@dataclass(frozen=True)
class Tag:
    """画面里读到的一块文字：中心横坐标（0..1，相对画面宽度）与内容。"""

    x: float
    text: str


def pan_to_x(pan: float, fov: float = DEFAULT_FOV) -> float | None:
    """声像 → 画面横向位置（0..1）。声音在视野之外（偏得比半个视野还多）返回 None。"""
    azimuth = max(-1.0, min(1.0, pan)) * PAN_TO_DEG
    half = fov / 2.0
    if abs(azimuth) >= half:
        return None
    return 0.5 + 0.5 * math.tan(math.radians(azimuth)) / math.tan(math.radians(half))


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def similarity(seen: str, name: str) -> float:
    """OCR 读到的文字和名单里的名字有多像。名牌被截断（读到的是名字开头）也算像。"""
    a, b = _norm(seen), _norm(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if len(a) >= 3 and (b.startswith(a) or a in b):
        ratio = max(ratio, 0.8)
    return ratio


def match_name(tags: Sequence[Tag], roster: Sequence[str], want_x: float,
               max_offset: float = MAX_OFFSET, min_match: float = MIN_MATCH) -> str:
    """名牌里挑出「在名单上、又离声音方向最近」的那个人的名字；没有就空串。

    名牌文字常带别的东西（等级、状态图标的字），所以每块文字按空白拆开也各试一次。
    """
    best: tuple[float, str] = (0.0, "")
    for tag in tags:
        offset = abs(tag.x - want_x)
        if offset > max_offset:
            continue
        pieces = [tag.text, *tag.text.split()]
        for name in roster:
            score = max(similarity(piece, name) for piece in pieces)
            if score < min_match:
                continue
            # 相似度为主、位置为辅：同名相近的两人靠位置分开
            value = score - 0.5 * offset
            if value > best[0]:
                best = (value, name)
    return best[1]


def tags_from_blocks(blocks: Sequence, width: int) -> list[Tag]:
    """`OcrResult.blocks`（框 + 文字）→ 带横向位置的文字块。"""
    out: list[Tag] = []
    for box, text in blocks:
        if width <= 0 or not text:
            continue
        out.append(Tag(((box.left + box.right) / 2.0) / width, str(text)))
    return out


class NameReader:
    """抓一帧画面 → 识别 → 按声音方向认人。重活（OCR）只在被叫时做，不常驻。"""

    def __init__(self, ocr_engine: Callable[[], object | None],
                 grab: Callable[[], Any], fov: float = DEFAULT_FOV) -> None:
        self._engine = ocr_engine
        self._grab = grab
        self.fov = fov

    def identify(self, pan: float, roster: Sequence[str]) -> str:
        if not roster:
            return ""
        want = pan_to_x(pan, self.fov)
        if want is None:
            return ""
        engine = self._engine()
        if engine is None:
            return ""
        frame = self._grab()
        if frame is None:
            return ""
        try:
            result = engine.recognize(frame)                      # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            log.info("认名牌：识别失败：%s", exc)
            return ""
        tags = tags_from_blocks(result.blocks, int(frame.shape[1]))
        return match_name(tags, roster, want)
