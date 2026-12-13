"""编排：采集 → 识别 → 翻译 → 输出。

一次「说话」的生命周期（`mode=ptt`，默认）：
    begin()  开麦、启动逐句同传、启动实时字幕（滚动窗口重解码）
    边说     字幕每定稿一句 → 立刻 feed 给翻译队列（边说话边翻，不等说完）
    end()    关麦；若字幕一句都没定稿（说得很短/字幕关着）就整段识别兜底
             然后等翻译队列按 chatbox 节流发完

`mode=vad` 时语义一样，只是「一句话的边界」由 Silero VAD 自动切：
热键按一下开始常听，再按一下停。

所有跨线程的东西都在这里收口：UI 只读 `state()`，事件通过 `on_event` 推出去。
"""

from __future__ import annotations

import copy
import functools
import logging
import threading
import time
from typing import Any

import numpy as np

from . import asr_bench, gpulib, romanize, rules, zhconv
from .asr import EDGE, SENSEVOICE, asr_model_path, build_asr
from .asr_queue import AsrQueue
from .audio import (
    SPECTRUM_BANDS,
    TARGET_SR,
    MicGate,
    MicStream,
    level_ratio,
    levels,
    list_devices,
    match_input_device,
    resample,
    spectrum,
)
from .bubble_edit import MIN_GAP_S as EDIT_MIN_GAP_S
from .bubble_edit import BubbleEdit
from .chunking import build_messages, format_pair, split_for_translation
from .i18n import tr
from .incr import HELD, IncrementalTranslator
from .journal import Journal
from .mt_fallback import FallbackTranslator
from .outputs import (
    CHATBOX_INPUT,
    MAX_CHARS,
    ChatboxSender,
    HistoryLog,
    OscConfig,
    live_text,
    paste_text,
    set_clipboard,
)
from .partial import PartialTranslator
from .playback import Player
from .router import ChannelRouter
from .settings import ENGINE_LOCAL, ENGINE_VOLC, parse_hotwords
from .silence_trim import TRIM, VOICED, SilenceTrimmer, trim_buffer
from .stats import Stats
from .stream_asr import RollingConfig, RollingStreamASR
from .translator import build_translator
from .tts import TtsService

log = logging.getLogger("engine")

PHASE_IDLE = "idle"
PHASE_LOADING = "loading"
PHASE_READY = "ready"
PHASE_RECORDING = "recording"
PHASE_FINALIZING = "finalizing"
PHASE_ERROR = "error"

EDIT_JOIN_S = 5.0                 # 上一次修正收尾最多等这么久
LIVE_KEEP_S = 20.0                # 流式识别时，这么新的上一条译文留在气泡上面
PARTIAL_TIMEOUT_S = 5.0           # 半句译文过时得快，别让它挂太久
AUTO_STEP_MS = {"vulkan": 400, "cpu": 900, SENSEVOICE: 900}
#: 实时字幕预览解码的占用上限（定稿不受限）。实测（137 s 回放，Qwen3-ASR vulkan）：
#: 0.2 把识别累计时间从 47.7 s 降到 35.7 s，首字 / 定稿延迟中位数不变、整段错字率不变。
#: CPU 后端定稿本身就重（占空比 ~70%），收得太紧只会让字幕卡顿，留 0.35。
AUTO_DUTY = {"vulkan": 0.2, "cpu": 0.35, SENSEVOICE: 0.35}
#: 录音中这么久一块音频都没有，就当麦克风没了（正常回调间隔 64 ms）
MIC_STALL_S = 4.0
#: 本地翻译模型还在加载时，句子最多等这么久
LOCAL_WAIT_S = 120.0
#: 麦克风翻译失败的提示最多这么久弹一次
MIC_FAIL_NOTICE_S = 30.0
#: 整段自动粘贴最多等发送队列这么久（长句翻页时气泡要排很久）
PASTE_WAIT_S = 120.0
#: 重识别切出段时抢不到会话就隔这么久再试，最多这么多次（永远让位给实时出字）
REDECODE_WAIT_S, REDECODE_TRIES = 0.2, 40


def rolling_config(s, backend: str = "") -> RollingConfig:
    """两条通道「边走边出字」的同一份参数。

    麦克风与扬声器通道**必须一模一样**：步长、单句窗口、定稿静音都取自同一批
    设置，否则同一句话在两个窗口里出字的节奏会不一样，用户会以为哪一路坏了。
    步长 0 表示按后端自动 —— vulkan 400 ms（3 s 窗口实测 106 ms，占空比约 35%），
    cpu 900 ms（再快也跑不完，只会把队列堆满）。步长只是下限：句子变长、解一次变慢时
    RollingStreamASR 会按 max_duty 自动拉开间隔。`backend` 是实际加载用的后端
    （缺显卡加速库时设置里是 vulkan、实际跑在 cpu 上），不给就按设置。
    """
    name = backend or getattr(s, "asr_backend", "vulkan")
    step = int(getattr(s, "caption_step_ms", 0) or 0) or AUTO_STEP_MS.get(name, 900)
    return RollingConfig(
        step_ms=step,
        # 高级选项「字幕不限频」：1.0 = 只按步长刷，不看识别占了多少时间
        max_duty=1.0 if getattr(s, "caption_unthrottled", False) else AUTO_DUTY.get(name, 0.35),
        max_window_s=float(getattr(s, "caption_window_s", 10.0) or 10.0),
        min_decode_ms=400.0,
        # 定稿阈值（默认 500 ms）：决定「什么时候把当前窗口封成一句投给翻译」。
        min_silence_ms=float(getattr(s, "caption_min_silence_ms", 500) or 500),
    )


class EngineError(RuntimeError):
    pass


def new_stream(asr, config: RollingConfig, vad=None, channel: str = "mic"):
    """实时字幕用的流：自带流式的后端（Edge）走它自己的，其余走滚动窗口重解码。"""
    if getattr(asr, "streaming", False):
        return asr.stream(config, vad=vad, channel=channel)
    return RollingStreamASR(asr, config, vad=vad)


def streaming_only(asr) -> bool:
    """这个后端只能边说边推（Edge）：字幕关着也得走流式，只是不显示中间结果。"""
    return bool(getattr(asr, "streaming", False))


def _lifecycle(method):
    """开始 / 停止 / 卸载互斥：热键、界面按钮、看门狗可能同时进来。"""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._life_lock:
            return method(self, *args, **kwargs)

    return wrapper


class CaptionService:
    """实时字幕：滚动窗口重解码，把「已经稳定」和「还在猜」分开。

    只在 `asr_backend=vulkan` 时跟得上（3 s 窗口 106 ms）；cpu 下自动放宽到 900 ms
    一轮，能用但很钝。解码和正式识别共用同一个会话，抢不到锁的轮次直接跳过。

    句子边界不是热键给的：热键只管一次「说话」的开头和结尾（RegisterHotKey 只有
    按下、没有抬起）。一句什么时候定稿投给翻译，只看连续静音达到
    `caption_min_silence_ms`（默认 500 ms）—— 达标那一轮先补一次解码再 finalize，
    否则发出去的是上一个 step 的旧假设（残句）。
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._rolling: Any = None          # RollingStreamASR，或 Edge 的 EdgeStream
        self.active = False
        self.stable = ""
        self.tentative = ""
        self.finals: list[str] = []
        self.deliver = True        # 定稿是否投递翻译（vad 模式由 VAD 段负责，这里只显示）
        self.show = True           # False：只为流式后端识别，字幕本身关着、不往界面推
        self._lock = threading.Lock()

    def begin(self, deliver: bool = True, show: bool = True) -> dict:
        s = self._engine.settings()
        self.deliver = bool(deliver)
        self.show = bool(show)
        asr = self._engine.asr
        if asr is None:
            return {"ok": False, "reason": "识别引擎未加载"}
        config = rolling_config(s, str(self._engine.asr_info.get("backend") or ""))
        step = config.step_ms
        with self._lock:
            if self._rolling is not None:
                self._rolling.stop()
            rolling = new_stream(asr, config, channel="mic")
            rolling.on_partial = self._on_partial
            rolling.on_final = lambda text, r=rolling: self._on_final(text, r.final_audio)
            if hasattr(rolling, "on_error"):
                rolling.on_error = lambda message: self._engine.emit(
                    "error", {"message": message})
            rolling.start()
            self._rolling = rolling
            self.active = True
            self.stable = self.tentative = ""
            self.finals = []
        return {"ok": True, "step_ms": step}

    def _on_partial(self, stable: str, tentative: str) -> None:
        stable, tentative = self._engine._recognized(stable), self._engine._recognized(tentative)
        self.stable, self.tentative = stable, tentative
        self._engine.show_live_asr(stable + tentative)
        self._engine.offer_partial("mic", stable, tentative)
        if self.show:
            self._engine.emit("caption", {"stable": stable, "tentative": tentative,
                                          "final": False})

    def _on_final(self, text: str, audio: np.ndarray | None = None) -> None:
        self._engine.finish_partial("mic")
        text = self._engine._recognized((text or "").strip())
        self.stable, self.tentative = text, ""
        if text:
            with self._lock:
                self.finals.append(text)
        if self.show:
            self._engine.emit("caption", {"stable": text, "tentative": "", "final": True})
        if text and self.deliver:
            rolling = self._rolling
            stt_ms = float(getattr(rolling, "last_infer_ms", 0.0) or 0.0)
            self._engine.feed_sentence(text, stt_ms or None,
                                       **self._engine._record("mic", text, audio))

    def feed(self, pcm: np.ndarray) -> None:
        rolling = self._rolling
        if rolling is not None and pcm is not None and len(pcm):
            rolling.feed(pcm)

    def end(self) -> list[str]:
        with self._lock:
            rolling, self._rolling = self._rolling, None
            self.active = False
        if rolling is not None:
            rolling.stop()          # 内部会把最后半句 flush 成 final
            log.info("实时字幕结束：%d 轮重识别，跳过 %d 轮，停顿省掉 %d 轮，窗口强切 %d 次，"
                     "识别累计 %.1f s", rolling.passes, rolling.skipped, rolling.idle_skips,
                     rolling.forced_final, rolling.infer_total)
        with self._lock:
            return list(self.finals)


class Engine:
    """一个进程一个引擎。UI、CLI、自检脚本都通过它干活。"""

    def __init__(self, settings_provider, on_event=None) -> None:
        self._settings = settings_provider
        self._on_event = on_event

        self.phase = PHASE_IDLE
        self.asr = None
        self.asr_info: dict = {}
        self._translator = None
        self._translator_key: tuple | None = None
        # 两条通道用不同的目标语言 → 需要两个翻译器实例（各自一条 keep-alive 池）。
        # 只缓存最老的三个，防止用户反复改语言时连接泄漏。
        self._translators: dict[tuple, object] = {}
        self._caption = CaptionService(self)
        #: 边说边翻（开关关着时什么都不做）
        self._partial = PartialTranslator(self._translate_partial, self._on_partial_translation)
        self._partial_dst = ""                 # 我这一句目前的半句译文
        self._partial_src = ""                 # 对应时刻识别到的原文
        self._incr = IncrementalTranslator(
            translator_factory=self._ready_translator,
            config_provider=settings_provider,
            on_published=self._on_published,
            send=self._send_chatbox,
            on_failed=self._on_translate_failed,
            on_untranslated=self._on_untranslated,
            on_idle=lambda: self._typing(False),
            on_translated=lambda dst: self.tts.say(dst),
            on_speech_failed=lambda: self.emit(
                "tts_error", {"message": tr("这句没翻出来，没有朗读")}),
            on_skipped=lambda: self.emit("info", {"message": tr("按规则，这句没有发送")}),
        )
        #: 朗读麦克风那句的译文（开关关着时什么都不做）
        self.tts = TtsService(settings_provider, emit=self.emit)
        self._history = HistoryLog()
        #: 会话记录与说话人识别（后台线程）；回放时扬声器通道会静音
        self.journal = Journal(settings_provider, emit=self.emit, transcribe=self._redecode)
        self.player = Player()
        # 非麦克风通道的出口（屏幕固定窗口等）。界面启动时往这里注册，
        # 引擎只负责把译文交过来，不知道它长什么样。
        self.router = ChannelRouter()
        self.stats = Stats.load()          # 只记数字与耗时，不记文本
        self._stats_dirty = 0
        self._osc: ChatboxSender | None = None
        self._osc_key: tuple | None = None

        self._load_lock = threading.Lock()
        self._loader_lock = threading.Lock()   # 同一时间只有一个线程在加载模型
        self._life_lock = threading.RLock()    # 开始 / 停止 / 卸载互斥
        self._last_audio_at = 0.0
        self._speaker_vad = None
        self._stream: MicStream | None = None
        self._parts: list[np.ndarray] = []
        self._vad_model = None
        # 两条通道共用的识别队列：一个会话、一个工作线程、按通道优先级出队。
        self._asr_queue: AsrQueue | None = None
        # 第二路（扬声器通道）：采集流、切分器、独立的热键状态。
        self._speaker_stream = None
        self._speaker_only = ""                 # 非空：这次扬声器通道只听这个程序
        self._speaker_seg = None
        #: 扬声器通道的滚动重解码器（实时字幕）。和麦克风那条是同一套
        #: `RollingStreamASR`，只在 `live_caption` 打开时建。
        self._speaker_rolling: RollingStreamASR | None = None
        self._speaker_phase = "idle"
        self._speaker_device = ""
        self._speaker_watch = None
        # 第三路：屏幕文字。模型按需加载（约 30 MB，首次下载），不做常驻。
        self._ocr_watcher = None
        self._ocr_engine = None
        self._ocr_phase = "idle"
        # 本地翻译服务（llama-server 子进程）。默认不启动，用户点"加载"才占显存。
        self._local_engine = None
        self._local_pending = None              # 正在启动中的那个
        self._local_generation = 0              # 每次卸载加一：启动到一半的作废
        self._local_load_lock = threading.Lock()
        self._local_thread: threading.Thread | None = None
        self._local_ready = threading.Event()   # 没在自动加载时一直是置位的
        self._local_ready.set()
        self._t0 = 0.0
        self._last_level_ts = 0.0
        self._gate = MicGate()
        self.level = 0.0
        self.rms = 0.0
        self.spectrum = [0.0] * SPECTRUM_BANDS     # 界面频谱柱
        self.last_error = ""
        # 状态灯要分得清是哪一环坏了：识别模型加载失败 / 麦克风（出事时选的设备名, 说明）
        self.asr_error = ""
        self.mic_error: tuple[str, str] | None = None
        self.recent: list[dict] = []      # 最近发布的几条，UI 直接画
        self._session_pairs: list[tuple[str, str]] = []   # 本次会话（begin→end）我说的话
        self._take = 0                    # 每次开始录音加一
        self._paste_pending = False       # 上一段还在等发送队列排空后粘贴
        self._mic_fail_at = float("-inf")
        self.duration = 0.0
        # 空段丢弃：判定在 _trim 里，裁剪动作在 _trim_feed 里。只在 ptt 模式生效 ——
        # vad 模式本来就没说话不产段，不需要裁。
        self._trim = None
        self._voiced_upto = 0
        self._trimmed_s = 0.0
        self._block_s = 0.0
        # chatbox「正在输入」：ASR 一出字就点亮，翻译队列排空后熄灭
        self._typing_lit = False
        self._edit: BubbleEdit | None = None
        self._screen = ("", 0.0)           # 气泡里上一条正式消息与发出的时刻

    # ---------- 事件 ----------
    def emit(self, name: str, payload: dict | None = None) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(name, payload or {})
        except Exception:  # noqa: BLE001
            pass

    def settings(self):
        return self._settings()

    def _on_published(self, dst: str, src: str, metrics: dict | None = None) -> None:
        s = self.settings()
        metrics = metrics or {}
        channel = str(metrics.get("channel") or "mic")
        typed = bool(metrics.get("typed"))     # 打字的不自动粘贴：前台就是我们的输入框
        item = {
            "dst": dst,
            "src": src,
            "channel": channel,
            "ts": time.time(),
            "stt_ms": metrics.get("stt_ms"),
            "translate_ms": metrics.get("translate_ms"),
            # 这一句出去时 chatbox 实际收到的报文（一次发送一个元素；翻页/并条
            # 会让它变成多条）。OSC 关着或没发出去时是空列表。
            "chatbox": list(metrics.get("chatbox") or []),
            "line": metrics.get("line"),
            "typed": typed,
        }
        item["roman"] = self._roman(dst, channel)
        if channel == "mic" and not typed:
            item["window"] = self._window_roman(src, dst)
        self.recent = ([*self.recent, item])[-200:]
        if channel == "mic" and not typed:    # 粘贴出去的只能是我自己说的话
            self._session_pairs.append((dst, src))
        self._history.append(dst, src, s.target_lang)
        if metrics.get("line") and not metrics.get("plain"):
            self.journal.translated(metrics["line"], dst)
        self._record_stats_publish(dst, src, s, metrics)
        auto_paste = s.clipboard_auto_paste and not typed
        if channel == "mic" and (s.clipboard_enabled or s.clipboard_auto_paste):
            payload = self.clipboard_payload([(dst, src)])
            if payload and not auto_paste and set_clipboard(payload):
                self.stats.record_clipboard()
        self.emit("published", item)
        if channel == "mic" and auto_paste and s.clipboard_paste_when == "each":
            payload = self.clipboard_payload([(dst, src)])
            if payload:
                paste_text(payload, delay_ms=int(s.clipboard_paste_delay_ms))

    def _record_stats_publish(self, dst: str, src: str, s, metrics: dict) -> None:
        """累计一条已发布句子的统计；每 10 句落一次盘，避免每句都写文件。"""
        try:
            self.stats.record_publish(
                src=src, dst=dst,
                target_lang=getattr(s, "target_lang", ""),
                source_lang=getattr(s, "source_lang", ""),
                stt_ms=metrics.get("stt_ms"),
                translate_ms=metrics.get("translate_ms"),
                channel=str(metrics.get("channel") or "mic"))
            self._stats_dirty += 1
            if self._stats_dirty >= 10:
                self._stats_dirty = 0
                self.stats.save()
        except Exception as exc:                # noqa: BLE001 - 统计永远不能影响主链路
            log.info("统计记录失败：%s", exc)

    def record_channel_display(self, channel: str, src: str, dst: str = "") -> None:
        """窗口类通道「只显示、不发布」的一条也要进统计。

        图像识别关掉翻译（只看原文）、或者翻译端点挂掉退回原文时，句子根本没走
        `_on_published`，统计里就永远缺这一条 —— 界面上表现为「图像识别从来没
        进过统计」，看起来像功能不存在，其实只是没记账。同一个计数、同一次落盘。
        """
        try:
            self.stats.record_channel_sentence(channel, src=src, dst=dst)
            self._stats_dirty += 1
            if self._stats_dirty >= 10:
                self._stats_dirty = 0
                self.stats.save()
        except Exception as exc:                # noqa: BLE001 - 统计不能影响主链路
            log.info("通道统计记录失败：%s", exc)

    def _roman(self, text: str, channel: str = "mic") -> str:
        """这一路开了注音、输出是中文或日语时的注音行；否则空串。"""
        pinyin = romanize.for_channel(self.settings(), channel)
        if pinyin is None:
            return ""
        try:
            return pinyin(text)
        except Exception as exc:  # noqa: BLE001 - 拼音失败不能连累译文
            log.warning("生成注音失败：%s", exc)
            return ""

    def _window_roman(self, src: str, dst: str) -> dict:
        """扬声器窗口把我这句也显示进去时带的注音。"""
        try:
            spoken, translated, inline = romanize.for_window_mine(self.settings(), src, dst)
        except Exception as exc:  # noqa: BLE001 - 注音失败不能连累译文
            log.warning("生成注音失败：%s", exc)
            return {}
        return {"src_roman": spoken, "roman": translated, "inline": inline}

    def _source_roman(self, text: str, channel: str) -> str:
        try:
            if channel == "mic":
                annotate = romanize.for_spoken(self.settings())
                return annotate(text) if annotate else ""
            return romanize.for_source(self.settings(), channel, text)
        except Exception as exc:  # noqa: BLE001 - 注音失败不能连累译文
            log.warning("生成原文注音失败：%s", exc)
            return ""

    def clipboard_payload(self, pairs: list[tuple[str, str]] | None = None) -> str:
        """按设置把译文/原文/两者拼成要进剪贴板的文本，一句一行。"""
        s = self.settings()
        items = list(pairs if pairs is not None else self._session_pairs)
        if not items:
            return ""
        mode = str(getattr(s, "clipboard_mode", "translation") or "translation")
        flipped = bool(getattr(s, "source_first", False))
        lines: list[str] = []
        for dst, src in items:
            dst = (dst or "").strip()
            src = (src or "").strip()
            roman = self._roman(dst) if dst and mode != "source" else ""
            spoken = self._source_roman(src, "mic") if src and mode == "both" else ""
            if mode == "source":
                line = src
            elif roman:                       # 和气泡一样分行：中文 / 拼音 / (原文)
                line = format_pair(dst, src, mode == "both", roman, flipped, spoken)
            elif mode == "both":
                line = (format_pair(dst, src, source_first=flipped, source_roman=spoken)
                        if dst and src else (dst or src))
            else:
                line = dst
            if line:
                lines.append(line)
        return chr(10).join(lines).strip()

    def _paste_session(self) -> None:
        """会话结束时把整段译文粘一次（默认的自动粘贴时机）。"""
        s = self.settings()
        if not s.clipboard_auto_paste or s.clipboard_paste_when != "session":
            return
        payload = self.clipboard_payload()
        if not payload:
            return
        if paste_text(payload, delay_ms=int(s.clipboard_paste_delay_ms)):
            log.info("已把本次会话译文粘贴到前台窗口（%d 字）", len(payload))
            self.emit("paste", {"chars": len(payload)})

    def _paste_when_drained(self) -> None:
        """整段粘贴要等气泡节流把这一段发完，否则贴出去的是半段。

        等待放在单独线程里：收尾阶段不能被拖住，用户得能马上开始下一段。下一段
        真的开始了就不在这里贴，句子留在本子上，下一段结束时一起贴。
        """
        s = self.settings()
        if not s.clipboard_auto_paste or s.clipboard_paste_when != "session":
            self._paste_pending = False
            return
        wait = getattr(self._incr, "wait_drained", None)
        if wait is None or wait(0.0):
            self._paste_pending = False
            self._paste_session()
            return
        take = self._take
        self._paste_pending = True

        def later() -> None:
            wait(PASTE_WAIT_S)
            if take != self._take:
                return
            self._paste_pending = False
            self._paste_session()

        threading.Thread(target=later, name="paste-session", daemon=True).start()

    def _send_chatbox(self, text: str, min_interval: float,
                      channel: str = "mic", src: str | None = None,
                      token: object = None, line: int | None = None,
                      page: int = 1, pages: int = 1,
                      sources: tuple[str, ...] = ()) -> dict | None:
        """发一条 chatbox，并把**实际发出去的报文**以 dict 交回去。

        返回的就是 VRChat 侧看到的那一包：地址 `/chatbox/input`，参数
        `[文本, 立即发送, 提示音]`。文本可能已被截到 144 字上限，所以记的是
        发送后的结果，不是调用时想发的内容 —— 界面上「chatbox」那一列要的是
        前者。OSC 关着 / 发送失败时返回 None。
        """
        s = self.settings()
        if channel != "mic":
            # 扬声器通道 / 屏幕文字不进 VRChat 气泡：气泡是给别人看的，
            # 把别人的话或界面文字再贴进气泡没有意义，144 字上限也挤不下。
            # 这两条通道的去处是屏幕上的固定窗口。
            # 原句跟着译文走：窗口按它把译文挂到对应的那一行下面
            meta: dict = {"channel": channel}
            if src is not None:
                meta["src"] = src
            if token is not None:
                meta["token"] = token
            if line:
                meta["line"] = line
            roman = self._roman(text, channel)
            if roman:
                meta["roman"] = roman
            source_roman = self._source_roman(src, channel) if src else ""
            if source_roman:
                meta["src_roman"] = source_roman
            if (roman or source_roman) and s.annotate_inline:
                meta["roman_inline"] = True
            self.router.deliver(channel, text, meta)
            return None
        if self.router.has("mic"):
            # 额外的输出端（见 router.OutputSink）：不依赖 OSC 开没开，没人登记就一点开销都没有
            meta = {"channel": "mic"}
            if src is not None:
                meta["src"] = src
            self.router.deliver("mic", text, meta)
        if not s.osc_enabled:
            return None
        sender = self._sender(s)
        sender.wait_turn(min_interval)
        if self._edit is not None and self._edit.active:
            return HELD
        sent = sender.send(text)
        self.stats.record_osc()
        if not sent:
            return None
        self._screen = (sent, time.monotonic())
        # 长句翻页时整句发完才有 published；界面上的气泡要跟着每一页换
        self.emit("chatbox_page", {"text": sent, "page": page, "pages": pages,
                                   "sources": list(sources)})
        return {
            "ts": time.time(),
            "address": CHATBOX_INPUT,
            "args": [sent, True, bool(s.play_sound)],
        }

    # ---------- 边说边翻 ----------
    def offer_partial(self, channel: str, stable: str, tentative: str) -> None:
        s = self.settings()
        if s.engine == ENGINE_VOLC and (channel != "mic" or s.translate_enabled):
            self.get_translator(self._incr._variant_for(channel) or s).preconnect()
        if s.engine == ENGINE_LOCAL and not self._local_ready.is_set():
            return                                  # 半句不值得排队等模型
        on = s.speaker_partial_translate if channel == "speaker" else s.partial_translate
        if on and (channel != "mic" or s.translate_enabled):
            self._partial.offer(channel, stable, tentative)

    def finish_partial(self, channel: str) -> None:
        self._partial.finish(channel)
        if channel == "mic":
            self._partial_dst = self._partial_src = ""

    def _translate_partial(self, channel: str, text: str) -> str | None:
        """半句的翻译：单独一个翻译器实例，时限短，不影响定稿那条路。"""
        s = copy.copy(self._incr._variant_for(channel) or self.settings())
        s.timeout_s = min(float(s.timeout_s), PARTIAL_TIMEOUT_S)
        translator = self.get_translator(s, purpose="partial")
        translator.deadline = time.monotonic() + s.timeout_s
        result = translator.translate_window(text)
        return result[1] if result else None

    def _on_partial_translation(self, channel: str, src: str, dst: str) -> None:
        if channel == "mic":
            self._partial_dst = dst
            self.show_live_asr(self._partial_src or src)
        self.emit("partial_translation", {"channel": channel, "src": src, "dst": dst})

    def show_live_asr(self, partial: str) -> None:
        """麦克风还在说（开了边说边翻）：把「半句译文 (正在说的原文)」刷进气泡，两边一起更新。"""
        s = self.settings()
        self._partial_src = partial
        if self._incr.unsent():
            return                                  # 前面的话还在排队：半句不许插到它们前头
        draft = self._partial_dst if s.partial_translate else ""
        if draft and getattr(s, "rules_enabled", False):
            # 半句也会发进气泡，同样过一遍规则，免得不该发的先露出来
            plan = rules.plan(rules.clean(s.rules), partial)
            draft, partial = plan.finish(draft) or "", plan.src
        if not partial.strip() or not draft:
            self.emit("chatbox_live", {"text": ""})       # 气泡里这会儿不放识别内容
            return
        if self._edit is not None and self._edit.active:
            return
        sent, at = self._screen
        age = time.monotonic() - at
        above = sent if sent and age < LIVE_KEEP_S else ""
        pair = format_pair(draft, partial.strip(), bool(s.show_source), "",
                           bool(getattr(s, "source_first", False)))
        text = live_text(pair, above, ellipsis=False)
        if above and not text.startswith(above) and age < float(s.min_interval_s):
            return                          # 放不下上一条译文时，先让它停够时间再盖掉
        shown = text[:MAX_CHARS]
        # 首页气泡放的就是发给 VRChat 的这一串字，一个字符都不差（OSC 关着时就是「本来会发」的）
        if not s.osc_enabled or self._sender(s).live(text):
            self.emit("chatbox_live", {"text": shown})

    def clear_chatbox(self) -> None:
        """清掉 VRChat 头顶的气泡。正在修正的那次按删空收尾，别把原文又发回去。"""
        self.end_bubble_edit("")
        self._incr.forget_bubble()
        self._partial_dst = self._partial_src = ""
        s = self.settings()
        if s.osc_enabled:
            self._sender(s).clear()
        self._screen = ("", 0.0)

    # ---------- 手动修正气泡 ----------
    def begin_bubble_edit(self, text: str) -> None:
        """开始改屏幕上那条：麦克风道的新结果先扣住，改的内容持续刷到 chatbox。"""
        old = self._edit
        if old is not None:
            old.finish(old.text)
            old.join(EDIT_JOIN_S)
        self._incr.hold()

        def send(content: str) -> None:
            s = self.settings()
            if s.osc_enabled:
                sender = self._sender(s)
                sender.wait_turn(EDIT_MIN_GAP_S)
                if content.strip():
                    sender.refresh(content)
                else:
                    sender.clear()

        def done(content: str, timed_out: bool) -> None:
            if not content.strip():
                self._partial_dst = self._partial_src = ""
                self._screen = ("", 0.0)
            if self._edit is edit:
                self._incr.release()
            self.emit("bubble_edit_done", {"text": content, "timed_out": timed_out})

        edit = self._edit = BubbleEdit(text, send, done)

    def update_bubble_edit(self, text: str) -> None:
        if self._edit is not None:
            self._edit.update(text)

    def end_bubble_edit(self, text: str | None) -> None:
        if self._edit is not None:
            self._edit.finish(text)

    def _typing(self, active: bool) -> None:
        """点亮/熄灭 chatbox 的「正在输入」提示。

        提前点亮（ASR 一出字就发）能让玩家先看到一个提示气泡，而不是盯着空白等
        翻译回来。两个开关：osc_enabled（总闸）+ typing_indicator（独立开关）。
        同一个状态重复发是幂等的，但这里还是记了 _typing_lit，避免每句都发一包。
        """
        s = self.settings()
        if not (s.osc_enabled and bool(getattr(s, "typing_indicator", True))):
            return
        if bool(active) == self._typing_lit:
            return
        try:
            self._sender(s).typing(bool(active))
            self._typing_lit = bool(active)
        except Exception as exc:                # 提示发不出去不能连累主链路  # noqa: BLE001
            log.debug("typing 指示发送失败：%s", exc)

    def _sender(self, s) -> ChatboxSender:
        key = (s.osc_host, int(s.osc_port), bool(s.play_sound))
        if self._osc is None or self._osc_key != key:
            self._osc = ChatboxSender(OscConfig(host=s.osc_host, port=int(s.osc_port),
                                                play_sound=bool(s.play_sound)))
            self._osc_key = key
        return self._osc

    # ---------- 模型 ----------
    def get_translator(self, settings=None, purpose: str = ""):
        """按当前配置返回翻译器；端点没变就复用同一个（一条 keep-alive 池）。"""
        s = settings or self.settings()
        key = (s.engine, s.base_url, s.model, s.api_key, s.user_agent, s.source_lang,
               s.target_lang, float(s.timeout_s), bool(s.bili_mode), s.translate_proxy,
               s.deepl_api_key, s.google_api_key, s.mt_fallback_enabled, s.active_style, purpose)
        with self._load_lock:
            cached = self._translators.get(key)
            if cached is not None:
                if not purpose:
                    self._translator = cached
                    self._translator_key = key
                return cached
            if len(self._translators) >= 8:
                old_key, old = next(iter(self._translators.items()))
                self._translators.pop(old_key, None)
                try:
                    old.close()
                except Exception:  # noqa: BLE001
                    pass
            built = build_translator(s)
            if isinstance(built, FallbackTranslator):
                built.counts_failures = purpose != "partial"
                built.on_notice = lambda message: self.emit("info", {"message": message})
            self._translators[key] = built
            if not purpose:
                self._translator = built
                self._translator_key = key
            return built

    def load(self, warmup: bool = True) -> dict:
        """加载 ASR（约 0.7 s CPU / 2.9 s Vulkan）+ 预热翻译端点（约 0.3 s）。"""
        with self._loader_lock:
            return self._load(warmup)

    def benchmark(self) -> asr_bench.BenchResult:
        """测显卡和 CPU 哪个快。占着加载锁：这期间要加载模型的得等它跑完。"""
        from .models import qwen3_path

        path = qwen3_path()
        if path is None:
            raise EngineError("找不到 Qwen3-ASR 模型，请先在「语音识别」页下载")
        usable, _note = gpulib.effective_backend("vulkan")
        backends = ("vulkan", "cpu") if usable == "vulkan" else ("cpu",)
        with self._loader_lock:
            return asr_bench.run(
                str(path), backends,
                progress=lambda name, done: self.emit("asr_bench_step",
                                                      {"backend": name, "seconds": done}))

    def _load(self, warmup: bool) -> dict:
        with self._load_lock:
            if self.asr is not None:
                return {"ok": True, "cached": True, **self.asr_info}
        s = self.settings()
        path = asr_model_path(s.asr_backend)
        if path is None:
            self.phase = PHASE_ERROR
            self.last_error = "缺少 ASR 模型"
            name = {SENSEVOICE: "SenseVoice", EDGE: "Edge"}.get(s.asr_backend, "Qwen3-ASR")
            raise EngineError(f"找不到 {name} 模型，请先在「语音识别」页下载")

        self.phase = PHASE_LOADING
        self.emit("state", self.state())
        t0 = time.time()
        # 热词表在**加载时**就带上：启动即生效，不用等用户去热词页点一下
        hotwords = parse_hotwords(s.hotwords) if s.hotword_enabled else []
        backend, note = gpulib.effective_backend(s.asr_backend)
        if note:
            log.warning("本次用 cpu 识别（显卡加速库 %s）", note)
        asr = None
        try:
            if backend == SENSEVOICE:
                from .sensevoice import SenseVoiceASR

                asr = SenseVoiceASR(path, threads=int(getattr(s, "sensevoice_threads", 2) or 2))
            elif backend == EDGE:
                from .edge_asr import EdgeASR, WebSocket

                # 每次建连接时现读代理开关：改了下一句就生效，不用重新加载
                asr = EdgeASR(language_of=self._source_lang_of,
                              connect=lambda url, headers: WebSocket(
                                  url, headers, proxy=self.settings().asr_proxy))
            else:
                asr = build_asr(str(path), backend=backend, hotwords=hotwords)
            warm = asr.warmup() if warmup else 0.0
        except Exception as exc:
            if asr is not None:
                asr.close()
            self.phase = PHASE_ERROR
            self.last_error = self.asr_error = (
                f"连不上 Edge 在线识别（微软语音服务）：{exc}" if backend == EDGE
                else f"加载识别模型失败：{exc}")
            log.warning("%s", self.last_error, exc_info=True)
            self.emit("state", self.state())
            raise EngineError(self.last_error) from exc
        warm_translate = -1.0
        try:
            warm_translate = self.get_translator().warmup()
        except Exception as exc:  # noqa: BLE001
            log.info("翻译端点预热失败：%s", exc)
        self.asr_error = ""
        with self._load_lock:
            self.asr = asr
            self.asr_info = {
                "model": str(path),
                "backend": backend,
                "backend_note": note,
                "threads": int(getattr(s, "sensevoice_threads", 0) or 0)
                if backend == SENSEVOICE else 0,
                "load_s": round(asr.load_seconds, 2),
                "warmup_s": round(warm, 2),
                "translator_warmup_s": round(warm_translate, 3),
                "hotwords": len(asr.hotwords),
                "hotword_support": bool(getattr(asr, "supports_vocabulary", False)),
            }
        self.phase = PHASE_READY
        self.stats.record_model_load(backend, asr.load_seconds)
        log.info("识别引擎就绪：%s · %s · 加载 %.2fs", path.name, backend, asr.load_seconds)
        self.emit("state", self.state())
        return {"ok": True, **self.asr_info, "total_s": round(time.time() - t0, 2)}

    def apply_hotwords(self, terms: list[str] | None = None) -> dict:
        """保存设置时把新词表推给已经加载的会话；没加载就等下次加载带上。

        实时字幕每一轮重解码都会读一次词表，所以这里换表是热生效的 ——
        用户改完热词，下一次开口就听的是新写法。
        """
        s = self.settings()
        if terms is None:
            terms = parse_hotwords(s.hotwords) if s.hotword_enabled else []
        asr = self.asr
        if asr is None:
            return {"ok": True, "loaded": False, "count": len(terms)}
        count = asr.set_hotwords(terms)
        self.asr_info["hotwords"] = count
        self.asr_info["hotword_support"] = bool(getattr(asr, "supports_vocabulary", False))
        return {"ok": True, "loaded": True, "count": count,
                "supported": bool(getattr(asr, "supports_vocabulary", False))}

    @_lifecycle
    def unload(self) -> None:
        """释放模型。凡是握着旧会话的东西（采集、字幕、识别队列）先停掉。"""
        if self._stream is not None or self.phase == PHASE_RECORDING:
            self.cancel()
        if self._speaker_stream is not None or self._speaker_rolling is not None:
            self.end_speaker()
        self._caption.end()
        shared, self._asr_queue = self._asr_queue, None
        if shared is not None:
            shared.stop()
        asr, self.asr = self.asr, None
        if asr is not None:
            try:
                asr.close()
            except Exception:  # noqa: BLE001
                pass
        self.phase = PHASE_IDLE

    @_lifecycle
    def unload_if_idle(self) -> bool:
        """闲着才卸模型。在生命周期锁里再查一遍：刚好按下热键的话不能把录音掐掉。"""
        if (self.asr is None or self.phase not in (PHASE_IDLE, PHASE_READY)
                or self._speaker_stream is not None or self._speaker_rolling is not None):
            return False
        self.unload()
        return True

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

    # ---------- 第二路：扬声器通道 ----------
    def speaker_active(self) -> bool:
        return self._speaker_stream is not None

    @_lifecycle
    def begin_speaker(self) -> dict:
        """开始采集扬声器通道。与麦克风完全独立：可以同时开，也可以只开这一路。"""
        s = self.settings()
        if self._speaker_stream is not None:
            return {"ok": True, "already": True}
        if self.asr is None:
            self.load()
        self.ensure_local_model()
        from .vad import StreamSegmenter, VadConfig

        self._speaker_seg = None
        self._speaker_rolling = None
        # 边听边翻要有半句可翻：实时字幕关着也得走滚动识别
        self._speaker_show = bool(getattr(s, "live_caption", True) or s.speaker_partial_translate)
        if self._speaker_show or streaming_only(self.asr):
            # 与麦克风同一条路：滚动窗口重解码，稳定部分给窗口、定稿那句投翻译。
            # 解码走 `try_transcribe()`（抢不到会话锁就跳过），所以永远让位给
            # 识别队列里的正式识别 —— 那就是「优先级队列」在解码侧的体现。
            vad = None
            if bool(getattr(s, "speaker_use_vad", True)):
                try:
                    vad = self._ensure_speaker_vad()
                    vad.reset()
                except Exception as exc:  # noqa: BLE001
                    log.info("扬声器句界 VAD 加载失败，改用能量判定：%s", exc)
                    vad = None
            rolling = new_stream(
                self.asr, rolling_config(s, str(self.asr_info.get("backend") or "")), vad=vad,
                channel="speaker")
            rolling.on_partial = self._on_speaker_partial
            rolling.on_final = lambda text, r=rolling: self._on_speaker_final(
                text, r.final_audio, r.last_infer_ms)
            if hasattr(rolling, "on_error"):
                rolling.on_error = lambda message: self.emit(
                    "error", {"message": message, "channel": "speaker"})
            rolling.start()
            self._speaker_rolling = rolling
            log.info("扬声器通道实时字幕：step %d ms、单句窗口 %.1f s、定稿静音 %.0f ms、句界 %s",
                     rolling.cfg.step_ms, rolling.cfg.max_window_s,
                     rolling.cfg.min_silence_ms, "VAD" if vad is not None else "能量")
        else:
            self._speaker_seg = StreamSegmenter(self._ensure_speaker_vad(), VadConfig(
                min_silence_ms=int(getattr(s, "speaker_vad_silence_ms", 450) or 450),
                max_speech_s=float(s.max_speech_s)))
        self._ensure_asr_queue()
        from . import audio_process
        from .audio_loop import LoopbackStream

        exe = str(getattr(s, "speaker_process", "") or "").strip()
        if exe and not audio_process.supported():
            exe = ""                                # 设置是从别的机器带来的：照旧听整个系统
        self._speaker_only = exe
        try:
            if exe:
                stream = audio_process.ProcessStream(exe, self._on_speaker_audio, 1024)
            else:
                stream = LoopbackStream(s.speaker_device, self._on_speaker_audio, 1024,
                                        preferred_name=s.speaker_device_name)
            stream.start()
        except Exception as exc:  # noqa: BLE001
            self._speaker_seg = None
            self._speaker_phase = "error"
            message = f"打开扬声器通道失败：{exc}"
            self.last_error = message
            self.emit("error", {"message": message, "channel": "speaker"})
            return {"ok": False, "error": str(exc)}
        self._speaker_stream = stream
        name = exe or stream.device.name
        backend = "process" if exe else stream.backend
        self._speaker_device = name
        self._speaker_phase = "recording"
        if not exe:                                 # 按程序采集和默认设备无关，不用盯
            self._start_device_watch()
        self.emit("state", self.state())
        log.info("扬声器通道采集开始：%s（%s）", name, backend)
        return {"ok": True, "device": self._speaker_device, "backend": backend}

    @_lifecycle
    def end_speaker(self) -> dict:
        stream, self._speaker_stream = self._speaker_stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:  # noqa: BLE001
                log.info("关闭扬声器通道采集失败：%s", exc)
        rolling, self._speaker_rolling = self._speaker_rolling, None
        if rolling is not None:
            try:
                rolling.stop()          # 内部会把最后半句 flush 成 final
                log.info("扬声器实时字幕结束：%d 轮重识别，跳过 %d 轮，停顿省掉 %d 轮，"
                         "窗口强切 %d 次（停顿处 %d），识别累计 %.1f s",
                         rolling.passes, rolling.skipped, rolling.idle_skips,
                         rolling.forced_final, rolling.valley_cuts, rolling.infer_total)
            except Exception as exc:  # noqa: BLE001
                log.info("收尾扬声器实时字幕失败：%s", exc)
            self.emit("speaker_caption", {"stable": "", "tentative": "", "final": True})
        seg, self._speaker_seg = self._speaker_seg, None
        if seg is not None:
            try:
                for segment in seg.flush():
                    if segment.duration >= 0.25:
                        self._ensure_asr_queue().submit("speaker", segment.audio)
            except Exception as exc:  # noqa: BLE001
                log.info("收尾扬声器通道尾段失败：%s", exc)
        self._stop_device_watch()
        self.journal.backfill()
        self._speaker_phase = "idle"
        self.emit("state", self.state())
        return {"ok": True, "device": self._speaker_device}

    @_lifecycle
    def toggle_speaker(self) -> dict:
        if self._speaker_stream is not None:
            return self.end_speaker()
        return self.begin_speaker()

    def _on_speaker_audio(self, chunk: np.ndarray) -> None:
        """扬声器通道回调：实时字幕只入队；没有实时字幕时才切句投递。

        跑在回环采集线程里，所以这里只做「入队」这一件事，绝不解码。
        """
        # 只听某个程序时本来就录不到自己放的声音，不用挖掉
        if (not self._speaker_only and chunk is not None
                and (self.player.suppressing or self.tts.suppressing_speaker)):
            chunk = np.zeros_like(chunk)       # 回放、朗读时别把自己放的声音又认一遍
        rolling = self._speaker_rolling
        if rolling is not None:
            try:
                rolling.feed(chunk)
            except Exception as exc:  # noqa: BLE001
                log.info("扬声器实时字幕投递失败：%s", exc)
            return
        segmenter = self._speaker_seg
        if segmenter is None or chunk is None or not len(chunk):
            return
        try:
            segments = segmenter.feed(chunk)
        except Exception as exc:  # noqa: BLE001
            log.info("扬声器通道切句失败：%s", exc)
            return
        for segment in segments:
            if segment.duration < 0.25:
                continue
            try:
                self._ensure_asr_queue().submit("speaker", segment.audio)
            except Exception as exc:  # noqa: BLE001
                log.info("投递扬声器通道段失败：%s", exc)

    def _on_speaker_partial(self, stable: str, tentative: str) -> None:
        """滚动解码的中间结果：窗口只画「已经确定」的那部分。"""
        if not getattr(self, "_speaker_show", True):
            return                                  # 字幕关着（Edge 照样流式识别，只是不画）
        stable = self._recognized(stable, "speaker")
        tentative = self._recognized(tentative, "speaker")
        self.emit("speaker_caption", {"stable": stable, "tentative": tentative,
                                      "final": False})
        self.offer_partial("speaker", stable, tentative)

    def _on_speaker_final(self, text: str, audio: np.ndarray | None = None,
                          infer_ms: float = 0.0) -> None:
        """一句定稿：先让窗口收掉实时行，再把这一句投进翻译通道。

        投递走 `feed_sentence(channel="speaker")` —— 和麦克风那条完全同一条路
        （逐句同传队列 → 翻译 → 该通道出口），区别只有通道名与语言对。
        """
        self.finish_partial("speaker")
        text = self._recognized((text or "").strip(), "speaker")
        extra = self._record("speaker", text, audio) if text else {}
        self.emit("speaker_caption", {"stable": text, "tentative": "", "final": True,
                                      "line": extra.get("meta", {}).get("line", 0)})
        if not text:
            return
        stt_ms = float(infer_ms or 0.0)
        self.emit("asr", {"text": text, "channel": "speaker", "audio_s": 0.0,
                          "infer_ms": round(stt_ms)})
        self.feed_sentence(text, stt_ms or None, channel="speaker", **extra)

    def _start_device_watch(self) -> None:
        if self._speaker_watch is not None:
            return
        from .audio_loop import DefaultDeviceWatcher

        self._speaker_watch = DefaultDeviceWatcher(self._on_default_device_changed)
        self._speaker_watch.start()

    def _on_default_device_changed(self, old: str, new: str) -> None:
        """默认播放设备换了：旧的回环流此刻已经录不到声音，重建一条。"""
        log.info("默认播放设备变化，重建扬声器通道：%s → %s", old, new)

        def restart() -> None:
            with self._life_lock:
                if self._speaker_stream is None:
                    return
                try:
                    self.end_speaker()
                    result = self.begin_speaker()
                except Exception as exc:  # noqa: BLE001
                    log.warning("重建扬声器通道失败：%s", exc)
                    result = {"ok": False}
            self.emit("speaker_device", {"ok": bool(result.get("ok")),
                                         "device": result.get("device", "")})

        threading.Thread(target=restart, name="speaker-restart", daemon=True).start()

    def _stop_device_watch(self) -> None:
        watcher, self._speaker_watch = self._speaker_watch, None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass

    # ---------- 本地翻译模型 ----------
    def local_status(self) -> dict:
        try:
            from .local_models import model_status, runtime_status

            settings = self.settings()
            info = model_status(settings.mt_local_quant)
            runtime = runtime_status()
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}
        engine = self._local_engine
        return {
            "model": info,
            "runtime": runtime,
            "service": (engine.status() if engine is not None else {"running": False}),
            "quant": settings.mt_local_quant,
            "port": settings.mt_local_port,
        }

    def ensure_local_model(self) -> None:
        """选的是本地翻译模型、服务又没起：后台拉起来。说话照常录，译文等它就绪。"""
        if self.settings().engine != ENGINE_LOCAL:
            return
        running = self._local_engine
        if running is not None and running.running:
            return
        with self._load_lock:
            if self._local_thread is not None and self._local_thread.is_alive():
                return
            self._local_ready.clear()
            self._local_thread = threading.Thread(target=self._auto_load_local,
                                                  name="local-mt-load", daemon=True)
            self._local_thread.start()

    def _auto_load_local(self) -> None:
        from .local_engine import LocalEngine

        try:
            port = int(self.settings().mt_local_port)
            if LocalEngine("", "", port=port)._probe():     # 外面已经开着一个
                return
            self.emit("local_model", {"state": "loading"})
            began = time.time()
            try:
                result = self.load_local_model()
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if result.get("ok"):
                self.emit("local_model", {"state": "ready",
                                          "seconds": round(time.time() - began, 1)})
            else:
                log.warning("自动加载本地翻译模型失败：%s", result.get("error"))
                self.emit("local_model", {"state": "failed",
                                          "error": str(result.get("error") or "")})
        finally:
            self._local_ready.set()

    def _ready_translator(self, settings=None):
        """逐句同传要翻译器时：本地模型正在加载就先等它。"""
        if (settings or self.settings()).engine == ENGINE_LOCAL:
            self._local_ready.wait(LOCAL_WAIT_S)
        return self.get_translator(settings)

    def load_local_model(self) -> dict:
        """启动本地推理服务。模型或运行时没下载就明确说缺什么，不自动下 1.3 GB。"""
        with self._local_load_lock:
            return self._load_local_model()

    def _load_local_model(self) -> dict:
        settings = self.settings()
        try:
            from .local_models import model_path, model_status, runtime_exe
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        info = model_status(settings.mt_local_quant)
        if not info["installed"]:
            return {"ok": False, "error": "本地翻译模型还没下载（翻译服务页 → 下载模型）"}
        exe = runtime_exe()
        if exe is None:
            return {"ok": False, "error": "推理运行时还没下载（翻译服务页 → 下载模型）"}
        if self._local_engine is not None and self._local_engine.running:
            return {"ok": True, "already": True, **self._local_engine.status()}
        from .local_engine import LocalEngine

        engine = LocalEngine(exe, model_path(settings.mt_local_quant),
                             port=int(settings.mt_local_port),
                             ctx=int(settings.mt_local_ctx),
                             ngl=int(settings.mt_local_ngl))
        generation = self._local_generation
        self._local_pending = engine
        try:
            result = engine.start()
            if not result.get("ok"):
                return result
            warm = engine.warmup()
        finally:
            self._local_pending = None
        if generation != self._local_generation:
            engine.stop()
            return {"ok": False, "error": "已取消"}
        self._local_engine = engine
        return {**result, "base_url": engine.base_url(), "warmup_s": warm}

    def unload_local_model(self) -> dict:
        self._local_generation += 1
        pending = self._local_pending
        if pending is not None:
            pending.stop()
        engine, self._local_engine = self._local_engine, None
        if engine is None:
            return {"ok": True, "was_running": False}
        return engine.stop()

    # ---------- 第三路：屏幕文字 ----------
    def ocr_status(self) -> dict:
        try:
            from .ocr_models import status as ocr_status
            models = ocr_status()
        except Exception as exc:  # noqa: BLE001
            models = {"installed": False, "missing": [str(exc)]}
        watcher = self._ocr_watcher
        return {
            "phase": self._ocr_phase,
            "models": models,
            "loaded": self._ocr_engine is not None,   # 两个 ONNX 会话建好了没有
            "last_ms": round(float(getattr(self, "_ocr_ms", 0.0))),
            "running": bool(watcher is not None and watcher.is_alive()),
            "snapshot": (watcher.snapshot() if watcher is not None else {}),
        }

    def unload_ocr_models(self) -> None:
        """放掉图像识别会话（删模型文件前）。"""
        if self._ocr_watcher is not None:
            self.stop_ocr()
        self._ocr_engine = None
        self._ocr_phase = "idle"

    def load_ocr_models(self) -> dict:
        """把检测 + 识别两个 ONNX 会话建起来（首次一两秒）。已经建过就直接返回。"""
        if self._ocr_engine is not None:
            return {"ok": True, "already": True}
        from .ocr_models import det_path, extract_charset, rec_path
        from .ocr_models import status as ocr_status

        models = ocr_status()
        if not models.get("installed"):
            missing = "、".join(models.get("missing") or [])
            self._ocr_phase = "error"
            return {"ok": False, "error": self._missing_ocr(missing)}
        charset = extract_charset()
        if not charset:
            self._ocr_phase = "error"
            return {"ok": False, "error": "字符表为空：识别模型的 inference.yml 不完整"}
        try:
            from .ocr import OcrEngine

            self._ocr_engine = OcrEngine(det_path(), rec_path(), charset)
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"加载图像识别模型失败：{exc}"
            log.warning("%s", self.last_error)
            return {"ok": False, "error": self.last_error}
        self._ocr_phase = "loaded"
        log.info("图像识别模型已加载：%d 个字符", len(charset))
        return {"ok": True, "charset": len(charset)}

    @staticmethod
    def _missing_ocr(missing: str) -> str:
        return tr("缺少图像识别模型（{missing}），请先在「屏幕翻译」页下载",
                  missing=missing)

    def ocr_once(self, region=None, frame=None) -> dict:
        """识别一次，用完即止 —— 不做轮询，也不记住区域。

        `frame` 是框选时定格下来的像素；给了就认它，不给才按 `region` 现抓。

        返回 {"ok": True, "text", "ms", "lines", "blocks"} 或 {"ok": False, "error"}；
        `blocks` 是拼好的每一段和它在 `frame` 里的外框 {text, x, y, w, h}。
        """
        loaded = self.load_ocr_models()
        if not loaded.get("ok"):
            return {"ok": False, "error": loaded.get("error") or "图像识别模型不可用"}
        try:
            if frame is None:
                from .screen import grab

                frame = grab(tuple(region) if region else None)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"抓屏失败：{exc}"}
        if frame is None:
            return {"ok": False, "error": "抓屏失败：没有拿到画面"}
        began = time.time()
        try:
            result = self._ocr_engine.recognize(frame)
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"识别失败：{exc}"
            log.warning("%s", self.last_error)
            return {"ok": False, "error": self.last_error}
        self._ocr_ms = (time.time() - began) * 1000.0
        self._ocr_phase = "idle"
        text = (result.text or "").strip()
        blocks = [{"text": t, "x": b.left, "y": b.top, "w": b.width, "h": b.height}
                  for b, t in getattr(result, "blocks", None) or [] if t.strip()]
        return {"ok": True, "text": text, "ms": round(self._ocr_ms),
                "lines": len(text.splitlines()), "blocks": blocks}

    def start_ocr(self) -> dict:
        """开始识别屏幕文字。模型没装就明确说缺什么，不去偷偷下载 30 MB。"""
        settings = self.settings()
        if self._ocr_watcher is not None:
            return {"ok": True, "already": True}
        from .ocr_models import det_path, extract_charset, rec_path
        from .ocr_models import status as ocr_status

        models = ocr_status()
        if not models.get("installed"):
            missing = "、".join(models.get("missing") or [])
            return {"ok": False, "error": self._missing_ocr(missing)}
        charset = extract_charset()
        if not charset:
            return {"ok": False, "error": "字符表为空：识别模型的 inference.yml 不完整"}
        try:
            from .ocr import OcrEngine, OcrWatcher

            if self._ocr_engine is None:
                self._ocr_engine = OcrEngine(det_path(), rec_path(), charset)
            watcher = OcrWatcher(
                self._ocr_engine, self._on_ocr_text,
                region=settings.ocr_box,
                interval_ms=int(getattr(settings, "ocr_interval_ms", 250) or 250),
                change_ratio=float(getattr(settings, "ocr_change_ratio", 0.012) or 0.012),
                stable_frames=int(getattr(settings, "ocr_stable_frames", 2) or 2))
            watcher.start()
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"启动图像识别失败：{exc}"
            return {"ok": False, "error": self.last_error}
        self._ocr_watcher = watcher
        self._ocr_phase = "running"
        self.emit("state", self.state())
        log.info("图像识别开始：区域 %s，%d 个字符", settings.ocr_box, len(charset))
        return {"ok": True, "charset": len(charset), "region": settings.ocr_box}

    def stop_ocr(self) -> dict:
        watcher, self._ocr_watcher = self._ocr_watcher, None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass
        self._ocr_phase = "idle"
        self.emit("state", self.state())
        return {"ok": True}

    def _on_translate_failed(self, src: str, meta: dict, channel: str) -> None:
        """翻译没出结果：麦克风提示一声，窗口类通道（扬声器通道 / 屏幕文字）退回原文。

        端点挂了、本地服务没起来、超时……这些都发生在翻译层，出口一侧只会看到
        「这条没了」。窗口本来就只给自己看，先看到原文，比看到一片空白有用。
        """
        if channel not in ("speaker", "ocr"):
            now = time.monotonic()
            if now - self._mic_fail_at >= MIC_FAIL_NOTICE_S:
                self._mic_fail_at = now
                self.emit("error", {"message": tr("翻译失败，改发原文，请检查翻译服务")})
            return
        text = (src or "").strip()
        if not text:
            return
        payload = dict(meta or {})
        payload.update({"channel": channel, "untranslated": True, "src": text})
        self.record_channel_display(channel, text)
        try:
            self.router.deliver(channel, text, payload)
        except Exception as exc:                # noqa: BLE001
            log.info("退回原文失败（%s）：%s", channel, exc)
        # 控制页那本账也要有这一条：译文列写 —，翻译列写 —，用户能看出「这条没翻出来」
        self.emit("untranslated", {
            "dst": "", "src": text, "channel": channel, "ts": time.time(),
            "stt_ms": (meta or {}).get("stt_ms"), "translate_ms": None,
            "chatbox": [], "untranslated": True, "line": (meta or {}).get("line"),
        })

    def _on_untranslated(self, src: str, meta: dict) -> None:
        """麦克风那句没翻出来、原文已经交给出口：给控制页记一条。"""
        self.emit("untranslated", {
            "window": self._window_roman(src, src),
            "dst": "", "src": src, "channel": "mic", "ts": time.time(),
            "stt_ms": meta.get("stt_ms"), "translate_ms": None,
            "chatbox": list(meta.get("chatbox") or []), "untranslated": True,
        })

    def _on_ocr_text(self, text: str, meta: dict | None = None) -> None:
        """识别出一段屏幕文字：要翻译就进翻译队列，不翻译就直接送出口。"""
        payload = self._recognized((text or "").strip(), "ocr")
        if not payload:
            return
        self.emit("asr", {"text": payload, "channel": "ocr",
                          "audio_s": 0.0, "infer_ms": int((meta or {}).get("ms", 0))})
        settings = self.settings()
        if not bool(getattr(settings, "ocr_translate", True)):
            self.record_channel_display("ocr", payload)
            self.router.deliver("ocr", payload, {"channel": "ocr"})
            return
        # 整屏文字通常有好几行：按行拆开逐行翻，别指望一句里塞下整屏菜单
        for line in (payload.splitlines() or [payload]):
            self.feed_sentence(line, None, channel="ocr")

    def _source_lang_of(self, channel: str = "mic") -> str:
        """这一路说的是什么语言（Edge 在线识别要明说，不会自动判）。"""
        key = "speaker_source_lang" if channel == "speaker" else "source_lang"
        return str(getattr(self.settings(), key, "") or "zh")

    def _recognized(self, text: str, channel: str = "mic") -> str:
        """识别出来的原文按这一路的源语言整理（繁体在这里转）。"""
        key = {"speaker": "speaker_source_lang", "ocr": "ocr_source_lang"}.get(
            channel, "source_lang")
        return zhconv.for_recognized(text, str(getattr(self.settings(), key, "") or ""))

    def _ensure_vad(self):
        if self._vad_model is None:
            from .vad import SileroVadModel, default_model_path

            self._vad_model = SileroVadModel(default_model_path())
        return self._vad_model

    def _ensure_speaker_vad(self):
        """扬声器通道自己的一份 VAD：模型带循环状态，两条通道混喂会互相打断。"""
        if self._speaker_vad is None:
            from .vad import SileroVadModel, default_model_path

            self._speaker_vad = SileroVadModel(default_model_path())
        return self._speaker_vad

    def _ensure_channel_queue(self) -> None:
        """非麦克风通道用到翻译时，按需把逐句同传的队列拉起来。

        只启动一次：已经在跑（麦克风正在录）就直接返回，不重置它——重置会清掉
        这次会话里已经发出去的句子，控制页那本账会少几条。
        """
        self.ensure_local_model()
        try:
            if not self._incr.active:
                self._incr.begin()
        except Exception as exc:                # noqa: BLE001
            log.info("启动通道翻译队列失败：%s", exc)

    def _ensure_asr_queue(self) -> AsrQueue:
        """共享识别队列（两条通道都往这里投）。"""
        if self._asr_queue is None or not self._asr_queue.running:
            self._asr_queue = AsrQueue(self.asr, self._on_asr_result, max_pending=4)
            self._asr_queue.start()
        return self._asr_queue

    def _on_asr_result(self, channel: str, job, result) -> None:
        """识别队列的回调：一段音频的识别结果 → 一句原文 → 翻译队列。"""
        text = self._recognized((result.text or "").strip(), channel)
        if not text:
            return
        infer_ms = round(float(getattr(result, "infer_seconds", 0.0)) * 1000)
        self.emit("asr", {"text": text, "channel": channel,
                          "audio_s": round(float(getattr(result, "audio_seconds", 0.0)), 2),
                          "infer_ms": infer_ms})
        sentences = split_for_translation(text)
        per_sentence = infer_ms / max(1, len(sentences))
        extra = self._record(channel, text, getattr(job, "pcm", None))
        for sentence in sentences:
            if channel == "speaker":
                self.emit("speaker_source",
                          {"text": sentence, "line": extra.get("meta", {}).get("line", 0)})
            self.feed_sentence(sentence, per_sentence, channel=channel, **extra)

    def _drain_asr_queue(self, timeout: float = 10.0) -> None:
        """等共享队列把手上和排队的都做完（收尾用）。"""
        shared = self._asr_queue
        if shared is None:
            return
        deadline = time.time() + max(0.5, timeout)
        while time.time() < deadline:
            snap = shared.snapshot()
            if snap["pending"] == 0 and not snap["busy"]:
                return
            time.sleep(0.05)

    def _feed_from_audio(self, pcm: np.ndarray) -> None:
        """一段音频 → 一句原文 → 翻译队列。"""
        asr = self.asr
        if asr is None:
            return
        trimmed = pcm
        try:
            from .vad import trim_silence

            trimmed = trim_silence(self._ensure_vad(), pcm)
        except Exception:  # noqa: BLE001
            trimmed = pcm
        if len(trimmed) < 1600:      # < 0.1 s，不值得识别
            return
        result = asr.transcribe(trimmed)
        text = self._recognized((result.text or "").strip())
        if not text:
            return
        self.emit("asr", {"text": text, "audio_s": round(result.audio_seconds, 2),
                          "infer_ms": round(result.infer_seconds * 1000)})
        sentences = split_for_translation(text)
        per_sentence = (result.infer_seconds * 1000 / max(1, len(sentences)))
        extra = self._record("mic", text, trimmed)
        for sentence in sentences:
            self.feed_sentence(sentence, per_sentence, **extra)

    def _record(self, channel: str, text: str, audio: np.ndarray | None) -> dict:
        """把一句记进会话历史。返回要随 `feed_sentence` 带上的参数（没记就是空的）。"""
        if channel not in ("mic", "speaker"):
            return {}
        line = self.journal.line(channel, text, audio)
        return {} if line is None else {"meta": {"line": line}}

    def _redecode(self, pcm: np.ndarray) -> str:
        """给切出来的一小段补文字。抢不到会话就等，绝不挡住实时出字。"""
        for _ in range(REDECODE_TRIES):
            asr = self.asr
            if asr is None:
                return ""
            probe = getattr(asr, "try_transcribe", None)
            try:
                result = probe(pcm) if callable(probe) else asr.transcribe(pcm)
            except Exception as exc:  # noqa: BLE001
                log.info("重识别切出段失败：%s", exc)
                return ""
            if result is not None:
                return self._recognized((result.text or "").strip(), "speaker")
            time.sleep(REDECODE_WAIT_S)
        return ""

    def feed_sentence(self, sentence: str, stt_ms: float | None = None,
                      channel: str = "mic", meta: dict | None = None) -> None:
        """一句原文进翻译队列（字幕定稿与整段兜底都走这里）。

        stt_ms 会跟着这句一路走到发布回调，界面上作为「STT」列显示。
        meta 是额外要跟着这句走到出口的字段（例如图像识别的本次令牌 token）。
        """
        sentence = (sentence or "").strip()
        if not sentence:
            return
        # 所有「ASR 出字」的路径都汇到这里（字幕定稿、VAD 段识别、整段兜底），
        # 所以点亮 typing 只需要一处。扬声器通道不进气泡，也就不该点亮它。
        if channel == "mic":
            self._typing(True)
        else:
            # 麦克风以外两路不经过 begin()：以前翻译队列只在录音开始时才建，
            # 于是「没在说话时按图像识别」这一句直接掉进 incr.feed 的
            # `if not self.active: return`，既不翻译也不进统计。
            self._ensure_channel_queue()
        extra = dict(meta or {})
        if stt_ms:
            extra["stt_ms"] = round(stt_ms)
        item_meta = extra or None
        try:
            try:
                self._incr.feed(sentence, item_meta, channel=channel)
            except TypeError:
                # 外部注入的简化实现（测试、CLI）可能只接受两个参数
                self._incr.feed(sentence, item_meta)
        except Exception as exc:  # noqa: BLE001
            log.info("投递翻译失败：%s", exc)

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
        """拔掉麦克风时回调只是悄悄停下，不盯着就会一直显示「录音中」。"""
        while True:
            time.sleep(min(0.5, MIC_STALL_S / 3))
            if self._stream is not stream or self.phase != PHASE_RECORDING:
                return
            if time.time() - self._last_audio_at <= MIC_STALL_S:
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

    @_lifecycle
    def begin(self) -> dict:
        s = self.settings()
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
        if s.live_caption or s.partial_translate or streaming_only(self.asr):
            self._caption.begin(deliver=True, show=bool(s.live_caption))
        self._incr.begin()
        try:
            self._stream = MicStream(self._mic_device(s), self._on_audio, blocksize_16k=1024)
            self._stream.start()
        except Exception as exc:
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
        return self.begin()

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
        """整段兜底识别：字幕一句都没定稿时（说得很短 / 字幕关着）。"""
        if not self._parts:
            return []
        pcm = np.concatenate(self._parts)
        self._parts = []
        if pcm.size < 1600:
            return []
        try:
            from .vad import trim_silence

            pcm = trim_silence(self._ensure_vad(), pcm)
        except Exception:  # noqa: BLE001
            pass
        result = self.asr.transcribe(pcm)
        text = self._recognized((result.text or "").strip())
        if not text:
            return []
        self.emit("asr", {"text": text, "audio_s": round(result.audio_seconds, 2),
                          "infer_ms": round(result.infer_seconds * 1000)})
        sentences = split_for_translation(text)
        self._pending_stt_ms = result.infer_seconds * 1000 / max(1, len(sentences))
        self._pending_record = self._record("mic", text, pcm)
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
        self._caption.end()
        self._parts = []
        self._trim = None
        self._voiced_upto = 0
        self.phase = PHASE_READY if self.asr is not None else PHASE_IDLE
        self.emit("state", self.state())
        return {"ok": True}

    # ---------- 状态 ----------
    def state(self) -> dict:
        s = self.settings()
        return {
            "phase": self.phase,
            "mode": s.mode,
            "recording_s": self._recording_seconds(),
            "level": round(self.level, 3),
            "spectrum": self.spectrum,
            "trimmed_s": round(self._trimmed_s, 2),
            "speech_seen": bool(self._trim.speech_seen) if self._trim is not None else None,
            "rms": round(self.rms, 5),
            "caption": {"stable": self._caption.stable, "tentative": self._caption.tentative},
            "ocr": {"phase": self._ocr_phase,
                    "running": bool(self._ocr_watcher is not None)},
            "speaker": {
                "phase": self._speaker_phase,
                "device": self._speaker_device,
                "live": self._speaker_rolling is not None,
                "enabled": bool(getattr(s, "speaker_enabled", False)),
                "hotkey": getattr(s, "speaker_hotkey", ""),
                "queue": (self._asr_queue.snapshot() if self._asr_queue is not None else {}),
            },
            "asr": self.asr_info,
            "translator": {
                "base_url": s.base_url,
                "model": s.model,
                "target_lang": s.target_lang,
                "reconnects": int(getattr(self._translator, "reconnects", 0) or 0),
                "last_latency_ms": round(
                    float(getattr(self._translator, "last_latency", 0.0)) * 1000),
            },
            "incr": self._incr.snapshot(),
            "recent": list(self.recent[-12:]),
            "error": self.last_error,
        }

    def _recording_seconds(self) -> float:
        """本次录音已经多少秒。没在录时给上一次的时长。

        没有 _t0（比如测试直接改 phase）就返回 0：以前这里会算出 1.7e9 秒，
        界面上显示成一串天文数字。
        """
        if self.phase != PHASE_RECORDING:
            return round(self.duration, 1)
        if not self._t0:
            return 0.0
        return round(max(0.0, time.time() - self._t0), 1)

    # ---------- 打字说话 ----------
    def say_text(self, text: str) -> dict:
        """打的字和说出来的一句走同一条路（翻译、气泡、朗读、历史），只是不用识别。"""
        text = (text or "").strip()
        sentences = split_for_translation(text)
        if not sentences:
            return {"ok": False, "sentences": 0}
        self._ensure_channel_queue()
        extra = self._record("mic", text, None)
        meta = dict(extra.get("meta") or {}, typed=True)
        for sentence in sentences:
            self.feed_sentence(sentence, meta=meta)
        return {"ok": True, "sentences": len(sentences)}

    def set_typing(self, active: bool) -> None:
        """打字框里有没有字：让对方看到「正在输入」。"""
        self._typing(active)

    # ---------- 离线用法（CLI / 自检 / 文件翻译） ----------
    def translate_text(self, text: str, target: str | None = None) -> list[dict]:
        """纯文本翻译（数组路）：不开麦、不走队列，用于测试与批处理。"""
        sentences = split_for_translation(text)
        if not sentences:
            return []
        translator = self.get_translator(self._variant(target))
        pairs = translator.translate_batch(sentences)
        return [{"src": src, "dst": dst} for src, dst in pairs]

    def translate_wav(self, path: str, target: str | None = None) -> dict:
        """把一个 16 kHz 单声道 WAV（其它格式先转）走完整链路并返回译文。"""
        import wave

        with wave.open(str(path), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.readframes(wav.getnframes())
        if width != 2:
            raise EngineError("只支持 16-bit PCM 的 WAV；其它格式请先转成 16-bit 单声道")
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if channels > 1:
            pcm = pcm.reshape(-1, channels).mean(axis=1)
        if rate != 16000:
            pcm = resample(pcm, rate, 16000)

        if self.asr is None:
            self.load()
        try:
            from .vad import trim_silence

            trimmed = trim_silence(self._ensure_vad(), pcm)
            if len(trimmed) >= 1600:
                pcm = trimmed
        except Exception:  # noqa: BLE001
            pass
        result = self.asr.transcribe(pcm)
        text = self._recognized((result.text or "").strip())
        pairs = self.translate_text(text, target) if text else []
        return {
            "text": text,
            "pairs": pairs,
            "audio_s": round(result.audio_seconds, 2),
            "infer_s": round(result.infer_seconds, 2),
            "rtf": round(result.rtf, 3),
        }

    def _variant(self, target: str | None):
        s = self.settings()
        if not target or target == s.target_lang:
            return s
        changed = copy.copy(s)
        changed.target_lang = target
        return changed

    def preview_messages(self, pairs: list[tuple[str, str]]) -> list[str]:
        """格式化预览：GUI 与 CLI 都要，放在这里免得两边各写一遍。"""
        s = self.settings()
        flipped = bool(getattr(s, "source_first", False))
        return [m.text for m in build_messages(pairs, limit=int(s.chunk_limit),
                                               show_source=bool(s.show_source),
                                               separator=s.separator,
                                               romanize=romanize.for_channel(s, "mic"),
                                               source_romanize=romanize.for_spoken(s),
                                               source_first=flipped)]

    @_lifecycle
    def close(self) -> None:
        """退出：先停掉所有采集与子进程，最后才释放识别模型。"""
        try:
            self.stats.save()
        except Exception:  # noqa: BLE001
            pass
        self.player.stop()
        self.tts.close()
        self._partial.stop()
        self.cancel()
        if self._speaker_stream is not None or self._speaker_rolling is not None:
            self.end_speaker()
        if self._ocr_watcher is not None:
            self.stop_ocr()
        try:
            self.unload_local_model()          # llama-server 子进程不能留在后台占显存
        except Exception as exc:  # noqa: BLE001
            log.info("停本地翻译服务失败：%s", exc)
        self._incr.end(wait_s=0.5)
        self.journal.close()
        self.unload()
        for translator in list(self._translators.values()):
            try:
                translator.close()
            except Exception:  # noqa: BLE001
                pass
        self._translators.clear()
        self._translator = None
