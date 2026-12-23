"""发布一句译文：记账、剪贴板、粘贴、翻译失败时的退路。"""

from __future__ import annotations

import threading
import time
from typing import Any

from .. import romanize
from ..chunking import format_pair
from ..i18n import tr
from ..outputs import (
    CLIPBOARD,
    paste_text,
    set_clipboard,
)
from ._base import EngineBase
from ._common import MIC_FAIL_NOTICE_S, PASTE_WAIT_S, log


class PublishMixin(EngineBase):
    def _on_published(self, dst: str, src: str, metrics: dict | None = None) -> None:
        s = self.settings()
        metrics = metrics or {}
        channel = str(metrics.get("channel") or "mic")
        typed = bool(metrics.get("typed"))     # 打字的不自动粘贴：前台就是我们的输入框
        item = {
            "dst": dst,
            "src": src,
            "channel": channel,
            "ts": time.time(),
            "stt_ms": metrics.get("stt_ms"),
            "translate_ms": metrics.get("translate_ms"),
            # 这一句出去时 chatbox 实际收到的报文（一次发送一个元素；翻页/并条
            # 会让它变成多条）。OSC 关着或没发出去时是空列表。
            "chatbox": list(metrics.get("chatbox") or []),
            "line": metrics.get("line"),
            "typed": typed,
        }
        item["roman"] = self._roman(dst, channel)
        if channel == "mic" and not typed:
            item["window"] = self._window_roman(src, dst)
        self.recent = ([*self.recent, item])[-200:]
        if channel == "mic" and not typed:    # 粘贴出去的只能是我自己说的话
            self._session_pairs.append((dst, src))
        self._history.append(dst, src, s.target_lang)
        if metrics.get("line") and not metrics.get("plain"):
            self.journal.translated(metrics["line"], dst)
        self._record_stats_publish(dst, src, s, metrics)
        auto = s.clipboard_auto_paste and not s.dictation_paste   # 原文已经边说边贴过了
        auto_paste = auto and not typed
        if channel == "mic" and (s.clipboard_enabled or auto):
            payload = self.clipboard_payload([(dst, src)])
            with CLIPBOARD:                     # 正在粘贴原文的话等它贴完，别半路换掉内容
                written = bool(payload) and not auto_paste and set_clipboard(payload)
            if written:
                self.stats.record_clipboard()
        self.emit("published", item)
        if channel == "mic" and auto_paste and s.clipboard_paste_when == "each":
            payload = self.clipboard_payload([(dst, src)])
            if payload:
                paste_text(payload, delay_ms=int(s.clipboard_paste_delay_ms))

    def _record_stats_publish(self, dst: str, src: str, s, metrics: dict) -> None:
        """累计一条已发布句子的统计；每 10 句落一次盘，避免每句都写文件。"""
        try:
            self.stats.record_publish(
                src=src, dst=dst,
                target_lang=getattr(s, "target_lang", ""),
                source_lang=getattr(s, "source_lang", ""),
                stt_ms=metrics.get("stt_ms"),
                translate_ms=metrics.get("translate_ms"),
                channel=str(metrics.get("channel") or "mic"))
            self._stats_dirty += 1
            if self._stats_dirty >= 10:
                self._stats_dirty = 0
                self.stats.save()
        except Exception as exc:                # noqa: BLE001 - 统计永远不能影响主链路
            log.info("统计记录失败：%s", exc)

    def record_channel_display(self, channel: str, src: str, dst: str = "") -> None:
        """窗口类通道「只显示、不发布」的一条也要进统计。

        图像识别关掉翻译（只看原文）、或者翻译端点挂掉退回原文时，句子根本没走
        `_on_published`，统计里就永远缺这一条 —— 界面上表现为「图像识别从来没
        进过统计」，看起来像功能不存在，其实只是没记账。同一个计数、同一次落盘。
        """
        try:
            self.stats.record_channel_sentence(channel, src=src, dst=dst)
            self._stats_dirty += 1
            if self._stats_dirty >= 10:
                self._stats_dirty = 0
                self.stats.save()
        except Exception as exc:                # noqa: BLE001 - 统计不能影响主链路
            log.info("通道统计记录失败：%s", exc)

    def _roman(self, text: str, channel: str = "mic") -> str:
        """这一路开了注音、输出是中文或日语时的注音行；否则空串。"""
        pinyin = romanize.for_channel(self.settings(), channel)
        if pinyin is None:
            return ""
        try:
            return pinyin(text)
        except Exception as exc:  # noqa: BLE001 - 拼音失败不能连累译文
            log.warning("生成注音失败：%s", exc)
            return ""

    def _window_roman(self, src: str, dst: str) -> dict:
        """扬声器窗口把我这句也显示进去时带的注音。"""
        try:
            spoken, translated, inline = romanize.for_window_mine(self.settings(), src, dst)
        except Exception as exc:  # noqa: BLE001 - 注音失败不能连累译文
            log.warning("生成注音失败：%s", exc)
            return {}
        return {"src_roman": spoken, "roman": translated, "inline": inline}

    def _source_roman(self, text: str, channel: str) -> str:
        try:
            if channel == "mic":
                annotate = romanize.for_spoken(self.settings())
                return annotate(text) if annotate else ""
            return romanize.for_source(self.settings(), channel, text)
        except Exception as exc:  # noqa: BLE001 - 注音失败不能连累译文
            log.warning("生成原文注音失败：%s", exc)
            return ""

    def clipboard_payload(self, pairs: list[tuple[str, str]] | None = None) -> str:
        """按设置把译文/原文/两者拼成要进剪贴板的文本，一句一行。"""
        s = self.settings()
        items = list(pairs if pairs is not None else self._session_pairs)
        if not items:
            return ""
        mode = str(getattr(s, "clipboard_mode", "translation") or "translation")
        flipped = bool(getattr(s, "source_first", False))
        lines: list[str] = []
        for dst, src in items:
            dst = (dst or "").strip()
            src = (src or "").strip()
            roman = self._roman(dst) if dst and mode != "source" else ""
            spoken = self._source_roman(src, "mic") if src and mode == "both" else ""
            if mode == "source":
                line = src
            elif roman:                       # 和气泡一样分行：中文 / 拼音 / (原文)
                line = format_pair(dst, src, mode == "both", roman, flipped, spoken, bare=True)
            elif mode == "both":
                line = (format_pair(dst, src, source_first=flipped, source_roman=spoken, bare=True)
                        if dst and src else (dst or src))
            else:
                line = dst
            if line:
                lines.append(line)
        return chr(10).join(lines).strip()

    @staticmethod
    def _pastes_session(s: Any) -> bool:
        return bool(s.clipboard_auto_paste and s.clipboard_paste_when == "session"
                    and not s.dictation_paste)

    def _paste_session(self) -> None:
        """会话结束时把整段译文粘一次（默认的自动粘贴时机）。"""
        s = self.settings()
        if not self._pastes_session(s):
            return
        payload = self.clipboard_payload()
        if not payload:
            return
        if paste_text(payload, delay_ms=int(s.clipboard_paste_delay_ms)):
            log.info("已把本次会话译文粘贴到前台窗口（%d 字）", len(payload))
            self.emit("paste", {"chars": len(payload)})

    def _paste_when_drained(self) -> None:
        """整段粘贴要等气泡节流把这一段发完，否则贴出去的是半段。

        等待放在单独线程里：收尾阶段不能被拖住，用户得能马上开始下一段。下一段
        真的开始了就不在这里贴，句子留在本子上，下一段结束时一起贴。
        """
        s = self.settings()
        if not self._pastes_session(s):
            self._paste_pending = False
            return
        wait = getattr(self._incr, "wait_drained", None)
        if wait is None or wait(0.0):
            self._paste_pending = False
            self._paste_session()
            return
        take = self._take
        self._paste_pending = True

        def later() -> None:
            wait(PASTE_WAIT_S)
            if take != self._take:
                return
            self._paste_pending = False
            self._paste_session()

        threading.Thread(target=later, name="paste-session", daemon=True).start()

    def _on_translate_failed(self, src: str, meta: dict, channel: str) -> None:
        """翻译没出结果：麦克风提示一声，窗口类通道（扬声器通道 / 屏幕文字）退回原文。

        端点挂了、本地服务没起来、超时……这些都发生在翻译层，出口一侧只会看到
        「这条没了」。窗口本来就只给自己看，先看到原文，比看到一片空白有用。
        """
        if channel not in ("speaker", "ocr"):
            now = time.monotonic()
            if now - self._mic_fail_at >= MIC_FAIL_NOTICE_S:
                self._mic_fail_at = now
                self.emit("error", {"message": tr("翻译失败，改发原文，请检查翻译服务")})
            return
        text = (src or "").strip()
        if not text:
            return
        payload = dict(meta or {})
        payload.update({"channel": channel, "untranslated": True, "src": text})
        self.record_channel_display(channel, text)
        try:
            self.router.deliver(channel, text, payload)
        except Exception as exc:                # noqa: BLE001
            log.info("退回原文失败（%s）：%s", channel, exc)
        # 控制页那本账也要有这一条：译文列写 —，翻译列写 —，用户能看出「这条没翻出来」
        self.emit("untranslated", {
            "dst": "", "src": text, "channel": channel, "ts": time.time(),
            "stt_ms": (meta or {}).get("stt_ms"), "translate_ms": None,
            "chatbox": [], "untranslated": True, "line": (meta or {}).get("line"),
        })

    def _on_untranslated(self, src: str, meta: dict) -> None:
        """麦克风那句没翻出来、原文已经交给出口：给控制页记一条。"""
        self.emit("untranslated", {
            "window": self._window_roman(src, src),
            "dst": "", "src": src, "channel": "mic", "ts": time.time(),
            "stt_ms": meta.get("stt_ms"), "translate_ms": None,
            "chatbox": list(meta.get("chatbox") or []), "untranslated": True,
        })
