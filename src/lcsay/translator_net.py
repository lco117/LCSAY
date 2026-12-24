"""翻译请求用的连接工具：本机直连、走代理、断线判定。"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

from . import __version__
from .i18n import tr

#: 连本机端口最多等多久。没人听的端口 Windows 会闷头重试两秒才报「被拒绝」
LOOPBACK_CONNECT_S = 1.0
#: 端口没人听时，接下来这么久直接报错，不再每句话都去撞一次
REFUSED_REST_S = 4.0


def _is_loopback(url: str) -> bool:
    """本地网关（127.0.0.1 / localhost）必须直连。

    坑：httpx 的 trust_env 会问 urllib.request.getproxies()，那个函数在 Windows 上
    读注册表的 ProxyServer。Clash 一开系统代理，连 http://127.0.0.1:8787 都会被塞进
    Clash，换回来 502 —— 看起来像「翻译端点挂了」，其实是自己被代理劫持。
    """
    try:
        from urllib.parse import urlparse

        host = (urlparse(url or "").hostname or "").strip().lower()
    except (ValueError, TypeError):
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0") or host.endswith(".localhost")



def _is_lan(url: str) -> bool:
    """局域网地址（私有网段、链路本地、.local、不带点的主机名）。"""
    import ipaddress
    from urllib.parse import urlparse

    try:
        host = (urlparse(url or "").hostname or "").strip().lower()
        if not host:
            return False
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith(".local") or "." not in host
    return address.is_private or address.is_link_local



def _is_disconnect(exc: BaseException) -> bool:
    """这次失败是不是"连接被对端踢掉"（值得换条连接重来一次）。

    keep-alive 池里的连接可能已被服务端/代理悄悄关掉，下一次请求踩上去就失败。
    **超时不算**：重试只会把 12 s 翻倍。
    """
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return False
    bad = (httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError, httpx.WriteError)
    if isinstance(exc, bad):
        return True
    seen = 0
    cause = exc.__cause__ or exc.__context__
    while cause is not None and seen < 4:
        if isinstance(cause, bad):
            return True
        cause = cause.__cause__ or cause.__context__
        seen += 1
    return False



def _host_port(url: str) -> str:
    try:
        parts = urlsplit(url if "://" in (url or "") else f"http://{url}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return ""
    return f"{parts.hostname}:{port}" if parts.hostname else ""



def _next_hop(url: str, proxy: str = "") -> tuple[str, str]:
    """这条连接第一步连到哪：(`direct` / `proxy` / `system`, 主机:端口)。"""
    if _is_loopback(url) or (proxy and _is_lan(url)):
        return "direct", _host_port(url)
    if proxy:
        return "proxy", _host_port(proxy)
    host = urlsplit(url or "").hostname or ""
    system = "" if not host or proxy_bypass(host) else getproxies().get("https", "")
    return ("system", _host_port(system)) if system else ("direct", _host_port(url))



def _is_refused(exc: BaseException) -> bool:
    """对面那个端口没有程序在听（本地服务没开、代理关了）：马上重连也不会好。"""
    node: BaseException | None = exc
    for _ in range(6):
        if node is None:
            return False
        if isinstance(node, ConnectionRefusedError) or getattr(node, "winerror", None) == 10061:
            return True
        node = node.__cause__ or node.__context__
    return False



class PortWatch:
    """记着「第一步要连的端口没人听」。翻译是两路并发共用一个实例，只有两次赋值，不用锁。"""

    def __init__(self, url: str, proxy: str = "") -> None:
        self.url, self.proxy = url, proxy
        self._until = 0.0
        self._why = ""

    def down(self) -> str:
        """还在歇着就返回原因；空串 = 可以连。"""
        return self._why if time.monotonic() < self._until else ""

    def refused(self, exc: BaseException) -> str:
        """这次失败是不是因为端口没人听；是就记下来，返回给人看的原因。"""
        import httpx

        kind, where = _next_hop(self.url, self.proxy)
        # 本机端口一秒都连不上也算：正常的本机服务是立刻接的
        slow = isinstance(exc, httpx.ConnectTimeout) and _is_loopback(f"http://{where}")
        if not (slow or _is_refused(exc)):
            return ""
        text = {"direct": tr("连不上 {where}，那里没有程序在接收", where=where),
                "proxy": tr("代理 {where} 没有开着", where=where),
                "system": tr("系统代理 {where} 没有开着", where=where)}[kind]
        self._why, self._until = text, time.monotonic() + REFUSED_REST_S
        return text

    def timeout(self, seconds: float) -> Any:
        """给 httpx 的超时：第一步连的是本机就把建连接的时限压短。"""
        import httpx

        _kind, where = _next_hop(self.url, self.proxy)
        if not _is_loopback(f"http://{where}"):
            return seconds
        return httpx.Timeout(seconds, connect=min(seconds, LOOPBACK_CONNECT_S))



# keep-alive 池。httpx 默认 keepalive_expiry=5 s：句间隔 3.5 s 勉强复用，
# 稍一停顿（>5 s）连接就被丢掉，下一句又要吃一次 TCP+TLS。放宽到 60 s。
KEEPALIVE_EXPIRY_S = 60.0



def _http_client(url: str, timeout: float, headers: dict | None = None, proxy: str = "",
                 keepalive: float = KEEPALIVE_EXPIRY_S):
    """回环 → 直连（trust_env=False）；远程 → 跟随系统代理（trust_env=True）。
    设了 `proxy` 时远程一律走它，本机与局域网地址直连。

    一个 LLMTranslator 对应一个 client（= 一个连接池）。**别每句新建**：
    bili 那边是公网 HTTPS，新建就是一次 TCP+TLS（实测每句多付约 300 ms）。
    """
    import httpx

    direct = _is_loopback(url) or (bool(proxy) and _is_lan(url))
    return httpx.Client(
        proxy=None if direct or not proxy else proxy,
        trust_env=not (direct or proxy),
        timeout=timeout,
        # 如实报自己是谁：默认的 python-httpx 标识会被默认翻译端点的网关整个拦掉（HTTP 412）
        headers={"User-Agent": f"LCSAY/{__version__}", **(headers or {})},
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4,
                            keepalive_expiry=keepalive),
    )

