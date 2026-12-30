"""识别页 / 热词页：选了 SenseVoice 要说清取舍，热词开关置灰，不假装生效。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.pages import PAGES, page_index


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.ui.pages.asr.list_devices", lambda: [])
    previous = current_language()
    set_language("zh")
    yield AppContext(Settings(ui_lang="zh", asr_backend="vulkan"))   # 从本地 Qwen3-ASR 出发
    set_language(previous)


def _asr_page(qtbot, ctx):
    from lcsay.ui.pages.asr import AsrPage

    page = AsrPage(ctx, PAGES[page_index("asr")])
    qtbot.addWidget(page)
    page.show()
    return page


def test_backend_combo_offers_sensevoice(qtbot, ctx):
    page = _asr_page(qtbot, ctx)
    keys = [page.backend_combo.itemData(i) for i in range(page.backend_combo.count())]
    assert keys == ["cpu", "vulkan", "cohere-cpu", "cohere-vulkan", "sensevoice",
                    "edge", "api", "aliqwen", "alifun"]


def test_cohere_is_its_own_backend(qtbot, ctx):
    page = _asr_page(qtbot, ctx)
    box, s = page.backend_combo, ctx.settings
    assert [page.size_combo.itemData(i) for i in range(page.size_combo.count())] == ["0.6b", "1.7b"]
    assert not any(w.isVisible() for w in page._cohere_rows)
    page._qwen_size = "1.7b"
    box.setCurrentIndex(box.findData("cohere-cpu"))
    assert (s.asr_backend, s.asr_model) == ("cpu", "cohere-nano")
    assert not any(w.isVisible() for w in page._size_rows)
    assert all(w.isVisible() for w in page._cohere_rows)
    box.setCurrentIndex(box.findData("vulkan"))
    assert (s.asr_backend, s.asr_model) == ("vulkan", "1.7b")
    assert all(w.isVisible() for w in page._size_rows)


def test_sensevoice_note_and_qwen_rows(qtbot, ctx):
    page = _asr_page(qtbot, ctx)
    assert not page.backend_note.isVisible()
    assert all(w.isVisible() for w in page._qwen_only)
    ctx.settings.asr_backend = "sensevoice"
    ctx.settings_changed.emit("asr_backend")
    assert page.backend_note.isVisible()
    assert "不支持热词" in page.backend_note.text()
    assert "不在其中" not in page.backend_note.text()            # 默认源语言中文，认得
    assert not any(w.isVisible() for w in page._qwen_only)       # 测速、下载源收起


def test_sensevoice_warns_unsupported_source_language(qtbot, ctx):
    page = _asr_page(qtbot, ctx)
    ctx.settings.asr_backend = "sensevoice"
    ctx.settings.source_lang = "fr"
    ctx.settings_changed.emit("source_lang")
    assert "不在其中" in page.backend_note.text()
    assert page.backend_note.property("role") == "danger"


def test_hotword_switch_greyed_for_sensevoice(qtbot, ctx):
    from lcsay.ui.pages.hotwords import HotwordsPage

    ctx.settings.hotword_enabled = True
    page = HotwordsPage(ctx, PAGES[page_index("hotwords")])
    qtbot.addWidget(page)
    page.show()
    assert page.enable_switch.isEnabled() and not page.backend_note.isVisible()
    ctx.settings.asr_backend = "sensevoice"
    page.on_shown()
    assert not page.enable_switch.isEnabled()
    assert page.backend_note.isVisible()
    assert "SenseVoice" in page.state_label.text()


def test_cohere_note_names_the_languages_it_lacks(qtbot, ctx):
    ctx.settings.asr_model = "cohere-nano"
    page = _asr_page(qtbot, ctx)
    assert page.backend_note.isVisible() and "14 种语言" in page.backend_note.text()
    assert "不在其中" not in page.backend_note.text()
    ctx.settings.source_lang = "ru"
    page._show_backend_note()
    assert "不在其中" in page.backend_note.text()
