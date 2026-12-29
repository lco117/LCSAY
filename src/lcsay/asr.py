"""Qwen3-ASR 推理封装（transcribe.cpp 的 Python 绑定）。

模型与 Handy 用的是同一个 GGUF，不需要转换：
  handy-computer/Qwen3-ASR-0.6B-gguf → Qwen3-ASR-0.6B-Q8_0.gguf（约 811 MiB）

实测（RTX 3060 Laptop / i7，6.86 秒中文音频）：
  backend="cpu"     加载 0.68 s，稳态 RTF 0.248（约 4 倍实时）
  backend="vulkan"  加载 2.87 s，稳态 RTF 0.033（约 30 倍实时），常驻显存约 805 MiB

Qwen3-ASR 在 transcribe.cpp 里不支持流式、VAD、翻译和时间戳，
所以调用方式必然是「先由 VAD 切出完整语句，再整段送入模型」。
「边说边出」由 stream_asr.py 的滚动窗口重解码模拟。

热词表走 `session.run(vocabulary=[...])`：Qwen3-ASR 的 capabilities 里
vocabulary=True（context_prompt 也 True，但那条是「短语境」，本模块不用）。
实测同一段中文音频：裸跑把「小绫」听成「小玲」、「桐谷和人」听成「同古何人」，
给 4 条 vocabulary 后两句全对，且没有把词表里不存在的词硬塞进字幕。
代价是 prefill：CPU 后端每多 1 条约 +45 ms，vulkan 后端几乎不涨。

例外是「回吐」：vocabulary 是拼进模型提示里的一段文字，遇到听不出内容的声音
（拟声词、杂音、被误判成某种语言的短促怪声），模型可能把热词表照抄成识别结果。
所以结果可疑时会不带热词再解一次（裸解码）：
- 照词表顺序连着出现两个及以上热词（前后可以还有别的话），或带乱码 U+FFFD：
  直接用裸解码的结果，空的就等于丢掉。
- 否则整句只有热词时：裸解码是空的，或两次字数差到一倍及以上（「嗯」对上两个字
  以上的热词），用裸解码的结果；字数相近则照用带热词的结果（热词本来就是为了
  纠正那一次的听错）。
- 整句只有热词、字数又多到这么短的声音说不出来（每秒汉字超过 3 个）：同样用裸解码。
  这个热词在会话历史里被用户确认过口述的话，改按那些样本的最短、最长时长判断
  （放宽后的范围，见 hotword_marks.hotword_spans）。
"""

from __future__ import annotations

import copy
import itertools
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np

from .settings import CLOUD_ASR, ONLINE_ASR
from .vad import SAMPLE_RATE

log = logging.getLogger("asr")


def _letters(text: str) -> str:
    """比对热词用的归一化：忽略大小写、空白和标点。"""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


#: 模型自己的标记。正常不会出现在结果里，偶尔漏出来：结束标记后面的字是没停下来编的，不要
_ENDED = re.compile(r"<\|(?:endoftext|im_end)\|>.*", re.S)
_TAG = re.compile(r"<\|[^|<>]{1,40}\|>")


def spoken(text: str | None) -> str:
    """识别结果里真正说出来的字；只有标点时返回空串（短促的杂音常被认成一个「。」）。"""
    text = text or ""
    if "<|" in text:
        text = _TAG.sub("", _ENDED.sub("", text))
    text = text.strip()
    return text if _letters(text) else ""


def only_hotwords(text: str, vocab) -> bool:
    """整句是否完全由热词拼成（一个或多个，顺序、分隔符不限）。"""
    target = _letters(text or "")
    terms = {t for t in (_letters(v) for v in vocab) if t}
    if not target or not terms:
        return False
    # reachable[i]：前 i 个字能否被热词恰好铺满（热词互为前缀时贪心会漏判）
    reachable = [True] + [False] * len(target)
    for i in range(len(target)):
        if not reachable[i]:
            continue
        for term in terms:
            if target.startswith(term, i):
                reachable[i + len(term)] = True
    return reachable[-1]


def recites_vocab(text: str, vocab) -> bool:
    """是否照词表顺序连着出现了两个相邻热词（中间只隔空白或标点也算连着）。"""
    target = _letters(text or "")
    terms = [t for t in (_letters(v) for v in vocab) if t]
    return any(a + b in target for a, b in itertools.pairwise(terms))


def _lengths_far_apart(a: str, b: str) -> bool:
    """两段识别结果的字数是否差到一倍及以上（空串与任何非空串都算）。"""
    short, long = sorted((len(_letters(a)), len(_letters(b))))
    return long >= 2 * short


def _too_dense_for_audio(text: str, seconds: float) -> bool:
    """字数是否多到这么短的声音根本说不出来（咳嗽、气声被热词撑成一整句）。

    汉字日文按一字一个音节算，每秒最多 3 个；英文等字母文字按每个字母 0.4 个算。
    「嗯」「是」「好」这类一两个字的短应答远低于上限，不受影响。
    """
    weight = sum(1.0 if ord(ch) > 0x2E80 else 0.4 for ch in _letters(text))
    return weight > 1.0 + 3.0 * max(seconds, 0.0)


@dataclass
class AsrResult:
    text: str
    language: str | None
    audio_seconds: float
    infer_seconds: float

    @property
    def rtf(self) -> float:
        return self.infer_seconds / self.audio_seconds if self.audio_seconds else 0.0


class Qwen3ASR:
    """常驻进程内的 ASR 会话。

    backend="cpu" 时不占用显存，适合与游戏同时运行；
    backend="vulkan" 延迟更低，但会和游戏争用同一块 GPU 与约 805 MiB 显存。
    """

    def __init__(self, gguf_path: str, backend: str = "cpu",
                 hotwords: list[str] | None = None) -> None:
        from . import gpulib

        gpulib.prepare()                      # 必须在首次 import 之前
        import transcribe_cpp

        self.gguf_path = str(gguf_path)
        self.backend = backend
        t0 = time.time()
        self._model = transcribe_cpp.Model(self.gguf_path, backend=cast(Any, backend))
        self._session = self._model.session()
        self.load_seconds = time.time() - t0
        # 词表能力探一次：换模型后不支持时 C 层只 warning + 忽略，
        # 不探的话界面会一直显示「已启用热词」而实际什么都没发生。
        try:
            self.supports_vocabulary = bool(self._model.supports("vocabulary"))
        except Exception:  # noqa: BLE001
            self.supports_vocabulary = False
        self._vocabulary: tuple[str, ...] = ()
        self._vocab_lock = threading.Lock()
        # 用户确认过的口述热词：{归一化的热词: (最短, 最长)}（秒，已放宽），见 hotword_marks
        self._spans: dict[str, tuple[float, float]] = {}
        self.set_hotwords(hotwords)
        self._warmed_up = False
        # 实时字幕与正式识别共用同一个会话：transcribe.cpp 的 session 不是线程安全的，
        # 用这把锁把解码串起来；抢不到锁的那一轮字幕直接跳过（宁可少一次预览）。
        self._lock = threading.Lock()

    # ---------- 热词表 ----------
    def set_hotwords(self, terms) -> int:
        """换一份热词表；运行中立刻生效（下一轮解码就用新表）。返回生效条数。"""
        cleaned: list[str] = []
        seen: set[str] = set()
        for term in terms or ():
            text = str(term).strip()
            if not text:
                continue
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(text)
        if not self.supports_vocabulary:
            cleaned = []
        with self._vocab_lock:
            self._vocabulary = tuple(cleaned)
        return len(self._vocabulary)

    def set_hotword_spans(self, spans: dict[str, tuple[float, float]] | None) -> None:
        """换一份「热词 → 口述时长范围」；有范围的热词不再用每秒字数的通用上限。"""
        self._spans = dict(spans or {})

    def transcribe_bare(self, pcm: np.ndarray) -> str:
        """不带热词解一次（会话历史里「热词不是我说的」补救用）。"""
        with self._lock:
            flat: Any = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
            return spoken(self._run(flat).text)

    @property
    def hotwords(self) -> tuple[str, ...]:
        with self._vocab_lock:
            return self._vocabulary

    def _run(self, pcm: Any, **options: Any) -> Any:
        """解一次码。输出开始复读（一长串笑声、来回说同一个词）时库会报错停下，但前面认出来的字
        已经整理好放在异常里（重复的只留一遍）：用它，不然整句话就没了。"""
        try:
            return self._session.run(pcm, **options)
        except Exception as exc:
            partial = getattr(exc, "partial_result", None)
            if partial is None or not (partial.text or "").strip():
                raise
            log.info("识别结果没有正常结束（%s），用已经认出来的 %d 个字",
                     type(exc).__name__, len(partial.text))
            return partial

    def _decode(self, pcm: Any):
        """一次解码：有词表就带上，没词表就走裸调用（省 prefill）。

        结果可疑时多做一次裸解码来排除回吐（判定规则见模块说明）。
        """
        vocab = self.hotwords
        if not vocab:
            return self._run(pcm)
        result = self._run(pcm, vocabulary=list(vocab))
        text = result.text or ""
        recited = "�" in text or recites_vocab(text, vocab)
        if not recited and not only_hotwords(text, vocab):
            return result
        # 整句全是热词、字数却超过这段声音能说出的量：不论裸解码听成什么都当回吐
        dense = not recited and self._duration_off(text, len(pcm) / SAMPLE_RATE)
        bare = self._run(pcm)
        if not recited and not dense and not _lengths_far_apart(text, bare.text or ""):
            return result
        log.info("疑似热词回吐（%s），改用裸解码结果（%d 字 → %d 字，词表 %d 条）",
                 "连背词表或乱码" if recited else "时长对不上" if dense else "字数相差太远",
                 len(_letters(text)), len(_letters(bare.text or "")), len(vocab))
        return bare

    def _duration_off(self, text: str, seconds: float) -> bool:
        """整句只有热词时，声音长度对不对：有用户确认过的范围就按范围，没有就按通用上限。"""
        span = self._spans.get(_letters(text))
        if span is not None:
            return not span[0] <= seconds <= span[1]
        return _too_dense_for_audio(text, seconds)

    def warmup(self, seconds: float = 1.0) -> float:
        """预热：第一次推理包含图调度与（Vulkan 下）着色器编译开销。"""
        if self._warmed_up:
            return 0.0
        # 用轻微噪声而不是全零：静音可能走模型的短路径，预热不到真正的推理图
        rng = np.random.default_rng(0)
        pcm = (rng.standard_normal(int(seconds * SAMPLE_RATE)) * 0.01).astype(np.float32)
        t0 = time.time()
        try:
            with self._lock:
                self._decode(pcm)
        except Exception:  # noqa: BLE001
            pass
        dt = time.time() - t0
        self._warmed_up = True
        return dt

    def transcribe(self, pcm: np.ndarray) -> AsrResult:
        pcm = np.ascontiguousarray(pcm, dtype=np.float32)
        if pcm.ndim != 1:
            raise ValueError("pcm 必须是一维 16 kHz 单声道 float32")
        t0 = time.time()
        with self._lock:
            result = self._decode(pcm)
        dt = time.time() - t0
        return AsrResult(
            text=spoken(result.text),
            language=getattr(result, "language", None),
            audio_seconds=len(pcm) / SAMPLE_RATE,
            infer_seconds=dt,
        )

    def try_transcribe(self, pcm: np.ndarray) -> AsrResult | None:
        """不排队版本：拿不到锁就返回 None（实时字幕用，别拖住正式识别）。"""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            result = self._decode(
                np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1))
            return AsrResult(
                text=spoken(result.text),
                language=getattr(result, "language", None),
                audio_seconds=len(pcm) / SAMPLE_RATE,
                infer_seconds=0.0,
            )
        finally:
            self._lock.release()

    def close(self) -> None:
        # 等正在进行的那次解码结束：在它脚下释放会话会直接崩在原生层
        lock = getattr(self, "_lock", None)
        held = lock.acquire(timeout=30.0) if lock is not None else False
        try:
            for closer in (getattr(self, "_session", None), getattr(self, "_model", None)):
                try:
                    if closer is not None:
                        closer.close()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if held and lock is not None:
                lock.release()

    def __enter__(self) -> Qwen3ASR:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


#: 识别后端（设置里的 `asr_backend`）：前两个是 Qwen3-ASR 跑在哪儿，
#: 第三个换成 SenseVoice（只用 CPU），其余是在线识别（不占本机资源，声音会发出去）
SENSEVOICE = "sensevoice"
EDGE = "edge"
BACKENDS = ("vulkan", "cpu", SENSEVOICE, *ONLINE_ASR)


#: Cohere Transcribe 2 认得的语言；别的代码传进去库会直接报错
COHERE_LANGS = frozenset((
    "en", "fr", "de", "it", "es", "pt", "el", "nl", "pl", "zh", "ja", "ko", "vi", "ar"))
#: 一小段连着出现四遍以上算复读
_LOOP = re.compile(r"(.{1,60}?)\1{3,}", re.S)
#: 最大振幅低于这个数就是没有声音（正常音量缩到 3% 的人声还有 0.01 左右）
SILENT_PEAK = 0.001


def cohere_language(code: str) -> str | None:
    """源语言设置 → 给 Cohere 的语言提示；自动、粤语和不认得的语言让它自己判断。"""
    base = (code or "").lower().split("-")[0].split("_")[0]
    return base if base in COHERE_LANGS else None


def unloop(text: str, truncated: bool = False) -> str:
    """收拾 Cohere 的复读：它听到长笑声时会编一句话重复几十遍，库里没有拦。

    「对对对」这种一两个字的留三遍，整句的重复留一遍。一直重复到字数上限（`truncated`）的
    是编出来的：从开始重复的地方起都不要，前面只留已经说完的句子。
    """
    if truncated:
        first = _LOOP.search(text)
        if first is None:
            return text.strip()
        before, unit = text[:first.start()], first.group(1)
        if len(_letters(unit)) <= 2:
            return (before + unit * 3).strip()
        return before[:max(before.rfind(mark) for mark in "。！？.!?") + 1].strip()

    def keep(match: re.Match[str]) -> str:
        unit = match.group(1)
        if _letters(unit).isdigit():
            return match.group(0)                # 10000、8888 不是复读
        return unit * 3 if len(_letters(unit)) <= 2 else unit

    return _LOOP.sub(keep, text).strip()


class CohereASR(Qwen3ASR):
    """Cohere Transcribe 2 Nano，和 Qwen3-ASR 同一个运行库、同一套接口。

    比 Qwen3-ASR 0.6B 快一倍多、显存少一半，日语和韩语更准，中文差一些。不支持热词。
    实测要防的三件事：没有声音时会编「I'm not sure.」；长笑声会复读到上限（见 `unloop`）；
    不说是什么语言时，短句偶尔整句听成别的语言，所以源语言选定了就告诉它。这个提示是软的：
    选了中文、说的是韩语，出来的还是韩语。
    """

    def __init__(self, gguf_path: str, backend: str = "cpu",
                 hotwords: list[str] | None = None,
                 language_of: Callable[[str], str] | None = None) -> None:
        self._language_of = language_of
        self._channel = "mic"
        super().__init__(gguf_path, backend=backend, hotwords=hotwords)

    def on_channel(self, channel: str) -> CohereASR:
        """同一个会话（共用锁），语言提示按 `channel` 那一路的源语言给。"""
        view = copy.copy(self)
        view._channel = channel
        return view

    def _run(self, pcm: Any, **options: Any) -> Any:
        if not len(pcm) or float(np.abs(pcm).max()) < SILENT_PEAK:
            return AsrResult("", None, len(pcm) / SAMPLE_RATE, 0.0)
        code = self._language_of(self._channel) if self._language_of is not None else ""
        truncated = False
        result: Any
        try:
            result = self._session.run(pcm, language=cohere_language(code), timestamps="none",
                                       **options)
        except Exception as exc:
            result = getattr(exc, "partial_result", None)
            if result is None or not (result.text or "").strip():
                raise
            truncated = True
        text = unloop(result.text or "", truncated)
        if text != (result.text or "").strip():
            log.info("Cohere 识别结果有复读：%d 字 → %d 字", len(result.text), len(text))
        return AsrResult(text, None, len(pcm) / SAMPLE_RATE, 0.0)


def on_channel(asr: Any, channel: str) -> Any:
    """识别器要按通道给语言提示的，换成这一路的；别的原样返回。"""
    pick = getattr(asr, "on_channel", None)
    return pick(channel) if callable(pick) else asr


def asr_model_path(backend: str, model: str = "0.6b"):
    """这个后端要用的模型在不在：在就返回路径（SenseVoice 是目录），不在返回 None。
    `model`：Qwen3-ASR 选的是哪个大小。"""
    if backend == SENSEVOICE:
        from .sensevoice_models import model_path

        return model_path()
    if backend in CLOUD_ASR:
        from pathlib import Path

        return Path(backend)
    if backend == EDGE:
        from pathlib import Path

        from .edge_asr import HOST

        return Path(HOST)                       # 在线识别没有模型文件：拿服务器地址占位
    from .models import qwen3_path

    return qwen3_path(model)


def build_asr(gguf_path: str | None = None, backend: str = "cpu",
             hotwords: list[str] | None = None,
             language_of: Callable[[str], str] | None = None) -> Qwen3ASR:
    """构建识别会话；gguf_path 为空时按 models 目录/旧位置自动找。
    `language_of`：某一路的源语言设置（只有 Cohere 用）。"""
    if not gguf_path:
        from .models import qwen3_path

        found = qwen3_path()
        if found is None:
            raise FileNotFoundError(
                "找不到 Qwen3-ASR 模型。请运行 `lcsay --fetch-model` 下载，"
                "或在「语音识别」页点『下载模型』。"
            )
        gguf_path = str(found)
    from .models import COHERE_NANO

    if Path(gguf_path).name == COHERE_NANO.file:
        return CohereASR(str(gguf_path), backend=backend, language_of=language_of)
    return Qwen3ASR(str(gguf_path), backend=backend, hotwords=hotwords)
