"""边说边翻：一句话还没说完，先把已经成句的前半段翻出来顶着，说完再用整句覆盖。

不碰界面也不碰网络：翻译和结果出口都由外面给。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger("partial")

#: 切段认这些标点
PUNCT = "。？！，、；…?!;.,"
#: 太短的不值得翻（不算空格和标点）
MIN_UNITS = 4
#: 没有标点时，稳定部分比标点处多出这么多才改用稳定部分
STEADY_LEAD = 8
#: 比上次多出这么多个字才再翻一次（以标点结尾的除外）
GROW = 3
#: 同一路两次请求至少隔这么久
INTERVAL_S = 0.8
#: 识别改口后确定的字变少了：至少有上次的这么多才重翻，免得译文缩回去又长出来
#: （13 分钟多人英语录音：0.6 时改字量少四成、请求少 15%，再大旧译文就留得太久）
BACK_RATIO = 0.6
#: 一句里连着失败这么多次就不再试，下一句重新来
GIVE_UP = 3


def _units(text: str) -> int:
    return sum(1 for ch in text if ch not in PUNCT and not ch.isspace())


def segment(stable: str, tentative: str) -> str:
    """现在值得翻的那一段；还不够就是空串。

    只翻识别已经确定的字：还在猜的也送去翻，译文会比原文先定下来，猜错了还得跟着改。
    优先切在最后一个「后面还有话」的标点上；说话不带停顿时用整段确定的部分。
    """
    full = (stable + tentative).strip()
    steady = stable.strip()
    cut = ""
    for index in range(min(len(steady), len(full) - 1) - 1, -1, -1):
        if full[index] not in PUNCT:
            continue
        rest = full[index + 1:]
        if full[index] in ".," and rest[:1].isdigit():       # 3.14、1,000
            continue
        if _units(rest):
            cut = full[:index + 1]
            break
    rest = full[len(steady):]
    if steady and rest[:1].isascii() and rest[:1].isalnum() and steady[-1].isascii() \
            and steady[-1].isalnum():
        steady = steady.rpartition(" ")[0]                    # 别把英文单词切一半
    best = steady if (not cut or len(steady) >= len(cut) + STEADY_LEAD) else cut
    return best if _units(best) >= MIN_UNITS else ""


def _key(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def goes_back(last: str, text: str, full: str) -> bool:
    """这次确定的字比上次翻过的还少，不值得重翻。

    "确定" 是连着两轮一样的部分，下一轮常会退回去一截。整句假设还对得上时，已经显示的译文就是对的；
    改口了也等确定的字差不多赶上来再翻。
    """
    old, new = _key(last), _key(text)
    if len(new) >= len(old):
        return new == old
    return _key(full).startswith(old) or len(new) < len(old) * BACK_RATIO


_END = re.compile(r"[.?!。？！…]+[\"”」』）)]*(?=\s|[^\x00-\x7f]|$)\s*")


def _pieces(text: str) -> tuple[list[str], int]:
    """按句末标点拆开；(各段, 其中说完整了的有几段)。"""
    out: list[str] = []
    pos = 0
    for match in _END.finditer(text):
        out.append(text[pos:match.end()])
        pos = match.end()
    whole = len(out)
    if text[pos:].strip():
        out.append(text[pos:])
    return out, whole


def keep_head(old_src: str, old_dst: str, src: str, dst: str) -> str:
    """前面说完整了、原文没变的几句沿用已经显示的译文，只换后面的，读过的字不来回变。

    译文的句数和原文对不上时分不清谁对应谁，整段用新的。
    """
    before, whole_before = _pieces(old_src)
    after, whole_after = _pieces(src)
    shown, fresh = _pieces(old_dst)[0], _pieces(dst)[0]
    if len(shown) != len(before) or len(fresh) != len(after):
        return dst
    same = 0
    for a, b in zip(before[:whole_before], after[:whole_after], strict=False):
        if a.strip() != b.strip():
            break
        same += 1
    return "".join(shown[:same]) + "".join(fresh[same:])


@dataclass
class _Lane:
    generation: int = 0
    pending: str = ""
    last: str = ""              # 上一次送去翻的原文
    src: str = ""               # 正显示着的那段译文，和它的原文
    dst: str = ""
    started: float = -1e9
    failures: int = 0
    worker: threading.Thread | None = None


class PartialTranslator:
    """每一路一个后台线程，只翻最新的那一段；这句一定稿，在途的结果就作废。"""

    def __init__(self, translate: Callable[[str, str], str | None],
                 on_result: Callable[[str, str, str], None],
                 interval: float = INTERVAL_S) -> None:
        self._translate = translate
        self._on_result = on_result
        self.interval = interval
        self._lanes: dict[str, _Lane] = {}
        self._cond = threading.Condition(threading.RLock())
        self._stopped = False

    def offer(self, channel: str, stable: str, tentative: str) -> None:
        """识别出了新的中间结果。很便宜，可以每轮都调。"""
        text = segment(stable, tentative)
        if not text:
            return
        with self._cond:
            lane = self._lanes.setdefault(channel, _Lane())
            if self._stopped or lane.failures >= GIVE_UP or not self._worth(lane.last, text):
                return
            if lane.last and goes_back(lane.last, text, stable + tentative):
                return
            lane.pending = text
            if lane.worker is None or not lane.worker.is_alive():
                lane.worker = threading.Thread(target=self._run, args=(channel, lane),
                                               name=f"partial-{channel}", daemon=True)
                lane.worker.start()
            self._cond.notify_all()

    @staticmethod
    def _worth(last: str, text: str) -> bool:
        if text == last:
            return False
        return (not text.startswith(last) or len(text) - len(last) >= GROW
                or text[-1] in PUNCT)

    def finish(self, channel: str) -> None:
        """这一句定稿或作废了：丢掉排着的和在途的。返回后不会再回调这一句。"""
        with self._cond:
            lane = self._lanes.get(channel)
            if lane is not None:
                lane.generation += 1
                lane.pending = lane.last = lane.src = lane.dst = ""
                lane.failures = 0

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def _run(self, channel: str, lane: _Lane) -> None:
        while True:
            with self._cond:
                while not self._stopped:
                    wait = lane.started + self.interval - time.monotonic()
                    if lane.pending and wait <= 0:
                        break
                    if not self._cond.wait(wait if lane.pending else 30.0) and not lane.pending:
                        lane.worker = None              # 闲久了线程退出，下次再开
                        return
                if self._stopped:
                    return
                text, lane.pending = lane.pending, ""
                lane.last, lane.started = text, time.monotonic()
                generation = lane.generation
            try:
                result = self._translate(channel, text)
            except Exception as exc:                    # noqa: BLE001
                log.info("边说边翻失败：%s", exc)
                result = None
            with self._cond:                            # 持锁回调：finish() 之后绝不再出旧结果
                if generation != lane.generation or self._stopped:
                    continue
                if not result:
                    lane.failures += 1
                    continue
                lane.failures = 0
                if lane.dst:
                    result = keep_head(lane.src, lane.dst, text, result)
                lane.src, lane.dst = text, result
                try:
                    self._on_result(channel, text, result)
                except Exception as exc:                # noqa: BLE001
                    log.info("边说边翻出口出错：%s", exc)
