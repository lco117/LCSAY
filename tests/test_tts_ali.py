"""阿里云百炼朗读：选模型和声音、一句话的收发、连接复用、出错和密钥。"""

from __future__ import annotations

import json

import numpy as np
import pytest

from lcsay import tts_ali
from lcsay.edge_asr import WsClosed
from lcsay.settings import Settings
from lcsay.tts_ali import FLASH, PLUS, AliVoice, choose

VOICE = "xunanchuan_v3.1"


class FakeWs:
    """照官方顺序回：task-started → 两块声音 → task-finished。"""

    def __init__(self, fail: str = "", silent: bool = False) -> None:
        self.sent: list[dict] = []
        self.inbox: list = []
        self.closed = self.gone = False
        self.fail, self.silent = fail, silent

    def _event(self, task: str, name: str, **more) -> None:
        self.inbox.append(json.dumps({"header": {"task_id": task, "event": name, **more}}))

    def send_text(self, text: str) -> None:
        if self.gone:
            raise WsClosed("gone")
        data = json.loads(text)
        self.sent.append(data)
        task, action = data["header"]["task_id"], data["header"]["action"]
        if action == "run-task" and self.fail:
            self._event(task, "task-failed", error_code=self.fail, error_message="long text")
        elif action == "run-task":
            self._event("someone-else", "task-finished")
            self._event(task, "task-started")
        elif action == "finish-task":
            if not self.silent:
                self.inbox += [b"\x00\x40\x00", b"\xc0"]     # 一个采样切在两块里
            self._event(task, "task-finished")

    def recv(self, _timeout: float):
        if not self.inbox:
            raise TimeoutError
        return self.inbox.pop(0)

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True


def make(*sockets: FakeWs):
    left, opened = list(sockets), []

    def connect(url, headers, **kw):
        opened.append((url, headers["Authorization"], kw["proxy"]))
        return left.pop(0)

    return AliVoice(connect), opened


def speak(voice: AliVoice, **kw) -> list[float]:
    args = {"key": "k", "region": "cn", "model": FLASH, "voice": VOICE, "target": "ja", **kw}
    got = list(voice.stream("やあ", **args))
    assert all(rate == 24000 for _pcm, rate in got)
    return np.concatenate([pcm for pcm, _rate in got]).tolist()


def test_which_model_and_voice_reads_a_language():
    assert choose(PLUS, VOICE, "zh-hant") == (PLUS, VOICE, "")
    assert choose(PLUS, VOICE, "ja") == (FLASH, VOICE, "ja")
    assert choose(FLASH, "gone", "yue") == (FLASH, tts_ali.VOICES[0][0], "zh-yue")
    assert choose(PLUS, VOICE, "ru") == (FLASH, f"{FLASH}-veter_ru", "")
    assert choose(FLASH, VOICE, "fil")[1].endswith("hiraya_tl")
    with pytest.raises(RuntimeError, match="这种语言"):
        choose(FLASH, VOICE, "eo")


def test_one_line_then_the_connection_is_reused():
    ws = FakeWs()
    voice, opened = make(ws)
    assert speak(voice, rate=1.25, proxy="http://127.0.0.1:1") == [0.5, -0.5]
    assert opened == [("wss://dashscope.aliyuncs.com/api-ws/v1/inference", "Bearer k",
                       "http://127.0.0.1:1")]
    assert [m["header"]["action"] for m in ws.sent] == ["run-task", "continue-task", "finish-task"]
    assert len({m["header"]["task_id"] for m in ws.sent}) == 1
    first = ws.sent[0]["payload"]
    assert (first["model"], first["function"]) == (FLASH, "SpeechSynthesizer")
    assert first["parameters"] == {"text_type": "PlainText", "voice": VOICE, "format": "pcm",
                                   "sample_rate": 24000, "rate": 1.25, "language_hints": ["ja"]}
    assert ws.sent[1]["payload"]["input"] == {"text": "やあ"}
    assert speak(voice, proxy="http://127.0.0.1:1") == [0.5, -0.5] and len(opened) == 1


def test_a_dropped_connection_is_retried_once_and_a_new_region_reconnects():
    first, second, third = FakeWs(), FakeWs(), FakeWs()
    voice, opened = make(first, second, third)
    speak(voice)
    first.gone = True
    assert speak(voice) == [0.5, -0.5] and len(opened) == 2
    speak(voice, region="intl")
    assert second.closed and "dashscope-intl" in opened[2][0]


def test_stopping_halfway_drops_the_rest_of_the_line():
    ws = FakeWs()
    voice, _opened = make(ws)
    chunks = voice.stream("やあ", "k", "cn", FLASH, VOICE, 1.0, "ja")
    next(chunks)
    chunks.close()
    assert ws.closed and voice._link is None


def test_failures_are_said_plainly(monkeypatch):
    monkeypatch.setattr(tts_ali, "env_key", lambda _names: "")
    with pytest.raises(RuntimeError, match="Key"):
        speak(make()[0], key="")
    with pytest.raises(RuntimeError, match="免费额度") as caught:
        speak(make(FakeWs(fail="AllocationQuota.FreeTierOnly"))[0])
    assert "long text" not in str(caught.value)
    with pytest.raises(RuntimeError, match="空音频"):
        speak(make(FakeWs(silent=True))[0])
    dead = FakeWs()
    dead.gone = True
    with pytest.raises(RuntimeError, match="连不上"):
        speak(make(dead)[0])


def test_key_comes_from_here_then_speech_page_then_environment(monkeypatch):
    s = Settings(ali_asr_key="asr", ali_asr_region="intl", ali_tts_region="cn")
    assert s.ali_voice_account == ("asr", "intl")
    s.ali_tts_key = " own "
    assert s.ali_voice_account == ("own", "cn")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env")
    voice, opened = make(FakeWs())
    speak(voice, key=Settings().ali_voice_account[0])
    assert opened[0][1] == "Bearer env"


def test_card_shows_the_ali_rows(qtbot):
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
        assert all(w.isHidden() for w in card.ali_widgets)
        engine = card.voice_form.widgets["tts_engine"]
        engine.setCurrentIndex(engine.findData("ali"))
        assert all(not w.isHidden() for w in card.ali_widgets)
        assert all(not w.isHidden() for w in card.rate_widgets)
        assert "阿里云" in card.online_note.text()
        model = card.voice_form.widgets["tts_ali_model"]
        model.setCurrentIndex(model.findData(PLUS))
        assert ctx.settings.tts_ali_model == PLUS
    finally:
        set_language(previous)
