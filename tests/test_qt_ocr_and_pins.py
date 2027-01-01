"""框选识别的结果分发、扬声器小窗控制器、声纹切段。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRect

from lcsay import voiceprint
from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import ocr_flow, pins
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.ocr_select import Selection


def boom(*_a, **_k):
    raise RuntimeError("boom")


class Inline:
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class Router:
    broken = False

    def register(self, *_a):
        if self.broken:
            raise RuntimeError

    def unregister(self, *_a):
        if self.broken:
            raise RuntimeError


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(ui_lang="zh", ocr_enabled=True))
    context.engine = SimpleNamespace(
        router=Router(), ocr_once=boom, feed_sentence=boom, record_channel_display=boom,
        speaker_active=lambda: False, asr=None)
    context.session = SimpleNamespace(add=lambda _d: None)
    ensure_controllers(context)
    yield context
    context._save_timer.stop()
    set_language(previous)


def area(y=10):
    return Selection((0, 0, 100, 40), QRect(0, y, 100, 40))


# ---------------------------------------------------------------- 框选识别
def test_ocr_controller_results(qtbot, ctx, monkeypatch):
    monkeypatch.setattr(ocr_flow, "threading", SimpleNamespace(Thread=Inline))
    copied: list = []
    monkeypatch.setattr(ocr_flow, "set_clipboard", lambda t: copied.append(t) or True)
    control = ocr_flow.OcrController(ctx)
    said: list = []
    ctx.status.connect(said.append)
    for result in ({"ok": False, "error": "no"}, {"ok": True, "text": " ", "ms": 3},
                   {"ok": True, "text": "a\nb", "ms": 3}):
        ctx.engine.ocr_once = lambda *_a, result=result, **_k: result
        control.run_once(area())
    ctx.engine.ocr_once = boom
    control.run_once(area(5000))
    ctx.settings.ocr_clipboard, ctx.settings.ocr_clipboard_mode = True, "source"
    control._on_text({"text": "x", "ms": 1})
    ctx.settings.ocr_translate = False
    control._on_text({"text": "y", "ms": 1})
    ctx.settings.ocr_clipboard_mode = "translation"
    control._waiting = 1
    control._on_event("ocr_pin_append", {"text": "译", "meta": {}})
    control._on_event("ocr_pin_append", {"text": "旧", "meta": {"token": -5}})
    assert "译" in copied and "x" in copied

    ctx.settings.ocr_pin_fixed = True
    ctx.settings.ocr_pin_x = -1
    control.run_once(area())
    control.run_once(area())
    control._on_moved(30, 40)
    assert ctx.settings.ocr_pin_x == 30

    ctx.settings.ocr_auto_close = False
    control._arm()
    control._tick_expiry()
    ctx.settings.ocr_auto_close, ctx.settings.ocr_auto_close_s = True, 3
    control.window.frameGeometry = lambda: QRect(-20000, -20000, 1, 1)
    control._arm()
    for _ in range(2000):
        if control.window is None:
            break
        control._tick_expiry()
    assert control.window is None
    control._tick_expiry()

    control.run_once(area())
    control.window.frameGeometry = lambda: QRect(-30000, -30000, 60000, 60000)
    control._tick_expiry()
    control._on_theme(ctx.tokens)
    control._on_pin_text("t", {})
    control._on_closed()
    control.run_once(area())
    control._on_event("ocr_disabled", None)
    assert control.window is None

    ctx.engine.router.broken = True
    control._registered = False
    control.run_once(area())
    control._registered = True
    control._unregister()
    monkeypatch.setattr(control, "pick", boom)
    control._on_event("pick_ocr_region", None)
    assert any("boom" in s for s in said)
    monkeypatch.undo()
    monkeypatch.setattr(ocr_flow, "PinWindow", boom)
    control.run_once(area())
    assert control.window is None
    ctx.engine = None
    control.run_once(area())
    control.close()
    control.close()
    control._on_event("ocr_disabled", None)


def test_ocr_pick_guard(ctx, monkeypatch):
    started: list = []
    monkeypatch.setattr(ocr_flow.screen, "CAN_GRAB", True)
    monkeypatch.setattr(ocr_flow, "RegionPicker", lambda cb, **_kw: SimpleNamespace(
        active=True, start=lambda: started.append(1), cancel=lambda: started.append("x")))
    control = ocr_flow.OcrController(ctx)
    ctx.settings.ocr_enabled = False
    control.pick()
    ctx.settings.ocr_enabled = True
    control.pick()
    control.pick()
    control.close()
    assert started == [1, "x"]


# ---------------------------------------------------------------- 扬声器小窗
def test_feed_pin_events():
    seen: list = []

    class Window:
        def __getattr__(self, name):
            return lambda *a, **kw: seen.append(name)

    window = Window()
    assert not pins.feed_pin(window, "published", {"channel": "mic"})
    assert pins.feed_pin(window, "published", {"channel": "mic", "window": {}}, mine=True)
    for name, data in (("pin_append", {"text": "t"}), ("speaker_label", {"number": 2}),
                       ("speaker_source", {"text": "s"}),
                       ("speaker_caption", {"final": True, "stable": "a"}),
                       ("speaker_caption", {"tentative": "b"}),
                       ("partial_translation", {"channel": "speaker", "dst": "d"})):
        assert pins.feed_pin(window, name, data)
    assert not pins.feed_pin(window, "other", None)
    assert pins.on_screen(10**7, 10**7)[0] < 10**6


def test_speaker_pin_controller(qtbot, ctx, monkeypatch):
    ctx.settings.speaker_view = "window"
    control = pins.SpeakerPinController(ctx)
    control.sync()                                          # 没在听：不弹
    ctx.settings.speaker_pin = False
    control.open()
    assert ctx.settings.speaker_pin and control.window is not None
    control.open()
    control._on_pin_text("译", {})
    control._on_mine(True)
    control._on_setting("speaker_show_mic")
    control._on_listening(True)
    control._on_listening(False)
    control._on_theme(ctx.tokens)
    control._on_moved(5, 6)
    control._on_style_change(control.window.pin_style)
    ctx.settings.speaker_pin_font_size = 20
    control.sync()
    control.hide()
    monkeypatch.setattr(ctx.speaker, "active", lambda: True)
    control.sync()
    ctx.settings.speaker_pin = False
    control.sync()
    ctx.settings.speaker_view = "subtitle"
    control.open()
    control.sync()
    ctx.settings.speaker_view = "window"
    ctx.settings.speaker_pin = True
    ctx.engine.router.broken = True
    control.open()
    control._registered = True
    control._unregister()
    monkeypatch.setattr(ctx.speaker, "close_window", lambda: None)
    control._on_closed()
    monkeypatch.setattr(pins, "PinWindow", boom)
    control.open()
    assert control.window is None
    control.close()


# ---------------------------------------------------------------- 声纹
def test_voiceprint_runs_and_models(monkeypatch):
    step = voiceprint.SEG_STEP
    classes = np.array([1] * 60 + [0] * 4 + [1] * 30 + [2] * 60 + [4] * 60 + [0] * 90)
    found = voiceprint.runs(classes, np.arange(len(classes)) * step, len(classes) * step)
    assert [kind for _a, _b, kind in found][-1] == "overlap"

    class Session:
        def __init__(self, path, *_a, **_k):
            self.seg = "seg" in str(path)

        def run(self, _out, feed):
            if not self.seg:
                return [np.ones((1, 4), np.float32)]
            frames = np.zeros((1, 589, 7), np.float32)
            frames[0, :400, 1] = 1.0
            frames[0, 400:, 4] = 1.0
            return [frames]

    class Vad:
        def __init__(self, _path):
            pass

        def reset(self):
            pass

        def probability(self, block):
            return 0.9 if block.any() else 0.0

    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(
        SessionOptions=lambda: SimpleNamespace(), InferenceSession=Session))
    monkeypatch.setattr(voiceprint, "SileroVadModel", Vad)
    models = voiceprint.VoiceModels("embed.onnx", "seg.onnx")
    speech = (np.random.default_rng(1).standard_normal(voiceprint.RATE * 12) * 0.1).astype(
        np.float32)
    assert models.voiced(speech[:10]).size == 0
    assert models.voiced(speech).size > 0
    assert models.embed(speech).shape == (4,)
    assert models.consistent(speech[:voiceprint.RATE]) and models.consistent(speech)
    assert models.crowding(speech)[0] >= 0
    assert models.crowding(np.zeros(0, np.float32)) == (0.0, 0.0)
    for piece in (speech, speech[:voiceprint.RATE // 4], np.zeros(16000, np.float32)):
        for loose in (False, True):
            models.analyse(piece, loose)
            models.piece(piece, loose)
    assert models.split(speech) and models.split(speech, should_stop=lambda: True) == []
