"""几个人同时说话时按方向分开。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from lcsay.audio import StreamResampler
from lcsay.audio_loop import chunk_stream, downmix
from lcsay.stream_asr import RollingConfig, RollingStreamASR, only_sounds
from lcsay.voice_split import StereoTap, Voice, clearly_two, split_voices

RATE = 16000


def _speech(seed: int, seconds: float = 4.0) -> np.ndarray:
    """像人声的噪声：各频率一起响一起停。"""
    rng = np.random.default_rng(seed)
    size = int(seconds * RATE)
    steps = np.repeat(rng.random(int(seconds * 8)) > 0.45, RATE // 8)[:size]
    spec = np.fft.rfft(rng.standard_normal(size))
    hz = np.fft.rfftfreq(size, 1 / RATE)
    voice = np.fft.irfft(spec / (1 + (hz / 600) ** 2) ** 0.5, size)
    return (voice * steps * 0.1).astype(np.float32)


def _placed(mono: np.ndarray, pan: float, delay: int) -> np.ndarray:
    """放到某个方向：两耳一响一轻，还差几个采样点。"""
    return np.stack([mono * (1 - pan), np.roll(mono, delay) * (1 + pan)], axis=1)


def _like(a: np.ndarray, b: np.ndarray) -> float:
    return float(abs(np.dot(a, b)) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def test_two_directions_come_apart():
    left, right = _speech(1), _speech(2)
    mixed = _placed(left, -0.4, 5) + _placed(right, 0.4, -5)
    voices = split_voices(mixed)
    assert [voice.pan < 0 for voice in voices] == [True, False]
    for voice, own, other in ((voices[0], left, right), (voices[1], right, left)):
        own_heard = _placed(own, voice.pan, 5 if voice.pan < 0 else -5).mean(axis=1)
        assert _like(voice.audio, own_heard) > 0.85
        assert _like(voice.audio, other) < 0.3


def test_only_loud_and_far_apart_voices_speak_for_themselves():
    loud, soft = np.full(8000, 0.1, np.float32), np.full(8000, 0.01, np.float32)
    assert clearly_two([Voice(-0.2, loud), Voice(0.1, loud)])
    assert not clearly_two([Voice(-0.2, loud), Voice(0.1, soft)])
    assert not clearly_two([Voice(0.0, loud), Voice(0.1, loud)])
    assert not clearly_two([])


def test_one_person_is_not_cut_in_half():
    alone = _placed(_speech(1), -0.3, 4)
    echo = _placed(np.roll(_speech(1), 200) * 0.6, 0.3, -4)     # 墙上弹回来的，方向不同
    noise = np.random.default_rng(5).standard_normal(alone.shape).astype(np.float32) * 1e-4
    assert split_voices(alone + noise) == []
    assert split_voices(alone + echo + noise) == []


def test_two_quiet_directions_far_from_the_middle_come_apart():
    """两个人都在同一侧：不先估方向，几轮之内拆不开。"""
    near, far = _speech(3), _speech(4)
    voices = split_voices(_placed(near, 0.15, 2) + _placed(far, 0.6, -3) * 0.5)
    assert len(voices) == 2 and 0 < voices[0].pan < voices[1].pan


def test_too_short_or_silent_is_left_alone():
    assert split_voices(np.zeros((4000, 2), np.float32)) == []
    assert split_voices(np.zeros((RATE * 2, 2), np.float32)) == []


def test_tap_finds_the_two_channels_of_what_was_recognized():
    rng = np.random.default_rng(3)
    raw = rng.standard_normal((48000 * 3, 2)).astype(np.float32) * 0.1
    tap, resampler, rest, chunks = StereoTap(), StreamResampler(48000, RATE), np.zeros(0), []
    for at in range(0, len(raw), 480):
        packet = raw[at:at + 480].reshape(-1)
        tap.feed(packet, 2, 48000)
        got, rest = chunk_stream(resampler.process(downmix(packet, 2)), rest, 1024)
        chunks += got
    pause = np.zeros(1024, np.float32)              # 中间补进来的静音也要对得上
    heard = np.concatenate([*chunks[5:12], pause, *chunks[12:20]])
    stereo = tap.stereo_of(heard)
    assert stereo is not None
    assert np.allclose(stereo.mean(axis=1), heard, atol=1e-6)
    whole = StreamResampler(48000, RATE).process(raw[:, 0])
    assert np.allclose(stereo[:7 * 1024, 0], whole[5 * 1024:12 * 1024], atol=1e-5)
    assert tap.stereo_of(rng.standard_normal(8000).astype(np.float32)) is None


def _rolling(texts, voices):
    """`texts`：各段音频认出的字，按音频的第一个采样点查。"""
    asr = SimpleNamespace(transcribe=lambda audio: SimpleNamespace(
        text=texts[round(float(audio[0]), 1)]))
    rolling = RollingStreamASR(asr, RollingConfig(live=False))
    rolling.split = lambda _audio: voices
    out = []
    rolling.on_final = lambda text: out.append((text, rolling.final_pan, rolling.final_more))
    rolling._ring, rolling._ring_samples = [np.full(8000, 0.9, np.float32)], 8000
    rolling._hyp = texts[0.9]
    rolling._finalize()
    return out


def _voices():
    late = np.full(8000, 0.2, np.float32)
    late[1:6000] = 0.0
    return [Voice(-0.4, late), Voice(0.4, np.full(8000, 0.1, np.float32))]


def test_two_people_become_two_lines_first_speaker_first():
    texts = {0.9: "今天天气很好", 0.2: "我想去吃饭了", 0.1: "今天天气真不错"}
    voices = _voices()                              # 左边那位晚开口
    assert _rolling(texts, voices) == [("今天天气真不错", 0.4, True),
                                       ("我想去吃饭了", -0.4, False)]


def test_same_words_on_both_sides_stay_one_line():
    texts = {0.9: "今天天气很好", 0.2: "今天天气很好", 0.1: "今天天气很好呀"}
    assert _rolling(texts, _voices()) == [("今天天气很好", None, False)]


def test_an_empty_or_shrunken_split_stays_one_line():
    whole = "今天天气很好我们一起出去玩吧怎么样"
    assert _rolling({0.9: whole, 0.2: "", 0.1: "今天"}, _voices()) == [(whole, None, False)]
    assert _rolling({0.9: whole, 0.2: "嗯嗯", 0.1: "今天"}, _voices()) == [(whole, None, False)]
    assert _rolling({0.9: whole}, []) == [(whole, None, False)]


def test_one_sentence_cut_in_half_or_going_in_circles_stays_one_line():
    whole = "主要是上大学那时候电脑太差了"
    assert _rolling({0.9: whole, 0.2: "主要是上大学那时候", 0.1: "电脑太差了"},
                    _voices()) == [(whole, None, False)]
    assert _rolling({0.9: whole, 0.2: "还有还有还有还有还有还有", 0.1: "电脑太差了"},
                    _voices()) == [(whole, None, False)]


@pytest.mark.parametrize("gains", [(1.0, 1.0), (1.0, 0.4), (1.0, 0.0)])
@pytest.mark.filterwarnings("error")
def test_one_channel_copied_to_both_ears_is_never_split(gains):
    sound = np.random.default_rng(0).normal(0, 0.1, 16000 * 5)
    assert split_voices(np.stack([sound * gain for gain in gains], axis=1).astype(np.float32)) == []


def test_uh_huh_from_the_other_side_is_left_out():
    whole = "今天天气很好我们出去玩吧啊啊"
    voices = _voices()
    for sound in ("哦哦啊啊", "Uh-huh, ohh.", "ははは"):
        texts = {0.9: whole, 0.2: sound, 0.1: "今天天气很好我们出去玩吧"}
        assert _rolling(texts, voices) == [("今天天气很好我们出去玩吧", 0.4, False)]
    assert not any(map(only_sounds, ("啊，对", "He", "好", "", "8", "oh no", "はい")))
