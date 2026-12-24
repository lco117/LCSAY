from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import model_move, turn_end
from lcsay.engine import Engine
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


def test_a_short_phrase_goes_by_silence_only():
    asked = []
    rolling, finals = _rolling(lambda pcm: asked.append(len(pcm)) or 0.1)
    rolling.cfg.hold_from_ms = 1000
    _play(rolling, VOICE, 10)                   # 320 ms
    _play(rolling, QUIET, 8)
    assert finals == ["你好世界"] and asked == []
    _play(rolling, VOICE, 40)                   # 1.28 秒
    _play(rolling, QUIET, 8)
    assert len(finals) == 1 and len(asked) == 1


class _Model:
    made = 0

    def __init__(self, _path) -> None:
        _Model.made += 1

    def probability(self, _pcm) -> float:
        return 0.9


@pytest.fixture
def model(monkeypatch):
    _Model.made = 0
    monkeypatch.setattr(turn_end, "installed", lambda: True)
    monkeypatch.setattr(turn_end, "TurnEndModel", _Model)
    return _Model


def test_both_channels_share_one_model_and_follow_their_own_switch(model):
    settings = Settings(caption_turn_wait_s=2.0, speaker_turn_wait_s=3.0)
    engine = Engine(lambda: settings)
    mic = engine._caption._rolling = SimpleNamespace(cfg=RollingConfig(), turn_end=None)
    speaker = engine._speaker_rolling = SimpleNamespace(cfg=RollingConfig(), turn_end=None)
    engine.reload_turn_end()
    assert mic.turn_end and speaker.turn_end and model.made == 1
    assert (mic.cfg.hold_ms, speaker.cfg.hold_ms) == (2000.0, 3000.0)
    settings.caption_turn_end = False
    engine.reload_turn_end()
    assert mic.turn_end is None and speaker.turn_end is not None
    engine._caption._rolling = SimpleNamespace(cfg=RollingConfig())     # Edge：由服务器断句
    settings.caption_turn_end = True
    engine.reload_turn_end()
    assert not hasattr(engine._caption._rolling, "turn_end")


@pytest.mark.parametrize("on", [True, False])
def test_microphone_captions_use_it_when_switched_on(model, on):
    settings = Settings(caption_turn_end=on)
    engine = Engine(lambda: settings)
    engine.asr = _Asr()
    caption = engine._caption
    caption.begin(deliver=False)
    try:
        rolling, until = caption._rolling, time.monotonic() + (5 if on else 0.2)
        while rolling.turn_end is None and time.monotonic() < until:    # 在后台读模型
            time.sleep(0.01)
        assert (rolling.turn_end is not None) == on
        assert (rolling.cfg.hold_ms, rolling.cfg.hold_from_ms) == (1500.0, 1000.0)
    finally:
        caption.end()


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
    assert Settings().caption_turn_end and Settings.from_dict({}).caption_turn_end
    assert Settings().caption_turn_wait_s == 1.5
    assert Settings.from_dict({"caption_turn_wait_s": 0}).caption_turn_wait_s == 0.5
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


def test_microphone_page_has_its_own_switch(qtbot, monkeypatch):
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.asr import AsrPage

    ready: list[int] = []
    monkeypatch.setattr(turn_end, "installed", lambda: bool(ready))
    monkeypatch.setattr(turn_end, "download", lambda _p=None, _c=None: ready.append(1))
    ctx = AppContext(Settings(caption_turn_end=False))
    page = AsrPage(ctx, next(p for p in PAGES if p.key == "asr"))
    qtbot.addWidget(page)
    rows, state = page.turn_wait_rows, page.turn_state
    assert rows and all(row.isHidden() for row in rows) and state.isHidden()
    page.turn_switch.setChecked(True)
    assert ctx.settings.caption_turn_end and not any(row.isHidden() for row in rows)
    qtbot.waitUntil(lambda: bool(ready) and not state.model.busy, timeout=3000)
    assert state.isHidden()                         # 装好了就不占地方
