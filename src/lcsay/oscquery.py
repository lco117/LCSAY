"""OSCQuery：告诉 VRChat「静音状态发到我这个端口」，不用独占固定的 9001。

做两件事：本机起一个 HTTP 服务，说明自己要收哪些参数、OSC 端口是多少；
用 mDNS 把它广播出去让 VRChat 发现。VRChat 会给每个发现到的服务各发一份，
所以能和面捕等其他 OSC 程序同时用。HTTP 只绑本机回环地址。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import socketserver
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("oscquery")

HOST = "127.0.0.1"
NAME = "LCSAY"


def _node(path: str, access: int = 0, kind: str = "", **children: dict) -> dict:
    node: dict[str, Any] = {"FULL_PATH": path, "ACCESS": access}
    if kind:
        node["TYPE"] = kind
    if children:
        node["CONTENTS"] = children
    return node


def tree() -> dict:
    """我们要收的参数。写着 `/avatar`，VRChat 就会把换模型和参数变化发过来。"""
    return _node("/", avatar=_node(
        "/avatar",
        change=_node("/avatar/change", 2, "s"),
        parameters=_node("/avatar/parameters",
                         MuteSelf=_node("/avatar/parameters/MuteSelf", 2, "T"))))


def host_info(osc_port: int) -> dict:
    return {"NAME": f"{NAME}-{os.getpid()}", "OSC_IP": HOST, "OSC_PORT": int(osc_port),
            "OSC_TRANSPORT": "UDP",
            "EXTENSIONS": {"ACCESS": True, "VALUE": True, "DESCRIPTION": True}}


def lookup(path: str) -> dict | None:
    node = tree()
    for part in [p for p in path.split("/") if p]:
        node = node.get("CONTENTS", {}).get(part)
        if node is None:
            return None
    return node


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        body = (host_info(self.server.osc_port) if "HOST_INFO" in parts.query
                else lookup(parts.path))
        if body is None:
            self.send_error(404)
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: Any) -> None:
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    osc_port = 0

    def server_bind(self) -> None:                 # 默认实现会反向解析主机名，可能卡几秒
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, self.server_address[1]


class QueryService:
    """广播「OSC 发到 osc_port」。广播本身要探测一秒左右，放在后台线程；
    失败时在那个线程里调 `on_fail(原因)`。"""

    def __init__(self, osc_port: int, on_fail: Callable[[str], None] | None = None,
                 advertise: bool = True) -> None:
        self._http = _Server((HOST, 0), _Handler)
        self._http.osc_port = int(osc_port)
        self.http_port = int(self._http.server_address[1])
        self._serve = threading.Thread(target=self._http.serve_forever,
                                       kwargs={"poll_interval": 0.2},
                                       name="oscquery-http", daemon=True)
        self._serve.start()
        self._zeroconf: Any = None
        self._lock = threading.Lock()
        self._closed = False
        self._on_fail = on_fail
        if advertise:
            threading.Thread(target=self._advertise, args=(int(osc_port),),
                             name="oscquery-mdns", daemon=True).start()

    def _advertise(self, osc_port: int) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf

            with self._lock:
                if self._closed:
                    return
                self._zeroconf = zeroconf = Zeroconf()
            for kind, port in (("_oscjson._tcp.local.", self.http_port),
                               ("_osc._udp.local.", osc_port)):
                zeroconf.register_service(ServiceInfo(
                    kind, f"{NAME}-{os.getpid()}.{kind}", port=port,
                    addresses=[socket.inet_aton(HOST)], server=f"{NAME}-{os.getpid()}.local."),
                    allow_name_change=True)
            log.info("OSCQuery 已广播：OSC %d，HTTP %d", osc_port, self.http_port)
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                log.warning("OSCQuery 广播失败：%s", exc)
                if self._on_fail is not None:
                    self._on_fail(str(exc))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            zeroconf, self._zeroconf = self._zeroconf, None
        if zeroconf is not None:
            # 注销服务要发几轮告别包，别让界面线程等
            threading.Thread(target=zeroconf.close, name="oscquery-bye", daemon=True).start()
        self._http.shutdown()
        self._http.server_close()
        self._serve.join(timeout=2.0)
