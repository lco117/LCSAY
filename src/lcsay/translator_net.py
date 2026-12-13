"""翻译请求用的连接工具：本机直连、走代理、断线判定。"""

from __future__ import annotations

from . import __version__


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

