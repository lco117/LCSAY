"""自备密钥的云端识别。流式骨架沿用 `edge_asr.EdgeStream`，这里只管各家的协议：

- `ApiASR`：OpenAI 兼容的 `POST /audio/transcriptions`。说完一句才上传，说话途中不出字。
- `QwenCloudASR`：阿里云百炼 Qwen3-ASR 实时版，边说边出字。
- `FunCloudASR`：阿里云百炼 Fun-ASR / Qwen-Audio 实时版，边说边出字。

密钥、地址、模型每次建连接时现读设置：改完下一句就生效，不用重新加载。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import threading
import time
import uuid
import wave
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import wait as wait_futures
from dataclasses import replace
from typing import Any
from urllib.parse import quote

import numpy as np

from . import providers
from .asr import AsrResult
from .edge_asr import (
    FRAME_BYTES,
    TICKS_PER_S,
    EdgeASR,
    EdgeConnection,
    EdgeStream,
    Refused,
    WebSocket,
    pcm16,
)
from .i18n import tr
from .settings import parse_hotwords
from .translator_net import _http_client, _is_lan, _is_loopback
from .vad import SAMPLE_RATE
from .zhconv import base_lang

log = logging.getLogger("cloud_asr")

Event = tuple[str, dict]

ALI_HOSTS = {"cn": "dashscope.aliyuncs.com", "intl": "dashscope-intl.aliyuncs.com"}
QWEN_MODEL = "qwen3-asr-flash-realtime"
FUN_MODELS = ("fun-asr-realtime", "qwen-audio-3.1-asr-flash-streaming")

#: 官方文档列出的语言；不在里面的不指定，让它自己判断
QWEN_LANGS = frozenset((
    "zh", "yue", "en", "ja", "de", "ko", "ru", "fr", "pt", "ar", "it", "es", "hi", "id", "th",
    "tr", "uk", "vi", "cs", "da", "fil", "fi", "is", "ms", "no", "pl", "sv"))
FUN_LANGS = frozenset((
    "zh", "en", "ja", "ko", "vi", "th", "id", "ms", "tl", "hi", "ar", "fr", "de", "es", "pt",
    "ru", "it", "nl", "sv", "da", "fi", "no", "el", "pl", "cs", "hu", "ro", "bg", "hr", "sk"))

#: 一直不停顿时，攒到这么长就先传一段
UPLOAD_MAX_S = 30.0
UPLOAD_TIMEOUT_S = 15.0
#: 连都连不上时早点放弃，松开说话键的人在等
UPLOAD_CONNECT_S = 5.0
UPLOAD_MIN_S = 0.1
#: 扬声器通道至少停顿这么久才算一句：每句都单独传一次，有的服务商（Groq）一次最少按
#: 10 秒收费，切得太碎白花钱
UPLOAD_SPEAKER_SILENCE_MS = 500.0
#: 找断点时往回看多久
CUT_BACK_S = 3.0
HOTWORD_WEIGHT = 4


def _ticks(seconds: float) -> int:
    return round(seconds * TICKS_PER_S)


def partial_event(text: str) -> Event:
    return "speech.hypothesis", {"Text": text}


def final_event(text: str, start_s: float | None = None, end_s: float | None = None) -> Event:
    data: dict[str, Any] = {"RecognitionStatus": "Success", "DisplayText": text}
    if start_s is not None and end_s is not None:
        data |= {"Offset": _ticks(start_s), "Duration": _ticks(max(0.0, end_s - start_s))}
    return "speech.phrase", data


TURN_END: Event = ("turn.end", {})


def checked_key(key: str) -> str:
    key = (key or "").strip()
    if not key:
        raise Refused(tr("还没填写 API Key"))
    if not key.isascii():
        raise Refused(tr("API Key 里有多余的字符，重新复制一次"))
    return key


# ---------------------------------------------------------------- 整句上传
def wav_bytes(pcm: np.ndarray) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SAMPLE_RATE)
        f.writeframes(pcm16(pcm))
    return out.getvalue()


def quiet_cut(pcm: np.ndarray) -> int:
    """末尾几秒里最安静的地方，切在那里不容易切断字。"""
    step = SAMPLE_RATE // 10
    start = max(step, pcm.size - int(CUT_BACK_S * SAMPLE_RATE))
    spots = range(start, pcm.size - step + 1, step)
    if not spots:
        return pcm.size
    return min(spots, key=lambda i: float(np.mean(pcm[i:i + step] ** 2))) + step // 2


class Uploader:
    """`POST {地址}/audio/transcriptions`。几个线程共用一个连接池。"""

    def __init__(self, settings: Callable[[], Any]) -> None:
        self._settings = settings
        self._http: Any = None
        self._http_key: tuple[str, str] = ("", "")
        self._lock = threading.Lock()
        #: 这家不认语言提示（试出来的）；换了地址或模型重新试
        self._no_language: set[tuple[str, str]] = set()

    def _config(self) -> tuple[str, str, str]:
        s = self._settings()
        base = str(s.asr_api_url or "").strip().rstrip("/")
        model = str(s.asr_api_model or "").strip()
        if not base:
            raise Refused(tr("还没填写接口地址"))
        if not base.startswith(("http://", "https://")):
            raise Refused(tr("接口地址要以 http:// 或 https:// 开头"))
        if not model:
            raise Refused(tr("还没填写模型名"))
        local = _is_loopback(base) or _is_lan(base)
        key = str(s.asr_api_key or "").strip()
        return base, model, key if local and not key else checked_key(key)

    def _client(self, base: str) -> Any:
        import httpx

        proxy = str(self._settings().asr_proxy or "")
        with self._lock:
            if self._http is None or self._http_key != (base, proxy):
                # 旧的不当场关：可能还有一句正在用它传
                self._http = _http_client(base, UPLOAD_TIMEOUT_S, proxy=proxy)
                self._http.timeout = httpx.Timeout(UPLOAD_TIMEOUT_S, connect=UPLOAD_CONNECT_S)
                self._http_key = (base, proxy)
            return self._http

    def check(self) -> None:
        """连一次、验一下密钥，不传声音。没有 /models 的地址连得上就算通。"""
        base, _model, key = self._config()
        resp = self._client(base).get(f"{base}/models", headers=self._auth(key))
        if resp.status_code in (401, 402, 403):
            raise Refused(providers.explain(
                resp.status_code, providers.error_detail(resp.text), key))

    @staticmethod
    def _auth(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"} if key else {}

    def __call__(self, pcm: np.ndarray, language: str) -> str:
        base, model, key = self._config()
        where = (base, model)
        fields: dict[str, Any] = {"model": model}
        silicon = providers.host_of(base).endswith("siliconflow.cn")
        if not silicon:                          # 它的文档里只有 file 和 model 两项
            fields["response_format"] = "json"
        # gpt-transcribe 可以给几种语言，表单里要写成数组；别的模型只收一种
        hint = "languages[]" if model == "gpt-transcribe" else "language"
        if language and not silicon and where not in self._no_language:
            fields[hint] = [language] if hint == "languages[]" else language
        audio = wav_bytes(pcm)
        while True:
            resp = self._client(base).post(
                f"{base}/audio/transcriptions", headers=self._auth(key), data=fields,
                files={"file": ("speech.wav", audio, "audio/wav")})
            if resp.status_code in (400, 422) and hint in fields and "language" in resp.text:
                log.info("这个接口不认语言提示，去掉后重试")
                self._no_language.add(where)
                del fields[hint]
                continue
            break
        if resp.status_code >= 400:
            text = providers.explain(resp.status_code, providers.error_detail(resp.text), key)
            if resp.status_code < 500 and resp.status_code not in (408, 429):
                raise Refused(text)
            raise ConnectionError(text)
        try:
            data = resp.json()
        except ValueError as exc:
            raise Refused(tr("返回的不是识别结果，检查接口地址")) from exc
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise Refused(tr("返回的不是识别结果，检查接口地址"))
        return data["text"].strip()

    def close(self) -> None:
        with self._lock:
            http, self._http = self._http, None
        if http is not None:
            http.close()


class UploadConnection(EdgeConnection):
    """看着像一条流式连接，其实攒着：一轮说完才传，太长就分段先传。"""

    complete = True

    def __init__(self, language: str, upload: Callable[[np.ndarray, str], str]) -> None:
        self._language, self._upload = language, upload
        self._parts: list[np.ndarray] = []
        self._size = self._sent = 0
        self._jobs: list[tuple[Future[str], float, float]] = []
        self._ended = False

    @property
    def opened_at(self) -> float:               # type: ignore[override]
        return time.monotonic()                 # 没有真的连接，不会过期

    @property
    def reusable(self) -> bool:                 # type: ignore[override]
        return not self._jobs and not self._ended

    def begin_turn(self) -> None:
        self._parts, self._size, self._sent = [], 0, 0
        self._jobs, self._ended = [], False

    def send(self, pcm_bytes: bytes) -> None:
        piece = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32767.0
        self._parts.append(piece)
        self._size += piece.size
        while self._size >= UPLOAD_MAX_S * SAMPLE_RATE:
            pcm = np.concatenate(self._parts)
            head = pcm[:int(UPLOAD_MAX_S * SAMPLE_RATE)]
            cut = quiet_cut(head)
            self._submit(pcm[:cut])
            self._parts, self._size = [pcm[cut:]], pcm.size - cut

    def end_turn(self) -> None:
        if self._size >= UPLOAD_MIN_S * SAMPLE_RATE:
            self._submit(np.concatenate(self._parts))
        self._parts, self._size, self._ended = [], 0, True

    def _submit(self, pcm: np.ndarray) -> None:
        job: Future[str] = Future()

        def work() -> None:
            try:
                job.set_result(self._upload(pcm, self._language))
            except Exception as exc:  # noqa: BLE001
                job.set_exception(exc)

        start = self._sent / SAMPLE_RATE
        self._sent += pcm.size
        self._jobs.append((job, start, self._sent / SAMPLE_RATE))
        threading.Thread(target=work, name="asr-upload", daemon=True).start()

    def events(self, timeout: float) -> list[Event]:
        out: list[Event] = []
        while self._jobs:                       # 按说话顺序交，前一段没回来就等着
            job, start, end = self._jobs[0]
            if not job.done() and timeout > 0:
                wait_futures([job], timeout)
                timeout = 0.0
            if not job.done():
                return out
            if out and job.exception() is not None:
                return out                      # 先把前面认出来的交出去，下一次再报错
            text = job.result()
            self._jobs.pop(0)
            out.append(final_event(text, start, end))
        if self._ended:
            self._ended = False
            out.append(TURN_END)
        return out

    def alive(self) -> bool:
        return True

    def close(self) -> None:
        self._jobs, self._parts = [], []


# ---------------------------------------------------------------- 阿里云：公共部分
class AliConnection(EdgeConnection):
    complete = True

    def __init__(self, url: str, key: str, connect: Callable[..., Any]) -> None:
        t0 = time.monotonic()
        try:
            self.ws = connect(url, {"Authorization": f"Bearer {checked_key(key)}"})
        except Refused as exc:
            text = str(exc)
            raise Refused(tr("密钥不对，或没有权限（{status}）",
                             status=401 if " 401" in text else 403)
                          if " 401" in text or " 403" in text else text) from exc
        self.opened_at = time.monotonic()
        self.connect_ms = (self.opened_at - t0) * 1000.0
        self._broken: Exception | None = None

    def _json(self, data: dict) -> None:
        self.ws.send_text(json.dumps(data, ensure_ascii=False))

    def events(self, timeout: float) -> list[Event]:
        if self._broken is not None:
            raise self._broken
        out: list[Event] = []
        while True:
            try:
                raw = self.ws.recv(timeout)
                timeout = 0.0
                data = json.loads(raw)
                if isinstance(data, dict):
                    out += self._read(data)
            except TimeoutError:
                return out
            except ValueError:
                continue
            except Exception as exc:
                if not out:
                    raise
                self._broken = exc              # 先把已经收到的交出去，下一次再报
                return out

    def _read(self, data: dict) -> list[Event]:
        raise NotImplementedError


def refusal(code: str, message: str) -> Refused:
    """额度用完是最常见的一种：说人话，别把整段英文甩到状态栏。"""
    if "freetieronly" in code.lower():
        return Refused(tr("这个模型的免费额度用完了。要付费继续用，去百炼控制台关掉「免费额度用完即停」"))  # noqa: E501
    if "quota" in code.lower() or "arrearage" in code.lower():
        return Refused(tr("余额或额度不够了（{status}）", status=code))
    return Refused(f"{code} {message}".strip() or "error")


def server_silence(ms: float) -> int:
    """断句静音：两家都只收 200~6000 毫秒。"""
    return int(min(6000.0, max(200.0, ms)))


class QwenConnection(AliConnection):
    """一条连接只认一轮：收尾发 session.finish，对方认完就结束会话。"""

    reusable = False

    def __init__(self, language: str, host: str, key: str, silence_ms: float,
                 connect: Callable[..., Any] = WebSocket) -> None:
        super().__init__(f"wss://{host}/api-ws/v1/realtime?model={quote(QWEN_MODEL)}",
                         key, connect)
        session: dict[str, Any] = {
            "modalities": ["text"], "input_audio_format": "pcm", "sample_rate": SAMPLE_RATE,
            # 交给它断句才会边说边出字；阈值照官方建议
            "turn_detection": {"type": "server_vad", "threshold": 0.0,
                               "silence_duration_ms": server_silence(silence_ms)}}
        if language:
            session["input_audio_transcription"] = {"language": language}
        self._event("session.update", session=session)
        self._spans: dict[str, list[float]] = {}

    def _event(self, kind: str, **more: Any) -> None:
        self._json({"event_id": f"event_{uuid.uuid4().hex}", "type": kind, **more})

    def begin_turn(self) -> None:
        self._spans = {}

    def send(self, pcm_bytes: bytes) -> None:
        for at in range(0, len(pcm_bytes), FRAME_BYTES):
            self._event("input_audio_buffer.append",
                        audio=base64.b64encode(pcm_bytes[at:at + FRAME_BYTES]).decode("ascii"))

    def end_turn(self) -> None:
        self._event("session.finish")

    def _read(self, data: dict) -> list[Event]:
        kind, item = str(data.get("type") or ""), str(data.get("item_id") or "")
        if kind == "input_audio_buffer.speech_started":
            self._spans[item] = [float(data.get("audio_start_ms") or 0) / 1000.0]
        elif kind == "input_audio_buffer.speech_stopped":
            self._spans.setdefault(item, [0.0]).append(
                float(data.get("audio_end_ms") or 0) / 1000.0)
        elif kind == "conversation.item.input_audio_transcription.text":
            # text 是定下来的前半截，stash 是还可能改的后半截
            return [partial_event(f"{data.get('text') or ''}{data.get('stash') or ''}")]
        elif kind == "conversation.item.input_audio_transcription.completed":
            span = self._spans.pop(item, [])
            known = (span[0], span[1]) if len(span) > 1 else (None, None)
            return [final_event(str(data.get("transcript") or "").strip(), *known)]
        elif kind == "conversation.item.input_audio_transcription.failed":
            log.warning("这一句没认出来：%s", (data.get("error") or {}).get("message"))
            return [final_event("")]
        elif kind == "session.finished":
            return [TURN_END]
        elif kind == "error":
            error = data.get("error") if isinstance(data.get("error"), dict) else {}
            text = f"{error.get('code') or ''} {error.get('message') or ''}".strip()
            if "internal" in text.lower() or "timeout" in text.lower():
                raise ConnectionError(text)
            raise refusal(str(error.get("code") or ""), str(error.get("message") or ""))
        return []


class FunConnection(AliConnection):
    """一轮 = 一个 task；认完之后同一条连接接着开下一个。"""

    def __init__(self, language: str, host: str, key: str, model: str, silence_ms: float,
                 hotwords: tuple[str, ...] = (), connect: Callable[..., Any] = WebSocket) -> None:
        super().__init__(f"wss://{host}/api-ws/v1/inference", key, connect)
        self._model = model
        self._parameters: dict[str, Any] = {
            "format": "pcm", "sample_rate": SAMPLE_RATE,
            "max_sentence_silence": server_silence(silence_ms)}
        if language:
            self._parameters["language_hints"] = [language]
        if hotwords:
            self._parameters["vocabulary"] = {word: HOTWORD_WEIGHT for word in hotwords}
        self._task = ""
        self._ready = False
        self._waiting: list[bytes] = []         # 对方说可以发之前先攒着
        self._ending = False

    @property
    def reusable(self) -> bool:                 # type: ignore[override]
        return not self._task

    def _command(self, action: str, payload: dict) -> None:
        self._json({"header": {"action": action, "task_id": self._task, "streaming": "duplex"},
                    "payload": payload})

    def begin_turn(self) -> None:
        self._task, self._ready, self._ending = uuid.uuid4().hex, False, False
        self._waiting = []
        self._command("run-task", {
            "task_group": "audio", "task": "asr", "function": "recognition",
            "model": self._model, "parameters": self._parameters, "input": {}})

    def send(self, pcm_bytes: bytes) -> None:
        if not self._ready:
            self._waiting.append(pcm_bytes)
            return
        for at in range(0, len(pcm_bytes), FRAME_BYTES):
            self.ws.send_binary(pcm_bytes[at:at + FRAME_BYTES])

    def end_turn(self) -> None:
        self._ending = True
        if self._ready:
            self._command("finish-task", {"input": {}})

    def _read(self, data: dict) -> list[Event]:
        header = data.get("header") if isinstance(data.get("header"), dict) else {}
        if header.get("task_id") != self._task or not self._task:
            return []                           # 上一轮迟到的
        kind = header.get("event")
        if kind == "task-started":
            self._ready = True
            waiting, self._waiting = self._waiting, []
            for piece in waiting:
                self.send(piece)
            if self._ending:
                self.end_turn()
        elif kind == "result-generated":
            sentence = ((data.get("payload") or {}).get("output") or {}).get("sentence") or {}
            text = str(sentence.get("text") or "").strip()
            if sentence.get("heartbeat"):
                return []
            if not sentence.get("sentence_end"):
                return [partial_event(text)]
            start, end = sentence.get("begin_time"), sentence.get("end_time")
            if isinstance(start, int | float) and isinstance(end, int | float):
                return [final_event(text, start / 1000.0, end / 1000.0)]
            return [final_event(text)]
        elif kind == "task-finished":
            self._task = ""
            return [TURN_END]
        elif kind == "task-failed":
            text = f"{header.get('error_code') or ''} {header.get('error_message') or ''}".strip()
            if any(word in text.lower() for word in ("timeout", "internal", "throttl")):
                raise ConnectionError(text)
            raise refusal(str(header.get("error_code") or ""),
                          str(header.get("error_message") or ""))
        return []


# ---------------------------------------------------------------- 引擎用的识别对象
class CloudASR(EdgeASR):
    """三种云端识别的共同部分。`settings` 每次现读。"""

    service = "云端识别服务"
    final_wait_s = 8.0
    languages: frozenset[str] = frozenset()

    def __init__(self, settings: Callable[[], Any], language_of=None,
                 connect: Callable[..., Any] = WebSocket) -> None:
        super().__init__(language_of, connect)
        self._settings = settings
        self._silence_ms = 500.0

    def locale(self, channel: str = "mic") -> str:
        code = self._code(base_lang(self._language_of(channel)))
        return code if code in self.languages else ""

    @staticmethod
    def _code(code: str) -> str:
        return code

    def stream(self, config=None, vad=None, channel: str = "mic") -> EdgeStream:
        silence = float(getattr(config, "min_silence_ms", 500.0) or 500.0)
        stream = EdgeStream(self.locale(channel), config, vad=vad,
                            locale_of=lambda: self.locale(channel),
                            opener=lambda code: self._connection(code, silence),
                            setup_of=self._setup)
        stream.service, stream.final_wait_s = self.service, self.final_wait_s
        return stream

    def _setup(self) -> tuple:
        """连接要用到的设置：连不上之后改了其中一项，下一句就马上再试。"""
        s = self._settings()
        return (s.asr_api_url, s.asr_api_model, s.asr_api_key, s.ali_asr_region, s.ali_asr_key,
                s.ali_fun_model, s.asr_proxy)

    def _connection(self, locale: str, silence_ms: float = 500.0) -> EdgeConnection:
        raise NotImplementedError

    def _ali(self) -> tuple[str, str]:
        s = self._settings()
        return ALI_HOSTS.get(str(s.ali_asr_region), ALI_HOSTS["cn"]), str(s.ali_asr_key or "")


class ApiASR(CloudASR):
    backend = "api"
    gguf_path = "audio/transcriptions"
    final_wait_s = UPLOAD_TIMEOUT_S + 3.0

    def __init__(self, settings: Callable[[], Any], language_of=None) -> None:
        super().__init__(settings, language_of)
        self._upload = Uploader(settings)

    def locale(self, channel: str = "mic") -> str:
        """两个字母的语言代码；自动、自定义语言和粤语这类不提示。"""
        code = base_lang(self._language_of(channel))
        return code if len(code) == 2 else ""

    def stream(self, config=None, vad=None, channel: str = "mic") -> EdgeStream:
        base = str(self._settings().asr_api_url or "").strip()
        own = _is_loopback(base) or _is_lan(base)       # 自己搭的不收费：照设置来，别白白等
        if channel == "speaker" and config is not None and not own:
            config = replace(config, min_silence_ms=max(config.min_silence_ms,
                                                        UPLOAD_SPEAKER_SILENCE_MS))
        return super().stream(config, vad, channel)

    def warmup(self) -> float:
        t0 = time.monotonic()
        self._upload.check()
        self.load_seconds = time.monotonic() - t0
        return self.load_seconds

    def _connection(self, locale: str, silence_ms: float = 500.0) -> EdgeConnection:
        return UploadConnection(locale, self._upload)

    def transcribe(self, pcm: np.ndarray, channel: str = "mic") -> AsrResult:
        pcm = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
        t0 = time.monotonic()
        text = (self._upload(pcm, self.locale(channel))
                if pcm.size >= UPLOAD_MIN_S * SAMPLE_RATE else "")
        return AsrResult(text=text, language=None, audio_seconds=pcm.size / SAMPLE_RATE,
                         infer_seconds=time.monotonic() - t0)

    def close(self) -> None:
        self._upload.close()


class QwenCloudASR(CloudASR):
    backend = "aliqwen"
    gguf_path = QWEN_MODEL
    languages = QWEN_LANGS

    @staticmethod
    def _code(code: str) -> str:
        return "fil" if code == "tl" else code

    def _connection(self, locale: str, silence_ms: float = 500.0) -> EdgeConnection:
        host, key = self._ali()
        return QwenConnection(locale, host, key, silence_ms, connect=self._connect)


class FunCloudASR(CloudASR):
    backend = "alifun"
    gguf_path = "fun-asr"
    languages = FUN_LANGS

    @property
    def supports_vocabulary(self) -> bool:      # type: ignore[override]
        return takes_hotwords(self._settings())

    @property
    def hotwords(self) -> tuple[str, ...]:
        s = self._settings()
        if not self.supports_vocabulary or not s.hotword_enabled:
            return ()
        return tuple(parse_hotwords(s.hotwords))

    def set_hotwords(self, terms) -> int:
        return len(self.hotwords)               # 每次开口现读设置，不用推

    def _connection(self, locale: str, silence_ms: float = 500.0) -> EdgeConnection:
        host, key = self._ali()
        model = str(self._settings().ali_fun_model)
        return FunConnection(locale, host, key, model, silence_ms, self.hotwords,
                             connect=self._connect)


def takes_hotwords(settings: Any) -> bool:
    """Fun-ASR 的热词要先在它网站上建表，只有 Qwen-Audio 能随请求带。"""
    return settings.asr_backend == "alifun" and settings.ali_fun_model.startswith("qwen-audio")


def supported_language(backend: str, code: str) -> bool:
    """这个语言能不能明说给它；不能的由它自己判断。"""
    code = base_lang(code)
    if backend == "aliqwen":
        return code in QWEN_LANGS or code == "tl"
    if backend == "alifun":
        return code in FUN_LANGS
    return True


def build(backend: str, settings: Callable[[], Any], language_of: Callable[[str], str],
          connect: Callable[..., Any]) -> CloudASR:
    if backend == "api":
        return ApiASR(settings, language_of)
    cls = QwenCloudASR if backend == "aliqwen" else FunCloudASR
    return cls(settings, language_of, connect)
