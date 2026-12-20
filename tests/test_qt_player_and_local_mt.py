"""回放条（假播放器）和翻译页的本地模型下载 / 加载流程（不联网、不起进程）。"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from lcsay import local_models
from lcsay.i18n import current_language, set_language
from lcsay.models import DownloadCanceled
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.history import player as playbar
from lcsay.ui.pages import translate as translate_page


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(ui_lang="zh"))
    yield context
    context._save_timer.stop()
    set_language(previous)


class FakePlayer:
    def __init__(self):
        self.playing = self.paused = False
        self.duration, self.position = 2.0, 0.5
        self.ok = True
        self.device, self.volume = "", 1.0
        self.cable_failed = False

    def play(self, _pcm, cable=False):
        self.playing = self.ok
        return self.ok

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def set_device(self, _name):
        return self.ok

    def stop(self):
        self.playing = False


def test_player_bar(qtbot, ctx, monkeypatch):
    monkeypatch.setattr(playbar, "list_output_devices", lambda: [{"name": "喇叭"}])
    fake = FakePlayer()
    ctx.engine = SimpleNamespace(player=fake)
    bar = playbar.PlayerBar(ctx)
    qtbot.addWidget(bar)
    pcm = np.zeros(10, np.float32)
    clips = [(1, ("甲", lambda: None)), (2, ("乙", lambda: pcm)), (3, ("", lambda: pcm))]
    bar.press(1, lambda: bar.play(clips, owner="all"))
    assert bar.is_current(2) and bar.is_current("all")
    bar.press(2, lambda: None)
    assert bar.paused
    bar.press(2, lambda: None)
    bar._tick()
    fake.playing = False
    bar._tick()                                     # 接着放下一段
    fake.playing = False
    bar._tick()                                     # 放完收起
    bar.toggle_pause()
    bar.play([(9, ("空", lambda: None))])
    fake.ok = False
    bar.play(clips)
    ctx.settings.playback_device = "喇叭"
    ctx.settings_changed.emit("playback_device")
    ctx.settings_changed.emit("other")
    ctx.engine = SimpleNamespace()
    bar._tick()

    combo = playbar.output_combo(ctx, bar)
    combo.setCurrentIndex(1)
    combo.setCurrentIndex(0)
    ctx.settings.playback_device = "拔掉的"
    playbar.fill_output_combo(ctx, combo)
    assert combo.findData("拔掉的") >= 0

    button = bar.volume
    bar.show()
    button._toggle_mute()
    button._toggle_mute()
    button.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1), QPointF(1, 1)))
    popup = button.popup
    popup.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1), QPointF(1, 1)))
    button.slider.setValue(40)
    for delta in (120, -120):
        QApplication.sendEvent(button, QWheelEvent(
            QPointF(1, 1), QPointF(1, 1), QPoint(), QPoint(0, delta),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False))
    popup.leaveEvent(popup_leave())
    button.leaveEvent(popup_leave())
    button.slider.setSliderDown(True)
    button._close_popup()
    button.slider.setSliderDown(False)
    button._close_popup()
    bar.hide()
    bar.stop()


def popup_leave():
    from PySide6.QtCore import QEvent

    return QEvent(QEvent.Type.Leave)


class Inline:
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def test_local_model_download_and_load(qtbot, ctx, monkeypatch):
    from lcsay.ui.main_window import MainWindow

    main = MainWindow(ctx)
    qtbot.addWidget(main)
    main.show_page_key("translate")
    page = main.current_page
    flashed: list = []
    monkeypatch.setattr(ctx, "flash", flashed.append)
    monkeypatch.setattr(translate_page, "threading",
                        SimpleNamespace(Thread=Inline, Event=__import__("threading").Event))
    monkeypatch.setattr(translate_page, "delete_local_mt", lambda _q: None)
    outcome: list = [None]

    def ensure_runtime(progress, cancel=None):
        if outcome[0]:
            raise outcome[0]
        progress(5, 10)
        return {"tag": "b1"}

    def download_model(_quant, progress, cancel=None):
        progress(10, 10)
        return {"bytes": 1 << 30}

    monkeypatch.setattr(local_models, "ensure_runtime", ensure_runtime)
    monkeypatch.setattr(local_models, "download_model", download_model)

    def settle():
        for _ in range(3):
            QApplication.processEvents()

    for error in (None, DownloadCanceled("x"), OSError("no space")):
        outcome[0] = error
        page._mt_local_download()
        settle()
        assert not page._mt_downloading
    page._mt_local_cancel()
    page._mt_downloading = True
    page._mt_cancel = __import__("threading").Event()
    page._mt_local_cancel()
    page._mt_local_download()                       # 正在下：忽略
    page._mt_local_delete()
    page._mt_downloading = False

    page._mt_local_load()                           # 没引擎
    unloaded: list = []
    results: list = [{"ok": True, "base_url": "http://127.0.0.1:1/v1", "port": 1, "ready_s": 2},
                     {"ok": False, "error": "oom"}]
    ctx.engine = SimpleNamespace(load_local_model=lambda: results.pop(0),
                                 unload_local_model=lambda: unloaded.append(1))
    for _ in range(3):                              # 第三次 pop 空列表 → 走异常分支
        page._mt_local_load()
        settle()
    page._release_mt_local()
    page._mt_local_delete()
    assert unloaded and flashed
    ctx.engine = None
    main.allow_close()
    main.close()
