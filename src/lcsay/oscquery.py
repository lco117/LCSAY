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
import time
import urllib.request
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


#: 有插件要听头和手腕的位姿时才广播（VRChat 会一直往这里发，没人要就别招来）
_vrsystem = False


def set_vrsystem(on: bool) -> None:
    global _vrsystem
    _vrsystem = bool(on)


def _vrsystem_node() -> dict:
    parts = _node("/tracking/vrsystem")
    parts["CONTENTS"] = {
        name: _node(f"/tracking/vrsystem/{name}", 0, "",
                    pose=_node(f"/tracking/vrsystem/{name}/pose", 2, "ffffff"))
        for name in ("head", "leftwrist", "rightwrist")}
    return _node("/tracking", vrsystem=parts)


def tree() -> dict:
    """我们要收的参数。写着 `/avatar`，VRChat 就会把换模型和参数变化发过来。"""
    root = _node("/", avatar=_node(
        "/avatar",
        change=_node("/avatar/change", 2, "s"),
        parameters=_node("/avatar/parameters",
                         MuteSelf=_node("/avatar/parameters/MuteSelf", 2, "T"))))
    if _vrsystem:
        root["CONTENTS"]["tracking"] = _vrsystem_node()
    return root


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


# ---------- 主动问 VRChat：现在到底是不是静音 ----------
#
# 只靠 VRChat 推送有个缺口：软件比游戏晚开、或者游戏还没推过，就一直不知道当前状态。
# VRChat 自己也广播一个 OSCQuery 服务（名字以 VRChat-Client- 开头），
# 直接 GET 它的 /avatar/parameters/MuteSelf 就能读到现值。

VRCHAT_PREFIX = "VRChat-Client-"
FIND_SECONDS = 1.5          # 每次找 VRChat 服务等多久
FIND_EVERY = 5.0            # 还没找到时隔多久再找
CHECK_EVERY = 30.0          # 找到之后隔多久再对一次
HTTP_TIMEOUT = 2.0


def parse_mute(body: dict) -> bool | None:
    """OSCQuery 节点里的现值：`{"VALUE": [true]}`。读不出来返回 None。"""
    value = body.get("VALUE")
    if isinstance(value, list) and value and isinstance(value[0], (bool, int, float)):
        return bool(value[0])
    return None


def read_mute(port: int, timeout: float = HTTP_TIMEOUT) -> bool | None:
    url = f"http://{HOST}:{int(port)}/avatar/parameters/MuteSelf?VALUE"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机回环不走代理
        with opener.open(url, timeout=timeout) as resp:
            return parse_mute(json.loads(resp.read().decode("utf-8", "replace")))
    except (OSError, ValueError):
        return None


def find_vrchat_ports(seconds: float = FIND_SECONDS) -> list[int]:
    """用 mDNS 找 VRChat 的 OSCQuery HTTP 端口。没装 / 没找到返回空列表。"""
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        return []
    kind = "_oscjson._tcp.local."
    names: list[str] = []

    class _Seen(ServiceListener):
        def add_service(self, zc: Any, type_: str, name: str) -> None:
            if name.startswith(VRCHAT_PREFIX):
                names.append(name)

        def update_service(self, *_a: Any) -> None:
            pass

        def remove_service(self, *_a: Any) -> None:
            pass

    zc = Zeroconf()
    try:
        browser = ServiceBrowser(zc, kind, _Seen())
        time.sleep(max(0.2, seconds))
        browser.cancel()
        ports = []
        for name in names:
            info = zc.get_service_info(kind, name, timeout=1000)
            if info is not None and info.port:
                ports.append(int(info.port))
        return ports
    finally:
        zc.close()


class MuteState:
    """VRChat 现在是不是静音：它推过来的和我们主动问到的记在同一份里，变了才 `on_change(muted)`。

    两边各记各的会打架：它已经推过「开麦」、人又手动停了录音，下一次主动去问还当成刚刚开麦。
    """

    def __init__(self, on_change: Callable[[bool], None]) -> None:
        self._on_change = on_change
        self._lock = threading.Lock()
        self._muted: bool | None = None
        self._news = 0                          # 推送（和清空）的次数：看问的时候有没有新消息

    def pushed(self, muted: bool) -> None:
        with self._lock:
            self._news += 1
            self._set(muted)

    def ask(self, read: Callable[[], bool | None]) -> bool | None:
        """主动问一次，返回问到的。问的工夫里它又推过来了，就以推来的为准。"""
        with self._lock:
            news = self._news
        muted = read()
        with self._lock:
            if muted is not None and news == self._news and self._set(muted):
                log.info("读到 VRChat 当前静音状态：%s", "静音" if muted else "开麦")
        return muted

    def forget(self) -> None:
        """重新开始联动：下一次知道的状态当成刚变的。"""
        with self._lock:
            self._news += 1
            self._muted = None

    def _set(self, muted: bool) -> bool:
        if muted == self._muted:                # 换模型会重发一遍当前值
            return False
        self._muted = muted
        self._on_change(muted)                  # 锁着调：两条线程同时来也不会前后颠倒
        return True


class MutePoller:
    """后台线程：隔一阵问 VRChat 现在是否静音，记进 `state`。

    没找到游戏时每 5 秒再找；找到之后每 30 秒对一次，读失败就回到「重新找」。
    """

    def __init__(self, state: MuteState) -> None:
        self._state = state
        self._stop = threading.Event()
        self._port = 0
        self._thread = threading.Thread(target=self._run, name="oscquery-mute", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                wait = self._once()
            except Exception as exc:  # noqa: BLE001 - 这条线只是兜底，出错不能影响主程序
                log.info("读 VRChat 静音状态失败：%s", exc)
                self._port = 0
                wait = FIND_EVERY
            self._stop.wait(wait)

    def _once(self) -> float:
        if not self._port:
            for port in find_vrchat_ports():
                if read_mute(port) is not None:
                    self._port = port
                    break
            if not self._port:
                return FIND_EVERY
        if self._state.ask(self._read) is None:
            self._port = 0                      # 游戏关了或换了端口：下一轮重新找
            return FIND_EVERY
        return CHECK_EVERY

    def _read(self) -> bool | None:
        muted = read_mute(self._port)
        return None if self._stop.is_set() else muted

    def close(self) -> None:
        self._stop.set()
