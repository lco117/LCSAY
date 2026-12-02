"""语音识别模型加载与下载"""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from tkinter import messagebox

from ..engine import EngineError
from ..i18n import tr
from ..models import model_status
from .common import (
    MODEL_MIRROR_NAMES,
    POLL_MS,
)

log = logging.getLogger("app")


class ModelMixin:
    """语音识别模型加载与下载（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 加载 / 重新加载模型 ----------
    def _start_model_load(self, auto: bool = False) -> None:
        """后台加载 ASR 会话（vulkan 首次约 3 s，cpu 约 0.7 s）。"""
        if self._model_loading:
            return
        status = model_status()
        if not status["present"]:
            if auto:
                return
            messagebox.showinfo(tr("还没有模型"),
                                tr("先点『下载模型』把 Qwen3-ASR 拉下来（约 811 MiB），再加载。"))
            return
        self._model_loading = True
        self.status_label.configure(text="正在加载识别模型…")
        try:
            self.model_hint.configure(text=tr("下载完成，正在加载模型…"))
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.load_btn.configure_text("加载中…")
            self.load_btn.set_enabled(False)
        except Exception:  # noqa: BLE001
            pass
        threading.Thread(target=self._model_load_worker, args=(auto,),
                         name="model-load", daemon=True).start()

    def _auto_load_model(self) -> None:
        """启动就加载：省掉第一次按热键时的等待。"""
        if not self.settings.auto_load_model or self.engine.asr is not None:
            return
        if not model_status()["present"]:
            return
        self._start_model_load(auto=True)

    def _model_load_worker(self, auto: bool) -> None:
        try:
            info = self.engine.load()
            self.events.put(("model_loaded", info))
        except EngineError as exc:
            self.events.put(("model_load_failed", {"message": str(exc), "auto": auto}))
        except Exception as exc:
            log.exception("加载模型失败")
            self.events.put(("model_load_failed",
                             {"message": f"加载模型失败：{exc}", "auto": auto}))

    def _on_model_loaded(self, info: dict) -> None:
        self._model_loading = False
        backend = str(info.get("backend") or "")
        load_s = info.get("load_s") or 0
        warm = info.get("warmup_s") or 0
        try:
            self.load_btn.configure_text("重新加载")
            self.load_btn.set_enabled(True)
            self.model_label.configure(text=f"已加载 · {backend}")
            self.model_hint.configure(
                text=tr("下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s",
                        backend=backend or "—", s=load_s, warm=warm))
        except Exception:  # noqa: BLE001
            pass
        self._set_progress_bar("determinate", 100)
        self.status_label.configure(
            text=f"模型就绪：{backend} · 加载 {load_s}s · 预热 {warm}s")

    def _on_model_load_failed(self, payload: dict) -> None:
        self._model_loading = False
        message = str(payload.get("message") or "加载模型失败")
        try:
            self.load_btn.configure_text("加载模型")
            self.load_btn.set_enabled(True)
        except Exception:  # noqa: BLE001
            pass
        self.status_label.configure(text=message)
        if not payload.get("auto"):
            messagebox.showerror(tr("加载模型失败"), tr(message))

    # ---------- 模型下载 ----------
    def _start_download(self) -> None:
        label = self.mirror_var.get()
        mirror = None
        for item in MODEL_MIRROR_NAMES:
            if item["label"] == label:
                mirror = item["name"]
                break
        self._dl_bytes = None
        self._dl_idle = 0.0
        self._dl_cancelled = False
        self._dl_percent = 0.0
        self.downloader.start(mirror)
        self.download_btn.configure(state="disabled")
        self.model_hint.configure(text="开始下载…")
        self._set_progress_bar("indeterminate")
        self._refresh_download_cancel()

    def _refresh_download_cancel(self) -> None:
        """「中断」只在下载线程真的在跑、而且还没按过的时候能点。"""
        button = getattr(self, "download_cancel_btn", None)
        if button is None:
            return
        try:
            running = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            running = False
        try:
            button.set_enabled(running and not getattr(self, "_dl_cancelled", False))
        except Exception:                       # noqa: BLE001
            pass

    def _cancel_download(self) -> None:
        """中断模型下载：已下好的分片保留，下次点「下载模型」从断点续传。"""
        if not self.downloader.running:
            self._refresh_download_cancel()
            return
        self._dl_cancelled = True
        try:
            self.downloader.cancel()
        except Exception as exc:                # noqa: BLE001
            log.info("中断下载失败：%s", exc)
            return
        try:
            self.model_hint.configure(
                text=tr("正在中断…（已下好的分片会保留，下次续传）"))
        except Exception:                       # noqa: BLE001
            pass
        self._refresh_download_cancel()

    def _set_progress_bar(self, mode: str, value: float = 0.0) -> None:
        """连 CDN / 校验时用不确定态（来回跑），有字节进来再切回确定态。"""
        if getattr(self, "_bar_mode", "") == mode:
            if mode == "determinate":
                try:
                    self.progress.configure(value=value)
                except tk.TclError:
                    pass
            return
        self._bar_mode = mode
        try:
            if mode == "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(18)
            else:
                self.progress.stop()
                self.progress.configure(mode="determinate", value=value)
        except tk.TclError:
            pass

    def _refresh_download_status(self) -> None:
        """下载期间每 80 ms 刷一次界面（不靠进度事件）。

        连 CDN、建占位文件、校验这几段本来就可能几十秒没有一个字节进来；
        只靠「有数据才发事件」的写法，界面看上去就是卡在「开始下载…」。
        """
        try:
            data = self.downloader.snapshot()
        except Exception:                       # noqa: BLE001
            return
        phase = str(data.get("phase") or "idle")
        task = getattr(self.downloader, "task", None)
        started = float(getattr(task, "started_at", 0) or 0)
        elapsed = max(0.0, time.time() - started) if started else 0.0
        self._refresh_download_cancel()
        done_bytes = int(data.get("done_bytes") or 0)
        if done_bytes != getattr(self, "_dl_bytes", None):
            self._dl_bytes = done_bytes
            self._dl_idle = 0.0
        else:
            self._dl_idle = getattr(self, "_dl_idle", 0.0) + POLL_MS / 1000.0

        self._dl_percent = float(data.get("percent") or 0)
        if phase == "downloading":
            self._set_progress_bar("determinate", self._dl_percent)
            conns = int(data.get("connections") or 1)
            lanes = f" · {conns} 路并发" if conns > 1 else ""
            text = (f"{data.get('done_label', '')} / {data.get('total_label', '')}"
                    f" · {data.get('speed_label') or '—'}{lanes}"
                    f" · {data.get('mirror') or ''} · 已用 {int(elapsed)}s")
            total_bytes = int(data.get("total_bytes") or 0)
            if 0 < done_bytes < total_bytes and getattr(self, "_dl_idle", 0) >= 3:
                text += f"（已 {int(self._dl_idle)}s 没有新数据）"
        else:
            self._set_progress_bar("indeterminate")
            message = str(data.get("message") or tr("准备下载…"))
            # 这两段确实没有字节进来（连 CDN、算 811 MiB 的 sha256），
            # 但用户要的是「在下什么」，不是「干等了 23 秒」。
            if phase == "verifying":
                text = tr("{msg}（{s}s，不会重复下载）").format(
                    msg=message, s=int(elapsed))
            else:
                text = tr("{msg}（{s}s）").format(msg=message, s=int(elapsed))
        try:
            self.model_hint.configure(text=text)
        except tk.TclError:
            pass

    def _on_model_progress(self, payload: dict) -> None:
        phase = payload.get("phase")
        if phase == "downloading":
            self._set_progress_bar("determinate", float(payload.get("percent") or 0))
        if phase == "downloading":
            conns = int(payload.get("connections") or 1)
            lanes = f" · {conns} 路并发" if conns > 1 else ""
            self.model_hint.configure(
                text=f"{payload['done_label']} / {payload['total_label']} · "
                     f"{payload.get('speed_label', '')}{lanes} · {payload.get('mirror', '')}"
            )
        elif phase == "done":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 100)
            self._refresh_model_status()
            self.status_label.configure(text="模型已下载完成")
            # 刚点完下载就去加载：这是他明确表达过的「我现在要用」，
            # 和「启动时自动加载」那个开关无关。
            self._start_model_load(auto=True)
        elif phase == "error":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 0)
            self.model_hint.configure(text=f"下载失败：{payload.get('error', '')}")
            self.download_btn.configure(state="normal")
        elif phase == "canceled":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 0)
            self.model_hint.configure(
                text=str(payload.get("message") or tr("已中断（下次会从断点继续）")))
            self.download_btn.configure(state="normal")
