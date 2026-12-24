"""机器翻译服务：DeepL、Google Cloud Translation 与微软翻译（官方接口，用户自己填密钥），
外加几个免密钥的公开接口（非官方，随时可能失效，主要当备用）。

都实现 `translator.Translator`，由 `translator.py` 末尾登记进后端表。

和大模型那条路的不同：

- 源语言会被服务当真。`auto` 时不发源语言，让对方自己判断。
- 繁体和大模型那条路一致：向服务要简体，在本地转台湾正体；中文简繁互换不发请求。
- 密钥一律放请求头（放 URL 里会跟着异常信息进日志），错误文案里再抹一遍。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, ClassVar

from . import request_stats
from .i18n import tr
from .settings import (
    ENGINE_BING,
    ENGINE_DEEPL,
    ENGINE_EDGE,
    ENGINE_GOOGLE,
    ENGINE_GTX,
    ENGINE_MICROSOFT,
    ENGINE_VOLC,
)
from .translator import KEEPALIVE_EXPIRY_S, TranslatorError, _http_client, _is_disconnect
from .translator_llm import EndpointDown
from .translator_net import PortWatch
from .zhconv import HANT, base_lang, for_translated, has_kana_or_hangul

log = logging.getLogger("translator")

DEEPL_PRO_URL = "https://api.deepl.com"
DEEPL_FREE_URL = "https://api-free.deepl.com"
GOOGLE_URL = "https://translation.googleapis.com/language/translate/v2"
MICROSOFT_URL = "https://api.cognitive.microsofttranslator.com"


class ServiceTranslator:
    """各家共用的部分：连接池、单句时限、断线重试一次、繁体处理。"""

    attempts: ClassVar[int] = 2                   # 一个请求最多发几次
    retry_status: ClassVar[tuple[int, ...]] = ()  # 这些状态码也当场重发
    keepalive_s: ClassVar[float] = KEEPALIVE_EXPIRY_S

    label = ""
    needs_key: ClassVar[bool] = True
    stat_id: ClassVar[str] = ""                 # 统计里的名字；空 = label 的小写

    def __init__(self, api_key: str, source_lang: str, target_lang: str,
                 timeout: float = 12.0, proxy: str = "", base_url: str = "") -> None:
        self.api_key = (api_key or "").strip()
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.timeout = float(timeout)
        self.base_url = base_url.rstrip("/")
        self._http = _http_client(self.base_url, self.timeout, proxy=proxy,
                                  keepalive=self.keepalive_s)
        self._port = PortWatch(self.base_url, proxy)
        self.last_latency = 0.0
        self.last_usage: Any = None
        self.last_error = ""
        self.reconnects = 0
        self._local = threading.local()          # 两个翻译线程共用一个实例

    # ---------- Translator 协议里按线程存的两项 ----------
    @property
    def deadline(self) -> float | None:
        return getattr(self._local, "deadline", None)

    @deadline.setter
    def deadline(self, value: float | None) -> None:
        self._local.deadline = value

    @property
    def last_window_reason(self) -> str:
        return getattr(self._local, "reason", "")

    @last_window_reason.setter
    def last_window_reason(self, value: str) -> None:
        self._local.reason = value or ""

    # ---------- 请求 ----------
    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _explain(self, status: int, message: str) -> str:
        raise NotImplementedError

    def _send(self, method: str, url: str, timeout: float | None = None,
              counted: bool | None = None, shape: type = dict, **kwargs: Any) -> Any:
        if self.needs_key and not self.api_key:
            raise TranslatorError(tr("还没填写 {name} 的 API Key", name=self.label))
        limit = self.timeout if timeout is None else timeout
        if self.deadline is not None:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TranslatorError("超过单句时限")
            limit = min(limit, left)
        down = self._port.down()
        if down:
            raise EndpointDown(self._scrub(f"翻译请求失败：{down}"))
        # 只数翻译请求（默认按 POST 认）；连通检查不算
        counted = method == "POST" if counted is None else counted
        for attempt in range(self.attempts):
            started = time.monotonic()
            try:
                resp = self._http.request(method, url, headers=self._headers(),
                                          timeout=limit, follow_redirects=not self.needs_key,
                                          **kwargs)
                if resp.status_code not in self.retry_status or attempt == self.attempts - 1:
                    break
            except Exception as exc:
                why = self._port.refused(exc)
                if attempt or why or not _is_disconnect(exc):
                    if counted:
                        self._count(attempt + 1, request_stats.failure(exc), ok=False)
                    if why:
                        raise EndpointDown(self._scrub(f"翻译请求失败：{why}")) from exc
                    raise TranslatorError(self._scrub(f"翻译请求失败：{exc}")) from exc
                self.reconnects += 1
        seconds = time.monotonic() - started
        if resp.status_code >= 400:
            if counted:
                self._count(attempt + 1, str(resp.status_code), ok=False)
            raise TranslatorError(self._scrub(
                self._explain(resp.status_code, _error_message(resp))))
        try:
            data = resp.json()
        except ValueError as exc:
            if counted:
                self._count(attempt + 1, str(resp.status_code), ok=False)
            raise TranslatorError(tr("{name} 返回的不是 JSON", name=self.label)) from exc
        if not isinstance(data, shape):
            if counted:
                self._count(attempt + 1, str(resp.status_code), ok=False)
            raise TranslatorError(tr("{name} 返回的结构不认识", name=self.label))
        if counted:
            self._count(attempt + 1, str(resp.status_code), ok=True, seconds=seconds)
        return data

    def _count(self, attempts: int, status: str, ok: bool, seconds: float = 0.0) -> None:
        request_stats.record((self.stat_id or self.label.lower(), "", "builtin"),
                             attempts, status, ok, seconds)

    def _scrub(self, text: str) -> str:
        return text.replace(self.api_key, "***") if self.api_key else text

    def _translate(self, texts: list[str]) -> list[str]:
        raise NotImplementedError

    # ---------- 对外 ----------
    def check(self, timeout: float = 8.0) -> str:
        """连通与密钥检查（不带任何文本、不消耗字符）。成功返回一句说明。"""
        raise NotImplementedError

    def warmup(self, timeout: float = 5.0) -> float:
        t0 = time.time()
        try:
            self.check(timeout)
        except TranslatorError as exc:
            self.last_error = str(exc)
            log.info("翻译服务预热失败（不影响使用）：%s", exc)
            return -1.0
        self.last_error = ""
        return time.time() - t0

    def preconnect(self) -> None:
        """有人开口了：需要提前握手的引擎在这里做。"""

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:                        # noqa: BLE001
            pass

    def _script_only(self, sentence: str) -> str | None:
        """中文简繁互换不用问服务；返回 None 表示要正常翻译。"""
        source, target = self.source_lang, self.target_lang
        if (HANT not in (source, target) or base_lang(source) != "zh"
                or base_lang(target) != "zh" or has_kana_or_hangul(sentence)):
            return None
        return for_translated(sentence, target)

    def _localize(self, text: str) -> str:
        return for_translated(text, HANT) if self.target_lang == HANT else text

    def _run(self, sentences: list[str]) -> list[str]:
        t0 = time.time()
        try:
            out = self._translate(sentences)
        except TranslatorError as exc:
            self.last_error = str(exc)
            raise
        if len(out) != len(sentences):
            raise TranslatorError(tr("{name} 返回的结构不认识", name=self.label))
        self.last_latency = time.time() - t0
        self.last_error = ""
        return [self._localize(text.strip()) for text in out]

    def translate_window(self, sentence: str) -> tuple[str, str] | None:
        sentence = (sentence or "").strip()
        if not sentence:
            return None
        self.last_window_reason = ""
        local = self._script_only(sentence)
        if local is not None:
            return (sentence, local)
        try:
            dst = self._run([sentence])[0]
        except TranslatorError as exc:
            self.last_window_reason = "error"
            log.warning("%s", exc)
            return None
        if not dst:
            self.last_window_reason = "empty"
            return None
        return (sentence, dst)

    def translate_batch(self, sentences: list[str]) -> list[tuple[str, str]]:
        sentences = [s.strip() for s in sentences if s and s.strip()]
        if not sentences:
            return []
        local = [self._script_only(s) for s in sentences]
        if all(item is not None for item in local):
            return [(s, str(d)) for s, d in zip(sentences, local, strict=True)]
        return list(zip(sentences, self._run(sentences), strict=True))


def _error_message(resp: Any) -> str:
    """两家的错误体：DeepL `{"message": …}`，Google `{"error": {"message": …}}`。"""
    try:
        data = resp.json()
        error = data.get("error") if isinstance(data.get("error"), dict) else data
        message = str(error.get("message") or "")
    except (ValueError, AttributeError):
        message = ""
    return (message or str(resp.text or ""))[:200]


class DeepLTranslator(ServiceTranslator):
    label = "DeepL"
    #: 目标语言里写法和我们代码不一样的几个；其余直接转大写，不支持的由 DeepL 报错
    _TARGETS: ClassVar[dict[str, str]] = {
        "en": "EN-US", "pt": "PT-BR", "zh": "ZH-HANS", HANT: "ZH-HANS"}

    def __init__(self, api_key: str, source_lang: str, target_lang: str,
                 timeout: float = 12.0, proxy: str = "") -> None:
        # 免费版密钥以 :fx 结尾，走另一个域名
        free = (api_key or "").strip().endswith(":fx")
        super().__init__(api_key, source_lang, target_lang, timeout, proxy,
                         DEEPL_FREE_URL if free else DEEPL_PRO_URL)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"DeepL-Auth-Key {self.api_key}"}

    def _explain(self, status: int, message: str) -> str:
        if status == 403:
            return tr("DeepL 密钥无效（403）")
        if status == 456:
            return tr("DeepL 本期字符额度已用完（456）")
        if status in (429, 529):
            return tr("DeepL 限流了（{status}），稍后再试", status=status)
        # 支持哪些语言以服务端为准（它在加语言），不在本地写死清单
        if status == 400 and "_lang" in message:
            return tr("DeepL 不支持当前的语言组合（{source} → {target}）：{message}",
                      source=self.source_lang, target=self.target_lang, message=message)
        return f"DeepL HTTP {status} - {message}"

    def target_code(self) -> str:
        return self._TARGETS.get(self.target_lang, self.target_lang.upper())

    def source_code(self) -> str:
        return ""                # 原文是什么语言让服务自己认：说的话经常换语言

    def _translate(self, texts: list[str]) -> list[str]:
        body: dict[str, Any] = {"text": texts, "target_lang": self.target_code()}
        if self.source_code():
            body["source_lang"] = self.source_code()
        data = self._send("POST", f"{self.base_url}/v2/translate", json=body)
        return [str(item.get("text") or "") for item in data.get("translations") or []]

    def check(self, timeout: float = 8.0) -> str:
        data = self._send("GET", f"{self.base_url}/v2/usage", timeout=timeout)
        return tr("DeepL 可用 · 本期已用 {used} / {limit} 字符",
                  used=data.get("character_count", "?"),
                  limit=data.get("character_limit", "?"))


class GoogleTranslator(ServiceTranslator):
    label = "Google"
    _CODES: ClassVar[dict[str, str]] = {"zh": "zh-CN", HANT: "zh-TW"}

    def __init__(self, api_key: str, source_lang: str, target_lang: str,
                 timeout: float = 12.0, proxy: str = "") -> None:
        super().__init__(api_key, source_lang, target_lang, timeout, proxy, GOOGLE_URL)

    def _headers(self) -> dict[str, str]:
        return {"X-goog-api-key": self.api_key}

    def _explain(self, status: int, message: str) -> str:
        if status == 429:
            return tr("Google 限流或额度用完（429）：{message}", message=message)
        if status in (400, 401, 403):
            return tr("Google 拒绝了请求（{status}），检查密钥与额度：{message}",
                      status=status, message=message)
        return f"Google HTTP {status} - {message}"

    def target_code(self) -> str:
        # 繁体也向它要简体，在本地转（见模块头）
        return "zh-CN" if self.target_lang == HANT else self._CODES.get(
            self.target_lang, self.target_lang)

    def source_code(self) -> str:
        return ""

    def _translate(self, texts: list[str]) -> list[str]:
        body: dict[str, Any] = {"q": texts, "target": self.target_code(), "format": "text"}
        if self.source_code():
            body["source"] = self.source_code()
        data = self._send("POST", self.base_url, json=body)
        items = (data.get("data") or {}).get("translations") or []
        return [str(item.get("translatedText") or "") for item in items]

    def check(self, timeout: float = 8.0) -> str:
        self._send("GET", f"{self.base_url}/languages", timeout=timeout)
        return tr("Google 翻译可用")


class FreeTranslator(ServiceTranslator):
    """免密钥公开接口的公共部分。语言代码各家只差几个。"""

    needs_key = False
    _CODES: ClassVar[dict[str, str]] = {}
    _AUTO: ClassVar[str] = "auto"

    def __init__(self, api_key: str, source_lang: str, target_lang: str,
                 timeout: float = 12.0, proxy: str = "", url: str = "") -> None:
        super().__init__("", source_lang, target_lang, timeout, proxy, url or self.url)

    url: ClassVar[str] = ""

    def _headers(self) -> dict[str, str]:
        return {}

    def _explain(self, status: int, message: str) -> str:
        if status == 429:
            return tr("{name} 限流了（{status}），稍后再试", name=self.label, status=status)
        return f"{self.label} HTTP {status}"       # 错误页是整页网页，不往提示里塞

    def _code(self, lang: str) -> str:
        return self._CODES.get(lang, lang)

    def target_code(self) -> str:
        return self._code(self.target_lang)

    def source_code(self) -> str:
        return self._AUTO

    def _bad_shape(self) -> TranslatorError:
        return TranslatorError(tr("{name} 返回的结构不认识", name=self.label))

    def check(self, timeout: float = 8.0) -> str:
        """这些接口没有单独的连通检查：翻一个固定的单词（不是用户的话）。"""
        deadline, self.deadline = self.deadline, time.monotonic() + timeout
        try:
            self._translate(["hello"], counted=False)
        finally:
            self.deadline = deadline
        return tr("{name} 可用", name=self.label)

    def _translate(self, texts: list[str], counted: bool = True) -> list[str]:
        raise NotImplementedError


#: 微软两个接口的代码写法
_MS_CODES = {"zh": "zh-Hans", HANT: "zh-Hans", "no": "nb", "tl": "fil", "sr": "sr-Cyrl",
             "mn": "mn-Cyrl"}


class MicrosoftTranslator(ServiceTranslator):
    """Azure AI Translator v3。全局资源只要密钥，区域资源还要带上区域。"""

    label = "Microsoft"

    def __init__(self, api_key: str, source_lang: str, target_lang: str,
                 timeout: float = 12.0, proxy: str = "", region: str = "") -> None:
        super().__init__(api_key, source_lang, target_lang, timeout, proxy, MICROSOFT_URL)
        self.region = region.strip().lower().replace(" ", "")

    def _headers(self) -> dict[str, str]:
        headers = {"Ocp-Apim-Subscription-Key": self.api_key}
        if self.region:
            headers["Ocp-Apim-Subscription-Region"] = self.region
        return headers

    def _explain(self, status: int, message: str) -> str:
        if status == 401:
            return tr("微软翻译拒绝了密钥（401）：检查密钥，以及「区域」有没有填对")
        if status == 403:
            return tr("微软翻译没有权限，或免费额度用完了（403）")
        if status == 429:
            return tr("微软翻译限流了（429），稍后再试")
        return f"Microsoft HTTP {status} - {message}"

    def target_code(self) -> str:
        return _MS_CODES.get(self.target_lang, self.target_lang)

    def source_code(self) -> str:
        return ""

    def _translate(self, texts: list[str], counted: bool = True,
                   timeout: float | None = None) -> list[str]:
        data = self._send("POST", f"{self.base_url}/translate", timeout=timeout, shape=list,
                          counted=counted, json=[{"Text": text} for text in texts],
                          params={"api-version": "3.0", "to": self.target_code()})
        try:
            return [str(item["translations"][0]["text"]) for item in data]
        except (KeyError, IndexError, TypeError) as exc:
            raise TranslatorError(tr("{name} 返回的结构不认识", name=self.label)) from exc

    def check(self, timeout: float = 8.0) -> str:
        # 它的语言列表不验密钥，只能真翻一个词
        self._translate(["OK"], counted=False, timeout=timeout)
        return tr("微软翻译可用")


class EdgeTranslator(FreeTranslator):
    label = "Edge"
    url = "https://edge.microsoft.com/translate/translatetext"
    _CODES: ClassVar[dict[str, str]] = _MS_CODES
    _AUTO = ""

    def _translate(self, texts: list[str], counted: bool = True) -> list[str]:
        data = self._send("POST", self.base_url, counted=counted, shape=list, json=texts,
                          params={"from": self.source_code(), "to": self.target_code(),
                                  "isEnterpriseClient": "false"})
        try:
            return [str(item["translations"][0]["text"]) for item in data]
        except (KeyError, IndexError, TypeError) as exc:
            raise self._bad_shape() from exc


class VolcTranslator(FreeTranslator):
    """火山翻译浏览器插件用的接口。偶尔随机回 500，当场重发就好。

    不认识的目标语言它不报错、原样返回原文，所以支持哪些要在这边拦。
    """

    label = "Volcengine"
    stat_id = "volc"
    url = "https://translate.volcengine.com/crx/translate/v1/"
    attempts = 3
    retry_status = (500,)
    keepalive_s = 90.0                      # 实测空闲 90 秒连接还在，150 秒已断
    #: 空闲超过这么久，开口时先握手
    IDLE_RECONNECT_S = 60.0
    _CODES: ClassVar[dict[str, str]] = {HANT: "zh", "fil": "tl"}
    _SUPPORTED: ClassVar[frozenset[str]] = frozenset("""
        ab af am ar ay az ba bg bi bn bs ca cs cv cy da de ee el en eo es et fa fi fj fr gl gu ha
        he hi ho hr ht hu hy id ig it iu ja ka kg ki kj kl km kn ko lg ln lo lt lu lv mh mk ml mn
        mr ms my nb nd ng nl no nr ny om os pa pl pt qu ro ru sg sk sl sm sn so sq sr ss st sv sw
        ta te th ti tk tl tn to tr ts tt tw ty uk ur vi wo xh yo zh zu""".split())  # noqa: SIM905

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._used = float("-inf")

    def _translate(self, texts: list[str], counted: bool = True) -> list[str]:
        target, source = self.target_code(), self.source_code()
        if target not in self._SUPPORTED:
            raise TranslatorError(tr("{name} 不支持这个目标语言：{lang}",
                                     name=self.label, lang=self.target_lang))
        out = []
        for text in texts:
            body = {"text": text, "target_language": target}
            if source in self._SUPPORTED:               # auto 不发，让它自己认
                body["source_language"] = source
            self._used = time.monotonic()
            data = self._send("POST", self.base_url, counted=counted, json=body)
            if not isinstance(data.get("translation"), str):
                raise self._bad_shape()
            out.append(data["translation"])
        return out

    def preconnect(self) -> None:
        now = time.monotonic()
        if now - self._used < self.IDLE_RECONNECT_S:
            return
        self._used = now                                # 半句一直在来，只发一次

        def ping() -> None:
            try:
                self.check(5.0)
            except TranslatorError as exc:
                log.debug("提前握手没成功：%s", exc)

        threading.Thread(target=ping, name="mt-preconnect", daemon=True).start()


class GtxTranslator(FreeTranslator):
    label = "Google gtx"
    stat_id = "gtx"
    url = "https://translate.googleapis.com/translate_a/single"
    _CODES: ClassVar[dict[str, str]] = {"zh": "zh-CN", HANT: "zh-CN", "fil": "tl", "nb": "no"}

    def _translate(self, texts: list[str], counted: bool = True) -> list[str]:
        out = []
        for text in texts:
            data = self._send("GET", self.base_url, counted=counted, shape=list,
                              params={"client": "gtx", "sl": self.source_code(),
                                      "tl": self.target_code(), "dt": "t", "q": text})
            try:
                out.append("".join(str(part[0]) for part in data[0] if part[0]))
            except (KeyError, IndexError, TypeError) as exc:
                raise self._bad_shape() from exc
        return out


class BingTranslator(FreeTranslator):
    """要先打开一次翻译网页拿令牌（一小时有效），比别家慢。"""

    label = "Bing"
    url = "https://www.bing.com/translator"
    _CODES: ClassVar[dict[str, str]] = _MS_CODES
    _AUTO = "auto-detect"
    TOKEN_TTL_S = 3000.0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._token: tuple[float, str, dict[str, str], dict[str, str]] | None = None

    def _session(self) -> tuple[str, dict[str, str], dict[str, str]]:
        """(接口地址, 查询参数, 表单里的令牌)。"""
        if self._token is not None and time.monotonic() < self._token[0]:
            return self._token[1], self._token[2], self._token[3]
        limit = self.timeout
        if self.deadline is not None:
            limit = max(0.1, min(limit, self.deadline - time.monotonic()))
        try:
            page = self._http.get(self.base_url, timeout=limit, follow_redirects=True)
        except Exception as exc:
            raise TranslatorError(f"翻译请求失败：{exc}") from exc
        ig = re.search(r'IG:"([^"]+)"', page.text)
        token = re.search(r'params_AbusePreventionHelper\s*=\s*\[(\d+),"([^"]+)"', page.text)
        if page.status_code >= 400 or not ig or not token:
            raise self._bad_shape()
        iid = re.search(r'data-iid="([^"]+)"', page.text)
        url = str(page.url.copy_with(path="/ttranslatev3", query=None))   # 国内会跳到 cn.bing
        params = {"isVertical": "1", "IG": ig[1],
                  "IID": (iid[1] if iid else "translator.5023") + ".1"}
        form = {"key": token[1], "token": token[2]}
        self._token = (time.monotonic() + self.TOKEN_TTL_S, url, params, form)
        return url, params, form

    def _translate(self, texts: list[str], counted: bool = True) -> list[str]:
        out = []
        for text in texts:
            url, params, form = self._session()
            try:
                data = self._send("POST", url, counted=counted, shape=list, params=params,
                                  data={"fromLang": self.source_code(), "to": self.target_code(),
                                        "text": text, **form})
                out.append(str(data[0]["translations"][0]["text"]))
            except (KeyError, IndexError, TypeError) as exc:
                self._token = None
                raise self._bad_shape() from exc
            except TranslatorError:
                self._token = None                  # 令牌可能过期或被要求验证：下次重拿
                raise
        return out


#: 引擎 → (类, 设置里存密钥的字段；免密钥的是空串)
_SERVICES: dict[str, tuple[type[ServiceTranslator], str]] = {
    ENGINE_DEEPL: (DeepLTranslator, "deepl_api_key"),
    ENGINE_GOOGLE: (GoogleTranslator, "google_api_key"),
    ENGINE_MICROSOFT: (MicrosoftTranslator, "microsoft_api_key"),
    ENGINE_EDGE: (EdgeTranslator, ""),
    ENGINE_VOLC: (VolcTranslator, ""),
    ENGINE_GTX: (GtxTranslator, ""),
    ENGINE_BING: (BingTranslator, ""),
}


def build_service(settings: Any) -> ServiceTranslator:
    cls, key = _SERVICES[settings.engine]
    secret = getattr(settings, key, "") if key else ""
    more = {"region": settings.microsoft_region} if cls is MicrosoftTranslator else {}
    return cls(secret, settings.source_lang, settings.target_lang,
               timeout=settings.timeout_s, proxy=settings.translate_proxy, **more)
