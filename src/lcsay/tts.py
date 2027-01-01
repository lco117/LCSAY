"""朗读服务：把麦克风那句的译文读出来。

一个后台线程管两件事：按当前设置开关声卡流（换了设备、麦克风掉线会自己重开），
以及按顺序合成、播放。`say()` 只入队，翻译线程里调也不会卡。
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import numpy as np

from . import tts_ali, tts_local, tts_online, tts_route, tts_voices
from .audio import StreamResampler
from .styles import tone_prefix

log = logging.getLogger("tts")

POLL_S = 0.5
RETRY_S = 5.0
STALL_S = 3.0
BACKLOG_LIMIT_S = 15.0          # 积压超过这么久：丢掉旧的，读最新的
TEST_HZ = 1000
SLOW_START_S = 4.0              # 开口等了这么久就记进日志
PREBUFFER_S = 0.2               # 边下边放：先攒这么多再开口，免得一卡一卡
TEST_SAMPLE = {
    "zh": "这是朗读测试。", "ja": "読み上げのテストです。", "en": "This is a speech test.",
    "ko": "음성 테스트입니다.", "de": "Dies ist ein Sprachtest.",
    "es": "Esto es una prueba de voz.", "ru": "Это проверка голоса.",
}


def tone_present(pcm: np.ndarray, rate: int, hz: float = TEST_HZ) -> bool:
    """录音里有没有那声测试音：该频率占了总能量的大头，且不是纯底噪。"""
    pcm = np.asarray(pcm, dtype=np.float32)
    window = rate // 10
    for start in range(0, len(pcm) - window + 1, window // 2):
        piece = pcm[start:start + window]
        energy = float(np.dot(piece, piece))
        if energy < 1e-4 * window * 0.01:
            continue
        probe = np.exp(-2j * np.pi * hz * np.arange(window) / rate)
        share = 2 * abs(np.dot(piece, probe)) ** 2 / (window * energy)
        if share > 0.5:
            return True
    return False


class TtsService:
    def __init__(self, settings_provider, emit: Callable[[str, dict], None] | None = None,
                 route_factory: Callable[..., Any] = tts_route.Route,
                 devices: Callable[[str], list[dict]] = tts_route.wasapi_devices,
                 synth: Callable[..., tuple[np.ndarray, int]] = tts_voices.synthesize,
                 voices: Callable[[], list[tts_voices.Voice]] = tts_voices.list_voices,
                 edge: Callable[..., Iterator] = tts_online.stream_edge,
                 fish: Callable[..., Iterator] = tts_online.stream_fish,
                 deepseek: Callable[..., Iterator] = tts_online.stream_deepseek,
                 small: Any = None, ali: Any = None) -> None:
        self._settings = settings_provider
        self._emit = emit or (lambda _name, _payload: None)
        self._route_factory = route_factory
        self._devices = devices
        self._synth = synth
        self._voices = voices
        self._edge = edge
        self._fish = fish
        self._deepseek = deepseek
        self._small = small or tts_local.SmallVoice()
        self._ali = ali or tts_ali.AliVoice()
        self._warned_online = ""
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._route: Any = None
        self._key: tuple | None = None
        self._retry_at = 0.0
        self._generation = 0
        self._closed = False
        self._warned_lang = ""
        self._timing: tuple[int | None, float] = (None, 0.0)   # (这句的句号, 开始合成的时刻)
        #: (状态, 细节)：off / starting / ok / no_cable / no_listen / loop / error
        self.status: tuple[str, str] = ("off", "")
        #: 自己听的那一路：(状态, 设备名)。off / ok / missing（没这个设备）/ error（打不开）
        self.listening: tuple[str, str] = ("off", "")
        self._listen_at = 0.0
        self._logged: tuple = ()

    # ---------- 外部入口 ----------
    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings(), "tts_enabled", False))

    @property
    def active(self) -> bool:
        """声卡流要不要开着：同声传译开着，或者只让麦克风通过。"""
        return self.enabled or bool(getattr(self._settings(), "mic_passthrough_always", False))

    def sync(self) -> None:
        """开关打开了就把线程拉起来；关掉时线程自己收摊。"""
        with self._lock:
            if self._closed or not self.active:
                return
            if self._thread is None or not self._thread.is_alive():
                self.status = ("starting", "")
                self._thread = threading.Thread(target=self._run, name="tts", daemon=True)
                self._thread.start()

    def say(self, text: str, line: int | None = None) -> None:
        """`line` 是这句在会话记录里的句号：合成好开口时按它回报耗时（界面「TTS」列）。"""
        text = (text or "").strip()
        # 纯符号、表情没什么可读的，在线引擎还会把它们念成怪音
        if any(ch.isalnum() for ch in text) and self.enabled:
            self._jobs.put(("say", text, self._generation, line))
            self.sync()

    def test(self) -> None:
        """放一声测试音看识别麦克风收不收得到，再读一句样例。结果发 `tts_test`。"""
        if self.enabled:
            self._jobs.put(("test", "", self._generation))
            self.sync()

    def apply_volume(self) -> None:
        """朗读音量：正在放的这句也立刻跟着变。"""
        route = self._route
        if route is not None:
            route.mixer.volume = float(self._settings().tts_volume)

    def speaking(self) -> bool:
        """朗读这会儿是不是正在出声。"""
        route = self._route
        return route is not None and route.mixer.speaking()

    def stop_speaking(self) -> None:
        self._generation += 1                   # 排着队的、正在合成的一律作废
        route = self._route
        if route is not None:
            route.mixer.clear()

    @property
    def suppressing_speaker(self) -> bool:
        """扬声器通道这会儿会不会听到我们自己的朗读。"""
        route = self._route
        if route is None:
            return False
        now = time.monotonic()
        if route.monitoring and now < route.mixer.monitor_until:
            return True
        loopback = str(getattr(self._settings(), "speaker_device_name", "") or "")
        output = self._key[0] if self._key else ""
        return bool(output) and loopback.startswith(output) and now < route.mixer.voice_until

    def close(self) -> None:
        with self._lock:
            self._closed = True
            thread = self._thread
        self._jobs.put(("quit", "", 0))
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    # ---------- 线程 ----------
    def _wanted(self) -> tuple:
        s = self._settings()
        outputs = self._devices("output")
        output = str(s.tts_output or "") or tts_route.default_cable(outputs)
        mic_name, listen = str(s.mic_device_name or ""), str(s.playback_device or "")
        passthrough = bool(s.tts_passthrough or s.mic_passthrough_always)
        if not self.enabled:                    # 只通麦克风：不监听，一定要有虚拟声卡
            return (output, True, mic_name, False, listen, True)
        return (output, passthrough, mic_name, bool(s.tts_monitor), listen,
                bool(s.tts_to_others))

    def _drop_route(self) -> None:
        route, self._route = self._route, None
        self.listening = ("off", "")
        if route is not None:
            route.close()

    def _ensure_route(self) -> None:
        key = self._wanted()
        if key != self._key:
            self._drop_route()
            self._key, self._retry_at = key, 0.0
        if self._route is not None and self._route.stalled(STALL_S):
            log.warning("朗读直通的麦克风没数据了，重开")
            self._drop_route()
            self._retry_at = time.monotonic() + RETRY_S
            self.status = ("error", "mic")
        if self._route is None and time.monotonic() >= self._retry_at:
            self._open_route(*key)
        self._keep_listening()
        if self._route is not None:             # 不进 key：切这个开关不用重开声卡
            if not self.enabled:
                self._route.mixer.clear()       # 同声传译刚关掉：没读完的不再放
            self._route.mixer.duck = bool(getattr(self._settings(), "tts_echo_suppress", False))
            self.apply_volume()

    def _open_route(self, output: str, passthrough: bool, mic_name: str, monitor: bool,
                    listen_name: str, to_others: bool) -> None:
        self._retry_at = time.monotonic() + RETRY_S
        out = next((d for d in self._devices("output") if d["name"] == output), None)
        if out is None and to_others:
            self._cannot("no_cable", output)
            return
        # 没有虚拟声卡、又只给自己听：只开监听那一路，麦克风不用碰
        mic = tts_route.match_mic(self._devices("input"), mic_name) if out else None
        if mic is not None and tts_route.is_loop(output, mic["name"]):
            self._cannot("loop", mic["name"])
            return
        if out and passthrough and mic is None:
            self._cannot("error", "mic")
            return
        listen = self._listen_device(listen_name) if monitor else None
        if monitor and listen_name and listen is None:
            self.listening = ("missing", listen_name)
            if out is None:                     # 只给自己听，又没有这个设备：没什么可开的
                self._cannot("no_listen", listen_name)
                return
        hear = monitor and not (listen_name and listen is None)
        try:
            self._route = self._route_factory(
                out["index"] if out else None, mic["index"] if passthrough and mic else None,
                listen["index"] if listen else None, hear)
        except Exception as exc:  # noqa: BLE001
            log.warning("打开朗读音频设备失败：%s", exc)
            self.status = ("error", str(exc)[:80])
            return
        self.status = ("ok", output if out else "")
        self._logged = ()
        if hear:
            self.listening = ("ok" if self._route.monitoring else "error",
                              listen["name"] if listen else "")
        self._listen_at = time.monotonic() + RETRY_S
        log.info("朗读音频：送给对方 → %s；麦克风直通 ← %s；自己听 → %s；朗读音量 %d%%",
                 out["name"] if out else "（不送）",
                 mic["name"] if passthrough and mic else "（不送）",
                 self._listen_note(monitor), round(float(self._settings().tts_volume) * 100))

    def _cannot(self, state: str, detail: str) -> None:
        """声音没法放：记下原因给界面看，同一个原因只写一次日志。"""
        self.status = (state, detail)
        if self._logged != self.status:
            self._logged = self.status
            log.warning("朗读现在放不出声：%s %s", state, detail)

    # ---------- 自己听的那一路 ----------
    def _listen_device(self, name: str) -> dict | None:
        return tts_route.find_output(name, self._devices("output")) if name else None

    def _listen_note(self, wanted: bool) -> str:
        if not wanted:
            return "（没开）"
        state, name = self.listening
        note = {"missing": "（找不到这个设备）", "error": "（打不开）"}.get(state, "")
        return (name or "系统默认设备") + note

    def _keep_listening(self) -> None:
        """自己听的那一路断了、或当时没打开：隔几秒单独重开它，不动送给对方的那路。"""
        wanted, name = (self._key[3], self._key[4]) if self._key else (False, "")
        if not wanted or self._route is None:
            if not wanted:
                self.listening = ("off", "")
            return
        route = self._route
        lost = getattr(route, "monitor_lost", None)
        if (route.monitoring and not (lost is not None and lost())) or (
                time.monotonic() < self._listen_at):
            return
        self._listen_at = time.monotonic() + RETRY_S
        device = self._listen_device(name)
        if name and device is None:
            self.listening = ("missing", name)
            return
        before, shown = self.listening, device["name"] if device else ""
        try:
            route.open_monitor(device["index"] if device else None)
            self.listening = ("ok", shown)
        except Exception as exc:  # noqa: BLE001
            self.listening = ("error", shown)
            if before != self.listening:
                log.warning("自己听朗读的设备打不开（%s）：%s", shown or "系统默认", exc)
            return
        log.info("自己听朗读：重新接上了 %s", shown or "系统默认设备")

    def _run(self) -> None:
        # WASAPI 的流在没初始化 COM 的后台线程里起不来（报一个看着像 WDM-KS 的错）
        ole32 = getattr(getattr(ctypes, "windll", None), "ole32", None)
        com = ole32 is not None and ole32.CoInitializeEx(None, 0) in (0, 1)
        try:
            while not self._closed and self.active:
                try:
                    self._ensure_route()
                    job = self._jobs.get(timeout=POLL_S)
                except queue.Empty:
                    continue
                except Exception as exc:
                    log.warning("朗读线程出错：%s", exc, exc_info=True)
                    time.sleep(POLL_S)
                    continue
                kind, text, generation, *rest = job
                if kind == "quit":
                    break
                if generation != self._generation or not self.enabled:
                    continue
                try:
                    if kind == "say":
                        self._timing = (rest[0] if rest else None, time.monotonic())
                        self._speak(text, generation)
                    else:
                        self._run_test()
                except Exception as exc:  # noqa: BLE001
                    log.warning("朗读失败：%s", exc)
                    self._emit("tts_error", {"message": str(exc)[:80]})
        finally:
            self._drop_route()
            self._small.close()
            self._ali.close()
            self._key = None
            self.status = self.listening = ("off", "")
            while not self._jobs.empty():       # 关掉之后不能留着，下次打开突然念旧话
                self._jobs.get_nowait()
            if com and ole32 is not None:
                ole32.CoUninitialize()

    def _speak(self, text: str, generation: int) -> None:
        route = self._route
        if route is None:
            log.info("这句没读：声音放不出去（%s %s）", *self.status)
            return
        s = self._settings()
        if not (s.tts_to_others or s.tts_monitor):  # 两边都关了：不用合成，也不发给在线引擎
            return
        if route.mixer.pending_s() > BACKLOG_LIMIT_S:
            route.mixer.clear()
        engine = str(s.tts_engine)
        if engine != "windows" and self._suits(engine, text):
            played: list[bool] = []
            try:
                self._play(route, self._stream(engine, text), generation, played)
                self._warned_online = ""
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("朗读引擎 %s 失败：%s", engine, exc)
                why = str(exc)[:80] or type(exc).__name__
                if why != self._warned_online:      # 同一个毛病只提示一次
                    self._warned_online = why
                    self._emit("tts_fallback", {"engine": engine, "message": why})
                if played:                          # 已经读出一半：别换个声音再读一遍
                    return
        self._speak_local(route, text, generation)

    def _suits(self, engine: str, text: str) -> bool:
        """本机小模型不会说的语言、念不好的句子直接用系统语音，不算失败；没有系统语音才硬念。"""
        if engine != "local":
            return True
        s = self._settings()
        target = str(s.speech_lang or "")
        lang = tts_local.lang_of(target)
        return bool(lang) and (
            tts_local.fluent(text, lang)
            or tts_voices.pick_voice(self._voices(), target, str(s.tts_voice or "")) is None)

    def _stream(self, engine: str, text: str) -> Iterator:
        s = self._settings()
        target = str(s.speech_lang or "")
        if engine == "local":
            lang = tts_local.lang_of(target)
            voice = s.tts_ja_voice if lang == "ja" else s.tts_zh_voice
            return self._small.stream(text, lang, str(voice), float(s.tts_rate))
        proxy = str(getattr(s, "tts_proxy", "") or "")
        if engine == "fish":
            port = int(getattr(s, "translate_proxy_port", 0) or 0)
            text = tone_prefix(str(getattr(s, "output_style", "")),
                               str(getattr(s, "custom_style_tones", ""))) + text
            return self._fish(text, s.fish_api_key, s.tts_fish_ref, s.tts_fish_model,
                              float(s.tts_rate), proxy, str(s.speech_lang or ""),
                              f"http://127.0.0.1:{port}" if port and not proxy else "")
        if engine == "deepseek":
            return self._deepseek(text, s.deepseek_key, str(s.tts_deepseek_voice), target, proxy)
        if engine == "ali":
            key, region = s.ali_voice_account
            return self._ali.stream(text, key, region, str(s.tts_ali_model),
                                    str(s.tts_ali_voice), float(s.tts_rate), target, proxy)
        voice = tts_online.edge_voice_for(str(s.speech_lang or ""), str(s.tts_edge_voice), proxy)
        if not voice:
            raise RuntimeError("Edge 没有这个目标语言的声音")
        return self._edge(text, voice, float(s.tts_rate), proxy)

    def _speak_local(self, route: Any, text: str, generation: int) -> None:
        s = self._settings()
        target = str(s.speech_lang or "")
        voice = tts_voices.pick_voice(self._voices(), target, str(s.tts_voice or ""))
        if voice is None:
            if self._warned_lang != target:
                self._warned_lang = target
                self._emit("tts_no_voice", {"lang": target})
            return
        self._play(route, [self._synth(text, voice.id, float(s.tts_rate))], generation, [])

    def _play(self, route: Any, chunks: Iterable, generation: int, played: list[bool]) -> None:
        """一块一块送进混音器；中途按了停止就丢掉剩下的。`played` 记有没有出过声。"""
        resampler: StreamResampler | None = None
        held: list[np.ndarray] = []
        size = 0

        def flush() -> None:
            nonlocal held, size
            if held:
                pcm = np.concatenate(held)
                self.apply_volume()
                if not played:
                    self._report_timing()
                route.mixer.say(pcm, route.monitoring, bool(self._settings().tts_to_others))
                played.append(True)
                held, size = [], 0

        for pcm, rate in chunks:
            if generation != self._generation:
                return
            if resampler is None:
                resampler = StreamResampler(rate, tts_route.RATE)
            out = resampler.process(pcm)
            held.append(out)
            size += len(out)
            if played or size >= tts_route.RATE * PREBUFFER_S:
                flush()
        if generation == self._generation:
            flush()

    def _report_timing(self) -> None:
        """这句第一声送进混音器时，把从开始合成到开口的耗时报给界面。"""
        line, began = self._timing
        self._timing = (None, 0.0)
        waited = time.monotonic() - began
        if began and waited >= SLOW_START_S:
            s = self._settings()
            log.info("朗读开口慢：等了 %.1f 秒（%s %s）", waited, s.tts_engine,
                     {"fish": s.tts_fish_model, "ali": s.tts_ali_model}.get(s.tts_engine, ""))
        if line:
            self._emit("tts_timed", {"line": line, "ms": round(waited * 1000)})

    def _run_test(self) -> None:
        route = self._route
        if route is None:
            self._emit("tts_test", {"ok": False})
            return
        loop = self._hears_itself(route)
        self._emit("tts_test", {"ok": True, "loop": loop})
        target = str(self._settings().speech_lang or "")
        self._speak(TEST_SAMPLE.get(target.split("-")[0], TEST_SAMPLE["en"]), self._generation)

    def _hears_itself(self, route: Any) -> bool:
        """往输出里放测试音，同时用识别麦克风录。录得到 = 朗读会被自己认回去。"""
        from .audio import MicStream

        mic = tts_route.match_mic(self._devices("input"),
                                  str(self._settings().mic_device_name or ""))
        if mic is None:
            return False
        heard: list[np.ndarray] = []
        stream = MicStream(mic["index"], heard.append)
        try:
            stream.start()
            t = np.arange(int(tts_route.RATE * 0.6)) / tts_route.RATE
            self.apply_volume()
            level = 0.2 / max(0.05, float(route.mixer.volume))     # 测试音不跟着朗读音量变轻
            route.mixer.say((level * np.sin(2 * np.pi * TEST_HZ * t)).astype(np.float32),
                            route.monitoring, bool(self._settings().tts_to_others))
            time.sleep(1.2)
        finally:
            stream.stop()
        return bool(heard) and tone_present(np.concatenate(heard), 16000)
