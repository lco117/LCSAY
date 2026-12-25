"""识别模型闲置卸载：默认不卸；只在真闲着时动手，录过音就重新计时。"""

from __future__ import annotations

import threading

import pytest

from lcsay.engine import PHASE_ERROR, PHASE_READY, PHASE_RECORDING, Engine
from lcsay.settings import Settings


class FakeAsr:
    closed = False

    def close(self):
        self.closed = True


def test_unload_if_idle_leaves_a_recording_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    engine = Engine(lambda: Settings())
    try:
        assert engine.unload_if_idle() is False        # 本来就没加载
        engine.asr = asr = FakeAsr()
        engine.phase = PHASE_RECORDING
        assert engine.unload_if_idle() is False and not asr.closed
        engine.phase = PHASE_READY
        engine._speaker_stream = object()
        assert engine.unload_if_idle() is False and not asr.closed
        engine._speaker_stream = None
        assert engine.unload_if_idle() is True and asr.closed and engine.asr is None
    finally:
        engine.journal.close()


def test_controller_waits_the_full_time(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import ModelController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    done = threading.Event()

    class FakeEngine:
        asr = object()
        asr_info: dict = {}                            # noqa: RUF012
        phase = PHASE_READY
        takes = 0
        speaking = False

        def speaker_active(self):
            return self.speaking

        def unload_if_idle(self):
            done.set()
            return True

    ctx = AppContext(Settings())
    ctx.engine = engine = FakeEngine()
    models = ModelController(ctx, parent=ctx)
    assert not models.check_idle(0) and not models.check_idle(10_000)    # 默认从不卸
    ctx.settings.asr_idle_unload_min = 10
    assert not models.check_idle(0)
    assert not models.check_idle(599)
    engine.takes = 1                                   # 中间说过话：重新计时
    assert not models.check_idle(601)
    engine.speaking = True
    assert not models.check_idle(2000)
    engine.speaking = False
    assert not models.check_idle(2001)
    assert models.check_idle(2001 + 600)
    assert done.wait(5)
    engine.phase = PHASE_ERROR                         # 麦克风打不开：模型还在，照样到点就卸
    assert not models.check_idle(3000)
    assert models.check_idle(3000 + 600)


def test_manual_unload_frees_the_model_and_resumes_the_speaker_later(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import ModelController

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))

    class FakeEngine:
        asr = object()
        asr_info: dict = {}                            # noqa: RUF012

        def unload(self):
            self.asr = None

    ctx = AppContext(Settings())
    ctx.engine = engine = FakeEngine()
    ctx.speaker = type("S", (), {"active": lambda self: True})()
    models = ModelController(ctx, parent=ctx)
    assert models.unload() is True and engine.asr is None
    assert models._resume_speaker is True
    assert models.unload() is False                     # 已经卸了
