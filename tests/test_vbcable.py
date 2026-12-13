"""一键安装 VB-CABLE：线路顺序、哈希核对、每次重新解压；按钮的几种结局。全程不联网、不弹 UAC。"""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from lcsay import vbcable


def _pack() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(vbcable.SETUP, b"MZ fake setup")
        archive.writestr("readme.txt", b"VB-CABLE")
    return buffer.getvalue()


@pytest.fixture
def pack(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    data = _pack()
    monkeypatch.setattr(vbcable, "SIZE", len(data))
    monkeypatch.setattr(vbcable, "SHA256", hashlib.sha256(data).hexdigest())
    calls: list[list[str]] = []

    def fake_download(urls, target, *, size, sha256, progress=None, cancel=None):
        calls.append(list(urls))
        assert size == len(data) and sha256 == hashlib.sha256(data).hexdigest()
        Path(target).write_bytes(data)
        return Path(target)

    monkeypatch.setattr(vbcable.downloader, "download_file", fake_download)
    return calls


def test_mirror_first_then_official():
    assert vbcable.ROUTES[0].startswith("https://lcsay.lamacoco.live/")
    assert vbcable.ROUTES[1].startswith("https://download.vb-audio.com/")
    assert all(url.endswith(vbcable.PACK) for url in vbcable.ROUTES)


def test_fetch_downloads_once_and_reextracts(pack):
    setup = vbcable.fetch()
    assert setup.name == vbcable.SETUP and setup.read_bytes() == b"MZ fake setup"
    setup.write_bytes(b"tampered")                   # 硬盘上留下的东西不可信
    again = vbcable.fetch()
    assert again.read_bytes() == b"MZ fake setup"
    assert len(pack) == 1                            # 压缩包没变就不再下载


def test_bad_archive_on_disk_is_downloaded_again(pack):
    vbcable.fetch()
    archive = vbcable.folder() / vbcable.PACK
    archive.write_bytes(b"not the real pack")
    vbcable.fetch()
    assert len(pack) == 2


# ---------- 按钮 ----------
pytest.importorskip("PySide6")


def _button(qtbot, fetch, launch):
    from lcsay.ui.widgets.cable_button import CableInstallButton

    flashes: list[str] = []
    button = CableInstallButton(flashes.append, fetch=fetch, launch=launch,
                                installed=lambda: False)
    qtbot.addWidget(button)
    return button, flashes


def test_button_downloads_then_opens_setup(qtbot, tmp_path):
    opened: list[Path] = []
    setup = tmp_path / vbcable.SETUP

    def fetch(progress=None):
        progress(50, 100)
        return setup

    button, flashes = _button(qtbot, fetch, opened.append)
    button.click()
    qtbot.waitUntil(lambda: opened == [setup], timeout=2000)
    assert button.isEnabled()
    assert any("Install Driver" in text for text in flashes)


def test_button_reports_declined_elevation(qtbot, tmp_path):
    def launch(_setup):
        raise vbcable.SetupCancelled()

    button, flashes = _button(qtbot, lambda progress=None: tmp_path / "x.exe", launch)
    button.click()
    qtbot.waitUntil(lambda: bool(flashes), timeout=2000)
    assert flashes == ["没有授权，安装没开始"]


def test_button_falls_back_to_the_download_page(qtbot, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("lcsay.ui.widgets.cable_button.webbrowser.open", opened.append)

    def fetch(progress=None):
        raise OSError("both routes down")

    button, flashes = _button(qtbot, fetch, lambda _setup: None)
    button.click()
    qtbot.waitUntil(lambda: bool(opened), timeout=2000)
    assert opened == [vbcable.HOME_URL]
    assert "both routes down" in flashes[0]


def test_button_is_disabled_once_the_cable_is_installed(qtbot):
    from lcsay.ui.widgets.cable_button import CableInstallButton

    button = CableInstallButton(lambda _text: None, installed=lambda: True)
    qtbot.addWidget(button)
    assert not button.isEnabled()
    assert "一键安装" not in button.text()
