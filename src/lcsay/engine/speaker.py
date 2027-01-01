"""扬声器通道：采集、切句、默认设备跟随。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import numpy as np

from ..audio import TARGET_SR, levels
from ..audio_process import split_apps
from ..i18n import tr
from ..live_speaker import LiveSpeaker
from ..spatial import SpatialInfo
from ..stream_asr import said_ago
from ..vad import (
    BLOCK_SAMPLES,
    Segment,
    SharedVad,
    SileroVadModel,
    VadReader,
    default_model_path,
)
from ..vision_name import DETECT_SIDE, GAME, PLAYERS
from ..voice_split import Voice, clearly_two, split_voices
from ..vrchat_log import everyone
from ..zhconv import base_lang
from ._base import EngineBase
from ._common import _lifecycle, log, new_stream, rolling_config, streaming_only

#: 方位没变时多久补发一次
SPATIAL_REPEAT_S = 0.5
#: 比这还短的一句不按方向分人
SPLIT_MIN_S = 1.2
#: 看名牌时连着这么多次拿不到窗口的画面，就提示一次
NAME_BLIND = 5
#: 字刚出来、句子刚切好时，这句最早可能是这么多秒前开的口（切好的另加它自己的长度）
ONLY_LEAD_S = 2.0


class SpeakerMixin(EngineBase):
    # ---------- 第二路：扬声器通道 ----------
    def speaker_active(self) -> bool:
        return self._speaker_stream is not None

    @_lifecycle
    def begin_speaker(self) -> dict:
        """开始采集扬声器通道。与麦克风完全独立：可以同时开，也可以只开这一路。"""
        s = self.settings()
        self.plugins.load_enabled()          # 幂等：已加载的不会重复加载
        if self._speaker_stream is not None:
            return {"ok": True, "already": True}
        if self.asr is None:
            self.load()
        self.ensure_local_model()
        from ..vad import StreamSegmenter, VadConfig

        try:
            self._ensure_speaker_vad()
        except Exception as exc:  # noqa: BLE001
            log.info("人声判定模型打不开：%s", exc)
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
            config = rolling_config(s, str(self.asr_info.get("backend") or ""))
            # 定稿静音用扬声器自己的设置：游戏语音和人说话的停顿习惯不同
            config.min_silence_ms = float(getattr(s, "speaker_vad_silence_ms", 700) or 700)
            rolling = new_stream(self.asr, config, vad=vad, channel="speaker")
            if hasattr(rolling, "turn_end"):       # Edge 由服务器断句，用不上
                rolling.turn_end = self.turn_judge() if s.speaker_turn_end else None
                rolling.cfg.hold_ms = s.speaker_turn_wait_s * 1000.0
                rolling.cfg.rescue_lost = True     # 几个人抢话时，认出来过的话别被后面的盖掉
                rolling.cfg.long_s = rolling.cfg.max_window_s / 2  # 几个人轮流接话，别攒成一长串
                rolling.split = self._split_crowd
            rolling.on_partial = self._on_speaker_partial
            rolling.on_final = lambda text, r=rolling: self._on_speaker_final(
                text, r.final_audio, r.last_infer_ms, getattr(r, "final_pan", None),
                getattr(r, "final_more", False), getattr(r, "final_end", None),
                getattr(r, "final_lang", ""))
            rolling.on_empty = self._on_speaker_empty
            if hasattr(rolling, "on_error"):
                rolling.on_error = lambda message: self.emit(
                    "error", {"message": message, "channel": "speaker"})
            rolling.start()
            self._speaker_rolling = rolling
            self._start_live_speaker(s, rolling)
            log.info("扬声器通道实时字幕：step %d ms、单句窗口 %.1f s、定稿静音 %.0f ms、句界 %s",
                     rolling.cfg.step_ms, rolling.cfg.max_window_s,
                     rolling.cfg.min_silence_ms, "VAD" if vad is not None else "能量")
        else:
            self._speaker_seg = StreamSegmenter(self._ensure_speaker_vad(), VadConfig(
                min_silence_ms=int(getattr(s, "speaker_vad_silence_ms", 450) or 450),
                max_speech_s=float(s.max_speech_s)))
        self._ensure_asr_queue()
        from .. import audio_process
        from ..audio_loop import LoopbackStream

        apps = audio_process.split_apps(str(getattr(s, "speaker_process", "") or ""))
        if apps and not audio_process.supported():
            apps = []                               # 设置是从别的机器带来的：照旧听整个系统
        exe = " + ".join(apps)
        self._speaker_only = exe
        stream: Any = None              # 两种采集流，接口只部分相同
        try:
            if len(apps) > 1:
                stream = audio_process.ProcessMixStream(apps, self._on_speaker_audio, 1024)
            elif apps:
                stream = audio_process.ProcessStream(apps[0], self._on_speaker_audio, 1024)
            else:
                stream = LoopbackStream(s.speaker_device, self._on_speaker_audio, 1024,
                                        preferred_name=s.speaker_device_name)
            self._spatial.reset()
            self._spatial_pan.reset()
            self._names.reset()
            self._name_view.reset()
            self._name_blind = 0
            self._name_failed = False
            if s.spatial_read_name:
                log.info("看名牌：看 %s 的窗口，名单 %d 人", self._name_program() or "（不看）",
                         len(self._name_roster()))
            else:
                self._name_ocr = None
            self._stereo.reset()
            self._crowd = None
            # 不开就不存，省 CPU（开关一动界面会重开通道）；几个程序混着听时没有这一项
            if s.speaker_split_voices and hasattr(stream, "tap"):
                stream.tap = self._stereo
            stream.spatial = self._spatial          # 下混之前量左右声道（没开方位也量，几乎不花钱）
            stream.start()
        except Exception as exc:  # noqa: BLE001
            # 识别线程已经开了：留着它，闲置时就不会自动卸载模型
            self._speaker_stream, self._speaker_seg = stream, None
            self.end_speaker(wait=False)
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
    def end_speaker(self, wait: bool = True) -> dict:
        """停下扬声器通道。`wait=False`：最后没说完的那句不要了（卸载模型、退出时）。"""
        stream, self._speaker_stream = self._speaker_stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:  # noqa: BLE001
                log.info("关闭扬声器通道采集失败：%s", exc)
        live, self._live_speaker = self._live_speaker, None
        if live is not None:
            live.close()
        rolling, self._speaker_rolling = self._speaker_rolling, None
        if rolling is not None:
            try:
                self._stop_stream(rolling, wait)    # 内部会把最后半句 flush 成 final
                log.info("扬声器实时字幕结束：%d 轮重识别，跳过 %d 轮，停顿省掉 %d 轮，"
                         "窗口强切 %d 次（停顿处 %d），识别累计 %.1f s",
                         rolling.passes, rolling.skipped, rolling.idle_skips,
                         rolling.forced_final, rolling.valley_cuts, rolling.infer_total)
                if getattr(rolling, "turn_end", None) is not None:
                    log.info("断句模型：%d 次停顿判为还没说完", rolling.holds)
                if getattr(rolling, "stop_cuts", 0) or getattr(rolling, "stop_ends", 0):
                    log.info("说得太长：在句号处切开 %d 次，停在句号上直接定稿 %d 次",
                             rolling.stop_cuts, rolling.stop_ends)
                if getattr(rolling, "rescued", 0):
                    log.info("定稿时丢了一句、切开找回来：%d 次", rolling.rescued)
                if getattr(rolling, "splits", 0):
                    log.info("几个人同时说话、按方向分开识别：%d 次", rolling.splits)
            except Exception as exc:  # noqa: BLE001
                log.info("收尾扬声器实时字幕失败：%s", exc)
            self.emit("speaker_caption", {"stable": "", "tentative": "", "final": True})
        seg, self._speaker_seg = self._speaker_seg, None
        if seg is not None:
            try:
                for segment in seg.flush():
                    self._submit_segment(segment)
            except Exception as exc:  # noqa: BLE001
                log.info("收尾扬声器通道尾段失败：%s", exc)
        if self.settings().spatial_read_name:
            how = "，".join(f"{text} {n}" for text, n in dict(self._name_view.how).items())
            log.info("看名牌：%s；画面：%s", self._names.summary(), how or "没抓过")
        self._names.close()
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
        # 回放、朗读时别把自己放的声音又认一遍。只听某个程序时本来就录不到，不用挖掉
        own = not self._speaker_only and (self.player.suppressing or self.tts.suppressing_speaker)
        if chunk is not None and len(chunk):
            _peak, rms = levels(chunk)
            self.speaker_rms = rms                  # 界面的电平条读它
            gate_db = int(getattr(self.settings(), "speaker_gate_db", -100))
            if gate_db > -100:                      # 最左端 = 不过滤
                dur_ms = chunk.size * 1000.0 / TARGET_SR
                if not self._speaker_gate.passes(rms, float(gate_db), dur_ms):
                    chunk = np.zeros_like(chunk)    # 时间轴不变，下游当静音
            else:
                self._speaker_gate.reset()
            if own:
                chunk = np.zeros_like(chunk)
                self._hear(chunk)
                self._spatial.commit(False)     # 量到的方位是自己的声音，不算；字幕和名牌都不动
            else:
                chunk = self._spatial_filter(chunk, rms, self._hear(chunk))
        live = self._live_speaker
        if live is not None:
            live.feed(chunk)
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
            try:
                self._submit_segment(segment)
            except Exception as exc:  # noqa: BLE001
                log.info("投递扬声器通道段失败：%s", exc)

    def _submit_segment(self, segment: Segment) -> None:
        """没开实时字幕时切出来的一句：送去识别。等字认出来时下一个人可能已经在说了，
        所以方位和看到的名牌现在就收好，跟着这一句走。"""
        heard = {"spot": self._take_spatial(), "tags": self._names.cut(),
                 "only": self._only_one(segment.duration + ONLY_LEAD_S)}
        if segment.duration >= 0.25:
            self._ensure_asr_queue().submit("speaker", segment.audio, heard)

    def _spatial_filter(self, chunk: np.ndarray, rms: float, voiced: bool) -> np.ndarray:
        """空间音频：太远的声音当静音；正在说话时随时告诉字幕现在声音在哪边。

        远近用左右声道合起来的电平（回环原始电平，不受上面音量阈值影响）判，
        带保持时间的门（`MicGate`），一句话中间远处的人偶尔轻一下不会被切碎。
        """
        s = self.settings()
        mark = s.spatial_mark or s.spatial_arrow
        names = bool(s.spatial_read_name and self._name_program())
        if not names:
            self._name_failed = False           # 关了再开就重新试一次
        if not (s.spatial_far_skip or mark or names):
            self._far_gate.reset()
            return chunk
        if getattr(s, "spatial_far_skip", False):
            dur_ms = chunk.size * 1000.0 / TARGET_SR
            if not self._far_gate.passes(rms, float(s.spatial_far_db), dur_ms):
                return np.zeros_like(chunk)
        else:
            self._far_gate.reset()
        if mark or names:
            self._spatial.commit(voiced)
            info = self._spatial.live(float(s.spatial_near_db), float(s.spatial_far_db))
            if names:
                if info is not None:
                    if info.placed:
                        self._names.hear(info.pan)
                    else:                           # 没有位置的声音不是名牌底下的人说的
                        self._names.flat(chunk.size / TARGET_SR)
                else:
                    self._names.quiet()
            now = time.monotonic()
            # 一动就发（每 64 毫秒看一次）；没动也隔一会儿补一次，新出来的一行才有位置
            if mark and info is not None:
                fed = getattr(self._speaker_rolling, "fed", None)       # 这一块马上就喂给它
                moved, shown = self._spatial_pan.update(
                    info.pan, chunk.size / TARGET_SR, None if fed is None else fed + chunk.size)
                # 没开实时字幕就没有正在说的那一行，不用发
                if self._speaker_rolling is not None and (
                        moved or info.dist != self._spatial_dist
                        or now - self._spatial_at >= SPATIAL_REPEAT_S):
                    self._spatial_at, self._spatial_dist = now, info.dist
                    self.emit("speaker_spatial", {"pan": round(shown, 3),
                                                  "dist": info.dist,
                                                  "db": round(info.level_db, 1), "line": 0})
        return chunk

    def _hear(self, chunk: np.ndarray) -> bool:
        """这一块里有没有人声。只在这里跑一遍模型，切句、认人那几处都来查结果。
        模型打不开、或者没人要用结果时按「有」算，宁可箭头不够准也别没有。"""
        shared, s = self._shared_vad, self.settings()
        if shared is None or not (s.speaker_use_vad or s.spatial_mark or s.spatial_arrow
                                  or s.spatial_read_name or self._live_speaker is not None):
            return True
        best = 0.0
        try:
            for start in range(0, len(chunk) - BLOCK_SAMPLES + 1, BLOCK_SAMPLES):
                best = max(best, shared.hear(chunk[start:start + BLOCK_SAMPLES]))
        except Exception as exc:  # noqa: BLE001 - 这里是采集线程，不能因此停下
            log.warning("判断人声失败，这次开着期间不再判：%s", exc)
            self._shared_vad = None
            return True
        return best >= 0.5

    def _on_speaker_partial(self, stable: str, tentative: str) -> None:
        """滚动解码的中间结果：窗口只画「已经确定」的那部分。"""
        if not getattr(self, "_speaker_show", True):
            return                                  # 字幕关着（Edge 照样流式识别，只是不画）
        stable = self._recognized(stable, "speaker")
        tentative = self._recognized(tentative, "speaker")
        if stable or tentative:
            self._names.only(self._only_one(ONLY_LEAD_S))
        self.emit("speaker_caption", {"stable": stable, "tentative": tentative,
                                      "final": False})
        self.offer_partial("speaker", stable, tentative)

    def _on_speaker_empty(self) -> None:
        """笑了几声、最后没出字：看到的名牌不算到下一句。"""
        self._names.drop()

    def _on_speaker_final(self, text: str, audio: np.ndarray | None = None,
                          infer_ms: float = 0.0, pan: float | None = None,
                          more: bool = False, end: int | None = None,
                          heard: str = "") -> None:
        """一句定稿：先让窗口收掉实时行，再把这一句投进翻译通道。

        投递走 `feed_sentence(channel="speaker")` —— 和麦克风那条完全同一条路
        （逐句同传队列 → 翻译 → 该通道出口），区别只有通道名与语言对。

        `pan`：几个人同时说话、按方向分开识别时，这一句在哪边；`more`：另一个人的那句还在后面。
        `end`：这一句到第几个采样点为止；`heard`：识别模型说这句是什么语言。
        """
        self.finish_partial("speaker")
        text = self._recognized((text or "").strip(), "speaker")
        ago = said_ago(self._speaker_rolling)
        extra = self._record("speaker", text, audio, ago) if text else {}
        self.emit("speaker_caption", {"stable": text, "tentative": "", "final": True,
                                      "line": extra.get("meta", {}).get("line", 0)})
        self._emit_final_spatial(self._take_spatial(pan, end),
                                 int(extra.get("meta", {}).get("line", 0) or 0), text)
        said = ago + (0.0 if audio is None else len(audio) / TARGET_SR)
        only = self._only_one(said) if text else ""
        if self.settings().spatial_read_name or only or self._names.guessing:
            self._names.finish(int(extra.get("meta", {}).get("line", 0) or 0), text, pan, more,
                               only=only)
        if self._live_speaker is not None and not more:     # 放在定稿之后：新猜的人名要落在下一行
            self._live_speaker.finished()
        if not text:
            return
        if pan is None and not only:                # 已经分开的，每句里只有一个人
            self.mark_overlap(text, audio, extra.get("meta", {}).get("line", 0))
        self._crowd = None
        stt_ms = float(infer_ms or 0.0)
        self.emit("asr", {"text": text, "channel": "speaker", "audio_s": 0.0,
                          "infer_ms": round(stt_ms)})
        self.follow_language(text, heard)
        meta = dict(extra.get("meta") or {})
        if heard:
            meta["heard"] = heard
        self.feed_sentence(text, stt_ms or None, channel="speaker", meta=meta)

    def follow_language(self, text: str, heard: str = "") -> None:
        """开了「气泡语言跟着对方换」：对方换了一种语言说话，就告诉界面去改目标语言。"""
        s = self.settings()
        if not getattr(s, "follow_lang", False):
            return
        mine = s.speaker_target_lang if s.source_lang == "auto" else s.source_lang
        room = self.journal.roster.room()
        lang = self._follower.hear(text, heard, mine, f"{room.world}/{room.arrived_at:.0f}")
        if lang and lang != base_lang(s.target_lang):
            log.info("对方在说 %s，气泡的目标语言从 %s 换过去", lang, s.target_lang)
            self.emit("follow_lang", {"lang": lang})

    def _split_crowd(self, audio: np.ndarray) -> list[Voice]:
        """这一句里有几个人叠着说，就按方向分开。

        小模型听得出是不是几个人，但两个人整段叠着时约有两成听漏；拆开以后两边都够响、
        又在明显不同的方向，也算数。
        """
        from .. import speaker_models

        if (not self.settings().speaker_split_voices or len(audio) < SPLIT_MIN_S * TARGET_SR
                or not speaker_models.segmentation_installed()):
            return []
        mixed, self._crowd = self._overlap.check(audio)
        stereo = self._stereo.stereo_of(audio)
        voices = split_voices(stereo) if stereo is not None else []
        return voices if mixed or clearly_two(voices) else []

    def _take_spatial(self, pan: float | None = None,
                      end: int | None = None) -> SpatialInfo | None:
        """一句说完：取出说完那会儿的方位，并让下一句重新量。没量到返回 None。"""
        s = self.settings()
        info = self._spatial.take(float(getattr(s, "spatial_near_db", -32)),
                                  float(getattr(s, "spatial_far_db", -46)))
        shown = self._spatial_pan.take(end, TARGET_SR)      # 下一句一开口就重新发
        # 同时说话的两个人各在各的位置；否则停在说完时的位置，定稿时不再跳一下
        place = pan if pan is not None else shown
        if place is not None:
            info = self._spatial_last = replace(info or self._spatial_last, pan=place)
        return info

    def _emit_final_spatial(self, info: SpatialInfo | None, line: int, src: str) -> None:
        """把说完那会儿的方位发给字幕。没记会话历史就没有句号，靠原文找到那一句。"""
        s = self.settings()
        if info is None or not (s.spatial_mark or s.spatial_arrow):
            return
        self.emit("speaker_spatial", {"pan": round(info.pan, 3), "dist": info.dist,
                                      "db": round(info.level_db, 1),
                                      "line": line, "src": src, "final": True})

    def _name_program(self) -> str:
        """看哪个程序的画面：听整个系统、或者选的程序里有 VRChat 时看 VRChat；只听一个播放器
        （放录像）时看它；只听别的程序（浏览器、聊天软件）时谁都不看，返回空串。"""
        apps = split_apps(str(self.settings().speaker_process or ""))
        if not apps or GAME.lower() in (app.lower() for app in apps):
            return GAME
        return apps[0] if len(apps) == 1 and apps[0].lower() in PLAYERS else ""

    def _name_frame(self) -> np.ndarray | None:
        """要看名牌的那扇窗口现在的画面。一直拿不到就提示一次，不然只会觉得开了没反应。"""
        program = self._name_program()
        frame = self._name_view.grab(program)
        if frame is None:
            self._name_blind += 1
            if self._name_blind == NAME_BLIND:
                self.emit("info", {"message": tr(
                    "看不到 {app} 的画面，认不了名牌。窗口最小化了就还原，还不行就把它切到最前面。",
                    app=program)})
        elif self._name_blind < NAME_BLIND:         # 提示过一次就不再提示，直到重新开始听
            self._name_blind = 0
        return frame

    def _name_roster(self) -> tuple[str, ...]:
        """名牌要和哪些名字对：看 VRChat 时是现在房间里的人，放录像时是日志里出现过的人。"""
        program = self._name_program()
        if not program:
            return ()
        if program == GAME:
            return tuple(self.journal.roster.room().players)
        if self._recorded is None:
            self._recorded = everyone()
        return self._recorded

    def _only_one(self, seconds: float) -> str:
        """最近 `seconds` 秒里，VRChat 房间里一直只有我和另一个人：听到的就是他说的，返回他的名字。

        单独听 VRChat 时才算：听整个系统时，浏览器、聊天软件里的人声也混在里面。"""
        s = self.settings()
        if (not (s.spatial_read_name or getattr(s, "saves_voices", False))
                or self._speaker_only.lower() != GAME.lower()):
            return ""
        return self.journal.roster.room().only(time.time() - seconds)

    def _name_engine(self) -> Any:
        """认名牌用的图像识别：第一次用时加载；没下好就说一声，下好模型或重新打开开关前不再试。

        和屏幕翻译的分开一份、只用两个线程：游戏正在跑，慢一点没关系，别抢它的 CPU。
        """
        if self._name_ocr is None and not self._name_failed:
            try:
                self._name_ocr = self.small_ocr(threads=2, det_limit=DETECT_SIDE)
            except Exception as exc:  # noqa: BLE001
                from ..ocr_models import status as ocr_status

                self._name_failed = True
                log.info("看不了名牌：%s", exc)
                self.emit("error", {
                    "message": str(exc) if ocr_status()["installed"] else
                    tr("图像识别模型还没下好，暂时认不出名牌"), "channel": "speaker"})
        return self._name_ocr

    def _start_live_speaker(self, s: Any, rolling: Any) -> None:
        """边说边认人：开了说话人识别、字幕又在滚动时，先猜是谁、盯着中途换人。"""
        self._live_speaker = None
        if not (getattr(s, "saves_voices", False) and getattr(s, "speaker_live_id", True)):
            return
        cut = getattr(rolling, "cut_at", None)
        try:
            self._live_speaker = LiveSpeaker(
                self.journal, self._on_live_speaker, cut,
                split=lambda: bool(getattr(self.settings(), "speaker_live_split", True)))
        except Exception as exc:  # noqa: BLE001 - 猜不了是谁，字幕照常出
            log.warning("边说边认人开不起来：%s", exc)

    def _on_live_speaker(self, name: str, payload: dict) -> None:
        """边说边认人猜出来的：照常发给界面，也告诉认名牌那边（声音认得就不用看画面）。"""
        if name == "speaker_provisional" and self.settings().spatial_read_name:
            # 先撤掉旧名字，新的才挂得上
            self._names.voice(int(payload.get("person") or 0), str(payload.get("vrc") or ""))
        self.emit(name, payload)

    def _on_journal(self, name: str, payload: dict | None = None) -> None:
        """会话历史那边发的事件：照常往外发；定稿后认出的声音拿去补名牌上的名字。"""
        self.emit(name, payload)
        if (name == "speaker_label" and payload and payload.get("how") not in ("tag", "room")
                and not payload.get("also")                                     # 几个人的不补
                and self.settings().spatial_read_name):
            self._names.label(int(payload.get("line") or 0), str(payload.get("src") or ""),
                              int(payload.get("person") or 0), str(payload.get("vrc") or ""))

    def _start_device_watch(self) -> None:
        if self._speaker_watch is not None:
            return
        from ..audio_loop import DefaultDeviceWatcher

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

    def reload_turn_end(self) -> None:
        """设置改了、模型刚下好或删掉：正在听的两个通道直接换上，不用重开。"""
        with self._turn_lock:
            self._turn_model = None             # 文件可能删了、换了，重新读
        rolling = self._speaker_rolling
        if rolling is not None and hasattr(rolling, "turn_end"):
            s = self.settings()
            rolling.cfg.hold_ms = s.speaker_turn_wait_s * 1000.0
            rolling.turn_end = self.turn_judge() if s.speaker_turn_end else None
        self._caption.sync_turn_end()

    def mark_overlap(self, text: str, audio: np.ndarray | None, line: int) -> None:
        """一句里混了几个人就在字幕上标「多人」（后台看，不拖出字）。"""
        if audio is None or not getattr(self.settings(), "speaker_overlap_mark", True):
            return
        if self._crowd is None:
            self._overlap.submit(audio, text, line)
        elif self._crowd:                           # 分人时已经看过了，不再算一遍
            self.emit("speaker_overlap", {"src": text, "line": line})

    def turn_judge(self) -> Callable[[np.ndarray], float] | None:
        """「听语气判断说完了没有」，两个通道共用一份模型。没下载、加载失败都返回 None，
        照旧只看静音。"""
        from .. import turn_end

        with self._turn_lock:
            if self._turn_model is None:
                if not turn_end.installed():
                    log.info("断句模型没下载，只按静音断句")
                    return None
                try:
                    self._turn_model = turn_end.TurnEndModel(turn_end.model_path())
                except Exception as exc:  # noqa: BLE001
                    log.warning("断句模型加载失败，只按静音断句：%s", exc)
                    return None
            return self._turn_model.probability

    def _ensure_speaker_vad(self) -> VadReader:
        """扬声器通道判人声：各处拿到的都是采集线程判好的那一份（见 `SharedVad`）。"""
        if self._shared_vad is None:
            self._shared_vad = SharedVad(SileroVadModel(default_model_path()))
        return VadReader(self._shared_vad)
