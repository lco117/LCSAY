"""Linux 上的截屏和 VR 纹理。换算哪都能跑；真截屏的要有 X11，CI 里单独起一个虚拟屏幕。"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QWidget

from lcsay.linux import screen, x11
from lcsay.linux.paths import copy_out

BLUE, GREEN, RED = QColor(20, 40, 250), QColor(10, 200, 30), QColor(240, 30, 20)


def bgr(color: QColor) -> list[int]:
    return [color.blue(), color.green(), color.red()]


def _on_x11() -> bool:
    if sys.platform != "linux" or os.environ.get("QT_QPA_PLATFORM") != "xcb":
        return False
    return x11.screen_area()[2] > 0


needs_x11 = pytest.mark.skipif(not _on_x11(), reason="没有 X11")


def test_wayland_is_told_from_x11():
    assert screen.is_wayland({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"})
    assert screen.is_wayland({"XDG_SESSION_TYPE": "wayland"})
    assert not screen.is_wayland({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"})


def test_wayland_region_follows_the_scale(monkeypatch):
    """屏幕放大 1.5 倍：X11 说 1000×600，截出来是 1500×900。"""
    whole = np.zeros((900, 1500, 3), np.uint8)
    whole[150:300, 300:600] = 200
    monkeypatch.setattr(screen, "is_wayland", lambda: True)
    monkeypatch.setattr(screen, "desktop", lambda: whole)
    monkeypatch.setattr(x11, "screen_area", lambda: (0, 0, 1000, 600))
    cut = screen.region((200, 100, 400, 200))
    assert cut.shape == (150, 300, 3) and cut.min() == 200


def test_snapshot_scales_the_selection():
    from lcsay.ui.ocr_select import Snapshot

    frame = np.zeros((900, 1500, 3), np.uint8)
    frame[150:300, 300:600] = 200
    shot = Snapshot(frame, 0, 0, (1.5, 1.5))
    assert shot.crop((200, 100, 400, 200)).min() == 200
    assert shot.source((200, 100, 400, 200)).width() == 300


def test_pids_inside_a_container(tmp_path):
    (tmp_path / "70").mkdir()
    (tmp_path / "70" / "status").write_text("Name:\tVRChat.exe\nNSpid:\t70\t12\n")
    assert screen._all_pids({70, 71}, tmp_path) == {70, 71, 12}


def test_copy_out_takes_the_bindings_along(tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    for name in ("actions.json", "bindings_a.json", "x.png"):
        (source / name).write_text(name)
    copied = copy_out(source / "actions.json", tmp_path / "out")
    assert copied.read_text() == "actions.json"
    assert {p.name for p in copied.parent.iterdir()} == {"actions.json", "bindings_a.json"}
    assert copy_out(source / "x.png", tmp_path / "out").name == "x.png"


# ---------------------------------------------------------------- 真截屏

@pytest.fixture
def painted(qtbot):
    made = []

    def make(color: QColor, box: QRect) -> QWidget:
        window = QWidget(None, Qt.WindowType.FramelessWindowHint)
        window.setStyleSheet(f"background: {color.name()}")
        window.setGeometry(box)
        qtbot.addWidget(window)
        window.show()
        qtbot.waitExposed(window)
        qtbot.wait(200)
        made.append(window)
        return window

    return make


@needs_x11
def test_grab_sees_what_is_on_the_screen(painted, monkeypatch):
    from lcsay.screen import grab

    monkeypatch.setattr(screen, "is_wayland", lambda: False)
    painted(BLUE, QRect(100, 80, 400, 300))
    frame = grab((150, 100, 350, 200))
    assert frame.shape == (100, 200, 3) and frame.flags.writeable
    assert (frame == bgr(BLUE)).all()
    whole = grab(None)
    assert whole.shape[:2] == (x11.screen_area()[3], x11.screen_area()[2])
    assert whole[90, 110].tolist() == bgr(BLUE)


@needs_x11
def test_own_window_is_found_and_grabbed(painted):
    from lcsay.screen import blank, window_grabber, window_of

    painted(GREEN, QRect(0, 0, 330, 210))
    big = painted(BLUE, QRect(50, 50, 640, 400))
    inner = QWidget(big)
    inner.setStyleSheet(f"background: {RED.name()}")
    inner.setGeometry(0, 0, 100, 100)
    inner.show()
    QGuiApplication.processEvents()
    big.repaint()
    assert window_of({os.getpid()}) == int(big.winId())
    assert window_of({1}) is None
    grabber = window_grabber()
    for _ in range(20):
        frame = grabber.grab(int(big.winId()))
        if frame is not None:
            break
        QGuiApplication.processEvents()
    assert frame.shape == (400, 640, 4) and not blank(frame)
    assert frame[50, 50, :3].tolist() == bgr(RED) and frame[300, 300, :3].tolist() == bgr(BLUE)
    assert grabber.grab(0x7FFFFFF) is None and "X11" in grabber.how
    grabber.close()


@needs_x11
def test_picker_hands_over_what_was_under_the_box(painted, qtbot, monkeypatch):
    from lcsay.ui.ocr_select import RegionPicker, window_physical

    monkeypatch.setattr(screen, "is_wayland", lambda: False)
    painted(BLUE, QRect(100, 80, 400, 300))
    done: list = []
    picker = RegionPicker(done.append, on_blind=lambda: done.append("blind"))
    picker.start()
    layer = picker.layers[0]
    qtbot.waitExposed(layer)
    qtbot.wait(300)
    assert window_physical(int(layer.winId())) == (0, 0, *x11.screen_area()[2:])
    fingers = x11.Display()

    def send(kind: int, detail: int, x: int = 0, y: int = 0) -> None:
        import ctypes

        fingers._do("test_fake_input", (x11._U8, kind), (x11._U8, detail), (x11._U32, 0),
                    (x11._U32, fingers.root), (ctypes.c_int16, x), (ctypes.c_int16, y),
                    (x11._U8, 0), library="libxcb-xtest.so.0")
        qtbot.wait(80)

    send(6, 0, 150, 120)
    send(4, 1)
    send(6, 0, 350, 220)
    send(5, 1)
    fingers.close()
    qtbot.waitUntil(lambda: bool(done), timeout=3000)
    assert done[0].physical == (150, 120, 350, 220)
    assert (done[0].frame == bgr(BLUE)).all()


@needs_x11
def test_vr_texture_survives_the_round_trip(qapp):
    from lcsay.ui.vr.gl import TextureUploader

    uploader = TextureUploader()
    for size in ((64, 40), (64, 40), (31, 17)):         # 换大小时要换一张新的
        image = QImage(*size, QImage.Format.Format_ARGB32)
        image.fill(BLUE)
        painter = QPainter(image)
        painter.fillRect(0, 0, size[0], 5, RED)         # 上面红、下面蓝：反了看得出来
        painter.end()
        texture = uploader.upload("bar", image)
        uploader.flush()
        frame = uploader.read_view(texture)
        assert frame.shape == (size[1], size[0], 3)
        assert frame[2, 2].tolist() == bgr(RED) and frame[-2, -2].tolist() == bgr(BLUE)
    uploader.close()


# ---------------------------------------------------------------- 请桌面截（假的桌面服务）

SYSTEM_PYTHON = "/usr/bin/python3"


def _has_portal_parts() -> bool:
    if sys.platform != "linux" or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return False
    return subprocess.run([SYSTEM_PYTHON, "-c", "import dbus; from gi.repository import GLib"],
                          capture_output=True).returncode == 0


needs_bus = pytest.mark.skipif(not _has_portal_parts(), reason="没有 D-Bus 会话")


@pytest.fixture
def portal(tmp_path):
    running = []

    def start(code: int) -> None:
        picture = QImage(300, 200, QImage.Format.Format_RGB32)
        picture.fill(GREEN)
        picture.save(str(tmp_path / "shot.png"))
        running.append(subprocess.Popen(
            [SYSTEM_PYTHON, str(Path(__file__).with_name("fake_portal.py")),
             str(tmp_path / "shot.png"), str(code)],
            stdout=subprocess.PIPE, text=True, env={**os.environ, "TMPDIR": str(tmp_path)}))
        assert running[-1].stdout.readline().strip() == "ready"

    yield start
    for process in running:
        process.kill()
        process.wait()


@needs_bus
def test_portal_screenshot_is_read_and_removed(portal, qapp, tmp_path):
    from lcsay.linux.portal import screenshot

    portal(0)
    frame = screenshot(5000)
    assert frame.shape == (200, 300, 3) and (frame == bgr(GREEN)).all()
    assert [p.name for p in tmp_path.glob("*.png")] == ["shot.png"]     # 截的那张删掉了
    got: list = []
    worker = threading.Thread(target=lambda: got.append(screenshot(5000)))
    worker.start()
    worker.join(8)
    assert got and got[0].shape == (200, 300, 3)                        # 别的线程也行


@needs_bus
def test_portal_refused(portal, qapp):
    from lcsay.linux.portal import screenshot

    portal(1)
    assert screenshot(5000) is None


@needs_bus
def test_desktop_without_a_portal(qapp):
    from lcsay.linux.portal import screenshot

    assert screenshot(1000) is None
