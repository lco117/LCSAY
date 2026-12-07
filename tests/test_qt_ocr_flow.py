"""图像识别（一次性）：框选覆盖层、识别结果进小窗、译文按令牌配对。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRect, Qt

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.ocr_flow import OcrController
from lcsay.ui.ocr_select import RegionPicker, Selection, Snapshot


class FakeRouter:
    def __init__(self) -> None:
        self.routes: dict[str, object] = {}

    def register(self, name, callback) -> None:
        self.routes[name] = callback

    def unregister(self, name, callback) -> None:
        self.routes.pop(name, None)


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh", ocr_enabled=True))
    fed: list[tuple] = []
    context.engine = SimpleNamespace(
        router=FakeRouter(),
        ocr_once=lambda box, frame=None: {"ok": True, "text": "Start\nOptions", "ms": 42},
        feed_sentence=lambda line, _x, channel, meta: fed.append((line, channel, meta)),
        record_channel_display=lambda *_a: None,
        speaker_active=lambda: False,
        asr=None,
    )
    context.fed = fed
    ensure_controllers(context)
    yield context
    set_language(previous)


def _selection() -> Selection:
    return Selection(physical=(100, 100, 400, 200), logical=QRect(100, 100, 300, 100))


def test_once_shows_source_then_pairs_translation(qtbot, ctx):
    flow = OcrController(ctx)
    try:
        flow.run_once(_selection())
        assert flow.window is not None
        qtbot.waitUntil(lambda: len(flow.window.rows) == 2, timeout=3000)
        assert [line for line, *_ in ctx.fed] == ["Start", "Options"]
        assert ctx.last_ocr_result == "上次识别：2 行 · 42 ms"
        token = flow.token
        ctx.bridge.engine_event.emit("ocr_pin_append",
                                     {"text": "选项", "meta": {"src": "Options", "token": token}})
        ctx.bridge.engine_event.emit("ocr_pin_append",
                                     {"text": "旧的", "meta": {"src": "Start", "token": token - 1}})
        rows = flow.window.rows
        assert [(r.src, r.dst) for r in rows] == [("Start", ""), ("Options", "选项")]
        assert flow.window.copy_text().splitlines() == ["Start", "Options", "选项"]
    finally:
        flow.close()


def test_new_selection_replaces_window_and_ignores_stale_results(qtbot, ctx):
    flow = OcrController(ctx)
    try:
        flow.run_once(_selection())
        first = flow.window
        stale = flow.token
        flow.run_once(_selection())
        assert flow.window is not first and flow.token == stale + 1
        ctx.bridge.engine_event.emit("ocr_empty", {"ms": 5, "token": stale})
        assert all(r.kind != "note" for r in flow.window.rows)
    finally:
        flow.close()


def test_pick_requires_enabled(qtbot, ctx):
    seen: list[str] = []
    ctx.status.connect(seen.append)
    ctx.settings.ocr_enabled = False
    flow = OcrController(ctx)
    try:
        ctx.bridge.engine_event.emit("pick_ocr_region", {})
        assert flow.picker is None
        assert any("屏幕翻译没启用" in text for text in seen)
    finally:
        flow.close()


def test_picker_drag_and_click_cancel(qtbot):
    done: list[Selection] = []
    cancelled: list[bool] = []
    picker = RegionPicker(done.append, lambda: cancelled.append(True))
    picker.start()
    layer = picker.layers[0]
    qtbot.mouseClick(layer, Qt.MouseButton.LeftButton, pos=QPoint(50, 50))
    assert cancelled == [True] and not picker.active          # 只点了一下：当取消
    picker = RegionPicker(done.append)
    picker.start()
    layer = picker.layers[0]
    qtbot.mousePress(layer, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
    qtbot.mouseMove(layer, QPoint(240, 140))
    qtbot.mouseRelease(layer, Qt.MouseButton.LeftButton, pos=QPoint(240, 140))
    assert len(done) == 1
    origin = layer.geometry().topLeft()
    assert done[0].logical == QRect(origin + QPoint(40, 40), origin + QPoint(240, 140))
    assert not picker.active


def test_snapshot_crop_uses_virtual_screen_origin():
    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    frame[10:30, 20:60] = 255
    shot = Snapshot(frame, left=-100, top=-50)               # 左上方有副屏
    crop = shot.crop((-80, -40, -40, -20))
    assert crop.shape == (20, 40, 3) and crop.min() == 255
    assert shot.crop((90, 40, 500, 500)).shape == (10, 10, 3)   # 出界部分夹掉
    assert shot.crop((500, 500, 600, 600)) is None


def test_picker_freezes_screen_and_hands_over_pixels(qtbot, monkeypatch):
    frame = np.full((600, 800, 3), 7, dtype=np.uint8)
    shot = Snapshot(frame, 0, 0)
    monkeypatch.setattr(Snapshot, "take", classmethod(lambda cls: shot))
    points = iter([(40, 40), (240, 140)])
    monkeypatch.setattr("lcsay.ui.ocr_select.cursor_physical", lambda *_a: next(points))
    done: list[Selection] = []
    picker = RegionPicker(done.append)
    picker.start()
    layer = picker.layers[0]
    qtbot.mousePress(layer, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
    qtbot.mouseRelease(layer, Qt.MouseButton.LeftButton, pos=QPoint(240, 140))
    assert done[0].frame.shape == (100, 200, 3)
    assert picker.shot is None


def _moved_selection(left: int, top: int) -> Selection:
    return Selection(physical=(left, top, left + 300, top + 100),
                     logical=QRect(left, top, 300, 100))


def test_window_follows_selection_by_default(qtbot, ctx):
    assert ctx.settings.ocr_pin_fixed is False
    flow = OcrController(ctx)
    try:
        flow.run_once(_moved_selection(100, 100))
        first = (flow.window.x(), flow.window.y())
        flow.run_once(_moved_selection(300, 250))
        assert (flow.window.x(), flow.window.y()) != first
        assert ctx.settings.ocr_pin_x == -1            # 没开固定：什么也不记
    finally:
        flow.close()


def test_fixed_window_stays_put_and_remembers_drag(qtbot, ctx):
    ctx.settings.ocr_pin_fixed = True
    flow = OcrController(ctx)
    try:
        flow.run_once(_moved_selection(100, 100))
        first = (flow.window.x(), flow.window.y())
        assert (ctx.settings.ocr_pin_x, ctx.settings.ocr_pin_y) == first   # 第一次的位置被记下
        flow.run_once(_moved_selection(300, 250))
        assert (flow.window.x(), flow.window.y()) == first                 # 之后不再跟选区
        flow._on_moved(60, 70)                                             # 用户拖了窗口
        flow.run_once(_moved_selection(500, 400))
        assert (flow.window.x(), flow.window.y()) == (60, 70)
    finally:
        flow.close()
