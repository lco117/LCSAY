"""逐句同传：每定稿一句就翻译这一句，只发这一句的译文。

提示词形状见 `translator.SENTENCE_TEMPLATE`：一次请求只翻当前这一句，不带之前的内容，
没有数组分支 —— 没有"翻第几条"的歧义，也就没有白算。

并发：端点不限制并发（连打 10 次全 200），而坏时段单飞会雪崩
（3.94 s > 3.5 s 句间隔 → 滞后 27.9 s），2 路并发回到 4.0 s，所以默认 2 路。
翻译与发布是两条线程：发布要按 chatbox 的停留节流慢慢来，不能把翻译线程堵住。

输出策略：**乐观输出**（1.0.4 起）。
  旧版有三道守卫——回声（长度超源句 3 倍 / 命中元话语）、跑偏（目标语没有对应
  字符集）、撞车（与前一条译文相似度 ≥0.55）——判掉就不发。实测最伤人的是第一条：
  中→西里 27 个汉字译出来 103 字符，超过 len*3+20=101 就被整句吞掉，屏幕上只剩
  ASR 原文，看起来像"没翻译"。现在这三条降级为诊断标签（`last_window_reason`），
  只写 WARN 日志，译文照样发出去：发一条带瑕疵的译文，好过整句消失。
  真正会丢的只剩三种真故障：空译文、请求异常、翻译器缺席。

顺序只由发布线程保证：chatbox 只显示最新一条，乱序发等于说错话。
发布分两条道、各有一个线程：麦克风进 chatbox（要节流、要翻页），扬声器通道与
屏幕文字进窗口（立即送达）。两道各自保序，互不拖累。
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import board, langguess, mt_context, romanize, rules, sentence_pages
from .cache import TranslationCache
from .chunking import (
    MAX_LINES,
    Message,
    build_messages,
    cap_pages,
    format_pair,
    merge_bubble,
    resolve_separator,
    strip_tail_period,
)
from .settings import SERVICE_ENGINES
from .zhconv import for_translated

log = logging.getLogger("incr")

FULL_PAGE_CHARS = 144       # 到这个字数算「长条」，停满 page_hold_s

#: 出口回这个值表示「气泡正被手动修正，这条先别发」
HELD = object()

#: 发布道：mic 走 chatbox，window 是扬声器通道与屏幕文字
LANES = ("mic", "window")


#: 规则说这句不发（和「翻译失败」的 None 区分开）
_SKIPPED = ("", "", {})


def _lane(channel: str) -> str:
    return "mic" if channel in ("", "mic") else "window"


class _LaneQueue(queue.PriorityQueue):
    """待翻译队列：我自己说的话插到扬声器 / 屏幕文字前面，同一档内先进先出。

    原来是一条普通先进先出队列：公开房里扬声器一秒进好几句，我说的那句排在它们后面，
    翻出来就是「我上上上句」。停止用的 None 排在最后，已排的句子先翻完。
    """

    def __init__(self) -> None:
        super().__init__()
        self._tick = itertools.count()

    def put(self, item, block: bool = True, timeout: float | None = None) -> None:
        rank = 2 if item is None else 0 if _lane(getattr(item, "channel", "")) == "mic" else 1
        super().put((rank, next(self._tick), item), block, timeout)

    def get(self, block: bool = True, timeout: float | None = None):
        return super().get(block, timeout)[2]


@dataclass
class _Item:
    seq: float                                    # 分成几段翻的，后几段带小数
    src: str
    meta: dict = field(default_factory=dict)     # 例如 {"stt_ms": 420}
    # 这条句子来自哪一路：mic（我说的话）/ speaker（扬声器通道）/ ocr（屏幕文字）。
    # 通道只影响三件事：用哪个目标语言、去哪个出口、要不要并条节流。
    channel: str = "mic"
    order: int = 0                                # 在自己那条发布道里的序号
    #: 朗读要另一种语言时，为它单独翻译用的设置副本；None = 朗读气泡那份译文
    speech: object = None
    #: 气泡双语时第二种语言的设置副本
    second: object = None
    say_second: bool = False                      # 朗读读第二种那份（语言正好相同）
    silent: bool = False                          # 学习模式：这句不朗读


class IncrementalTranslator:
    """生命周期：begin → feed* → end。发布出去的内容不再改写（chatbox 撤不回）。"""

    def __init__(self, translator_factory, config_provider, on_published=None, send=None,
                 on_failed=None, on_idle=None, on_untranslated=None,
                 on_translated=None, on_speech_failed=None, on_skipped=None,
                 above: Callable[[], str] | None = None) -> None:
        self._translator_factory = translator_factory
        self._cfg = config_provider
        self.on_published = on_published      # callback(dst, src)，发布顺序调用
        self.send = send                      # callback(text, min_interval_s)，None = 只翻译不发
        #: 翻译没出结果时回调 (src, meta, channel)。窗口类出口靠它退回原文——
        #: 端点连不上就整条消失，用户只会看到「窗口里什么都没有」。
        self.on_failed = on_failed
        self.on_idle = on_idle                # 麦克风那条道上没有句子在路上了
        #: 麦克风那句没翻出来、改发了原文：callback(src, meta)
        self.on_untranslated = on_untranslated
        #: 麦克风那句的译文一好就按说话顺序回调 (dst)，不等 chatbox 节流。
        #: 持锁调用：里面只许入队。
        self.on_translated = on_translated
        #: 朗读那份单独的翻译没出结果时回调（气泡那份不受影响）
        self.on_speech_failed = on_speech_failed
        self.on_skipped = on_skipped
        #: 气泡里我说的话上面还要放的看板；分页时先给它留出地方
        self._above = above
        #: 气泡里现在这条还该停多久：下一条要等够这么久才发（按屏幕上这条的长度，不是下一条的）
        self._screen_hold = 0.0
        self._notify_lock = threading.Lock()  # on_published 不让两个发布线程同时进

        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._send_lock = threading.Lock()    # chatbox 节流是有状态的，发送必须串行
        self._q: queue.Queue = _LaneQueue()
        self._workers: list[threading.Thread] = []
        #: 每个会话一个停止事件：旧会话的线程只认自己那个，换会话后一律作废
        self._stop = threading.Event()
        self._epoch = 0                       # 每次 begin() 加一
        self._seq_base = 0

        self.active = False
        self.published: list[tuple[str, str]] = []   # (译文, 原文)
        self.failed: list[str] = []
        self.stats: dict = {}
        self._seq = 0
        self._reset_lanes_locked()
        # 屏幕上「当前这一条」的句子（**故意不随 begin() 清空**）：
        # 短句多的时候不换条，而是把下一句接在同一条后面再发一遍，
        # 屏幕上看到的是同一条气泡往下长。
        self._bubble: list[tuple[str, str]] = []
        self._bubble_text = ""
        self._bubble_at = 0.0
        #: 手动修正气泡期间扣住麦克风道
        self._held = threading.Event()
        #: 各声道刚翻过的几句，翻下一句时带上（按键说话一句一个会话，所以不随 begin() 清空）
        self._recent = mt_context.Recent()

    def hold(self) -> None:
        self._held.set()

    def release(self) -> None:
        """放行。改过的那条不能再往后接，下一句另起一条。"""
        self.forget_bubble()
        self._held.clear()

    def forget_bubble(self) -> None:
        """气泡清掉或改过了：下一句另起一条，别接在旧内容后面。"""
        with self._lock:
            self._bubble, self._bubble_text, self._bubble_at = [], "", 0.0

    def _wait_released(self) -> bool:
        """扣着就等。会话换了返回 False。"""
        stop = self._stop
        while self._held.is_set() and stop is self._stop and not stop.is_set():
            time.sleep(0.05)
        return stop is self._stop and not stop.is_set()

    # ---------- 配置 ----------
    def _settings(self):
        try:
            return self._cfg()
        except Exception:  # noqa: BLE001
            return None

    def _reset_lanes_locked(self) -> None:
        self._lane_seq = dict.fromkeys(LANES, 0)
        self._lane_next = dict.fromkeys(LANES, 0)
        self._lane_pending = dict.fromkeys(LANES, 0)
        self._results: dict[str, dict] = {lane: {} for lane in LANES}
        self._inflight = 0
        # 麦克风道：order -> (译文, 句号)；失败的译文是空串
        self._say: dict[int, tuple[str, object]] = {}
        self._say_next = 0

    def _say_locked(self, order: int, dst: str, line: object = None) -> None:
        self._say[order] = (dst, line)
        while self._say_next in self._say:
            text, said_line = self._say.pop(self._say_next)
            self._say_next += 1
            if text and self.on_translated is not None:
                try:
                    if said_line:
                        self.on_translated(text, said_line)     # 带句号：界面「TTS」列要对上这一行
                    else:
                        self.on_translated(text)
                except Exception:  # noqa: BLE001
                    pass

    def _done_locked(self, lane: str) -> bool:
        """一句走完（发出或失败）。返回麦克风道是否刚好清空。"""
        self._inflight = max(0, self._inflight - 1)
        self._lane_pending[lane] = max(0, self._lane_pending[lane] - 1)
        self._cv.notify_all()
        return lane == "mic" and self._lane_pending[lane] == 0

    def _notify_idle(self) -> None:
        if self.on_idle is not None:
            try:
                self.on_idle()
            except Exception:  # noqa: BLE001
                pass

    def unsent(self) -> int:
        """麦克风道上还没发出去的句子数。"""
        with self._lock:
            return self._lane_pending["mic"]

    # ---------- 生命周期 ----------
    def begin(self) -> dict:
        cfg = self._settings()
        concurrency = max(1, min(4, int(getattr(cfg, "concurrency", 2) or 1)))
        with self._lock:
            self._epoch += 1
            # 上一段还有句子在路上（停下马上又开始）：沿用同一批线程接着发，
            # 一句不丢，顺序不乱；只把本次会话的账目清零
            carry = self.active and self._inflight > 0
            if not carry:
                if self.active:
                    self._shutdown_locked()
                self._stop = threading.Event()
                self._q = _LaneQueue()
                self._seq = 0
                self._reset_lanes_locked()
            self._seq_base = self._seq
            self.published, self.failed = [], []
            self.stats = {"sentences": 0, "published": 0, "failed": 0, "retries": 0,
                          "guard_passed": 0, "pages_sent": 0, "multi_page": 0,
                          "pages_max": 0, "page_hist": {},
                          "req_ms": [], "started_at": time.time()}
            self._cache = TranslationCache(
                capacity=int(getattr(cfg, "cache_size", 512) or 0)
                if bool(getattr(cfg, "cache_enabled", True)) else 0)
            self.active = True
            if not carry:
                for i in range(concurrency):
                    t = threading.Thread(target=self._worker, args=(self._q, self._stop),
                                         name=f"incr-tr-{i}", daemon=True)
                    t.start()
                    self._workers.append(t)
                for lane in LANES:
                    threading.Thread(target=self._publish_loop, args=(lane, self._stop),
                                     name=f"incr-pub-{lane}", daemon=True).start()
        # 提前握手：别让第一句吃冷启动 —— 实测冷启动 11.4 s、热连接 0.28 s
        threading.Thread(target=self._warmup, name="incr-warmup", daemon=True).start()
        log.info("逐句同传启动：%d 路并发", concurrency)
        return {"ok": True, "concurrency": concurrency}

    def _warmup(self) -> None:
        try:
            translator = self._translator_factory()
        except Exception as exc:  # noqa: BLE001
            log.info("预热：拿不到翻译器（%s）", exc)
            return
        warmup = getattr(translator, "warmup", None)
        if callable(warmup):
            try:
                seconds = warmup()
                if isinstance(seconds, (int, float)) and seconds >= 0:
                    log.info("翻译端点预热完成，%.0f ms", seconds * 1000)
            except Exception:  # noqa: BLE001
                pass

    def feed(self, sentence: str, meta: dict | None = None,
             channel: str = "mic") -> None:
        """一句定稿就投进来。

        meta 会原样带到 `on_published`（界面上用它显示 STT 耗时）。
        """
        sentence = (sentence or "").strip()
        if not sentence:
            return
        channel = channel or "mic"
        speech = second = None
        raw = bool((meta or {}).get("raw"))       # 打字时选了不翻译：只有原文这一份
        if channel == "mic" and not raw:
            speech, second = self._speech_variant(), self._second_variant()
        silent = channel == "mic" and (self._foreign_voice(sentence) if raw
                                       else self._learning(sentence, meta))
        say_second = (speech is not None and second is not None
                      and speech.target_lang == second.target_lang and not silent)
        if say_second or silent:
            speech = None                         # 已经在翻了 / 不朗读，别为朗读再发一遍
        with self._lock:
            if not self.active:
                return
            item = _Item(seq=self._seq, src=sentence, meta=dict(meta or {}), channel=channel,
                         order=self._lane_seq[_lane(channel)], speech=speech,
                         second=second, say_second=say_second, silent=silent)
            self._seq += 1
            self._lane_seq[_lane(channel)] += 1
            self._lane_pending[_lane(channel)] += 1
            self._inflight += 1
            self.stats["sentences"] = self._seq - self._seq_base
            self.stats.setdefault("by_channel", {})
            self.stats["by_channel"][channel] = int(
                self.stats["by_channel"].get(channel, 0)) + 1
            self._q.put(item)
            if speech is not None:
                # 和气泡那份同时发，各走各的；算进 _inflight，收尾和换会话时不会把它丢掉
                self._inflight += 1
                threading.Thread(target=self._speak_apart, args=(item, self._stop),
                                 name="incr-speech", daemon=True).start()

    def _foreign_voice(self, sentence: str) -> bool:
        """不翻译的那句不是朗读声音会念的语言：硬念只会念错，不念。"""
        cfg = self._settings()
        lang = str(getattr(cfg, "tts_target_lang", "") or getattr(cfg, "target_lang", "") or "")
        return not langguess.matches(sentence, lang)

    def _learning(self, sentence: str, meta: dict | None) -> bool:
        """学习模式：我说的就是朗读用的那种语言（跟读练口语），不再念一遍。

        打字发的话是特意要念的，不算。
        """
        cfg = self._settings()
        if (cfg is None or not getattr(cfg, "tts_learning_mode", False)
                or not getattr(cfg, "tts_enabled", False) or (meta or {}).get("typed")):
            return False
        lang = str(getattr(cfg, "tts_target_lang", "") or getattr(cfg, "target_lang", "") or "")
        if not langguess.matches(sentence, lang):
            return False
        log.info("学习模式：识别到的就是朗读语言（%s），这句不朗读", lang)
        return True

    def _speech_variant(self):
        """朗读语言和气泡不同时，给朗读单独翻译用的设置副本。"""
        cfg = self._settings()
        if self.on_translated is None or not getattr(cfg, "tts_enabled", False):
            return None
        language = str(getattr(cfg, "tts_target_lang", "") or "")
        if not language or (language == getattr(cfg, "target_lang", "")
                            and getattr(cfg, "translate_enabled", True)):
            return None
        changed = copy.copy(cfg)
        changed.target_lang = language
        return changed

    def _second_variant(self):
        cfg = self._settings()
        language = str(getattr(cfg, "second_target", "") or "")
        if not language:
            return None
        changed = copy.copy(cfg)
        changed.target_lang = language
        return changed

    def _plan(self, item: _Item):
        """这一句按哪些规则办；扬声器通道、打字发的话不管。"""
        cfg = self._settings()
        if (_lane(item.channel) != "mic" or (item.meta or {}).get("typed")
                or not getattr(cfg, "rules_enabled", False)):
            return rules.Plan(item.src)
        return rules.plan(rules.clean(getattr(cfg, "rules", [])), item.src)

    def _attempt(self, item: _Item, wanted=None, plan: rules.Plan | None = None):
        """按规则翻一份；`_SKIPPED` = 规则说不发，None = 没翻出来。"""
        plan = plan or self._plan(item)
        if plan.skip:
            return _SKIPPED
        if plan.fixed is not None:
            pair = (plan.src, plan.src, dict(item.meta or {}))       # 固定内容不用翻
        else:
            pair = self._translate_one(dataclasses.replace(item, src=plan.src), wanted)
        if pair is None:
            return None
        dst = plan.finish(pair[0])
        if dst and _lane(item.channel) == "mic":
            # 气泡里换行是用来隔开两种译文的：一种译文自己带的换行改成空格，不然只剩第一行
            dst = " ".join(line.strip() for line in dst.splitlines() if line.strip())
        return _SKIPPED if dst is None else (dst, pair[1], pair[2])

    def _translate_one(self, item: _Item, wanted=None):
        """翻一份；出什么错都只算这一份没结果。"""
        if (item.meta or {}).get("raw"):
            return (item.src, item.src, dict(item.meta or {}, plain=True))
        if (wanted is not None and wanted.target_lang == getattr(wanted, "source_lang", "")
                and not getattr(wanted, "translate_enabled", True)):
            return (item.src, item.src, dict(item.meta or {}))   # 关着翻译、念原话
        if (wanted is None and _lane(item.channel) == "mic"
                and not getattr(self._settings(), "translate_enabled", True)):
            return (item.src, item.src, dict(item.meta or {}, plain=True))   # 只发原文
        try:
            return self._translate(item, wanted)
        except Exception as exc:  # noqa: BLE001
            log.info("逐句同传失败（原文 %d 字符）：%s", len(item.src or ""), exc)
            return None

    def _translate_item(self, item: _Item):
        """返回 (发出去的结果, 朗读用的那句)。一条气泡放不下的，在句末分成几段各翻各的。"""
        plan = self._plan(item)
        # 规则要在整句译文后面加字、或者整句换掉的，分开翻会加上好几遍
        whole = (_lane(item.channel) != "mic" or plan.skip or plan.fixed is not None
                 or any(r.action not in (rules.REPLACE, rules.SKIP) for r in plan.rules)
                 or len(sentence_pages.sentences(plan.src)) < 2)
        if whole:
            return self._translate_part(item, plan)
        chars, _lines = self._room()
        parts = sentence_pages.groups(plan.src, chars, self._unit(item, plan.src))
        got = self._translate_parts(item, plan, parts)
        if got is None:                           # 有一段没翻出来：整句再试一次
            return self._translate_part(item, plan)
        pairs = [pair for pair, _said in got]
        if any(pair is _SKIPPED for pair in pairs):
            return _SKIPPED, ""
        said = sentence_pages.join([said for _pair, said in got])
        if len(pairs) == 1:
            return pairs[0], said
        rows = [pair[0].split("\n") for pair in pairs]
        dst = "\n".join(sentence_pages.join(list(column)) for column in zip(*rows, strict=True))
        metrics = dict(pairs[0][2], pieces=[(pair[0], pair[1]) for pair in pairs])
        if spent := [ms for pair in pairs if (ms := pair[2].get("translate_ms")) is not None]:
            metrics["translate_ms"] = max(spent)
        return (dst, plan.src, metrics), said

    def _translate_parts(self, item: _Item, plan: rules.Plan, parts: list[str]) -> list | None:
        """几段同时翻。翻完发现一页还是放不下、里面又不止一句的，再分细一点。"""
        jobs = [(dataclasses.replace(item, seq=item.seq + i / len(parts)),
                 dataclasses.replace(plan, src=part, tail=plan.tail if i == len(parts) - 1 else ""))
                for i, part in enumerate(parts)]
        got: list = [None] * len(jobs)

        def run(index: int) -> None:
            try:
                got[index] = self._translate_part(*jobs[index])
            except Exception as exc:  # noqa: BLE001 - 这一段算没翻出来
                log.info("逐句同传 分段翻译失败：%r", exc)

        others = [threading.Thread(target=run, args=(i,), name="incr-part", daemon=True)
                  for i in range(1, len(jobs))]
        for thread in others:
            thread.start()
        run(0)
        for thread in others:
            thread.join()
        if any(one is None or one[0] is None for one in got):
            return None
        out: list = []
        chars, _lines = self._room()
        for (piece, its_plan), one in zip(jobs, got, strict=True):
            pair = one[0]
            if (pair is not _SKIPPED and len(sentence_pages.sentences(its_plan.src)) > 1
                    and (size := self._overflow(pair)) > 0):
                finer = sentence_pages.groups(its_plan.src, chars, size / len(its_plan.src), 2)
                more = self._translate_parts(piece, its_plan, finer)
                if more is None:
                    return None
                out.extend(more)
            else:
                out.append(one)
        shapes = {one[0][0].count("\n") for one in out if one[0] is not _SKIPPED}
        return out if len(shapes) <= 1 else None  # 有的段少了一种译文：对不齐

    def _room(self) -> tuple[int, int]:
        """我说的话一页最多几个字、几行（上面留着看板时要扣掉它）。"""
        limit = max(10, int(getattr(self._settings(), "chunk_limit", 140) or 140))
        above = self._above() if self._above is not None else ""
        return board.room(above, limit) if above else (limit, MAX_LINES)

    def _unit(self, item: _Item, src: str) -> float:
        """原话一个字，排进气泡大约占几个字。"""
        cfg = self._settings()
        if (item.meta or {}).get("raw") or not getattr(cfg, "translate_enabled", True):
            return 1.0
        unit = sentence_pages.growth(src, str(getattr(cfg, "target_lang", "") or ""))
        if item.second is not None:               # 两种译文翻页时不带原话
            return unit + sentence_pages.growth(
                src, str(getattr(item.second, "target_lang", "") or ""))
        return unit + (1.0 if getattr(cfg, "show_source", True) else 0.0)

    def _overflow(self, pair: tuple) -> int:
        """一页放不下时返回排好后总共多少字；放得下返回 0。"""
        pages = self._packer(bool(pair[2].get("raw")))[0]([(pair[0], pair[1])])
        return sum(len(page.text) for page in pages) if len(pages) > 1 else 0

    def _packer(self, raw: bool) -> tuple[Callable[[list[tuple[str, str]]], list[Message]], dict]:
        """按现在的设置把句子排成一页页气泡的函数，和它用的那组参数。"""
        cfg = self._settings()
        limit, lines = self._room()
        style: dict[str, Any] = {
            "limit": limit, "lines": lines,
            "show_source": bool(getattr(cfg, "show_source", True)),
            "separator": resolve_separator(getattr(cfg, "separator", "nl")),
            "source_first": bool(getattr(cfg, "source_first", False)),
            "romanize": None if raw else romanize.for_channel(cfg, "mic"),
            "source_romanize": None if raw else romanize.for_spoken(cfg)}
        return lambda items: build_messages(items, **style), style

    def _translate_part(self, item: _Item, plan: rules.Plan):
        """翻一段。双语时两个请求同时发。"""
        if item.second is None:
            pair = self._attempt(item, plan=plan)
            return pair, "" if pair is None else pair[0]
        box: list = []
        other = threading.Thread(
            target=lambda: box.append(self._attempt(item, item.second, plan)),
            name="incr-second", daemon=True)
        other.start()
        first = self._attempt(item, plan=plan)
        other.join()
        second = box[0] if box else None
        if first is _SKIPPED or second is _SKIPPED:
            return _SKIPPED, ""
        spoken = second if item.say_second else first
        said = "" if spoken is None else spoken[0]
        if first is None or second is None:       # 只成了一种：发成了的那种
            return first or second, said
        metrics = dict(first[2], bilingual=True)
        metrics["translate_ms"] = max(first[2].get("translate_ms") or 0,
                                      second[2].get("translate_ms") or 0)
        dst = strip_tail_period(first[0].strip()) + "\n" + second[0].strip()
        return (dst, first[1], metrics), said

    def _speak_apart(self, item: _Item, stop: threading.Event) -> None:
        pair = self._attempt(item, item.speech)
        dst = pair[0] if pair is not None else ""
        skipped = pair is _SKIPPED
        with self._cv:
            if stop is not self._stop:
                return                            # 会话已经换了：结果作废
            # 空串也要报，后面的句子在排它
            self._say_locked(item.order, dst, (item.meta or {}).get("line"))
            self._inflight = max(0, self._inflight - 1)
            self._cv.notify_all()
        if not dst and not skipped and self.on_speech_failed is not None:
            try:
                self.on_speech_failed()
            except Exception:  # noqa: BLE001
                pass

    def end(self, wait_s: float = 2.0) -> dict:
        """收尾：最多等 wait_s 秒，剩下的继续在后台发（chatbox 节流很慢）。"""
        with self._lock:
            if not self.active:
                return {"ok": True, "was_active": False, "snapshot": self.snapshot()}
            epoch = self._epoch
        deadline = time.time() + max(0.0, wait_s)
        with self._cv:
            while self._inflight > 0 and time.time() < deadline:
                self._cv.wait(timeout=min(0.2, max(0.01, deadline - time.time())))
            pending = self._inflight
        snap = self.snapshot()
        log.info("逐句同传收尾：已发 %d 句，失败 %d 句，仍在后台 %d 句",
                 snap["published"], snap["failed"], pending)
        if snap["pages_sent"]:
            log.info("逐句同传翻页：%d 页，多页 %d 批，单次最多 %d 页，分布 %s",
                     snap["pages_sent"], snap["multi_page"], snap["pages_max"],
                     snap["page_hist"])
        if pending == 0:
            with self._lock:
                if epoch == self._epoch and self._inflight == 0:
                    self._shutdown_locked()
        else:
            threading.Thread(target=self._drain_and_stop, args=(epoch,), name="incr-drain",
                             daemon=True).start()
        return {"ok": True, "was_active": True, "pending": pending,
                "published": list(self.published), "snapshot": snap}

    def wait_drained(self, timeout: float) -> bool:
        """等到所有句子都走完。超时或中途开了新会话返回 False。"""
        deadline = time.time() + max(0.0, timeout)
        with self._cv:
            epoch = self._epoch
            while self._inflight > 0 and epoch == self._epoch and time.time() < deadline:
                self._cv.wait(timeout=0.2)
            return self._inflight == 0 and epoch == self._epoch

    def reset(self) -> None:
        with self._lock:
            self.published, self.failed = [], []
            self._bubble, self._bubble_text, self._bubble_at = [], "", 0.0

    # ---------- 内部 ----------
    def _drain_and_stop(self, epoch: int) -> None:
        with self._cv:
            while self._inflight > 0 and epoch == self._epoch and self.active:
                self._cv.wait(timeout=0.5)
            if epoch == self._epoch and self.active:
                self._shutdown_locked()

    def _shutdown_locked(self) -> None:
        self.active = False
        self._stop.set()
        for _ in self._workers:
            self._q.put(None)
        self._workers = []

    def _worker(self, jobs: queue.Queue, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                item = jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                pair, said = self._translate_item(item)
            except Exception as exc:  # noqa: BLE001
                # 内存吃紧时这里什么都可能抛：线程不能死，更不能让这一句没有结果——
                # 发布线程按顺序等它，一句卡住后面全卡住，内存腾出来也不会自己好
                log.warning("逐句同传翻译线程出错，这句按失败处理：%r", exc)
                pair, said = None, ""
                if isinstance(exc, MemoryError):
                    stop.wait(0.5)
            with self._cv:
                if stop is not self._stop:
                    return                       # 会话已经换了：结果作废
                if pair is _SKIPPED:
                    self._results[_lane(item.channel)][item.order] = None    # 占位，不发
                elif pair is None:
                    self.failed.append(item.src)
                    self.stats["failed"] = len(self.failed)
                    if _lane(item.channel) == "mic":
                        # 翻不出来就发原文，对方至少看得到内容
                        self._results["mic"][item.order] = (
                            self._plan(item).src, "",
                            dict(item.meta or {}, channel="mic", untranslated=True), "mic")
                    else:
                        # 占位，避免发布线程卡在它身上
                        self._results[_lane(item.channel)][item.order] = None
                else:
                    dst, src, metrics = pair
                    metrics["channel"] = item.channel
                    self._results[_lane(item.channel)][item.order] = (
                        dst, src, metrics, item.channel)
                if _lane(item.channel) == "mic" and item.speech is None:
                    self._say_locked(item.order, "" if item.silent else said,
                                     (item.meta or {}).get("line"))
                self._cv.notify_all()
            # 回调放在锁外：出口可能同步进到引擎/界面，别在持锁时回调
            if pair is _SKIPPED and self.on_skipped is not None:
                try:
                    self.on_skipped()
                except Exception:               # noqa: BLE001
                    pass
            if pair is None and self.on_failed is not None:
                try:
                    self.on_failed(item.src, dict(item.meta or {}), item.channel)
                except Exception:               # noqa: BLE001
                    pass

    def _variant_for(self, channel: str):
        """按通道给翻译器一份改过目标语言的设置副本（None = 用原设置）。

        麦克风那条路的目标语言是"对方的语言"，扬声器通道那条路是"我的语言"，
        两条方向相反，必须使用各自的设置，不能共用。
        输出风格只属于"我说的话"：其它通道一律拿掉。
        """
        cfg = self._settings()
        if channel in ("", "mic"):
            return None
        if channel == "speaker":
            target = getattr(cfg, "speaker_target_lang", "")
            source = getattr(cfg, "speaker_source_lang", "")
        else:
            target = getattr(cfg, "ocr_target_lang", "")
            source = getattr(cfg, "ocr_source_lang", "")
        mine = getattr(cfg, "source_lang", "")
        target = target or getattr(cfg, "target_lang", "")
        # 机器翻译服务会把源语言当真，`auto` 要原样交给它自己判断
        detects = getattr(cfg, "engine", "") in SERVICE_ENGINES
        # 屏幕上什么文字都可能有（识别会自动换语言包），所以这一路的 `auto` 绝不能退回我的源语言
        keep_auto = detects or channel == "ocr"
        if not source or (source == "auto" and not keep_auto
                          and "zh-Hant" not in (target, mine)):
            source = mine
        # 涉及繁体时 `auto` 必须原样带过去：沿用我的源语言会被当成简繁互换而不翻译
        styled = bool(getattr(cfg, "active_style", ""))
        if not styled and target == getattr(cfg, "target_lang", "") and source == mine:
            return None
        changed = copy.copy(cfg)
        changed.target_lang = target
        changed.source_lang = source
        if styled:
            changed.output_style = ""
        return changed

    def as_is(self, channel: str, text: str, heard: str = "",
              target: str | None = None) -> str | None:
        """对方说的、屏幕上的字本来就是目标语言：不用翻译，返回可以直接显示的那份（只整理简繁）。

        要翻译的返回 None。中文再「翻译」成中文只会换几个字、多等一会儿，还白发一次请求；
        真实历史里扬声器通道有六成是这种句子。我自己说的话不走这里：气泡是给对方看的。
        """
        if _lane(channel) == "mic" or not getattr(self._settings(), "skip_same_lang", False):
            return None
        if target is None:
            wanted = self._variant_for(channel) or self._settings()
            target = str(getattr(wanted, "target_lang", "") or "")
        return for_translated(text, target) if langguess.already(text, target, heard) else None

    @staticmethod
    def _context_key(channel: str, cfg) -> tuple | None:
        """带前几句时按什么分开：声道、引擎、目标语言、风格都一样的才算。不该带的返回 None。

        换了引擎就重新攒：前几句是发给上一家的，不能转手给新的这家。
        机器翻译服务没有「上文」可带；屏幕上的字各是各的，也不带。
        """
        if (channel == "ocr" or getattr(cfg, "engine", "") in SERVICE_ENGINES
                or not getattr(cfg, "translate_context", False)):
            return None
        return (_lane(channel), *(str(getattr(cfg, name, "") or "") for name in (
            "engine", "base_url", "model", "target_lang", "active_style")))

    def context_for(self, channel: str, cfg) -> tuple[mt_context.Pair, ...]:
        """正在说的半句前面刚翻过的几句。"""
        key = self._context_key(channel, cfg)
        return () if key is None else self._recent.before(key)

    def _translate(self, item: _Item, variant=None):
        variant = variant or self._variant_for(item.channel)
        wanted = self._settings() if variant is None else variant
        target = str(getattr(wanted, "target_lang", "") or "")   # 缓存键要用
        same = self.as_is(item.channel, item.src, str((item.meta or {}).get("heard") or ""), target)
        if same is not None:
            with self._lock:
                self.stats["same_lang"] = int(self.stats.get("same_lang", 0)) + 1
            return (same, item.src, dict(item.meta or {}, translate_ms=0))
        style = str(getattr(wanted, "active_style", "") or "")
        context, mark = self._context_key(item.channel, wanted), (self._epoch, item.seq)
        before = () if context is None else self._recent.before(context, mark)
        # 带着上文翻的，换个话题意思可能就变了：不存、也不拿以前的来用；应声除外
        reusable = not before or mt_context.plain_reply(item.src)
        cached = self._cache.get(item.src, target, style) if reusable else None
        if cached is not None:
            if context is not None:
                self._recent.add(context, mark, item.src, cached)
            metrics = dict(item.meta or {})
            metrics["translate_ms"] = 0
            metrics["cached"] = True
            with self._lock:
                self.stats["cache_hits"] = int(self.stats.get("cache_hits", 0)) + 1
            return (cached, item.src, metrics)
        try:
            translator = self._translator_factory(variant)
        except TypeError:
            # 外部注入的 factory 可能只接受零参（测试与 CLI 里的简单实现）
            translator = self._translator_factory()
        # 查缓存之后用户可能刚换了风格：存缓存要按翻译器实际用的那个
        style = str(getattr(getattr(translator, "cfg", None), "style", style) or "")
        t0 = time.time()
        translate_window = getattr(translator, "translate_window", None)
        if translate_window is None:
            log.info("翻译器没有 translate_window，跳过这一句")
            return None

        # 单句总时限：排在后面的句子都在等它，两次尝试加重连不能各拿一份超时
        budget = float(getattr(self._settings(), "timeout_s", 12.0) or 12.0)
        deadline = time.monotonic() + budget
        try:
            translator.deadline = deadline
            translator.context = before
        except Exception:  # noqa: BLE001
            pass

        # 没拿到结果就再试一次。
        # （撞车校验已随乐观输出移除：用户会说重复的话，那不该算失败。）
        reason = ""
        for index in range(2):
            if index and time.monotonic() >= deadline:
                log.warning("逐句同传 超过单句时限（%.0f s），不再重试", budget)
                break
            if index:
                self._note_retry(f"没拿到译文（{reason}）")
            try:
                translator.last_window_reason = ""
            except Exception:  # noqa: BLE001
                pass
            got = translate_window(item.src)
            if got is None:
                # 只有"真的没拿到东西"才走到这里：空译文 / 请求异常 / 翻译器缺席。
                # 守卫已经没权力丢句子了（见模块头「乐观输出」）。
                reason = str(getattr(translator, "last_window_reason", "") or "empty")
                with self._lock:
                    self.stats["window_rejected"] = int(
                        self.stats.get("window_rejected", 0)) + 1
                log.warning("逐句同传 第 %d 次尝试无结果（%s）：原文 %d 字符",
                            index + 1, reason, len(item.src))
                continue
            # 诊断标签只进日志：照发。
            note = str(getattr(translator, "last_window_reason", "") or "")
            if note:
                with self._lock:
                    self.stats["guard_passed"] = int(self.stats.get("guard_passed", 0)) + 1
                # 说的本来就是目标语言，译文和原文一样是应该的，不算异常
                expected = note == "untranslated" and langguess.matches(
                    item.src, str(getattr(self._settings(), "target_lang", "") or ""))
                log.log(logging.INFO if expected else logging.WARNING,
                        "逐句同传 照发（诊断 %s）：原文 %d 字符，译文 %d 字符",
                        note, len(item.src), len(got[1]))
            ms = (time.time() - t0) * 1000
            # translate_window 返回 (原文, 译文)，本模块内部统一 (译文, 原文)
            dst, src = got[1], got[0]
            with self._lock:
                self.stats.setdefault("req_ms", []).append(round(ms))
                self.stats["window_1out"] = int(self.stats.get("window_1out", 0)) + 1
                if index:
                    self.stats["retried_ok"] = int(self.stats.get("retried_ok", 0)) + 1
            metrics = dict(item.meta or {})
            metrics["translate_ms"] = round(ms)
            if note != "repeat" and reusable:     # 压短过的复读结果不留着复用
                self._cache.put(item.src, target, dst, style)
            if not note and context is not None:
                self._recent.add(context, mark, src, dst)
            return (dst, src, metrics)
        return None

    def _note_retry(self, why: str) -> None:
        with self._lock:
            self.stats["retries"] = int(self.stats.get("retries", 0)) + 1
        log.info("逐句同传重试：%s", why)

    # ---------- 发布 ----------
    def _publish_loop(self, lane: str, stop: threading.Event) -> None:
        """发布线程：中途出了意外（内存吃紧等）就歇一下重新进，不能死——死了整条队就停了。"""
        while not stop.is_set():
            try:
                self._publish_loop_run(lane, stop)
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("逐句同传发布线程出错，稍后重来：%r", exc)
                stop.wait(0.5)

    def _publish_loop_run(self, lane: str, stop: threading.Event) -> None:
        cfg = self._settings()
        max_n = max(1, int(getattr(cfg, "batch_sentences", 3) or 1)) if lane == "mic" else 1
        hold = 0.4
        went_idle = False

        def take_ready(limit: int) -> list[tuple[str, str, dict]]:
            """取已就绪的结果，最多 limit 条（并条上限要按累计条数算）。"""
            nonlocal went_idle
            out: list[tuple[str, str, dict]] = []
            ready = self._results[lane]
            while self._lane_next[lane] in ready and len(out) < max(0, limit):
                item = ready.pop(self._lane_next[lane])
                self._lane_next[lane] += 1
                if item and item[0]:
                    out.append(item)
                else:                     # 翻译失败的那句：不发，只记账
                    went_idle = self._done_locked(lane) or went_idle
            return out

        while not stop.is_set():
            with self._cv:
                while (self._lane_next[lane] not in self._results[lane]
                       and not stop.is_set()):
                    self._cv.wait(timeout=0.2)
                if stop is not self._stop:
                    return
                batch = take_ready(max_n)
                # 再等一小会儿，把紧随其后的短句凑进同一条消息（1 句一条时不等）
                while max_n > 1 and len(batch) < max_n and not stop.is_set():
                    if self._lane_next[lane] in self._results[lane]:
                        batch += take_ready(max_n - len(batch))
                        continue
                    if not self._cv.wait(timeout=hold):
                        break
                    batch += take_ready(max_n - len(batch))
            if not batch:
                if went_idle:
                    went_idle = False
                    self._notify_idle()
                continue
            try:
                self._emit_pairs(batch)
            except Exception as exc:  # noqa: BLE001
                log.info("同传发送失败：%s", exc)
            for dst, src, metrics, *_ in batch:
                failed = bool(metrics.get("untranslated"))
                with self._cv:
                    if stop is not self._stop:
                        return
                    if not failed:
                        self.published.append((dst, src))
                        self.stats["published"] = len(self.published)
                callback = self.on_untranslated if failed else self.on_published
                if callback is not None:
                    try:
                        with self._notify_lock:
                            if failed:
                                callback(dst, metrics)
                            else:
                                callback(dst, src, metrics)
                    except Exception:  # noqa: BLE001
                        pass
                # 回调跑完才算走完：wait_drained 之后账目必须是齐的
                with self._cv:
                    if stop is not self._stop:
                        return
                    went_idle = self._done_locked(lane) or went_idle
            if went_idle:
                went_idle = False
                self._notify_idle()
            log.info("逐句同传 已发 %d 句 [%d 字符]",
                     len(batch), sum(len(item[0]) for item in batch))

    def _send_safe(self, text: str, gap: float, channel: str, **extra):
        """调用出口。老的三参 / 二参实现（测试与外部注入）自动兼容。

        extra 是窗口类通道才有的附加信息（原句 src、OCR 的本次令牌 token），
        出口不认识这些参数时退回老签名。
        """
        send = self.send
        if send is None:
            return None
        extra = {k: v for k, v in extra.items() if v is not None}
        if extra:
            try:
                return send(text, gap, channel=channel, **extra)
            except TypeError:
                pass
        try:
            return send(text, gap, channel=channel)
        except TypeError:
            return send(text, gap)

    def _emit_pairs(self, pairs: list[tuple]) -> int:
        """把若干句一起发出去。

        同一批可能混着两条通道（麦克风的话和扬声器通道的话挨着定稿），
        所以先按通道拆开，各走各的：麦克风进 chatbox（并条 + 节流），
        扬声器通道只送固定窗口（不并条、不节流）。
        """
        if not pairs:
            return 0
        grouped: dict[str, list[tuple]] = {}
        for item in pairs:
            channel = item[3] if len(item) > 3 else "mic"
            grouped.setdefault(channel, []).append(item)
        grew = 0
        for channel, group in grouped.items():
            count = len(group)
            try:
                grew += self._emit_channel(channel, group)
            except Exception as exc:  # noqa: BLE001
                log.info("通道 %s 发送失败：%s", channel, exc)
            pairs.extend(group[count:])       # 翻页时顺手拼进来的几句：由发布线程一起记账
        return grew

    def _emit_channel(self, channel: str, originals: list[tuple]) -> int:
        cfg = self._settings()
        show_source = bool(getattr(cfg, "show_source", True))
        source_first = bool(getattr(cfg, "source_first", False))
        max_n = max(1, int(getattr(cfg, "batch_sentences", 3) or 1))
        sep = resolve_separator(getattr(cfg, "separator", "nl"))

        if channel != "mic":
            # 扬声器通道 / 屏幕文字的出口是屏幕上的窗口，不是 chatbox：
            # - 不并条、不分页、不节流：**一句译文就是一次投递**，并带上它的原句，
            #   窗口按原句把译文挂到对应那一行下面（以前按换行拆开再 FIFO 配对，
            #   并条 / 分页一出现就整体错位）；
            # - 不拼 "(原文)"：窗口自己就有原文行；
            # - 不碰 `_bubble`：那是麦克风 chatbox 的「上一条」，扬声器的句子写进去
            #   会被当成前缀并进下一条 VRChat 气泡发出去。
            for dst, src, meta, *_ in originals:
                meta["channel"] = channel
                got = self._send_safe(dst, 0.0, channel, src=src,
                                      token=meta.get("token"), line=meta.get("line"))
                if got:
                    meta["chatbox"] = [got]
            return 0

        if not self._wait_released():
            return 0
        stop = self._stop
        # 分成几段翻的，一段一页；算「一条放几句」时还是一句
        pairs = [pair for dst, src, meta, *_ in originals
                 for pair in meta.get("pieces") or [(dst, src)]]
        prefix = self._bubble_prefix(cfg, len(originals), max_n)
        # 里面混着没翻译的原文时不注音：那不是目标语言
        raw = any(meta.get("untranslated") or meta.get("raw") for _d, _s, meta, *_ in originals)
        pack, style = self._packer(raw)
        limit, pinyin, spoken = style["limit"], style["romanize"], style["source_romanize"]

        def plain_of(items: list[tuple[str, str]]) -> str:
            return sep.join(format_pair(t, s, show_source, source_first=source_first)
                            for t, s in items)

        display, grew = merge_bubble(prefix, pairs, max_pairs=max_n, **style)
        messages = pack(display)
        if prefix and not grew and len(messages) > 1:
            # 这几句自己就要翻页：先填满屏幕上那条剩下的地方，再接着往后翻
            joined_up = pack([*prefix, *pairs])
            if joined_up[0].text != pack(prefix)[0].text:
                messages, display, grew = joined_up, [*prefix, *pairs], True
        max_pages = int(getattr(cfg, "page_max", 10) or 0)
        if max_pages > 0:
            capped = cap_pages(messages, max_pages, limit)
            if len(capped) != len(messages):
                log.info("逐句同传 页数上限：%d 页截断到 %d 页（page_max=%d）",
                         len(messages), len(capped), max_pages)
            messages = capped
        if len(messages) > 1:
            log.info("逐句同传 翻页：%d 页（%s 字符）",
                     len(messages), " / ".join(str(len(m.text)) for m in messages))
        self._count_pages(len(messages))
        tail = self._tail_pairs(messages, pack)
        below = int(getattr(cfg, "merge_below_chars", 50) or 0)

        def has_room(items: list[tuple[str, str]]) -> bool:
            return len(items) < max_n and len(plain_of(items)) < below

        def note(extra: list[tuple] | None = None) -> None:
            shown = tail if len(messages) > 1 else display
            if extra:
                shown = [*tail, *((d, s) for d, s, *_ in extra)]
            # 「短句并条」按说了多少话算，拼音那一行不占这个额度
            text = plain_of(shown) if pinyin or spoken else messages[-1].text
            self._note_bubble(shown, text)

        if self.send is None:
            for msg in messages:
                log.info("不发送（已关闭 OSC）[%d 字符]", len(msg.text))
            note()
            return len(prefix) if grew else 0

        floor = float(getattr(cfg, "min_interval_s", 3.5) or 0.0)
        full = float(getattr(cfg, "page_hold_s", 5.0) or 0.0)
        sent_items: list = []
        sources = tuple(src for _dst, src, *_ in originals)
        joined: list[tuple] = []                 # 最后一页发出前拼进来的句子

        def top_up() -> tuple[str, tuple[str, ...]]:
            """最后一页停够时间、马上要发了：排队的下一句放得下就一起放进这一页。"""
            if tail:
                joined.extend(self._take_fitting(stop, tail, has_room, pack))
            if not joined:
                return messages[-1].text, sources
            messages[-1] = pack([*tail, *((d, s) for d, s, *_ in joined)])[0]
            log.info("逐句同传 翻页：最后一页接上 %d 句（%d 字符）",
                     len(joined), len(messages[-1].text))
            return messages[-1].text, (*sources, *(src for _dst, src, *_ in joined))

        with self._send_lock:
            for number, msg in enumerate(messages, 1):
                gap = self._screen_hold
                paging = {"page": number, "pages": len(messages), "sources": sources,
                          "late": top_up if 1 < number == len(messages) else None}
                got = self._send_safe(msg.text, gap, channel, **paging)
                while got is HELD:               # 排队等节流时用户开始改气泡了
                    if not self._wait_released():
                        return 0
                    if not sent_items:           # 一页还没出去：重新排版，别接在旧的后面
                        break
                    got = self._send_safe(msg.text, gap, channel, **paging)
                if got is HELD:
                    break
                self._screen_hold = self._hold_for(messages[number - 1].text, floor, full)
                if got:
                    sent_items.append(got)
        if got is HELD:
            return self._emit_channel(channel, originals)
        if sent_items:
            for _dst, _src, meta, *_ in originals:
                meta["channel"] = channel
                meta["chatbox"] = list(sent_items)
        for _dst, _src, meta, *_ in joined:
            meta["channel"] = channel
            if sent_items:
                meta["chatbox"] = sent_items[-1:]
        if joined:
            originals.extend(joined)
        note(joined)
        return len(prefix) if grew else 0

    @staticmethod
    def _tail_pairs(messages: list[Message], pack) -> list[tuple[str, str]]:
        """翻页的最后一页拆成能接着往下排的句对；只有一页、或排不回原样时返回空。"""
        if len(messages) < 2:
            return []
        last = messages[-1]
        for pairs in (list(last.pairs), [(last.text, "")]):
            again = pack(pairs)
            if len(again) == 1 and again[0].text == last.text:
                return pairs
        return []

    def _take_fitting(self, stop: threading.Event, tail: list[tuple[str, str]], has_room,
                      pack) -> list[tuple]:
        """取走排在后面、已经翻好、和 `tail` 放得进同一页的句子。取走的要由调用方记账。"""
        taken: list[tuple] = []
        with self._cv:
            ready = self._results["mic"]
            while stop is self._stop and has_room([*tail, *((d, s) for d, s, *_ in taken)]):
                item = ready.get(self._lane_next["mic"])
                # 翻译失败、规则说不发的留给发布线程处理
                if not item or not item[0] or item[2].get("untranslated"):
                    break
                pairs = [*tail, *((d, s) for d, s, *_ in taken), (item[0], item[1])]
                if len(pack(pairs)) != 1:
                    break
                ready.pop(self._lane_next["mic"])
                self._lane_next["mic"] += 1
                taken.append(item)
        return taken

    def replay(self, texts: list[str], send: Callable[[str, float], object]) -> None:
        """把发过的几页按翻页节奏再发一遍；和正常发送排同一把锁，停留时间接着算。"""
        cfg = self._settings()
        floor = float(getattr(cfg, "min_interval_s", 3.5) or 0.0)
        full = float(getattr(cfg, "page_hold_s", 5.0) or 0.0)
        with self._send_lock:
            for text in texts:
                if send(text, self._screen_hold) is HELD:
                    break
                self._screen_hold = self._hold_for(text, floor, full)
        self.forget_bubble()

    def _count_pages(self, pages: int) -> None:
        """记一次发送占了几页。

        直方图按 1 / 2 / 3 / 4+ 分桶：`page_max` 该给到几页取决于实际分布，
        只看平均值会漏掉「偶尔一条 6 页」这种真正拖住发布线程的情况。
        """
        if pages <= 0:
            return
        key = "4+" if pages >= 4 else str(pages)
        with self._lock:
            self.stats["pages_sent"] = int(self.stats.get("pages_sent", 0)) + pages
            self.stats["pages_max"] = max(int(self.stats.get("pages_max", 0)), pages)
            if pages > 1:
                self.stats["multi_page"] = int(self.stats.get("multi_page", 0)) + 1
            hist = self.stats.setdefault("page_hist", {})
            hist[key] = int(hist.get(key, 0)) + 1

    def _bubble_prefix(self, cfg, count: int, max_n: int):
        """这一批该不该接在上一条后面；要接就返回上一条的句子，否则返回空。

        三道闸：上一条字数够长了不再接、隔太久不再接（怕粘不相干的话）、
        句数超上限不再接（`batch_sentences` 就是「同时显示几句」）。
        上一条是翻页剩下的最后一页时也一样：剩下的字和那半句都照常算。
        """
        below = int(getattr(cfg, "merge_below_chars", 50) or 0)
        if below <= 0:
            return []
        max_age = 20.0
        with self._lock:
            bubble = list(self._bubble)
            text = self._bubble_text
            at = self._bubble_at
        if not bubble or not text:
            return []
        if len(text) >= below:
            return []
        if max_age > 0 and (time.time() - at) > max_age:
            return []
        if len(bubble) + count > max_n:
            return []
        return bubble

    def _note_bubble(self, shown: list[tuple[str, str]], text: str) -> None:
        """记下屏幕上现在这条是什么（翻页时是最后一页），下一次才知道能不能往上接。"""
        with self._lock:
            self._bubble = list(shown)
            self._bubble_text = text if shown else ""
            self._bubble_at = time.time()

    @staticmethod
    def _hold_for(text: str, floor: float, full: float) -> float:
        """这一条在气泡里要停多久：从配置的最短停留 `floor` 起，越长停越久，
        满一页（约 140 字）停 `full` 秒；`full` 比最短停留还小就一律停最短停留。"""
        full = max(floor, full)
        ratio = min(1.0, len(text) / FULL_PAGE_CHARS)
        return floor + (full - floor) * ratio

    # ---------- 观测 ----------
    def snapshot(self) -> dict:
        with self._lock:
            ms = list(self.stats.get("req_ms") or [])
            return {
                "active": bool(self.active),
                "published": len(self.published),
                "failed": len(self.failed),
                "sentences": int(self.stats.get("sentences", 0)),
                "inflight": int(self._inflight),
                "retries": int(self.stats.get("retries", 0)),
                "window_rejected": int(self.stats.get("window_rejected", 0)),
                "guard_passed": int(self.stats.get("guard_passed", 0)),
                "pages_sent": int(self.stats.get("pages_sent", 0)),
                "multi_page": int(self.stats.get("multi_page", 0)),
                "pages_max": int(self.stats.get("pages_max", 0)),
                "page_hist": dict(self.stats.get("page_hist") or {}),
                "retried_ok": int(self.stats.get("retried_ok", 0)),
                "by_channel": dict(self.stats.get("by_channel") or {}),
                "cache_hits": int(self.stats.get("cache_hits", 0)),
                "cache": (self._cache.snapshot() if getattr(self, "_cache", None) else {}),
                "avg_ms": round(sum(ms) / len(ms)) if ms else 0,
                "bubble_chars": len(self._bubble_text),
                "bubble_pairs": len(self._bubble),
                "last": (self.published[-1] if self.published else None),
            }
