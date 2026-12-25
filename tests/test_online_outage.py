"""在线识别：断网、密钥失效时重连有间隔、说的话先攒着、停下和卸载不干等；没说话就不发声音。
全程假连接。"""

from __future__ import annotations

import struct
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import edge_asr
from lcsay.cloud_asr import UPLOAD_CONNECT_S, CloudASR, Uploader
from lcsay.edge_asr import EdgeStream, Refused, WsClosed, text_message
from lcsay.engine import Engine, rolling_config
from lcsay.settings import Settings

LOUD = np.full(1024, 0.2, dtype=np.float32)                     # 64 毫秒一块，和真的采集一样
QUIET = np.zeros(1024, dtype=np.float32)


class Ws:
    """收到收尾空帧后隔 `delay` 秒给定稿；`delay` 是 None 就一直不回。"""

    def __init__(self, delay: float | None = 0.0) -> None:
        self.delay = delay
        self.audio = 0
        self.turns = 0
        self.closed = False
        self.inbox: list[tuple[float, str]] = []

    def send_text(self, text: str) -> None:
        self.turns += "Path:speech.context" in text

    def send_binary(self, data: bytes) -> None:
        body = data[2 + struct.unpack(">H", data[:2])[0]:]
        if body and not body.startswith(b"RIFF"):
            self.audio += len(body)
        elif not body and self.delay is not None:
            at = time.monotonic() + self.delay
            self.inbox += [(at, text_message("speech.phrase", {
                "RecognitionStatus": "Success", "DisplayText": f"第{self.turns}句"})),
                (at, text_message("turn.end", {}))]

    def recv(self, timeout: float) -> str:
        if self.inbox and time.monotonic() >= self.inbox[0][0]:
            return self.inbox.pop(0)[1]
        time.sleep(min(timeout, 0.005))
        raise TimeoutError

    def close(self) -> None:
        self.closed = True


class Line:
    """`error` 不空就连不上；记下连了几次、连上的有哪些。"""

    def __init__(self, error: Exception | None = None, delay: float | None = 0.0) -> None:
        self.error, self.delay = error, delay
        self.calls = 0
        self.made: list[Ws] = []

    def __call__(self, _url: str, _headers: dict) -> Ws:
        self.calls += 1
        if self.error is not None:
            raise self.error
        self.made.append(Ws(self.delay))
        return self.made[-1]


class Stuck:
    """连接一直没有回应，直到 `free`。"""

    def __init__(self) -> None:
        self.trying, self.free = threading.Event(), threading.Event()
        self.made: list[Ws] = []

    def __call__(self, _url: str, _headers: dict) -> Ws:
        self.trying.set()
        self.free.wait(30)
        self.made.append(Ws())
        return self.made[-1]


def make(connect, **kw):
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=connect, **kw)
    shown: list[str] = []
    finals: list[str] = []
    stream.on_error, stream.on_final = shown.append, finals.append
    return stream, shown, finals


# ---------------------------------------------------------------- 重连的间隔
@pytest.mark.parametrize("error", [Refused("密钥不对"), OSError("没有网络")])
def test_talking_does_not_reconnect_on_every_block(error):
    line = Line(error)
    stream, shown, _finals = make(line)
    for _ in range(94):                                         # 说 6 秒
        stream._on_chunk(LOUD)
    assert line.calls <= 3 and len(shown) == 1


def test_waits_longer_after_each_failure():
    stream, _shown, _finals = make(Line(OSError("x")))
    waits = []
    for _ in range(6):
        stream._retry_at = 0.0
        stream._open()
        waits.append(round(stream._retry_at - time.monotonic()))
    assert waits == [1, 2, 4, 8, 15, 15]
    stream._recovered()
    stream._opener = lambda _code: (_ for _ in ()).throw(Refused("密钥不对"))
    stream._open()
    assert round(stream._retry_at - time.monotonic()) == 15     # 再连也没用：直接隔最久


def test_changing_the_key_tries_again_at_once():
    line = Line(Refused("密钥不对"))
    key = {"now": "旧"}
    stream, _shown, _finals = make(line, setup_of=lambda: key["now"])
    stream._on_chunk(LOUD)
    stream._on_chunk(LOUD)
    assert line.calls == 1
    key["now"], line.error = "新", None
    stream._on_chunk(LOUD)
    assert stream._in_turn and line.made[0].audio == 3 * LOUD.size * 2      # 前面说的也补上了


def test_keeps_reminding_while_someone_talks(monkeypatch):
    stream, shown, _finals = make(Line(OSError("x")))
    stream._on_chunk(LOUD)
    stream._on_chunk(LOUD)
    assert len(shown) == 1
    stream._shown_at -= edge_asr.NOTICE_EVERY_S
    stream._on_chunk(LOUD)
    assert len(shown) == 2 and shown[0] == shown[1]


def test_background_reconnects_stay_quiet():
    """没人说话时后台也会重连备用的那条：只有头一次弹提示。"""
    stream, shown, _finals = make(Line(OSError("x")))
    for _ in range(3):
        stream._retry_at, stream._shown_at = 0.0, -1e9
        stream._refresh_warm()
    assert stream.errors == 3 and len(shown) == 1


# ---------------------------------------------------------------- 攒着，连上了补发
def test_speech_during_an_outage_is_sent_once_back_online():
    line = Line(OSError("没有网络"))
    stream, _shown, finals = make(line)
    for chunk in [LOUD] * 20 + [QUIET] * 30:                    # 说 1.3 秒，再安静 1.9 秒
        stream._on_chunk(chunk)
    line.error, stream._retry_at = None, 0.0
    stream._begin_turn()
    ws = line.made[0]
    assert not stream._in_turn and stream._ending_at            # 早就说完了：发完马上收尾
    assert 20 * LOUD.size * 2 <= ws.audio <= 40 * LOUD.size * 2     # 后面那段长静音没发
    stream._pump(0.0)
    assert finals == ["第1句"]


def test_losing_the_network_mid_sentence_keeps_the_unheard_part():
    line = Line()
    stream, _shown, finals = make(line)
    empty: list[int] = []
    stream.on_empty = lambda: empty.append(1)
    for _ in range(5):
        stream._on_chunk(LOUD)
    line.error = OSError("没有网络")
    line.made[0].send_binary = lambda _d: (_ for _ in ()).throw(WsClosed("断了"))
    stream._on_chunk(LOUD)
    assert not stream._in_turn and stream._pending_voice and not empty
    line.error, stream._retry_at = None, 0.0
    stream._on_chunk(LOUD)
    assert line.made[1].audio == 7 * LOUD.size * 2
    stream._end_turn()
    stream._pump(0.0)
    assert finals == ["第1句"]


def test_old_held_speech_is_dropped():
    line = Line(OSError("没有网络"))
    stream, _shown, _finals = make(line)
    empty: list[int] = []
    stream.on_empty = lambda: empty.append(1)
    stream.start()
    stream.feed(LOUD)
    deadline = time.monotonic() + 5
    while not stream._pending_voice and time.monotonic() < deadline:
        time.sleep(0.01)
    stream._last_voice_at -= edge_asr.RESUME_MAX_S + 1
    while not empty and time.monotonic() < deadline:
        time.sleep(0.01)
    stream.stop()
    assert empty == [1] and not stream._pending_voice and not stream._preroll


# ---------------------------------------------------------------- 停下
def test_stop_does_not_wait_for_a_connection_that_never_opens(monkeypatch):
    monkeypatch.setattr(edge_asr, "OPEN_GRACE_S", 0.3)
    line = Stuck()
    stream, shown, finals = make(line)
    stream.start()
    stream.feed(LOUD)
    assert line.trying.wait(5)
    thread, started = stream._thread, time.monotonic()
    stream.stop()
    assert time.monotonic() - started < 3 and "没有回应" in shown[0]
    line.free.set()                                             # 后来又连上了：直接关掉，不发声音
    thread.join(5)
    assert not thread.is_alive() and finals == []
    assert all(ws.closed and not ws.audio for ws in line.made)


def test_no_answer_is_said_and_the_connection_is_not_reused():
    line = Line(delay=None)
    stream, shown, finals = make(line)
    stream.final_wait_s = 0.2
    stream._on_chunk(LOUD)
    stream._asked_at = time.monotonic()
    stream._wind_down()
    assert finals == [] and "没有回应" in shown[0]
    assert line.made[0].closed and stream._conn is None and stream._warm is None


def test_a_second_sentence_waiting_behind_the_first_is_not_lost_on_stop():
    line = Line(delay=0.4)
    stream, _shown, finals = make(line)
    stream.start()
    for chunk in [LOUD] * 8 + [QUIET] * 9 + [LOUD] * 8:
        stream.feed(chunk)
    stream.stop()
    assert finals == ["第1句", "第2句"]


def test_no_fresh_retries_once_the_user_is_waiting(monkeypatch):
    monkeypatch.setattr(edge_asr, "OPEN_GRACE_S", 0.0)
    line = Line()
    stream, shown, _finals = make(line)
    stream._on_chunk(LOUD)
    stream._asked_at = time.monotonic() - 1
    stream._drop("断了")
    assert line.calls == 1 and shown == ["断了"]


# ---------------------------------------------------------------- 引擎：卸载模型不卡
def _engine() -> Engine:
    settings = Settings(asr_backend="edge")
    settings.osc_enabled = False
    engine = Engine(lambda: settings)
    engine.asr = SimpleNamespace(close=lambda: None, streaming=True)
    return engine


def test_unload_lets_go_of_a_stuck_speaker_stream():
    engine, line = _engine(), Stuck()
    stream, _shown, _finals = make(line)
    stream.start()
    assert line.trying.wait(5)
    engine._speaker_rolling = stream
    started = time.monotonic()
    engine.unload()
    assert time.monotonic() - started < 3 and engine.asr is None
    line.free.set()


def test_unload_hurries_a_thread_that_waits_for_the_last_sentence():
    engine = _engine()
    stream, _shown, _finals = make(Line(delay=None))
    stream.final_wait_s = 30.0
    stream.start()
    stream.feed(LOUD)
    holding = threading.Event()

    def end() -> None:
        with engine._life_lock:                                 # 松开说话键：占着锁等定稿
            holding.set()
            engine._stop_stream(stream)

    thread = threading.Thread(target=end, daemon=True)
    thread.start()
    assert holding.wait(5)
    deadline = time.monotonic() + 5
    while not engine._finishing and time.monotonic() < deadline:
        time.sleep(0.01)
    started = time.monotonic()
    engine.unload()
    assert time.monotonic() - started < 5
    thread.join(5)
    assert not thread.is_alive() and not engine._finishing


# ---------------------------------------------------------------- 开了麦没说话
class Heard:
    """整段识别收到的每一段有多长。"""

    streaming = True

    def __init__(self) -> None:
        self.sizes: list[int] = []

    def transcribe(self, pcm: np.ndarray) -> SimpleNamespace:
        self.sizes.append(pcm.size)
        return SimpleNamespace(text="轻声说的话", audio_seconds=1.0, infer_seconds=0.1)

    def close(self) -> None:
        pass


class Loudness:
    """假的人声判定：有一点声音就算人声。"""

    def reset(self) -> None:
        pass

    def probability(self, block: np.ndarray) -> float:
        return 1.0 if np.abs(block).max() > 0.001 else 0.0


@pytest.fixture
def online(monkeypatch):
    engine = _engine()
    engine.asr = Heard()
    monkeypatch.setattr(engine, "_ensure_vad", Loudness)
    monkeypatch.setattr(engine, "_record", lambda *_a: {})
    return engine


def test_silence_is_never_uploaded(online):
    online._parts = [QUIET] * 50
    assert online._transcribe_parts() == [] and online._parts == []
    online._parts = [QUIET] * 25 + [np.full(1024, 0.003, np.float32)] * 2 + [QUIET] * 25
    assert online._transcribe_parts() == []                     # 一声轻响不算说话
    assert online.asr.sizes == []


def test_no_upload_when_voice_detection_is_broken(online, monkeypatch):
    def broken() -> None:
        raise OSError("模型打不开")

    monkeypatch.setattr(online, "_ensure_vad", broken)
    online._parts = [LOUD] * 20
    assert online._transcribe_parts() == [] and online.asr.sizes == []


def test_speech_too_quiet_for_the_stream_is_still_recognized(online):
    """声音太轻，边说边发那条路没当成开口：说完后补认，只发有人声的那一段。"""
    online._parts = [QUIET] * 40 + [np.full(1024, 0.003, np.float32)] * 10 + [QUIET] * 40
    assert online._transcribe_parts() == ["轻声说的话"]
    assert 10 * 1024 <= online.asr.sizes[0] <= 15 * 1024


def test_what_was_already_sent_is_not_sent_again(online):
    online._caption.tried = True
    online._parts = [LOUD] * 20
    assert online._transcribe_parts() == [] and online.asr.sizes == []


def test_caption_remembers_whether_anything_was_sent(online, monkeypatch):
    for chunks, tried in (([QUIET] * 20, False), ([LOUD] * 10, True)):
        stream, _shown, _finals = make(Line())
        monkeypatch.setattr("lcsay.engine.caption.new_stream",
                            lambda *_a, stream=stream, **_k: stream)
        monkeypatch.setattr(online, "feed_sentence", lambda *_a, **_k: None)
        online._caption.begin()
        for chunk in chunks:
            online._caption.feed(chunk)
        online._caption.end()
        assert online._caption.tried is tried


# ---------------------------------------------------------------- 云端
def test_upload_gives_up_early_when_it_cannot_connect():
    settings = Settings()
    client = Uploader(lambda: settings)._client("https://api.example.com/v1")
    assert client.timeout.connect == UPLOAD_CONNECT_S < client.timeout.read


def test_cloud_streams_watch_the_key():
    settings = Settings(ali_asr_key="a")
    stream = CloudASR(lambda: settings).stream(rolling_config(settings))
    before = stream._setup_of()
    settings.ali_asr_key = "b"
    assert stream._setup_of() != before
