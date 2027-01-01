"""麦克风这一路：采集、开始、停止、收尾。"""

from __future__ import annotations

import contextlib
import threading
import time

import numpy as np

from ..audio import (
    SPECTRUM_BANDS,
    TARGET_SR,
    MicStream,
    level_ratio,
    levels,
    list_devices,
    match_input_device,
    spectrum,
)
from ..chunking import split_for_translation
from ..i18n import tr
from ..settings import Settings
from ..silence_trim import TRIM, VOICED, SilenceTrimmer, trim_buffer
from ..stream_asr import MIN_VOICED_MS
from ._base import EngineBase
from ._common import (
    MIC_STALL_S,
    PHASE_ERROR,
    PHASE_FINALIZING,
    PHASE_IDLE,
    PHASE_LOADING,
    PHASE_READY,
    PHASE_RECORDING,
    EngineError,
    _lifecycle,
    log,
    streaming_only,
)

#: 一句说完到出字最多差这么久（秒）：在线识别要等服务器回话
RESULT_LATE_S = 5.0


def autostop_after(s: Settings) -> float:
    """语音输入安静多久就自动停止录音（秒）。"""
    return float(s.dictation_autostop_s)


def result_due(s: Settings) -> float:
    """有的识别整句说完才出字：正说着的一句，最多这么久（秒）一定出字了。"""
    return float(s.caption_window_s) + RESULT_LATE_S


class MicMixin(EngineBase):
    @property
    def takes(self) -> int:
        """一共开过几次录音。"""
        return self._take

    # ---------- 采集 ----------
    def _on_audio(self, chunk: np.ndarray) -> None:
        """麦克风回调：只做轻活，绝不阻塞（翻译与解码都在别的线程）。"""
        if chunk is None or not len(chunk):
            return
        self._last_audio_at = time.time()
        # 电平只算一次：音量阈值、空段判定和界面电平条用的是同一个 RMS
        peak, rms = levels(chunk)
        shown_chunk = chunk
        s = self.settings()
        gate_db = int(getattr(s, "mic_gate_db", -100))
        if gate_db > -100:                       # 最左端 = 不过滤
            dur_ms = chunk.size * 1000.0 / TARGET_SR
            if not self._gate.passes(rms, float(gate_db), dur_ms):
                chunk = np.zeros_like(chunk)     # 时间轴不变，下游当静音；界面仍显示真实电平
        else:
            self._gate.reset()
        if self._caption.active and self._caption.finals:
            # 整段缓冲只在「一句都没定稿」时拿来兜底；定稿过就不用留了。开着麦聊
            # 一小时能攒两百多 MB
            if self._parts:
                self._parts, self._voiced_upto = [], 0
        else:
            self._parts.append(chunk)
        if not self._block_s:
            self._block_s = chunk.size / float(TARGET_SR)
        if self._caption.active:
            self._caption.feed(chunk)

        # 频谱每块都算（约 0.2 ms）：整组替换列表，界面线程读到的总是完整的一组
        self.spectrum = spectrum(shown_chunk)
        self._trim_feed(rms if chunk is shown_chunk else 0.0)

        now = time.monotonic()
        if now - self._last_level_ts >= 0.06:
            self._last_level_ts = now
            self.rms = rms
            self.level = level_ratio(rms)
            self.emit("level", {"level": round(self.level, 3), "rms": round(rms, 8),
                                "peak": round(peak, 4)})

    def _trim_feed(self, rms: float, now: float | None = None) -> None:
        """空段丢弃：录音开着却没人说话时，把那段静音从 _parts 里删掉。

        跑在麦克风回调线程里，所以这里**不能拿 self._load_lock**（end() 会
        stop 采集并等回调返回，互等就死锁）。裁剪用整段替换 + 一次性引用赋值，
        读到的列表永远是完整的。
        """
        trim = self._trim
        if trim is None:
            return
        decision = trim.feed(rms, now)
        if decision == VOICED:
            self._voiced_upto = len(self._parts)
            return
        if decision != TRIM:
            return
        parts, dropped = trim_buffer(self._parts, self._voiced_upto, trim.keep_blocks)
        if not dropped:
            return
        self._parts = parts
        self._voiced_upto = len(parts) - min(trim.keep_blocks, len(parts))
        self._trimmed_s += dropped * (self._block_s or 0.064)

    # ---------- 说话 ----------
    def _mic_device(self, s) -> int | None:
        name = str(getattr(s, "mic_device_name", "") or "")
        devices = list_devices() if name else []
        if not devices:
            return s.device
        index, found = match_input_device(devices, s.mic_device, name,
                                          str(getattr(s, "mic_hostapi", "") or ""))
        if not found:
            message = tr("找不到麦克风「{name}」，这次用系统默认设备", name=name)
            log.warning("%s", message)
            self.emit("info", {"message": message})
        return index

    def _watch_mic(self, stream) -> None:
        """盯着这次录音：麦克风拔掉了、或者语音输入很久没出新字，就停下。

        拔掉麦克风时回调只是悄悄停下，不盯着就会一直显示「录音中」。
        """
        while True:
            time.sleep(min(0.5, MIC_STALL_S / 3))
            if self._stream is not stream or self.phase != PHASE_RECORDING:
                return
            if time.time() - self._last_audio_at <= MIC_STALL_S:
                if self._left_alone() and self._autostop(stream):
                    return
                continue
            with self._life_lock:
                if self._stream is not stream:
                    return
                self.last_error = tr("麦克风 {s} 秒没有数据（拔掉了或被占用？），已停止录音",
                                     s=round(MIC_STALL_S))
                self.mic_error = (self.settings().mic_device_name, self.last_error)
                log.warning("%s", self.last_error)
                self.end()
                self.emit("error", {"message": self.last_error})
            return

    @property
    def unattended(self) -> bool:
        """正在录音，而且是按一下开始的（不是按住说话，也不是跟着游戏里的麦克风）。"""
        return self._unattended and self.phase == PHASE_RECORDING

    def _left_alone(self) -> bool:
        """语音输入：按一下开始的录音，是不是已经安静得够久、该自己停了。"""
        s = self.settings()
        now = time.monotonic()
        # 没走滚动识别时说完才出字，看不出有没有在说话
        if not (self._unattended and s.dictation_paste and s.dictation_autostop
                and self._caption.active):
            self._heard.restart(now)            # 说到一半才打开开关的，从打开那一刻算起
            return False
        quiet = self._heard.quiet_for(now)
        if quiet < autostop_after(s):
            return False
        # 定得比一句话还短时，正说着、字还没出来的不算安静
        return quiet >= result_due(s) or not self._caption.speaking

    def _autostop(self, stream) -> bool:
        with self._life_lock:
            # 等锁的工夫里可能已经停了，或者游戏里开了麦、改由那边管了
            if self._stream is not stream or not self._unattended:
                return False
            seconds = round(self._heard.quiet_for(time.monotonic()))
            log.info("语音输入 %d 秒没有新的字，自动停止录音", seconds)
            self.end()
        self.emit("dictation_stopped", {"seconds": seconds})
        return True

    @_lifecycle
    def begin(self) -> dict:
        self._unattended = False             # 按住说话、跟着游戏里的麦克风：停不停由它们说了算
        s = self.settings()
        self.plugins.load_enabled()          # 幂等：已加载的不会重复加载
        if self.phase == PHASE_RECORDING:
            return {"ok": True, "already": True}
        if self.phase == PHASE_FINALIZING:
            return {"ok": False, "reason": "正在收尾，稍等一下"}
        self.stats.record_session_start()
        if self.asr is None:
            self.load()      # 缺模型会抛 EngineError，由 UI 弹下载提示
        if s.translate_enabled:
            self.ensure_local_model()
        self._parts = []
        self.spectrum = [0.0] * SPECTRUM_BANDS     # 别让上一段的柱子闪一下
        self._take += 1
        if not self._paste_pending:           # 上一段还没贴出去的话，接着往后记
            self._session_pairs = []
        self._voiced_upto = 0
        self._trimmed_s = 0.0
        self._block_s = 0.0
        self._trim = None
        trim_s = float(getattr(s, "ptt_silence_trim_s", 5.0) or 0.0)
        if trim_s > 0:
            self._trim = SilenceTrimmer(
                trim_s, speech_rms=float(getattr(s, "ptt_speech_rms", 0.008) or 0.008)
            )
        self._dictation.forget()
        self._heard.restart(time.monotonic())
        # 当语音输入法用时要边说边贴：实时字幕关着也得走滚动识别
        if (s.live_caption or s.partial_translate or s.dictation_paste
                or streaming_only(self.asr)):
            self._caption.begin(deliver=True, show=bool(s.live_caption))
        self._incr.begin()
        try:
            self._stream = MicStream(self._mic_device(s), self._on_audio, blocksize_16k=1024)
            self._stream.start()
        except Exception as exc:
            stream, self._stream = self._stream, None
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.stop()
            self._caption.end(wait=False)           # 识别线程已经开了，别留着
            self.phase = PHASE_ERROR
            self.last_error = f"打开麦克风失败：{exc}"
            self.mic_error = (s.mic_device_name, self.last_error)
            self.emit("error", {"message": self.last_error})
            raise EngineError(self.last_error) from exc
        self.mic_error = None
        self._t0 = time.time()
        self.duration = 0.0
        self.phase = PHASE_RECORDING
        self._last_audio_at = time.time()
        threading.Thread(target=self._watch_mic, args=(self._stream,), name="mic-watch",
                         daemon=True).start()
        self.emit("state", self.state())
        log.info("开始录音（%s）", s.mode)
        return {"ok": True, "mode": s.mode}

    @_lifecycle
    def end(self) -> dict:
        if self.phase != PHASE_RECORDING:
            return {"ok": True, "was_active": False}
        self.phase = PHASE_FINALIZING
        self.duration = time.time() - self._t0
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:  # noqa: BLE001
                log.info("关闭麦克风失败：%s", exc)
        finals = self._caption.end() if self._caption.active else []
        self.emit("state", self.state())

        # 统计：本次会话时长 + 守卫/重试计数（判掉多少句、重试几次）
        self.stats.record_recording(self.duration)
        try:
            snap = self._incr.snapshot()
            self.stats.record_guard(
                rejected=int(snap.get("window_rejected", 0)),
                retries=int(snap.get("retries", 0)),
                failed=int(snap.get("failed", 0)))
        except Exception:  # noqa: BLE001
            pass
        self.stats.save()

        threading.Thread(target=self._finish, args=(finals,), name="finish", daemon=True).start()
        incr_snap = self._incr.snapshot()
        log.info("录音结束：%.1fs，字幕定稿 %d 句，已投递 %d 句",
                 self.duration, len(finals), incr_snap.get("sentences", 0))
        return {"ok": True, "duration": round(self.duration, 2), "sentences": len(finals)}

    @_lifecycle
    def toggle(self) -> dict:
        if self.phase == PHASE_RECORDING:
            return self.end()
        if self.phase in (PHASE_FINALIZING, PHASE_LOADING):
            return {"ok": False, "reason": "正在收尾，稍等一下"}
        result = self.begin()
        self._unattended = True
        return result

    def _finish(self, finals: list[str]) -> None:
        s = self.settings()
        # 收尾**只补投那些还没投过的句子**：
        #   * 字幕开着：每定稿一句 CaptionService._on_final 就 feed 过了；
        # 以前这里把 finals 再 feed 一遍，于是每句翻两次、chatbox 发两次、日志两条
        # （这就是"结束时会重发一遍"的根因）。只有字幕一句都没定稿时才走整段兜底。
        try:
            sentences = [] if finals else self._transcribe_parts()
            stt_ms = getattr(self, "_pending_stt_ms", None)
            self._pending_stt_ms = None
            extra, self._pending_record = getattr(self, "_pending_record", {}), {}
            for sentence in sentences:
                self.feed_sentence(sentence, stt_ms, **extra)
            if sentences:
                log.info("收尾兜底投递 %d 句（字幕未定稿）", len(sentences))
            self._incr.end(wait_s=max(2.0, float(s.timeout_s) * 0.5))
            # 翻页分布要等发送队伍真正排空才有准数：end() 里那一次快照只是"到目前为止"。
            try:
                self.stats.record_pages(self._incr.snapshot())
                self.stats.save()
            except Exception as exc:  # noqa: BLE001
                log.info("记录翻页统计失败：%s", exc)
            self._paste_when_drained()
        except Exception as exc:  # noqa: BLE001
            log.warning("收尾失败：%s", exc)
            self.emit("error", {"message": f"收尾失败：{exc}"})
        finally:
            # 翻译队列已排空（incr.end 在上面），提示也该灭了
            self._typing(False)
            self._trim = None
            self.phase = PHASE_READY if self.asr is not None else PHASE_IDLE
            self.emit("state", self.state())

    def _transcribe_parts(self) -> list[str]:
        """整段兜底识别：字幕一句都没定稿时（说得很短 / 字幕关着）。

        在线识别是边说边发的，发过的不再整段发一遍；只补说得太轻、音量没到开口线的，
        而且要真的有人声：静音发出去既违背「没人说话时不发」，又可能认出瞎编的字。
        """
        parts, self._parts = self._parts, []
        asr = self.asr
        online = streaming_only(asr)
        if not parts or asr is None or (online and self._caption.tried):
            return []
        pcm = np.concatenate(parts)
        if pcm.size < 1600:
            return []
        try:
            from ..vad import speech_span

            span = speech_span(self._ensure_vad(), pcm,
                               min_speech_ms=MIN_VOICED_MS if online else 0.0)
        except Exception as exc:  # noqa: BLE001
            log.info("人声判定模型打不开：%s", exc)
            span = None
        if span is not None:
            pcm = pcm[span[0]:span[1]]
        elif online:
            return []
        result = asr.transcribe(pcm)
        text = self._recognized((result.text or "").strip())
        if not text:
            return []
        self.emit("asr", {"text": text, "audio_s": round(result.audio_seconds, 2),
                          "infer_ms": round(result.infer_seconds * 1000)})
        sentences = split_for_translation(text)
        self._pending_stt_ms = result.infer_seconds * 1000 / max(1, len(sentences))
        self._pending_record = self._record("mic", text, pcm, result.infer_seconds)
        return sentences

    @_lifecycle
    def cancel(self) -> dict:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001
                pass
        self._typing(False)
        self._caption.end(wait=False)
        self._parts = []
        self._trim = None
        self._voiced_upto = 0
        self.phase = PHASE_READY if self.asr is not None else PHASE_IDLE
        self.emit("state", self.state())
        return {"ok": True}
