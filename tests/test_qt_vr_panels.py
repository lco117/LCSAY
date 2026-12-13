"""VR 里的扬声器字幕板与框选翻译：复用 test_vr 的假 SteamVR 后端。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from test_vr import HEAD, FakeBackend, FakeUploader

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.vr import ocr as vr_ocr
from lcsay.ui.vr import speaker as vr_speaker

RIGHT_HAND = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 1.5], [0.0, 0.0, 1.0, 0.0]]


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
    context = AppContext(Settings(ui_lang="zh"))
    context.engine = SimpleNamespace(router=Router(), ocr_once=boom, feed_sentence=boom,
                                     record_channel_display=boom)
    signal = SimpleNamespace(connect=lambda _s: None, disconnect=lambda _s: None)
    context.speaker = SimpleNamespace(active=lambda: True, listening_changed=signal,
                                      pin_requested=signal)
    yield context
    context._save_timer.stop()
    set_language(previous)


# ---------------------------------------------------------------- 扬声器字幕板
@pytest.mark.parametrize("view", ["window", "subtitle"])
@pytest.mark.parametrize("mode", ["head", "body", "world", "wrist"])
def test_speaker_panel_modes_and_drag(qtbot, ctx, view, mode):
    ctx.settings.speaker_view = view
    ctx.settings.vr_speaker_mode = mode
    now = [100.0]
    panel = vr_speaker.VrSpeakerPanel(ctx, lambda *_a: None, clock=lambda: now[0])
    panel.step()                                            # 没连上
    backend = FakeBackend()
    backend.hands = {"left": RIGHT_HAND, "right": RIGHT_HAND}
    backend.aims = {"left": RIGHT_HAND, "right": RIGHT_HAND}
    panel.attach(backend)

    def step(times=3):
        for _ in range(times):
            now[0] += 0.5
            panel.step()

    ctx.bridge.engine_event.emit("speaker_source", {"text": "hello", "line": 1})
    panel._on_pin_text("译文", {"line": 1})
    ctx.bridge.engine_event.emit("speaker_caption", {"stable": "a", "tentative": "b"})
    panel._on_listening(False)
    panel._on_listening(True)
    step()
    backend.open = True
    for hand_event in ("down", "up", "down"):
        backend.pending = [(hand_event,)]
        step(1)
    step(2)
    backend.open = False
    step(1)
    if mode == "body":
        turned = [[0.0, 0.0, 1.0, 0.0], [0.0, 1.0, 0.0, 1.7], [-1.0, 0.0, 0.0, 0.0]]
        backend.poses = lambda: (turned, backend.hands)
        step(8)
    panel.recenter()
    step(1)
    panel.reset_pose()
    step(1)
    backend.poses = lambda: (None, backend.hands)
    backend.hand_matrices = lambda: {}
    panel.recenter()
    step(2)
    ctx.settings.speaker_view = "window" if view == "subtitle" else "subtitle"
    panel.apply()
    ctx.settings.vr_speaker_mode = "off"
    panel.apply()
    step(1)
    panel.detach()
    panel.close()


def test_speaker_panel_failures(ctx, monkeypatch):
    ctx.settings.vr_speaker_mode = "head"
    ctx.settings.speaker_view = "window"
    ctx.speaker.active = boom
    ctx.engine.router.broken = True
    panel = vr_speaker.VrSpeakerPanel(ctx, lambda *_a: None)
    assert not panel.listening
    panel.apply()
    panel._registered = True
    panel._unregister()
    monkeypatch.setattr(vr_speaker, "PinWindow", boom)
    panel._drop_window()
    panel.apply()
    assert panel.window is None
    panel.close()


# ---------------------------------------------------------------- 框选翻译
def aim(x, y):
    """从头的位置指向前方偏 (x, y) 的手柄位姿。"""
    return [[1.0, 0.0, 0.0, x], [0.0, 1.0, 0.0, HEAD[1][3] + y], [0.0, 0.0, 1.0, 0.0]]


@pytest.mark.parametrize("view", ["overlay", "panel"])
def test_vr_ocr_flow(qtbot, ctx, monkeypatch, view):
    monkeypatch.setattr(vr_ocr, "threading", SimpleNamespace(Thread=Inline))
    copied: list = []
    monkeypatch.setattr(vr_ocr, "set_clipboard", lambda t: copied.append(t) or True,
                        raising=False)
    ctx.settings.vr_ocr_view = view
    ctx.settings.ocr_clipboard = True
    now = [100.0]
    flow = vr_ocr.VrOcr(ctx, lambda *_a: None, clock=lambda: now[0])
    flow.begin("right")
    flow.step({})
    backend = FakeBackend()
    uploader = FakeUploader()
    flow.attach(backend, uploader)
    found = [{"text": "Start game", "x": 2, "y": 2, "w": 80, "h": 14},
             {"text": "Options", "x": 2, "y": 20, "w": 60, "h": 14}]
    ctx.engine.ocr_once = lambda *_a, **_k: {"ok": True, "text": "Start game\nOptions",
                                             "blocks": found, "ms": 5}
    ctx.engine.feed_sentence = lambda *_a, **_k: None
    ctx.engine.record_channel_display = lambda *_a: None

    def step(triggers=None, seconds=0.2):
        now[0] += seconds
        flow.step(triggers or {"left": False, "right": False})

    def select():
        flow.begin("right")
        backend.aims = {"left": aim(-0.3, 0.2), "right": aim(-0.3, 0.2)}
        step()
        step({"right": True})
        backend.aims = {"left": aim(0.3, -0.2), "right": aim(0.3, -0.2)}
        step({"right": True})
        step()
        for _ in range(4):
            step()

    select()
    assert flow.state != vr_ocr.PICKING
    process_events()
    flow._on_pin_text("开始游戏", {"token": f"vr{flow.token}:0"})
    flow._on_pin_text("x", {"token": "desk"})
    flow._on_event("vr_ocr_pin", {"text": "开始游戏",
                                  "meta": {"vr": flow.token, "vr_index": 0}})
    process_events()
    for x, y in ((0.0, 0.0), (0.0, -0.5), (0.1, -0.4), (-0.1, -0.4), (5.0, 5.0)):
        backend.aims = {"left": aim(x, y), "right": aim(x, y)}
        step()
        step({"right": True})
        step()
        if flow.state == vr_ocr.IDLE:
            select()
            process_events()
    ctx.settings.vr_ocr_view = "panel" if view == "overlay" else "overlay"
    step()
    ctx.settings.vr_ocr_panel_follow = not ctx.settings.vr_ocr_panel_follow
    step()
    step(seconds=10_000)
    for result in ({"ok": False, "error": "no"}, {"ok": True, "text": "", "blocks": []}):
        ctx.engine.ocr_once = lambda *_a, result=result, **_k: result
        flow._reset()
        select()
        process_events()
        step(seconds=10_000)
    ctx.engine.ocr_once = boom
    flow._reset()
    select()
    process_events()
    flow.begin("right")
    flow.begin("right")
    backend.poses = lambda: (None, {})
    flow._reset()
    flow.begin("right")
    assert flow.state == vr_ocr.IDLE
    ctx.engine.router.broken = True
    flow._registered = False
    flow._register()
    flow.detach()
    flow.close()


def process_events():
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()


def test_vr_ocr_drawing_helpers(qtbot):
    frame = np.full((100, 200, 3), 30, np.uint8)
    frame[20:40, 20:120] = 230
    blocks = vr_ocr.layout_blocks([{"text": "a", "x": 20, "y": 20, "w": 100, "h": 20},
                                   {"text": " ", "x": 0, "y": 0, "w": 1, "h": 1}], 200, 100)
    assert blocks
    background, ink = vr_ocr.block_colors(frame, blocks[0])
    assert background != ink
    assert not vr_ocr.paint_result(blocks, 200, 100).isNull()
    assert not vr_ocr.paint_list(blocks).isNull()
    for hover in ("", "switch", "close"):
        assert not vr_ocr.paint_tool("切换", "关闭", hover).isNull()
    assert vr_ocr._rect((0.9, 0.9), (0.1, 0.1), 100, 100)
