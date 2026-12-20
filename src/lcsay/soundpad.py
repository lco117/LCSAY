"""音效包：用户自己导入的音频，按热键播放到选定的设备。

软件不带任何音效：文件由用户导入，复制进数据目录的 `sounds/`（原文件之后删了也不影响）。
一条音效 = `{"id", "name", "file", "hotkey"}`，列表存在设置里的 `soundpad_items`。
播放走 WASAPI（和朗读一样，采样率交给系统换算），可以同时放到两个设备：
一个给对方听（通常是 VB-CABLE），一个自己监听。同一时间只有一条在响：放新的一条，别的在放的会暂停。
"""

from __future__ import annotations

import logging
import shutil
import threading
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import paths

log = logging.getLogger("soundpad")

RATE = 48000
SYSTEM_DEFAULT = "<系统默认设备>"    # 给「自己听」用：不指定设备，交给系统
EXTENSIONS = (".wav", ".mp3", ".flac", ".ogg")
LIMIT = 200                       # 最多导入几条
NAME_MAX = 40
VOL_MIN, VOL_MAX = 0.0, 1.0       # 每条音效自己的音量倍数（和总音量相乘）
CACHE_MAX = 12                    # 解码后的音频最多缓存几条（48 kHz 立体声一分钟约 23 MB）
TARGET_RMS = 10 ** (-18 / 20)     # 响度对齐的目标：有声部分的均方根约 -18 dBFS
PEAK_CEIL = 0.98                  # 补偿后峰值不超过这个，免得破音
GAIN_MAX = 8.0                    # 最多放大 18 dB：近乎静音的文件不硬拉
MAX_SECONDS = 300                 # 再长的当成不是音效，不收


def sounds_dir() -> Path:
    return paths.data_dir() / "sounds"


def clean(items: object) -> list[dict]:
    """设置读进来后的整理：去掉坏项、重复 id，名字和热键都转成字符串。"""
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return out
    for raw in items:
        if not isinstance(raw, dict):
            continue
        ident = str(raw.get("id") or "").strip()
        file = str(raw.get("file") or "").strip()
        if not ident or not file or ident in seen or "/" in file or "\\" in file:
            continue
        seen.add(ident)
        name = str(raw.get("name") or "").strip()[:NAME_MAX] or Path(file).stem
        out.append({"id": ident, "name": name, "file": file,
                    "hotkey": str(raw.get("hotkey") or "").strip(),
                    "volume": clamp_volume(raw.get("volume"))})
        seconds = raw.get("seconds")
        if isinstance(seconds, (int, float)) and 0 < seconds <= MAX_SECONDS:
            out[-1]["seconds"] = float(seconds)
        if len(out) >= LIMIT:
            break
    return out


def clamp_volume(value: object) -> float:
    """每条音效的音量倍数：缺省或坏值当 1.0，限在 0～1。"""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1.0
    return round(max(VOL_MIN, min(VOL_MAX, v)), 2) if v == v else 1.0


def find(items: list[dict], ident: str) -> dict | None:
    return next((i for i in items if i["id"] == ident), None)


def decode(path: Path, max_seconds: float | None = -1.0) -> Any:
    """解码成 48 kHz 立体声 float32 的 numpy 数组（n, 2）。失败抛异常。

    `max_seconds`：负数 = 音效板的上限（5 分钟，再长的当成不是音效）；提示音不限，传 None。"""
    import miniaudio
    import numpy as np

    # 不把路径交给 miniaudio：它打不开含中文、日文的路径（文件名或用户目录都会中招）
    sound = miniaudio.decode(path.read_bytes(), output_format=miniaudio.SampleFormat.FLOAT32,
                             nchannels=2, sample_rate=RATE)
    pcm = np.frombuffer(sound.samples, dtype=np.float32).reshape(-1, 2).copy()
    limit = MAX_SECONDS if max_seconds is not None and max_seconds < 0 else max_seconds
    if limit is not None and len(pcm) > RATE * limit:
        raise ValueError("音频太长")
    return pcm


def loudness_gain(pcm: Any) -> float:
    """响度对齐要乘的系数。按 50 ms 分块算能量，只算有声的块（比最响的块低 20 dB 以内），
    所以前后的静音不会把结果拉低；放大受峰值限制，尖峰多的小声音效可能到不了目标。"""
    import numpy as np

    if not len(pcm):
        return 1.0
    energy = np.square(pcm, dtype=np.float64).mean(axis=1)
    block = RATE // 20
    blocks = np.array([energy[i:i + block].mean() for i in range(0, len(energy), block)])
    peak = float(np.abs(pcm).max())
    if peak <= 1e-4:                  # 全是静音
        return 1.0
    loud = blocks[blocks >= blocks.max() * 0.01]
    rms = float(np.sqrt(loud.mean()))
    return float(min(TARGET_RMS / rms, PEAK_CEIL / peak, GAIN_MAX))


def import_files(sources: Iterable[str | Path], items: list[dict],
                 decoder: Callable[[Path], Any] | None = None) -> tuple[list[dict], list[str]]:
    """把几个音频文件收进音效包。返回（新增的条目, 没收进来的文件名）。"""
    decoder = decoder or decode
    folder = sounds_dir()
    added: list[dict] = []
    failed: list[str] = []
    for source in sources:
        src = Path(source)
        if len(items) + len(added) >= LIMIT:
            failed.append(src.name)
            continue
        if src.suffix.lower() not in EXTENSIONS or not src.is_file():
            failed.append(src.name)
            continue
        try:
            seconds = len(decoder(src)) / RATE          # 先确认能解开，坏文件不进库
        except Exception as exc:  # noqa: BLE001
            log.info("音效 %s 解不开：%s", src.name, exc)
            failed.append(src.name)
            continue
        ident = uuid.uuid4().hex[:8]
        target = folder / f"{ident}{src.suffix.lower()}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        except OSError as exc:
            log.warning("复制音效失败：%s", exc)
            failed.append(src.name)
            continue
        added.append({"id": ident, "name": src.stem[:NAME_MAX] or ident, "file": target.name,
                      "hotkey": "", "volume": 1.0,
                      "seconds": round(seconds, 2)})
    return added, failed


def missing(item: dict) -> bool:
    """这条音效在数据目录里的那份文件还在不在（被手动删了、数据目录被清了都会不在）。"""
    return not (sounds_dir() / item["file"]).is_file()


def reorder(items: list[dict], ident: str, index: int) -> list[dict]:
    """把一条挪到第 index 个位置，返回新列表；本来就在那里就原样返回。"""
    old = next((n for n, i in enumerate(items) if i["id"] == ident), -1)
    index = max(0, min(len(items) - 1, index))
    if old < 0 or old == index:
        return items
    out = list(items)
    out.insert(index, out.pop(old))
    return out


def remove_file(item: dict) -> None:
    try:
        (sounds_dir() / item["file"]).unlink(missing_ok=True)
    except OSError as exc:
        log.info("删音效文件失败：%s", exc)


class _Voice:
    """一次播放：把一段音频送到一个输出流里。"""

    def __init__(self, pcm: Any, volume: float, stream_factory: Callable[..., Any],
                 ident: str = "", gain: float = 1.0) -> None:
        self.pcm = pcm
        self.ident = ident
        self.gain = gain                          # 响度对齐的系数（没开就是 1）
        self.pos = 0
        self.volume = volume
        self.done = False
        self.paused = False
        self.underflows = 0                       # 回调来不及送数据的次数（卡顿的直接证据）
        self.stream: Any = stream_factory(self._fill)

    @property
    def fraction(self) -> float:
        return min(1.0, self.pos / max(1, len(self.pcm)))

    def _fill(self, out, frames, _time, _status) -> None:
        if _status is not None and getattr(_status, "output_underflow", False):
            self.underflows += 1
        if self.paused:                          # 暂停：流照开着，只送静音，位置不动
            out[:] = 0
            return
        chunk = self.pcm[self.pos:self.pos + frames]
        out[:len(chunk)] = chunk * self.volume
        if len(chunk) < frames:
            out[len(chunk):] = 0
            self.done = True
            raise_stop()
        self.pos += frames

    def start(self) -> None:
        self.stream.start()

    def close(self) -> None:
        self.done = True
        if self.underflows:
            log.info("音效播放中有 %d 次回调来不及（会听到断续）", self.underflows)
            self.underflows = 0
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass


def raise_stop() -> None:
    import sounddevice as sd

    raise sd.CallbackStop


class SoundPad:
    """按条目 id 播放。`settings` 是返回当前设置的函数；`opener` 给测试替换。"""

    def __init__(self, settings: Callable[[], Any], opener: Callable[..., Any] | None = None,
                 decoder: Callable[[Path], Any] | None = None) -> None:
        self._settings = settings
        self._opener = opener or self._open_device
        self._decoder = decoder or decode
        self._lock = threading.Lock()
        self._cache: dict[str, Any] = {}
        self._gains: dict[str, float] = {}
        self._voices: list[_Voice] = []
        self._starting: dict[str, float] = {}     # 拖进度条触发、还在后台开流的：id → 要从哪儿放
        self.last_error = ""
        self.on_error: Callable[[str], None] | None = None      # 一个设备都没打开时通知界面

    # ---------- 设备 ----------
    @staticmethod
    def _open_device(name: str, callback: Callable[..., Any]) -> Any:
        import sounddevice as sd

        from . import tts_route

        if name == SYSTEM_DEFAULT:              # 监听：就是系统默认播放设备
            # 监听走系统默认的 WASAPI 设备 + 10 ms 小块；找不到就退回原来的默认驱动
            low: dict[str, Any] = {}
            try:
                api = next(a for a in sd.query_hostapis() if "WASAPI" in str(a["name"]))
                if api["default_output_device"] >= 0:
                    low = {"device": api["default_output_device"], "blocksize": 480,
                           "latency": "low",
                           "extra_settings": sd.WasapiSettings(auto_convert=True)}
            except Exception:  # noqa: BLE001
                low = {}
            return sd.OutputStream(samplerate=RATE, channels=2, dtype="float32",
                                   callback=callback, **low)
        outputs = tts_route.wasapi_devices("output")
        pick = next((d for d in outputs if d["name"] == name), None) if name else None
        if pick is None and not name:
            cable = tts_route.default_cable(outputs)
            pick = next((d for d in outputs if d["name"] == cable), None) if cable else None
        if pick is None and name:
            raise RuntimeError(f"找不到播放设备：{name}")
        kwargs: dict[str, Any] = {}
        if pick is not None:
            # 10 ms 小块 + 低延迟：和朗读一致。默认的大缓冲会一大块一大块灌进
            # VB-CABLE，读的那端容易爆音
            kwargs = {"device": pick["index"], "blocksize": 480, "latency": "low",
                      "extra_settings": sd.WasapiSettings(auto_convert=True)}
        return sd.OutputStream(samplerate=RATE, channels=2, dtype="float32",
                               callback=callback, **kwargs)

    def targets(self) -> list[str | None]:
        """这次要放到哪些设备（设备名；"" = 自动）。监听设备和主设备相同时只放一次。"""
        s = self._settings()
        main = str(getattr(s, "soundpad_output", "") or "")
        out: list[str | None] = [main]
        if getattr(s, "soundpad_monitor", False):
            # 自己听用「发送与悬浮条」页选的播放设备；没选就是系统默认
            listen = str(getattr(s, "playback_device", "") or "") or SYSTEM_DEFAULT
            if listen != main and not (not main and self._auto_is(listen)):
                out.append(listen)
        return out

    def _auto_is(self, listen: str) -> bool:
        """「自动」没找到 VB-CABLE 时会落到系统默认设备：监听也是它就别重复放一遍。"""
        if listen != SYSTEM_DEFAULT:
            return False
        try:
            from . import tts_route

            return tts_route.default_cable(tts_route.wasapi_devices("output")) is None
        except Exception:  # noqa: BLE001
            return False

    # ---------- 播放 ----------
    def _pcm(self, item: dict) -> Any:
        with self._lock:
            cached = self._cache.get(item["id"])
        if cached is not None:
            return cached
        pcm = self._decoder(sounds_dir() / item["file"])
        with self._lock:
            while len(self._cache) >= CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[item["id"]] = pcm
        return pcm

    def _gain(self, ident: str, pcm: Any) -> float:
        with self._lock:
            known = self._gains.get(ident)
        if known is None:
            known = loudness_gain(pcm)
            with self._lock:
                self._gains[ident] = known
        return known

    def play(self, ident: str) -> bool:
        """放一条（后台线程里解码、开流，不卡调用者）。条目不存在返回 False。"""
        item = find(clean(self._settings().soundpad_items), ident)
        if item is None:
            return False
        threading.Thread(target=self._play, args=(item,), name="soundpad", daemon=True).start()
        return True

    def _play(self, item: dict) -> None:
        s = self._settings()
        volume = max(0.0, min(1.0, float(getattr(s, "soundpad_volume", 1.0))))
        own = clamp_volume(item.get("volume"))
        try:
            pcm = self._pcm(item)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{item['name']}：{exc}"
            log.warning("音效解码失败：%s", self.last_error)
            if self.on_error is not None:
                self.on_error(self.last_error)
            self._starting.pop(item["id"], None)
            return
        gain = self._gain(item["id"], pcm) if getattr(s, "soundpad_normalize", False) else 1.0
        self._make_way(item["id"])
        start = max(0.0, min(0.999, self._starting.pop(item["id"], 0.0)))
        opened = 0
        for device in self.targets():
            try:
                voice = _Voice(pcm, volume * own * gain,
                               lambda cb, d=device: self._opener(d or "", cb),
                               item["id"], gain)
                voice.pos = int(start * len(pcm))
                voice.start()
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{device or '自动'}：{exc}"
                log.warning("音效播放失败：%s", self.last_error)
                continue
            opened += 1
            with self._lock:
                self._voices = [v for v in self._voices if not v.done] + [voice]
        if not opened and self.on_error is not None:
            self.on_error(self.last_error)

    # ---------- 单条的状态与暂停（界面的 ▶ / ⏸ 和进度条用） ----------
    def _of(self, ident: str) -> list[_Voice]:
        with self._lock:
            return [v for v in self._voices if v.ident == ident and not v.done]

    def state(self, ident: str) -> tuple[str, float]:
        """("idle" | "playing" | "paused", 0..1 的进度)。同一条放到两个设备时取第一个的进度。"""
        voices = self._of(ident)
        if not voices:
            if ident in self._starting:
                return "playing", self._starting[ident]
            return "idle", 0.0
        paused = all(v.paused for v in voices)
        return ("paused" if paused else "playing"), voices[0].fraction

    def seek(self, ident: str, fraction: float) -> bool:
        """跳到这条音效的 `fraction`（0~1）处接着放。没在放的就从那里开始放，
        返回 False 的只有条目不存在。拖进度条会连着调很多次：开流期间只更新位置。"""
        voices = self._of(ident)
        if not voices:
            if ident in self._starting:
                self._starting[ident] = fraction
                return True
            self._starting[ident] = fraction
            if not self.play(ident):
                self._starting.pop(ident, None)
                return False
            return True
        for voice in voices:
            voice.pos = max(0, min(len(voice.pcm) - 1, int(fraction * len(voice.pcm))))
        return bool(voices)

    def duration(self, ident: str) -> float:
        """解过码的才知道多长（秒），不知道返回 0。"""
        with self._lock:
            pcm = self._cache.get(ident)
        return len(pcm) / RATE if pcm is not None else 0.0

    def set_volume(self, ident: str, volume: float) -> None:
        """改某一条的音量，正在放的立刻跟着变。"""
        master = max(0.0, min(1.0, float(getattr(self._settings(), "soundpad_volume", 1.0))))
        for voice in self._of(ident):
            voice.volume = master * clamp_volume(volume) * voice.gain

    def apply_volume(self) -> None:
        """总音量拖动了：正在放的（和暂停着的）全部跟着变。"""
        items = getattr(self._settings(), "soundpad_items", [])
        with self._lock:
            playing = {v.ident for v in self._voices if not v.done}
        for ident in playing:
            item = find(items, ident)
            if item is not None:
                self.set_volume(ident, item.get("volume", 1.0))

    def _make_way(self, ident: str) -> None:
        """要出声的是 ident：别的暂停住；它自己上一遍收掉，从头放。"""
        with self._lock:
            old = [v for v in self._voices if v.ident == ident]
            self._voices = [v for v in self._voices if v.ident != ident and not v.done]
            for voice in self._voices:
                voice.paused = True
        for voice in old:
            voice.close()

    def toggle(self, ident: str) -> bool:
        """▶ 按钮：没在放就放；在放就暂停；暂停着就接着放。"""
        voices = self._of(ident)
        if not voices:
            return self.play(ident)
        pause = not all(v.paused for v in voices)
        if not pause:                       # 接着放这一条：别的让出来
            with self._lock:
                for other in self._voices:
                    other.paused = True
        for voice in voices:
            voice.paused = pause
        return True

    def stop_all(self) -> None:
        with self._lock:
            voices, self._voices = self._voices, []
        for voice in voices:
            voice.close()

    @property
    def playing(self) -> bool:
        with self._lock:
            return any(not v.done for v in self._voices)

    def forget(self, ident: str) -> None:
        with self._lock:
            self._cache.pop(ident, None)
            self._gains.pop(ident, None)
