"""命令行各条子命令：外部依赖全部换成假的，只看走哪条分支、返回码和打印内容。"""

from __future__ import annotations

import io
import sys
from types import SimpleNamespace
from typing import ClassVar

import pytest

from lcsay import cli, gpulib
from lcsay.update import UpdateError


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(cli, "setup_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "_ensure_console", lambda: None)
    monkeypatch.setattr(gpulib, "cleanup_install", lambda: None)


def test_ensure_console_reconfigures_existing_streams(monkeypatch):
    monkeypatch.undo()
    seen: list[str] = []

    class Stream(io.StringIO):
        def reconfigure(self, encoding):
            seen.append(encoding)

    monkeypatch.setattr(sys, "stdout", Stream())
    monkeypatch.setattr(sys, "stderr", Stream())
    cli._ensure_console()
    assert seen == ["utf-8", "utf-8"]
    monkeypatch.setattr(sys, "stdout", io.StringIO())      # 没有 reconfigure 也不能抛
    cli._ensure_console()


@pytest.mark.parametrize("attached", [True, False])
def test_ensure_console_attaches_to_parent(monkeypatch, attached):
    import builtins
    import ctypes

    monkeypatch.undo()
    fake = SimpleNamespace(kernel32=SimpleNamespace(AttachConsole=lambda _pid: attached))
    monkeypatch.setattr(ctypes, "windll", fake, raising=False)
    monkeypatch.setattr(builtins, "open", lambda *_a, **_k: io.StringIO())
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._ensure_console()
    assert (sys.stdout is not None) is attached


def test_print_survives_missing_or_broken_stdout(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    cli._p("x")

    class Broken:
        def write(self, _text):
            raise OSError

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stdout", Broken())
    cli._p("x")


def test_list_devices(monkeypatch, capsys):
    monkeypatch.setattr("lcsay.audio.list_devices", lambda: [])
    assert cli.main(["--list-devices"]) == 1
    monkeypatch.setattr("lcsay.audio.list_devices", lambda: [
        {"default": True, "index": 1, "name": "Mic", "hostapi": "WASAPI", "samplerate": 48000.0}])
    assert cli.main(["--list-devices"]) == 0
    assert "*" in capsys.readouterr().out


class FakeDownloader:
    #: 测试里改写：启动时要回放的进度，和结束时的 warning
    events: ClassVar[list] = []
    warning = ""

    def __init__(self, on_progress):
        self.on_progress = on_progress
        self.task = SimpleNamespace(warning=type(self).warning)
        self._running = 1

    def start(self, mirror, backend, model):
        for event in type(self).events:
            self.on_progress(event)

    @property
    def running(self):
        self._running -= 1
        return self._running >= 0


@pytest.fixture
def fetch(monkeypatch):
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    monkeypatch.setattr("lcsay.models.ModelDownloader", FakeDownloader)
    monkeypatch.setattr(gpulib, "needed", lambda _b: False)
    state = {"present": False, "path": "m.gguf", "size_label": "1 GB"}
    monkeypatch.setattr("lcsay.models.model_status", lambda *_a: state)
    FakeDownloader.events, FakeDownloader.warning = [], ""
    return state


def test_fetch_model_already_present(fetch, capsys):
    fetch["present"] = True
    assert cli.main(["--fetch-model"]) == 0
    assert "m.gguf" in capsys.readouterr().out


def test_fetch_model_progress_and_done(fetch, capsys):
    FakeDownloader.events = [
        {"phase": "downloading", "percent": 40, "done_label": "4", "total_label": "10"},
        {"phase": "done"},
    ]
    assert cli.main(["--fetch-model", "--mirror", "hf-mirror"]) == 0
    assert " 40%" in capsys.readouterr().out


def test_fetch_gpu_runtime_reports_dll(fetch, monkeypatch, capsys):
    fetch["present"] = True
    monkeypatch.setattr(gpulib, "needed", lambda _b: True)
    FakeDownloader.events = [{"phase": "done"}]
    assert cli.main(["--fetch-model"]) == 0
    assert gpulib.DLL in capsys.readouterr().out


def test_fetch_model_failures(fetch, capsys):
    FakeDownloader.events = [{"phase": "error", "error": "boom"}]
    assert cli.main(["--fetch-model"]) == 1
    FakeDownloader.warning = "partial"
    assert cli.main(["--fetch-model"]) == 1
    out = capsys.readouterr().out
    assert "boom" in out and "partial" in out


class FakeEngine:
    closed = 0

    def __init__(self, provider):
        self.settings = provider()

    def translate_wav(self, path, target):
        return {"text": "你好", "pairs": [{"src": "你好", "dst": "hello"}], "audio_s": 1.0,
                "infer_s": 0.1, "rtf": 0.1}

    def translate_text(self, text, target):
        return [{"src": text, "dst": "hello"}]

    def close(self):
        FakeEngine.closed += 1


@pytest.mark.parametrize("argv", [
    ["--wav", "a.wav"], ["--wav", "a.wav", "--json"], ["--text", "你好"],
    ["--text", "你好", "--json"],
    ["--text", "你好", "--engine", "openai", "--base-url", "http://x/v1", "--model", "m",
     "--target", "en", "--source", "zh"],
])
def test_translate_commands(monkeypatch, capsys, argv):
    monkeypatch.setattr("lcsay.engine.Engine", FakeEngine)
    before = FakeEngine.closed
    assert cli.main(argv) == 0
    assert FakeEngine.closed == before + 1
    assert "hello" in capsys.readouterr().out


class FakeTranslator:
    warm = 0.1

    def warmup(self, timeout):
        return type(self).warm

    def translate_batch(self, sentences):
        return [(s, "ok") for s in sentences]

    def close(self):
        pass


class FakeVad:
    def __init__(self, _path):
        pass

    def probability(self, _frame):
        return 0.01


@pytest.fixture
def healthy(monkeypatch):
    monkeypatch.setitem(sys.modules, "transcribe_cpp", SimpleNamespace(__version__="9"))
    monkeypatch.setattr(gpulib, "prepare", lambda: None)
    monkeypatch.setattr(gpulib, "installed", lambda: True)
    monkeypatch.setattr("lcsay.models.model_status",
                        lambda *_a: {"present": True, "size_label": "1", "path": "p"})
    monkeypatch.setattr("lcsay.vad.SileroVadModel", FakeVad)
    monkeypatch.setattr("lcsay.translator.build_translator", lambda _s: FakeTranslator())
    monkeypatch.setattr("lcsay.audio.list_devices", lambda: [])
    FakeTranslator.warm = 0.1


def test_self_test_passes(healthy, capsys):
    assert cli.main(["--self-test"]) == 0
    assert "自检通过" in capsys.readouterr().out


def test_self_test_endpoint_unreachable(healthy, capsys):
    FakeTranslator.warm = -1.0
    assert cli.main(["--self-test"]) == 0
    assert "翻译端点连不上" in capsys.readouterr().out


def test_self_test_reports_every_failure(healthy, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise RuntimeError("nope")

    monkeypatch.setitem(sys.modules, "opencc", None)            # import 时抛 ImportError
    monkeypatch.setattr(gpulib, "prepare", boom)
    monkeypatch.setattr("lcsay.models.model_status",
                        lambda *_a: {"present": False, "size_label": "", "path": ""})
    monkeypatch.setattr("lcsay.vad.SileroVadModel", boom)
    monkeypatch.setattr("lcsay.translator.build_translator", boom)
    monkeypatch.setattr("lcsay.romanize.to_pinyin", boom)
    assert cli.main(["--self-test"]) == 1
    out = capsys.readouterr().out
    for part in ("依赖 opencc", "transcribe_cpp", "ASR 模型缺失", "Silero VAD", "翻译端点",
                 "拼音 / 繁体"):
        assert f"[!!] {part}" in out


class FakeUpdater:
    current_version = "1.0"
    repo = "o/r"
    token = ""
    info = None
    check_error = ""
    auto = True
    download_error = ""
    apply_error = ""

    def check(self, manual):
        if self.check_error:
            raise UpdateError(self.check_error)
        return self.info

    def fetch_changelog(self, info, limit):
        return [SimpleNamespace(tag="v2", date="2026-01-01", body="- a\n\n- b")]

    def can_auto_install(self, info):
        return self.auto

    def download(self, info, target_dir=None, progress=None, cancel=None):
        if self.download_error:
            raise UpdateError(self.download_error)
        progress.total, progress.done, progress.phase = 100, 50, "downloading"
        return "pkg.zip"

    def verify_package(self, info, path):
        pass

    def install_root(self):
        return "D:/app"

    def apply(self, path, restart):
        if self.apply_error:
            raise UpdateError(self.apply_error)
        return {"work": "w", "log": "l"}


@pytest.fixture
def updater(monkeypatch):
    fake = FakeUpdater()
    fake.info = SimpleNamespace(
        tag="v2", published_at="2026-01-01T00:00:00Z", route="direct", trusted=True,
        zip_asset=SimpleNamespace(name="a.zip", size=1 << 20, sha256="x"), sums_asset=None,
        html_url="http://page")
    monkeypatch.setattr(cli, "_updater", lambda _s: fake)
    monkeypatch.setattr(cli, "is_onefile", lambda: False)
    return fake


def test_updater_factory():
    from lcsay.settings import Settings
    from lcsay.update import Updater

    assert isinstance(cli._updater(Settings()), Updater)


def test_check_update(updater, capsys):
    assert cli.main(["--check-update"]) == 0
    assert "v2" in capsys.readouterr().out
    updater.info = None
    assert cli.main(["--check-update"]) == 0
    updater.check_error = "offline"
    assert cli.main(["--check-update"]) == 1


def test_update_refusals(updater, monkeypatch, capsys):
    updater.check_error = "offline"
    assert cli.main(["--update"]) == 1
    updater.check_error = ""
    saved, updater.info = updater.info, None
    assert cli.main(["--update"]) == 0
    updater.info = saved
    monkeypatch.setattr(cli, "is_onefile", lambda: True)
    assert cli.main(["--update"]) == 1
    monkeypatch.setattr(cli, "is_onefile", lambda: False)
    updater.auto = False
    assert cli.main(["--update"]) == 1
    updater.auto = True
    updater.download_error = "cut"
    assert cli.main(["--update"]) == 1
    assert "cut" in capsys.readouterr().out


def test_update_source_checkout_needs_force(updater, monkeypatch, capsys):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert cli.main(["--update"]) == 1
    assert "--force" in capsys.readouterr().out
    assert cli.main(["--update", "--force"]) == 0
    assert cli.main(["--update", "--force", "--no-restart"]) == 0
    updater.apply_error = "locked"
    assert cli.main(["--update", "--force"]) == 1


def test_update_ticker_reports_progress(updater, monkeypatch, capsys):
    """下载线程跑得久一点，进度回调才会打印。"""
    import time

    def slow(info, target_dir=None, progress=None, cancel=None):
        progress.total, progress.done, progress.phase = 100, 50, "downloading"
        time.sleep(0.7)
        progress.phase = "verifying"
        time.sleep(0.6)
        return "pkg.zip"

    updater.download = slow
    assert cli.main(["--update", "--force"]) == 0
    assert "50%" in capsys.readouterr().out


def test_no_command_opens_gui(monkeypatch):
    monkeypatch.setattr("lcsay.ui.app.main", lambda argv: 42)
    assert cli.main([]) == 42
