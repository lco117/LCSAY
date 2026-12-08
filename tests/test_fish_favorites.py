"""收藏 Fish 声线。"""

from __future__ import annotations

import pytest

from lcsay import fish_favorites as fav
from lcsay import tts_online
from lcsay.settings import Settings

A = "9a9cf47702da476aa4629e2506d4a857"
B = "0123456789abcdef0123456789abcdef"


def test_add_accepts_link_and_dedupes():
    items = fav.add([], f"https://fish.audio/m/{A.upper()}/")
    assert items == [{"ref": A, "name": A[:8]}]
    assert fav.add(items, A) == items
    assert fav.add(items, "") == items                 # 默认声线不收藏


def test_rename_remove_and_dirty_input():
    items = fav.add(fav.add([], A, "甲"), B, "乙")
    assert fav.rename(items, B, "  新  名字 ")[1]["name"] == "新 名字"
    assert fav.remove(items, A) == [{"ref": B, "name": "乙"}]
    assert fav.clean([1, {"ref": "x"}, {"ref": A}, {"ref": A, "name": "再来"}]) == [
        {"ref": A, "name": A[:8]}]
    assert fav.clean("nonsense") == []


def test_settings_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    s = Settings()
    s.tts_fish_favorites = fav.add([], A, "甲")
    s.save()
    assert Settings.load().tts_fish_favorites == [{"ref": A, "name": "甲"}]
    assert Settings().tts_fish_favorites == []         # 默认值不共用同一个列表


class _Reply:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


class _Client:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def get(self, url, headers):
        self.calls.append((url, headers))
        return self.reply


def test_title_lookup():
    client = _Client(_Reply(200, {"title": " Hannah \n"}))
    assert tts_online.fish_title(A, "k", client=client) == "Hannah"
    assert client.calls[0][0].endswith("/model/" + A)
    assert tts_online.fish_title(A, "k", client=_Client(_Reply(404, {}))) == ""


def test_card_star_and_pick(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.fish_favorites import FishFavorites

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(tts_online, "fish_title", lambda *a, **k: "")
    ctx = AppContext(Settings(tts_fish_ref=A))
    parent = QWidget()
    qtbot.addWidget(parent)
    widget = FishFavorites(ctx, parent, parent)
    widget.star.click()
    assert ctx.settings.tts_fish_favorites[0]["ref"] == A
    widget._got_name(A, "Hannah")
    assert ctx.settings.tts_fish_favorites[0]["name"] == "Hannah"
    ctx.settings.tts_fish_ref = B
    widget.refresh()
    widget._pick(widget.picker.findData(A))
    assert ctx.settings.tts_fish_ref == A
    widget.star.click()
    assert ctx.settings.tts_fish_favorites == []
