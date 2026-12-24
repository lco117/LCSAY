"""Edge 在线识别：报文、WebSocket 帧、流式句界、引擎接线。全程假服务器，不联网。"""

from __future__ import annotations

import socket
import struct
import threading
import time

import numpy as np
import pytest

from lcsay import edge_asr, models
from lcsay.edge_asr import (
    EdgeASR,
    EdgeConnection,
    EdgeStream,
    WebSocket,
    WsClosed,
    audio_message,
    parse_message,
    sec_ms_gec,
    text_message,
)
from lcsay.engine import Engine, new_stream, rolling_config, streaming_only
from lcsay.settings import Settings
from lcsay.stream_asr import RollingStreamASR


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------- 报文
def test_gec_is_stable_within_five_minutes():
    base = 1_800_000_000 - (1_800_000_000 + 11644473600) % 300
    assert sec_ms_gec(base) == sec_ms_gec(base + 299)
    assert sec_ms_gec(base) != sec_ms_gec(base + 300)
    assert len(sec_ms_gec(base)) == 64 and sec_ms_gec(base).isupper()


def test_messages_round_trip():
    path, data = parse_message(text_message("speech.hypothesis", {"Text": "你好"}, "r1"))
    assert (path, data) == ("speech.hypothesis", {"Text": "你好"})
    raw = audio_message("r1", b"\x01\x02", "audio/x-wav")
    n = struct.unpack(">H", raw[:2])[0]
    head = raw[2:2 + n].decode()
    assert "Path:audio" in head and "X-RequestId:r1" in head and raw[2 + n:] == b"\x01\x02"
    assert parse_message(b"\x00") == ("", {})


def test_locales_and_support():
    assert edge_asr.locale_for("zh") == "zh-CN" and edge_asr.locale_for("ja") == "ja-JP"
    assert edge_asr.supported_language("fr")
    assert not edge_asr.supported_language("xx-custom")


# ---------------------------------------------------------------- WebSocket 帧
class _Sock:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.sent: list[bytes] = []
        self.reads = 0

    def recv(self, _n):
        self.reads += 1
        if not self.data:
            raise TimeoutError
        chunk, self.data = self.data[:3], self.data[3:]   # 故意一次只给 3 字节
        return chunk

    def settimeout(self, _t):
        pass

    def sendall(self, b):
        self.sent.append(b)

    def close(self):
        pass


def _ws(data: bytes) -> WebSocket:
    ws = WebSocket.__new__(WebSocket)
    ws._sock, ws._buf, ws.closed = _Sock(data), b"", False
    ws._fragments, ws._frag_op = [], 0
    return ws


def _frame(op: int, payload: bytes, fin: bool = True) -> bytes:
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | op])
    head += bytes([n]) if n < 126 else bytes([126]) + struct.pack("!H", n)
    return head + payload


def test_ws_reads_fragmented_and_long_messages_and_answers_ping():
    long = b"x" * 300
    data = (_frame(0x9, b"hi") + _frame(0x1, "你".encode(), fin=False)
            + _frame(0x0, "好".encode()) + _frame(0x2, long))
    ws = _ws(data)
    assert ws.recv(1.0) == "你好"
    assert ws.recv(1.0) == long
    pong = ws._sock.sent[0]
    assert pong[0] == 0x8A and pong[1] & 0x80                  # 客户端帧必须带掩码
    with pytest.raises(TimeoutError):
        ws.recv(0.01)


def test_ws_zero_timeout_still_reads_socket():
    ws = _ws(_frame(0x1, b"ok"))
    assert ws.recv(0.0) == "ok"                    # 轮询用 0 超时：必须真去读 socket
    with pytest.raises(TimeoutError):
        ws.recv(0.0)
    assert ws._sock.reads > 1


def test_ws_masks_outgoing_frames():
    ws = _ws(b"")
    ws.send_binary(b"abcd")
    frame = ws._sock.sent[0]
    mask, body = frame[2:6], frame[6:]
    assert bytes(b ^ mask[i % 4] for i, b in enumerate(body)) == b"abcd"


def test_ws_close_frame_raises_closed():
    ws = _ws(_frame(0x8, b""))
    with pytest.raises(edge_asr.WsClosed):
        ws.recv(1.0)


# ---------------------------------------------------------------- 假服务器
class FakeServer:
    """记下每条连接收到的音频；收到收尾空帧就回定稿 + turn.end。"""

    def __init__(self, text: str = "你好世界") -> None:
        self.text = text
        self.connections: list[FakeWs] = []

    def __call__(self, url, headers):
        ws = FakeWs(self)
        self.connections.append(ws)
        return ws


class FakeWs:
    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.audio = 0
        self.turns = 0
        self.inbox: list[str] = []
        self.lock = threading.Lock()
        self.closed = False

    def send_text(self, text: str) -> None:
        if "Path:speech.context" in text:
            self.turns += 1

    def send_binary(self, data: bytes) -> None:
        n = struct.unpack(">H", data[:2])[0]
        body = data[2 + n:]
        with self.lock:
            if body == b"":
                self.inbox += [text_message("speech.phrase", {
                    "RecognitionStatus": "Success", "DisplayText": self.server.text}),
                    text_message("turn.end", {})]
            elif not body.startswith(b"RIFF"):
                self.audio += len(body)
                if self.audio >= 16000:                       # 说了半秒给一次中间结果
                    self.inbox.append(text_message("speech.hypothesis", {"Text": "你好"}))

    def recv(self, timeout):
        with self.lock:
            if self.inbox:
                return self.inbox.pop(0)
        time.sleep(min(timeout, 0.005))
        raise TimeoutError

    def close(self):
        self.closed = True


def _run(stream: EdgeStream, chunks: list[np.ndarray]) -> None:
    stream.start()
    for c in chunks:
        stream.feed(c)
    time.sleep(0.2)
    stream.stop()


def _voice(n):
    return [np.full(1600, 0.05, dtype=np.float32) for _ in range(n)]          # 每块 100 ms


def _quiet(n):
    return [np.zeros(1600, dtype=np.float32) for _ in range(n)]


def test_stream_sends_only_speech_and_finalizes():
    server = FakeServer()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    partials, finals = [], []
    stream.on_partial = lambda s, t: partials.append(s + t)
    stream.on_final = finals.append
    _run(stream, _quiet(30) + _voice(10) + _quiet(10))
    assert finals == ["你好世界"]
    assert "你好" in partials
    sent = sum(c.audio for c in server.connections)
    # 开口前 3 s 静音只补约 0.5 s；说话 1 s；静音满 500 ms 收尾
    assert sent <= (0.6 + 1.0 + 0.6) * 16000 * 2                # 远少于 4 s 全量
    assert stream.final_audio.size > 0


def test_a_turn_without_words_is_reported_as_empty():
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=FakeServer(""))
    finals: list[str] = []
    empty: list[int] = []
    stream.on_final = finals.append
    stream.on_empty = lambda: empty.append(1)
    _run(stream, _quiet(5) + _voice(4) + _quiet(10))
    assert finals == [] and empty == [1]


def test_pure_silence_sends_nothing():
    server = FakeServer()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    finals: list[str] = []
    stream.on_final = finals.append
    _run(stream, _quiet(40))
    assert finals == [] and sum(c.audio for c in server.connections) == 0


def test_two_sentences_reuse_warm_connection():
    server = FakeServer()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    finals: list[str] = []
    stream.on_final = finals.append
    chunks = _voice(8) + _quiet(8)
    stream.start()
    for c in chunks:
        stream.feed(c)
    time.sleep(0.3)
    for c in chunks:
        stream.feed(c)
    time.sleep(0.3)
    stream.stop()
    assert finals == ["你好世界", "你好世界"]
    assert len(server.connections) <= 2                        # 不是每句都新连


def test_connect_failure_reports_error_once():
    def refuse(url, headers):
        raise OSError("被墙了")

    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=refuse)
    errors: list[str] = []
    stream.on_error = errors.append
    _run(stream, _voice(5) + _quiet(8) + _voice(5) + _quiet(8))
    assert len(errors) == 1 and "微软" in errors[0]


# ---------------------------------------------------------------- 断线补发
class FlakyWs(FakeWs):
    """第一条连接收够 `cut_after` 字节音频就当场断掉；记下每帧多大。"""

    def __init__(self, server) -> None:
        super().__init__(server)
        self.frames: list[int] = []
        self.dead = False

    def alive(self) -> bool:
        return not self.dead

    def send_binary(self, data: bytes) -> None:
        if self.dead:
            raise WsClosed("断了")
        self.frames.append(len(data))
        super().send_binary(data)
        cut = self.server.cut_after
        if cut and self is self.server.connections[0] and self.audio >= cut:
            self.dead = True

    def recv(self, timeout):
        if self.dead:
            raise WsClosed("服务器关闭了连接")
        return super().recv(timeout)


class FlakyServer(FakeServer):
    def __init__(self, cut_after: int = 0) -> None:
        super().__init__()
        self.cut_after = cut_after

    def __call__(self, url, headers):
        ws = FlakyWs(self)
        self.connections.append(ws)
        return ws


def test_a_connection_lost_mid_sentence_is_replayed_on_a_new_one():
    server = FlakyServer(cut_after=16000 * 2 * 2)               # 说到第 2 秒断线
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    finals, errors = [], []
    stream.on_final, stream.on_error = finals.append, errors.append
    _run(stream, _voice(40) + _quiet(8))
    assert finals == ["你好世界"] and errors == []              # 整句由新连接定稿，不打扰人
    assert stream.resumed == 1
    assert server.connections[1].audio >= 4 * 16000 * 2         # 断线前说的也补过去了


def test_gives_up_after_a_few_replays_and_keeps_what_was_heard():
    class Hopeless(FlakyServer):
        def __call__(self, url, headers):
            ws = super().__call__(url, headers)
            ws.dead = True
            return ws

    server = Hopeless()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    errors: list[str] = []
    stream.on_error = errors.append
    _run(stream, _voice(6) + _quiet(8))
    assert len(errors) == 1 and stream.resumed == 0
    assert len(server.connections) < 30                         # 没有没完没了地重连


def test_long_audio_goes_out_in_small_frames():
    """单帧满 64 KB 服务器就关连接：补发几秒音频要拆开。"""
    server = FlakyServer()
    conn = EdgeConnection("zh-CN", connect=server)
    conn.begin_turn()
    conn.send(b"\x01\x00" * (16000 * 6))
    assert max(server.connections[0].frames) < 40000
    assert server.connections[0].audio == 16000 * 6 * 2


def test_a_dead_spare_connection_is_not_used():
    server = FlakyServer()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    finals: list[str] = []
    stream.on_final = finals.append
    stream._prepare_warm()
    server.connections[0].dead = True
    _run(stream, _voice(10) + _quiet(8))
    assert finals == ["你好世界"]
    assert server.connections[0].audio == 0 and stream.resumed == 0


def test_leftover_after_the_first_sentence_gets_another_turn():
    """收尾时服务器只认了前半截：后面那句再开一轮，不能丢。"""
    server = FakeServer()
    stream = EdgeStream("zh-CN", rolling_config(Settings()), connect=server)
    stream._conn = EdgeConnection("zh-CN", connect=server)
    stream._conn.begin_turn()
    stream._turn_sent = [np.full(16000 * 4, 0.05, dtype=np.float32)]
    stream._ending_at = time.monotonic()
    stream._heard_s = 2.0
    assert stream._leftover()
    stream._continue_turn(stream._conn)
    assert server.connections[0].turns == 2
    assert server.connections[0].audio >= 2 * 16000 * 2
    stream._heard_s = 1.9                                       # 剩下的不到一个字：收工
    assert not stream._leftover()


def test_sending_does_not_inherit_the_polling_timeout():
    """轮询收报文把 socket 超时调到 1 毫秒，发之前要调回来，不然缓冲区一满就误判断线。"""
    ws = _ws(b"")
    seen: list[float] = []
    ws._sock.settimeout = seen.append
    ws.send_text("hi")
    assert seen and seen[-1] >= 1.0


def test_ws_alive_notices_a_close_without_losing_messages():
    ws = _ws(_frame(0x1, b"hello"))
    assert ws.alive() and ws.recv(0.1) == "hello"
    assert not _ws(_frame(0x8, b"")).alive()


# ---------------------------------------------------------------- 引擎接线
def test_settings_keep_edge_and_status_is_present(home):
    s = Settings(asr_backend="edge")
    s.normalize()
    assert s.asr_backend == "edge"
    assert models.model_status("edge")["present"] is True


def test_new_stream_picks_edge_stream():
    asr = EdgeASR(language_of=lambda ch: "ja" if ch == "speaker" else "zh",
                  connect=FakeServer())
    assert streaming_only(asr)
    mic = new_stream(asr, rolling_config(Settings()), channel="mic")
    spk = new_stream(asr, rolling_config(Settings()), channel="speaker")
    assert isinstance(mic, EdgeStream) and mic.locale == "zh-CN"
    assert spk.locale == "ja-JP"

    class Plain:
        pass

    assert isinstance(new_stream(Plain(), rolling_config(Settings())), RollingStreamASR)


def test_engine_loads_edge_without_model(home, monkeypatch):
    monkeypatch.setattr(EdgeASR, "warmup", lambda self: 0.0)

    def no_qwen(*_a, **_kw):
        raise AssertionError("选了 Edge 不该构建 Qwen3-ASR")

    monkeypatch.setattr("lcsay.engine.models.build_asr", no_qwen)
    settings = Settings(asr_backend="edge", source_lang="ko", speaker_source_lang="en")
    settings.osc_enabled = False
    engine = Engine(lambda: settings)
    try:
        info = engine.load(warmup=True)
        assert info["backend"] == "edge" and info["hotword_support"] is False
        assert engine.asr.locale("mic") == "ko-KR"
        assert engine.asr.locale("speaker") == "en-US"
    finally:
        engine.unload()


def test_engine_reports_unreachable_edge(home, monkeypatch):
    def boom(self):
        raise OSError("timed out")

    monkeypatch.setattr(EdgeASR, "warmup", boom)
    settings = Settings(asr_backend="edge")
    settings.osc_enabled = False
    engine = Engine(lambda: settings)
    from lcsay.engine import EngineError

    with pytest.raises(EngineError, match="Edge"):
        engine.load(warmup=True)


def test_connects_through_an_http_proxy():
    """开了代理就先发 CONNECT，代理回 200 之后这条线路才算通。"""
    from lcsay.edge_asr import open_socket

    server = socket.create_server(("127.0.0.1", 0))
    seen: list[bytes] = []

    def serve() -> None:
        for reply in (b"HTTP/1.1 200 Connection established", b"HTTP/1.1 403 Forbidden"):
            conn, _ = server.accept()
            with conn:
                seen.append(conn.recv(4096))
                conn.sendall(reply + b"\r\n\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    proxy = f"http://127.0.0.1:{server.getsockname()[1]}"
    open_socket("example.invalid", 443, 5, proxy).close()
    with pytest.raises(ConnectionError, match="403"):
        open_socket("example.invalid", 443, 5, proxy)
    thread.join(5)
    server.close()
    assert seen[0].startswith(b"CONNECT example.invalid:443 HTTP/1.1\r\n")
