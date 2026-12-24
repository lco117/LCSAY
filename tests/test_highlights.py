"""「这次更新多了什么」：老用户看一次、第一次装的不提、每一条都真能跳到对应的设置。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QPushButton

import lcsay
from lcsay.highlights import CHANGED, EDITION, FINDER, HIGHLIGHTS, mark_seen, unseen
from lcsay.i18n import current_language, set_language, tr
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.dialogs.news import show_news
from lcsay.ui.widgets.finder import RowFlash


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.main_window import MainWindow

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh", wizard_done=True))
    ensure_controllers(context)
    window = MainWindow(context)
    qtbot.addWidget(window)
    window.show()
    yield window
    window.allow_close()
    set_language(previous)


def test_only_people_who_updated_are_told():
    assert not unseen(Settings())                          # 第一次装，向导还没走完
    old = Settings(wizard_done=True)
    assert unseen(old)
    mark_seen(old)
    assert not unseen(old) and old.highlights_seen == EDITION


def test_strip_goes_away_once_seen(win):
    strip = win.current_page.news
    assert strip.isVisible()
    show_news(win.ctx)
    assert not strip.isVisible() and win.ctx.settings.highlights_seen == EDITION


@pytest.mark.parametrize("item", HIGHLIGHTS, ids=lambda h: h.title)
def test_every_item_leads_to_its_setting(win, qtbot, item):
    show_news(win.ctx)
    button = next(b for b in win.ctx.host.findChildren(QPushButton)
                  if b.accessibleName().endswith(tr(item.title)))
    button.click()
    if item.page == FINDER:
        assert win.finder.isVisible()
        return
    assert win.current_page.spec.key == item.page
    if item.setting:                                       # 设置改了名字，这里会先发现
        qtbot.waitUntil(lambda: bool(win.current_page.findChildren(RowFlash)))


def test_every_text_is_translated():
    texts = [CHANGED, *(part for h in HIGHLIGHTS for part in (h.title, h.text))]
    for path in (Path(lcsay.__file__).parent / "locales").glob("*.json"):
        known = json.loads(path.read_text(encoding="utf-8"))
        assert [t for t in texts if t not in known] == [], path.name
