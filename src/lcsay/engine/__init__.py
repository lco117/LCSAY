"""编排：采集 → 识别 → 翻译 → 输出。

一次「说话」的生命周期（`mode=ptt`，默认）：
    begin()  开麦、启动逐句同传、启动实时字幕（滚动窗口重解码）
    边说     字幕每定稿一句 → 立刻 feed 给翻译队列（边说话边翻，不等说完）
    end()    关麦；若字幕一句都没定稿（说得很短/字幕关着）就整段识别兜底
             然后等翻译队列按 chatbox 节流发完

`mode=vad` 时语义一样，只是「一句话的边界」由 Silero VAD 自动切：
热键按一下开始常听，再按一下停。

所有跨线程的东西都在这里收口：UI 只读 `state()`，事件通过 `on_event` 推出去。

按职责分在本包的几个模块里，`Engine` 把它们拼起来。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from .. import bubble_layout, chunking
from ..app_relay import AppRelay
from ..asr_queue import AsrQueue
from ..audio import (
    SPECTRUM_BANDS,
    MicGate,
    MicStream,
)
from ..bubble_edit import BubbleEdit
from ..chime import Chime
from ..dictation import Dictation
from ..follow_lang import LangFollower
from ..i18n import tr
from ..incr import IncrementalTranslator
from ..journal import Journal
from ..live_speaker import LiveSpeaker
from ..outputs import (
    ChatboxSender,
    HistoryLog,
)
from ..overlap import OverlapWatch
from ..partial import PartialTranslator
from ..playback import Player
from ..plugin_services import PluginServices
from ..plugins import PluginHost
from ..quiet import NewText
from ..router import ChannelRouter
from ..spatial import NEAR, NEAR_DB, SpatialInfo, SpatialTracker, SteadyPan
from ..stats import Stats
from ..stream_asr import RollingStreamASR
from ..tts import TtsService
from ..turn_end import TurnEndModel
from ..vad import SharedVad
from ..vision_name import GameView, NameWatch
from ..voice_split import StereoTap
from ._common import (
    AUTO_DUTY,
    AUTO_STEP_MS,
    EDIT_JOIN_S,
    LIVE_KEEP_S,
    LOCAL_WAIT_S,
    MIC_FAIL_NOTICE_S,
    MIC_STALL_S,
    PARTIAL_TIMEOUT_S,
    PASTE_WAIT_S,
    PHASE_ERROR,
    PHASE_FINALIZING,
    PHASE_IDLE,
    PHASE_LOADING,
    PHASE_READY,
    PHASE_RECORDING,
    REDECODE_TRIES,
    REDECODE_WAIT_S,
    EngineError,
    _urgent,
    log,
    new_stream,
    rolling_config,
    streaming_only,
)
from .caption import CaptionService
from .chatbox import ChatboxMixin
from .local_mt import LocalModelMixin
from .mic import MicMixin
from .models import ModelMixin
from .offline import OfflineMixin
from .publish import PublishMixin
from .screen_text import ScreenTextMixin
from .sentences import SentenceMixin
from .speaker import SpeakerMixin

__all__ = [
    "AUTO_DUTY",
    "AUTO_STEP_MS",
    "EDIT_JOIN_S",
    "LIVE_KEEP_S",
    "LOCAL_WAIT_S",
    "MIC_FAIL_NOTICE_S",
    "MIC_STALL_S",
    "PARTIAL_TIMEOUT_S",
    "PASTE_WAIT_S",
    "PHASE_ERROR",
    "PHASE_FINALIZING",
    "PHASE_IDLE",
    "PHASE_LOADING",
    "PHASE_READY",
    "PHASE_RECORDING",
    "REDECODE_TRIES",
    "REDECODE_WAIT_S",
    "CaptionService",
    "Engine",
    "EngineError",
    "new_stream",
    "rolling_config",
    "streaming_only",
]


class Engine(
    PublishMixin,
    ChatboxMixin,
    ModelMixin,
    MicMixin,
    SpeakerMixin,
    LocalModelMixin,
    ScreenTextMixin,
    SentenceMixin,
    OfflineMixin,
):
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
        self._translators: dict[tuple, Any] = {}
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
            on_translated=lambda dst, line=None: self.tts.say(dst, line),
            on_speech_failed=lambda: self.emit(
                "tts_error", {"message": tr("这句没翻出来，没有朗读")}),
            on_skipped=lambda: self.emit("info", {"message": tr("按规则，这句没有发送")}),
            above=lambda: self.board_above,
        )
        #: 朗读麦克风那句的译文（开关关着时什么都不做）
        self.tts = TtsService(settings_provider, emit=self.emit)
        #: 把指定软件的声音复制一份送进 VB-CABLE（给 VRChat 麦克风）；设置里没选就什么都不做。
        #: 这里只建对象，主窗口画出来后界面再调 `relay.start()`
        self.relay = AppRelay(settings_provider)
        self.chime = Chime(settings_provider)
        #: 插件（只加载设置里启用了的；识别出的文字会分发给它们）
        self.plugins = PluginHost(
            notify=lambda m: self.emit("info", {"message": m}),
            enabled=lambda: {x.strip() for x in str(
                getattr(self.settings(), "plugins_enabled", "")).split(",") if x.strip()},
            services=PluginServices(self),
            media_from=lambda: str(self.settings().board_player))
        self._history = HistoryLog()
        #: 会话记录与说话人识别（后台线程）；回放时扬声器通道会静音
        self.journal = Journal(settings_provider, emit=self._on_journal, transcribe=self._redecode)
        self.journal.make_vad = self._ensure_speaker_vad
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
        self._finishing: list[Any] = []        # 正等着最后一句定稿的实时识别
        self._last_audio_at = 0.0
        self._shared_vad: SharedVad | None = None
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
        self._live_speaker: LiveSpeaker | None = None
        self._overlap = OverlapWatch(self.emit)
        self._crowd = None                      # 分人时已经看出这一句是不是几个人
        self._stereo = StereoTap()
        self._spatial_last = SpatialInfo(0.0, NEAR_DB, NEAR)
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
        self._speaker_gate = MicGate()
        self._far_gate = MicGate()
        self._spatial = SpatialTracker()
        self._turn_model: TurnEndModel | None = None    # 听语气断句的模型，两个通道共用
        self._turn_lock = threading.Lock()
        self._follower = LangFollower()         # 对方在说什么语言
        self._name_view = GameView()
        self._name_blind = 0                    # 连着几次没拿到要看名牌的那扇窗口的画面
        self._names = NameWatch(self._name_engine, self._name_roster, self.emit,
                                self._name_frame, release=self._name_view.close,
                                every=lambda: float(self.settings().spatial_name_every_s),
                                named=lambda *got: self.journal.tag(*got),
                                smallest=lambda: self.settings().spatial_name_min_pct / 100.0)
        self._recorded: tuple[str, ...] | None = None   # 放录像时的名单
        self._name_failed = False
        self._name_ocr = None
        self._spatial_at = 0.0                  # 上一次发实时方位的时刻
        self._spatial_dist = ""                 # 上一次发的远近
        self._spatial_pan = SteadyPan()         # 字幕现在停在哪个方向
        self.speaker_rms = 0.0                  # 扬声器通道最近一块的电平，给界面的条用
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
        self._dictation = Dictation(
            lambda: int(self.settings().clipboard_paste_delay_ms),
            enabled=lambda: bool(self.settings().dictation_paste),
            pinned=lambda: bool(self.settings().dictation_same_window),
            on_away=lambda away: self.emit("dictation_away", {"away": away}))
        self._heard = NewText(time.monotonic())     # 我这边最后一次出新字
        self._unattended = False          # 这次录音是按一下开始的：忘了按停就一直录着
        self._mic_fail_at = float("-inf")
        self.duration = 0.0
        # 空段丢弃：判定在 _trim 里，裁剪动作在 _trim_feed 里。只在 ptt 模式生效 ——
        # vad 模式本来就没说话不产段，不需要裁。
        self._trim = None
        self._voiced_upto = 0
        self._trimmed_s = 0.0
        self._block_s = 0.0
        # chatbox「正在输入」：ASR 一出字就点亮，翻译队列排空后熄灭
        self.board_above = ""                          # 说话时也留着的看板，现在是这几行
        self._stacked = ""                             # 气泡里那句话上面放的看板；空 = 没放
        self._typing_lit = self._typing_box = False     # 提示亮着；打字框里正在打
        self._typing_at = 0.0
        self._repeat_lock = threading.Lock()      # 同一时间只重发一轮气泡
        self._edit: BubbleEdit | None = None
        self._screen = ("", 0.0)           # 气泡里上一条正式消息与发出的时刻
        self._chat_at = float("-inf")     # 说话这边最后一次用聊天框（看板等它空下来）

    # ---------- 事件 ----------
    def emit(self, name: str, payload: dict | None = None) -> None:
        plugins = getattr(self, "plugins", None)
        if plugins is not None:
            plugins.dispatch(name, payload or {})
        if self._on_event is None:
            return
        try:
            self._on_event(name, payload or {})
        except Exception:  # noqa: BLE001
            pass

    def settings(self):
        s = self._settings()
        chunking.set_template(bubble_layout.effective(s))          # 气泡模板是全局的排版规则
        chunking.set_keep_same(getattr(s, "translate_enabled", True))
        return s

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
                "rms": round(self.speaker_rms, 5),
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

    @_urgent
    def close(self) -> None:
        """退出：先停掉所有采集与子进程，最后才释放识别模型。"""
        try:
            self.stats.save()
        except Exception:  # noqa: BLE001
            pass
        self.player.stop()
        self.tts.close()
        self.relay.close()
        self.chime.close()
        self._dictation.close()
        self._partial.stop()
        self.cancel()
        if self._speaker_stream is not None or self._speaker_rolling is not None:
            self.end_speaker(wait=False)
        if self._ocr_watcher is not None:
            self.stop_ocr()
        try:
            self.unload_local_model()          # llama-server 子进程不能留在后台占显存
        except Exception as exc:  # noqa: BLE001
            log.info("停本地翻译服务失败：%s", exc)
        self._incr.end(wait_s=0.5)
        self._overlap.close()
        self.journal.close()
        self.unload()
        for translator in list(self._translators.values()):
            try:
                translator.close()
            except Exception:  # noqa: BLE001
                pass
        self._translators.clear()
        self._translator = None
