"""翻译层：把识别出来的小句翻译成目标语言。

两个端点共用一套客户端（httpx 直连 `/chat/completions` + 一条 keep-alive 池，
不做任何隐式重试）：
1. **Index-Translate（默认）**：B 站公开的免费翻译端点，模型 Index-Nailong-9B。
   它有三条实测脾气，全部由 `bili_mode` 这个开关兜住：
     * 不认 {"src","dst"} 的语义，会把两版译文分别塞进 src / dst；
     * 请求体给 {"sentences": [...]}，它就把这个结构抄成自己的输出格式。
   → 所以这条管线只发裸数组、只要译文、src 一律回退成 STT 原句。
   它只认自家 UA，别的 UA（例如 SDK 默认的那些）会被 412 挡回来。
2. **任意 OpenAI 兼容端点**（本机网关 / DeepSeek / Ollama）：标准 {"sentences"} 载荷。

三条针对实际使用调过的点：
- **批量请求**：一段里常含 2~4 个小句，逐句往返会把延迟放大数倍，一次请求翻整批。
- **关闭思考**：思考型模型默认先吐 reasoning token，2 句翻译多花 0.3~1.5 s；
  传 `reasoning_effort="none"` 后 reasoning_tokens 归零。
- **未翻译检测**：思考型模型偶尔原样回显中文。译文中文占比过高就判失败并重试。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from . import __version__, request_stats
from .i18n import tr
from .repetition import collapse, is_degenerate, squeeze_stutter
from .settings import (
    ENGINE_INDEX,
    ENGINE_LOCAL,
    ENGINE_OPENAI,
    ENGINE_PRESETS,
    LANG_NAMES,
    SERVICE_ENGINES,
)
from .zhconv import HANT, base_lang, for_translated, has_kana_or_hangul

log = logging.getLogger("translator")

SYSTEM_PROMPT = (
    "把每条{source}口语翻译成{target}并修正明显的识别错误与语病，"
    '输出等长JSON数组，每项为{"src":"修正后原文","dst":"译文"}，勿解释。'
)

BILI_SYSTEM_PROMPT = (
    "你是翻译引擎。把输入 JSON 数组里的每条{source}句子翻译成{target}，"
    "只输出等长JSON字符串数组，元素只有译文，不要原文、不要解释。"
)

# 逐句同传（散文形式，一次请求只要 1 条译文）。
# 散文形式没有"第几条"的歧义。
SENTENCE_TEMPLATE = "你的任务是翻译这句话为{target}：“{sentence}”"
SENTENCE_SYSTEM = "只输出译文本身，不要解释。"

# bili 管线重试时追加的一句（不能用 retry_reason 字段，那会把裸数组变回对象）
BILI_STRICT_SUFFIX = "上一次输出不合格：只输出与输入等长的JSON字符串数组，元素只有译文。"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

#: 思考型模型不理会「关掉思考」时，给它这么多输出额度
ROOMY_TOKENS = 2048
#: 混在正文里的思考过程（含被截断、没收尾的）
_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.S)

#: 单句时限过了这个比例还没回话，就并发补一个请求
HEDGE_FRACTION = 0.5
#: 复读重试带的惩罚；端点不认这个参数时直接用折叠后的第一次结果
REPEAT_PENALTY = 0.8


@dataclass
class TranslatorConfig:
    base_url: str = "https://index-translate.bilibili.com/v1"
    model: str = "Index-Nailong-9B"
    api_key: str = "sk-index-translate"
    api_key_env: str = "LCSAY_API_KEY"
    user_agent: str = ""
    source_lang: str = "zh"
    target_lang: str = "ja"
    temperature: float = 0.2
    timeout: float = 12.0
    reasoning_effort: str | None = "none"
    max_tokens: int = 512
    retry_on_untranslated: bool = True
    bili_mode: bool = True
    proxy: str = ""
    style: str = ""                      # 追加到系统提示词的风格行（styles.py），空 = 原样


class TranslatorError(RuntimeError):
    pass


def failure_kind(exc: BaseException) -> str:
    """一次失败归类，只用于日志：timeout / connect / http_NNN / error。"""
    import httpx

    node: BaseException | None = exc
    for _ in range(5):
        if node is None:
            break
        if isinstance(node, (httpx.TimeoutException, TimeoutError)):
            return "timeout"
        if isinstance(node, httpx.TransportError):
            return "connect"
        found = re.match(r"HTTP (\d{3})", str(node))
        if found:
            return f"http_{found.group(1)}"
        node = node.__cause__
    return "timeout" if "超过单句时限" in str(exc) else "error"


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


def _build_llm_translator(settings) -> LLMTranslator:
    cfg = TranslatorConfig(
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
    if settings.engine == ENGINE_INDEX and getattr(settings, "mt_fallback_enabled", False):
        from .mt_fallback import FallbackTranslator  # 它继承本模块的类

        return FallbackTranslator(cfg, settings)
    return LLMTranslator(cfg)


def _cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    return len(_CJK_RE.findall(text)) / len(text)


def looks_untranslated(
    source: str, translated: str, target_lang: str, source_lang: str = "zh",
) -> bool:
    """判断译文是否其实是原文回显。只有源语言与目标语言不同时才有意义。"""
    source_lang, target_lang = base_lang(source_lang), base_lang(target_lang)
    if target_lang == source_lang:
        return False
    if source_lang == "ja":
        return False  # 日文含汉字，不能用中文占比判断
    if not translated.strip():
        return True
    if translated.strip() == source.strip():
        return True
    if source_lang == "zh" and target_lang != "ja":
        return _cjk_ratio(translated) > 0.3
    return False


def _looks_like_json_blob(text: str) -> bool:
    """译文里是不是被塞了整批译文 / 整个请求体。

    bili 端点会把 [["t1","t2"]] 这种嵌套形态当一条译文回传；
    靠字面判定很难在所有目标语言下发现它，所以单独看结构。
    """
    t = (text or "").strip()
    if not t:
        return False
    if t[0] in '[{"' or t[-1] in ']}"':
        return True
    return '","' in t or "', '" in t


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


class LLMTranslator:
    def __init__(self, config: TranslatorConfig) -> None:
        api_key = (config.api_key or "").strip() or os.environ.get(config.api_key_env, "").strip()
        if not api_key:
            # Index-Translate 不校验密钥，但有些网关要求带 Authorization；给它一个占位符
            api_key = "sk-lcsay"
        self.cfg = config
        self._auth = {"Authorization": f"Bearer {api_key}"}
        # 一个实例一个连接池：预热（提前握手）、请求与 close 都用它
        self._http = _http_client(
            config.base_url, config.timeout,
            {"User-Agent": config.user_agent} if config.user_agent else None,
            proxy=config.proxy,
        )
        self.last_usage: dict | None = None
        self.last_latency: float = 0.0
        self.last_error: str = ""
        self.reconnects: int = 0
        #: 这个端点不认的参数（试出来的）；思考型模型要给足输出额度
        self._rejected: set[str] = set()
        self._roomy = False
        self._reconnect_lock = threading.Lock()
        # 上一句译文的诊断标签（见 _suspect）："" = 没跑或干净。
        # 逐句同传是 2 路并发共用同一个翻译器，原因必须**按线程**存。
        self._reason = threading.local()

    # ---------- 单句时限 ----------
    @property
    def deadline(self) -> float | None:
        """当前线程这一句最晚到什么时候（time.monotonic()）；None 表示不限。"""
        return getattr(self._reason, "deadline", None)

    @deadline.setter
    def deadline(self, value: float | None) -> None:
        self._reason.deadline = value

    # ---------- 连接复用 ----------
    @property
    def last_window_reason(self) -> str:
        return getattr(self._reason, "value", "") or ""

    @last_window_reason.setter
    def last_window_reason(self, value: str) -> None:
        self._reason.value = value or ""

    def warmup(self, timeout: float = 5.0) -> float:
        """提前握手：打一次 `GET {base_url}/models`，把 TCP+TLS 建好。

        这条请求不产生翻译 token（免费端点也不校验密钥）。实测冷启动 11.4 s、
        热连接 0.28 s，所以每次开始说话前先握手一次。失败返回 -1（只记日志）。
        """
        base = (self.cfg.base_url or "").rstrip("/")
        t0 = time.time()
        try:
            resp = self._http.get(f"{base}/models", timeout=timeout)
            resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            log.info("翻译端点预热失败（不影响使用）：%s", exc)
            return -1.0
        return time.time() - t0

    def check(self, timeout: float = 8.0) -> str:
        """状态灯用的连通检查：`GET {base_url}/models`，不带任何文本。

        有些端点没有这个路径（404 之类）：连得上就算通，真翻不出来时状态灯另有依据。
        """
        base = (self.cfg.base_url or "").rstrip("/")
        try:
            resp = self._http.get(f"{base}/models", headers=self._auth, timeout=timeout,
                                  follow_redirects=True)
        except Exception as exc:
            raise TranslatorError(tr("连不上翻译端点：{error}", error=exc)) from exc
        if resp.status_code in (401, 403):
            raise TranslatorError(tr("翻译端点拒绝了密钥（{status}）", status=resp.status_code))
        if resp.status_code >= 500:
            raise TranslatorError(tr("翻译端点出错（HTTP {status}）", status=resp.status_code))
        return tr("翻译端点连得上")

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:  # noqa: BLE001
            pass

    def _pair_is_bad(self, src: str, dst: str) -> bool:
        if looks_untranslated(src, dst, self.cfg.target_lang, self.cfg.source_lang):
            return True
        return bool(self.cfg.bili_mode and _looks_like_json_blob(dst))

    # 繁体只在本地转：提示词里一律说 Chinese，模型出简体最稳
    def _source_name(self) -> str:
        code = base_lang(self.cfg.source_lang)
        return LANG_NAMES.get(code, code)

    def _target_name(self) -> str:
        code = base_lang(self.cfg.target_lang)
        return LANG_NAMES.get(code, code)

    def _script_only(self, sentence: str) -> str | None:
        """中文简繁互换不用问模型；返回 None 表示要正常翻译。"""
        if self.cfg.style:
            return None                  # 中文→中文改语气得问模型
        source, target = self.cfg.source_lang, self.cfg.target_lang
        if (HANT not in (source, target) or base_lang(source) != "zh"
                or base_lang(target) != "zh" or has_kana_or_hangul(sentence)):
            return None
        return for_translated(sentence, target)

    def _style_suffix(self) -> str:
        return f"\n{self.cfg.style}" if self.cfg.style else ""

    def _localize(self, dst: str) -> str:
        return for_translated(dst, HANT) if self.cfg.target_lang == HANT else dst

    def _post(self, body: dict) -> dict:
        """POST `{base_url}/chat/completions`，返回解析好的 JSON。非 2xx 抛异常。"""
        url = (self.cfg.base_url or "").rstrip("/") + "/chat/completions"
        timeout = float(self.cfg.timeout)
        if self.deadline is not None:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TranslatorError("超过单句时限")
            timeout = min(timeout, left)
        self._reason.status = "none"             # 从这里起才算发出了请求
        rejected = set(self._rejected)
        while True:
            resp = self._http.post(url, json=self._adapt(body, rejected), headers=self._auth,
                                   follow_redirects=True, timeout=timeout)
            if resp.status_code not in (400, 422):
                break
            unwanted = self._unwanted(resp.text, body, rejected)
            if not unwanted:
                break
            log.info("端点不认 %s，去掉后重试", unwanted)
            rejected.add(unwanted)
        if resp.status_code < 400:
            self._rejected = rejected
        self._reason.status = str(resp.status_code)
        if resp.status_code >= 400:
            raise TranslatorError(f"HTTP {resp.status_code} - {resp.text[:300]}")
        data = resp.json()
        if not isinstance(data, dict) or not data.get("choices"):
            raise TranslatorError(f"返回里没有 choices：{resp.text[:300]}")
        return data

    @staticmethod
    def _adapt(body: dict, rejected: set[str]) -> dict:
        out = {k: v for k, v in body.items() if k not in rejected}
        if "max_tokens" in rejected:          # 新模型改叫这个名字
            out["max_completion_tokens"] = body["max_tokens"]
        return out

    @staticmethod
    def _unwanted(error: str, body: dict, rejected: set[str]) -> str:
        """400 里点了哪个可省的参数；只说「不认识 / 不支持」时先拿掉最常惹事的 reasoning_effort。

        别的 400（模型名写错之类）不重试。
        """
        if ("max_completion_tokens" in error and "max_tokens" in body
                and "max_tokens" not in rejected):
            return "max_tokens"
        for name in ("reasoning_effort", "temperature", "frequency_penalty"):
            if name in error and name in body and name not in rejected:
                return name
        vague = re.search(r"unsupported|not supported|unrecognized|unknown|extra|not permitted",
                          error, re.I)
        if vague and "reasoning_effort" in body and "reasoning_effort" not in rejected:
            return "reasoning_effort"
        return ""

    def _create(self, kwargs: dict) -> dict:
        """一次翻译请求；连接被对端踢掉就换条连接静默重来一次。

        只重试一次：真连不上（代理挂了）就该报错，别把 12 s 超时放大成 24 s。
        """
        attempts, started = 1, time.monotonic()
        self._reason.status = None
        try:
            try:
                data = self._post(kwargs)
            except Exception as exc:
                if not _is_disconnect(exc):
                    raise
                with self._reconnect_lock:
                    self.reconnects += 1
                log.info("翻译连接被对端踢掉（%s），重连重试一次", type(exc).__name__)
                attempts, started = 2, time.monotonic()
                data = self._post(kwargs)
        except Exception as exc:
            if getattr(self._reason, "status", None) == "none":
                self._reason.status = request_stats.failure(exc)
            self._count(attempts, ok=False)
            raise
        self._count(attempts, ok=True, seconds=time.monotonic() - started)
        return data

    def _count(self, attempts: int, ok: bool, seconds: float = 0.0) -> None:
        status = getattr(self._reason, "status", None)
        if status is not None:
            request_stats.record(
                request_stats.describe_endpoint(self.cfg.base_url, self.cfg.model),
                attempts, status, ok, seconds)

    def _request(self, sentences: list[str], strict: bool = False) -> list[tuple[str, str]]:
        if self.cfg.bili_mode:
            # 裸数组 + 只要译文的提示词：见模块头的实测脾气
            payload = list(sentences)
            template = BILI_SYSTEM_PROMPT
            if strict:
                template = template + BILI_STRICT_SUFFIX
        else:
            payload = {"sentences": sentences}
            if strict:
                payload["retry_reason"] = "上一轮输出没有完成翻译，请确保输出全部是目标语言译文"
            template = SYSTEM_PROMPT
        messages = [
            {"role": "system", "content": template
                .replace("{source}", self._source_name())
                .replace("{target}", self._target_name()) + self._style_suffix()},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        content = self._chat(messages)
        pairs = self._parse(content, len(sentences), sentences)
        if self.cfg.bili_mode or self.cfg.style:
            # bili 端点回的 src 是另一版译文、不是原文；带风格时模型可能把风格也写进 src。
            # 两种情况都回退成 STT 原句
            pairs = [
                (sentences[i] if i < len(sentences) else src, dst)
                for i, (src, dst) in enumerate(pairs)
            ]
        return pairs

    def _hedged(self, call: Callable[[], Any]) -> Any:
        """跑一次请求；过了时限的一半还没回话就再发一个，谁先成功用谁。

        端点变慢时单个请求会把整句时限吃光，轮不到重试。本机模型不补发：
        那只会让同一张卡更忙。
        """
        deadline = self.deadline
        if deadline is None or _is_loopback(self.cfg.base_url):
            return call()
        delay = (deadline - time.monotonic()) * HEDGE_FRACTION
        if delay <= 0:
            return call()
        results: queue.Queue = queue.Queue()
        extra = dict(getattr(self._reason, "extra", None) or {})

        def run() -> None:
            self.deadline = deadline
            self._reason.extra = extra
            try:
                results.put((True, call()))
            except Exception as exc:  # noqa: BLE001
                results.put((False, exc))

        def launch() -> None:
            threading.Thread(target=run, name="translate-req", daemon=True).start()

        launch()
        pending, hedged = 1, False
        while True:
            wait = delay if not hedged else max(0.0, deadline - time.monotonic()) + 0.5
            try:
                ok, value = results.get(timeout=wait)
            except queue.Empty:
                if hedged:
                    raise TranslatorError("超过单句时限") from TimeoutError()
                log.info("翻译 %.1f s 还没回话，补发一个请求", delay)
                launch()
                pending, hedged = pending + 1, True
                continue
            if ok:
                return value
            pending -= 1
            if not pending:
                raise value

    def _sentence_call(self, system: str, user: str, penalty: float = 0.0) -> tuple[str, str]:
        """逐句同传的一次请求，返回 (正文, finish_reason)。"""
        limit = min(self.cfg.max_tokens, max(160, len(user) * 6))
        if self._roomy:
            limit = max(self.cfg.max_tokens, ROOMY_TOKENS)

        def call() -> tuple[str, str]:
            self._reason.finish = ""
            content = self._raw_chat(system, user, raw_user=True)
            return content, getattr(self._reason, "finish", "")

        self._reason.extra = {"max_tokens": limit}
        if penalty:
            self._reason.extra["frequency_penalty"] = penalty
        try:
            return self._hedged(call)
        finally:
            self._reason.extra = None

    def _unloop(self, dst: str, sentence: str, system: str, user: str) -> str:
        """译文陷进复读：带惩罚再要一次，还不行就把循环压短。"""
        log.warning("译文复读（%d 字符，原文 %d 字符），重试", len(dst), len(sentence))
        try:
            content, _finish = self._sentence_call(system, user, REPEAT_PENALTY)
        except TranslatorError as exc:
            log.info("复读重试没成功：%s", failure_kind(exc))
        else:
            again = self._clean_text_out(content)
            if again and not is_degenerate(again, sentence):
                return again
        return collapse(dst)

    def _chat(self, messages: list[dict]) -> str:
        kwargs = {
            "model": self.cfg.model,
            "messages": messages,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
        }
        if self.cfg.reasoning_effort is not None:
            kwargs["reasoning_effort"] = self.cfg.reasoning_effort
        kwargs.update(getattr(self._reason, "extra", None) or {})
        t0 = time.time()
        try:
            resp = self._create(kwargs)
        except Exception as exc:
            self.last_error = f"翻译请求失败：{exc}"
            raise TranslatorError(self.last_error) from exc
        self.last_error = ""
        self.last_latency = time.time() - t0
        usage = resp.get("usage")
        self.last_usage = usage if isinstance(usage, dict) else None
        try:
            content = resp["choices"][0]["message"].get("content")
            self._reason.finish = str(resp["choices"][0].get("finish_reason") or "")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise TranslatorError("返回结构不是 chat.completions") from exc
        return str(content or "").strip()

    def _raw_chat(self, system: str, payload, raw_user: bool = False) -> str:
        """一次裸调用：给什么提示词、什么请求体就发什么。

        raw_user=True 时 payload 直接当 user 正文（散文形式），不再 JSON 序列化。
        """
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": payload if raw_user else json.dumps(payload, ensure_ascii=False),
            },
        ]
        return self._chat(messages)

    def _target_script_ok(self, dst: str) -> bool:
        """译文是不是跑到别的语言去了（实测有回合把上文翻成英语交回来）。"""
        tgt = (self.cfg.target_lang or "").lower()
        if tgt.startswith("zh") or tgt.startswith("ja"):
            return any("一" <= ch <= "鿿" or "぀" <= ch <= "ヿ" for ch in dst)
        if tgt.startswith("ko"):
            return any("가" <= ch <= "힣" for ch in dst)
        return True

    # 回显：模型把提示词一起抄回来了。**只记日志**，不拦（乐观输出）。
    _LEAK_RE = re.compile(r"你的任务是翻译")

    # 源=中文时目标语的字符膨胀倍数。汉字信息密度高，一个汉字常对到 3.5~4.2 个
    # 拉丁字符（实测「这句话的意思是：如果我落下一滴眼泪，能否换来一点同情？」
    # 27 字 → 103 字符，4.1 倍）。旧阈值 len*3+20 在长句上退化到 3.0 倍，正常译文
    # 被判"回声"整句丢掉 —— 长句翻不出来的真凶就是它。现在这个数只用来打标签，
    # **不影响是否发布**。
    _EXPANSION_LATIN = 5.5
    _EXPANSION_CJK = 3.0

    def _expansion_limit(self, sentence: str) -> int:
        """超过这个长度只打 'long' 标签，不拦截。"""
        tgt = (self.cfg.target_lang or "").lower().split("-")[0]
        ratio = self._EXPANSION_CJK if tgt in ("zh", "ja", "ko") else self._EXPANSION_LATIN
        return max(80, int(len(sentence) * ratio) + 20)

    def _suspect(self, dst: str, sentence: str) -> str:
        """诊断标签：'' 干净；其余**只进日志**，不影响发布。

        这是「乐观输出」的落点。上游端点有回显/跑偏的老毛病，但拿阈值去猜的代价
        是一句正常译文被整句吞掉（屏幕上什么都不剩），比偶尔发一条带瑕疵的译文
        糟糕得多。所以只诊断、不拦截。
        """
        if self._LEAK_RE.search(dst):
            return "leak"
        if looks_untranslated(sentence, dst, self.cfg.target_lang, self.cfg.source_lang):
            return "untranslated"
        if self.cfg.bili_mode and self._looks_like_collection(dst):
            return "json_blob"
        if not self._target_script_ok(dst):
            return "wrong_script"
        if len(dst) > self._expansion_limit(sentence):
            return "long"
        return ""

    @staticmethod
    def _looks_like_collection(dst: str) -> bool:
        """两端都闭合才像「整批译文/请求体」回传。

        只带一侧引号的是模型随手给整句加了引号（实测很常见），不能算回显，
        否则诊断日志全是假警报。
        """
        t = (dst or "").strip()
        if len(t) < 2:
            return False
        if (t[0] in "[{" and t[-1] in "]}") or (t[0] == '"' and t[-1] == '"'):
            return True
        return '","' in t

    def _looks_like_echo(self, dst: str, sentence: str) -> bool:
        """兼容旧调用点：只回答「形态上像不像回显」，不参与是否发布。"""
        return self._suspect(dst, sentence) in ("leak", "long")

    @staticmethod
    def _clean_text_out(text: str) -> str:
        """散文形式的返回是纯文本：剥掉可能的包裹与首行标签。"""
        t = _THINK_RE.sub("", text or "").strip()
        t = re.sub(r"^```(?:json|text)?\s*|\s*```$", "", t).strip()
        for a, b in (("【", "】"), ("「", "」"), ("“", "”"), ('"', '"'), ("'", "'")):
            if len(t) >= 2 and t.startswith(a) and t.endswith(b):
                t = t[1:-1].strip()
                break
        t = re.sub(r"^(译文|翻译|translation)\s*[:：]\s*", "", t, flags=re.I)
        return t.strip()

    def translate_window(self, sentence: str) -> tuple[str, str] | None:
        """散文形式：只翻这一句。

        返回 (原文, 译文)；只有空译文才返回 None（原因在 `last_window_reason`）。
        回声/跑偏/超长都只写进 `last_window_reason` 当诊断标签，不拦。
        """
        sentence = (sentence or "").strip()
        if not sentence:
            return None
        local = self._script_only(sentence)
        if local is not None:
            self.last_window_reason = ""
            return (sentence, local)
        system = SENTENCE_SYSTEM + self._style_suffix()
        user = SENTENCE_TEMPLATE.format(target=self._target_name(),
                                        sentence=squeeze_stutter(sentence))
        started = time.monotonic()
        try:
            content, finish = self._sentence_call(system, user)
        except TranslatorError as exc:
            self.last_window_reason = failure_kind(exc)
            log.warning("翻译请求没成功（%s，%.1f s）：%s", self.last_window_reason,
                        time.monotonic() - started, str(exc)[:200])
            return None
        dst = self._clean_text_out(content)
        if not dst and finish == "length" and not self._roomy:
            log.info("输出额度被思考过程用完了，放大后重试")
            self._roomy = True
            return self.translate_window(sentence)
        if not dst:
            self.last_window_reason = "empty"
            return None
        long = finish == "length" or len(dst) > self._expansion_limit(sentence)
        if long and is_degenerate(dst, sentence):
            dst = self._unloop(dst, sentence, system, user)
            self.last_window_reason = "repeat"
            return (sentence, self._localize(dst))
        # 乐观输出：拿到非空译文就返回。诊断标签写进 last_window_reason 给上层记日志，
        # 但**不**因此丢弃 —— 只有空译文与请求异常才算失败。
        self.last_window_reason = self._suspect(dst, sentence)
        return (sentence, self._localize(dst))

    def translate_batch(self, sentences: list[str]) -> list[tuple[str, str]]:
        """翻译一组小句，返回 [(修正后原文, 译文)]。

        谁在用：**离线批量**（WAV 文件翻译、`/translate.text` 预览）。
        谁不用：**逐句同传**（incr.py）走 `translate_window()` ——
        那边每句都是独立投递。

        修正后的原文可能与输入不同（模型顺手改掉同音错字、漏字）。
        """
        sentences = [s.strip() for s in sentences if s and s.strip()]
        if not sentences:
            return []
        local = [self._script_only(s) for s in sentences]
        if all(dst is not None for dst in local):
            return [(s, str(dst)) for s, dst in zip(sentences, local, strict=True)]

        out = self._request(sentences)

        if self.cfg.retry_on_untranslated:
            bad = [
                i for i, (src_fixed, dst) in enumerate(out)
                if self._pair_is_bad(src_fixed or sentences[i], dst)
            ]
            if bad and self.cfg.bili_mode:
                # 整批重试对这条管线等于重发同一个请求（同提示词同分布，实测同结果），
                # 单句请求它才稳定 1:1 返回，所以坏句逐句补一次。
                for idx in bad:
                    try:
                        one = self._request([sentences[idx]], strict=True)
                    except TranslatorError:
                        continue
                    if not one or not one[0][1]:
                        continue
                    cand_src, cand_dst = one[0]
                    if not self._pair_is_bad(cand_src or sentences[idx], cand_dst):
                        out[idx] = (cand_src or sentences[idx], cand_dst)
            elif bad:
                retry_src = [out[i][0] or sentences[i] for i in bad]
                try:
                    fixed = self._request(retry_src, strict=True)
                except TranslatorError:
                    fixed = []
                for pos, idx in enumerate(bad):
                    if pos >= len(fixed):
                        break
                    cand_src, cand_dst = fixed[pos]
                    if cand_dst and not looks_untranslated(
                        cand_src or retry_src[pos], cand_dst,
                        self.cfg.target_lang, self.cfg.source_lang,
                    ):
                        out[idx] = (cand_src or out[idx][0], cand_dst)
                still_bad = [
                    out[i][1] for i in bad
                    if self._pair_is_bad(out[i][0] or sentences[i], out[i][1])
                ]
                if still_bad:
                    raise TranslatorError(
                        f"{len(still_bad)} 条句子两次请求后仍未得到译文，已跳过本段")

        out = [(src, collapse(dst) if len(dst) > self._expansion_limit(said)
                and is_degenerate(dst, said) else dst)
               for (src, dst), said in zip(out, sentences, strict=False)]
        return [(src, self._localize(dst)) for src, dst in out]

    @property
    def last_reasoning_tokens(self) -> int | None:
        if not self.last_usage:
            return None
        details = self.last_usage.get("completion_tokens_details") or {}
        return details.get("reasoning_tokens")

    @staticmethod
    def _parse(content: str, expected: int, fallback: list[str]) -> list[tuple[str, str]]:
        """容错解析成 [(修正后原文, 译文)]。

        优先对象数组（能带回模型修正过的原文）；只给字符串数组时原文回退成原句。
        """

        def coerce(items) -> list[tuple[str, str]]:
            pairs: list[tuple[str, str]] = []
            for i, item in enumerate(items[:expected]):
                src = fallback[i] if i < len(fallback) else ""
                dst = ""
                if isinstance(item, dict):
                    dst = str(item.get("dst") or item.get("translation") or item.get("t") or "")
                    src = str(item.get("src") or item.get("source") or item.get("s") or src)
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    src, dst = str(item[0]), str(item[1])
                else:
                    dst = str(item)
                pairs.append((src or (fallback[i] if i < len(fallback) else ""), dst))
            while len(pairs) < expected:
                idx = len(pairs)
                pairs.append((fallback[idx] if idx < len(fallback) else "", ""))
            return pairs

        text = content.strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                # 模型把输入结构抄成输出时（bili 端点常干这事），多认一层包装
                for key in ("sentences", "translations", "data", "result"):
                    if isinstance(data.get(key), list):
                        data = data[key]
                        break
            if isinstance(data, list):
                return coerce(data)
        except json.JSONDecodeError:
            pass
        match = re.search(r"\[.*\]", text, re.S)
        if match:
            try:
                data = json.loads(match.group(0))
                if isinstance(data, list):
                    return coerce(data)
            except json.JSONDecodeError:
                pass
        lines = [ln.strip("-* \t\"',") for ln in text.splitlines() if ln.strip()]
        pairs = []
        for i in range(expected):
            src = fallback[i] if i < len(fallback) else ""
            pairs.append((src, lines[i] if i < len(lines) else ""))
        return pairs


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
