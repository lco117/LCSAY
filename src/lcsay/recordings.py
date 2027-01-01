"""每句录音的存法：压缩成什么格式、怎么读回来。

都是 16 kHz 单声道。声纹的试听片段（`voices/`）不走这里，一直是 WAV。
编解码用 libsndfile（soundfile 包）；它用不了时退回 WAV，录音不丢。
"""

from __future__ import annotations

import io
import logging
import os
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger("history")

RATE = 16000


@dataclass(frozen=True)
class Format:
    key: str
    label: str
    suffix: str
    #: 说话的声音满一小时约多少 MB（真实录音上量的；FLAC 随内容在 44～53 之间）
    mb_per_hour: float
    container: str = ""
    codec: str = ""
    #: libsndfile 的 0～1 压缩程度。低码率 MP3 必须用平均码率：固定码率的帧太小，放不下
    #: 记长度的头，解出来会多一截、整体晚 69 毫秒，多人句按采样点分段回放就错位了
    level: float | None = None


FORMATS = {f.key: f for f in (
    Format("opus-16", "Opus 16k", ".ogg", 7.2, "OGG", "OPUS", 0.96),
    Format("opus-24", "Opus 24k", ".ogg", 10.6, "OGG", "OPUS", 0.92),
    Format("opus-32", "Opus 32k", ".ogg", 14.4, "OGG", "OPUS", 0.875),
    Format("mp3-16", "MP3 16k", ".mp3", 7.6, "MP3", "MPEG_LAYER_III", 0.95),
    Format("mp3-24", "MP3 24k", ".mp3", 11, "MP3", "MPEG_LAYER_III", 0.90),
    Format("mp3-32", "MP3 32k", ".mp3", 14.2, "MP3", "MPEG_LAYER_III", 0.85),
    Format("mp3-48", "MP3 48k", ".mp3", 21, "MP3", "MPEG_LAYER_III", 0.74),
    Format("flac", "FLAC", ".flac", 50, "FLAC", "PCM_16"),
    Format("wav", "WAV", ".wav", 115),
)}
#: 默认 Opus 而不是 MP3：差不多大，但压过之后声纹几乎不变（实测和原声的相似度中位数
#: 0.95 对 0.75）。重新识别说话人、手动标人都是拿存下来的录音算声纹
DEFAULT = "opus-24"
SUFFIXES = (".wav", ".flac", ".mp3", ".ogg")
_CONTAINERS = {f.suffix: f.container for f in FORMATS.values() if f.container}


def sources(key: str) -> tuple[str, ...]:
    """压成这种格式时，哪些后缀的旧录音值得转。有损的不再转第二遍：音质更差，也省不了多少。"""
    if key == "wav":
        return ()
    return (".wav",) if key == "flac" else (".wav", ".flac")


def to_int16(pcm: np.ndarray) -> np.ndarray:
    return (np.clip(pcm, -1.0, 1.0) * 32767).astype(np.int16)


def encode(samples: np.ndarray, key: str) -> bytes:
    """int16 采样 → 文件内容。"""
    fmt = FORMATS[key]
    out = io.BytesIO()
    if not fmt.container:
        with wave.open(out, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(samples.tobytes())
        return out.getvalue()
    import soundfile

    extra: dict[str, Any] = {} if fmt.level is None else {"compression_level": fmt.level}
    if fmt.container == "MP3":
        extra["bitrate_mode"] = "AVERAGE"
    soundfile.write(out, samples, RATE, format=fmt.container, subtype=fmt.codec, **extra)
    return out.getvalue()


def decode(data: bytes, suffix: str) -> np.ndarray:
    """文件内容 → int16 采样。读不了一律抛 OSError。"""
    try:
        if suffix == ".wav":
            with wave.open(io.BytesIO(data), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, RATE):
                    raise OSError("录音不是 16 kHz 单声道 16-bit")
                return np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
        import soundfile

        samples, rate = soundfile.read(io.BytesIO(data), dtype="int16")
    except (wave.Error, EOFError, RuntimeError, ValueError, ImportError) as exc:
        raise OSError(f"录音读不了：{exc}") from exc
    if rate != RATE or samples.ndim != 1:
        raise OSError("录音不是 16 kHz 单声道")
    return samples


def read(path: Path) -> np.ndarray:
    """录音文件 → float32 采样。"""
    return decode(path.read_bytes(), path.suffix.lower()).astype(np.float32) / 32768.0


def acceptable(data: bytes, suffix: str, max_bytes: int) -> bool:
    """别人给的包里的录音能不能收：格式对得上后缀，解开也不会大得离谱。"""
    if suffix == ".wav":
        try:
            decode(data, suffix)
        except OSError:
            return False
        return True
    try:
        import soundfile

        info = soundfile.info(io.BytesIO(data))
    except (RuntimeError, ValueError, OSError, ImportError):
        return False
    return (info.format == _CONTAINERS.get(suffix) and info.channels == 1
            and info.samplerate == RATE and 0 < info.frames * 2 <= max_bytes)


def write(path: Path, data: bytes) -> None:
    """先写临时文件、落盘了再改名：半截的文件不会顶着正式的名字。"""
    part = path.with_name(path.name + ".part")
    try:
        with open(part, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def save(folder: Path, stem: str, pcm: np.ndarray, key: str) -> Path:
    """存一句新录音，返回写成的文件。压缩失败就存 WAV。"""
    samples = to_int16(pcm)
    fmt = FORMATS.get(key) or FORMATS[DEFAULT]
    try:
        data = encode(samples, fmt.key)
    except (RuntimeError, ValueError, OSError, ImportError) as exc:
        log.warning("录音压缩成 %s 失败，这句存成 WAV：%s", fmt.label, exc)
        fmt = FORMATS["wav"]
        data = encode(samples, fmt.key)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (stem + fmt.suffix)
    path.write_bytes(data)
    return path


def same_sound(before: np.ndarray, after: np.ndarray, exact: bool) -> bool:
    """删原文件之前核对：长度一样，听起来还是那一句。"""
    if len(before) != len(after):
        return False
    if exact:
        return bool(np.array_equal(before, after))
    a, b = before.astype(np.float64), after.astype(np.float64)
    loud = float(np.sqrt(np.mean(a * a))) if len(a) else 0.0
    if loud < 30:                                 # 几乎没声音，压完剩什么都正常
        return float(np.sqrt(np.mean(b * b))) < 100 if len(b) else True
    return float(a @ b) > 0.7 * float(np.linalg.norm(a) * np.linalg.norm(b))
