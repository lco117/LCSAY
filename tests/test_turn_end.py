from __future__ import annotations

import numpy as np
import pytest

from lcsay import model_move, turn_end
from lcsay.settings import Settings
from lcsay.stream_asr import RollingConfig, RollingStreamASR

VOICE = np.full(512, 0.05, dtype=np.float32)
QUIET = np.zeros(512, dtype=np.float32)


class _Asr:
    def __init__(self) -> None:
        self.sizes: list[int] = []

    def try_transcribe(self, pcm):
        self.sizes.append(len(pcm))
        return type("R", (), {"text": "你好世界"})()


def _rolling(judge):
    rolling = RollingStreamASR(_Asr(), RollingConfig(
        live=False, step_ms=100, min_decode_ms=100, min_silence_ms=200, max_window_s=10))
    rolling.turn_end = judge
    finals: list[str] = []
    rolling.on_final = finals.append
    return rolling, finals


def _play(rolling, block, count):
    for _ in range(count):
        rolling.poll(block)


def test_finished_sentence_is_committed_at_once():
    rolling, finals = _rolling(lambda _pcm: 0.9)
    _play(rolling, VOICE, 10)
    _play(rolling, QUIET, 8)
    assert finals == ["你好世界"] and rolling.holds == 0


def test_unfinished_sentence_waits_and_joins_what_follows():
    asked = []
    rolling, finals = _rolling(lambda pcm: asked.append(len(pcm)) or 0.1)
    _play(rolling, VOICE, 10)
    _play(rolling, QUIET, 30)                   # 960 ms：早过了 200 ms，仍不定稿
    assert finals == [] and len(asked) == 1     # 一次停顿只问一次
    _play(rolling, VOICE, 10)
    rolling.turn_end = lambda _pcm: 0.9
    _play(rolling, QUIET, 8)
    assert finals == ["你好世界"] and rolling.holds == 1
    assert rolling.final_audio.size > 50 * 512  # 停顿前后是同一句


def test_wait_is_capped_and_the_silence_is_dropped():
    rolling, finals = _rolling(lambda _pcm: 0.1)
    _play(rolling, VOICE, 10)
    _play(rolling, QUIET, 45)
    assert finals == []
    _play(rolling, QUIET, 3)                    # 过了 1.5 秒
    assert finals == ["你好世界"]
    assert rolling.final_audio.size <= 10 * 512 + 0.25 * 16000


def test_longest_wait_is_adjustable():
    assert Settings().speaker_turn_wait_s == 1.5
    assert Settings.from_dict({"speaker_turn_wait_s": 99}).speaker_turn_wait_s == 5.0
    rolling, finals = _rolling(lambda _pcm: 0.1)
    rolling.cfg.hold_ms = 600
    _play(rolling, VOICE, 10)
    _play(rolling, QUIET, 20)                   # 640 ms
    assert finals == ["你好世界"]


def test_broken_model_falls_back_to_silence_only():
    def boom(_pcm):
        raise RuntimeError("x")

    rolling, finals = _rolling(boom)
    _play(rolling, VOICE, 10)
    _play(rolling, QUIET, 8)
    assert finals == ["你好世界"] and rolling.turn_end is None


@pytest.mark.parametrize("seconds", [0.3, 8.0, 12.0])
def test_features_shape_and_range(seconds):
    rng = np.random.default_rng(1)
    mel = turn_end.features(rng.normal(0, 0.05, int(seconds * 16000)).astype(np.float32))
    assert mel.shape == (80, 800) and mel.dtype == np.float32
    assert np.isfinite(mel).all() and mel.max() - mel.min() <= 2.0 + 1e-4


def test_features_locate_a_tone_and_keep_the_end_on_the_right():
    t = np.arange(16000) / 16000
    mel = turn_end.features((0.3 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32))
    assert mel[:, 750].argmax() == pytest.approx(27, abs=2)      # 1 kHz 在 Slaney 刻度的第 15 mel
    assert mel[:, 750].max() > mel[:, 100].max() + 1             # 前面 7 秒是补的零


def test_on_by_default_and_file_is_managed():
    assert Settings().speaker_turn_end and Settings.from_dict({}).speaker_turn_end
    turn_end.turn_dir().mkdir(parents=True, exist_ok=True)
    turn_end.model_path().write_bytes(b"x")
    try:
        assert not turn_end.installed()                          # 大小不对不算装好
        assert model_move.files("turn") == [turn_end.model_path()]
    finally:
        model_move.delete("turn")
    assert not turn_end.model_path().exists()


def test_switch_downloads_then_shows_state(qtbot, monkeypatch):
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.speaker import SpeakerPage

    ready = []
    monkeypatch.setattr(turn_end, "installed", lambda: bool(ready))
    monkeypatch.setattr(turn_end, "download", lambda _p=None, _c=None: ready.append(1))
    ctx = AppContext(Settings(speaker_turn_end=False))
    page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
    qtbot.addWidget(page)
    rows = page.turn_model
    assert rows.isHidden()
    ctx.settings.speaker_turn_end = True
    rows.switched(True)
    qtbot.waitUntil(lambda: not rows.model.busy, timeout=3000)
    assert ready and not rows.isHidden() and not rows.download_btn.isEnabled()
