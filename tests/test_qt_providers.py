"""翻译页的服务商下拉、识别页的云端识别：换一家各填各的，只显示用得到的那几行。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.settings import ENGINE_INDEX, ENGINE_OPENAI, Settings
from lcsay.ui.context import AppContext
from lcsay.ui.pages import PAGES, page_index


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr("lcsay.ui.pages.asr.list_devices", lambda: [])
    previous = current_language()
    set_language("zh")
    yield AppContext(Settings(ui_lang="zh"))
    set_language(previous)


def _pick(box, value):
    box.setCurrentIndex(box.findData(value))


def _translate(qtbot, ctx):
    from lcsay.ui.pages.translate import TranslatePage

    page = TranslatePage(ctx, PAGES[page_index("translate")])
    qtbot.addWidget(page)
    page.show()
    return page


def _asr(qtbot, ctx):
    from lcsay.ui.pages.asr import AsrPage

    page = AsrPage(ctx, PAGES[page_index("asr")])
    qtbot.addWidget(page)
    page.show()
    return page


def test_provider_rows_follow_the_engine(qtbot, ctx):
    page = _translate(qtbot, ctx)
    provider = page.form.widgets["openai_provider"]
    assert not provider.isVisible()
    _pick(page.form.widgets["engine"], ENGINE_OPENAI)
    assert provider.isVisible() and page.models_btn.isVisible()
    assert not page.model_picker.isVisible()              # 还没取到列表


def test_switching_providers_and_engines_keeps_what_was_typed(qtbot, ctx):
    page, s = _translate(qtbot, ctx), ctx.settings
    engine, provider = page.form.widgets["engine"], page.form.widgets["openai_provider"]
    key, model = page.form.widgets["api_key"], page.form.widgets["model"]
    _pick(engine, ENGINE_OPENAI)
    _pick(provider, "deepseek")
    assert s.base_url == "https://api.deepseek.com" and key.text() == ""
    key.setText("k1")
    _pick(provider, "groq")
    assert key.text() == "" and "groq" in s.base_url
    key.setText("k2")
    model.setText("mine")
    _pick(engine, ENGINE_INDEX)
    assert s.api_key != "k2" and s.base_url != "https://api.groq.com/openai/v1"
    _pick(engine, ENGINE_OPENAI)
    assert (provider.currentData(), key.text(), model.text()) == ("groq", "k2", "mine")
    _pick(provider, "deepseek")
    assert key.text() == "k1"


def test_model_list_fills_the_model_field_and_ignores_late_answers(qtbot, ctx):
    page = _translate(qtbot, ctx)
    _pick(page.form.widgets["engine"], ENGINE_OPENAI)
    page._on_models({"ticket": page._models_ticket - 1, "models": ["旧"], "error": ""})
    assert page.model_picker.count() == 1
    page._on_models({"ticket": page._models_ticket, "models": ["a", "b"], "error": ""})
    assert page.model_picker.isVisible()
    _pick(page.model_picker, "b")
    assert ctx.settings.model == "b"


def test_cloud_recognition_shows_only_its_own_rows(qtbot, ctx):
    page, s = _asr(qtbot, ctx), ctx.settings
    shown = {}
    for backend in ("vulkan", "edge", "api", "aliqwen", "alifun"):
        s.asr_backend = backend
        ctx.settings_changed.emit("asr_backend")
        shown[backend] = [page.cloud_form.widgets[k].isVisible() for k in
                          ("asr_proxy_enabled", "asr_api_key", "ali_asr_key", "ali_fun_model")]
    assert shown == {"vulkan": [False] * 4, "edge": [True, False, False, False],
                     "api": [True, True, False, False], "aliqwen": [True, False, True, False],
                     "alifun": [True, False, True, True]}
    assert "别人的声音" in page.backend_note.text()


def test_speech_providers_keep_their_own_keys(qtbot, ctx):
    page, s = _asr(qtbot, ctx), ctx.settings
    provider, key = (page.cloud_form.widgets[k] for k in ("asr_api_provider", "asr_api_key"))
    key.setText("k1")
    _pick(provider, "groq")
    assert key.text() == "" and s.asr_api_model == "whisper-large-v3-turbo"
    _pick(provider, "siliconflow")
    assert key.text() == "k1" and s.asr_api_model == "FunAudioLLM/SenseVoiceSmall"
