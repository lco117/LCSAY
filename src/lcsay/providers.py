"""OpenAI 兼容接口的服务商：地址、默认模型、怎么关思考，以及各家填的内容分开存。

格式虽然一样，关思考的写法各家不同；关不掉译文会慢好几倍，所以按地址认人，不看下拉框选了谁。
地址和写法照各家官方文档（2026-12 核对）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .i18n import tr

CUSTOM = "custom"


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    base_url: str
    model: str = ""


#: 翻译（chat/completions）。`custom` 什么都不预填
CHAT: tuple[Provider, ...] = (
    Provider(CUSTOM, "其他（自己填地址）", ""),
    Provider("deepseek", "DeepSeek", "https://api.deepseek.com", "deepseek-flash"),
    Provider("qwen", "通义千问（阿里云百炼 · 北京）",
             "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-flash"),
    Provider("qwen-intl", "通义千问（阿里云百炼 · 新加坡）",
             "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen-flash"),
    Provider("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1",
             "deepseek-ai/DeepSeek-V4-Flash"),
    Provider("zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4.7-flash"),
    Provider("gemini", "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
             "gemini-3.5-flash-lite"),
    Provider("openai", "OpenAI", "https://api.openai.com/v1", "gpt-6-luna"),
    Provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "openai/gpt-6-luna"),
    Provider("groq", "Groq", "https://api.groq.com/openai/v1", "qwen/qwen3.8-27b"),
    Provider("ollama", "Ollama（本机）", "http://127.0.0.1:11434/v1"),
    Provider("lmstudio", "LM Studio（本机）", "http://127.0.0.1:1234/v1"),
)

#: 语音识别（audio/transcriptions）
SPEECH: tuple[Provider, ...] = (
    Provider("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1",
             "FunAudioLLM/SenseVoiceSmall"),
    Provider("groq", "Groq", "https://api.groq.com/openai/v1", "whisper-large-v3-turbo"),
    Provider("openai", "OpenAI", "https://api.openai.com/v1", "gpt-transcribe"),
    Provider(CUSTOM, "其他（自己填地址）", ""),
)


def find(table: tuple[Provider, ...], ident: str) -> Provider:
    """不认识的都当「其他」。"""
    return next((p for p in table if p.id == ident),
                next(p for p in table if p.id == CUSTOM))


def host_of(url: str) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def by_url(table: tuple[Provider, ...], url: str) -> str:
    """地址和哪家的预设一模一样；都不是就是空串。"""
    want = (url or "").rstrip("/")
    return next((p.id for p in table if p.base_url and p.base_url == want), "")


# ---------------------------------------------------------------- 关思考
def thinking_plan(base_url: str, model: str) -> list[dict[str, Any]]:
    """要附带的参数，按顺序试：前一份被端点拒绝就换下一份。空列表 = 不认识这家。"""
    host, name = host_of(base_url), (model or "").lower()
    if host == "api.deepseek.com" or host.endswith("bigmodel.cn"):
        return [{"thinking": {"type": "disabled"}}, {}]
    if ((host.startswith("dashscope") and host.endswith(".aliyuncs.com"))
            or host.endswith(".maas.aliyuncs.com") or host.endswith("siliconflow.cn")):
        return [{"enable_thinking": False}, {}]
    if host == "openrouter.ai":
        return [{"reasoning": {"effort": "none"}}, {"reasoning": {"effort": "low"}}, {}]
    if host == "generativelanguage.googleapis.com":
        # Gemini 3 起关不掉，只能降到最低
        first = "none" if "2.5" in name else "minimal"
        return [{"reasoning_effort": first}, {"reasoning_effort": "low"}, {}]
    if host in ("api.openai.com", "api.groq.com"):
        return [{"reasoning_effort": "none"}, {"reasoning_effort": "low"}, {}]
    return []


_BLAMES_THINKING = re.compile(
    r"think|reason|effort|思考|推理|unsupported|not supported|unrecognized|unknown|extra|"
    r"not permitted|invalid_argument", re.I)


def blames_thinking(error: str) -> bool:
    return bool(_BLAMES_THINKING.search(error or ""))


# ---------------------------------------------------------------- 各家分开存
#: 用途 → (服务商表, 选中的是谁, 存档字段, 地址 / 模型 / 密钥字段)
KINDS: dict[str, tuple[tuple[Provider, ...], str, str, tuple[str, str, str]]] = {
    "chat": (CHAT, "openai_provider", "openai_profiles", ("base_url", "model", "api_key")),
    "speech": (SPEECH, "asr_api_provider", "asr_api_profiles",
               ("asr_api_url", "asr_api_model", "asr_api_key")),
}


def profiles(raw: str) -> dict[str, dict[str, str]]:
    """存档里的 JSON；写坏了当空的。"""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): {str(a): str(b) for a, b in v.items()}
            for k, v in data.items() if isinstance(v, dict)}


def remember(settings: Any, kind: str, ident: str = "") -> None:
    """把现在填的这套记到 `ident`（默认是选中的那家）名下。"""
    _table, chosen, store, names = KINDS[kind]
    saved = profiles(getattr(settings, store))
    saved[ident or getattr(settings, chosen)] = {
        part: str(getattr(settings, name) or "")
        for part, name in zip(("url", "model", "key"), names, strict=True)}
    setattr(settings, store, json.dumps(saved, ensure_ascii=False))


def recall(settings: Any, kind: str, ident: str) -> bool:
    """换成 `ident` 这家：以前填过就还原，没填过用预设。返回以前有没有填过。"""
    table, chosen, store, names = KINDS[kind]
    preset = find(table, ident)
    saved = profiles(getattr(settings, store)).get(preset.id)
    values = saved or {"url": preset.base_url, "model": preset.model, "key": ""}
    setattr(settings, chosen, preset.id)
    for part, name in zip(("url", "model", "key"), names, strict=True):
        setattr(settings, name, values.get(part, ""))
    return saved is not None


# ---------------------------------------------------------------- 报错说人话
def explain(status: int, detail: str = "", key: str = "") -> str:
    detail = " ".join((detail or "").split())[:160]
    if key:
        detail = detail.replace(key, "***")
    low = detail.lower()
    if status == 402 or "insufficient" in low or "arrearage" in low or "余额" in detail:
        return tr("余额或额度不够了（{status}）", status=status)
    if status in (401, 403):
        return tr("密钥不对，或没有权限（{status}）", status=status)
    if status == 404:
        return tr("找不到接口或模型，检查地址和模型名（404）")
    if status == 429:
        return tr("请求太频繁或额度用完了（429）")
    return f"HTTP {status} {detail}".strip()


def error_detail(text: str) -> str:
    """从错误正文里挑出那句话：{"error": {"message"}} / {"message"} / 纯文本。"""
    try:
        data = json.loads(text)
    except ValueError:
        return text or ""
    if isinstance(data, list) and data:           # Gemini 会包一层数组
        data = data[0]
    if not isinstance(data, dict):
        return text
    error = data.get("error")
    if isinstance(error, dict):
        return f"{error.get('code') or ''} {error.get('message') or ''}".strip()
    return str(error or data.get("message") or text)


def model_ids(base_url: str, key: str, proxy: str = "", timeout: float = 10.0) -> list[str]:
    """`GET {base_url}/models` 里的模型名。连不上、被拒都抛 RuntimeError。"""
    from .translator_net import _http_client

    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise RuntimeError(tr("还没填写接口地址"))
    headers = {"Authorization": f"Bearer {key.strip()}"} if key.strip() else {}
    try:
        with _http_client(base, timeout, proxy=proxy) as http:
            resp = http.get(f"{base}/models", headers=headers)
            data = resp.json() if resp.status_code < 400 else None
    except Exception as exc:
        raise RuntimeError(tr("连不上翻译端点：{error}", error=exc)) from exc
    if resp.status_code >= 400:
        raise RuntimeError(explain(resp.status_code, error_detail(resp.text), key.strip()))
    rows = data.get("data") if isinstance(data, dict) else data
    names = [str(row["id"]).removeprefix("models/")
             for row in rows or [] if isinstance(row, dict) and row.get("id")]
    return sorted(dict.fromkeys(names), key=str.casefold)
