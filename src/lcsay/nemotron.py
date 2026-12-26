"""Nemotron 3 英语版和 3.5 多语言版共用原生流式识别、VAD 和定稿回调。"""
from __future__ import annotations

import logging
import re
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext

import numpy as np

from .asr import AsrResult, spoken
from .models import NEMOTRON, NEMOTRON_EN, NEMOTRON_NAMES
from .nemotron_hotwords import TextHotwords
from .stream_asr import BLOCK_SAMPLES, MIN_VOICED_MS, SAMPLE_RATE, RollingStreamASR

log = logging.getLogger(__name__)
# transcribe.cpp 0.4.2 的两组训练分块分别允许 0/1/6/13 和 0/3/6/13。
# 各取最短的非零右上下文，保留前瞻，块长分别为 160 和 320 毫秒。
ATT_RIGHT = {NEMOTRON_EN.key: 1, NEMOTRON.key: 3}


def locale(code: str, languages: tuple[str, ...]) -> str | None:
    """把 LCSAY 语言代码映射到模型实际支持的地区码。空指针选择自动检测。"""
    code = code.lower().replace("_", "-")
    if not code or code == "auto":
        return None
    by_code = {tag.lower(): tag for tag in languages}
    if code in by_code:
        return by_code[code]
    base = code.split("-")[0]
    base = {"no": "nb"}.get(base, base)
    return next((tag for tag in languages if tag.lower().startswith(base + "-")), None)


def turn_boundary(result, sample: int) -> int | None:
    """按 token 发射时刻找原文中的换人点。单独解码的 token 可能缺少词间空格。"""
    tokens = getattr(result, "tokens", ())
    if len(tokens) < 2:
        return None
    text = result.text
    positions = [i for i, ch in enumerate(text) if not ch.isspace()]
    letters = "".join(text[i] for i in positions)
    cursor, previous, boundary = 0, -1, 0
    for token in tokens:
        at = token.t0_ms
        piece = "".join(token.text.replace("▁", " ").split())
        if at < previous or at < 0 or not letters.startswith(piece, cursor):
            return None  # 时间戳损坏或字节 token 无法单独解码时，保留整句
        previous = at
        cursor += len(piece)
        if at * SAMPLE_RATE < sample * 1000:
            boundary = cursor
    if cursor != len(letters) or not 0 < boundary < cursor:
        return None
    index = positions[boundary]
    # 标点归前一句。避免从英文单词或数字中间截断。
    while index < len(text) and text[index] in "，。！？、,.!?…；;”’」 ":
        index += 1
    if index >= len(text):
        return None
    if re.fullmatch(r"[A-Za-z0-9]{2}", text[index - 1:index + 1]):
        return None
    return index


class NemotronASR:
    """一个模型实例同时只能有一个活跃流。按需增开实例，空闲时复用。"""

    streaming = True
    supports_vocabulary = False
    supports_text_hotwords = True

    def __init__(self, gguf_path: str, backend: str = "cpu", language_of=None,
                 device_type: str = "auto", model_key: str = NEMOTRON.key) -> None:
        from . import gpulib

        gpulib.prepare()
        import transcribe_cpp

        self._lib = transcribe_cpp
        self.model_name = NEMOTRON_NAMES[model_key]
        self._english_only = model_key == NEMOTRON_EN.key
        self._att_right = ATT_RIGHT[model_key]
        self.gguf_path = gguf_path
        self.backend = backend
        self.language_of = language_of or (lambda channel: "auto")
        self.corrections = TextHotwords()
        self._device = None
        if backend == "vulkan" and device_type != "auto":
            self._device = next((d for d in self._lib.backends()
                                 if d.kind == "vulkan" and d.device_type == device_type), None)
            if self._device is None:
                name = "核显" if device_type == "igpu" else "独立显卡"
                raise RuntimeError(f"未找到支持 Vulkan 的{name}，请改选自动或 CPU")
        self._lock = threading.Lock()
        self._closed = False
        start = time.perf_counter()
        self._idle = [self._load()]
        self.load_seconds = time.perf_counter() - start

    def _load(self):
        with ExitStack() as stack:
            model = stack.enter_context(self._lib.Model(
                self.gguf_path, backend=self.backend, device=self._device))
            if not model.capabilities.supports_streaming:
                raise RuntimeError("当前模型不支持原生流式识别，请检查 Nemotron 模型文件")
            self.device_name = model.device.description.strip()
            log.info("%s 原生流式 · %s · %s", self.model_name, model.device.name, self.device_name)
            session = stack.enter_context(model.session())
            return stack.pop_all(), session, model.capabilities.languages

    @contextmanager
    def reserve(self):
        """开始采集前为该通道占用一个模型，断句时只重置流，不重新加载。"""
        with self._lock:
            if self._closed:
                raise RuntimeError("Nemotron 已卸载")
            slot = self._idle.pop() if self._idle else None
        if slot is None:
            # 加载另一份权重和预热都不拿池锁，第一路可以继续识别或退出。
            slot = self._load()
            try:
                self._prime(slot)
            except Exception:
                slot[0].close()
                raise
        try:
            with self._lock:
                if self._closed:
                    raise RuntimeError("Nemotron 已卸载")
            yield slot
        finally:
            # 卸载可以与录音收尾并发，绝不能在 feed() 执行中释放 native handle。
            with self._lock:
                closed = self._closed
                if not closed:
                    self._idle.append(slot)
            if closed:
                slot[0].close()

    def open_stream(self, slot, channel: str):
        _, session, languages = slot
        # 英语版没有多语言提示词。语言只用于下游翻译，不传给原生解码器。
        code = "" if self._english_only else self.language_of(channel)
        hint = locale(code, languages)
        if not hint and code and code != "auto":
            log.warning("Nemotron 不支持指定语言 %s，改用自动判断", code)
        family = self._lib.ParakeetStreamOptions(att_context_right=self._att_right)
        return session.stream(language=hint, family=family,
                              timestamps="token" if channel == "speaker" else "none")

    def stream(self, config, vad=None, channel="mic"):
        return NemotronStream(self, config, vad, channel)

    @property
    def hotwords(self) -> tuple[str, ...]:
        return self.corrections.terms

    def set_hotwords(self, terms) -> int:
        self.corrections = TextHotwords(terms or ())
        return len(self.hotwords)

    def set_hotword_spans(self, spans) -> None:
        if spans or self.corrections.spans:
            self.corrections = TextHotwords(self.hotwords, spans)

    def chinese(self, channel: str, detected: str = "") -> bool:
        if self._english_only:
            return False
        code = self.language_of(channel) or "auto"
        if code == "auto":
            code = detected or "auto"
        return code.lower().split("-")[0] in ("zh", "chinese", "auto")

    def warmup(self) -> float:
        start = time.perf_counter()
        with self.reserve() as slot:
            self._prime(slot)
        return time.perf_counter() - start

    def _prime(self, slot) -> None:
        with self.open_stream(slot, "mic") as stream:
            silence = np.zeros(640, dtype=np.float32)
            for _ in range(12):
                stream.feed(silence)
            stream.finalize()

    def transcribe(self, pcm: np.ndarray, channel: str = "mic", *, slot=None,
                   corrections: TextHotwords | None = None) -> AsrResult:
        """离线文件、测速和显式分离的人声也使用相同的原生流式配置。"""
        pcm = np.ascontiguousarray(pcm, dtype=np.float32)
        if pcm.ndim != 1:
            raise ValueError("pcm 必须是一维 16 kHz 单声道 float32")
        start = time.perf_counter()
        words = self.corrections if corrections is None else corrections
        lease = self.reserve() if slot is None else nullcontext(slot)
        with lease as lane, self.open_stream(lane, channel) as stream:
            for i in range(0, pcm.size, SAMPLE_RATE):
                stream.feed(pcm[i:i + SAMPLE_RATE])
            stream.finalize()
            result = stream.snapshot()
        text = words.correct(spoken(result.text), chinese=self.chinese(channel, result.language),
                             seconds=pcm.size / SAMPLE_RATE)
        language = "en" if self._english_only else result.language
        return AsrResult(text, language, pcm.size / SAMPLE_RATE, time.perf_counter() - start)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for resources, _, _ in idle:
            resources.close()


class NemotronStream(RollingStreamASR):
    """保留句子的音频供存档、分人、断句使用。只有第一次开流才补送开头的音频。"""

    def __init__(self, asr, config, vad=None, channel="mic") -> None:
        super().__init__(asr, config, vad)
        self.channel = channel
        self._pool = ExitStack()
        self._slot = None
        self._lease = ExitStack()
        self._native = None
        self._view = ("", "")
        self._published = ""
        self._elapsed = 0
        self._words = asr.corrections
        self._chinese = False
        self.on_error = None
        self._cancelled = threading.Event()
        self.stream_samples = 0
        self.stream_finals = 0

    def _reserve(self) -> None:
        if self._slot is None:
            self._slot = self._pool.enter_context(self._asr.reserve())

    def start(self) -> None:
        if self.cfg.live:
            self._reserve()
        try:
            super().start()
        except Exception:
            self._pool.close()
            self._slot = None
            raise

    def _release(self) -> None:
        self._native = None
        self._lease.close()

    def _clear(self) -> None:
        self._release()
        self._view = ("", "")
        self._published = ""
        self._elapsed = 0
        self._cut_at = -1
        super()._clear()

    def _record_time(self, start: float) -> None:
        elapsed = time.perf_counter() - start
        self.infer_total += elapsed
        self.last_infer_ms = elapsed * 1000

    def _advance(self, chunk: np.ndarray) -> None:
        start = time.perf_counter()
        if self._native is None:
            self._reserve()
            self._words = self._asr.corrections
            self._chinese = self._asr.chinese(self.channel)
            self._native = self._lease.enter_context(
                self._asr.open_stream(self._slot, self.channel))
            chunk = self._audio()
        update = self._native.feed(chunk)
        self.stream_samples += chunk.size
        self.passes += 1
        self._record_time(start)
        changed = update.result_changed or update.committed_changed or update.tentative_changed
        if not changed and self._cut_at < 0:
            return
        view = self._native.text()
        if self._cut_at >= 0:
            self._try_turn(self._native.snapshot(), view.committed)
        if not view.committed.startswith(self._published):
            return
        committed = view.committed[len(self._published):]
        if self._published:
            committed = committed.lstrip()
        self._hyp = spoken(committed + view.tentative)
        pair = self._words.preview(committed, view.tentative, chinese=self._chinese)
        if pair != self._view:
            self._view = pair
            if self.on_partial is not None and not self._cancelled.is_set():
                self.on_partial(*pair)

    def _try_turn(self, result, stable: str) -> None:
        """只发布已确认的前半句。后半句沿用同一条原生流，不回放、不强制结束。"""
        point = self._cut_at
        start = self._total_in - self._after - self._ring_samples
        if point < 0 or self._cancelled.is_set():
            return
        if point <= start:
            self._cut_at = -1
            return
        cut = self._valley_near(point - start, SAMPLE_RATE // 4)
        floor = int(self.cfg.min_decode_ms * SAMPLE_RATE / 1000)
        if cut < floor or self._ring_samples - cut < floor:
            cut = point - start
        if cut < floor or self._ring_samples - cut < floor:
            return
        index = turn_boundary(result, self._elapsed + cut)
        if index is None:
            return
        prefix = result.text[:index].rstrip()
        if not prefix.startswith(self._published) or not stable.startswith(prefix):
            return
        head = spoken(prefix[len(self._published):])
        if not head or not spoken(result.text[index:]):
            return
        audio = self._audio()
        self._published = prefix
        self._elapsed += cut
        self._cut_at = -1
        self.turn_cuts += 1
        self._ring = [audio[cut:]]
        self._ring_samples -= cut
        self._probs = [(end - cut, p) for end, p in self._probs if end > cut]
        voiced = self._voiced_blocks(self._ring[0], self._probs)
        self._voiced_ms = sum(voiced) * BLOCK_SAMPLES * 1000 / SAMPLE_RATE
        self._asked = self._holding = False
        self._view = ("", "")
        self._hyp = spoken(result.text[index:])
        self.final_audio = audio[:cut]
        self.final_end = start + cut + self.dropped_samples
        self.final_pan, self.final_more = None, False
        if self.on_final is not None:
            self.on_final(self._words.correct(head, chinese=self._chinese,
                                              seconds=cut / SAMPLE_RATE))

    def _finish_stream(self) -> None:
        if self._native is None:
            if self._ring_samples:
                self._discard()
            return
        start = time.perf_counter()
        try:
            self._native.finalize()
            self.stream_finals += 1
            result = self._native.snapshot()
            self._chinese = self._asr.chinese(self.channel, getattr(result, "language", ""))
            if self._cut_at >= 0:
                self._try_turn(result, result.text)
            if result.text.startswith(self._published):
                self._hyp = spoken(result.text[len(self._published):])
            elif self._published:
                # 极少数情况下最终快照改写了已发布的字，用剩余时间段取尾句。
                index = turn_boundary(result, self._elapsed)
                if index is not None:
                    self._hyp = spoken(result.text[index:])
        finally:
            self._release()
        self._record_time(start)
        if self._cancelled.is_set():
            self._clear()
        else:
            self._hyp = self._words.correct(self._hyp, chinese=self._chinese,
                                            seconds=self._ring_samples / SAMPLE_RATE)
            self._finalize(split_empty=self.channel == "speaker")

    def _transcribe(self, window: np.ndarray, final: bool = False) -> str:
        # 只供 _apart 显式分离出的独立音轨使用。
        try:
            return self._asr.transcribe(window, channel=self.channel, slot=self._slot,
                                        corrections=self._words).text
        except Exception as exc:  # noqa: BLE001 - 分离失败保留原混音字幕
            log.warning("Nemotron 分离音轨识别失败，保留原句：%s", exc)
            return ""

    def poll(self, chunk: np.ndarray | None = None) -> None:
        if chunk is None or not chunk.size:
            return
        self._push(chunk)
        if self._native is not None or self._voiced_ms >= MIN_VOICED_MS:
            self._advance(chunk)
        if self._silence_run_ms >= self.cfg.min_silence_ms and not self._still_talking():
            self._finish_stream()
        elif self._elapsed + self._ring_samples >= int(self.cfg.max_window_s * SAMPLE_RATE):
            self.forced_final += 1
            self._finish_stream()

    def feed_sync(self, chunk: np.ndarray) -> None:
        self.poll(chunk)

    def _recover(self, exc: BaseException) -> None:
        super()._recover(exc)
        if self.on_error is not None and self.worker_errors == 1:
            self.on_error(f"Nemotron 识别失败，已重置当前语句。{exc}")

    def _worker(self) -> None:
        # 哨兵排在全部有效音频之后。流的创建、推理和回收始终在同一线程。
        while True:
            item = self._q.get()
            if item is None:
                break
            self._took(item)
            if self._cancelled.is_set():
                continue
            try:
                self.poll(item)
            except Exception as exc:  # noqa: BLE001
                self._recover(exc)
        try:
            if self._cancelled.is_set():
                self._clear()
            else:
                self._finish_stream()
        except Exception as exc:  # noqa: BLE001
            self._recover(exc)

    def cancel(self) -> None:
        """用户取消录音时丢弃尚未定稿的部分。"""
        self._cancelled.set()
        self.stop()

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._q.put(None)
        try:
            if self._thread is None:
                self._worker()
            else:
                self._thread.join()
                self._thread = None
        finally:
            self._release()
            self._pool.close()
            self._slot = None
        log.info("Nemotron %s 送入 %d 个采样点，定稿 %d 次，丢掉 %d 点，错误 %d 次",
                 self.channel, self.stream_samples, self.stream_finals, self.dropped_samples,
                 self.worker_errors)
