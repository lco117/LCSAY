"""`ui/controllers.py`：模型下载 / 加载 / 测速、扬声器开关、声纹模型下载。引擎是假的。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from lcsay.engine import PHASE_IDLE, PHASE_READY, PHASE_RECORDING, EngineError
from lcsay.i18n import current_language, set_language
from lcsay.models import DownloadCanceled
from lcsay.settings import Settings
from lcsay.ui import controllers as module
from lcsay.ui.context import AppContext


class InlineThread:
    def __init__(self, target, **_kw):
        self.target = target

    def start(self):
        self.target()


class FakeEngine:
    def __init__(self):
        self.asr = None
        self.asr_info: dict = {}
        self.phase = PHASE_IDLE
        self.takes = 1
        self.speaking = False
        self.log: list[str] = []
        self.fail: dict[str, BaseException] = {}
        self.begin_result: dict = {"ok": True}
        self.end_result: dict = {"ok": True}
        self.bench = SimpleNamespace(recommended="cpu", seconds={"cpu": 0.5, "vulkan": None})
        self.journal = SimpleNamespace(drop_models=lambda: self.log.append("drop"),
                                       backfill=lambda: self.log.append("backfill"),
                                       reset_models=lambda: self.log.append("reset"),
                                       refresh_voices=lambda: self.log.append("refresh"))

    def _do(self, name):
        self.log.append(name)
        if name in self.fail:
            raise self.fail[name]

    def speaker_active(self):
        return self.speaking

    def begin_speaker(self):
        self._do("begin")
        self.speaking = bool(self.begin_result.get("ok", True))
        return self.begin_result

    def end_speaker(self):
        self._do("end")
        self.speaking = False
        return self.end_result

    def load(self):
        self._do("load")
        self.asr = object()
        return {"ok": True, "backend": "cpu"}

    def unload(self):
        self._do("unload")
        self.asr = None
        self.speaking = False

    def unload_if_idle(self):
        self.unload()
        return True

    def benchmark(self):
        self._do("bench")
        return self.bench


class FakeDownloader:
    def __init__(self, on_progress):
        self.on_progress = on_progress
        self.running = False
        self.task = SimpleNamespace(started_at=1.0)
        self.data: dict = {}
        self.fail = ""

    def start(self, mirror, backend, model):
        self.running = True
        self.started = (mirror, backend, model)

    def cancel(self):
        if self.fail:
            raise RuntimeError(self.fail)

    def snapshot(self):
        if self.fail:
            raise RuntimeError(self.fail)
        return self.data


class Host:
    def __init__(self):
        self.asked: list = []

    def choice(self, *args):
        self.asked.append(args)

    def when_free(self, func):
        func()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: self.asked.append((name, *a))


@pytest.fixture
def env(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    state = SimpleNamespace(present=True, gpu_needed=False, restart=False)
    monkeypatch.setattr(module, "model_status", lambda *_a: {
        "present": state.present, "size_label": "1 GB", "path": tmp_path / "m"})
    monkeypatch.setattr(module, "ModelDownloader", FakeDownloader)
    monkeypatch.setattr(module.gpulib, "needed", lambda _b: state.gpu_needed)
    monkeypatch.setattr(module.gpulib, "restart_required", lambda: state.restart)
    monkeypatch.setattr(module, "threading",
                        SimpleNamespace(
        Thread=InlineThread, Event=threading.Event, Lock=threading.Lock))
    ctx = AppContext(Settings())
    ctx.engine = engine = FakeEngine()
    ctx.host = Host()
    flashed: list[str] = []
    monkeypatch.setattr(ctx, "flash", flashed.append)
    monkeypatch.setattr(ctx, "schedule_save", lambda: None)
    monkeypatch.setattr(ctx, "save_now", lambda: None)
    posted: list = []
    handlers: list = []

    def post(name, data=None):
        posted.append((name, data))
        for handler in handlers:
            handler(name, data)

    monkeypatch.setattr(ctx.bridge, "post", post)
    models = module.ModelController(ctx, parent=ctx)
    speaker = module.SpeakerController(ctx, parent=ctx)
    ctx.models, ctx.speaker = models, speaker
    handlers += [models._on_event, speaker._on_event]
    yield SimpleNamespace(ctx=ctx, engine=engine, models=models, speaker=speaker, state=state,
                          flashed=flashed, posted=posted, settings=ctx.settings, post=post)
    set_language(previous)


def names(env):
    return [n for n, _d in env.posted]


# ---------------------------------------------------------------- 状态画面
@pytest.mark.parametrize("backend", ["vulkan", "cpu", "sensevoice", "edge"])
@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("loaded", [True, False])
def test_refresh_describes_every_state(env, backend, present, loaded):
    env.settings.asr_backend = backend
    env.state.present = present
    env.engine.asr = object() if loaded else None
    env.engine.asr_info = {"backend": backend, "load_s": 1.0} if loaded else {}
    env.models.refresh()
    assert env.models.view.label
    env.state.gpu_needed = True
    env.models.refresh()
    env.state.restart = True
    env.models.refresh()
    env.models.downloader.running = True
    env.models.refresh()
    assert env.models.view.label


def test_state_tick_refreshes_when_engine_loaded_by_itself(env):
    env.models._on_state({})
    env.engine.asr = object()
    env.models._on_state({})
    assert env.models._shown_loaded
    env.models.loading = True
    env.engine.asr = None
    env.models._on_state({})
    assert env.models._shown_loaded


# ---------------------------------------------------------------- 闲置卸载 / 删除 / 手动卸载
def test_idle_unload(env):
    env.settings.asr_idle_unload_min = 1
    assert not env.models.check_idle(0.0)
    env.engine.asr, env.engine.phase = object(), PHASE_READY
    assert not env.models.check_idle(0.0)
    assert not env.models.check_idle(30.0)
    env.engine.takes = 2                                   # 中间又说过话：重新计时
    assert not env.models.check_idle(70.0)
    assert env.models.check_idle(200.0)
    assert "model_idle_unloaded" in names(env) and env.engine.asr is None


def test_delete_and_unload(env, monkeypatch):
    deleted: list = []
    monkeypatch.setattr(module.model_cleanup, "delete_asr", lambda *a: deleted.append(a))
    env.models.loading = True
    env.models.delete_model()
    assert not env.models.unload()
    env.models.loading = False
    assert not env.models.unload()                        # 没加载
    env.engine.asr, env.engine.speaking = object(), True
    assert env.models.unload() and env.models._resume_speaker
    env.engine.asr = object()
    env.models.delete_model()
    assert deleted == [(env.settings.asr_backend, "0.6b")] and env.engine.asr is None


# ---------------------------------------------------------------- 换识别模型的大小
@pytest.mark.parametrize("key", ["nemotron", "nemotron-en"])
def test_nemotron_model_and_device_choices(env, qtbot, monkeypatch, key):
    from lcsay.ui.pages import PageSpec
    from lcsay.ui.pages.asr import AsrPage

    monkeypatch.setattr(AsrPage, "refresh_devices", lambda self: None)
    env.settings.asr_model = key
    env.settings.asr_backend = "vulkan"
    page = AsrPage(env.ctx, PageSpec("asr", "asr", "语音识别"))
    qtbot.addWidget(page)
    assert page.size_combo.currentData() == key
    assert ("仅识别英语" in page.backend_note.text()) == (key == "nemotron-en")
    assert not page.nemotron_gpu_combo.isHidden()
    assert not env.models.bench_wanted()
    assert page.mirror_combo.findData("modelscope") == -1
    page.nemotron_gpu_combo.setCurrentIndex(page.nemotron_gpu_combo.findData("igpu"))
    assert env.settings.nemotron_device == "igpu"
    page.backend_combo.setCurrentIndex(page.backend_combo.findData("cpu"))
    assert page.nemotron_gpu_combo.isHidden()
    page.size_combo.setCurrentIndex(page.size_combo.findData("0.6b"))
    assert env.settings.asr_model == "0.6b"
    assert page.mirror_combo.findData("modelscope") >= 0
    assert all(not w.isHidden() for w in page._rolling_options)


@pytest.mark.parametrize("key", ["nemotron", "nemotron-en"])
def test_nemotron_hotword_controls(env, qtbot, key):
    from lcsay.ui.pages import PageSpec
    from lcsay.ui.pages.hotwords import HotwordsPage

    env.settings.asr_backend = "cpu"
    env.settings.asr_model = key
    env.settings.hotword_enabled = True
    env.settings.hotwords = "VRChat\n小绫"
    page = HotwordsPage(env.ctx, PageSpec("hotwords", "asr", "热词"))
    qtbot.addWidget(page)
    assert page.enable_switch.isEnabled()
    assert not page.detail_card.isHidden()
    assert "文本纠正" in page.state_label.text() and "2" in page.state_label.text()
    assert page._prefill_hint.isHidden()
    env.settings.asr_backend = "edge"
    page._apply_visibility()
    assert not page.enable_switch.isEnabled()
    env.settings.asr_backend, env.settings.asr_model = "vulkan", "1.7b"
    page._apply_visibility()
    assert page.enable_switch.isEnabled() and not page._prefill_hint.isHidden()


def test_english_model_locks_only_speech_languages_until_switched_back(env, qtbot):
    from lcsay.ui.forms import AutoOption, Combo

    env.settings.source_lang, env.settings.speaker_source_lang = "zh", "auto"
    env.settings.asr_backend = "cpu"
    boxes = []
    for key in ("source_lang", "speaker_source_lang"):
        box = Combo()
        qtbot.addWidget(box)
        for code in ("auto", "en", "zh"):
            box.addItem(code, code)
        AutoOption(env.ctx, box, key, "自动")
        boxes.append(box)
    env.settings.asr_model = "nemotron-en"
    env.ctx.settings_changed.emit("asr_model")
    assert all(box.currentData() == "en" and not box.isEnabled() for box in boxes)
    assert (env.settings.source_lang, env.settings.speaker_source_lang) == ("zh", "auto")
    env.settings.asr_model = "nemotron"
    env.ctx.settings_changed.emit("asr_model")
    assert [box.currentData() for box in boxes] == ["zh", "auto"]
    assert all(box.isEnabled() for box in boxes)


def test_switching_to_a_downloaded_model_reloads(env, monkeypatch):
    calls: list = []
    monkeypatch.setattr(env.models, "start_load", lambda **kw: calls.append(kw))
    env.settings.asr_model = "1.7b"
    env.engine.asr = object()
    env.models.model_changed("0.6b")
    assert calls == [{"auto": True, "force": True}] and env.ctx.host.asked == []


@pytest.mark.parametrize("agreed", [True, None])
def test_switching_to_a_missing_model_asks_first(env, agreed):
    env.state.present = False
    env.settings.asr_model = "1.7b"
    env.engine.asr = object()
    env.models.model_changed("0.6b", "hf-mirror")
    _title, body, _options, after = env.ctx.host.asked[-1]
    assert "1 GB" in body and env.engine.asr is not None        # 没答应之前照常能用
    after(agreed)
    if agreed:
        assert env.models.downloader.started[0] == "hf-mirror"
        assert env.models.downloader.started[2] == "1.7b" and env.engine.asr is None
    else:
        assert env.settings.asr_model == "0.6b" and env.engine.asr is not None
        assert not env.models.downloader.running


# ---------------------------------------------------------------- 加载
def test_start_load_without_model_explains(env):
    env.state.present = False
    env.models.start_load()
    env.settings.asr_backend = "sensevoice"
    env.models.start_load()
    assert len(env.ctx.host.asked) == 2 and "load" not in env.engine.log


def test_start_load_and_reload(env):
    env.models.start_load(auto=True)
    assert env.engine.asr is not None and not env.models.loading
    env.models.start_load(auto=True)                       # 自动加载不打断
    assert env.engine.log.count("load") == 1
    env.engine.speaking = True
    env.models.start_load()                                # 重新加载：扬声器接回
    assert env.engine.log.count("unload") == 1 and "begin" in env.engine.log


@pytest.mark.parametrize("error", [EngineError("no model"), ValueError("boom")])
def test_start_load_failure(env, error):
    env.engine.fail["load"] = error
    env.models.start_load()
    assert "model_load_failed" in names(env) and not env.models.loading
    assert any(str(error) in m for m in env.flashed) and env.ctx.host.asked


def test_load_failure_retries_after_backend_change(env):
    env.engine.fail["load"] = EngineError("old backend")
    env.models._reload_pending = True
    env.models._on_load_failed({"auto": True})
    assert env.engine.log == ["load"]


@pytest.mark.parametrize("note", ["missing", "restart"])
def test_loaded_with_gpu_note(env, note):
    env.models._on_loaded({"backend": "cpu", "backend_note": note})
    assert env.models.view.can_download is (note == "missing")


def test_auto_load_and_backend_change(env, monkeypatch):
    monkeypatch.setattr(env.models, "bench_wanted", lambda: False)
    env.settings.auto_load_model = False
    env.models.auto_load()
    assert env.engine.log == []
    env.settings.auto_load_model = True
    env.models.auto_load()
    assert env.engine.log == ["load"]
    env.models.unload_for_backend_change()
    assert env.engine.log.count("load") == 2
    env.engine.asr = None
    env.models.unload_for_backend_change()
    env.models.loading = True
    env.models.unload_for_backend_change()
    assert env.models._reload_pending


# ---------------------------------------------------------------- 测速
def test_bench_refuses(env):
    env.state.present = False
    assert not env.models.start_bench()
    env.state.present = True
    env.engine.phase = PHASE_RECORDING
    assert not env.models.start_bench() and env.flashed


def test_bench_picks_backend_and_reloads(env):
    env.engine.asr, env.engine.speaking = object(), True
    env.settings.asr_backend = "vulkan"
    env.settings.asr_backend_picked = False
    assert env.models.start_bench()
    assert env.settings.asr_recommended == "cpu" and env.settings.asr_backend == "cpu"
    assert "CPU" in env.models.bench_text and env.engine.log[:2] == ["unload", "bench"]
    assert "load" in env.engine.log


def test_bench_failure_keeps_backend(env):
    env.engine.fail["bench"] = RuntimeError("gpu crashed")
    env.settings.asr_recommended = "vulkan"
    env.models.start_bench()
    assert env.settings.asr_recommended == "vulkan"
    env.models._on_bench_step({"backend": "vulkan", "seconds": {}})
    env.models._on_bench_step({"backend": "cpu", "seconds": {"cpu": 0.2, "vulkan": None}})
    assert "0.20" in env.models.bench_text


# ---------------------------------------------------------------- 下载
def test_download_lifecycle(env):
    dl = env.models.downloader
    env.models.start_download(None)
    assert dl.running and env.models.view.busy
    dl.data = {"phase": "downloading", "percent": 10, "done_bytes": 5, "total_bytes": 10,
               "connections": 4, "done_label": "5", "total_label": "10", "speed_label": "1"}
    env.models._poll_download()
    for _ in range(12):
        env.models._poll_download()
    assert "5 / 10" in env.models.view.hint
    for phase in ("preparing", "verifying"):
        dl.data = {"phase": phase, "message": "m"}
        env.models._poll_download()
        assert "m" in env.models.view.hint
    env.models.cancel_download()
    assert not env.models.view.can_cancel
    dl.fail = "locked"
    env.models.cancel_download()
    env.models._poll_download()
    dl.running = False
    env.models.cancel_download()
    env.models._poll_download()
    assert not env.models._timer.isActive()


@pytest.mark.parametrize("payload", [
    {"phase": "error", "error": "404"}, {"phase": "canceled"},
    {"phase": "canceled", "message": "停了"}])
def test_download_stopped(env, payload):
    env.models._on_progress(payload)
    assert env.models.view.can_download and env.models.view.hint


def test_download_done(env, monkeypatch):
    monkeypatch.setattr(env.models, "bench_wanted", lambda: False)
    env.models._on_progress({"phase": "done"})
    assert env.engine.log == ["load"]
    env.state.restart = True
    env.settings.asr_backend = "vulkan"
    env.models._on_progress({"phase": "done", "warning": "partial"})
    assert "partial" in env.flashed and env.engine.log == ["load"]
    env.engine.asr = None
    monkeypatch.setattr(env.models, "bench_wanted", lambda: True)
    monkeypatch.setattr(env.models, "start_bench", lambda load_after: True)
    env.models._on_progress({"phase": "done"})
    assert env.engine.log == ["load"]


# ---------------------------------------------------------------- 扬声器通道
def test_speaker_switch(env):
    listening: list[bool] = []
    env.speaker.listening_changed.connect(listening.append)
    env.speaker.set_enabled(True)
    assert env.engine.speaking and listening == [True] and env.settings.speaker_enabled
    env.speaker.set_enabled(True)                          # 已经开着
    env.speaker.set_enabled(False)
    assert not env.engine.speaking and not env.settings.speaker_resume
    env.engine.begin_result = {"ok": False, "error": "busy"}
    env.speaker.set_enabled(True)
    assert "busy" in env.flashed or ("error", {"message": "busy"}) in env.posted
    env.engine.fail["begin"] = OSError("no device")
    env.speaker.set_enabled(True)
    assert any("no device" in str(d) for _n, d in env.posted)


def test_speaker_toggle_and_restart(env):
    env.speaker.toggle()
    assert env.engine.speaking
    env.speaker.restart()
    assert env.engine.log[-2:] == ["end", "begin"]
    env.engine.end_result = {"ok": False}
    env.speaker.toggle()
    env.engine.speaking = True
    env.engine.fail["end"] = OSError("x")
    env.speaker.toggle()
    env.speaker.restart()
    env.engine.speaking = False
    env.engine.fail = {"begin": OSError("y")}
    env.speaker.toggle()
    env.engine.fail = {}
    env.engine.begin_result = {"ok": False}
    env.speaker.toggle()
    assert ("speaker_state", {"on": False}) in env.posted
    env.speaker.restart()                                  # 没在听：什么都不做


def test_speaker_events_and_close(env):
    pins: list = []
    env.speaker.pin_requested.connect(lambda: pins.append(1))
    env.post("speaker_pin_open", {})
    assert pins and env.settings.speaker_pin
    env.post("toggle_speaker", {})
    env.post("speaker_device", {"ok": True, "device": "Headset"})
    assert any("Headset" in m for m in env.flashed)
    env.post("speaker_device", {"ok": False})
    assert not env.settings.speaker_enabled
    env.speaker.close_window()
    assert not env.settings.speaker_pin


def test_speaker_without_engine(env):
    env.ctx.engine = None
    assert not env.speaker.active()
    env.speaker.set_enabled(True)
    env.speaker.toggle()
    env.speaker.restart()
    env.ctx.engine = SimpleNamespace(speaker_active=lambda: 1 / 0)
    assert not env.speaker.active()


# ---------------------------------------------------------------- 声纹模型
@pytest.fixture
def voice(env, monkeypatch):
    state = SimpleNamespace(installed=False, outcome=None)

    def download(progress, cancel, key="zh"):
        progress(1, 2)
        progress(1, 2)
        if state.outcome:
            raise state.outcome

    monkeypatch.setattr(module.speaker_models, "status",
                        lambda *_a: {"installed": state.installed, "total_bytes": 10 << 20})
    monkeypatch.setattr(module.speaker_models, "download", download)
    env.settings.history_enabled = True
    env.settings.speaker_id_enabled = True
    controller = module.VoiceModelController(env.ctx, parent=env.ctx)
    env.voice, env.voice_state = controller, state
    return env


@pytest.mark.parametrize("outcome, note", [
    (None, ""), (DownloadCanceled(), "中断"), (OSError("disk full"), "disk full")])
def test_voice_download(voice, outcome, note):
    voice.voice_state.outcome = outcome
    voice.voice.start()
    events = [(n, d) for n, d in voice.posted if n.startswith("speaker_model")]
    assert events[0][0] == "speaker_model_progress" and events[-1][0] == "speaker_model_done"
    for name, data in events:
        voice.voice._on_event(name, data)
    assert not voice.voice.busy and note in voice.voice.note


def test_voice_ensure_stop_delete(voice, monkeypatch):
    deleted: list = []
    monkeypatch.setattr(module.model_cleanup, "delete_speaker", lambda: deleted.append(1))
    if not voice.settings.saves_voices:
        pytest.skip("当前默认设置不保存声纹")
    voice.voice.ensure()
    assert voice.voice.busy
    voice.voice.ensure()
    voice.voice.start()
    voice.voice.delete()
    assert not deleted
    voice.voice._on_event("speaker_model_progress", {"percent": 50, "have": 1, "total": 2})
    assert voice.voice.percent == 50
    voice.voice.stop()
    voice.voice._on_event("speaker_model_done", {"canceled": True})
    voice.voice._on_event("speaker_model_needed", None)     # 按过中断：不再自己下
    assert not voice.voice.busy
    voice.voice.delete()
    assert deleted == [1] and "drop" in voice.engine.log


def test_ensure_controllers_is_idempotent(env):
    env.ctx.bridge.post = lambda *_a: None
    first = module.ensure_controllers(env.ctx)
    assert module.ensure_controllers(env.ctx) == first
    env.ctx.hotkeys.stop_all()
    assert threading.current_thread()
