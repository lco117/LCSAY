"""Linux 版：文件夹位置、Proton 路径、进程表、显示语言。都是纯函数，在 Windows 上也能跑。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lcsay import fonts, i18n
from lcsay.linux import desktop, paths, process

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="只在 Linux 上")


def make_prefix(library: Path) -> Path:
    prefix = library / "steamapps" / "compatdata" / paths.VRCHAT_APP / "pfx"
    paths.vrchat_data(prefix).mkdir(parents=True)
    return prefix


def test_data_home_follows_xdg(tmp_path):
    assert paths.data_home({"XDG_DATA_HOME": "/data"}, tmp_path) == Path("/data")
    default = tmp_path / ".local" / "share"
    assert paths.data_home({}, tmp_path) == default
    assert paths.data_home({"XDG_DATA_HOME": "relative"}, tmp_path) == default


def test_finds_vrchat_on_another_disk(tmp_path):
    steam = tmp_path / ".local" / "share" / "Steam"
    disk = tmp_path / "games disk"
    (steam / "steamapps").mkdir(parents=True)
    prefix = make_prefix(disk)
    escaped = str(disk).replace("\\", "\\\\")
    (steam / "steamapps" / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n"1"\n{{\n"path"\t\t"{escaped}"\n}}\n}}', encoding="utf-8")
    assert paths.steam_libraries(tmp_path) == [steam, disk]
    assert paths.vrchat_log_dir(tmp_path) == paths.vrchat_data(prefix)


def test_log_dir_without_steam_is_the_usual_place(tmp_path):
    assert paths.vrchat_prefix(tmp_path) is None
    assert paths.VRCHAT_APP in paths.vrchat_log_dir(tmp_path).parts


def test_wine_paths():
    prefix = Path("/pfx")
    assert paths.from_wine(r"Z:\home\me\pics", prefix) == Path("/home/me/pics")
    assert paths.from_wine(r"C:\users\a", prefix) == Path("/pfx/drive_c/users/a")
    if sys.platform == "linux":                 # 在 Windows 上 `d:` 会被当成真的盘符
        assert paths.from_wine(r"D:\pics", prefix) == Path("/pfx/dosdevices/d:/pics")
    assert paths.from_wine("/home/me", prefix) == Path("/home/me")


def test_photo_dir(tmp_path):
    pictures = tmp_path / "Pictures"
    assert paths.vrchat_photo_dir("", pictures, tmp_path) == pictures / "VRChat"
    prefix = make_prefix(tmp_path / ".local" / "share" / "Steam")
    inside = prefix / "drive_c" / "users" / "steamuser" / "Pictures" / "VRChat"
    assert paths.vrchat_photo_dir("", pictures, tmp_path) == inside
    assert paths.vrchat_photo_dir(r"Z:\photos", pictures, tmp_path) == Path("/photos")


@pytest.mark.parametrize(("cmdline", "comm", "name"), [
    (b"Z:\\steam\\VRChat.exe\0--no-vr\0", "VRChat.exe", "vrchat.exe"),
    (b"/usr/bin/python3\0-m\0lcsay\0", "python3", "python3"),
    (b"", "kworker/0:1\n", "kworker/0:1"),
])
def test_exe_name(cmdline, comm, name):
    assert process.exe_name(cmdline, comm) == name


def test_process_table_skips_what_it_cannot_read(tmp_path):
    good = tmp_path / "42"
    good.mkdir()
    (good / "cmdline").write_bytes(b"/opt/game\0")
    (good / "comm").write_text("game\n", encoding="utf-8")
    (tmp_path / "43").mkdir()                   # 刚退出：文件已经没了
    (tmp_path / "self").mkdir()
    assert process.process_table(tmp_path) == {42: "game"}


@pytest.mark.parametrize(("env", "code"), [
    ({"LANG": "zh_CN.UTF-8"}, "zh"),
    ({"LANG": "en_US.UTF-8", "LANGUAGE": "ja:en"}, "ja"),
    ({"LANG": "C.UTF-8", "LANGUAGE": "ja"}, "en"),
    ({"LANG": "fr_FR.UTF-8"}, "en"),
    ({"LC_ALL": "ko_KR.UTF-8", "LANG": "de_DE.UTF-8"}, "ko"),
    ({}, "en"),
])
def test_display_language(env, code):
    assert i18n._language_from_env(env) == code


def test_fonts_put_the_right_region_first():
    assert fonts.linux_families("ja")[0] == "Noto Sans CJK JP"
    assert fonts.linux_families("en")[0] == "Noto Sans"


def test_prefers_x11_but_listens_to_the_user():
    env = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
    desktop.prefer_x11(env)
    assert env["QT_QPA_PLATFORM"] == "xcb;wayland"
    for untouched in ({"DISPLAY": ":0", "QT_QPA_PLATFORM": "wayland"}, {"WAYLAND_DISPLAY": "w"}):
        before = dict(untouched)
        desktop.prefer_x11(untouched)
        assert untouched == before


@linux_only
def test_config_is_private(tmp_path):
    """这边还没有加密：密钥是明文，至少别人读不到。"""
    from lcsay.settings import Settings

    path = tmp_path / "config.json"
    Settings(api_key="sk-test").save(path)
    assert path.stat().st_mode & 0o077 == 0


@linux_only
def test_screen_functions_do_not_crash_without_a_screen(monkeypatch):
    from lcsay import screen
    from lcsay.linux import x11

    monkeypatch.setenv("DISPLAY", ":4242")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    monkeypatch.setattr(x11, "_shared", None)
    assert screen.grab(None) is None and screen.cursor_free()
    assert screen.window_of({1}) is None
    grabber = screen.window_grabber()
    assert grabber.grab(1) is None and "X11" in grabber.how
    grabber.close()


@linux_only
def test_without_x11_hotkeys_and_paste_give_up_quietly(monkeypatch):
    from lcsay import outputs
    from lcsay.hotkey import HotkeyError, HotkeyListener, is_free
    from lcsay.linux import x11

    monkeypatch.setenv("DISPLAY", ":4242")
    monkeypatch.setattr(x11, "_shared", None)
    listener = HotkeyListener("ctrl+alt+t", lambda: None)
    listener.start()
    with pytest.raises(HotkeyError, match="X11"):
        listener.wait_ready()
    listener.stop()
    assert not is_free("ctrl+alt+t")
    assert not outputs.send_ctrl_v() and not outputs.held_modifier()
    assert outputs.foreground_window() == 0 and outputs.foreground_is_mine()


@linux_only
def test_clipboard_from_another_thread(qtbot):
    import threading

    from PySide6.QtGui import QGuiApplication

    from lcsay.outputs import set_clipboard

    done: list[bool] = []
    worker = threading.Thread(target=lambda: done.append(set_clipboard("你好")))
    worker.start()
    qtbot.waitUntil(lambda: bool(done), timeout=5000)
    worker.join()
    assert done == [True] and QGuiApplication.clipboard().text() == "你好"
