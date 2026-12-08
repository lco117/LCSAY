"""使用统计：只累计**数字与耗时**，不保存任何文本内容。

隐私边界：这里记的是"说了多少句、多少字、平均耗时多少"，原文与译文一概不进
`stats.json`（那部分仍然只在 `history.jsonl` 里，用户可自行删除）。
所以统计文件可以放心留在数据目录，也可以随时删掉重来。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

log = logging.getLogger("stats")

MAX_DAYS = 90          # 逐日数据保留天数


def _today() -> str:
    return date.today().isoformat()


@dataclass
class Stats:
    # ---- 累计 ----
    sentences: int = 0                 # 已发布句数
    chars_source: int = 0              # 原文总字数
    chars_target: int = 0              # 译文总字数
    sessions: int = 0                  # 会话（按一次录音算）
    recording_seconds: float = 0.0     # 累计录音时长
    longest_session: float = 0.0       # 最长的一次会话
    stt_seconds: float = 0.0
    stt_count: int = 0
    translate_seconds: float = 0.0
    translate_count: int = 0
    guard_rejected: int = 0            # 真的没拿到译文的句数（空/异常）
    retries: int = 0
    failed: int = 0
    pages_sent: int = 0                # 累计 chatbox 页数（一句可能翻好几页）
    multi_page: int = 0                # 被拆成多页的发送批次数
    pages_max: int = 0                 # 单次最多几页
    page_hist: dict[str, int] = field(default_factory=dict)   # "1"/"2"/"3"/"4+" -> 批次数
    osc_sent: int = 0
    clipboard_writes: int = 0
    model_loads: int = 0
    model_load_seconds: float = 0.0
    asr_backend: str = ""
    first_used: str = ""
    last_used: str = ""
    by_target: dict[str, int] = field(default_factory=dict)
    by_source: dict[str, int] = field(default_factory=dict)
    # 分通道累计："mic"（我说的话）/ "speaker"（扬声器通道）/ "ocr"（屏幕文字）。
    # 两条通道的延迟不该混在一起平均：麦克风一条慢和扬声器通道一条慢是两回事。
    by_channel: dict[str, int] = field(default_factory=dict)
    channel_stt_seconds: dict[str, float] = field(default_factory=dict)
    channel_stt_count: dict[str, int] = field(default_factory=dict)
    channel_translate_seconds: dict[str, float] = field(default_factory=dict)
    channel_translate_count: dict[str, int] = field(default_factory=dict)
    # "2026-11-20" -> {sentences, chars, seconds}
    daily: dict[str, dict] = field(default_factory=dict)

    # ---- 运行期 ----
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _path: Path | None = field(default=None, repr=False)

    # ---------- 读写 ----------
    @classmethod
    def load(cls, path: Path | None = None) -> Stats:
        obj = cls()
        obj._path = path
        target = path or obj.default_path()
        if not target.is_file():
            return obj
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.info("统计文件读不出来，从零开始：%s", exc)
            return obj
        for key, value in (data or {}).items():
            if not hasattr(obj, key) or key.startswith("_"):
                continue
            try:
                setattr(obj, key, value)
            except (TypeError, ValueError):
                continue
        return obj

    @staticmethod
    def default_path() -> Path:
        from .paths import data_dir

        return data_dir() / "stats.json"

    def save(self) -> None:
        target = self._path or self.default_path()
        with self._lock:
            payload = {k: v for k, v in self.__dict__.items()
                       if not k.startswith("_") and not callable(v)}
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".stats-", suffix=".tmp",
                                           dir=str(target.parent))
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, target)
            except OSError as exc:
                log.info("保存统计失败：%s", exc)

    # ---------- 记录 ----------
    def _day(self, key: str | None = None) -> dict:
        day = self.daily.setdefault(key or _today(), {"sentences": 0, "chars": 0, "seconds": 0.0})
        self._trim_days()
        return day

    def _trim_days(self) -> None:
        if len(self.daily) <= MAX_DAYS:
            return
        for key in sorted(self.daily)[: len(self.daily) - MAX_DAYS]:
            self.daily.pop(key, None)

    def _touch(self) -> None:
        today = _today()
        if not self.first_used:
            self.first_used = today
        self.last_used = today

    def record_session_start(self) -> None:
        with self._lock:
            self.sessions += 1
            self._touch()

    def record_recording(self, seconds: float) -> None:
        seconds = max(0.0, float(seconds or 0))
        with self._lock:
            self.recording_seconds += seconds
            self.longest_session = max(self.longest_session, seconds)
            self._day()["seconds"] = round(float(self._day()["seconds"]) + seconds, 1)
            self._touch()

    def record_publish(self, src: str, dst: str, target_lang: str, source_lang: str,
                       stt_ms: float | None = None, translate_ms: float | None = None,
                       channel: str = "mic") -> None:
        channel = channel or "mic"
        with self._lock:
            self.by_channel[channel] = int(self.by_channel.get(channel, 0)) + 1
            if stt_ms:
                self.channel_stt_seconds[channel] = (
                    float(self.channel_stt_seconds.get(channel, 0.0)) + float(stt_ms) / 1000.0)
                self.channel_stt_count[channel] = int(
                    self.channel_stt_count.get(channel, 0)) + 1
            if translate_ms:
                self.channel_translate_seconds[channel] = (
                    float(self.channel_translate_seconds.get(channel, 0.0))
                    + float(translate_ms) / 1000.0)
                self.channel_translate_count[channel] = int(
                    self.channel_translate_count.get(channel, 0)) + 1
            self.sentences += 1
            self.chars_source += len((src or "").strip())
            self.chars_target += len((dst or "").strip())
            if stt_ms:
                self.stt_seconds += float(stt_ms) / 1000.0
                self.stt_count += 1
            if translate_ms:
                self.translate_seconds += float(translate_ms) / 1000.0
                self.translate_count += 1
            day = self._day()
            day["sentences"] = int(day["sentences"]) + 1
            day["chars"] = int(day["chars"]) + len((dst or "").strip())
            self.by_target[target_lang] = self.by_target.get(target_lang, 0) + 1
            self.by_source[source_lang] = self.by_source.get(source_lang, 0) + 1
            self._touch()

    def record_channel_sentence(self, channel: str, src: str = "", dst: str = "",
                                stt_ms: float | None = None,
                                translate_ms: float | None = None) -> None:
        """一条「已经显示出去」的句子，但没走发布回调。

        窗口类通道有两条路不走翻译：图像识别关掉翻译（只看原文）、翻译端点挂掉
        退回原文。这两条以前一条都不进统计，于是「图像识别」那一栏永远是 0 ——
        用户看到的不是「没翻译成功」，而是「这个功能根本不存在」。
        """
        channel = channel or "mic"
        with self._lock:
            self.by_channel[channel] = int(self.by_channel.get(channel, 0)) + 1
            if stt_ms:
                self.channel_stt_seconds[channel] = (
                    float(self.channel_stt_seconds.get(channel, 0.0)) + float(stt_ms) / 1000.0)
                self.channel_stt_count[channel] = int(
                    self.channel_stt_count.get(channel, 0)) + 1
            if translate_ms:
                self.channel_translate_seconds[channel] = (
                    float(self.channel_translate_seconds.get(channel, 0.0))
                    + float(translate_ms) / 1000.0)
                self.channel_translate_count[channel] = int(
                    self.channel_translate_count.get(channel, 0)) + 1
            self.sentences += 1
            self.chars_source += len((src or "").strip())
            self.chars_target += len((dst or "").strip())
            day = self._day()
            day["sentences"] = int(day["sentences"]) + 1
            day["chars"] = int(day["chars"]) + len((dst or "").strip())
            self._touch()

    def record_guard(self, rejected: int = 0, retries: int = 0, failed: int = 0) -> None:
        with self._lock:
            self.guard_rejected += max(0, int(rejected))
            self.retries += max(0, int(retries))
            self.failed += max(0, int(failed))

    def record_pages(self, snapshot: dict | None = None) -> None:
        """并入一次会话的翻页分布。只存数字，不存任何文本。"""
        snap = snapshot or {}
        hist = snap.get("page_hist") or {}
        with self._lock:
            self.pages_sent += max(0, int(snap.get("pages_sent", 0) or 0))
            self.multi_page += max(0, int(snap.get("multi_page", 0) or 0))
            self.pages_max = max(self.pages_max, int(snap.get("pages_max", 0) or 0))
            for key, value in hist.items():
                name = str(key)
                self.page_hist[name] = int(self.page_hist.get(name, 0)) + max(0, int(value))

    def record_osc(self, count: int = 1) -> None:
        with self._lock:
            self.osc_sent += max(0, int(count))

    def record_clipboard(self, count: int = 1) -> None:
        with self._lock:
            self.clipboard_writes += max(0, int(count))

    def record_model_load(self, backend: str, seconds: float) -> None:
        with self._lock:
            self.model_loads += 1
            self.model_load_seconds += max(0.0, float(seconds or 0))
            self.asr_backend = backend or self.asr_backend

    # ---------- 派生指标 ----------
    @property
    def avg_stt_ms(self) -> float:
        return (self.stt_seconds / self.stt_count * 1000.0) if self.stt_count else 0.0

    @property
    def avg_translate_ms(self) -> float:
        if not self.translate_count:
            return 0.0
        return self.translate_seconds / self.translate_count * 1000.0

    @property
    def avg_chars(self) -> float:
        return (self.chars_target / self.sentences) if self.sentences else 0.0

    @property
    def chars_per_minute(self) -> float:
        minutes = self.recording_seconds / 60.0
        return (self.chars_target / minutes) if minutes > 0 else 0.0

    @property
    def pages_per_batch(self) -> float:
        """平均每条消息占几页。1.0 = 从不翻页。"""
        batches = sum(int(v) for v in self.page_hist.values())
        return (self.pages_sent / batches) if batches else 0.0

    @property
    def active_days(self) -> int:
        return len(self.daily)

    @property
    def streak(self) -> int:
        """连续使用天数（含今天；今天没记过就从昨天往前数）。"""
        if not self.daily:
            return 0
        day = date.today()
        if day.isoformat() not in self.daily:
            day -= timedelta(days=1)
        count = 0
        while day.isoformat() in self.daily:
            count += 1
            day -= timedelta(days=1)
        return count

    @property
    def today_sentences(self) -> int:
        return int(self.daily.get(_today(), {}).get("sentences", 0))

    @property
    def best_day(self) -> tuple[str, int]:
        if not self.daily:
            return ("", 0)
        key = max(self.daily, key=lambda k: int(self.daily[k].get("sentences", 0)))
        return (key, int(self.daily[key].get("sentences", 0)))

    def recent_days(self, count: int = 14, field: str = "sentences") -> list[tuple[str, int]]:
        """最近 N 天（含今天）的句数 / 字数 / 秒数，缺的那天补 0，方便画柱状图。"""
        out = []
        day = date.today()
        for offset in range(count - 1, -1, -1):
            key = (day - timedelta(days=offset)).isoformat()
            out.append((key, int(self.daily.get(key, {}).get(field, 0))))
        return out

    def channel_summary(self) -> dict:
        """每个通道一行的指标：句数、占比、平均识别耗时、平均翻译耗时。"""
        total = sum(int(v) for v in self.by_channel.values()) or 0
        out: dict[str, dict] = {}
        for channel, sentences in self.by_channel.items():
            stt_count = int(self.channel_stt_count.get(channel, 0))
            tr_count = int(self.channel_translate_count.get(channel, 0))
            out[channel] = {
                "sentences": int(sentences),
                # 占比是给饼图用的：三个通道加起来就是 100%
                "share": round(int(sentences) / total, 4) if total else 0.0,
                "avg_stt_ms": round(
                    float(self.channel_stt_seconds.get(channel, 0.0)) / stt_count * 1000.0, 1
                ) if stt_count else 0.0,
                "avg_translate_ms": round(
                    float(self.channel_translate_seconds.get(channel, 0.0)) / tr_count * 1000.0, 1
                ) if tr_count else 0.0,
            }
        return out

    def summary(self) -> dict:
        """给界面用的一屏数据。"""
        best_key, best_count = self.best_day
        return {            "sentences": self.sentences,
            "chars_target": self.chars_target,
            "chars_source": self.chars_source,
            "sessions": self.sessions,
            "recording_seconds": self.recording_seconds,
            "longest_session": self.longest_session,
            "avg_stt_ms": round(self.avg_stt_ms, 1),
            "avg_translate_ms": round(self.avg_translate_ms, 1),
            "avg_chars": round(self.avg_chars, 1),
            "chars_per_minute": round(self.chars_per_minute, 1),
            "guard_rejected": self.guard_rejected,
            "retries": self.retries,
            "failed": self.failed,
            "pages_sent": self.pages_sent,
            "multi_page": self.multi_page,
            "pages_max": self.pages_max,
            "page_hist": dict(self.page_hist),
            "pages_per_batch": round(self.pages_per_batch, 2),
            "osc_sent": self.osc_sent,
            "clipboard_writes": self.clipboard_writes,
            "model_loads": self.model_loads,
            "model_load_seconds": round(self.model_load_seconds, 2),
            "asr_backend": self.asr_backend,
            "active_days": self.active_days,
            "streak": self.streak,
            "today_sentences": self.today_sentences,
            "best_day": best_key,
            "best_day_sentences": best_count,
            "first_used": self.first_used,
            "last_used": self.last_used,
            "by_target": dict(self.by_target),
            "by_source": dict(self.by_source),
            "by_channel": dict(self.by_channel),
            "channels": self.channel_summary(),
            "recent_days": self.recent_days(14),
            "recent_chars": self.recent_days(14, "chars"),
            "recent_seconds": self.recent_days(14, "seconds"),
            "calendar": [(day, count, float(self.daily.get(day, {}).get("seconds", 0)))
                         for day, count in self.recent_days(MAX_DAYS)],
        }
