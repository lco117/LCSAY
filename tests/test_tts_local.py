"""本机小模型与 DeepSeek 朗读：选谁来读、库的调用、下载线路、密钥和界面行。"""

from __future__ import annotations

import ctypes

import httpx
import numpy as np
import pytest

from lcsay import model_move, tts_local, tts_online
from lcsay.settings import Settings


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return tmp_path


class FakeLib:
    """按 C 接口的样子写回指针；声音是 44 字节头 + 两个采样。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.fail = b""
        self.keep: list = []

    def _create(self, *args):
        self.calls.append(("create", *[a for a in args if isinstance(a, bytes)]))
        return 1000 + len(self.calls)

    chibi_tts_create = chibi_tts_create_mandarin = _create

    def _speak(self, handle, text, voice, rate, _pitch, _seed, data, size, error):
        self.calls.append(("say", handle, text.decode(), voice.decode(), rate))
        if self.fail:
            error._obj.value = self._hold(self.fail + b"\0")
            return 3
        wav = b"\0" * 44 + b"\x00\x40\x00\xc0"
        data._obj.value, size._obj.value = self._hold(wav), len(wav)
        return 0

    chibi_tts_synthesize_wav = chibi_tts_synthesize_mandarin_wav = _speak

    def _hold(self, raw: bytes) -> int:
        self.keep.append(ctypes.create_string_buffer(raw, len(raw)))
        return ctypes.addressof(self.keep[-1])

    def chibi_tts_sample_rate(self, _handle):
        return 24000

    def chibi_tts_free_buffer(self, _data, _size):
        self.calls.append(("free",))

    def chibi_tts_free_string(self, _text):
        self.calls.append(("free_string",))

    def chibi_tts_destroy(self, handle):
        self.calls.append(("destroy", handle))


@pytest.fixture()
def small(monkeypatch):
    monkeypatch.setattr(tts_local, "installed", lambda _lang: True)
    lib = FakeLib()
    return tts_local.SmallVoice(lambda: lib), lib


def test_which_languages_and_sentences_suit_the_small_models():
    assert [tts_local.lang_of(c) for c in ("ja", "zh", "zh-hant", "yue", "en", "")] == [
        "ja", "zh", "zh", "", "", ""]
    assert tts_local.fluent("他在 VR 里当 NPC", "zh")
    assert not tts_local.fluent("我在 VRChat 里", "zh")
    assert tts_local.fluent("VRChatのワールド", "ja")
    assert tts_local.sentences("こんにちは。元気？ 😀！\n……") == ["こんにちは。", "元気？"]


def test_sentences_are_spoken_one_by_one_and_voices_swapped(small):
    voice, lib = small
    got = list(voice.stream("你好。再见！", "zh", "linxi", 1.2))
    assert len(got) == 2 and got[0][1] == 24000
    assert got[0][0].tolist() == [0.5, -0.5]
    assert [c[2:] for c in lib.calls if c[0] == "say"] == [
        ("你好。", "linxi", 1.2), ("再见！", "linxi", 1.2)]
    assert lib.calls.count(("free",)) == 2
    list(voice.stream("はい", "ja", "没有这个声音"))
    assert ("destroy", 1001) in lib.calls and lib.calls[-2][3] == "mio"
    voice.close()
    assert lib.calls[-1][0] == "destroy"


def test_library_errors_are_reported_and_freed(small):
    voice, lib = small
    lib.fail = "读不了".encode()
    with pytest.raises(RuntimeError, match="读不了"):
        list(voice.stream("你好", "zh", "suqing"))
    assert ("free_string",) in lib.calls


def test_missing_model_or_library_is_said_plainly(monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="还没下载"):
        list(tts_local.SmallVoice(FakeLib).stream("你好", "zh", "suqing"))
    monkeypatch.setattr(tts_local, "DLL", tmp_path / "没有.dll")
    tts_local.library.cache_clear()
    with pytest.raises(RuntimeError, match="重新安装"):
        tts_local.library()


def test_download_only_fetches_what_is_missing(monkeypatch):
    fetched: list[str] = []
    seen: list[tuple[int, int]] = []

    def fake(urls, target, *, size, sha256, progress, cancel):
        assert all(u.startswith("https://") for u in urls) and len(sha256) == 64
        fetched.append(target.name)
        progress(size, size)

    monkeypatch.setattr(tts_local, "download_file", fake)
    first = tts_local.FILES["ja"][0]
    with open(tts_local.model_dir() / first.name, "wb") as fh:
        fh.truncate(first.size)
    tts_local.download("ja", lambda have, total: seen.append((have, total)))
    assert fetched == ["chibi-yomi-int4.gguf", "words.tsv"]
    assert seen[-1] == (tts_local.SIZES["ja"], tts_local.SIZES["ja"])
    assert [p.name for p in model_move.files("tts")] == [first.name]


def test_deepseek_request_errors_and_languages():
    import json

    seen: list = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, content=b"\x00\x40\x00\xc0")

    client = httpx.Client(transport=httpx.MockTransport(answer))
    got = list(tts_online.stream_deepseek("你好", " k ", "tide", "zh-hant", client=client))
    assert np.concatenate([pcm for pcm, _rate in got]).tolist() == [0.5, -0.5]
    assert got[0][1] == 24000 and seen[0].headers["authorization"] == "Bearer k"
    assert json.loads(seen[0].content) == {"text": "你好", "voice_id": "tide", "format": "pcm"}

    def refused(status, body=""):
        return httpx.Client(transport=httpx.MockTransport(
            lambda _r: httpx.Response(status, text=body)))

    def speak(**kw):
        list(tts_online.stream_deepseek("x", kw.pop("key", "k"), "", **kw))

    with pytest.raises(RuntimeError, match="审核"):
        speak(client=refused(400, '{"error": {"message": "Content Exists Risk"}}'))
    with pytest.raises(RuntimeError, match="余额"):
        speak(client=refused(402))
    with pytest.raises(RuntimeError, match="空音频"):
        speak(client=refused(200))
    with pytest.raises(RuntimeError, match="这种语言"):
        speak(target="de")
    with pytest.raises(RuntimeError, match="Key"):
        speak(key="")


def test_deepseek_reuses_a_dropped_connection_once():
    left = [httpx.RemoteProtocolError("gone")]

    def handler(_request):
        if left:
            raise left.pop()
        return httpx.Response(200, content=b"\x00\x40")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert len(list(tts_online.stream_deepseek("x", "k", "", client=client))) == 1


def test_deepseek_key_is_borrowed_only_from_deepseek_itself():
    s = Settings(base_url="https://api.deepseek.com", api_key="mt")
    assert s.deepseek_key == "mt"
    s.deepseek_tts_key = " own "
    assert s.deepseek_key == "own"
    s = Settings(base_url="https://api.openai.com/v1", api_key="mt")
    assert s.deepseek_key == ""


def test_card_shows_the_rows_for_each_engine(qtbot, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.i18n import current_language, set_language
    from lcsay.ui.context import AppContext
    from lcsay.ui.widgets.tts_card import TtsCard

    previous = current_language()
    set_language("zh")
    try:
        ctx = AppContext(Settings(ui_lang="zh", target_lang="ja"))
        card = TtsCard(ctx)
        qtbot.addWidget(card)
        started: list[str] = []
        for lang, model in card.small.models.items():
            monkeypatch.setattr(model, "start", lambda lang=lang: started.append(lang))
        engine = card.voice_form.widgets["tts_engine"]
        engine.setCurrentIndex(engine.findData("local"))
        assert started == ["ja"] and not card.small.row.isHidden()
        assert "朗读模型 · 未下载" in card.small.state.text()
        assert not card.small.voices["ja"][0].isHidden()
        assert card.small.voices["zh"][0].isHidden() and card.online_note.isHidden()
        ctx.settings.target_lang = "en"
        card.reload_choices()
        assert card.small.row.isHidden() and not card.small.hint[0].isHidden()
        engine.setCurrentIndex(engine.findData("deepseek"))
        assert started == ["ja"] and card.small.hint[0].isHidden()
        assert all(not w.isHidden() for w in card.deepseek_widgets)
        assert all(w.isHidden() for w in card.rate_widgets)
        assert "DeepSeek" in card.online_note.text()
    finally:
        set_language(previous)
