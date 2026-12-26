"""扬声器通道页：一件事一张卡片，说明收在「?」里，用不上的先不显示。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QLabel

from lcsay import audio_process, ocr_models
from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.forms import Card
from lcsay.ui.pages import PAGES
from lcsay.ui.pages.speaker import SpeakerPage


@pytest.fixture
def make(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(audio_process, "list_window_apps", lambda: [])
    previous = current_language()
    set_language("zh")

    def build(**settings) -> SpeakerPage:
        ctx = AppContext(Settings(**settings))
        page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
        qtbot.addWidget(page)
        return page

    yield build
    set_language(previous)


def titles(page: SpeakerPage) -> list[str]:
    return [card.title_label.text() for card in page.findChildren(Card)
            if card.title_label is not None and card.isVisibleTo(page)]


def test_one_topic_per_card_with_the_help_behind_question_marks(make):
    page = make()
    assert titles(page) == [
        "扬声器通道（别人说的话）", "语言与翻译", "扬声器窗口", "声音方位与远近",
        "断句", "几个人同时说话", "看名牌认人", "说话人识别"]
    grey = [label.text() for label in page.findChildren(QLabel)
            if label.property("role") == "hint" and label.isVisibleTo(page)
            and label is not page.speaker_device_label]
    assert all(len(text) < 40 for text in grey), grey       # 直接露在外面的只剩状态


def test_cards_that_depend_on_a_switch_appear_with_it(make):
    page = make()
    page.ctx.settings.speaker_id_enabled = True
    page.speaker_id.refresh()
    assert titles(page)[-4:] == ["说话人识别", "认人规则", "边说边认人", "说话人识别模型"]
    page.ctx.settings.speaker_view = "window"
    page._show_view_rows()
    assert "聊天窗口外观" in titles(page)


def test_switching_names_is_only_offered_while_guessing_is_on(make):
    page = make(speaker_id_enabled=True)
    (split,) = page.speaker_id.split_rows
    assert split.isVisibleTo(page)
    page.ctx.settings.speaker_live_id = False
    page.speaker_id.refresh()
    assert not split.isVisibleTo(page)


def test_far_line_shows_up_only_when_something_uses_it(make):
    page = make()
    widgets = page.place_form.widgets
    line = widgets["spatial_far_db"]
    assert not line.isVisibleTo(page)
    widgets["spatial_far_skip"].setChecked(True)
    assert line.isVisibleTo(page)
    widgets["spatial_far_skip"].setChecked(False)
    assert not line.isVisibleTo(page)
    widgets["spatial_arrow"].setChecked(True)               # 箭头要靠它给远处的加括号
    assert line.isVisibleTo(page)


def test_turning_on_name_tags_fetches_the_image_model(make, qtbot, monkeypatch):
    """以前要自己去「屏幕翻译」页下，没启用屏幕翻译的人连下载按钮都看不到。"""
    ready: list[str] = []
    synced: list[int] = []
    go = threading.Event()

    def download(_progress, _cancel):
        go.wait(5)
        ready.append("ocr")

    monkeypatch.setattr(ocr_models, "status", lambda: {"installed": bool(ready)})
    monkeypatch.setattr(ocr_models, "download", download)
    page = make()
    page.ctx.engine = SimpleNamespace(sync_ocr_packs=lambda: synced.append(1))
    assert not page.name_model.isVisibleTo(page)
    page.names_form.widgets["spatial_read_name"].setChecked(True)
    assert page.name_model.isVisibleTo(page) and "图像识别模型" in page.name_model.text()
    go.set()
    qtbot.waitUntil(lambda: bool(synced), timeout=3000)     # 正在听的话马上用上
    qtbot.waitUntil(lambda: not page.name_model.isVisibleTo(page), timeout=3000)
    assert ready == ["ocr"]


def test_name_tags_say_so_when_the_room_list_is_off(make, monkeypatch):
    monkeypatch.setattr(ocr_models, "status", lambda: {"installed": True})
    page = make(spatial_read_name=True, vrchat_roster_enabled=False)
    assert page.roster_off.isVisibleTo(page)
    page.ctx.settings.vrchat_roster_enabled = True
    page.ctx.settings_changed.emit("vrchat_roster_enabled")
    assert not page.roster_off.isVisibleTo(page)


def test_only_named_voices_needs_everything_it_depends_on(make, monkeypatch):
    monkeypatch.setattr(ocr_models, "status", lambda: {"installed": True})
    page = make(spatial_read_name=True, vrchat_roster_enabled=True, vrchat_events_enabled=True)
    switch, settings = page.names_form.widgets["speaker_named_only"], page.ctx.settings
    assert switch.isVisibleTo(page) and not switch.isChecked() and not settings.named_voices_only
    switch.setChecked(True)
    assert settings.named_voices_only
    settings.vrchat_roster_enabled = False          # 没有名单就认不出名牌：照旧编号，不然谁都建不了
    assert not settings.named_voices_only
    page.names_form.widgets["spatial_read_name"].setChecked(False)
    assert not switch.isVisibleTo(page)
