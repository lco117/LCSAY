"""挑背景图片（`ui/pictures.py`）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFileDialog, QWidget

from lcsay.settings import Settings
from lcsay.ui import pictures
from lcsay.ui.context import AppContext


@pytest.mark.parametrize("suffix", ["png", "jpg", "webp", "bmp"])
def test_every_offered_format_can_be_read(qapp, tmp_path, suffix):
    path = tmp_path / f"a.{suffix}"
    image = QImage(8, 8, QImage.Format.Format_RGB32)
    image.fill(0x336699)
    assert image.save(str(path)) and not QImage(str(path)).isNull()
    assert pictures.missing_formats() == []


def test_an_unreadable_picture_says_so(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings(ui_lang="zh"))
    said: list[str] = []
    monkeypatch.setattr(ctx, "flash", said.append)
    parent = QWidget()
    qtbot.addWidget(parent)
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not an image")
    good = tmp_path / "good.png"
    image = QImage(8, 8, QImage.Format.Format_RGB32)
    image.fill(0)
    image.save(str(good))
    picked = [str(bad), str(good), ""]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (picked.pop(0), ""))
    assert pictures.pick_image(ctx, parent) == "" and "bad.jpg" in said[0]
    assert pictures.pick_image(ctx, parent) == str(good)
    assert pictures.pick_image(ctx, parent) == "" and len(said) == 1
