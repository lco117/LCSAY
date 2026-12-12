"""翻译请求的计数：次数、失败时的 HTTP 状态码、成功请求的耗时分档。

只记数字和引擎的可公开描述，不记请求内容和自定义端点地址。翻译器往里写，
匿名使用统计（`telemetry.py`）取走。
"""

from __future__ import annotations

import threading

from .settings import ENGINE_INDEX, ENGINE_LOCAL, ENGINE_OPENAI, ENGINE_PRESETS

#: 耗时分档上限（秒）；超过最后一档记 `more`
BUCKETS = (0.5, 1, 2, 5, 10)

_lock = threading.Lock()
_rows: dict[tuple[str, str, str], dict] = {}


def describe_endpoint(base_url: str, model: str) -> tuple[str, str, str]:
    """大模型端点 → (引擎, 模型名, 端点类型)。只有内置预设和本地模型报模型名。"""
    from .translator import _is_lan, _is_loopback

    url = str(base_url or "").rstrip("/")
    index = ENGINE_PRESETS[ENGINE_INDEX]
    if url == str(index["base_url"]).rstrip("/"):
        return ENGINE_INDEX, model if model == index["model"] else "custom", "builtin"
    if _is_loopback(url) and model == ENGINE_PRESETS[ENGINE_LOCAL]["model"]:
        return ENGINE_LOCAL, model, "builtin"
    local = _is_loopback(url) or _is_lan(url)
    return ENGINE_OPENAI, "custom", "custom-local" if local else "custom-remote"


def bucket(seconds: float) -> str:
    return next((f"{limit}s" for limit in BUCKETS if seconds <= limit), "more")


def failure(exc: BaseException) -> str:
    """没拿到状态码时是哪一类：`connect` 连不上、`timeout` 连上了但没等到回复、`none` 其它。"""
    import httpx

    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "connect"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    return "connect" if isinstance(exc, httpx.TransportError) else "none"


def record(endpoint: tuple[str, str, str], attempts: int, status: str, ok: bool,
           seconds: float = 0.0) -> None:
    """一次请求连同它的自动重试：`attempts` 次尝试，`status` 是最后一次的 HTTP 状态码
    （没拿到状态码时见 `failure`；`200` 配 `ok=False` = 回来的内容用不了）。"""
    with _lock:
        row = _rows.setdefault(endpoint, {"calls": 0, "failed": 0,
                                          "failedStatus": {}, "durations": {}})
        row["calls"] += attempts
        if ok:
            name = bucket(seconds)
            row["durations"][name] = row["durations"].get(name, 0) + 1
        else:
            row["failed"] += 1
            row["failedStatus"][status] = row["failedStatus"].get(status, 0) + 1


def drain() -> list[dict]:
    """取走并清零。"""
    with _lock:
        rows = dict(_rows)
        _rows.clear()
    return [{"engine": e, "model": m, "endpointKind": k, **row}
            for (e, m, k), row in rows.items()]
