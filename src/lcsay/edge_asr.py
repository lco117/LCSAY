"""Edge 在线识别：借用 Edge 浏览器「大声朗读 / 听写」那条微软语音接口。

为什么有这个后端：它几乎不占本机 CPU 和显卡（只把声音发出去、收回文字），适合
低配电脑。代价也写在界面上：
  * **随时可能失效**：这不是微软正式开放的服务，鉴权参数照 Edge 浏览器抄的
    （TrustedClientToken + Sec-MS-GEC），微软一改就连不上；
  * 声音会发到微软的服务器；要能直连 speech.platform.bing.com；
  * 不支持热词；连接本身要 ~1.2 s，所以提前连好一条备用。

实测（60 句中文，按真实语速推流）：首字中位 1.3 s，中间结果约每 0.5 s 一次，
说完后定稿中位 0.49 s，错字率 13.6%。一次性把整段音频灌过去（不按语速）错得多、
定稿还更慢 —— 所以这里**只做流式**：麦克风 / 扬声器的声音边说边推。

协议（与 Edge 一致）：
  * 文本帧：头（X-Timestamp / Path / X-RequestId / Content-Type）+ 空行 + JSON；
  * 二进制帧：2 字节大端头长度 + 头（Path:audio …）+ PCM；
  * 每一轮（turn）：speech.context → WAV 头 → 16 kHz 16 bit 单声道 PCM → 空音频帧收尾；
  * 服务器回 speech.hypothesis（中间结果）/ speech.phrase（定稿）/ turn.end。
WebSocket 客户端用标准库写（握手 + 帧编解码），不为它新加依赖。
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import json
import logging
import os
import queue
import re
import socket
import ssl
import struct
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

import numpy as np

from .asr import AsrResult
from .vad import BLOCK_SAMPLES, SAMPLE_RATE

log = logging.getLogger("edge_asr")

HOST = "speech.platform.bing.com"
TOKEN = "6A5AA1D4EAFF4E9FB37E23D68491D6F4"
EDGE_VERSION = "143.0.3650.75"
ORIGIN = "chrome-extension://jdiccldimpdaibmpdkjnbmckianbfold"
CONNECT_TIMEOUT = 8.0
#: 发一帧最多等多久。收报文时把 socket 超时调到了 1 毫秒，发之前必须调回来
SEND_TIMEOUT = 5.0
#: 备用连接放多久就作废重连。实测空连着 90 s 还能用、180 s 就被服务器踢掉，留足余量
WARM_MAX_S = 60.0
#: 多久没人说话就不再备着连接（第一句话多等 ~1.2 s 连接，换来不说话时不一直重连）
WARM_IDLE_S = 300.0
#: 说话前留的音频：VAD / 能量判定总要几十毫秒才认出「开口」，前面那点别丢
PREROLL_S = 0.5
#: 收尾等定稿最多等多久
FINAL_WAIT_S = 6.0
#: 服务器提前结束一轮时，最多补发多少秒「它没听进去」的尾巴
REPLAY_MAX_S = 6.0
#: 一帧最多带多少字节音频（1 秒）。实测单帧满 64 KB（约 2 秒）服务器当场关连接，
#: 分成小帧连着发、发得比说话快都没事
FRAME_BYTES = SAMPLE_RATE * 2
#: 收尾时服务器只认到前半截，后面还剩这么长的说话声就再开一轮
LEFTOVER_MIN_S = 0.6
#: 连接半路断了时，换新连接最多补发多少秒「还没认出来」的声音，一句话里最多补几次
RESUME_MAX_S = 15.0
RESUME_TRIES = 2
#: 隔多久看一眼备用连接是不是已经被服务器关了
WARM_CHECK_S = 1.0
#: 备用连接刚被关掉时，隔这么久再连下一条，免得服务器一直踢、我们一直连
WARM_RETRY_S = 5.0
#: 连不上时隔多久再试：失败一次加一倍，最多隔这么久；对方不让连（密钥不对）直接按最久的等
RETRY_FIRST_S, RETRY_MAX_S = 1.0, 15.0
#: 已经说完了还没连上，最多再等这么久
OPEN_GRACE_S = 4.0
#: 一直连不上又一直在说话时，隔多久再提醒一次
NOTICE_EVERY_S = 30.0
TICKS_PER_S = 10_000_000          # Offset / Duration 的单位是 100 ns

#: 界面语言代码 → Edge 的 locale。没列的语言（用户自定义）就当不支持。
LOCALES = {
    "zh": "zh-CN", "zh-Hant": "zh-TW", "yue": "zh-HK", "en": "en-US", "ja": "ja-JP",
    "ko": "ko-KR", "es": "es-ES", "fr": "fr-FR", "de": "de-DE", "ru": "ru-RU",
    "pt": "pt-BR", "it": "it-IT", "th": "th-TH", "vi": "vi-VN", "id": "id-ID",
    "ar": "ar-SA", "tr": "tr-TR", "pl": "pl-PL", "nl": "nl-NL", "uk": "uk-UA",
    "hi": "hi-IN",
}


def supported_language(code: str) -> bool:
    return (code or "") in LOCALES


def locale_for(code: str) -> str:
    return LOCALES.get(code or "", "zh-CN")


# ---------------------------------------------------------------- 鉴权与报文
def sec_ms_gec(now: float | None = None) -> str:
    """Edge 的 Sec-MS-GEC：按 5 分钟取整的 Windows 时间戳 + token 的 SHA-256。"""
    ticks = (time.time() if now is None else now) + 11644473600
    ticks -= ticks % 300
    return hashlib.sha256(f"{ticks * 1e7:.0f}{TOKEN}".encode("ascii")).hexdigest().upper()


def endpoint(locale: str, now: float | None = None) -> str:
    return (f"wss://{HOST}/speech/recognition/edge/interactive/v1"
            f"?TrustedClientToken={TOKEN}&Sec-MS-GEC={sec_ms_gec(now)}"
            f"&Sec-MS-GEC-Version=1-{EDGE_VERSION}&language={locale}&profanity=raw")


def _headers() -> dict[str, str]:
    major = EDGE_VERSION.split(".")[0]
    return {
        "Pragma": "no-cache", "Cache-Control": "no-cache", "Origin": ORIGIN,
        "User-Agent": (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36 "
                       f"Edg/{major}.0.0.0"),
        "Accept-Language": "en-US,en;q=0.9",
    }


def _stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def text_message(path: str, body: dict, request_id: str | None = None) -> str:
    head = [f"X-Timestamp:{_stamp()}", f"Path:{path}"]
    if request_id:
        head.append(f"X-RequestId:{request_id}")
    head.append("Content-Type:application/json")
    return "\r\n".join(head) + "\r\n\r\n" + json.dumps(body)


def audio_message(request_id: str, payload: bytes, content_type: str | None = None) -> bytes:
    head = [f"X-Timestamp:{_stamp()}", "Path:audio", f"X-RequestId:{request_id}"]
    if content_type:
        head.append(f"Content-Type:{content_type}")
    head.append("X-StreamId:1")
    raw = "\r\n".join(head).encode("ascii")
    return struct.pack(">H", len(raw)) + raw + payload


def wav_header(rate: int = SAMPLE_RATE) -> bytes:
    """流式 WAV 头：长度字段填 0（服务器按流处理）。"""
    return (b"RIFF" + struct.pack("<I", 0) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", 0))


def parse_message(raw: str | bytes) -> tuple[str, dict]:
    """服务器报文 → (Path, JSON 正文)。二进制报文同样是「头长度 + 头 + 正文」。"""
    if isinstance(raw, bytes):
        if len(raw) < 2:
            return "", {}
        n = struct.unpack(">H", raw[:2])[0]
        head = raw[2:2 + n].decode("utf-8", "replace")
        body = raw[2 + n:].decode("utf-8", "replace")
    else:
        head, _, body = raw.partition("\r\n\r\n")
    path = ""
    for line in head.split("\r\n"):
        if line.lower().startswith("path:"):
            path = line.split(":", 1)[1].strip().lower()
            break
    try:
        data = json.loads(body) if body.strip() else {}
    except ValueError:
        data = {}
    return path, data if isinstance(data, dict) else {}


def pcm16(pcm: np.ndarray) -> bytes:
    data = np.clip(np.asarray(pcm, dtype=np.float32).reshape(-1), -1.0, 1.0)
    return (data * 32767.0).astype("<i2").tobytes()


# ---------------------------------------------------------------- WebSocket（标准库）
class WsClosed(ConnectionError):
    pass


class Refused(ConnectionError):
    """对方明确拒绝（密钥不对、没有额度、参数不认）：重试也没用。"""


def system_proxy(host: str) -> str:
    """系统（或环境变量）里给这个地址配的 HTTP 代理；没有是空串。"""
    if proxy_bypass(host):
        return ""
    return getproxies().get("https", "")


def open_socket(host: str, port: int, timeout: float, proxy: str = "") -> socket.socket:
    """连到 host:port。有代理就让它开一条 CONNECT 隧道（只认 HTTP 代理）。"""
    if not proxy:
        return socket.create_connection((host, port), timeout=timeout)
    via = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    if not via.hostname:
        raise ConnectionError(f"代理地址看不懂：{proxy}")
    sock = socket.create_connection((via.hostname, via.port or 80), timeout=timeout)
    try:
        lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
        if via.username:
            token = f"{unquote(via.username)}:{unquote(via.password or '')}".encode()
            lines.append(f"Proxy-Authorization: Basic {base64.b64encode(token).decode('ascii')}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:       # 隧道通了之后是我们先说话，不会读过头
            chunk = sock.recv(4096)
            if not chunk or len(head) > 65536:
                raise ConnectionError("代理没有应答")
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if status.split(" ")[1:2] != ["200"]:
            raise ConnectionError(f"代理拒绝连接：{status}")
    except BaseException:
        sock.close()
        raise
    return sock


class WebSocket:
    """够这个接口用的最小 WebSocket 客户端（RFC 6455）：TLS、掩码、分片、ping。

    单线程用：发和收都在同一个线程里（EdgeStream 的工作线程）。
    """

    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, url: str, headers: dict[str, str] | None = None,
                 timeout: float = CONNECT_TIMEOUT, proxy: str = "") -> None:
        parts = urlsplit(url)
        if parts.scheme != "wss" or not parts.hostname:
            raise ValueError(f"只支持 wss://：{url}")
        host, port = parts.hostname, parts.port or 443
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        raw = open_socket(host, port, timeout, proxy or system_proxy(host))
        try:
            context = ssl.create_default_context()
            self._sock = context.wrap_socket(raw, server_hostname=host)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            lines = [f"GET {target} HTTP/1.1", f"Host: {host}", "Upgrade: websocket",
                     "Connection: Upgrade", f"Sec-WebSocket-Key: {key}",
                     "Sec-WebSocket-Version: 13"]
            lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
            self._sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            self._buf = b""
            head = self._read_http_head()
        except BaseException:
            raw.close()
            raise
        status = head.split("\r\n", 1)[0]
        if " 101 " not in status + " ":
            self.close()
            if re.search(r" 40[013] ", status + " "):
                raise Refused(f"握手被拒：{status}")
            raise ConnectionError(f"握手被拒：{status}")
        expect = base64.b64encode(
            hashlib.sha1((key + self.GUID).encode("ascii")).digest()).decode("ascii")
        accept = ""
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "sec-websocket-accept":
                accept = value.strip()
        if accept != expect:
            self.close()
            raise ConnectionError("握手校验失败")
        self.closed = False
        self._fragments: list[bytes] = []
        self._frag_op = 0

    def _read_http_head(self) -> str:
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise WsClosed("握手时连接被关")
            self._buf += chunk
            if len(self._buf) > 65536:
                raise ConnectionError("握手响应过长")
        head, _, rest = self._buf.partition(b"\r\n\r\n")
        self._buf = rest
        return head.decode("latin-1")

    # ---- 发 ----
    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WsClosed("连接已关闭")
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        mask = os.urandom(4)
        body = (np.frombuffer(payload, dtype=np.uint8)
                ^ np.resize(np.frombuffer(mask, dtype=np.uint8), n)).tobytes() if n else b""
        try:
            self._sock.settimeout(SEND_TIMEOUT)
            self._sock.sendall(head + mask + body)
        except OSError as exc:
            self.closed = True
            raise WsClosed(str(exc)) from exc

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self._send_frame(0x2, data)

    # ---- 收 ----
    def _fill(self, need: int, deadline: float) -> None:
        tried = False
        while len(self._buf) < need:
            left = deadline - time.monotonic()
            if left <= 0 and tried:
                raise TimeoutError
            tried = True
            # timeout=0 也要真的去读一次（只是不等）：否则轮询永远读不到新报文
            self._sock.settimeout(max(left, 0.001))
            try:
                chunk = self._sock.recv(65536)
            except (TimeoutError, ssl.SSLWantReadError) as exc:
                raise TimeoutError from exc
            except OSError as exc:
                self.closed = True
                raise WsClosed(str(exc)) from exc
            if not chunk:
                self.closed = True
                raise WsClosed("服务器关闭了连接")
            self._buf += chunk

    def _frame(self, deadline: float) -> tuple[bool, int, bytes]:
        """读一个完整帧；读不满就 TimeoutError，**缓冲区原样留着**下次接着读。"""
        self._fill(2, deadline)
        b1, b2 = self._buf[0], self._buf[1]
        n, at = b2 & 0x7F, 2
        if n == 126:
            self._fill(4, deadline)
            n, at = struct.unpack("!H", self._buf[2:4])[0], 4
        elif n == 127:
            self._fill(10, deadline)
            n, at = struct.unpack("!Q", self._buf[2:10])[0], 10
        masked = bool(b2 & 0x80)
        total = at + (4 if masked else 0) + n
        self._fill(total, deadline)
        payload = self._buf[at + (4 if masked else 0):total]
        if masked:
            mask = self._buf[at:at + 4]
            payload = (np.frombuffer(payload, dtype=np.uint8)
                       ^ np.resize(np.frombuffer(mask, dtype=np.uint8), n)).tobytes()
        self._buf = self._buf[total:]
        return bool(b1 & 0x80), b1 & 0x0F, payload

    def recv(self, timeout: float) -> str | bytes:
        """收一条完整消息（文本返回 str，二进制返回 bytes）；超时抛 TimeoutError。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            fin, opcode, payload = self._frame(deadline)
            if opcode == 0x8:
                self.closed = True
                raise WsClosed("服务器关闭了连接")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                self._frag_op, self._fragments = opcode, [payload]
            elif opcode == 0x0:
                self._fragments.append(payload)
            if not fin:
                continue
            data, self._fragments = b"".join(self._fragments), []
            return data.decode("utf-8", "replace") if self._frag_op == 0x1 else data

    def alive(self) -> bool:
        """对面有没有把连接关掉。只看一眼，不等；收到的报文留在缓冲区里。"""
        if self.closed:
            return False
        try:
            self._fill(len(self._buf) + 1, time.monotonic())
        except TimeoutError:
            pass
        except WsClosed:
            return False
        return not self._buf or self._buf[0] & 0x0F != 0x8

    def close(self) -> None:
        if not getattr(self, "closed", False):
            with contextlib.suppress(Exception):
                self._send_frame(0x8, struct.pack("!H", 1000))
        self.closed = True
        with contextlib.suppress(Exception):
            self._sock.close()


# ---------------------------------------------------------------- 一条识别连接
class EdgeConnection:
    """一条连到微软的连接；一轮（turn）= 一段连续说话。

    别家在线识别（cloud_asr）继承它：收到的报文都翻成这里的三种
    speech.hypothesis / speech.phrase / turn.end，流式骨架就不用认识各家协议。
    """

    #: 收尾之后，这条连接还能不能接着开下一轮
    reusable = True
    #: 收尾时服务器会把发过去的声音全部认完（Edge 不会，见 EdgeStream._leftover）
    complete = False

    def __init__(self, locale: str, connect=WebSocket) -> None:
        t0 = time.monotonic()
        self.ws = connect(endpoint(locale), _headers())
        self.connect_ms = (time.monotonic() - t0) * 1000.0
        self.opened_at = time.monotonic()
        self.ws.send_text(text_message("speech.config", {"context": {
            "audio": {"source": {"bitspersample": "16", "channelcount": "1", "model": "",
                                 "samplerate": str(SAMPLE_RATE), "type": "Stream"}},
            "os": {"name": "Client", "platform": "Windows", "version": "10"},
            "system": {"build": "Windows-x64", "name": "SpeechSDK", "version": "1.15.0"},
        }}))
        self.request_id = ""

    def begin_turn(self) -> None:
        self.request_id = uuid.uuid4().hex
        self.ws.send_text(text_message("speech.context", {"audio": {"streams": {"1": None}}},
                                       self.request_id))
        self.ws.send_binary(audio_message(self.request_id, wav_header(), "audio/x-wav"))

    def send(self, pcm_bytes: bytes) -> None:
        for at in range(0, len(pcm_bytes), FRAME_BYTES):
            self.ws.send_binary(audio_message(self.request_id, pcm_bytes[at:at + FRAME_BYTES]))

    def end_turn(self) -> None:
        # 一小段静音再收尾：服务器靠尾部静音判句末，直接截断会丢最后一个字
        self.ws.send_binary(audio_message(self.request_id, b"\x00\x00" * (SAMPLE_RATE // 4)))
        self.ws.send_binary(audio_message(self.request_id, b""))

    def events(self, timeout: float) -> list[tuple[str, dict]]:
        """收完此刻已到的所有报文（最多等 timeout 等第一条）。"""
        out: list[tuple[str, dict]] = []
        wait = timeout
        while True:
            try:
                raw = self.ws.recv(wait)
            except TimeoutError:
                return out
            out.append(parse_message(raw))
            wait = 0.0

    def alive(self) -> bool:
        probe = getattr(self.ws, "alive", None)
        return True if probe is None else bool(probe())

    def close(self) -> None:
        self.ws.close()


def phrase_text(data: dict) -> str:
    if data.get("RecognitionStatus") != "Success":
        return ""
    return str(data.get("DisplayText") or "").strip()


# ---------------------------------------------------------------- 流式适配
@dataclass
class _Cfg:
    """引擎日志读 cfg.step_ms / max_window_s / min_silence_ms：给个同名壳。"""
    step_ms: int = 0
    max_window_s: float = 0.0
    min_silence_ms: float = 500.0
    silence_rms: float = 0.006
    vad_start: float = 0.5
    vad_end: float = 0.35


class EdgeStream:
    """和 `RollingStreamASR` 同一套接口（start / feed / stop / on_partial / on_final）。

    句界：开口（能量或 VAD）才开一轮、把开口前 0.5 s 一起补上；连续静音到
    min_silence_ms 就收尾这一轮。服务器自己判出的句子（speech.phrase）来一句
    定稿一句。不说话的时候一个字节都不发。

    连不上时先把最近十几秒的声音攒着，隔一会儿再连（越隔越久），连上了一起补发。
    """

    service = "微软语音服务"
    #: 收尾后最多等多久定稿
    final_wait_s = FINAL_WAIT_S

    def __init__(self, locale: str, config=None, vad=None, connect=WebSocket,
                 locale_of=None, opener: Callable[[str], EdgeConnection] | None = None,
                 setup_of: Callable[[], object] | None = None) -> None:
        self.locale = locale
        #: 按语言建一条连接；不给就是连微软
        self._opener = opener or (lambda code: EdgeConnection(code, connect=self._connect))
        #: 现在该用哪个语言：识别开着的时候改了源语言，不用重开通道
        self._locale_of = locale_of
        #: 密钥、地址这些现在填的是什么：连不上之后改过就马上再试，不用等
        self._setup_of = setup_of or (lambda: None)
        self.cfg = _Cfg(min_silence_ms=float(getattr(config, "min_silence_ms", 500.0) or 500.0),
                        silence_rms=float(getattr(config, "silence_rms", 0.006) or 0.006))
        self._vad = vad
        self._connect = connect
        self.on_partial = None
        self.on_final = None
        self.on_empty: Callable[[], None] | None = None     # 这一轮没认出字
        self._told = True                       # 这一轮有没有给过结果
        self.on_error = None
        self.final_audio = np.zeros(0, dtype=np.float32)
        self.last_infer_ms = 0.0
        self.passes = self.skipped = self.idle_skips = self.forced_final = 0
        self.valley_cuts = 0
        self.infer_total = 0.0
        self.errors = 0
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._hyp = ""
        self._prev = ""
        self._conn: EdgeConnection | None = None
        self._warm: EdgeConnection | None = None
        self._preroll: deque[np.ndarray] = deque()
        self._preroll_n = 0
        self._turn_audio: list[np.ndarray] = []
        self._in_turn = False
        self._ending_at = 0.0
        self._silence_ms = 0.0
        self._voiced = False
        self._vbuf = np.zeros(0, dtype=np.float32)
        self._message = ""        # 最近一次出错的说明
        self._shown_at = -NOTICE_EVERY_S
        self._fails = 0           # 接连失败了几次
        self._retry_at = 0.0      # 这之前不再去连
        self._refused = False     # 上一次是对方不让连，再连也没用
        self._failed_setup: object = None
        self._opening = False     # 工作线程正卡在连接里
        self._asked_at = 0.0      # 什么时候叫它停的；0 = 还没有
        self._pending_voice = False         # 攒着还没发出去的话
        self._last_voice_at = time.monotonic()
        #: 这一轮（request id）已经发出去的音频，和服务器认到哪儿了（秒）
        self._turn_sent: list[np.ndarray] = []
        self._heard_s = 0.0
        self._resumes = 0         # 这一句已经补发过几次
        self.resumed = 0          # 一共补发成功几次
        self._warm_checked_at = 0.0
        self._warm_after = 0.0    # 这之前不再连备用

    @property
    def hypothesis(self) -> str:
        return self._hyp

    @property
    def speaking(self) -> bool:
        """有一句正说着，或者说完了还在等对方出字。"""
        return self._in_turn or bool(self._ending_at)

    @property
    def tried(self) -> bool:
        """声音已经交给对方认过，或者根本连不上。"""
        return bool(self.passes or self.errors)

    # ---- 生命周期 ----
    def start(self) -> None:
        self._stop.clear()
        self._asked_at = 0.0
        self._thread = threading.Thread(target=self._worker, name="edge-asr", daemon=True)
        self._thread.start()

    def feed(self, pcm: np.ndarray) -> None:
        self._q.put(np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1))

    def stop(self) -> None:
        """说完了：等最后一句定稿。一直连不上、对方一直不回就放弃，不让人干等。"""
        self._asked_at = asked = time.monotonic()
        self._q.put(None)
        thread, self._thread = self._thread, None
        while thread is not None and thread.is_alive() and not self._stop.is_set():
            thread.join(0.05)
            waited = time.monotonic() - asked
            if waited > (OPEN_GRACE_S if self._opening else self.final_wait_s + 1.0):
                self._error(f"连不上{self.service}：等了 {waited:.0f} 秒没有回应")
                break
        self.abort()
        if thread is None:
            self._close_links()

    def abort(self) -> None:
        """马上放手，不等最后一句。连接由工作线程自己收：它可能正卡在连接里。"""
        self._stop.set()
        self._q.put(None)

    def _close_links(self) -> None:
        for conn in (self._conn, self._warm):
            if conn is not None:
                conn.close()
        self._conn = self._warm = None

    # ---- 工作线程 ----
    def _worker(self) -> None:
        try:
            self._listen()
            self._wind_down()
        finally:
            self._close_links()

    def _listen(self) -> None:
        self._prepare_warm()
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.05)
            except queue.Empty:
                item = ...
            if item is None:
                break
            if item is not ...:
                self._on_chunk(item)
            self._pump(0.0)
            if self._in_turn and self._locale_changed():
                self._end_turn()                        # 正说着就换了语言：旧的这轮先收掉
            if (not self._in_turn and self._ending_at
                    and time.monotonic() - self._ending_at > self.final_wait_s):
                self._no_answer()                       # 服务器一直不回 turn.end：别卡住
            if not self._in_turn and not self._ending_at:
                if not self._pending_voice:
                    self._refresh_warm()
                elif time.monotonic() - self._last_voice_at < RESUME_MAX_S:
                    self._begin_turn()                  # 攒着的话：到点了就再连一次
                else:
                    self._forget_held()

    def _wind_down(self) -> None:
        """停下：把正在说的这一轮收尾，等最后一句定稿。"""
        if self._stop.is_set():
            return
        if self._pending_voice and not self._ending_at and not self._refused:
            self._retry_at = 0.0
            self._begin_turn()                          # 还攒着没发出去的：最后再连一次
        deadline = self._asked_at + self.final_wait_s
        while not self._stop.is_set():
            if self._in_turn:
                self._end_turn()                        # 等上一句时又说了一句的，也在这里收
            if not self._ending_at:
                return
            if time.monotonic() >= deadline:
                self._pending_voice = False
                self._no_answer()
                return
            self._pump(0.2)

    def _is_voiced(self, chunk: np.ndarray) -> bool:
        if self._vad is not None:
            try:
                data = np.concatenate([self._vbuf, chunk]) if self._vbuf.size else chunk
                blocks = data.size // BLOCK_SAMPLES
                voiced = False
                gate = self.cfg.vad_end if self._voiced else self.cfg.vad_start
                for j in range(blocks):
                    prob = self._vad.probability(data[j * BLOCK_SAMPLES:(j + 1) * BLOCK_SAMPLES])
                    voiced = voiced or prob >= gate
                self._vbuf = data[blocks * BLOCK_SAMPLES:]
                return voiced
            except Exception:  # noqa: BLE001
                self._vad = None
        rms = float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2))) if chunk.size else 0.0
        return rms >= self.cfg.silence_rms

    def _on_chunk(self, chunk: np.ndarray) -> None:
        if chunk.size == 0:
            return
        voiced = self._is_voiced(chunk)
        dur_ms = chunk.size * 1000.0 / SAMPLE_RATE
        self._silence_ms = 0.0 if voiced else self._silence_ms + dur_ms
        if voiced:
            self._last_voice_at = time.monotonic()
        self._voiced = voiced or (self._voiced and self._silence_ms < self.cfg.min_silence_ms)
        if not self._in_turn:
            self._preroll.append(chunk)
            self._preroll_n += chunk.size
            if self._ending_at:
                # 上一轮还在等定稿就又开口了：先攒着（不裁），等那一轮收完立刻接上
                self._pending_voice = self._pending_voice or voiced
                return
            limit = (RESUME_MAX_S if self._pending_voice else PREROLL_S) * SAMPLE_RATE
            while self._preroll and self._preroll_n - self._preroll[0].size >= limit:
                self._preroll_n -= self._preroll.popleft().size
            if voiced:
                self._begin_turn()
            return
        self._send(chunk)
        if self._silence_ms >= self.cfg.min_silence_ms:
            self._end_turn()

    def _may_open(self) -> bool:
        if self._fails and self._setup_of() != self._failed_setup:
            self._recovered()                           # 改过密钥 / 地址：不用等
        return time.monotonic() >= self._retry_at

    def _failed(self, refused: bool = False) -> None:
        """这次没连成：隔一会儿再试，越隔越久，免得每 0.1 秒连一次。"""
        self._fails += 1
        self._refused = refused
        self._failed_setup = self._setup_of()
        wait = RETRY_MAX_S if refused else RETRY_FIRST_S * 2 ** min(self._fails - 1, 8)
        self._retry_at = time.monotonic() + min(RETRY_MAX_S, wait)

    def _recovered(self) -> None:
        self._fails, self._retry_at, self._refused = 0, 0.0, False

    def _open(self) -> EdgeConnection | None:
        if self._stop.is_set() or not self._may_open():
            return None
        self._opening = True
        try:
            conn = self._opener(self.locale)
        except Exception as exc:  # noqa: BLE001
            self._failed(isinstance(exc, Refused))
            # 没人说话时也会在后台重连：只有头一次弹，之后等有人说话再提醒（`_hold`）
            self._error(f"连不上{self.service}：{exc}", show=self._fails == 1)
            return None
        finally:
            self._opening = False
        if self._stop.is_set():                         # 连的工夫里已经不要了
            conn.close()
            return None
        return conn

    def _locale_changed(self) -> bool:
        return self._locale_of is not None and self._locale_of() != self.locale

    def _sync_locale(self) -> None:
        """语言换了：按旧语言建的连接都不能再用。"""
        if not self._locale_changed():
            return
        self.locale = self._locale_of()
        for conn in (self._conn, self._warm):
            if conn is not None:
                conn.close()
        self._conn = self._warm = None

    def _prepare_warm(self) -> None:
        if self._warm is None:
            self._warm = self._open()

    def _refresh_warm(self) -> None:
        self._sync_locale()
        warm = self._warm
        now = time.monotonic()
        if warm is not None and now - warm.opened_at > WARM_MAX_S:
            warm.close()
            self._warm = None
        elif warm is not None and now - self._warm_checked_at > WARM_CHECK_S:
            self._warm_checked_at = now
            if not warm.alive():                # 趁没人说话换一条，别等开口才发现
                warm.close()
                self._warm, self._warm_after = None, now + WARM_RETRY_S
        if (self._warm is None and now >= self._warm_after
                and now - self._last_voice_at < WARM_IDLE_S):
            self._prepare_warm()

    def _begin_turn(self) -> None:
        self._sync_locale()
        self._told = self._pending_voice = False
        reused = False
        if self._conn is None:
            self._conn, self._warm = self._warm, None
            reused = self._conn is not None
            if self._conn is not None and (
                    time.monotonic() - self._conn.opened_at > WARM_MAX_S
                    or not self._conn.alive()):
                self._conn.close()
                self._conn, reused = None, False
            if self._conn is None:
                self._conn = self._open()
        if self._conn is None:
            self._hold()
            return
        try:
            self._conn.begin_turn()
        except Exception as exc:  # noqa: BLE001
            if not reused:
                self._pending_voice = True
                self._drop(f"开始识别失败：{exc}")
                return
            # 备用连接已经被服务器关了：换一条新的重来，开口前那段音频还在
            self._conn.close()
            self._conn = self._open()
            if self._conn is None:
                self._hold()
                return
            try:
                self._conn.begin_turn()
            except Exception as exc2:  # noqa: BLE001
                self._pending_voice = True
                self._drop(f"开始识别失败：{exc2}")
                return
        self._in_turn = True
        self._ending_at = 0.0
        self._hyp = self._prev = ""
        self._turn_sent, self._heard_s, self._resumes = [], 0.0, 0
        self.passes += 1
        audio = np.concatenate(list(self._preroll)) if self._preroll else np.zeros(0, np.float32)
        self._preroll.clear()
        self._preroll_n = 0
        self._turn_audio = []
        # 攒了一阵才发的：说完之后那段静音不发
        extra = int((self._silence_ms - self.cfg.min_silence_ms) * SAMPLE_RATE / 1000.0)
        if 0 < extra < audio.size:
            audio = audio[:-extra]
        if audio.size:
            self._send(audio)
        if self._in_turn and self._silence_ms >= self.cfg.min_silence_ms:
            self._end_turn()

    def _hold(self) -> None:
        """现在连不上：声音先留着，连上了补发；一直说着就隔一会儿提醒一次。"""
        self._pending_voice = True
        self._show_error()

    def _forget_held(self) -> None:
        """一直没连上，攒着的话也过时了：不要了。"""
        self._pending_voice = False
        self._preroll.clear()
        self._preroll_n = 0
        self._nothing()

    def _send(self, chunk: np.ndarray) -> None:
        if self._conn is None:
            return
        self._turn_audio.append(chunk)
        self._turn_sent.append(chunk)
        try:
            self._conn.send(pcm16(chunk))
        except Exception as exc:  # noqa: BLE001
            self._drop(f"发送音频失败：{exc}")

    def _end_turn(self) -> None:
        self._in_turn = False
        if self._conn is None:
            return
        self._ending_at = time.monotonic()
        try:
            self._conn.end_turn()
        except Exception as exc:  # noqa: BLE001
            self._drop(f"收尾失败：{exc}")

    def _pump(self, timeout: float) -> None:
        conn = self._conn
        if conn is None:
            return
        try:
            events = conn.events(timeout)
        except Refused as exc:
            self._drop(f"{self.service}：{exc}", retry=False)
            return
        except Exception as exc:  # noqa: BLE001
            self._drop(f"连接中断：{exc}")
            return
        if events:
            self._recovered()
        for path, data in events:
            if path == "speech.hypothesis":
                text = str(data.get("Text") or "").strip()
                if text:
                    self._partial(text)
            elif path == "speech.phrase":
                offset, length = data.get("Offset"), data.get("Duration")
                if isinstance(offset, int) and isinstance(length, int):
                    self._heard_s = max(self._heard_s, (offset + length) / TICKS_PER_S)
                self._final(phrase_text(data))
            elif path == "turn.end":
                if self._in_turn or self._leftover():
                    self._continue_turn(conn)
                else:
                    self._finish_turn()

    def _leftover(self) -> bool:
        """已经说完在等定稿，服务器却只认了前一句就收了这一轮：后面还有话没认。"""
        if (not self._ending_at or not self._heard_s or self._resumes >= RESUME_TRIES
                or (self._conn is not None and self._conn.complete)):
            return False
        left = self._unheard(RESUME_MAX_S).size / SAMPLE_RATE - self._silence_ms / 1000.0
        if left < LEFTOVER_MIN_S:
            return False
        self._resumes += 1
        return True

    def _continue_turn(self, conn: EdgeConnection) -> None:
        """服务器自己把这一轮结束了，人还在说：同一条连接接着开下一轮。

        它判句末之后、我们收到 turn.end 之前发过去的那截音频，旧一轮直接丢掉了
        （实测会整句后半截不见）—— 按它报的 Offset + Duration 找到「听到哪儿」，
        把后面的补发进新的一轮。
        """
        ending = bool(self._ending_at)
        tail = self._unheard(RESUME_MAX_S if ending else REPLAY_MAX_S)
        try:
            conn.begin_turn()
            self.passes += 1
            self._turn_sent, self._heard_s = [tail], 0.0
            conn.send(pcm16(tail))
            if ending:
                conn.end_turn()
                self._ending_at = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            self._drop(f"续开识别失败：{exc}")

    def _unheard(self, limit_s: float) -> np.ndarray:
        """这一轮发出去了、服务器还没认完的那截音频（最多末尾 `limit_s` 秒）。"""
        sent = np.concatenate(self._turn_sent) if self._turn_sent else np.zeros(0, np.float32)
        return sent[int(self._heard_s * SAMPLE_RATE):][-int(limit_s * SAMPLE_RATE):]

    def _partial(self, text: str) -> None:
        stable = longest_prefix(self._prev, text) if self._prev else ""
        self._prev = self._hyp = text
        if self.on_partial is not None and not self._stop.is_set():
            self.on_partial(stable, text[len(stable):])

    def _final(self, text: str) -> None:
        self._hyp = self._prev = ""
        if self._in_turn:
            self._resumes = 0                           # 认出了新的一句，后面再断可以重新补
        if self._ending_at:
            self.last_infer_ms = (time.monotonic() - self._ending_at) * 1000.0
            self.infer_total += self.last_infer_ms / 1000.0
        audio = self._turn_audio
        self._turn_audio = []
        self.final_audio = np.concatenate(audio) if audio else np.zeros(0, dtype=np.float32)
        if not text:
            self._nothing()
            return
        self._told = True
        if self.on_final is not None and not self._stop.is_set():
            self.on_final(text)

    def _nothing(self) -> None:
        self._told = True
        if self.on_empty is not None and not self._stop.is_set():
            self.on_empty()

    def _no_answer(self) -> None:
        """等定稿等到头了。这条连接多半已经不通，不留给下一轮。"""
        lost = not self._hyp and not self._told
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()
        if lost:
            self._error(f"{self.service}没有回应，这一句没识别出来")
        self._finish_turn()

    def _finish_turn(self) -> None:
        """这一轮彻底结束：连接留给下一轮复用（还没超龄的话）。"""
        self._ending_at = 0.0
        if self._hyp:
            self._final(self._hyp)                      # 服务器没给定稿：用最后的中间结果
        elif not self._told:
            self._nothing()
        conn = self._conn
        self._conn = None
        if conn is not None:
            if (conn.reusable and time.monotonic() - conn.opened_at < WARM_MAX_S
                    and self._warm is None):
                self._warm = conn
            else:
                conn.close()
        self._next_voice()

    def _next_voice(self) -> None:
        if self._pending_voice:
            self._pending_voice = False
            self._begin_turn()                          # 收尾期间又开口了：接着这一句

    def _drop(self, message: str, retry: bool = True) -> None:
        """连接断了：还没认完的声音换一条新连接补发，补不了才拿中间结果收尾。"""
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()
        waiting = self._preroll_n
        if retry and self._resume(message):
            return
        held = self._preroll_n > waiting                # 没认完的攒回去了，不算丢
        if self._may_open():                            # 换连接时已经记过一次的不重复记
            self._failed()
        self._in_turn = False
        self._ending_at = 0.0
        if self._hyp:
            self._final(self._hyp)
        elif not self._told and not held:
            self._nothing()
        self._error(message)
        self._next_voice()

    def _resume(self, why: str) -> bool:
        ending = bool(self._ending_at)
        tail = self._unheard(RESUME_MAX_S)
        if not (self._in_turn or ending) or not tail.size or self._resumes >= RESUME_TRIES:
            return False
        if self._asked_at and time.monotonic() - self._asked_at > OPEN_GRACE_S:
            return False                                # 人已经在等了，别再从头来一遍
        self._resumes += 1
        conn, self._warm = self._warm, None
        if conn is not None and not conn.alive():
            conn.close()
            conn = None
        conn = conn or self._open()
        if conn is None:
            if not self._hyp:                           # 网断了：没认出来的先攒回去，连上再补
                self._preroll.appendleft(tail)
                self._preroll_n += tail.size
                self._pending_voice = True
            return False
        try:
            conn.begin_turn()
            conn.send(pcm16(tail))
            if ending:
                conn.end_turn()
        except Exception as exc:  # noqa: BLE001
            conn.close()
            log.info("换新连接补发也没成功：%s", exc)
            return False
        self._conn = conn
        self._turn_sent, self._heard_s = [tail], 0.0
        if ending:
            self._ending_at = time.monotonic()
        self.resumed += 1
        log.info("%s；已换新连接，补发 %.1f 秒", why, tail.size / SAMPLE_RATE)
        return True

    def _error(self, message: str, show: bool = True) -> None:
        self.errors += 1
        self._message = message
        log.warning("%s", message)
        if show:
            self._show_error()

    def _show_error(self) -> None:
        """连不上时别每句话弹一次；一直没好又一直在说，就隔一会儿再提醒。"""
        now = time.monotonic()
        if (self.on_error is None or not self._message or self._stop.is_set()
                or now - self._shown_at < NOTICE_EVERY_S):
            return
        self._shown_at = now
        try:
            self.on_error(self._message)
        except Exception:  # noqa: BLE001
            pass


def longest_prefix(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


# ---------------------------------------------------------------- 引擎用的识别对象
class EdgeASR:
    """`asr_backend=edge`：和 `Qwen3ASR` 同名的接口，外加 `stream()` 给实时字幕用。"""

    backend = "edge"
    supports_vocabulary = False
    streaming = True              # 引擎看到这个就走流式，不走滚动窗口重解码
    gguf_path = HOST              # 引擎日志按这个字段打「模型位置」

    def __init__(self, language_of=None, connect: Callable[..., Any] = WebSocket) -> None:
        #: channel（"mic" / "speaker"）→ 界面语言代码
        self._language_of = language_of or (lambda _channel: "zh")
        self._connect = connect
        self.load_seconds = 0.0

    # ---- 热词：不支持 ----
    def set_hotwords(self, terms) -> int:
        return 0

    @property
    def hotwords(self) -> tuple[str, ...]:
        return ()

    def set_language(self, code: str) -> None:
        self._language_of = lambda _channel, code=code: code

    def locale(self, channel: str = "mic") -> str:
        return locale_for(self._language_of(channel))

    def _connection(self, locale: str) -> EdgeConnection:
        return EdgeConnection(locale, connect=self._connect)

    def warmup(self) -> float:
        """连一次再断开：连不上就在「加载」时报出来，而不是说话时才发现。"""
        t0 = time.monotonic()
        self._connection(self.locale()).close()
        self.load_seconds = time.monotonic() - t0
        return self.load_seconds

    def stream(self, config=None, vad=None, channel: str = "mic") -> EdgeStream:
        return EdgeStream(self.locale(channel), config, vad=vad, connect=self._connect,
                          locale_of=lambda: self.locale(channel))

    def transcribe(self, pcm: np.ndarray, channel: str = "mic") -> AsrResult:
        """整段识别（兜底用）：按 2 倍语速推流，等定稿。"""
        pcm = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
        t0 = time.monotonic()
        texts: list[str] = []
        conn = self._connection(self.locale(channel))
        try:
            conn.begin_turn()
            step = SAMPLE_RATE // 10
            started = time.monotonic()
            for i in range(0, pcm.size, step):
                conn.send(pcm16(pcm[i:i + step]))
                due = started + (i + step) / SAMPLE_RATE / 2.0
                wait = due - time.monotonic()
                for path, data in conn.events(max(0.0, wait)):
                    if path == "speech.phrase" and phrase_text(data):
                        texts.append(phrase_text(data))
                    elif path == "turn.end":
                        conn.begin_turn()
            conn.end_turn()
            deadline = time.monotonic() + FINAL_WAIT_S
            done = False
            while not done and time.monotonic() < deadline:
                for path, data in conn.events(0.2):
                    if path == "speech.phrase" and phrase_text(data):
                        texts.append(phrase_text(data))
                    elif path == "turn.end":
                        done = True
        finally:
            conn.close()
        return AsrResult(text="".join(texts), language=None,
                         audio_seconds=pcm.size / SAMPLE_RATE,
                         infer_seconds=time.monotonic() - t0)

    def try_transcribe(self, pcm: np.ndarray) -> AsrResult | None:
        return self.transcribe(pcm)

    def close(self) -> None:
        pass

    def __enter__(self) -> EdgeASR:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
