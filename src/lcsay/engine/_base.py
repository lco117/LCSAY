"""引擎各部分的公共底座：只有类型声明，没有行为。"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from ..asr_queue import AsrQueue
from ..audio import (
    MicGate,
    MicStream,
)
from ..bubble_edit import BubbleEdit
from ..chime import Chime
from ..dictation import Dictation
from ..follow_lang import LangFollower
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
from ..quiet import NewText
from ..router import ChannelRouter
from ..silence_trim import SilenceTrimmer
from ..spatial import SpatialInfo, SpatialTracker, SteadyPan
from ..stats import Stats
from ..stream_asr import RollingStreamASR
from ..tts import TtsService
from ..voice_split import StereoTap

if TYPE_CHECKING:
    from ..audio_loop import DefaultDeviceWatcher, LoopbackStream
    from ..audio_process import ProcessMixStream, ProcessStream
    from ..local_engine import LocalEngine
    from ..ocr import OcrEngine, OcrWatcher
    from ..plugins import PluginHost
    from ..turn_end import TurnEndModel
    from ..vad import SharedVad, SileroVadModel, StreamSegmenter
    from ..vision_name import GameView, NameWatch
    from .caption import CaptionService


class EngineBase:
    """各个 Mixin 共享的状态与彼此调用的方法（赋值都在 `Engine.__init__`）。"""

    _settings: Callable[[], Any]
    _on_event: Callable[[str, dict], Any] | None

    phase: str
    asr: Any
    asr_info: dict
    _translator: Any
    _translator_key: tuple | None
    _translators: dict[tuple, Any]
    _caption: CaptionService
    _partial: PartialTranslator
    _partial_dst: str
    _partial_src: str
    _incr: IncrementalTranslator
    tts: TtsService
    _history: HistoryLog
    journal: Journal
    player: Player
    router: ChannelRouter
    chime: Chime
    _follower: LangFollower
    stats: Stats
    _stats_dirty: int
    _osc: ChatboxSender | None
    _osc_key: tuple | None

    _load_lock: threading.Lock
    _loader_lock: threading.Lock
    _life_lock: threading.RLock
    _finishing: list[Any]
    _last_audio_at: float
    _shared_vad: SharedVad | None
    _stream: MicStream | None
    _parts: list[np.ndarray]
    _vad_model: SileroVadModel | None
    _asr_queue: AsrQueue | None
    _speaker_stream: LoopbackStream | ProcessStream | ProcessMixStream | None
    _speaker_only: str
    _speaker_seg: StreamSegmenter | None
    _speaker_rolling: RollingStreamASR | None
    _live_speaker: LiveSpeaker | None
    _overlap: OverlapWatch
    _crowd: bool | None
    _stereo: StereoTap
    _spatial_last: SpatialInfo
    _speaker_show: bool
    _speaker_phase: str
    _speaker_device: str
    _speaker_watch: DefaultDeviceWatcher | None
    _ocr_watcher: OcrWatcher | None
    _ocr_engine: OcrEngine | None
    _ocr_phase: str
    _ocr_ms: float
    _local_engine: LocalEngine | None
    _local_pending: LocalEngine | None
    _local_generation: int
    _local_load_lock: threading.Lock
    _local_thread: threading.Thread | None
    _local_ready: threading.Event
    _t0: float
    _last_level_ts: float
    _gate: MicGate
    _speaker_gate: MicGate
    _far_gate: MicGate
    _spatial: SpatialTracker
    _spatial_at: float
    _spatial_dist: str
    _spatial_pan: SteadyPan
    _names: NameWatch
    _turn_model: TurnEndModel | None
    _turn_lock: threading.Lock
    _name_view: GameView
    _name_blind: int
    _recorded: tuple[str, ...] | None
    _name_failed: bool
    _name_ocr: OcrEngine | None
    speaker_rms: float
    level: float
    rms: float
    spectrum: list[float]
    last_error: str
    asr_error: str
    mic_error: tuple[str, str] | None
    recent: list[dict]
    _session_pairs: list[tuple[str, str]]
    _take: int
    _paste_pending: bool
    _dictation: Dictation
    _heard: NewText
    _unattended: bool
    _mic_fail_at: float
    duration: float
    _trim: SilenceTrimmer | None
    _voiced_upto: int
    _trimmed_s: float
    _block_s: float
    board_above: str
    _stacked: str
    _typing_lit: bool
    _typing_box: bool
    _typing_at: float
    _repeat_lock: threading.Lock
    _edit: BubbleEdit | None
    _screen: tuple[str, float]
    _chat_at: float
    _pending_stt_ms: float | None
    _pending_record: dict
    plugins: PluginHost

    if TYPE_CHECKING:
        def emit(self, name: str, payload: dict | None=None) -> None: ...

        def settings(self): ...

        def record_channel_display(self, channel: str, src: str, dst: str='') -> None: ...

        def _roman(self, text: str, channel: str='mic') -> str: ...

        def _source_roman(self, text: str, channel: str) -> str: ...

        def _paste_when_drained(self) -> None: ...

        def offer_partial(self, channel: str, stable: str, tentative: str) -> None: ...

        def finish_partial(self, channel: str) -> None: ...

        def _typing(self, active: bool, again: bool = False) -> None: ...

        def get_translator(self, settings=None, purpose: str=''): ...

        def load(self, warmup: bool=True) -> dict: ...

        def end_speaker(self, wait: bool = True) -> dict: ...

        def _stop_stream(self, stream: Any, wait: bool = True) -> None: ...

        def _hurry(self) -> None: ...

        def small_ocr(self, threads: int, det_limit: int) -> OcrEngine: ...

        def ensure_local_model(self) -> None: ...

        def _recognized(self, text: str, channel: str='mic') -> str: ...

        def _ensure_vad(self): ...

        def _ensure_channel_queue(self) -> None: ...

        def _ensure_asr_queue(self) -> AsrQueue: ...

        def _record(self, channel: str, text: str, audio: np.ndarray | None,
                    ago: float = 0.0) -> dict: ...

        def mark_overlap(self, text: str, audio: np.ndarray | None, line: int) -> None: ...

        def _emit_final_spatial(self, info: SpatialInfo | None, line: int, src: str) -> None: ...


        def follow_language(self, text: str, heard: str = "") -> None: ...

        def feed_sentence(self, sentence: str, stt_ms: float | None = None,
                          channel: str = "mic", meta: dict | None = None,
                          more: bool = False) -> None: ...

        def cancel(self) -> dict: ...

        def state(self) -> dict: ...
