"""1.2.0 发版前修掉的阻塞问题，每条一个复现。"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ROOT, FakeTranslator

from lcsay.asr_queue import AsrQueue
from lcsay.engine import PHASE_ERROR, PHASE_RECORDING, Engine, EngineError
from lcsay.incr import IncrementalTranslator
from lcsay.settings import Settings


def _wait(condition, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


class SlowAsr:
    def __init__(self, text: str = "最后一句", delay: float = 0.3) -> None:
        self.text, self.delay, self.closed = text, delay, False

    def transcribe(self, _pcm):
        time.sleep(self.delay)
        assert not self.closed, "模型已经关了还在解码"
        return SimpleNamespace(text=self.text, audio_seconds=1.0, infer_seconds=self.delay)

    def close(self) -> None:
        self.closed = True


class RecordingIncr:
    active = True

    def __init__(self) -> None:
        self.log: list[str] = []

    def feed(self, sentence, _meta=None, channel="mic"):
        self.log.append(f"feed:{sentence}")

    def end(self, wait_s=0.0):
        self.log.append("end")

    def snapshot(self):
        return {}


def _quiet_settings(**kw) -> Settings:
    settings = Settings(**kw)
    settings.osc_enabled = False
    return settings


# ---------------------------------------------------------------- VAD 停止丢最后一句
def test_queue_stays_busy_until_result_is_handled():
    handled = threading.Event()

    def on_text(*_args):
        time.sleep(0.3)
        handled.set()

    queue = AsrQueue(SlowAsr(delay=0.05), on_text)
    queue.start()
    try:
        queue.submit("mic", [0.0] * 10)
        assert _wait(lambda: not queue.snapshot()["busy"] and not queue.snapshot()["pending"])
        assert handled.is_set(), "回调还没跑完就报空闲，收尾会漏掉这一句"
    finally:
        queue.stop()


def test_vad_stop_translates_last_segment(monkeypatch):
    settings = _quiet_settings(mode="vad")
    engine = Engine(lambda: settings)
    engine.asr = SlowAsr()
    engine._incr = RecordingIncr()
    monkeypatch.setattr(engine.stats, "save", lambda: None)

    class Segmenter:
        def flush(self):
            return [SimpleNamespace(duration=1.0, audio=[0.1] * 1600)]

    engine._segmenter = Segmenter()
    engine._start_asr_worker()
    try:
        engine._finish([])
        assert engine._incr.log == ["feed:最后一句", "end"]
    finally:
        engine._asr_queue.stop()


# ---------------------------------------------------------------- 卸载后队列仍绑着旧模型
def test_unload_releases_queue_bound_to_old_model():
    engine = Engine(lambda: _quiet_settings())
    old = SlowAsr(delay=0.2)
    engine.asr = old
    queue = engine._ensure_asr_queue()
    queue.submit("mic", [0.0] * 10)
    stopped = []
    engine._stream = SimpleNamespace(stop=lambda: stopped.append(1))
    engine.phase = PHASE_RECORDING
    engine.unload()
    assert stopped and engine._stream is None
    assert engine._asr_queue is None and not queue.running and old.closed
    engine.asr = SlowAsr()
    try:
        assert engine._ensure_asr_queue()._asr is engine.asr
    finally:
        engine.unload()


# ---------------------------------------------------------------- 加载失败停在「加载中」
def test_failed_load_leaves_error_state(monkeypatch, tmp_path):
    monkeypatch.setattr("lcsay.models.qwen3_path", lambda: tmp_path / "m.gguf")

    def boom(*_a, **_kw):
        raise RuntimeError("no vulkan device")

    monkeypatch.setattr("lcsay.engine.build_asr", boom)
    engine = Engine(lambda: _quiet_settings())
    with pytest.raises(EngineError, match="no vulkan device"):
        engine.load()
    assert engine.phase == PHASE_ERROR and "no vulkan device" in engine.last_error


# ---------------------------------------------------------------- 停止后立刻开始
def _incr(delay: float) -> tuple[IncrementalTranslator, list[str]]:
    cfg = SimpleNamespace(concurrency=2, context_sentences=0, batch_sentences=1,
                          merge_below_chars=0, chunk_limit=140, page_max=10,
                          page_dwell_s=0.0, show_source=False, separator="nl",
                          min_interval_s=0.0)
    published: list[str] = []
    translator = FakeTranslator(delay=delay)
    incr = IncrementalTranslator(lambda *_a: translator, lambda: cfg,
                                 on_published=lambda _dst, src, _m: published.append(src))
    return incr, published


def test_restart_while_draining_keeps_new_session_alive():
    incr, published = _incr(delay=0.4)
    incr.begin()
    incr.feed("上一段")
    assert incr.end(wait_s=0.0)["pending"] == 1
    incr.begin()
    time.sleep(1.2)                       # 旧的收尾线程此时早该有动作了
    assert incr.active, "旧会话的收尾线程把新会话关掉了"
    incr.feed("新的一句")
    assert _wait(lambda: published == ["上一段", "新的一句"]), published
    assert incr.end(wait_s=3.0)["snapshot"]["sentences"] == 1
    assert _wait(lambda: not incr.active)


def test_clean_restart_does_not_leak_old_results():
    incr, published = _incr(delay=0.3)
    incr.begin()
    incr.feed("被丢弃")
    incr._shutdown_locked()               # 引擎关闭等路径：直接丢弃在途句子
    incr.begin()
    incr.feed("保留")
    assert _wait(lambda: published == ["保留"]), published
    time.sleep(0.5)
    assert published == ["保留"]
    incr.end(wait_s=1.0)


# ---------------------------------------------------------------- 覆盖安装删光 data\
@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="需要 PowerShell")
def test_reinstall_keeps_data_and_refuses_foreign_folder(tmp_path):
    source = tmp_path / "pkg"
    source.mkdir()
    shutil.copy2(ROOT / "installer" / "install.ps1", source / "install.ps1")
    (source / "LCSAY.exe").write_bytes(b"new")
    target = tmp_path / "installed"
    (target / "data" / "models").mkdir(parents=True)
    (target / "data" / "config.json").write_text("mine", "utf-8")
    (target / "portable.txt").write_text("marker", "utf-8")
    (target / "LCSAY.exe").write_bytes(b"old")
    (target / "stale.dll").write_bytes(b"x")

    def run(directory: Path):
        return subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(source / "install.ps1"), "-Dir", str(directory), "-NoLaunch", "-NoShortcut"],
            capture_output=True, timeout=120)

    done = run(target)
    assert done.returncode == 0, done.stderr
    assert (target / "data" / "config.json").read_text("utf-8") == "mine"
    assert (target / "portable.txt").read_text("utf-8") == "marker"
    assert (target / "LCSAY.exe").read_bytes() == b"new"
    assert not (target / "stale.dll").exists()

    foreign = tmp_path / "documents"
    foreign.mkdir()
    (foreign / "thesis.docx").write_bytes(b"important")
    assert run(foreign).returncode != 0
    assert (foreign / "thesis.docx").exists()
