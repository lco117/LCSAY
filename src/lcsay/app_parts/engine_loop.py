"""引擎事件排空与主循环 tick"""

from __future__ import annotations

import logging
import queue
import threading
import time

from ..engine import EngineError
from ..i18n import current_language, tr
from ..outputs import set_clipboard
from .common import (
    _OVERLAY_HOLD_S,
    POLL_MS,
    button_label,
    status_text,
)

log = logging.getLogger("app")


class EngineLoopMixin:
    """引擎事件排空与主循环 tick（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 引擎事件 ----------
    def _on_engine_event(self, name: str, payload: dict) -> None:
        self.events.put((name, payload))

    def _warn_secret_not_saved(self, why: str) -> None:
        """DPAPI 加密失败：密钥没有写进配置文件。说清楚，每个会话只弹一次。"""
        log.warning("API 密钥没有保存（加密失败）：%s", why)
        if self._secret_warned:
            return
        self._secret_warned = True
        self._ask_styled(
            "API 密钥没有保存",
            "系统加密（Windows DPAPI）失败，所以没有把 API 密钥写进配置文件"
            "（我们不会把密钥以明文存盘）。本次运行里它仍然可用，"
            "但下次启动需要重新填写。",
            "知道了")

    def _drain_events(self) -> None:
        while True:
            try:
                name, payload = self.events.get_nowait()
            except queue.Empty:
                return
            if name == "mt_local_progress":
                self._on_mt_local_progress(payload or {})
                continue
            if name == "mt_local_done":
                self._on_mt_local_done(payload or {})
                continue
            if name == "mt_local_bytes":
                self._on_mt_local_bytes(payload or {})
                continue
            if name == "mt_local_load_done":
                self._on_mt_local_load_done(payload or {})
                continue
            if name == "refresh_ocr":
                self._refresh_ocr_labels()
                continue
            if name == "ocr_text":
                self._on_ocr_once_text(payload or {})
                continue
            if name == "ocr_error":
                self._on_ocr_once_error(payload or {})
                continue
            if name == "ocr_empty":
                self._on_ocr_once_empty(payload or {})
                continue
            if name == "ocr_pin_append":
                payload = payload or {}
                meta = payload.get("meta") or {}
                token = meta.get("token")
                if token is not None and token != getattr(self, "_ocr_token", 0):
                    continue                    # 上一次框选迟到的译文：不进新窗口
                if self.ocr_pin is not None:
                    try:
                        # 译文按原句挂到它那一行下面；翻译没出来时原文行已经在了，
                        # 什么都不用补
                        self.ocr_pin.set_translation(payload.get("text", ""), meta)
                        if not meta.get("untranslated"):
                            clip_on, clip_mode = self._ocr_clip_prefs()
                            if clip_on and clip_mode == "translation":
                                set_clipboard(payload.get("text", ""))
                    except Exception as exc:     # noqa: BLE001
                        log.info("图像识别窗口追加失败：%s", exc)
                continue
            if name == "pick_ocr_region":
                try:                            # 覆盖层是 Tk 窗口，只能在主线程建
                    self._ocr_pick_region()
                except Exception as exc:        # noqa: BLE001
                    log.info("唤起框选失败：%s", exc)
                    try:
                        self.status_label.configure(text=f"框选失败：{exc}")
                    except Exception:           # noqa: BLE001
                        pass
                continue
            if name == "ocr_progress":
                payload = payload or {}
                total = max(1, int(payload.get("total") or 1))
                have = int(payload.get("have") or 0)
                percent = min(100.0, have / total * 100.0)
                self._ocr_percent = percent       # 换主题时按这个值画回去
                bar = getattr(self, "ocr_progress", None)
                if bar is not None:
                    try:
                        bar.configure(value=percent)
                    except Exception:  # noqa: BLE001
                        pass
                self._set_ocr_progress_text(
                    f"{percent:.0f}% · {have / 1048576:.1f} / {total / 1048576:.1f} MB")
                continue
            if name == "ocr_download_done":
                self._on_ocr_download_done(payload or {})
                continue
            if name == "pin_append":
                if self.speaker_pin is not None:
                    try:
                        # 译文补在它那一句 ASR 下面（不是简单追加到末尾）
                        self.speaker_pin.set_translation(
                            payload.get("text", ""), dict(payload.get("meta") or {}))
                    except Exception as exc:     # noqa: BLE001 - 窗口可能已销毁
                        log.info("固定窗口追加失败：%s", exc)
                continue
            if name == "speaker_caption":
                payload = payload or {}
                pin = getattr(self, "speaker_pin", None)
                if pin is not None:
                    try:
                        if payload.get("final"):
                            # 定稿：那一行从「正在确定」变成正式字幕，留在历史里等译文；
                            # 译文回来时会补在它下面，所以这里**不**清空
                            pin.finish_caption(str(payload.get("stable") or ""))
                        else:
                            pin.update_caption(str(payload.get("stable") or ""),
                                               str(payload.get("tentative") or ""))
                    except Exception as exc:     # noqa: BLE001 - 窗口可能已销毁
                        log.info("实时字幕更新失败：%s", exc)
                continue
            if name == "toggle_speaker":
                threading.Thread(target=self._toggle_speaker, name="toggle-speaker",
                                 daemon=True).start()
                continue
            if name == "speaker_pin_open":
                try:                            # 窗口是 Tk 对象，只能在主线程建
                    self._open_speaker_pin()
                except Exception as exc:        # noqa: BLE001
                    log.info("打开扬声器窗口失败：%s", exc)
                continue
            if name == "speaker_state":
                self._set_speaker_listening_ui(bool((payload or {}).get("on")))
                continue
            if name == "toggle":
                self._do_toggle()
            elif name == "untranslated":
                self.pairs.append(payload)
                self._append_row(payload)
            elif name == "published":
                self.pairs.append(payload)
                self._append_row(payload)
                if (self.settings.clipboard_auto_paste
                        and self.settings.clipboard_paste_when == "session"):
                    self.status_label.configure(text="已自动粘贴到前台窗口")
            elif name == "paste":
                self.status_label.configure(
                    text=f"已粘贴 {payload.get('chars', 0)} 字到前台窗口")
            elif name == "error":
                self.status_label.configure(text=str(payload.get("message", "")))
            elif name == "model":
                self._on_model_progress(payload)
            elif name == "model_loaded":
                self._on_model_loaded(payload)
            elif name == "model_load_failed":
                self._on_model_load_failed(payload)
            elif name == "caption":
                self._apply_caption(payload)
            elif name == "update":
                self._show_update_toast(payload)
            elif name == "update_notes":
                self._on_update_notes(payload)
            elif name == "secret_error":
                self._warn_secret_not_saved(str(payload.get("why", "")))
            elif name == "update_ready":
                self._confirm_update_restart(payload)
            elif name == "update_error":
                self._update_failed(str(payload.get("message", "")),
                                    canceled=bool(payload.get("canceled")))
            elif name == "update_done":
                self._finish_update(payload)
            elif name == "info":
                self.status_label.configure(text=str(payload.get("message", "")))
            elif name == "tray":
                self._on_tray_event(str(payload.get("action") or ""))

    def _apply_caption(self, payload: dict) -> None:
        stable = str(payload.get("stable") or "")
        tentative = str(payload.get("tentative") or "")
        text = stable + (f"  {tentative}" if tentative else "")
        self.caption_label.configure(text=text)
        if self.settings.overlay_enabled:
            self.overlay.set_caption(stable, tentative)

    def _do_toggle(self) -> None:
        def work() -> None:
            try:
                result = self.engine.toggle()
                if result.get("reason"):
                    self.events.put(("error", {"message": result["reason"]}))
            except EngineError as exc:
                self.events.put(("error", {"message": str(exc)}))
                self.events.put(("need_model", {}))
            except Exception as exc:
                log.exception("toggle 失败")
                self.events.put(("error", {"message": f"启动失败：{exc}"}))

        threading.Thread(target=work, name="toggle", daemon=True).start()

    # ---------- 主循环 ----------
    def _tick(self) -> None:
        if self._closing:
            return
        self._drain_events()
        if self.downloader.running:
            self._refresh_download_status()
        state = self.engine.state()
        phase = state["phase"]
        labels = {"idle": ("就绪", "dim"), "ready": ("就绪", "ok"),
                  "loading": ("加载模型…", "warn"), "recording": ("录音中", "danger"),
                  "finalizing": ("翻译中…", "accent"), "error": ("出错了", "danger")}
        text, tone = labels.get(phase, (phase, "dim"))
        recording = phase == "recording"
        key = (self.settings.mode, recording, current_language())
        if key != getattr(self, "_tray_state_key", None):
            self._tray_state_key = key
            self._update_tray_snapshot()
        if recording:
            text = status_text(self.settings.mode, state["recording_s"])
        if self._model_loading and phase in ("idle", "ready"):
            text, tone = "加载模型…", "warn"
        self.status_pill.configure_pill(tr(text), tone)
        self.toggle_btn.configure_text(button_label(self.settings.mode, recording))
        self.level_bar.set_level(float(state["level"]))

        if not self.settings.overlay_enabled:
            self._overlay_idle_since = None
            if self.overlay.visible:
                self.overlay.hide()
        elif phase in ("recording", "finalizing"):
            self._overlay_idle_since = None
            self.overlay.show(text)
            self.overlay.set_level(float(state["level"]))
        elif self.overlay.visible:
            # 一句话结束会走 recording → finalizing → ready → 下一句 recording，
            # 每个来回都 withdraw/deiconify 一次，底部那条就每句闪两下。
            # 让它多留 _OVERLAY_HOLD_S 再收，短句连读时根本不闪。
            now = time.monotonic()
            if self._overlay_idle_since is None:
                self._overlay_idle_since = now
            elif now - self._overlay_idle_since >= _OVERLAY_HOLD_S:
                self.overlay.hide()
                self._overlay_idle_since = None

        if getattr(self, "_pending_close_dropdowns", False):
            self._pending_close_dropdowns = False
            try:
                self._close_dropdowns()
            except Exception:                   # noqa: BLE001
                pass

        if self.update_busy:
            self._on_update_progress()

        incr = state.get("incr") or {}
        if phase in ("ready", "idle") and incr.get("published"):
            self.status_label.configure(
                text=f"已发 {incr['published']} 句 · 平均 {incr.get('avg_ms', 0)} ms · "
                     f"重试 {incr.get('retries', 0)}"
            )
        # 日志页可见时每秒看一次文件戳（没变化就什么都不做）
        bar = getattr(self, "tabs_bar", None)
        if (bar is not None and hasattr(self, "log_text")
                and bar.index == self._tab_index("日志")
                and time.time() - getattr(self, "_log_last", 0.0) >= 1.0):
            self._refresh_log()
        self.root.after(POLL_MS, self._tick)
