"""Qwen3-ASR 的「伪流式」封装：滚动窗口重解码，边说边出字。

为什么需要这一层（实测，transcribe.cpp 0.4.2 + Qwen3-ASR-0.6B-Q8_0）：
  * `model.capabilities.supports_streaming == False`
  * `session.stream()` 直接抛 `NotImplementedByModel`
  * `transcript_prefix` 也不支持，没法把已识别文本当续接上下文
所以「边说边出」只能靠：把「当前这一句还没说完的音频」每 step_ms 整段重识别一次，
再用「相邻两次结果的最长公共前缀」区分「已经稳定」和「还在猜」的部分。
稳定部分给 UI 当正式字幕，不稳定部分当浅色预览 —— 即 Whisper-Streaming 那套。

对外接口：
    asr = RollingStreamASR(Qwen3ASR(gguf, backend="vulkan"))
    asr.on_partial = lambda stable, tentative: ...
    asr.on_final   = lambda text: ...            # 一句结束（静音达标或窗口溢出）
    asr.start(); asr.feed(chunk); asr.stop()

线程模型：feed() 只入队，绝不阻塞采集回调；解码在内部工作线程里按 step_ms 节流。

省资源（不动定稿精度）：
  * 上次预览之后没进新的人声（句中停顿）就不再预览 —— 同一段音频再解一遍结果一样；
  * 两次预览之间至少隔「这一窗预计解码耗时 × (1/max_duty − 1)」：句子越长、解一次越久，
    刷得越疏，识别占显卡 / CPU 的时间比例不超过 max_duty。预计耗时按「每秒音频花多少
    毫秒」× 当前窗口长度算，新一句开头窗口短，照样按 step_ms 快刷，首字不变慢。
  定稿那一次照旧整句解码、必须等到，所以最终文本和不省时一样。
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import numpy as np

from .vad import BLOCK_SAMPLES, SAMPLE_RATE
from .voice_split import Voice

log = logging.getLogger("stream_asr")
#: 队里最多攒这么多秒没处理的音频，超了从最旧的丢起（识别线程落后太多时止损）
MAX_BACKLOG_S = 60.0
# 一窗里至少要有这么多毫秒的人声才值得解码/定稿。250 ms ≈ 三四个字的音量，
# 比一声咳嗽/键盘声长，又短于 min_decode_ms（400 ms）要求的窗口长度，不会误伤
# 正常说话的开头。
MIN_VOICED_MS = 250.0
#: 接连两次预览都有、并且至少这么长的一段，才算「认出来过」（汉字数；字母按 0.4 个算）
LOST_MIN_WEIGHT = 5.0
#: 定稿里连着的一段对得上这个比例，就算还在（只是改了几个字），不算丢
LOST_KEEP = 0.4
#: 至少这么多回接连两次的预览里都有它，才值得切开去找
LOST_MIN_SEEN = 2
#: 真丢了一句的话，切开后两半的字加起来会明显比定稿多：至少多到这个倍数
LOST_GROWTH = 1.25
#: 找回来最多试几个停顿处（每次要多识别一遍前半段）
RESCUE_TRIES = 3
#: 切开时，后半句的开头和切开前的预览至少有这么长一段相同，才算认出来过（算法同上）
SHARED_MIN_WEIGHT = 2.0
#: 识别跟不上时排着队的声音再多，也不当成这么久以前说的
SAID_AGO_MAX_S = 30.0
#: 记最近这么多份识别结果各是什么语言：一句话切成几半、加上预览，也到不了这么多
HEARD_KEEP = 24
#: 在句号处切开时，前半句至少这么长：只有一声「嗯。」不值得单独一行
STOP_MIN_S = 1.5
#: 同上：切点附近最多试几处；切开后前半段认出的字和原来的至少这么像，才算切准了
STOP_TRIES, STOP_SAME = 3, 0.85
#: 句子说完了的标点。英文的点后面要有空格：小数、网址里的不算，「Mr.」这类缩写也不算
_STOP = re.compile(r"[。！？!?]+[」』”’\"')）]*"
                   r"|(?<=\w\w)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bDr)\.(?!\.)[”’\"')]*(?=\s|$)")
#: 半句的停顿：一直说不停、又没有句号时退而求其次
_CLAUSE = re.compile(r"[，、；：;:]+|,(?=\s)")
#: 比说话声低这么多就算安静
SILENCE_BELOW_DB = 30.0
#: 两段字有这么大比例对得上，就算说的是同一句（唱歌时每遍认出来的都不太一样，不能太严）
SAME_WORDS = 0.3
#: 按方向分开后，每个人至少认出这么多内容才算真有两个人
SPLIT_MIN_WEIGHT = 2.0
#: 下面三条不满足就是拆坏了（一个人的话被拆成两半、漏过去的残音认成一堆字），保持一句：
#: 其中一边至少有这么多是混着认时没有的；
SPLIT_MIN_NEW = 4.0
#: 两边一样的字最多占短的那边这么多；
SPLIT_MAX_SHARED = 0.35
#: 每边不重复的三字组合至少占这么多（少了就是在绕圈重复）
SPLIT_MIN_VARIED = 0.75
#: 分开后有一边只是应声：说话的那边认出的内容至少有混着认时的这么多，才敢只留他那边
SPLIT_KEEP = 0.8
#: 应声用的字和写法（整段全是这些才算，「啊，对」不算）
SOUND_CHARS = frozenset("哦噢喔嗷啊呀嗯唔呃额诶欸哎唉哈呵嘿嘻哼哇呜哟嚯"
                        "うんあおえへはふわぁぉぇっーウンアオエヘハフワァォェッ아어오음와하흠우ㅋㅎ")
SOUND_RUNS = (r"u+h+|u+m+|m{2,}|h+m+|m+h+m+|a+h+|a{2,}|o+h+|o{2,}|e+h+|h+u+h+|(?:ha)+h*"
              r"|(?:he){2,}h*|w+o+w+|w+o+a+h*|a+w+|u+g+h+")


def longest_common_prefix(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


def letters_of(text: str) -> str:
    """只留文字和数字，小写：标点、空格、大小写改来改去不算丢字。"""
    return "".join(ch for ch in text.lower() if unicodedata.category(ch)[0] in "LN")


def shared_tail(before: str, text: str) -> str:
    """`before` 里从哪儿起和 `text` 的开头对得上，返回那一段到结尾；对不上返回空串。

    一两个字碰巧相同不算（「嗯」「我」到处都有）。"""
    best, size = "", 0
    for start in range(len(before)):
        same = longest_common_prefix(before[start:], text)
        if len(same) > size and weight_of(letters_of(same)) >= SHARED_MIN_WEIGHT:
            best, size = before[start:], len(same)
    return best


def only_sounds(text: str) -> bool:
    """只是「哦哦」「啊啊」、uh-huh、哈哈这类应声，没说出话来。"""
    words = re.findall(r"[a-z]+|[^\W_a-z]", text.casefold())
    return bool(words) and all(word in SOUND_CHARS or re.fullmatch(SOUND_RUNS, word)
                               for word in words)


def weight_of(run: str) -> float:
    """这一段有多少内容：一个汉字、假名、韩文算 1，拼音文字一个字母算 0.4。"""
    return sum(1.0 if ord(ch) >= 0x1100 else 0.4 for ch in run)


def likeness(text: str, run: str) -> float:
    """`run` 里有多大比例还在 `text` 里；一两个字母碰巧相同的不算。"""
    blocks = SequenceMatcher(None, run, text, autojunk=False).get_matching_blocks()
    same = (weight_of(run[block.a:block.a + block.size]) for block in blocks)
    return sum(w for w in same if w >= 1.5) / max(weight_of(run), 0.1)


def opening_gone(before: str, now: str) -> bool:
    """`before` 开头那句在 `now` 里整段找不着了（`now` 从 `before` 后面的话开始，或者全换了）。"""
    gone = before[:len(before) - len(shared_tail(before, now))]
    return weight_of(gone) >= LOST_MIN_WEIGHT and likeness(now, gone) < SAME_WORDS


def inner_stops(text: str, marks: re.Pattern[str] = _STOP) -> list[int]:
    """`text` 中间哪几处说完了一句（标点后面的位置），后面还得有话。从后往前排。"""
    return [m.end() for m in marks.finditer(text) if letters_of(text[m.end():])][::-1]


def ends_sentence(text: str) -> bool:
    """最后停在句号、问号、感叹号上。"""
    text = text.rstrip()
    return any(m.end() == len(text) for m in _STOP.finditer(text))


def contains_most(text: str, run: str) -> bool:
    """`run` 是不是（哪怕改了几个字）还在 `text` 里。"""
    blocks = SequenceMatcher(None, run, text, autojunk=False).get_matching_blocks()
    return max(block.size for block in blocks) >= max(2.0, len(run) * LOST_KEEP)


def shared_weight(text: str, other: str) -> float:
    """`text` 里有多少内容也在 `other` 里（按顺序对）。零散碰上的单字、短字母不算。"""
    total = 0.0
    for block in SequenceMatcher(None, text, other, autojunk=False).get_matching_blocks():
        run = weight_of(text[block.a:block.a + block.size])
        if run >= 1.6:
            total += run
    return total


def varied(text: str) -> float:
    """不重复的三字组合占多少：绕圈重复的幻觉很低。"""
    count = len(text) - 2
    return len({text[i:i + 3] for i in range(count)}) / count if count > 0 else 1.0


def quiet_points(audio: np.ndarray, floor: int, end: int) -> list[int]:
    """音量低下去的地方（采样位置），两头各留 `floor`，不晚于 `end`。

    看音量不看人声概率：抢话时一直有人在说，人声概率不会掉下来。
    """
    blocks = audio.size // BLOCK_SAMPLES
    if blocks < 8:
        return []
    frames = audio[:blocks * BLOCK_SAMPLES].astype(np.float64).reshape(blocks, BLOCK_SAMPLES)
    loud = 20.0 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-6)
    smooth = np.convolve(loud, np.ones(5) / 5.0, "same")
    quiet, loudest = np.percentile(smooth, (25, 90))
    # 留点余量：一样响的地方不算安静。静音占到四分之一以上时那条线会落到底，改看比说话声低多少
    low = smooth < max(quiet - 0.1, loudest - SILENCE_BELOW_DB)
    out, start = [], -1
    for i in range(blocks + 1):
        inside = i < blocks and bool(low[i])
        if inside and start < 0:
            start = i
        elif not inside and start >= 0:
            point = (start + int(np.argmin(smooth[start:i]))) * BLOCK_SAMPLES
            if floor <= point <= min(end, audio.size - floor):
                out.append(point)
            start = -1
    return out


def onset(audio: np.ndarray) -> int:
    """从哪儿开始有像样的声音（采样位置）：排两个人谁先开口用。"""
    blocks = audio.size // BLOCK_SAMPLES
    if not blocks:
        return 0
    grid = audio[:blocks * BLOCK_SAMPLES].reshape(blocks, BLOCK_SAMPLES)
    loud = np.sqrt((grid ** 2).mean(axis=1))
    return int(np.argmax(loud >= 0.3 * loud.max())) * BLOCK_SAMPLES


@dataclass
class RollingConfig:
    step_ms: int = 400            # 重解码节奏（vulkan 3 s 窗口约 106 ms，占空比 ~35%）
    max_window_s: float = 5.0     # 单句上限：一直说不停时到这么多秒强制定稿
    min_decode_ms: float = 400.0  # 音频不足就不解码（太短模型会乱猜）
    min_silence_ms: float = 300.0 # 静音到这么久就定稿
    silence_rms: float = 0.006    # 静音判定阈值
    live: bool = True             # False 时不启线程，测试/manual 用 poll() 驱动
    # 以下三项只在传入 VAD 时生效（扬声器通道）：回环里有背景音乐、多人抢话，
    # 能量阈值几乎永远不「静音」，句界改看 Silero 的人声概率。
    vad_start: float = 0.5        # 还没开口时，概率达到这个值才算人声
    vad_end: float = 0.35         # 已经在说话时，概率低于这个值才算停顿（迟滞）
    valley_ms: float = 150.0      # 超长句强切时，要找的停顿至少这么长
    #: 预览解码占用时间的上限（0~1；1 = 不限，只按 step_ms）。只管预览，不管定稿。
    max_duty: float = 0.35
    #: 只在给了 `turn_end` 时生效：它说「还没说完」也最多等到静音这么久
    hold_ms: float = 1500.0
    #: 同上：这一句说够这么久才问它。太短的一句它听不准，照旧只看静音
    hold_from_ms: float = 0.0
    #: 预览里认出来过的一句话在定稿里整个没了时，切开重新识别把它找回来（扬声器通道）
    rescue_lost: bool = False
    #: 一句攒到这么多秒还没断（0 = 不管）：里面已经说完的句子在句号处切出去
    long_s: float = 0.0
    #: 同时，停顿时只要停在句号上就定稿，不再听语气。几个人轮流接话时语气总像没说完，会越攒越长；
    #: 只有我一个人说话时（麦克风）照旧听：停下来想词，识别也会先补一个句号
    trust_stop: bool = True


class RollingStreamASR:
    def __init__(self, asr, config: RollingConfig | None = None, vad=None) -> None:
        self._asr = asr
        self.cfg = config or RollingConfig()
        #: 可选的 SileroVadModel：给了就按人声概率判句界，否则按 RMS 能量
        self._vad = vad
        self._vbuf = np.zeros(0, dtype=np.float32)       # 还凑不满一个 VAD 块的残留
        #: (块末尾在窗口里的采样位置, 人声概率)：强切时用来找停顿
        self._probs: list[tuple[int, float]] = []

        #: 可选：(最近的音频) → 「说完了」的概率。静音达标后先问它，没说完就接着等
        self.turn_end: Callable[[np.ndarray], float] | None = None
        #: 可选：(定稿的音频) → 按方向分开的两个人；没有人抢话时返回空表
        self.split: Callable[[np.ndarray], list[Voice]] | None = None
        self.final_pan: float | None = None     # 分开识别的这一句在哪边；没分开是 None
        self.final_lang = ""                    # 识别模型说这一句是什么语言（zh / en …），没说是空
        self._heard: dict[str, str] = {}        # 最近几次识别结果各是什么语言
        #: 定稿的这一句到第几个采样点为止（从开始听算起，和 `fed` 同一把尺）
        self.final_end = 0
        self.fed = 0                            # 一共喂进来多少采样点（含来不及处理丢掉的）
        self._after = 0                         # 窗口之后还有多少采样点（切给后半句的、裁掉的静音）
        self.final_more = False                 # 后面还有同时说话的另一个人的一句
        self.final_cut = False                  # 这一句是从中间切出来的，后半截还在窗口里接着认
        self.splits = 0                         # 分开识别成功的次数
        self._holding = False     # 这次停顿它说还没说完
        self._asked = False       # 这次停顿已经问过了
        self.holds = 0            # 因为它没有马上定稿的次数

        self.on_partial = None   # (stable: str, tentative: str)
        self.on_final = None     # (text: str)
        self.on_empty: Callable[[], None] | None = None     # 这一窗没认出字（笑声、杂音），丢掉了

        self._q: queue.Queue = queue.Queue()
        self._queued = 0          # 队里等着处理的采样点数
        self._queued_lock = threading.Lock()   # 采集和识别两根线程都改 _queued
        self.dropped_samples = 0  # 处理不过来被丢掉的采样点数
        self.worker_errors = 0
        self._last_error_log = -1e9
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._ring: list[np.ndarray] = []
        self._ring_samples = 0
        self._silence_run_ms = 0.0
        self._hyp = ""
        self._prev = ""
        self._hyp_at = 0          # 认出 _hyp 时窗口有多长
        # 一次停顿只提交一次：否则静音期间每块都触发整段解码，worker 会落后，
        # 音频堆在队列里，解出来的永远是碎片
        self._silence_done = False
        # 本窗累计的「人声」时长。模型对纯静音会幻觉出「嗯。」「Mm.」，所以定稿
        # 和解码都要看这个：一点人声都没有、或者只有一声咳嗽（< MIN_VOICED_MS），
        # 这一窗直接丢掉，不进 ASR、更不进翻译队列。
        self._voiced_ms = 0.0
        self._unheard = False     # 上次解码之后又进了人声
        self._since_pass = 0
        self.last_infer_ms = 0.0
        #: 最近一句定稿对应的整段音频（`on_final` 回调里读）
        self.final_audio = np.zeros(0, dtype=np.float32)
        self.passes = 0
        self.forced_final = 0     # 窗口溢出强制定稿次数（长句会踩到，可观测）
        self.valley_cuts = 0      # 其中切在停顿处（而不是句子中间）的次数
        self._cut_at = -1         # 有人要求在这个绝对位置（累计采样点）切开（说话人换了）
        self._total_in = 0        # 开始以来一共收进来多少采样点（窗口清空也不归零）
        self.turn_cuts = 0        # 因为换人切开的次数
        #: 接连两次预览都认出来的字：(只留文字和数字的一段, 当时窗口有多长)
        self._seen: list[tuple[str, int]] = []
        self.rescued = 0          # 定稿时丢了、又切开找回来的次数
        self._stops_tried: set[str] = set()     # 这一窗里试过、没切成的句号（到那儿为止的字）
        self.stop_cuts = 0        # 说得太长、在句号处切开的次数
        self.stop_ends = 0        # 说得太长、停在句号上就定稿（不听语气）的次数
        self.skipped = 0          # 抢不到会话锁而跳过的轮数（正式识别优先）
        self.idle_skips = 0       # 没有新人声、省掉的预览轮数
        self.infer_total = 0.0
        self._ms_per_audio_s = 0.0   # 最近一次解码：每秒音频花了多少毫秒（估下一次的耗时）

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if not self.cfg.live:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name="rolling-asr", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._q.put(None)
        if self._thread is not None:
            self._thread.join(timeout=30.0)      # 它可能正在等会话做定稿解码
            self._thread = None
        # 停下那一刻还排在队里的音频也要算进最后一句
        while True:
            try:
                item = self._q.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                self._push(item)
                self._silence_commit()
        if self._unheard and self._voiced_ms >= MIN_VOICED_MS:
            self._decode_now(final=True)
        self._finalize()

    @property
    def total_in(self) -> int:
        return self._total_in

    def cut_at(self, point: int) -> bool:
        """请求在累计第 `point` 个采样点处把这句切成两句（说话人中途换了）。

        用绝对位置：认人那边发现换人时已经过去一阵，等工作线程真正去切又过去一阵，
        按「离现在多远」算会越切越靠后。实际切在下一轮解码前；窗口里放不下这两半
        （各至少一次解码的量）时返回 False。"""
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        start = self._total_in - self._ring_samples          # 窗口第一个采样点的累计位置
        if point - start < floor or self._total_in - point < floor:
            return False
        self._cut_at = int(point)
        return True

    def _valley_near(self, target: int, reach: int) -> int:
        """离 target 最近的人声停顿中点（不超过 reach 个采样点）；没有就返回 target。"""
        if self._vad is None or not self._probs:
            return target
        block_ms = BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE
        need = max(1, int(self.cfg.valley_ms / block_ms))
        best, gap = target, reach + 1
        run: list[int] = []

        def close() -> None:
            nonlocal best, gap
            if len(run) >= need:
                mid = run[len(run) // 2] - BLOCK_SAMPLES // 2
                if abs(mid - target) < gap:
                    best, gap = mid, abs(mid - target)
            run.clear()

        for end, prob in self._probs:
            if prob < self.cfg.vad_end:
                run.append(end)
            else:
                close()
        close()
        return best

    def _cut_for_turn(self) -> bool:
        point, self._cut_at = self._cut_at, -1
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        target = self._ring_samples - (self._total_in - point)
        if target <= 0:
            return False
        # 分段模型给的点已经比较准：只在很近的地方找个停顿对齐
        cut = self._valley_near(target, int(0.25 * SAMPLE_RATE))
        if cut < floor or self._ring_samples - cut < floor:
            return False
        self.turn_cuts += 1
        self._split_at(cut)
        return True

    def feed(self, pcm: np.ndarray) -> None:
        """采集回调里调用：只入队 + 极轻的统计，不做解码。"""
        data = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
        self._q.put(data)
        self.fed += int(data.size)
        with self._queued_lock:
            self._queued += int(data.size)
        self._drop_stale()

    def _drop_stale(self) -> None:
        """识别线程落后了一大截（系统卡住、内存吃紧）：越旧的话越没用，从最旧的丢起，
        队里只留最近 `MAX_BACKLOG_S` 秒。"""
        while self._queued > MAX_BACKLOG_S * SAMPLE_RATE:
            try:
                old = self._q.get_nowait()
            except queue.Empty:
                return
            if old is None:                       # 停止信号：放回去
                self._q.put(None)
                return
            self._took(old)
            self.dropped_samples += int(old.size)

    def _took(self, item: np.ndarray) -> None:
        with self._queued_lock:
            self._queued = max(0, self._queued - int(item.size))

    # ---------- 手动驱动（测试 / 离线回放用） ----------
    def feed_sync(self, chunk: np.ndarray) -> None:
        self._push(chunk)

    def should_pass(self) -> bool:
        return self._since_pass >= self.gap_ms() * SAMPLE_RATE / 1000.0

    def gap_ms(self) -> float:
        """下一次预览前至少要等多久：step_ms，和「占空比不超过 max_duty」取大的。"""
        duty = self.cfg.max_duty
        if not 0.0 < duty < 1.0:
            return float(self.cfg.step_ms)
        expect = self._ms_per_audio_s * self._ring_samples / SAMPLE_RATE
        return max(float(self.cfg.step_ms), expect * (1.0 / duty - 1.0))

    def poll(self, chunk: np.ndarray | None = None) -> None:
        if chunk is not None:
            self._push(chunk)
        if self._silence_commit():
            return
        if self.should_pass():
            self._pass()

    # ---------- 内部 ----------
    def _push(self, chunk: np.ndarray) -> None:
        if chunk.size == 0:
            return
        base = self._ring_samples - self._vbuf.size     # 残留 + 新块 从窗口的这个位置起
        self._total_in += chunk.size
        self._ring.append(chunk)
        self._ring_samples += chunk.size
        self._since_pass += chunk.size
        if self._vad is not None:
            try:
                self._push_vad(chunk, base)
                return
            except Exception:  # noqa: BLE001
                self._vad = None                        # 模型出问题：退回能量判定
                self._vbuf = np.zeros(0, dtype=np.float32)
        rms = float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2)))
        self._account(rms >= self.cfg.silence_rms, chunk.size / SAMPLE_RATE * 1000.0)

    def _account(self, voiced: bool, dur_ms: float) -> None:
        if not voiced:
            self._silence_run_ms += dur_ms
            return
        self._silence_run_ms = 0.0
        self._silence_done = False      # 又有声音了，下一次停顿可以再提交
        self._asked = self._holding = False
        self._voiced_ms += dur_ms
        self._unheard = True

    def _push_vad(self, chunk: np.ndarray, base: int) -> None:
        data = chunk.astype(np.float32, copy=False)
        self._vbuf = np.concatenate([self._vbuf, data]) if self._vbuf.size else data
        blocks = self._vbuf.size // BLOCK_SAMPLES
        block_ms = BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE
        for j in range(blocks):
            prob = self._vad.probability(self._vbuf[j * BLOCK_SAMPLES:(j + 1) * BLOCK_SAMPLES])
            self._probs.append((base + (j + 1) * BLOCK_SAMPLES, prob))
            # 迟滞：开口要 vad_start，说话中只要不掉到 vad_end 以下就不算停顿
            gate = self.cfg.vad_end if self._voiced_ms > 0 else self.cfg.vad_start
            self._account(prob >= gate, block_ms)
        self._vbuf = self._vbuf[blocks * BLOCK_SAMPLES:]

    def _audio(self) -> np.ndarray:
        if not self._ring:
            return np.zeros(0, dtype=np.float32)
        return self._ring[0] if len(self._ring) == 1 else np.concatenate(self._ring)

    def _clear(self) -> None:
        self._ring = []
        self._ring_samples = self._after = 0
        self._since_pass = 0
        self._silence_run_ms = 0.0
        self._hyp = ""
        self._prev = ""
        self._silence_done = False
        self._voiced_ms = 0.0
        self._unheard = False
        self._asked = self._holding = False
        self._probs = []
        self._seen = []
        self._stops_tried.clear()

    def _discard(self) -> None:
        """这一窗没有定稿就清掉：告诉别处，给它攒的东西别算到下一句头上。"""
        self._clear()
        if self.on_empty is not None:
            self.on_empty()

    def _worker(self) -> None:
        step = self.cfg.step_ms / 1000.0
        next_at = time.monotonic() + step
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                item = ...
            if item is None:
                break
            try:
                if item is not ...:
                    self._took(item)
                    self._push(item)
                    if self._silence_commit():
                        next_at = time.monotonic() + step
                        continue
                # 要切开就别等下一轮；刚才卡住过、积压的声音正一口气进来时，窗口满了就先认，
                # 不然全攒成一句
                full = self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE
                if time.monotonic() < next_at and self._cut_at < 0 and not full:
                    continue
                self._since_pass = 0
                self._pass()
            except Exception as exc:  # noqa: BLE001
                # 内存吃紧时 numpy 申请不到内存、或回调里出了错：这根线程不能就此死掉，
                # 否则音频一直堆进队列、再也没人识别，内存腾出来了也不会恢复
                self._recover(exc)
            # 计时点在解码**之后**：解码一旦比 step 还慢，在解码前算出来的 next_at
            # 已经过期，worker 会背靠背解码、中间只塞进一块音频，解出来永远是碎片
            next_at = time.monotonic() + self.gap_ms() / 1000.0

    def _recover(self, exc: BaseException) -> None:
        """一轮出错：记下来，丢掉这一窗（它可能就是出错的原因），歇一下接着干。"""
        self.worker_errors += 1
        now = time.monotonic()
        if now - self._last_error_log > 10.0:
            self._last_error_log = now
            log.warning("实时识别这一轮出错（第 %d 次），已丢掉当前窗口继续：%r",
                        self.worker_errors, exc)
        try:
            self._discard()
        except Exception:  # noqa: BLE001
            self._ring, self._ring_samples = [], 0
        if isinstance(exc, MemoryError):
            self._stop.wait(0.5)                  # 给系统一点喘息，别在没内存时空转

    def _decode_now(self, final: bool = False) -> bool:
        """把当前窗口整段识别一次，更新 _hyp 并推 partial。返回是否拿到文本。

        预览轮次抢不到会话就跳过；定稿前的最后一次（`final`）必须等到，否则
        发出去的是旧假设（残句），甚至整句没有。
        """
        if not final and self._ring_samples / SAMPLE_RATE * 1000.0 < self.cfg.min_decode_ms:
            return False
        audio = self._audio()
        text = self._transcribe(audio, final)
        if text is None:
            return False
        self._unheard = False
        if not text:
            return False
        covered = self._covered(audio, text)
        if covered is not None:
            self._split_at(*covered)
            return True
        if self.cfg.rescue_lost and not final:
            self._remember(self._prev, text)
        before = self._prev
        self._show(text)
        if not final and self._is_long():
            # 两次预览都认到了句号后面的话，这个句号才算定下来
            settled = longest_common_prefix(before, text)
            stops = [at for at in inner_stops(text)
                     if weight_of(letters_of(settled[at:])) >= SHARED_MIN_WEIGHT]
            self._cut_after(audio, text, stops)
        return True

    def _transcribe(self, window: np.ndarray, final: bool = False) -> str | None:
        """识别一段音频。没解成（会话正忙、出错）返回 None；解了但没有字返回空串。"""
        t0 = time.time()
        try:
            probe = getattr(self._asr, "try_transcribe", None)
            if callable(probe) and not (final and hasattr(self._asr, "transcribe")):
                got = probe(window)
                if got is None:
                    self.skipped += 1
                    return None
            else:
                got = self._asr.transcribe(window)
            text = (got.text or "").strip()
            self._note_lang(text, getattr(got, "language", None))
        except Exception:  # noqa: BLE001
            return None
        self.last_infer_ms = (time.time() - t0) * 1000.0
        if window.size:
            self._ms_per_audio_s = self.last_infer_ms * SAMPLE_RATE / window.size
        self.infer_total += self.last_infer_ms / 1000.0
        self.passes += 1
        return text

    def _note_lang(self, text: str, language: object) -> None:
        """记下这份结果是什么语言。定稿可能是前几次里的某一次、也可能切成了几半，按文字找回来。"""
        if text and isinstance(language, str) and language:
            if len(self._heard) >= HEARD_KEEP:
                self._heard.pop(next(iter(self._heard)))
            self._heard[text] = language

    def heard_lang(self, text: str) -> str:
        return self._heard.get(text.strip(), "")

    def _show(self, text: str) -> None:
        stable = longest_common_prefix(self._prev, text) if self._prev else ""
        self._prev = text
        self._hyp = text
        self._hyp_at = self._ring_samples
        if self.on_partial is not None:
            self.on_partial(stable, text[len(stable):])

    # ---------- 说得太长：在句号处切开 ----------
    def _is_long(self) -> bool:
        spoken = self._ring_samples / SAMPLE_RATE - self._silence_run_ms / 1000.0
        return 0.0 < self.cfg.long_s <= spoken

    def _cut_after(self, audio: np.ndarray, text: str, stops: list[int]) -> bool:
        """在 `stops`（`text` 里的位置，先试前面的）中的一处把 `audio` 切成两句。

        识别结果不带时间：先按字数估计那个句号在哪一刻，再到附近的安静处试切，前半段单独认
        出来的字和原来一样才算切准。切不准的记下来不再试，每试一处要多识别一遍。
        """
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        quiet: list[int] | None = None
        for stop in stops:
            want = letters_of(text[:stop])
            if not want or want in self._stops_tried:
                continue
            guess = self._moment(audio, weight_of(want) / weight_of(letters_of(text)))
            if guess < STOP_MIN_S * SAMPLE_RATE:
                continue
            if quiet is None:
                quiet = quiet_points(audio, floor, audio.size)
            low, high = 0, audio.size
            for _ in range(STOP_TRIES):
                near = [p for p in quiet if low < p < high]
                if not near:
                    break
                cut = min(near, key=lambda p: abs(p - guess))
                got = letters_of(self._transcribe(audio[:cut], final=True) or "")
                extra = weight_of(got) - weight_of(want)
                if (min(likeness(got, want), likeness(want, got)) >= STOP_SAME
                        and abs(extra) <= max(1.5, 0.1 * weight_of(want))):
                    self.stop_cuts += 1
                    self._split_at(cut, text[:stop].strip())
                    return True
                if extra > 0:                           # 带上了后一句的字：切晚了
                    high = cut
                else:
                    low = cut
            self._stops_tried.add(want)
        return False

    def _moment(self, audio: np.ndarray, share: float) -> int:
        """说到 `share`（0~1）那么多内容时，大约在第几个采样点：停顿不占字数，按人声时长算。"""
        voiced = self._voiced_blocks(audio, [item for item in self._probs if item[0] <= audio.size])
        total = np.cumsum(voiced)
        if not total.size or not total[-1]:
            return int(audio.size * share)
        return int(np.searchsorted(total, share * total[-1])) * BLOCK_SAMPLES

    def _at_full_stop(self) -> bool:
        """说得够久了，这次停顿又正好停在句号上。"""
        if not self.cfg.trust_stop or not self._is_long():
            return False
        if self._unheard:                       # 最后几个字还没认：先认全
            self._decode_now(final=True)
        return ends_sentence(self._hyp)

    # ---------- 认出来过、定稿时却没了的话 ----------
    def _remember(self, before: str, now: str) -> None:
        """接连两次预览都有的一段字，记下来：定稿时拿它对一对。"""
        a, b = letters_of(before), letters_of(now)
        for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
            run = a[block.a:block.a + block.size]
            if weight_of(run) >= LOST_MIN_WEIGHT:
                self._seen.append((run, self._ring_samples))

    def _covered(self, audio: np.ndarray, text: str | None) -> tuple[int, str, str | None] | None:
        """后一个人一开口，前一个人那句已经认出来的话就整段没了：找出该在哪儿把两人切开。

        `text` 是 `audio`（从窗口开头起）刚认出来的字。上一次预览开头那句在里面找不着了，就在
        附近的安静处试切，两半分开认：前半段确实有话没进 `text`、`text` 的开头又在这两半里找得到、
        加起来的字明显变多，才是丢了一句，返回（切点, 前半段的字, 后半段的字）；否则返回 None。
        """
        now = letters_of(text or "")
        if not self.cfg.rescue_lost or not now or not opening_gone(letters_of(self._hyp), now):
            return None
        opening = next((now[:n] for n in range(1, len(now) + 1)
                        if weight_of(now[:n]) >= SHARED_MIN_WEIGHT), now)
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        points = sorted(quiet_points(audio, floor, audio.size),
                        key=lambda p: abs(p - self._hyp_at))
        cut, head = 0, ""
        for point in points[:RESCUE_TRIES]:
            if cut and point > cut:
                continue
            part = self._transcribe(audio[:point], final=True) or ""
            words = letters_of(part)
            if weight_of(words) * (1.0 - likeness(now, words)) < LOST_MIN_WEIGHT:
                continue
            cut, head = point, part
            if opening not in words:
                break                       # 还带着后一个人的开头就是切晚了，再往前找一处
        if not cut:
            return None
        rest = self._transcribe(audio[cut:], final=True)
        both = letters_of(head + (rest or ""))
        if opening not in both or weight_of(both) < weight_of(now) * LOST_GROWTH:
            return None                     # 同一句话改认成了别的，不是丢了一句
        self.rescued += 1
        return cut, head, rest

    def _rescue(self, text: str) -> list[tuple[str, np.ndarray]]:
        """几个人的声音混在一窗里，整段重新识别会把前面认出来的一句整个盖掉。

        发现丢了，就在它说完那会儿的安静处切开、两段分别识别；前半段里真的又认出了那句
        才算数，否则返回空表，照原来的定稿。没丢字时绝不切：切碎了反而认得更差。
        """
        final = letters_of(text)
        lost = [(run, at) for run, at in self._seen if not contains_most(final, run)]
        if not lost:
            return []
        # 预览会瞎猜，挑反复出现的那句：有多少次预览里都有它
        again = [[at for other, at in lost if contains_most(other, run)] for run, _at in lost]
        best = max(range(len(lost)), key=lambda i: len(again[i]))     # 一样多取最早的
        if len(again[best]) < LOST_MIN_SEEN:
            return []
        run, since = lost[best]
        until = max(again[best])
        audio = self._audio()
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        # 刚认出整句的时候多半也刚说完：从离那一刻最近的安静处试起
        points = sorted(quiet_points(audio, floor, until), key=lambda p: abs(p - since))
        for cut in points[:RESCUE_TRIES]:
            head = self._transcribe(audio[:cut], final=True)
            if not head or not contains_most(letters_of(head), run):
                continue
            tail = self._transcribe(audio[cut:], final=True) or text
            if weight_of(letters_of(head + tail)) < weight_of(final) * LOST_GROWTH:
                return []                   # 字没变多：同一句话改认成了别的，不是丢了一句
            self.rescued += 1
            return [(head, audio[:cut]), (tail, audio[cut:])]
        return []

    def _apart(self, text: str) -> list[tuple[str, np.ndarray, float]]:
        """两个人叠着说时按方向分开、各认一遍。没人抢话、或分开后不像两个人的话，返回空表。"""
        if self.split is None:
            return []
        try:
            voices = self.split(self._audio())
        except Exception as exc:  # noqa: BLE001 - 分不开就照原来的定稿
            log.warning("按方向分人失败：%s", exc)
            return []
        parts = [(self._transcribe(voice.audio, final=True) or "", voice) for voice in voices]
        letters = [letters_of(part) for part, _voice in parts]
        if len(parts) < 2:
            return []
        spoken, whole = [item for item in parts if not only_sounds(item[0])], letters_of(text)
        if (len(spoken) == 1
                and weight_of(letters_of(spoken[0][0])) >= SPLIT_KEEP * weight_of(whole)):
            # 另一边只应了几声「哦哦」「啊啊」：不显示，留下说话的那个人
            return [(part, voice.audio, voice.pan) for part, voice in spoken]
        if min(map(weight_of, letters)) < SPLIT_MIN_WEIGHT:
            return []
        short, long = sorted(letters, key=weight_of)
        if shared_weight(short, long) > SPLIT_MAX_SHARED * weight_of(short):
            return []                       # 两边认出的是同一句话：其实只有一个人
        mixed = letters_of(text)
        if max(weight_of(one) - shared_weight(one, mixed) for one in letters) < SPLIT_MIN_NEW:
            return []                       # 没认出新东西：分开只会把一句话拆碎
        if min(map(varied, letters)) < SPLIT_MIN_VARIED:
            return []
        self.splits += 1
        parts.sort(key=lambda item: onset(item[1].audio))
        return [(part, voice.audio, voice.pan) for part, voice in parts]

    def _silence_commit(self) -> bool:
        """静音达标 → 定稿。

        **必须先补一次解码**：静音是每块查的，而解码每 step 一次，
        直接提交会发出一个 step 之前的旧假设（会发成残句）。
        """
        if self._silence_run_ms < self.cfg.min_silence_ms or self._silence_done:
            return False
        if self._voiced_ms < MIN_VOICED_MS:
            # 这一窗从头到尾没人说话（或只有一声杂音）：清掉，不送解码。
            # 不清的话静音会一直攒、每满足一次阈值就解一次纯静音 —— 那正是
            # 「什么都没说却一直出『嗯。』」的来源。
            self._discard()
            return True
        if self._still_talking():
            return False
        fresh = self._hyp_at == self._ring_samples and not self._unheard    # 刚认过同一段
        enough = self._ring_samples >= int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        if not fresh and (self._hyp or enough):
            self._decode_now(final=True)
        self._silence_done = True
        self._finalize()
        return True

    def _still_talking(self) -> bool:
        """静音达标了，但听语气还没说完（停下来想词）：先不定稿。一次停顿只问一次。"""
        judge = self.turn_end             # 设置改了会在别的线程换掉它
        if judge is None or self._voiced_ms < self.cfg.hold_from_ms:
            return False
        if self._silence_run_ms >= self.cfg.hold_ms:
            if self._holding:
                self._trim_tail()
            return False
        if not self._asked:
            self._asked = True
            if self._at_full_stop():
                self.stop_ends += 1
                return False
            try:
                self._holding = judge(self._audio()) <= 0.5
            except Exception as exc:  # noqa: BLE001
                log.warning("判断是否说完时出错，改回只看静音时长：%r", exc)
                self.turn_end = None
                self._holding = False
            self.holds += self._holding
        return self._holding

    def _trim_tail(self) -> None:
        """白等的那段静音不留进这一句：识别容易在长静音上瞎编，存下来的录音也没用。"""
        extra = int((self._silence_run_ms - self.cfg.min_silence_ms) * SAMPLE_RATE / 1000)
        if 0 < extra < self._ring_samples:
            audio = self._audio()[:-extra]
            self._ring, self._ring_samples, self._after = [audio], audio.size, extra

    def _pass(self) -> None:
        if self._silence_commit():
            return
        if self._cut_at >= 0 and self._voiced_ms >= MIN_VOICED_MS and self._cut_for_turn():
            return
        if self._voiced_ms < MIN_VOICED_MS:
            # 还没听到人声：不解码（省算力、也避免半句幻觉），但窗口不能无限长
            if self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE:
                self._discard()
            return
        if self._ring_samples / SAMPLE_RATE * 1000.0 < self.cfg.min_decode_ms:
            return
        # 硬上限：一句超过 max_window_s 还没安静 —— 先解出最新音频再定稿重开
        if self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE:
            self.forced_final += 1
            if self._cut_when_full():
                return
            cut = self._find_valley()
            if cut:
                self.valley_cuts += 1
                self._split_at(cut)
                return
            self._decode_now(final=True)
            if self._ring_samples > self.cfg.max_window_s * SAMPLE_RATE:    # 认的时候没切开过
                self._finalize()
            return
        self._since_pass = 0
        if not self._unheard and self._hyp:
            # 句中停顿：上次预览之后没有新的人声，重解只会得到同样的字
            self.idle_skips += 1
            return
        self._decode_now()

    def _cut_when_full(self) -> bool:
        """窗口满了：能在句号处切就在句号处切，没有句号找逗号，免得把半句话劈开。"""
        text = self._hyp
        if self.cfg.long_s <= 0 or not text:
            return False
        audio = self._audio()[:self._hyp_at]
        stops = [*inner_stops(text)[:2], *inner_stops(text, _CLAUSE)[:1]]
        return self._cut_after(audio, text, stops)

    def _find_valley(self) -> int:
        """窗口里最靠后的一段人声停顿的中点（采样位置）；找不到返回 0。没有 VAD 时看音量。

        一句话说太长被迫切开时，切在句子中间会让两半各翻各的、译文莫名其妙；
        能切在两个人 / 两句话之间的缝里就不会。停顿的两侧都得留够音频，
        否则一半只剩半个字，反而更碎。
        """
        if self._vad is None or not self._probs:
            return self._quiet_spot()
        block_ms = BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE
        need = max(1, int(self.cfg.valley_ms / block_ms))
        min_side = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        low = self.cfg.vad_end
        best = 0
        run: list[int] = []

        def close() -> None:
            nonlocal best
            if len(run) >= need:
                mid = run[len(run) // 2] - BLOCK_SAMPLES // 2
                if min_side <= mid <= self._ring_samples - min_side:
                    best = mid                  # 越往后的越优先：前半句留得长
            run.clear()

        for end, prob in self._probs:
            if prob < low:
                run.append(end)
            else:
                close()
        close()
        return best

    def _quiet_spot(self) -> int:
        """窗口后半段里声音最轻的地方（采样位置），多半在两个字之间；从头到尾一样响时返回 0。"""
        audio = self._audio()
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        late = [p for p in quiet_points(audio, floor, audio.size) if 2 * p >= audio.size]

        def loudness(point: int) -> float:
            around = audio[max(0, point - 2 * BLOCK_SAMPLES):point + 3 * BLOCK_SAMPLES]
            return float(np.mean(around.astype(np.float64) ** 2))

        return min(late, key=loudness, default=0)

    def _split_at(self, cut: int, text: str | None = None, rest: str | None = None) -> None:
        """在 cut 处把窗口拆成两句：前半定稿，后半留着当下一句的开头。
        `text`、`rest`：前后两半已经认好的字，没给就在这里认。

        后半段在前半句定稿之前就先认好，定稿后马上显示：屏幕上属于后半句的字直接挪到下一行。
        留到下一轮再认的话，这些字会先消失一两秒（机器忙的时候三秒多）。"""
        audio = self._audio()
        head, tail = audio[:cut], audio[cut:]
        tail_probs = [(end - cut, p) for end, p in self._probs if end > cut]
        voiced = self._voiced_blocks(tail, tail_probs)
        block_ms = BLOCK_SAMPLES * 1000.0 / SAMPLE_RATE
        voiced_ms = sum(voiced) * block_ms
        before = self._hyp
        if text is None:
            text = self._transcribe(head, final=True)
            covered = self._covered(head, text)
            if covered is not None:         # 前半段里已经盖掉了一句：先把那句切出去
                at, first, second = covered
                self._split_at(at, first, second)
                self._split_at(cut - at, second)
                return
        if rest is None and voiced_ms >= MIN_VOICED_MS:
            rest = self._transcribe(tail, final=True)
        self._ring, self._ring_samples = [head], head.size
        self._after += tail.size
        self._seen = [(run, at) for run, at in self._seen if at <= cut]
        if text:
            self._show(text)
        elif text is not None:              # 前半段没有字：手里那些字是后半段的，别提前发出去
            self._hyp = self._prev = ""
        self.final_cut = True
        try:
            self._finalize()                # 内部 _clear 会把窗口清空
        finally:
            self.final_cut = False
        self._ring, self._ring_samples = [tail], tail.size
        self._probs = tail_probs
        self._voiced_ms = voiced_ms
        self._unheard = voiced_ms > 0 and rest is None
        run = 0
        for v in reversed(voiced):          # 尾巴末端已经连着静音多久了
            if v:
                break
            run += 1
        self._silence_run_ms = run * block_ms
        if rest:
            self._prev = shared_tail(before, rest)      # 切开前就认出来过的字，挪过去还算确定
            self._show(rest)

    def _voiced_blocks(self, audio: np.ndarray, probs: list[tuple[int, float]]) -> list[bool]:
        """这段音频里每一小块有没有人声；没有 VAD 时按音量算。"""
        if probs:
            return [p >= self.cfg.vad_end for _end, p in probs]
        blocks = audio[:audio.size // BLOCK_SAMPLES * BLOCK_SAMPLES].reshape(-1, BLOCK_SAMPLES)
        rms = np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1))
        return [bool(v) for v in rms >= self.cfg.silence_rms]

    def _finalize(self) -> None:
        """把当前这句落地并清空窗口（静音达标 / 窗口溢出 / stop 都走这里）。"""
        text = self._hyp.strip()
        if not text:
            self._discard()
            return
        if self.on_final is not None:
            parts: list[tuple[str, np.ndarray, float | None]] = [*self._apart(text)]
            if not parts:
                again = (self._rescue(text) if self._seen else []) or [(text, self._audio())]
                parts = [(part, audio, None) for part, audio in again]
            end = self._total_in + self.dropped_samples - self._after
            for index, (part, audio, pan) in enumerate(parts):
                if index and self.on_partial is not None:
                    self.on_partial("", part)       # 第二句在窗口里要先有自己的一行
                self.final_audio, self.final_pan = audio, pan
                self.final_lang = self.heard_lang(part)
                # 同时说的两句一起结束；前后说的，前一句到后一句开头为止
                later = 0 if pan is not None else sum(one.size for _t, one, _p in parts[index + 1:])
                self.final_end = end - later
                self.final_more = pan is not None and index + 1 < len(parts)
                self.on_final(part)
        self._clear()

    @property
    def speaking(self) -> bool:
        """有一句正说着、还没定稿。"""
        return self._voiced_ms >= MIN_VOICED_MS

    @property
    def hypothesis(self) -> str:
        return self._hyp


def said_ago(rolling: Any) -> float:
    """刚定稿的这一句是几秒前说完的：还没断句时又听进来了多少声音。量不出来（在线识别）是 0。"""
    end, fed = getattr(rolling, "final_end", 0), getattr(rolling, "fed", 0)
    if not isinstance(end, int) or not isinstance(fed, int) or not end:
        return 0.0
    return min(SAID_AGO_MAX_S, max(0, fed - end) / SAMPLE_RATE)


def build_rolling(asr, **kw) -> RollingStreamASR:
    return RollingStreamASR(asr, RollingConfig(**kw) if kw else None)
