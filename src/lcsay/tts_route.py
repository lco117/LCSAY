"""朗读的声音往哪儿放。

一路输出到虚拟声卡（VRChat 把它当麦克风），可选两样：把真麦克风原样混进去（没有
调音软件的人要靠它，否则对方只听得到朗读），以及在自己的播放设备上监听朗读。

虚拟声卡那路走 WASAPI 低延迟；采样率交给系统换算（auto_convert），所以一律 48 kHz。
例外是 ASIO Link 的虚拟设备（ASIOVADPRO）：实测 WASAPI 共享模式会把波形整流，改走 MME。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import numpy as np

log = logging.getLogger("tts.route")

RATE = 48000
BLOCK = 480                     # 10 ms
#: 麦克风与虚拟声卡两个时钟不同步，MME 一类驱动还会一阵一阵地送数据。直通要有个
#: 抖动缓冲：开口前先攒够 MIC_TARGET；平时落在 [MIC_LOW, MIC_HIGH] 之间不动；
#: 偏出去了就把消耗速度悄悄调快 / 调慢一点点（最多 MIC_DRIFT），不丢样本也不补零；
#: 真断了粮就淡出、重新攒；攒过了 MIC_BACKLOG 才硬砍（极少发生）。
MIC_TARGET = RATE * 90 // 1000
MIC_LOW = RATE * 45 // 1000
MIC_HIGH = RATE * 180 // 1000
MIC_BACKLOG = RATE * 300 // 1000
MIC_DRIFT = 0.012
FADE = 96                       # 淡入淡出的样本数（2 ms）
TAIL_S = 0.4                    # 声卡缓冲里还没放完的那一截
CABLE_OUT = "CABLE Input"       # VB-CABLE 的播放端（我们往里放）
CABLE_IN = "CABLE Output"       # VB-CABLE 的录音端（VRChat 选它当麦克风）


def wasapi_devices(kind: str) -> list[dict]:
    """`kind`：input / output。返回 [{index, name, default}]。"""
    try:
        import sounddevice as sd

        apis = sd.query_hostapis()
        api = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
        if api is None:
            return []
        default = apis[api].get(f"default_{kind}_device", -1)
        return [{"index": i, "name": str(d["name"]), "default": i == default}
                for i, d in enumerate(sd.query_devices())
                if d["hostapi"] == api and int(d.get(f"max_{kind}_channels") or 0) > 0]
    except Exception as exc:  # noqa: BLE001
        log.info("列 WASAPI 设备失败：%s", exc)
        return []


NEEDS_MME = "ASIOVADPRO"


def mme_twin(devices: list[dict], hostapis: list[dict], index: int, kind: str) -> int | None:
    """这个设备要不要换成 MME 里的同一个；要就返回它的设备号。MME 名字只有前 31 个字符。"""
    name = str(devices[index]["name"])
    if NEEDS_MME not in name:
        return None
    for i, d in enumerate(devices):
        if (hostapis[d["hostapi"]]["name"] == "MME"
                and int(d.get(f"max_{kind}_channels") or 0) > 0
                and name.startswith(str(d["name"]))):
            return i
    return None


def default_cable(outputs: list[dict]) -> str:
    return next((d["name"] for d in outputs if d["name"].startswith(CABLE_OUT)), "")


def match_mic(inputs: list[dict], name: str) -> dict | None:
    """识别用的麦克风在 WASAPI 里是哪个。MME 的设备名只有前 31 个字符。"""
    if not name:
        return next((d for d in inputs if d["default"]), None)
    return next((d for d in inputs if d["name"] == name),
                next((d for d in inputs if d["name"].startswith(name)), None))


def is_loop(output: str, mic: str) -> bool:
    """往虚拟线缆里放、又从同一根线缆里录：会自己认自己，没完没了。"""
    return output.startswith("CABLE In") and mic.startswith(CABLE_IN)


def mic_problem(settings: Any, mic: str) -> str:
    """VRChat 选的麦克风 `mic` 和现在的设置对不上吗。

    "unheard"：朗读要给对方听，它却没从 VB-CABLE 录；"silent"：它从 VB-CABLE 录，
    这边却没往里送人声。"" = 没问题，或判断不了（没在跑、用的是别的虚拟设备）。
    """
    output = str(getattr(settings, "tts_output", "") or "")
    if not mic or (output and not output.startswith(CABLE_OUT)):
        return ""
    cable = mic.startswith(CABLE_IN)
    if settings.tts_enabled and settings.tts_to_others:
        return "" if cable else "unheard"
    voice = settings.mic_passthrough_always or (settings.tts_enabled and settings.tts_passthrough)
    return "silent" if cable and not voice else ""


class Mixer:
    """两个缓冲：麦克风直通和朗读。回调线程取，其它线程放。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mic = np.zeros(0, dtype=np.float32)
        self._mic_ready = True          # False = 刚断过粮，攒够 MIC_TARGET 再放
        self._mic_fade_in = False
        self.mic_underruns = 0          # 断粮次数，排查卡顿时看
        self._voice = np.zeros(0, dtype=np.float32)
        self._monitor = np.zeros(0, dtype=np.float32)
        self.voice_until = 0.0
        self.monitor_until = 0.0
        self.duck = False               # 回声抑制：朗读时麦克风不直通
        self.volume = 1.0               # 朗读音量：放的时候才乘，拖滑块立刻听得见

    def speaking(self) -> bool:
        """朗读（或监听）正在放，含声卡缓冲里没放完的那一截。"""
        return time.monotonic() < max(self.voice_until, self.monitor_until)

    def push_mic(self, chunk: np.ndarray) -> None:
        with self._lock:
            mic = np.concatenate([self._mic, chunk]) if self._mic.size else chunk
            if mic.size > MIC_BACKLOG:          # 输出那头停了很久：只留最新的一小段
                mic = mic[-MIC_TARGET * 2:]
                self._mic_fade_in = True
            self._mic = mic

    def say(self, pcm: np.ndarray, monitor: bool, send: bool = True) -> None:
        """`send`：送给对方（虚拟声卡那路）；`monitor`：自己这边放。"""
        with self._lock:
            if send:
                self._voice = np.concatenate([self._voice, pcm])
            if monitor:
                self._monitor = np.concatenate([self._monitor, pcm])

    def clear(self) -> None:
        with self._lock:
            self._voice = np.zeros(0, dtype=np.float32)
            self._monitor = np.zeros(0, dtype=np.float32)

    def pending_s(self) -> float:
        return max(len(self._voice), len(self._monitor)) / RATE

    def _take_mic(self, frames: int) -> np.ndarray:
        """从直通缓冲取 `frames` 个样本（调用时已持锁）。"""
        mic = self._mic
        if not self._mic_ready:
            if mic.size < MIC_TARGET:
                return np.zeros(0, dtype=np.float32)
            self._mic_ready = True
            self._mic_fade_in = True
        ratio = 1.0
        if mic.size > MIC_HIGH:
            ratio = 1.0 + MIC_DRIFT                 # 攒多了：略快地放掉
        elif 0 < mic.size < MIC_LOW:
            ratio = 1.0 - MIC_DRIFT                 # 快见底了：略慢地放
        need = max(1, round(frames * ratio))
        if mic.size < need:                         # 断粮：把仅剩的淡出去，之后重新攒
            self._mic = mic[:0]
            self._mic_ready = False
            if mic.size:
                self.mic_underruns += 1
                mic = mic.copy()
                n = min(mic.size, FADE)
                mic[-n:] *= np.linspace(1.0, 0.0, n, dtype=np.float32)
            return mic
        taken, self._mic = mic[:need], mic[need:]
        if need != frames:
            taken = np.interp(np.linspace(0.0, need - 1, frames), np.arange(need),
                              taken).astype(np.float32)
        if self._mic_fade_in:
            self._mic_fade_in = False
            n = min(taken.size, FADE)
            taken = taken.copy()
            taken[:n] *= np.linspace(0.0, 1.0, n, dtype=np.float32)
        return taken

    def pull(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        with self._lock:
            mic = self._take_mic(frames)
            voice, self._voice = self._voice[:frames], self._voice[frames:]
        if len(voice):
            out[:len(voice)] += voice * self.volume
            self.voice_until = time.monotonic() + TAIL_S
        if not (self.duck and self.speaking()):
            out[:len(mic)] += mic
        return np.clip(out, -1.0, 1.0)

    def pull_monitor(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        with self._lock:
            chunk, self._monitor = self._monitor[:frames], self._monitor[frames:]
        if len(chunk):
            out[:len(chunk)] = chunk * self.volume
            self.monitor_until = time.monotonic() + TAIL_S
        return out


class Route:
    """打开着的几条声卡流。任何一条打不开都抛异常；监听那路例外（只记日志）。

    `output` 为 None = 没有虚拟声卡、朗读又不给对方，这时监听打不开也抛。
    """

    def __init__(self, output: int | None, mic: int | None, monitor: int | None,
                 use_monitor: bool) -> None:
        import sounddevice as sd

        self.mixer = Mixer()
        self.monitoring = False
        self.has_mic = mic is not None
        self.last_mic = time.monotonic()
        self.underflows = {"out": 0, "in": 0, "listen": 0}   # 回调来不及的次数
        self._streams: list[Any] = []
        common = {"samplerate": RATE, "dtype": "float32", "blocksize": BLOCK, "latency": "low"}

        def pick(index: int, kind: str) -> dict:
            twin = mme_twin(sd.query_devices(), sd.query_hostapis(), index, kind)
            if twin is None:
                return {"device": index, "extra_settings": sd.WasapiSettings(auto_convert=True)}
            return {"device": twin}

        try:
            if output is not None:
                self._streams.append(sd.OutputStream(
                    channels=2, callback=self._out, **pick(output, "output"), **common))
            if mic is not None:
                self._streams.append(sd.InputStream(
                    channels=1, callback=self._in, **pick(mic, "input"), **common))
            for stream in self._streams:
                stream.start()
        except Exception:
            self.close()
            raise
        if use_monitor:
            try:                                # 默认驱动（MME）那套设备号，不带 WASAPI 参数
                listen = sd.OutputStream(samplerate=RATE, channels=1, dtype="float32",
                                         device=monitor, callback=self._listen)
                listen.start()
                self._streams.append(listen)
                self.monitoring = True
            except Exception as exc:
                log.warning("打开监听设备失败：%s", exc)
                if output is None:
                    self.close()
                    raise

    def _note(self, key: str, status) -> None:
        if status is not None and (getattr(status, "output_underflow", False)
                                   or getattr(status, "input_overflow", False)):
            self.underflows[key] += 1

    def _out(self, out, frames, _time=None, _status=None) -> None:
        self._note("out", _status)
        out[:] = self.mixer.pull(frames)[:, None]

    def _in(self, indata, _frames, _time=None, _status=None) -> None:
        self._note("in", _status)
        self.last_mic = time.monotonic()
        self.mixer.push_mic(indata[:, 0].copy())

    def _listen(self, out, frames, _time=None, _status=None) -> None:
        self._note("listen", _status)
        out[:, 0] = self.mixer.pull_monitor(frames)

    def stalled(self, limit_s: float) -> bool:
        """直通的麦克风没数据了（拔掉了或被独占）。"""
        return self.has_mic and time.monotonic() - self.last_mic > limit_s

    def close(self) -> None:
        streams, self._streams = self._streams, []
        if self.mixer.mic_underruns:
            log.info("麦克风直通共断粮 %d 次", self.mixer.mic_underruns)
        if any(self.underflows.values()):
            log.info("朗读音频流回调来不及：输出 %d、麦克风 %d、监听 %d 次",
                     self.underflows["out"], self.underflows["in"], self.underflows["listen"])
        for stream in streams:
            for name in ("abort", "close"):
                try:
                    getattr(stream, name)()
                except Exception as exc:  # noqa: BLE001
                    log.debug("关闭朗读音频流失败：%s", exc)
