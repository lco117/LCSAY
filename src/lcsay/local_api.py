"""本机实时接口：把识别和译文交给别的软件用（OBS 字幕、脚本、浏览器插件……）。默认关。

只用标准库。几条固定的规矩：

- 只监听 127.0.0.1，局域网和公网够不着；
- 除了说明页，每个请求都要带口令（`?token=` 或 `Authorization: Bearer`）；
- Host 必须是本机（挡掉 DNS rebinding），不发任何 CORS 头（网页读不到响应）；
- 会话历史另有开关，不开就 403；控制（打字发送、开关通道）也是另一个开关；
- 请求行里带口令，所以访问日志一律不写。

接口见 `docs/local-api.md`。`/translate` 的请求和响应字段按 DeepLX 的公开约定，
现成支持它的软件改个地址就能用。
"""

from __future__ import annotations

import hmac
import json
import logging
import queue
import re
import secrets as _random
import socket
import socketserver
import threading
import time
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .local_api_pages import HELP_HTML, OVERLAY_HTML

log = logging.getLogger("local_api")

HOST = "127.0.0.1"
DEFAULT_PORT = 38420
BODY_MAX = 64 * 1024
#: 拒绝请求之后，最多花这么久收完对方还在发的内容
DRAIN_S = 1.0
TEXT_MAX = 5000
RECENT = 100
SUBSCRIBERS = 16
QUEUE_MAX = 200
HEARTBEAT_S = 15.0
SESSIONS_MAX = 200

#: 翻译回调：(原文, 源语言代码或 "auto", 目标语言代码) -> 译文
Translate = Callable[[str, str, str], str]
#: 控制回调：(动作, 参数)。在请求线程里调，实现方自己转到界面线程
Control = Callable[[str, dict], None]

ACTIONS = ("toggle_mic", "toggle_speaker", "toggle_tts", "stop_speaking", "repeat_last",
           "recall_subtitles")
SAY_MAX = 500


def new_token() -> str:
    return _random.token_urlsafe(18)


def lang_code(raw: object, fallback: str) -> str:
    """DeepL 式的大写代码（`ZH`、`EN-US`、`ZH-HANT`）转成本程序的代码。"""
    text = str(raw or "").strip().lower().replace("_", "-")
    if not text:
        return fallback
    if text in ("zh-hant", "zh-tw", "zh-hk", "zh-mo"):
        return "zh-Hant"                         # 语言表里就是这个大小写
    return "auto" if text == "auto" else text.split("-")[0]


class LiveFeed:
    """最近的事件和订阅者。发布方在界面线程，读的一方在请求线程；慢的订阅者丢最旧的。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recent: deque[dict] = deque(maxlen=RECENT)
        self._queues: list[queue.Queue] = []

    def publish(self, kind: str, channel: str, **fields: Any) -> None:
        event = {"type": kind, "channel": channel, "ts": round(time.time(), 3), **fields}
        with self._lock:
            if kind == "translation":           # 中间字幕刷得很勤，不进回看列表
                self._recent.append(event)
            queues = list(self._queues)
        for item in queues:
            _offer(item, event)

    def recent(self) -> list[dict]:
        with self._lock:
            return list(self._recent)

    def subscribe(self) -> queue.Queue | None:
        with self._lock:
            if len(self._queues) >= SUBSCRIBERS:
                return None
            item: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
            self._queues.append(item)
            return item

    def unsubscribe(self, item: queue.Queue) -> None:
        with self._lock:
            if item in self._queues:
                self._queues.remove(item)

    @property
    def subscribers(self) -> int:
        with self._lock:
            return len(self._queues)

    def close(self) -> None:
        """让所有长连接结束。"""
        with self._lock:
            queues = list(self._queues)
        for item in queues:
            _offer(item, None)


def _offer(item: queue.Queue, event: dict | None) -> None:
    while True:
        try:
            item.put_nowait(event)
            return
        except queue.Full:
            try:
                item.get_nowait()
            except queue.Empty:
                pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 允许别的进程抢同一个端口：不开
    allow_reuse_address = False
    api: ApiServer

    def server_bind(self) -> None:
        # 标准库的 HTTPServer 在这里做一次反向域名解析，个别机器上能卡好几秒（我们在界面线程里）
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, self.server_address[1]


class ApiServer:
    def __init__(self, feed: LiveFeed, token: str, translate: Translate | None = None,
                 history: Callable[[], Any] | None = None,
                 history_allowed: Callable[[], bool] = lambda: False,
                 control: Control | None = None,
                 control_allowed: Callable[[], bool] = lambda: False) -> None:
        if len(token) < 16:
            raise ValueError("口令太短")
        self.feed = feed
        self.token = token
        self.translate = translate
        self.history = history
        self.history_allowed = history_allowed
        self.control = control
        self.control_allowed = control_allowed
        self.stopping = threading.Event()
        self.translating = threading.Semaphore(4)
        self._server: _Server | None = None

    @property
    def port(self) -> int:
        return 0 if self._server is None else self._server.server_address[1]

    def start(self, port: int = DEFAULT_PORT) -> None:
        """端口被占时抛 OSError。`port=0` 由系统挑一个（测试用）。"""
        server = _Server((HOST, port), _Handler)
        server.api = self
        self._server = server
        self.stopping.clear()
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2},
                         name="local-api", daemon=True).start()
        log.info("本机接口已开启：%s:%d", HOST, self.port)

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        self.stopping.set()
        self.feed.close()
        server.shutdown()
        server.server_close()
        log.info("本机接口已关闭")


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    server_version = "LCSAY"
    sys_version = ""
    timeout = 30                                 # 半开的连接别一直占着线程

    def log_message(self, format: str, *args: Any) -> None:
        pass                                     # 请求行里有口令

    @property
    def api(self) -> ApiServer:
        return self.server.api

    # ---------- 回应 ----------
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: object, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self.close_connection = True             # 请求体可能没读完
        self._json({"code": status, "message": message}, status)
        self._drain()

    def _drain(self) -> None:
        """把对方还在发的内容收完再断开：没收完就关，Windows 会把刚发出去的回复也丢掉。"""
        until = time.monotonic() + DRAIN_S
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(DRAIN_S)
            while time.monotonic() < until and self.connection.recv(65536):
                pass
        except OSError:
            pass

    def _html(self, page: str) -> None:
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    # ---------- 校验 ----------
    def _local_host(self) -> bool:
        port = self.api.port
        return (self.headers.get("Host") or "").lower() in (f"127.0.0.1:{port}",
                                                           f"localhost:{port}")

    def _authorized(self, query: dict) -> bool:
        given = (query.get("token") or [""])[0]
        header = self.headers.get("Authorization") or ""
        scheme, _, value = header.partition(" ")
        if not given and scheme.lower() in ("bearer", "deepl-auth-key"):
            given = value.strip()
        return hmac.compare_digest(given.encode(), self.api.token.encode())

    def _route(self) -> tuple[str, dict] | None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if self.api.stopping.is_set():            # 接口关了 / 换口令了，旧的长连接到此为止
            self._error(503, "closed")
            return None
        if not self._local_host():
            self._error(403, "bad host")
            return None
        path = url.path.rstrip("/") or "/"
        # 两个页面本身不含任何数据，口令由页面里的脚本带上
        if path not in ("/", "/overlay") and not self._authorized(query):
            self._error(401, "token required")
            return None
        return path, query

    # ---------- 方法 ----------
    def do_GET(self) -> None:
        found = self._route()
        if found is None:
            return
        path, query = found
        try:
            if path == "/":
                self._html(HELP_HTML)
            elif path == "/overlay":
                self._html(OVERLAY_HTML)
            elif path == "/events":
                self._events()
            elif path == "/v1/status":
                self._json({"app": "LCSAY", "version": __version__,
                            "history": bool(self.api.history_allowed()),
                            "control": bool(self.api.control_allowed())})
            elif path == "/v1/recent":
                self._json({"items": self.api.feed.recent()})
            elif path == "/v1/sessions":
                self._sessions(query)
            elif match := re.fullmatch(r"/v1/sessions/([0-9A-Za-z-]{1,64})", path):
                self._session(match[1])
            else:
                self._error(404, "not found")
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True
        except Exception as exc:                # noqa: BLE001
            log.warning("本机接口出错：%s", type(exc).__name__)
            self._error(500, "internal error")

    def do_POST(self) -> None:
        found = self._route()
        if found is None:
            return
        handler = {"/translate": self._translate, "/v1/translate": self._translate,
                   "/v1/say": self._say, "/v1/action": self._action}.get(found[0])
        if handler is None:
            self._error(404, "not found")
            return
        try:
            handler()
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True

    # ---------- 实时事件 ----------
    def _events(self) -> None:
        items = self.api.feed.subscribe()
        if items is None:
            self._error(429, "too many listeners")
            return
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while not self.api.stopping.is_set():
                try:
                    event = items.get(timeout=HEARTBEAT_S)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                else:
                    if event is None:
                        break
                    data = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()
        except OSError:
            pass
        finally:
            self.api.feed.unsubscribe(items)

    def _body(self) -> dict | None:
        """请求体里的 JSON 对象。不对就回错误、返回 None。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 < length <= BODY_MAX:
            self._error(413 if length > BODY_MAX else 400, "bad body")
            return None
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            self._error(400, "expect a JSON object")
            return None
        return body

    # ---------- 控制 ----------
    def _control(self) -> tuple[Control, dict] | None:
        if not self.api.control_allowed() or self.api.control is None:
            self._error(403, "control is off")
            return None
        body = self._body()
        return None if body is None else (self.api.control, body)

    def _say(self) -> None:
        found = self._control()
        if found is None:
            return
        control, body = found
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if not 0 < len(text) <= SAY_MAX:
            self._error(400, f"text must be 1..{SAY_MAX} characters")
            return
        control("say", {"text": text})
        self._json({"code": 200}, 200)

    def _action(self) -> None:
        found = self._control()
        if found is None:
            return
        control, body = found
        action = body.get("action")
        if action not in ACTIONS:
            self._error(400, "action must be one of: " + ", ".join(ACTIONS))
            return
        control(action, {})
        self._json({"code": 200}, 200)

    # ---------- 翻译 ----------
    def _translate(self) -> None:
        if self.api.translate is None:
            self._error(503, "translation unavailable")
            return
        body = self._body()
        if body is None:
            return
        try:
            text = body["text"]
            if isinstance(text, list):           # 有的客户端按 DeepL 官方写法传数组
                text = "\n".join(str(part) for part in text)
            text = str(text)
        except (KeyError, TypeError):
            self._error(400, "expect JSON with a text field")
            return
        if not text.strip() or len(text) > TEXT_MAX:
            self._error(400, f"text must be 1..{TEXT_MAX} characters")
            return
        source = lang_code(body.get("source_lang"), "auto")
        target = lang_code(body.get("target_lang"), "")
        if not target:
            self._error(400, "target_lang required")
            return
        if not self.api.translating.acquire(timeout=10):
            self._error(429, "busy")
            return
        try:
            result = self.api.translate(text, source, target)
        except ValueError as exc:               # 语言代码不认识之类：原因可以直说
            self._error(400, str(exc))
            return
        except Exception as exc:                # noqa: BLE001
            log.info("本机接口翻译失败：%s", type(exc).__name__)
            self._error(502, "translation failed")
            return
        finally:
            self.api.translating.release()
        self._json({"code": 200, "id": int(time.time() * 1000), "data": result,
                    "alternatives": [], "source_lang": source.upper(),
                    "target_lang": target.upper(), "method": "LCSAY"})

    # ---------- 会话历史 ----------
    def _store(self) -> Any:
        if not self.api.history_allowed() or self.api.history is None:
            self._error(403, "history access is off")
            return None
        return self.api.history()

    def _sessions(self, query: dict) -> None:
        store = self._store()
        if store is None:
            return
        try:
            limit = max(1, min(SESSIONS_MAX, int((query.get("limit") or ["20"])[0])))
        except ValueError:
            limit = 20
        search = (query.get("search") or [""])[0][:100]
        rows = store.sessions(search=search, detail=False)[:limit]
        keys = ("id", "number", "title", "world", "started", "ended", "lines")
        self._json({"sessions": [{k: row.get(k) for k in keys} for row in rows]})

    def _session(self, sid: str) -> None:
        store = self._store()
        if store is None:
            return
        row = store.session(sid)
        if row is None:
            self._error(404, "no such session")
            return
        names = {p["id"]: p["name"] or f"#{p['number']}" for p in store.people()}
        lines = [{"ts": x["ts"], "channel": x["channel"], "text": x["src"],
                  "translation": x["dst"], "speaker": names.get(x["person"], "")}
                 for x in store.lines(sid)]
        # 别人进出房间的记录和名单不从这里出去（和导出包一个规矩）
        worlds = [{"ts": e["ts"], "name": e["name"], "present": e["count"]}
                  for e in store.events(sid) if e["kind"] == "world"]
        self._json({"id": sid, "number": row["number"], "title": row["title"],
                    "started": row["started"], "ended": row["ended"],
                    "worlds": worlds, "lines": lines})
