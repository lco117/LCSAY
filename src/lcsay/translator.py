"""翻译后端的接口、注册表与工厂。

OpenAI 兼容端点的实现在 `translator_llm`，连接工具在 `translator_net`。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from .settings import (
    ENGINE_INDEX,
    ENGINE_LOCAL,
    ENGINE_OPENAI,
    ENGINE_PRESETS,
    SERVICE_ENGINES,
)
from .translator_llm import (
    BILI_STRICT_SUFFIX,
    BILI_SYSTEM_PROMPT,
    HEDGE_FRACTION,
    REPEAT_PENALTY,
    ROOMY_TOKENS,
    SENTENCE_SYSTEM,
    SENTENCE_TEMPLATE,
    SYSTEM_PROMPT,
    LLMTranslator,
    TranslatorConfig,
    TranslatorError,
    _looks_like_json_blob,
    failure_kind,
    looks_untranslated,
)
from .translator_net import (
    KEEPALIVE_EXPIRY_S,
    _http_client,
    _is_disconnect,
    _is_lan,
    _is_loopback,
)

__all__ = [
    "BILI_STRICT_SUFFIX",
    "BILI_SYSTEM_PROMPT",
    "HEDGE_FRACTION",
    "KEEPALIVE_EXPIRY_S",
    "REPEAT_PENALTY",
    "ROOMY_TOKENS",
    "SENTENCE_SYSTEM",
    "SENTENCE_TEMPLATE",
    "SYSTEM_PROMPT",
    "BackendFactory",
    "LLMTranslator",
    "MockTranslator",
    "Translator",
    "TranslatorConfig",
    "TranslatorError",
    "_http_client",
    "_is_disconnect",
    "_is_lan",
    "_is_loopback",
    "_looks_like_json_blob",
    "backend_names",
    "build_translator",
    "cli_backend_names",
    "failure_kind",
    "llm_config",
    "looks_untranslated",
    "register_backend",
    "unregister_backend",
]


@runtime_checkable
class Translator(Protocol):
    """翻译后端要实现的接口：引擎（engine.py / incr.py / cli.py）只依赖这几样。

    `LLMTranslator`（OpenAI 兼容端点，含 Index-Translate / 本地模型）与
    `MockTranslator` 都满足它。想接别的翻译服务（DeepL、Google、离线模型……）：
    写一个满足本接口的类 + 一个工厂函数，再调用 `register_backend()` 即可，
    不用改引擎、界面下拉框或命令行。
    """

    last_latency: float
    last_usage: Any
    last_window_reason: str

    def warmup(self, timeout: float = 5.0) -> float:
        """预热连接；返回耗时秒数，不可用返回负数。"""

    def close(self) -> None:
        """释放连接。"""

    def translate_window(self, sentence: str) -> tuple[str, str] | None:
        """逐句同传：翻一句，返回 (原文, 译文)；失败返回 None。"""

    def translate_batch(self, sentences: list[str]) -> list[tuple[str, str]]:
        """批量翻译，返回等长的 (原文, 译文) 列表。"""

BackendFactory = Callable[[Any], Translator]
_BACKENDS: dict[str, BackendFactory] = {}
_CLI_BACKENDS: list[str] = []


def register_backend(name: str, factory: BackendFactory, preset: dict | None = None,
                     cli: bool = True) -> None:
    """登记一个翻译后端。

    - `factory(settings)` 返回满足 `Translator` 的实例；
    - `preset`：界面下拉框与「切换预置」要用的端点预设（`label` / `base_url` / `model` /
      `api_key` / `user_agent`，可选 `bili_mode`）。给了才会出现在界面的引擎下拉框里；
    - `cli=True`：同时允许 `--engine <name>`。
    同名重复登记会覆盖前一个（测试里替换后端用）。
    """
    if not name or not name.isidentifier():
        raise ValueError(f"后端名必须是合法标识符：{name!r}")
    _BACKENDS[name] = factory
    if preset is not None:
        ENGINE_PRESETS[name] = dict(preset)
    if cli and name not in _CLI_BACKENDS:
        _CLI_BACKENDS.append(name)
    if not cli and name in _CLI_BACKENDS:
        _CLI_BACKENDS.remove(name)


def unregister_backend(name: str) -> None:
    """撤销登记（测试用）。不会动内置的几个。"""
    if name in (ENGINE_INDEX, ENGINE_OPENAI, ENGINE_LOCAL, *SERVICE_ENGINES):
        return
    _BACKENDS.pop(name, None)
    ENGINE_PRESETS.pop(name, None)
    if name in _CLI_BACKENDS:
        _CLI_BACKENDS.remove(name)


def backend_names() -> list[str]:
    """所有已登记的后端名（登记顺序）。"""
    return list(_BACKENDS)


def cli_backend_names() -> list[str]:
    """`--engine` 允许的取值。"""
    return list(_CLI_BACKENDS)


def build_translator(settings) -> Translator:
    """按 `settings.engine` 从注册表里取工厂建翻译器（一个实例 = 一条 keep-alive 连接池）。

    引擎名没登记（配置里写了已卸载的后端）时退回 Index，不让整个程序起不来。
    """
    factory = _BACKENDS.get(getattr(settings, "engine", ENGINE_INDEX)) or _BACKENDS[ENGINE_INDEX]
    return factory(settings)


def llm_config(settings) -> TranslatorConfig:
    return TranslatorConfig(
        base_url=settings.base_url,
        model=settings.model,
        api_key=settings.api_key,
        user_agent=settings.user_agent,
        source_lang=settings.source_lang,
        target_lang=settings.target_lang,
        timeout=settings.timeout_s,
        bili_mode=settings.bili_mode,
        proxy=settings.translate_proxy,
        style=getattr(settings, "active_style", ""),
    )


def _build_llm_translator(settings) -> LLMTranslator:
    cfg = llm_config(settings)
    if settings.engine == ENGINE_INDEX and getattr(settings, "mt_fallback_enabled", False):
        from .mt_fallback import FallbackTranslator  # 它继承本模块的类

        return FallbackTranslator(cfg, settings)
    return LLMTranslator(cfg)


class MockTranslator:
    """自测用：不调用网络，直接把原文加标记当作「译文」，用于验证全链路。"""

    last_latency: float
    last_usage: Any
    last_window_reason: str

    def __init__(self, config: TranslatorConfig | None = None) -> None:
        self.cfg = config or TranslatorConfig()
        self.calls = 0
        self.last_latency = 0.0
        self.last_usage = None
        self.last_window_reason = ""

    def warmup(self, timeout: float = 5.0) -> float:
        return 0.0

    def close(self) -> None:
        return None

    def translate_window(self, sentence: str):
        self.calls += 1
        time.sleep(0.01)
        self.last_latency = 0.01
        self.last_window_reason = ""
        return (sentence, f"[{self.cfg.target_lang.upper()}] {sentence}")

    def translate_batch(self, sentences: list[str]):
        self.calls += 1
        time.sleep(0.01)
        self.last_latency = 0.01
        return [(s, f"[{self.cfg.target_lang.upper()}] {s}") for s in sentences]


def _build_service_translator(settings) -> Translator:
    from .mt_services import build_service  # 它反过来用本模块的连接工具

    return build_service(settings)


# ---- 内置后端：前三个预置共用同一个 OpenAI 兼容客户端，只是端点不同 ----
register_backend(ENGINE_INDEX, _build_llm_translator)
register_backend(ENGINE_OPENAI, _build_llm_translator)
register_backend(ENGINE_LOCAL, _build_llm_translator, cli=False)   # 需要本机服务在跑
for _name in SERVICE_ENGINES:
    register_backend(_name, _build_service_translator)
