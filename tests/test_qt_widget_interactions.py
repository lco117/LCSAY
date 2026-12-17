"""鼠标键盘操作类控件：VR 判定区编辑器、音效板的热键录制与拖放、更新卡片的下载安装。"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QHelpEvent,
    QKeyEvent,
    QMouseEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from lcsay import soundpad
from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import updates as updates_module
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.pages import sounds as sounds_module
from lcsay.ui.widgets import zone_view
from lcsay.update import Asset, ReleaseInfo, UpdateError
from lcsay.vr.shortcuts import GESTURES, Shortcut

LEFT, NOMOD = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture(autouse=True)
def chinese(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    yield
    set_language(previous)


def mouse(widget, kind, point, button=LEFT, mods=NOMOD):
    point = QPointF(point)
    event = QMouseEvent(kind, point, widget.mapToGlobal(point), button, button, mods)
    QApplication.sendEvent(widget, event)


def key(widget, code, mods=NOMOD, text=""):
    QApplication.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, code, mods, text))


PRESS, MOVE_, RELEASE = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove,
                         QEvent.Type.MouseButtonRelease)


# ---------------------------------------------------------------- 判定区编辑器
def test_zone_view_mouse_keys_and_painting(qtbot):
    view = zone_view.ZoneView()
    qtbot.addWidget(view)
    view.resize(700, 460)
    view.show()
    item = Shortcut("a", pos=(0.0, 0.0, 0.0), size=(0.2, 0.2, 0.2))
    boxed = replace(item, id="b", shape="box", pos=(0.3, -0.2, 0.1), mirror=True, anchor="body")
    view.show_items([item, boxed], "a")
    view.hands = {"left": (-0.2, -0.2, 0.2), "right": (0.2, -0.2, 0.2)}
    edited, picked, committed = [], [], []
    view.edited.connect(edited.append)
    view.picked.connect(picked.append)
    view.committed.connect(lambda: committed.append(1))

    for tool, code in ((zone_view.MOVE, Qt.Key.Key_W), (zone_view.ROTATE, Qt.Key.Key_E),
                       (zone_view.SCALE, Qt.Key.Key_R)):
        key(view, code)
        assert view.tool == tool
        view.grab()
        length = view._meters(zone_view.HANDLE_PX, item.pos)
        for axis_index, axis in enumerate(view.axes(view.current())):
            current = view.current()
            if tool == zone_view.ROTATE:
                spot = view.project(view.ring(current.pos, axis, length)[7])
            else:
                spot = view.project(zone_view.add(current.pos, zone_view.mul(axis, length * 0.8)))
            mouse(view, MOVE_, spot, Qt.MouseButton.NoButton)
            if view.handle_at(spot) is None:
                continue
            mouse(view, PRESS, spot)
            mouse(view, MOVE_, spot + QPointF(30, 20), mods=CTRL if axis_index else NOMOD)
            view.grab()
            mouse(view, RELEASE, spot + QPointF(30, 20))
        center = view.project(view.current().pos)
        if view.handle_at(center) == 3:
            mouse(view, PRESS, center)
            mouse(view, MOVE_, center + QPointF(-25, 15))
            mouse(view, RELEASE, center)
    assert edited and committed
    key(view, Qt.Key.Key_A)

    other = view.project(view.items[1].pos)
    mouse(view, PRESS, other)
    mouse(view, RELEASE, other)
    assert view.zone_at(QPointF(-500, -500)) == ""
    for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton,
                   Qt.MouseButton.MiddleButton):
        mouse(view, PRESS, QPointF(30, 300), button)
        mouse(view, MOVE_, QPointF(120, 340), button)
        mouse(view, RELEASE, QPointF(120, 340), button)

    for index in range(6):
        view.set_view("free")
        _depth, at, name, _axis, _positive = view.cone_points()[index]
        QApplication.sendEvent(view, QHelpEvent(QEvent.Type.ToolTip, at.toPoint(),
                                                view.mapToGlobal(at.toPoint())))
        mouse(view, PRESS, at)
        view.grab()
        assert name in zone_view.VIEWS
    middle = view._compass_center()
    mouse(view, PRESS, middle)
    view.grab()
    mouse(view, PRESS, middle + QPointF(0, 50))
    QApplication.sendEvent(view, QHelpEvent(QEvent.Type.ToolTip, QPoint(1, 200),
                                            view.mapToGlobal(QPoint(1, 200))))

    for delta in (600, -600):
        wheel = QWheelEvent(QPointF(100, 100), QPointF(100, 100), QPoint(0, 0), QPoint(0, delta),
                            Qt.MouseButton.NoButton, NOMOD, Qt.ScrollPhase.NoScrollPhase, False)
        view.setFocus()
        QApplication.sendEvent(view, wheel)
    view.clearFocus()
    QApplication.sendEvent(view, wheel)

    for gesture, _label in GESTURES:
        view.show_items([replace(item, gesture=gesture, mirror=True)], "a")
        view.grab()
    view.show_items([], "")
    assert view.handle_at(QPointF(0, 0)) is None
    view.grab()


# ---------------------------------------------------------------- 音效板
def test_hotkey_button_records(qtbot):
    button = sounds_module.HotkeyButton("")
    qtbot.addWidget(button)
    button.show()
    seen: list = []
    button.on_change = seen.append
    button.on_done = lambda: seen.append("done")
    key(button, Qt.Key.Key_A)                               # 没在录
    button.click()
    assert button.recording
    key(button, Qt.Key.Key_Control, CTRL)
    QApplication.sendEvent(button, QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Escape,
                                             NOMOD))
    key(button, Qt.Key.Key_K, CTRL, "k")
    assert button.spec == "ctrl+k" and seen[0] == "ctrl+k"
    button.click()
    key(button, Qt.Key.Key_Escape)
    assert button.spec == "ctrl+k"
    button.click()
    key(button, Qt.Key.Key_Delete)
    assert button.spec == ""
    button.click()
    key(button, Qt.Key.Key_unknown)
    button.setFocus()
    button.clearFocus()
    QApplication.sendEvent(button, QEvent(QEvent.Type.FocusOut))


def test_drag_handle_name_field_and_drop_zone(qtbot, tmp_path):
    moves: list = []
    handle = sounds_module.DragHandle(lambda y: moves.append("press"),
                                      lambda y: moves.append("move"),
                                      lambda: moves.append("drop"))
    qtbot.addWidget(handle)
    mouse(handle, PRESS, QPointF(5, 5))
    mouse(handle, MOVE_, QPointF(5, 30))
    mouse(handle, RELEASE, QPointF(5, 30))
    assert moves == ["press", "move", "drop"]

    folder = tmp_path / "pack"
    folder.mkdir()
    (folder / "b.wav").write_bytes(b"x")
    (folder / "note.txt").write_bytes(b"x")
    assert sounds_module.audio_paths([str(folder), "c.mp3"]) == [str(folder / "b.wav"), "c.mp3"]

    got: list = []
    zone = sounds_module.DropZone(got.extend, lambda: got.append("browse"))
    qtbot.addWidget(zone)
    zone.resize(300, 80)
    zone.show()
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(folder / "b.wav"))])
    for payload in (data, QMimeData()):
        enter = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, payload, LEFT, NOMOD)
        zone.dragEnterEvent(enter)
        zone.grab()
        zone.dragLeaveEvent(QDragLeaveEvent())
        drop = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, payload, LEFT, NOMOD)
        zone.dropEvent(drop)
    QApplication.sendEvent(zone, QEvent(QEvent.Type.Enter))
    zone.grab()
    QApplication.sendEvent(zone, QEvent(QEvent.Type.Leave))
    mouse(zone, RELEASE, QPointF(10, 10))
    assert got[-1] == "browse" and len(got) >= 2


def test_sounds_page_rows(qtbot, monkeypatch):
    items = [{"id": c, "file": f"{c}.wav", "name": c, "hotkey": ""} for c in "ab"]
    ctx = AppContext(Settings(soundpad_items=items))
    page = sounds_module.SoundsPage(ctx, PAGES[page_index("sounds")])
    qtbot.addWidget(page)
    page.resize(900, 900)
    page.show()
    pad = SimpleNamespace(apply_volume=lambda: None, set_volume=lambda *_a: None,
                          duration=lambda _i: 3.0,
                          state=lambda i: ({"a": "playing", "b": "paused"}[i], 0.5),
                          playing={"a"}, stop=lambda *_a: None,
                          progress=lambda _i: 0.5, is_playing=lambda _i: _i == "a",
                          remaining=lambda _i: 1.0, position=lambda _i: 1.0,
                          toggle=lambda *_a: None, play=lambda *_a: None, stop_all=lambda: None)
    ctx.soundpad = lambda: pad
    ctx.hotkeys = SimpleNamespace(notes={"sound:a": ("被占用了", False)})
    page._tick()
    page._apply_volume()
    page._set_volume("a", 2.0)
    page._set_volume("zzz", 1.0)
    page._set_hotkey("a", "ctrl+1")
    page._set_hotkey("zzz", "x")
    page.rebuild_later()
    page._record_hotkey("zzz", page.rows[0])
    page._record_hotkey("a", page.rows[0])
    page._rename("a", "新名字")
    page._rename("a", " ")
    name = page.findChild(sounds_module.NameField)
    name.start()
    name.edit.setText("改名")
    name.commit()
    name.commit()
    name.start()
    key(name.edit, Qt.Key.Key_Escape)
    mouse(name.label, QEvent.Type.MouseButtonDblClick, QPointF(2, 2))
    name.commit()
    page._open_menu("a", page.rows[0])
    page._open_menu("zzz", page.rows[0])
    page._delete("zzz")
    page._delete("b")
    assert [i["id"] for i in ctx.settings.soundpad_items] == ["a"]
    monkeypatch.setattr(sounds_module.QFileDialog, "getOpenFileNames",
                        lambda *_a, **_k: (["bad1.xyz", "b2.xyz", "b3.xyz", "b4.xyz"], ""))
    page.import_dialog()
    for combo in page.findChildren(sounds_module.Combo):
        for index in range(combo.count()):
            combo.setCurrentIndex(index)
            combo.activated.emit(index)
    page._chosen(page.findChildren(sounds_module.Combo)[0], "soundpad_bogus") if (
        page.findChildren(sounds_module.Combo)) else None
    assert soundpad.EXTENSIONS
    ctx._save_timer.stop()


# ---------------------------------------------------------------- 更新
class Updater:
    current_version = "1.1.0"
    home = "https://example.invalid"

    def __init__(self, package):
        self.package = package
        self.installable = True
        self.check_result: object = None
        self.apply_error: Exception | None = None
        self.download_result: Exception | None = None

    def check(self, manual=False, poll=False):
        if isinstance(self.check_result, Exception):
            raise self.check_result
        return self.check_result

    def fetch_changelog(self, _info):
        raise OSError("offline")

    def can_auto_install(self, _info):
        return self.installable

    def download(self, _info, progress=None, cancel=None):
        if self.download_result:
            raise self.download_result
        return self.package

    def verify_package(self, _info, _path):
        return True

    def apply(self, _path, restart=True, **_kw):
        if self.apply_error:
            raise self.apply_error
        return {}


def release(tag="v2.0.0"):
    asset = Asset("LCSAY.zip", 100, "https://example.invalid/x.zip")
    return ReleaseInfo(tag=tag, version=tag[1:], name=tag, notes="n",
                       published_at="2026-12-03T00:00:00Z",
                       html_url="https://example.invalid/r", zip_asset=asset)


class Inline:
    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def update(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(updates_module, "QUIT_DELAY_MS", 1)
    opened: list[str] = []                                  # 别真弹浏览器
    monkeypatch.setattr(updates_module.webbrowser, "open", opened.append)
    monkeypatch.setattr(updates_module, "threading", SimpleNamespace(
        Thread=Inline, Event=updates_module.threading.Event))
    ctx = AppContext(Settings(ui_lang="zh"))
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    package = tmp_path / "download.zip"
    package.write_bytes(b"package")
    updater = Updater(package)
    controller = updates_module.UpdateController(ctx, window, lambda: None, updater=updater)
    window.show()
    yield SimpleNamespace(ctx=ctx, window=window, ctl=controller, updater=updater,
                          package=package, opened=opened)
    controller.close()
    window.allow_close()
    window.close()
    ctx._save_timer.stop()


def test_check_results_are_reported(update):
    ctl, updater = update.ctl, update.updater
    said: list = []
    update.ctx.status.connect(said.append)
    for result in (None, UpdateError("no route"), RuntimeError("boom")):
        updater.check_result = result
        ctl._check_worker(manual=True)
        QApplication.processEvents()
    updater.check_result = release()
    update.ctx.settings.skipped_version = "2.0.0"
    ctl._check_worker()
    update.ctx.settings.skipped_version = ""
    ctl.auto_check()
    ctl.manual_check()
    ctl.schedule_check()
    QApplication.processEvents()
    assert said


def test_toast_buttons_and_changelog(update):
    ctl = update.ctl
    ctl.show_toast(release())
    ctl.open_changelog()
    ctl.open_changelog()
    ctl._on_notes({"tag": "other"})
    assert ctl.status_text() == ""                          # 还没下载，关于页没有状态句
    ctl.remind_later()
    ctl.show_toast(release())
    ctl.skip_version()
    assert update.ctx.settings.skipped_version == "2.0.0"
    ctl._on_close()
    ctl._retranslate()
    update.updater.installable = False
    ctl.show_toast(release("v2.1.0"))
    assert not update.opened
    ctl.start_download()                                    # 不能自动安装 → 打开下载页
    assert update.opened == ["https://example.invalid/r"]


def test_download_states_and_install(update, monkeypatch):
    ctl, updater = update.ctl, update.updater
    ctl.show_toast(release())
    for phase in ("downloading", "verifying", "staged"):
        ctl.busy, ctl.silent = True, True
        ctl.progress = SimpleNamespace(phase=phase, percent=50.0, total=100, done=50, route="r")
        ctl._on_progress()
        ctl.status_text()
    ctl._on_primary()                                       # 下载中 → 取消
    ctl.failed("x", canceled=True)
    ctl.busy, ctl.silent = True, True
    ctl.failed("x")
    ctl._quit_when_ready = lambda: None
    ctl.busy, ctl.silent = True, True
    ctl.failed("x")
    ctl.busy, ctl.silent = False, False
    ctl._on_progress()
    ctl._quit_when_ready = None

    updater.download_result = UpdateError("bad")
    ctl.start_download()
    QApplication.processEvents()
    updater.download_result = RuntimeError("odd")
    ctl.start_download()
    QApplication.processEvents()
    updater.download_result = None
    ctl.start_download(silent=True)
    QApplication.processEvents()
    ctl._hold(update.package)
    ctl.status_text()
    assert ctl.pending is not None
    ctl._on_screen("v2.0.0")
    answers = [False]
    update.ctx.host.choice = lambda *_a, on_done=None, **_k: on_done and on_done(
        answers.pop(0) if answers else True)
    update.ctx.host.when_free = lambda run: run()
    ctl._on_primary()
    for error in (UpdateError("apply"), RuntimeError("apply"), None):
        updater.apply_error = error
        if ctl.pending is None:
            ctl._hold(update.package)
        ctl.start_download()
        QApplication.processEvents()
    ctl._hold(update.package)
    update.package.write_bytes(b"changed")
    assert not ctl.install_on_exit()
    ctl._hold(update.package)
    updater.apply_error = UpdateError("x")
    update.ctx.settings.auto_update = True
    assert not ctl.install_on_exit()
    ctl._hold(update.package)
    update.package.unlink()
    ctl.start_download()
    update.package.write_bytes(b"p")
    assert not ctl._remember(update.package.with_name("missing"))
    monkeypatch.setattr(updates_module, "consume_update_result",
                        lambda: {"ok": False, "message": "disk"})
    ctl.report_last_failure()
    ctl.finish({})
    host = QWidget()
    ctl.toast.eventFilter(host, QEvent(QEvent.Type.Resize))
    ctl.toast.place()
