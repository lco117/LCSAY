"""`ui/app.py`：整套控制器真的建起来，热键、网络、对话框和「真退出」换成假的。"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from lcsay.engine import EngineError
from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import app as app_module

SERVICES = ("tray", "startup", "updates")
#: 夹具会把它换成空的，先留一份真的
FORCE_EXIT = app_module.LcsayQtApp._force_exit


class Recorder:
    """把没单独写的方法都记下来。"""

    def __init__(self, calls, name):
        self._calls, self._name = calls, name

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)

        def method(*args, **kwargs):
            self._calls.append(f"{self._name}.{attr}")

        return method


@pytest.fixture
def shell(qapp, qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    # 绝不能让退出看门狗真的 os._exit 掉测试进程
    monkeypatch.setattr(app_module.LcsayQtApp, "_force_exit", lambda self: None)
    previous = current_language()
    font, sheet = qapp.font(), qapp.styleSheet()
    settings = Settings(theme="dark", ui_lang="zh", speaker_enabled=True)
    out = app_module.LcsayQtApp(qapp, settings=settings, verbose=False)
    qtbot.addWidget(out.window)
    yield out
    out.window.allow_close()
    out.window.close()
    out.engine.close()
    out.ctx.closing = True
    set_language(previous)
    qapp.setFont(font)
    qapp.setStyleSheet(sheet)


@pytest.fixture
def calls(shell, monkeypatch):
    """启动服务与退出收尾用到的东西全换成记录器。"""
    seen: list[str] = []
    for name in (*SERVICES, "overlay", "speaker_pin", "subtitle", "ocr"):
        monkeypatch.setattr(shell, name, Recorder(seen, name))
    for name in ("hotkeys", "mute_sync", "avatar_link", "local_api", "vr", "health", "pet",
                 "speaker"):
        monkeypatch.setattr(shell.ctx, name, Recorder(seen, name))
    monkeypatch.setattr(shell.ctx.bridge, "start", lambda: seen.append("bridge.start"))
    monkeypatch.setattr(shell.engine.journal, "maintain", lambda: seen.append("maintain"))
    monkeypatch.setattr(shell.engine.tts, "sync", lambda: seen.append("tts.sync"))
    return seen


def test_build_resets_speaker_switch(shell):
    assert shell.ctx.settings.speaker_resume and not shell.ctx.settings.speaker_enabled
    assert shell.engine is shell.ctx.engine and shell.window is not None


def test_start_runs_services_after_first_frame(shell, calls, qtbot, monkeypatch):
    shell.telemetry = SimpleNamespace(active=True, install_hooks=lambda: calls.append("hooks"),
                                      start=lambda: calls.append("telemetry"),
                                      stop=lambda: calls.append("telemetry.stop"))
    monkeypatch.setattr(shell.window, "warm_pages", lambda: calls.append("warm"))
    monkeypatch.setattr(app_module, "WARM_DELAY_MS", 10)
    shown: list[int] = []
    shell.ctx.settings.speaker_resume = True
    shell.start(on_first_frame=lambda: shown.append(1), fade=True)
    qtbot.waitUntil(lambda: "warm" in calls, timeout=8000)
    assert shown == [1]
    for expected in ("hotkeys.register_all", "startup.start", "tray.start", "speaker.set_enabled",
                     "vr.start", "pet.sync", "local_api.sync", "maintain", "tts.sync", "telemetry"):
        assert expected in calls, expected


def test_services_skipped_while_quitting(shell, calls):
    shell._quitting = True
    shell._start_services()
    assert calls == []


@pytest.mark.parametrize("annotate", [True, False])
def test_warm_up_thread(shell, monkeypatch, annotate):
    done: list[str] = []
    monkeypatch.setattr(shell.window, "warm_pages", lambda: done.append("pages"))
    monkeypatch.setattr(app_module, "threading", SimpleNamespace(
        Thread=lambda target, **_k: SimpleNamespace(start=target)))
    monkeypatch.setattr("lcsay.ja_dict.tokenizer", lambda: done.append("dict"))
    shell.ctx.settings.ja_bubble_enabled = annotate
    shell._warm_up()
    assert done == (["dict", "pages"] if annotate else ["pages"])

    def boom():
        raise RuntimeError

    monkeypatch.setattr("lcsay.ja_dict.tokenizer", boom)
    shell.ctx.settings.ja_bubble_enabled = True
    shell._warm_up()


def test_window_helpers(shell, monkeypatch):
    shell.window.setWindowState(Qt.WindowState.WindowMinimized)
    shell.show_window()
    assert not shell.window.isMinimized()
    shown: list[str] = []
    monkeypatch.setattr(shell.window, "show_page_key", shown.append)
    shell.show_speaker_settings()
    shell.show_settings()
    shell.edit_bubble()
    assert shown == ["speaker/subtitle", "output/overlay", "home"]
    shell._refont()


def test_quick_input_and_soundpad(shell, monkeypatch):
    toggled: list[int] = []

    class Quick:
        def __init__(self, _ctx):
            pass

        def toggle(self):
            toggled.append(1)

        def hide(self):
            toggled.append(2)

        def deleteLater(self):
            toggled.append(3)

        def close(self):
            toggled.append(4)

    monkeypatch.setattr("lcsay.ui.quick_input.QuickInput", Quick)
    shell.quick_input()
    shell.quick_input()
    shell._drop_quick_input()
    shell._drop_quick_input()
    assert toggled == [1, 1, 2, 3]
    pad = shell.soundpad()
    assert shell.soundpad() is pad
    flashed: list[str] = []
    monkeypatch.setattr(shell.ctx, "flash", flashed.append)
    pad.on_error("boom")
    assert "boom" in flashed[0]


def test_engine_events(shell, monkeypatch):
    seen: list = []
    flashed: list[str] = []
    monkeypatch.setattr(shell.ctx, "flash", flashed.append)
    for name in ("clear_chatbox", "say_text"):
        monkeypatch.setattr(shell.engine, name, lambda *a, n=name: seen.append((n, *a)))
    monkeypatch.setattr(shell.engine.tts, "stop_speaking", lambda: seen.append("stop"))
    monkeypatch.setattr(shell.engine.tts, "sync", lambda: seen.append("sync"))
    for name in ("edit_bubble", "quick_input", "_do_toggle"):
        monkeypatch.setattr(shell, name, lambda n=name: seen.append(n))
    pad = SimpleNamespace(play=lambda i: seen.append(("play", i)),
                          toggle=lambda i: seen.append(("toggle", i)),
                          stop_all=lambda: seen.append("stop_all"))
    monkeypatch.setattr(shell, "soundpad", lambda: pad)
    monkeypatch.setattr(shell.hold, "set", lambda down: seen.append(("hold", down)))
    monkeypatch.setattr(shell.ctx, "hotkeys",
                        SimpleNamespace(sync_optional=lambda key: seen.append(key)))
    monkeypatch.setattr(shell.ctx, "schedule_save", lambda: None)

    for name in ("toggle", "clear_chatbox", "edit_bubble", "quick_input", "sound_stop",
                 "tts_stop", "tts_toggle", "tts_toggle", "tts_no_voice"):
        shell._on_engine_event(name, None)
    shell._on_engine_event("sound_play", {"id": "a"})
    shell._on_engine_event("sound_toggle", {"id": "b"})
    shell._on_engine_event("api_say", {"text": "hi"})
    shell._on_engine_event("hold_key", {"down": True})
    for name, data in (("tts_fallback", {"message": "m"}), ("tts_error", {"message": "e"}),
                       ("paste", {"chars": 3}), ("error", {"message": "bad"}),
                       ("info", {"message": "fyi"}), ("unknown", {})):
        shell._on_engine_event(name, data)
    assert ("play", "a") in seen and ("say_text", "hi") in seen and ("hold", True) in seen
    assert "tts_stop_hotkey" in seen and "bad" in flashed and "fyi" in flashed
    assert len(flashed) == 8


def test_say_text_failure_is_shown(shell, monkeypatch):
    flashed: list[str] = []
    monkeypatch.setattr(shell.ctx, "flash", flashed.append)

    def boom(_text):
        raise RuntimeError("offline")

    monkeypatch.setattr(shell.engine, "say_text", boom)
    shell._say_text("x")
    assert "offline" in flashed[0]


def test_after_save_pushes_hotwords(shell, monkeypatch):
    pushed: list[int] = []
    monkeypatch.setattr(shell.engine, "apply_hotwords", lambda: pushed.append(1))
    shell._after_save()
    assert pushed == [1]

    def boom():
        raise RuntimeError

    monkeypatch.setattr(shell.engine, "apply_hotwords", boom)
    shell._after_save()


def test_sent_statistics_label(shell):
    shell._on_state({"phase": "recording", "incr": {"published": 3}})
    shell._on_state({"phase": "ready", "incr": {}})
    shell._on_state({"phase": "ready", "incr": {"published": 3, "avg_ms": 9, "retries": 1}})
    assert "3" in shell.window.sent_label.text()


@pytest.mark.parametrize("outcome", ["ok", "reason", "model", "crash"])
def test_toggle_reports_problems(shell, monkeypatch, outcome):
    posted: list = []
    monkeypatch.setattr(app_module, "threading", SimpleNamespace(
        Thread=lambda target, **_k: SimpleNamespace(start=target)))
    monkeypatch.setattr(shell.ctx.bridge, "post", lambda name, data: posted.append(name))

    def toggle():
        if outcome == "model":
            raise EngineError("no model")
        if outcome == "crash":
            raise ValueError("boom")
        return {"reason": "busy"} if outcome == "reason" else {}

    monkeypatch.setattr(shell.engine, "toggle", toggle)
    shell._do_toggle()
    expected = {"ok": [], "reason": ["error"], "model": ["error", "need_model"],
                "crash": ["error"]}
    assert posted == expected[outcome]


def test_autostopped_dictation_says_so_in_the_window_and_on_the_bar(shell, monkeypatch):
    flashed: list[str] = []
    posted: list = []
    monkeypatch.setattr(shell.ctx, "flash", flashed.append)
    monkeypatch.setattr(shell.ctx.bridge, "post", lambda name, data: posted.append((name, data)))
    shell._on_engine_event("dictation_stopped", {"seconds": 30})
    assert flashed == ["30 秒没有新的字，已停止录音"]
    assert posted == [("overlay_note", {"text": flashed[0]})]


@pytest.mark.parametrize("restarting", [False, True])
def test_quit_closes_everything_once(shell, calls, monkeypatch, restarting):
    timers: list = []

    class Timer:
        def __init__(self, seconds, func):
            timers.append(seconds)

        def start(self):
            pass

    monkeypatch.setattr(app_module, "threading", SimpleNamespace(Timer=Timer))
    monkeypatch.setattr(shell.app, "quit", lambda: calls.append("app.quit"))
    shell._soundpad = Recorder(calls, "soundpad")
    shell._quick = Recorder(calls, "quick")

    def boom():
        raise OSError("disk")

    monkeypatch.setattr(shell.ctx, "save_now", boom)
    shell.updates.install_on_exit = boom
    if restarting:
        shell.restart()
    else:
        shell.quit()
    shell.quit()
    assert timers == [app_module.QUIT_WATCHDOG_S] and calls.count("app.quit") == 1
    for expected in ("tray.stop", "vr.close", "pet.close", "quick.close", "soundpad.stop_all"):
        assert expected in calls
    shell.request_quit()
    assert "updates.guard_quit" in calls


def test_stuck_exit_ends_without_crashing():
    """退出时有线程没停下：到点直接结束，退出码是 0，不是访问冲突，也不等那个线程。"""
    code = ("import threading, time\n"
            "from lcsay.ui.app import end_now\n"
            "threading.Thread(target=time.sleep, args=(60,)).start()\n"
            "end_now()\n")
    done = subprocess.run([sys.executable, "-c", code], timeout=50, check=False)
    assert done.returncode == 0


def test_force_exit_does_not_wait_for_a_stuck_log(shell, monkeypatch):
    """硬盘掉线时写日志会一直等：照样得结束。"""
    release = threading.Event()
    did: list[str] = []
    monkeypatch.setattr(app_module, "_log_stuck", lambda: release.wait(30))
    monkeypatch.setattr(app_module, "end_now", lambda: did.append("结束"))
    FORCE_EXIT(shell)
    release.set()
    assert did == ["结束"]


def test_force_exit_reopens_first_when_restarting(shell, monkeypatch):
    did: list[str] = []
    monkeypatch.setattr(app_module, "relaunch", lambda: did.append("重开"))
    monkeypatch.setattr(app_module, "end_now", lambda: did.append("结束"))
    FORCE_EXIT(shell)
    shell.restarting = True
    FORCE_EXIT(shell)
    assert did == ["结束", "重开", "结束"]


def test_about_to_quit_survives_errors(shell, monkeypatch):
    def boom():
        raise RuntimeError

    monkeypatch.setattr(shell.engine, "close", boom)
    shell.telemetry = SimpleNamespace(stop=boom)
    shell._on_about_to_quit()
    monkeypatch.undo()


def test_ui_scale_respects_user_environment(monkeypatch):
    monkeypatch.delenv(app_module.SCALE_ENV, raising=False)
    monkeypatch.delenv(app_module.OUR_SCALE_ENV, raising=False)
    app_module.apply_ui_scale(1.5)
    assert os.environ[app_module.SCALE_ENV] == "1.5"
    app_module.apply_ui_scale(1.0)
    assert app_module.SCALE_ENV not in os.environ
    monkeypatch.setenv(app_module.SCALE_ENV, "2")
    app_module.apply_ui_scale(1.5)
    assert os.environ[app_module.SCALE_ENV] == "2"


def test_relaunch(monkeypatch):
    started: list = []
    monkeypatch.setattr(app_module.subprocess, "Popen", lambda cmd, **_k: started.append(cmd))
    app_module.relaunch(["-v"])
    assert started[0][-2:] == ["lcsay", "-v"] or started[0][-1] == "-v"

    def boom(*_a, **_k):
        raise OSError("nope")

    monkeypatch.setattr(app_module.subprocess, "Popen", boom)
    app_module.relaunch()


def test_load_fonts_and_app_id(qapp, monkeypatch):
    monkeypatch.setattr(app_module, "installed", lambda _chain: None)
    assert app_module._load_fonts()
    monkeypatch.setattr(app_module, "installed", lambda _chain: set())
    assert app_module._load_fonts() == QApplication.font().family()
    app_module._set_app_id()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    app_module._set_app_id()


class FakeShell:
    fail = False
    restarting = False
    made: list

    def __init__(self, app, verbose, boot):
        if FakeShell.fail:
            raise RuntimeError("cannot start")
        self.restarting = FakeShell.restarting
        FakeShell.made.append(self)

    def start(self, on_first_frame, fade):
        on_first_frame()

    def quit(self):
        pass


@pytest.mark.parametrize("fail, restarting, native", [
    (False, False, True), (False, True, False), (True, False, False)])
def test_main(qapp, monkeypatch, fail, restarting, native):
    events: list[str] = []
    FakeShell.fail, FakeShell.restarting, FakeShell.made = fail, restarting, []
    monkeypatch.setattr(app_module, "LcsayQtApp", FakeShell)
    for name in ("setup_logging", "_set_app_id", "warm_in_background"):
        monkeypatch.setattr(app_module, name, lambda *_a, **_k: None)
    monkeypatch.setattr(app_module, "apply_ui_scale", lambda _s: None)
    monkeypatch.setattr(app_module.QGuiApplication, "setHighDpiScaleFactorRoundingPolicy",
                        lambda _p: None)
    for name in ("setApplicationName", "setQuitOnLastWindowClosed", "setWindowIcon"):
        monkeypatch.setattr(qapp, name, lambda _v: None, raising=False)
    monkeypatch.setattr(qapp, "exec", lambda: 0, raising=False)
    monkeypatch.setattr(app_module.winsplash, "wait_shown", lambda: 5.0 if native else None)
    monkeypatch.setattr(app_module.winsplash, "stats",
                        lambda: (3, 20.0, 1.0, [(50.0, 10.0)]) if native else None)
    monkeypatch.setattr(app_module.winsplash, "close", lambda: events.append("closed"))
    monkeypatch.setattr(app_module, "show_splash",
                        lambda _a: SimpleNamespace(close=lambda: events.append("splash")))
    monkeypatch.setattr(app_module.QMessageBox, "critical", lambda *_a: events.append("box"))
    monkeypatch.setattr(app_module, "relaunch", lambda _a: events.append("relaunch"))
    monkeypatch.setattr(app_module.logging, "shutdown", lambda: None)

    code = app_module.main(["--smoke-ui"])
    assert code == (1 if fail else 0)
    assert ("box" in events) is fail
    assert ("relaunch" in events) is restarting
    assert ("splash" in events) is (not native)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
