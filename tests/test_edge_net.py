"""Edge 识别的网络层与出错分支：假 socket / 假连接，不联网。"""

from __future__ import annotations

import base64
import hashlib
import socket
import ssl
import struct
import time

import numpy as np
import pytest

from lcsay import edge_asr
from lcsay.edge_asr import (
    EdgeASR,
    EdgeConnection,
    EdgeStream,
    WebSocket,
    WsClosed,
    open_socket,
    parse_message,
    phrase_text,
    system_proxy,
    text_message,
)


class FakeSock:
    def __init__(self, replies=(), send_error=False):
        self.replies = list(replies)
        self.sent = b""
        self.closed = False
        self.send_error = send_error

    def recv(self, _n):
        if not self.replies:
            raise TimeoutError
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def sendall(self, data):
        if self.send_error:
            raise OSError("broken pipe")
        self.sent += data

    def settimeout(self, _t):
        pass

    def close(self):
        self.closed = True


def test_parse_binary_and_bad_json():
    head = b"Path:turn.end\r\n"
    assert parse_message(struct.pack(">H", len(head)) + head + b"not json") == ("turn.end", {})
    assert parse_message("X: 1\r\n\r\n[1]") == ("", {})


def test_system_proxy(monkeypatch):
    monkeypatch.setattr(edge_asr, "proxy_bypass", lambda _h: True)
    assert system_proxy("h") == ""
    monkeypatch.setattr(edge_asr, "proxy_bypass", lambda _h: False)
    monkeypatch.setattr(edge_asr, "getproxies", lambda: {"https": "http://p:1"})
    assert system_proxy("h") == "http://p:1"


def test_open_socket_direct_and_through_proxy(monkeypatch):
    sock = FakeSock([b"HTTP/1.1 200 OK\r\n", b"\r\n"])
    targets = []
    monkeypatch.setattr(socket, "create_connection",
                        lambda addr, timeout: targets.append(addr) or sock)
    assert open_socket("h", 443, 1.0) is sock
    assert open_socket("h", 443, 1.0, "user:p%40ss@proxy:8080") is sock
    assert targets[-1] == ("proxy", 8080)
    assert base64.b64encode(b"user:p@ss") in sock.sent
    with pytest.raises(ConnectionError, match="看不懂"):
        open_socket("h", 443, 1.0, "http://")


@pytest.mark.parametrize("reply, message", [
    ([b"HTTP/1.1 407 Auth\r\n\r\n"], "拒绝"), ([b""], "没有应答")])
def test_open_socket_proxy_failures(monkeypatch, reply, message):
    sock = FakeSock(reply)
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_k: sock)
    with pytest.raises(ConnectionError, match=message):
        open_socket("h", 443, 1.0, "proxy:80")
    assert sock.closed


class Handshake(FakeSock):
    """按请求里的 key 算出正确的应答。"""

    def __init__(self, status="101 Switching", accept=None):
        super().__init__()
        self.status, self.accept = status, accept

    def recv(self, _n):
        key = self.sent.split(b"Sec-WebSocket-Key: ")[1].split(b"\r\n")[0].decode()
        accept = self.accept or base64.b64encode(
            hashlib.sha1((key + WebSocket.GUID).encode()).digest()).decode()
        return (f"HTTP/1.1 {self.status}\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode()


@pytest.fixture
def wire(monkeypatch):
    """让 `WebSocket(...)` 连到指定的假 socket。"""
    holder = {}
    monkeypatch.setattr(edge_asr, "system_proxy", lambda _h: "")
    monkeypatch.setattr(edge_asr, "open_socket", lambda *_a: holder["sock"])
    monkeypatch.setattr(ssl, "create_default_context", lambda: type(
        "Ctx", (), {"wrap_socket": staticmethod(lambda raw, server_hostname: raw)})())

    def use(sock):
        holder["sock"] = sock
        return sock

    return use


def test_websocket_handshake(wire):
    sock = wire(Handshake())
    ws = WebSocket("wss://example.test/path?q=1", {"Origin": "o"})
    assert b"GET /path?q=1 HTTP/1.1" in sock.sent and b"Origin: o" in sock.sent
    ws.close()
    assert ws.closed and sock.closed
    ws.close()
    with pytest.raises(WsClosed):
        ws.send_text("x")


@pytest.mark.parametrize("sock, message", [
    (Handshake(status="403 Forbidden"), "握手被拒"),
    (Handshake(accept="nope"), "校验失败"),
])
def test_websocket_rejects_bad_handshake(wire, sock, message):
    wire(sock)
    with pytest.raises(ConnectionError, match=message):
        WebSocket("wss://example.test/")


@pytest.mark.parametrize("reply", [[b""], [b"x" * 70000]])
def test_websocket_broken_head(wire, reply):
    sock = wire(FakeSock(reply))
    with pytest.raises(ConnectionError):
        WebSocket("wss://example.test/")
    assert sock.closed


def test_websocket_requires_wss():
    with pytest.raises(ValueError):
        WebSocket("http://example.test/")


def _socket(sock):
    ws = WebSocket.__new__(WebSocket)
    ws._sock, ws._buf, ws.closed, ws._fragments, ws._frag_op = sock, b"", False, [], 0
    return ws


def test_send_frame_sizes_and_failure():
    ws = _socket(FakeSock())
    ws.send_binary(b"a" * 200)
    ws.send_binary(b"a" * 70000)
    assert ws._sock.sent[1] == 0x80 | 126
    ws._sock.send_error = True
    with pytest.raises(WsClosed):
        ws.send_text("x")
    assert ws.closed


def test_recv_long_masked_and_pong():
    body = b"z" * 70000
    mask = b"\x00\x00\x00\x00"
    frames = (bytes([0x8A, 0])                                             # pong：忽略
              + bytes([0x82, 0x80 | 127]) + struct.pack("!Q", len(body)) + mask + body)
    assert _socket(FakeSock([frames])).recv(1.0) == body


@pytest.mark.parametrize("item", [OSError("reset"), b""])
def test_recv_connection_lost(item):
    ws = _socket(FakeSock([item]))
    with pytest.raises(WsClosed):
        ws.recv(1.0)
    assert ws.closed


def test_phrase_text():
    assert phrase_text({"RecognitionStatus": "NoMatch"}) == ""
    assert phrase_text({"RecognitionStatus": "Success", "DisplayText": " a "}) == "a"


# ---------------------------------------------------------------- 流式适配的出错分支
class FakeWs:
    """可编程的 WebSocket：按队列吐事件，按开关让发送失败。"""

    def __init__(self):
        self.inbox: list = []
        self.sent: list = []
        self.closed = False
        self.fail_text = self.fail_binary = False

    def send_text(self, text):
        if self.fail_text:
            raise WsClosed("text")
        self.sent.append(text)

    def send_binary(self, data):
        if self.fail_binary:
            raise WsClosed("binary")
        self.sent.append(data)

    def recv(self, _timeout):
        if not self.inbox:
            raise TimeoutError
        item = self.inbox.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True


def phrase(text, offset=0, duration=0):
    return text_message("speech.phrase", {"RecognitionStatus": "Success", "DisplayText": text,
                                          "Offset": offset, "Duration": duration})


class Factory:
    def __init__(self):
        self.made: list[FakeWs] = []
        self.fail = False
        self.mute = False                               # 之后新开的连接：能连上，但发不出音频

    def __call__(self, _url, _headers):
        if self.fail:
            raise ConnectionError("down")
        self.made.append(FakeWs())
        self.made[-1].fail_binary = self.mute
        return self.made[-1]


LOUD = np.full(1600, 0.2, dtype=np.float32)
QUIET = np.zeros(1600, dtype=np.float32)


def make_stream(factory, **kw):
    stream = EdgeStream("zh-CN", connect=factory, **kw)
    stream.errors_seen = []
    stream.finals = []
    stream.on_error = stream.errors_seen.append
    stream.on_final = stream.finals.append
    return stream


def test_vad_voicing_and_vad_failure():
    class Vad:
        prob = 0.9

        def probability(self, _block):
            if self.prob < 0:
                raise RuntimeError
            return self.prob

    stream = make_stream(Factory(), vad=Vad())
    assert stream._is_voiced(LOUD)
    stream._vad.prob = 0.0
    assert not stream._is_voiced(LOUD)
    stream._vad.prob = -1
    assert stream._is_voiced(LOUD) and stream._vad is None
    stream._on_chunk(np.zeros(0, np.float32))


def test_cannot_connect_reports_once():
    factory = Factory()
    factory.fail = True
    stream = make_stream(factory)
    stream._on_chunk(LOUD)
    stream._on_chunk(LOUD)
    assert len(stream.errors_seen) == 1 and stream.errors == 1     # 第二块还没到重试的时候
    assert not stream._in_turn and stream._preroll_n == 2 * LOUD.size       # 说的话先留着

    def boom(_m):
        raise RuntimeError

    stream.on_error = boom
    stream._shown_at = -1e9
    stream._error("x")


def test_begin_turn_failure_on_fresh_connection_drops():
    factory = Factory()
    stream = make_stream(factory)
    stream._conn = EdgeConnection("zh-CN", connect=factory)
    factory.made[0].fail_text = True
    stream._begin_turn()
    assert stream._conn is None and "开始识别失败" in stream.errors_seen[0]


@pytest.mark.parametrize("second", ["ok", "refused", "broken"])
def test_stale_warm_connection_is_replaced(second):
    factory = Factory()
    stream = make_stream(factory)
    stream._prepare_warm()
    factory.made[0].fail_text = True
    if second == "refused":
        factory.fail = True
    elif second == "broken":
        original = factory.__call__

        def broken(url, headers):
            ws = original(url, headers)

            def flaky(text, ws=ws):
                if "speech.context" in text:
                    raise WsClosed("again")

            ws.send_text = flaky
            return ws

        stream._connect = broken
    stream._on_chunk(LOUD)
    assert stream._in_turn is (second == "ok")


def test_old_warm_connection_is_recycled(monkeypatch):
    factory = Factory()
    stream = make_stream(factory)
    stream._prepare_warm()
    monkeypatch.setattr(edge_asr, "WARM_MAX_S", -1.0)
    stream._begin_turn()
    assert factory.made[0].closed and len(factory.made) == 2
    stream._drop("x")
    stream._retry_at = 0.0
    stream._prepare_warm()
    stream._refresh_warm()
    assert factory.made[-2].closed


def test_send_failure_moves_to_a_new_connection_quietly():
    factory = Factory()
    stream = make_stream(factory)
    stream._on_chunk(LOUD)
    factory.made[0].fail_binary = True
    stream._on_chunk(LOUD)
    assert stream.errors_seen == [] and stream.resumed == 1
    assert stream._in_turn and factory.made[0].closed and len(factory.made) == 2
    sent = b"".join(item for item in factory.made[1].sent if isinstance(item, bytes))
    assert len(sent) >= 2 * LOUD.size * 2                # 断线前后的两块都补过去了


def test_send_and_end_failures():
    factory = Factory()
    stream = make_stream(factory)
    stream._on_chunk(LOUD)
    factory.made[0].fail_binary = factory.mute = True    # 换了新连接也发不出去：这才报错
    stream._on_chunk(LOUD)
    assert "发送音频失败" in stream.errors_seen[0]
    assert stream._conn is None and not stream._in_turn
    stream._send(LOUD)                                   # 没有连接：什么都不做
    stream._end_turn()

    factory.mute = False
    stream = make_stream(factory)
    stream._on_chunk(LOUD)
    factory.made[-1].fail_binary = factory.mute = True
    stream._end_turn()
    assert "收尾失败" in stream.errors_seen[0]


def test_pump_events_continue_and_finish():
    factory = Factory()
    stream = make_stream(factory)
    partials = []
    stream.on_partial = lambda stable, rest: partials.append((stable, rest))
    stream._pump(0.0)                                    # 还没有连接
    for _ in range(5):
        stream._on_chunk(LOUD)
    ws = factory.made[0]
    ws.inbox += [text_message("speech.hypothesis", {"Text": "你好"}),
                 text_message("speech.hypothesis", {"Text": "你好啊"}),
                 phrase("你好啊", 0, 1_000_000),
                 text_message("turn.end", {})]
    stream._pump(0.0)
    assert partials[-1] == ("你好", "啊") and stream.finals == ["你好啊"]
    assert stream._in_turn and stream.passes == 2        # 人还在说：接着开下一轮
    ws.fail_binary = True
    ws.inbox.append(text_message("turn.end", {}))
    stream._pump(0.0)
    assert stream.errors_seen == [] and stream._in_turn and stream.resumed == 1     # 换新连接接着认
    ws = factory.made[-1]
    ws.fail_binary = factory.mute = True
    ws.inbox.append(text_message("turn.end", {}))
    stream._pump(0.0)
    assert "续开识别失败" in stream.errors_seen[0]


def test_locale_change_and_late_voice():
    factory = Factory()
    now = {"locale": "zh-CN"}
    stream = make_stream(factory, locale_of=lambda: now["locale"])
    stream._on_chunk(LOUD)
    stream._hyp = "半句"
    stream._end_turn()
    stream._on_chunk(LOUD)                               # 等定稿时又开口
    assert stream._pending_voice
    now["locale"] = "ja-JP"
    stream._finish_turn()
    assert stream.finals == ["半句"] and stream.locale == "ja-JP" and stream._in_turn


def test_finish_turn_closes_when_warm_exists():
    factory = Factory()
    stream = make_stream(factory)
    stream._on_chunk(LOUD)
    stream._prepare_warm()
    stream._finish_turn()
    assert factory.made[0].closed


def test_worker_times_out_waiting_for_turn_end():
    factory = Factory()
    stream = make_stream(factory)
    stream.final_wait_s = 0.1
    stream.start()
    stream.feed(LOUD)
    for _ in range(8):
        stream.feed(QUIET)
    time.sleep(0.5)
    stream.feed(LOUD)
    stream.stop()
    assert stream.passes == 2 and not stream._in_turn and not stream._ending_at


def test_longest_prefix():
    assert edge_asr.longest_prefix("abc", "abd") == "ab"


# ---------------------------------------------------------------- 识别对象
class Answering(FakeWs):
    def send_binary(self, data):
        super().send_binary(data)
        if data.endswith(b"\x00\x00" * 100):             # 收尾静音
            self.inbox += [phrase("结束"), text_message("turn.end", {})]
        elif len(data) > 3000 and not any("中段" in str(x) for x in self.inbox):
            self.inbox += [phrase("中段"), text_message("turn.end", {})]


def test_transcribe_whole_clip():
    made = []
    asr = EdgeASR(language_of=lambda _c: "ja", connect=lambda *_a: made.append(Answering())
                  or made[-1])
    result = asr.transcribe(np.full(3200, 0.5, np.float32))
    assert "中段" in result.text and result.text.endswith("结束")
    assert result.audio_seconds == pytest.approx(0.2) and made[0].closed
    assert asr.try_transcribe(np.zeros(160, np.float32)).text


def test_asr_object_surface():
    factory = Factory()
    with EdgeASR(connect=factory) as asr:
        assert asr.set_hotwords(["x"]) == 0 and asr.hotwords == ()
        assert asr.warmup() >= 0 and factory.made[0].closed
        asr.set_language("ko")
        stream = asr.stream(channel="speaker")
        assert stream.locale == "ko-KR" and not stream._locale_changed()
