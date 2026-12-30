"""用到才下的几个模型：断句（约 8 MB，两个通道都用）、判断多人说话（约 7 MB，扬声器通道用）、
看名牌用的图像识别（约 30 MB，和「屏幕翻译」是同一份）、本机小模型朗读（日语 12 MB、中文 18 MB）。

开关开着、第一次用到时在后台下载；下不来不影响识别，只是没有这几项。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from .. import ocr_models, speaker_models, tts_local, turn_end
from ..engine import PHASE_RECORDING
from ..i18n import tr
from .context import AppContext

log = logging.getLogger("small_models")


class SmallModel(QObject):
    changed = Signal()
    ready = Signal()

    def __init__(self, ctx: AppContext, key: str, size: int, wanted: Callable[[], bool],
                 installed: Callable[[], bool], download: Callable[..., object],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx, self.key, self.size = ctx, key, size
        self.wanted, self.installed, self._download = wanted, installed, download
        self.note = ""                          # 上次下载失败或中断的说明
        self.percent = 0
        self.declined = False                   # 用户中断或删过：这次启动不再自己下
        self._cancel: threading.Event | None = None
        ctx.bridge.engine_event.connect(self._on_event)

    @property
    def busy(self) -> bool:
        return self._cancel is not None

    def ensure(self) -> None:
        if self.wanted() and not self.busy and not self.declined and not self.installed():
            self.start()

    def start(self) -> None:
        if self.busy:
            return
        cancel = self._cancel = threading.Event()
        self.note, self.percent = "", 0
        post, key, download = self.ctx.bridge.post, self.key, self._download
        last = [-1]

        def progress(have: int, total: int) -> None:
            percent = have * 100 // max(1, total)
            if percent != last[0]:
                last[0] = percent
                post("small_model_progress", {"key": key, "percent": percent})

        def work() -> None:
            from ..models import DownloadCanceled

            result: dict = {"key": key}
            try:
                download(progress, cancel)
            except DownloadCanceled:
                result["canceled"] = True
            except Exception as exc:            # noqa: BLE001
                log.warning("下载模型 %s 失败：%s", key, exc)
                result["error"] = str(exc)
            post("small_model_done", result)

        self.changed.emit()
        threading.Thread(target=work, name=f"{key}-model-download", daemon=True).start()

    def stop(self) -> None:
        if self._cancel is not None:
            self.declined = True
            self._cancel.set()

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "speaker_state" and data.get("on"):
            self.ensure()
        if data.get("key") != self.key or not self.busy:
            return
        if name == "small_model_progress":
            self.percent = int(data.get("percent") or 0)
        elif name == "small_model_done":
            self._cancel = None
            if data.get("error"):               # 自己在后台下的：不弹提示，设置页里看得到
                self.note = tr("下载失败：{err}", err=str(data["error"])[:80])
            elif data.get("canceled"):
                self.note = tr("已中断（下次从断点继续）")
            else:
                self.ready.emit()
        else:
            return
        self.changed.emit()


class SmallModels(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        s = ctx.settings
        self.turn = SmallModel(ctx, "turn", turn_end.SIZE,
                               lambda: (ctx.settings.speaker_turn_end
                                        or ctx.settings.caption_turn_end),
                               lambda: turn_end.installed(),
                               lambda p, c: turn_end.download(p, c), self)
        # 开着说话人识别时，那边的下载已经包含这个模型
        self.overlap = SmallModel(
            ctx, "overlap", speaker_models.SEG_ARCHIVE_SIZE,
            lambda: ((ctx.settings.speaker_overlap_mark or ctx.settings.speaker_split_voices)
                     and not (ctx.settings.saves_voices and ctx.settings.history_enabled)),
            lambda: speaker_models.segmentation_installed(),
            lambda p, c: speaker_models.download_segmentation(p, c), self)
        self.names = SmallModel(ctx, "names", ocr_models.TOTAL_BYTES,
                                lambda: ctx.settings.spatial_read_name,
                                lambda: bool(ocr_models.status()["installed"]),
                                lambda p, c: ocr_models.download(p, c), self)
        self.voices = {lang: self._voice(lang) for lang in tts_local.FILES}
        self.turn.ready.connect(self.apply)
        self.names.ready.connect(self._names_ready)
        ctx.bridge.engine_event.connect(self._on_event)
        if ctx.speaker is not None and s.speaker_enabled and ctx.speaker.active():
            self.turn.ensure()
            self.overlap.ensure()
            self.names.ensure()

    def _voice(self, lang: str) -> SmallModel:
        ctx = self.ctx
        return SmallModel(
            ctx, f"tts-{lang}", tts_local.SIZES[lang],
            lambda: (ctx.settings.tts_enabled and ctx.settings.tts_engine == "local"
                     and tts_local.lang_of(ctx.settings.speech_lang) == lang),
            lambda: tts_local.installed(lang),
            lambda p, c: tts_local.download(lang, p, c), self)

    def _on_event(self, name: str, payload: object) -> None:
        """麦克风开始录了：它也要用断句模型。没开边说边出字、在线识别（由服务器断句）都用不上，不下。"""
        if (name != "state" or not isinstance(payload, dict)
                or payload.get("phase") != PHASE_RECORDING):
            return
        s, asr = self.ctx.settings, getattr(self.ctx.engine, "asr", None)
        live = s.live_caption or s.partial_translate or s.dictation_paste
        if s.caption_turn_end and live and not getattr(asr, "streaming", False):
            self.turn.ensure()

    def _names_ready(self) -> None:
        """图像识别模型下好了：正在听的话马上开始看名牌，「屏幕翻译」页的状态也跟着变。"""
        sync = getattr(self.ctx.engine, "sync_ocr_packs", None)
        if sync is not None:
            sync()
        self.ctx.bridge.post("refresh_ocr", {})

    def apply(self) -> None:
        """断句开关或模型变了：正在听的通道当场换上，不用重开。"""
        reload = getattr(self.ctx.engine, "reload_turn_end", None)
        if reload is not None:
            threading.Thread(target=reload, name="turn-end-reload", daemon=True).start()


def small_models(ctx: AppContext) -> SmallModels:
    if ctx.small_models is None:
        ctx.small_models = SmallModels(ctx, parent=ctx)
    return ctx.small_models
