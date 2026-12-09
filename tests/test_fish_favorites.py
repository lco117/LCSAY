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


def test_card_menu_star_pick_and_rename(qtbot, tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QInputDialog, QWidget

    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.fish_favorites import FishFavorites

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(tts_online, "fish_title", lambda *a, **k: "")
    ctx = AppContext(Settings(tts_fish_ref=A))
    parent = QWidget()
    qtbot.addWidget(parent)
    widget = FishFavorites(ctx, parent)

    def actions():
        return [a.text().strip() for a in widget.build_menu().actions() if not a.isSeparator()]

    from lcsay.i18n import tr

    assert actions() == [tr("还没有收藏"), tr("☆ 收藏当前声线")]
    widget.build_menu().actions()[-1].trigger()                 # 收藏当前
    assert ctx.settings.tts_fish_favorites[0]["ref"] == A
    widget._got_name(A, "Hannah")
    assert actions()[0].endswith("Hannah") and actions()[0].startswith("✓")
    assert tr("★ 取消收藏当前声线") in actions()
    ctx.settings.tts_fish_ref = B
    menu = widget.build_menu()
    first = next(a for a in menu.actions() if "Hannah" in a.text())
    assert not first.text().startswith("✓")
    first.trigger()                                             # 挑收藏
    assert ctx.settings.tts_fish_ref == A
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("小哈", True))
    next(a for a in widget.build_menu().actions() if tr("✎ 重命名当前收藏…") == a.text()).trigger()
    assert ctx.settings.tts_fish_favorites[0]["name"] == "小哈"
    next(a for a in widget.build_menu().actions() if tr("★ 取消收藏当前声线") == a.text()).trigger()
    assert ctx.settings.tts_fish_favorites == []
