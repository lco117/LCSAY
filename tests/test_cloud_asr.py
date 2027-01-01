"""云端识别：上传、阿里两种实时协议、接进流式骨架。全程假服务器，不联网。"""

from __future__ import annotations

import json
import threading
import time

import httpx
import numpy as np
import pytest

from lcsay import cloud_asr, i18n
from lcsay.asr import BACKENDS, asr_model_path
from lcsay.cloud_asr import (
    FunConnection,
    QwenConnection,
    UploadConnection,
    Uploader,
    quiet_cut,
    server_silence,
    takes_hotwords,
)
from lcsay.edge_asr import EdgeStream, Refused, WsClosed
from lcsay.engine import rolling_config
from lcsay.models import model_status
from lcsay.settings import CLOUD_ASR, Settings

KEY = "secret-key-123"


@pytest.fixture(autouse=True)
def _chinese():
    previous = i18n.current_language()
    i18n.set_language("zh")
    yield
    i18n.set_language(previous)


def _voice(n):
    return [np.full(1600, 0.05, dtype=np.float32) for _ in range(n)]


def _quiet(n):
    return [np.zeros(1600, dtype=np.float32) for _ in range(n)]


def _run(stream, chunks, wait=0.3):
    finals, partials, errors = [], [], []
    stream.on_final = finals.append
    stream.on_partial = lambda a, b: partials.append(a + b)
    stream.on_error = errors.append
    stream.start()
    for c in chunks:
        stream.feed(c)
    time.sleep(wait)
    stream.stop()
    return finals, partials, errors


def _settings(**kw):
    return Settings(**{"asr_backend": "api", "asr_api_key": KEY, "ali_asr_key": KEY, **kw})


# ---------------------------------------------------------------- 整句上传
def _uploader(handler, **kw):
    s = _settings(**kw)
    up = Uploader(lambda: s)
    up._http = httpx.Client(transport=httpx.MockTransport(handler))
    up._http_key = (s.asr_api_url.rstrip("/"), "")
    return up


def test_upload_request_shape():
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers["Authorization"], request.read()))
        return httpx.Response(200, json={"text": " 你好 "})

    up = _uploader(handler, asr_api_url="https://api.groq.com/openai/v1", asr_api_model="whisper")
    assert up(np.zeros(16000, np.float32), "zh") == "你好"
    url, auth, body = seen[0]
    assert url == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert auth == f"Bearer {KEY}"
    assert b"RIFF" in body and b'name="language"' in body and b"whisper" in body


def test_gpt_transcribe_takes_a_list_of_languages():
    bodies = []

    def handler(request):
        bodies.append(request.read())
        return httpx.Response(200, json={"text": "a"})

    _uploader(handler, asr_api_url="https://api.openai.com/v1",
              asr_api_model="gpt-transcribe")(np.zeros(16000, np.float32), "zh")
    assert b'name="languages[]"' in bodies[0] and b'name="language"' not in bodies[0]


def test_siliconflow_gets_only_the_documented_fields():
    bodies = []

    def handler(request):
        bodies.append(request.read())
        return httpx.Response(200, json={"text": "a"})

    _uploader(handler)(np.zeros(16000, np.float32), "zh")
    assert b'name="language"' not in bodies[0] and b"response_format" not in bodies[0]


def test_language_hint_is_dropped_once_refused():
    bodies = []

    def handler(request):
        bodies.append(request.read())
        if b'name="language"' in bodies[-1]:
            return httpx.Response(400, json={"error": {"message": "unknown field language"}})
        return httpx.Response(200, json={"text": "ok"})

    up = _uploader(handler, asr_api_url="https://x.example/v1")
    pcm = np.zeros(16000, np.float32)
    assert up(pcm, "zh") == "ok" and up(pcm, "zh") == "ok"
    assert len(bodies) == 3                       # 第二句不再试


@pytest.mark.parametrize(("status", "kind"), [
    (401, Refused), (404, Refused), (429, ConnectionError), (500, ConnectionError)])
def test_upload_errors_hide_the_key(status, kind):
    up = _uploader(lambda _r: httpx.Response(status, json={"error": {"message": f"bad {KEY}"}}))
    with pytest.raises(ConnectionError) as caught:
        up(np.zeros(16000, np.float32), "zh")
    assert type(caught.value) is kind and KEY not in str(caught.value)


@pytest.mark.parametrize("missing", ["asr_api_url", "asr_api_model", "asr_api_key"])
def test_upload_needs_everything_filled_in(missing):
    up = _uploader(lambda _r: httpx.Response(200, json={"text": ""}), **{missing: ""})
    with pytest.raises(Refused):
        up(np.zeros(16000, np.float32), "zh")


def test_local_server_needs_no_key():
    up = _uploader(lambda _r: httpx.Response(200, json={"text": "ok"}), asr_api_key="",
                   asr_api_url="http://127.0.0.1:9000/v1")
    assert up(np.zeros(16000, np.float32), "") == "ok"


def test_each_sentence_is_uploaded_exactly_once():
    calls = []

    def upload(pcm, language):
        calls.append(pcm.size)
        return f"第{len(calls)}句"

    stream = EdgeStream("zh", rolling_config(Settings()),
                        opener=lambda code: UploadConnection(code, upload))
    finals, partials, errors = _run(stream, _voice(8) + _quiet(8))
    assert finals == ["第1句"] and partials == [] and errors == []
    assert len(calls) == 1


def test_speaker_sentences_are_not_cut_too_short_for_paid_uploads():
    """每句单独传、有的按最少 10 秒收费：扬声器通道停顿不到半秒不断句。别的照设置来。"""
    s = _settings()
    config = rolling_config(s)
    config.min_silence_ms = 200.0
    api = cloud_asr.build("api", lambda: s, lambda _c: "zh", Server(QwenWs))
    assert api.stream(config, channel="speaker").cfg.min_silence_ms == 500.0
    assert api.stream(config, channel="mic").cfg.min_silence_ms == 200.0
    assert config.min_silence_ms == 200.0
    config.min_silence_ms = 900.0
    assert api.stream(config, channel="speaker").cfg.min_silence_ms == 900.0
    ali = cloud_asr.build("aliqwen", lambda: s, lambda _c: "zh", Server(QwenWs))
    config.min_silence_ms = 200.0
    for own in ("http://127.0.0.1:8000/v1", "http://192.168.1.5:8000/v1"):      # 自己搭的不收费
        s.asr_api_url = own
        assert api.stream(config, channel="speaker").cfg.min_silence_ms == 200.0
    assert ali.stream(config, channel="speaker").cfg.min_silence_ms == 200.0


def test_refused_upload_is_not_retried():
    calls = []

    def upload(_pcm, _language):
        calls.append(1)
        raise Refused("密钥不对")

    stream = EdgeStream("zh", rolling_config(Settings()),
                        opener=lambda code: UploadConnection(code, upload))
    finals, _partials, errors = _run(stream, _voice(8) + _quiet(8))
    assert finals == [] and len(calls) == 1 and "密钥不对" in errors[0]


def test_long_speech_is_split_and_kept_in_order():
    first = threading.Event()
    calls = []

    def upload(pcm, _language):
        calls.append(pcm.size)
        if len(calls) == 1:
            first.wait(5)                         # 第一段回得慢
            return "一"
        return "二"

    conn = UploadConnection("zh", upload)
    conn.begin_turn()
    for _ in range(35):
        conn.send(b"\x10\x00" * 16000)
    conn.end_turn()
    assert conn.events(0.05) == []                # 后一段先回来也不能插队
    first.set()
    out = conn.events(5) + conn.events(5)
    texts = [d["DisplayText"] for path, d in out if path == "speech.phrase"]
    assert texts == ["一", "二"] and out[-1][0] == "turn.end"
    assert sum(calls) == 35 * 16000 and conn.reusable


def test_cut_lands_in_the_quiet_spot():
    pcm = np.full(16000 * 5, 0.1, np.float32)
    pcm[16000 * 4:16000 * 4 + 1600] = 0.0
    assert 16000 * 4 <= quiet_cut(pcm) <= 16000 * 4 + 1600


# ---------------------------------------------------------------- 阿里：假服务器
class _Ws:
    def __init__(self):
        self.sent, self.audio, self.inbox = [], [], []
        self.closed = self.ending = False

    def send_text(self, text):
        self.sent.append(json.loads(text))
        self.on_text(self.sent[-1])

    def send_binary(self, data):
        self.audio.append(data)

    def on_text(self, data):
        pass

    def push(self, **data):
        self.inbox.append(json.dumps(data))

    def recv(self, timeout):
        if self.inbox:
            return self.inbox.pop(0)
        if self.ending:
            raise WsClosed("服务器关闭了连接")
        time.sleep(min(timeout, 0.005))
        raise TimeoutError

    def alive(self):
        return not self.closed

    def close(self):
        self.closed = True


class QwenWs(_Ws):
    def on_text(self, data):
        name = "conversation.item.input_audio_transcription"
        if data["type"] == "input_audio_buffer.append":
            if len(self.sent) == 4:
                self.push(type=f"{name}.text", item_id="i", text="今天", stash="天汽")
        elif data["type"] == "session.finish":
            self.push(type=f"{name}.completed", item_id="i", transcript="今天天气不错")
            self.push(type="session.finished")
            self.ending = True                    # 说完立刻断：最后一句也不能丢


class FunWs(_Ws):
    def on_text(self, data):
        head = {"task_id": data["header"]["task_id"]}
        if data["header"]["action"] == "run-task":
            self.push(header={**head, "event": "task-started"})
        else:
            def say(text, end, **more):
                self.push(header={**head, "event": "result-generated"}, payload={"output": {
                    "sentence": {"text": text, "sentence_end": end, **more}}})
            say("今天天汽", False)
            say("", False, heartbeat=True)
            say("今天天气不错", True, begin_time=100, end_time=900)
            self.push(header={**head, "event": "task-finished"})


class Server:
    def __init__(self, kind):
        self.kind, self.links, self.seen = kind, [], []

    def __call__(self, url, headers):
        self.seen.append((url, headers))
        self.links.append(self.kind())
        return self.links[-1]


def test_qwen_streams_text_and_keeps_the_last_sentence():
    server = Server(QwenWs)
    s = _settings(asr_backend="aliqwen")
    asr = cloud_asr.build("aliqwen", lambda: s, lambda _c: "zh", server)
    finals, partials, errors = _run(asr.stream(rolling_config(s)), _voice(8) + _quiet(8))
    assert finals == ["今天天气不错"] and "今天天汽" in partials and errors == []
    url, headers = server.seen[0]
    assert url.startswith("wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3-asr")
    assert headers["Authorization"] == f"Bearer {KEY}"
    session = server.links[0].sent[0]["session"]
    assert session["input_audio_transcription"] == {"language": "zh"}
    assert session["sample_rate"] == 16000
    assert server.links[0].closed                 # 一条连接只认一轮


def test_qwen_error_event_is_refused():
    ws = QwenWs()
    conn = QwenConnection("", "h", KEY, 500, connect=lambda *_a: ws)
    assert "input_audio_transcription" not in ws.sent[0]["session"]
    ws.push(type="error", error={"code": "invalid_value", "message": "x"})
    with pytest.raises(Refused, match="invalid_value"):
        conn.events(0)


def test_fun_waits_for_task_started_and_reuses_the_connection():
    server = Server(FunWs)
    s = _settings(asr_backend="alifun", ali_asr_region="intl")
    asr = cloud_asr.build("alifun", lambda: s, lambda _c: "ja", server)
    sentence = _voice(8) + _quiet(8)
    stream = asr.stream(rolling_config(s))
    finals, partials = [], []
    stream.on_final = finals.append
    stream.on_partial = lambda a, b: partials.append(a + b)
    stream.start()
    for _ in range(2):
        for c in sentence:
            stream.feed(c)
        time.sleep(0.3)
    stream.stop()
    assert finals == ["今天天气不错"] * 2 and "今天天汽" in partials
    assert "intl" in server.seen[0][0] and len(server.links) <= 2
    runs = [m for ws in server.links for m in ws.sent if m["header"]["action"] == "run-task"]
    assert len(runs) == 2
    assert runs[0]["payload"]["parameters"]["language_hints"] == ["ja"]
    assert "vocabulary" not in runs[0]["payload"]["parameters"]


def test_fun_holds_audio_until_the_server_is_ready():
    ws = _Ws()
    conn = FunConnection("zh", "h", KEY, "m", 500, connect=lambda *_a: ws)
    conn.begin_turn()
    conn.send(b"\x00\x00" * 100)
    conn.end_turn()
    assert ws.audio == [] and len(ws.sent) == 1 and not conn.reusable
    ws.push(header={"task_id": ws.sent[0]["header"]["task_id"], "event": "task-started"})
    conn.events(0)
    assert len(ws.audio) == 1 and ws.sent[1]["header"]["action"] == "finish-task"


def test_used_up_quota_is_said_plainly():
    ws = _Ws()
    conn = FunConnection("zh", "h", KEY, "m", 500, connect=lambda *_a: ws)
    conn.begin_turn()
    ws.push(header={"task_id": ws.sent[0]["header"]["task_id"], "event": "task-failed",
                    "error_code": "AllocationQuota.FreeTierOnly", "error_message": "long text"})
    with pytest.raises(Refused, match="额度") as caught:
        conn.events(0)
    assert "long text" not in str(caught.value)


def test_only_qwen_audio_takes_hotwords():
    s = _settings(asr_backend="alifun", hotword_enabled=True, hotwords="小明,VRChat")
    asr = cloud_asr.build("alifun", lambda: s, lambda _c: "zh", Server(FunWs))
    assert not takes_hotwords(s) and asr.hotwords == ()
    s.ali_fun_model = "qwen-audio-3.1-asr-flash-streaming"
    assert takes_hotwords(s) and set(asr.hotwords) == {"小明", "VRChat"}
    s.asr_backend = "aliqwen"
    assert not takes_hotwords(s)


def test_missing_key_and_bad_handshake_say_what_is_wrong():
    s = _settings(asr_backend="aliqwen", ali_asr_key="")
    asr = cloud_asr.build("aliqwen", lambda: s, lambda _c: "zh", Server(QwenWs))
    with pytest.raises(Refused, match="API Key"):
        asr.warmup()

    def refuse(_url, _headers):
        raise Refused("握手被拒：HTTP/1.1 401 Unauthorized")

    with pytest.raises(Refused, match="密钥不对"):
        QwenConnection("zh", "h", KEY, 500, connect=refuse)


def test_languages_and_silence_limits():
    assert server_silence(50) == 200 and server_silence(9999) == 6000
    assert cloud_asr.supported_language("aliqwen", "tl")
    assert not cloud_asr.supported_language("alifun", "xx-custom")
    s = _settings()
    assert cloud_asr.build("aliqwen", lambda: s, lambda _c: "auto", Server(QwenWs)).locale() == ""
    assert cloud_asr.build("aliqwen", lambda: s, lambda _c: "tl", Server(QwenWs)).locale() == "fil"
    assert cloud_asr.build("api", lambda: s, lambda _c: "zh-Hant", Server(QwenWs)).locale() == "zh"


@pytest.mark.parametrize("backend", CLOUD_ASR)
def test_cloud_backends_need_no_download(backend, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    assert backend in BACKENDS and model_status(backend, "0.6b")["present"]
    assert asr_model_path(backend) is not None
    assert Settings.from_dict({"asr_backend": backend}).asr_backend == backend
