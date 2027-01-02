"""跨页面的业务状态：语音识别模型（下载 / 加载）、扬声器通道开关。

收进两个 QObject：状态放在这里，变了就发信号，页面只负责按状态画。这样「语音识别」页、
首页的通道卡片、热键、托盘看到的永远是同一份状态。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal

from .. import asr_bench, gpulib, model_cleanup, speaker_models
from ..asr import SENSEVOICE
from ..engine import PHASE_ERROR, PHASE_IDLE, PHASE_READY, PHASE_RECORDING, EngineError
from ..i18n import tr
from ..models import ModelDownloader, model_status
from ..paths import human_mb
from ..settings import CLOUD_ASR, ONLINE_ASR
from ..ui_common import MODEL_MIRROR_NAMES
from .context import AppContext
from .small_models import small_models

if TYPE_CHECKING:
    from .vr.controller import VrController

log = logging.getLogger("ui.controllers")

#: 下载期间多久按下载器快照刷一次界面（连 CDN、校验时几十秒没有字节进来，不能只靠事件）
DOWNLOAD_POLL_MS = 200
IDLE_CHECK_MS = 30_000          # 「闲置卸模型」多久看一眼


@dataclass
class ModelView:
    """「语音识别模型」分区该显示什么。"""

    label: str = "…"
    hint: str = ""
    busy: bool = False            # 进度条走不确定态（来回跑）
    percent: float = 0.0
    can_download: bool = True
    can_cancel: bool = False
    load_text: str = "加载模型"
    can_load: bool = True


#: 缺显卡加速库 / 下好了要重启：识别页、首次运行与加载结果共用
GPU_MISSING_HINT = ("显卡加速库（vulkan）未下载，暂时用 CPU 识别。"
                    "到「语音识别」页点『下载模型』补齐。")
GPU_RESTART_HINT = "显卡加速库已就绪，重启程序后生效；现在用 CPU 识别。"


class ModelController(QObject):
    """`changed()`：ModelView 变了。`need_dialog(title, message)`：要弹提示。"""

    changed = Signal()
    loaded = Signal(dict)

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.view = ModelView()
        self.loading = False
        self._cancelled = False
        self._resume_speaker = False            # 重载前扬声器通道开着，加载完接上
        self._reload_pending = False            # 加载途中改了后端
        self._silent = False                    # 后台静默补下显卡加速库（不弹框）
        self.bench_text = ""                    # 识别页「测试哪个快」旁边那句
        self._dl_bytes: int | None = None
        self._dl_idle = 0.0
        self.downloader = ModelDownloader(on_progress=lambda d: ctx.bridge.post("model", d))
        self._timer = QTimer(self)
        self._timer.setInterval(DOWNLOAD_POLL_MS)
        self._timer.timeout.connect(self._poll_download)
        ctx.bridge.engine_event.connect(self._on_event)
        self._shown_loaded = False             # 界面上按「已加载」画的吗
        ctx.bridge.state.connect(self._on_state)
        self._idle_since: tuple[float, int] | None = None    # (从几时起闲着, 那时录过几次)
        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(IDLE_CHECK_MS)
        self._idle_timer.timeout.connect(self.check_idle)
        self._idle_timer.start()
        self.refresh()

    # ---------- 状态 ----------
    def _emit(self) -> None:
        self.changed.emit()

    def _on_state(self, _state: dict) -> None:
        """引擎自己也会加载模型（第一次按热键、扬声器通道、闲置后再开口），
        那几条路不发 `model_loaded`：对一下实际状态，免得页面上还停在「加载模型」。"""
        engine = self.ctx.engine
        if engine is None or self.loading or self.downloader.running:
            return
        if (engine.asr is not None) != self._shown_loaded:
            self.refresh()

    # ---------- 闲置卸载 ----------
    def check_idle(self, now: float | None = None) -> bool:
        """设了「闲置多久卸模型」时定时看一眼。返回这次有没有动手。"""
        minutes = int(self.ctx.settings.asr_idle_unload_min or 0)
        engine = self.ctx.engine
        if (minutes <= 0 or engine is None or engine.asr is None or self.loading
                or engine.phase not in (PHASE_IDLE, PHASE_READY, PHASE_ERROR)
                or engine.speaker_active()):
            self._idle_since = None
            return False
        now = time.monotonic() if now is None else now
        if self._idle_since is None or self._idle_since[1] != engine.takes:
            self._idle_since = (now, engine.takes)
            return False
        if now - self._idle_since[0] < minutes * 60:
            return False
        self._idle_since = None
        post = self.ctx.bridge.post

        def work() -> None:
            if engine.unload_if_idle():
                log.info("识别模型闲置 %d 分钟，已卸载", minutes)
                post("model_idle_unloaded", {})

        threading.Thread(target=work, name="model-idle", daemon=True).start()
        return True

    def _status(self) -> dict:
        """设置里选的那个识别模型的状态。"""
        s = self.ctx.settings
        return model_status(s.asr_backend, s.asr_model)

    def _qwen_ready(self) -> bool:
        """选的那个 Qwen3-ASR 在不在（测速用；和现在选的后端无关）。"""
        return bool(model_status("vulkan", self.ctx.settings.asr_model)["present"])

    def refresh(self) -> None:
        """按模型文件与引擎的当前状态重算一遍（不在下载中时）。"""
        wanted = self.ctx.settings.asr_backend
        status = self._status()
        v = self.view
        running = bool(self.downloader.running)
        engine = self.ctx.engine
        self._shown_loaded = engine is not None and engine.asr is not None
        gpu_missing = gpulib.needed(wanted)
        v.load_text = "加载模型"       # 测速、卸载之后别停在「加载中…」「重新加载」
        if wanted in ONLINE_ASR:
            # 在线识别：没有模型要下载，「加载」就是先连一次微软确认连得上
            loaded = engine is not None and engine.asr is not None
            v.label = tr("已连接 · Edge 在线识别") if loaded else tr("在线识别 · 无需下载")
            v.hint = "" if loaded else tr("不用下载模型；点「加载模型」会先连一次微软语音服务，确认连得上。")  # noqa: E501
            if wanted in CLOUD_ASR:
                v.label = tr("已连接 · 云端识别") if loaded else tr("在线识别 · 无需下载")
                v.hint = "" if loaded else tr("填好密钥后点「加载模型」，会先连一次确认能用；这一步不传声音。")  # noqa: E501
            v.busy, v.percent, v.can_download, v.can_cancel = False, 100.0 if loaded else 0.0, False, False  # noqa: E501
            v.load_text = "重新加载" if loaded else "加载模型"
        elif running:
            v.label = tr("正在下载 · {size}", size=status["size_label"])
            v.can_download = False
            v.can_cancel = not self._cancelled
        elif engine is not None and engine.asr is not None:
            backend = str(engine.asr_info.get("backend") or "")
            v.label = tr("已加载 · {backend} · {size}", backend=backend,
                         size=status["size_label"])
            v.hint = tr("下载完成 · 模型已加载（{backend}）· {size}",
                        backend=backend or "—", size=status["size_label"])
            v.busy, v.percent = False, 100.0
            v.load_text, v.can_download, v.can_cancel = "重新加载", False, False
            if gpu_missing:
                v.hint = tr(GPU_MISSING_HINT)
                v.can_download = True
            elif wanted == "vulkan" and gpulib.restart_required():
                v.hint = tr(GPU_RESTART_HINT)
        elif status["present"] and gpu_missing:
            v.label = tr("缺显卡加速库 · 需要 {size}", size=human_mb(gpulib.WHEEL_SIZE))
            v.hint = tr(GPU_MISSING_HINT)
            v.busy, v.percent, v.can_download, v.can_cancel = False, 0.0, True, False
        elif status["present"]:
            v.label = tr("已下载 · {size}", size=status["size_label"])
            v.hint = tr("下载完成 · {size} · 点「加载模型」开始用", size=status["size_label"])
            v.busy, v.percent, v.can_download, v.can_cancel = False, 100.0, False, False
        else:
            v.label = tr("未下载 · 需要 {size}", size=status["size_label"])
            v.hint = tr("点『下载模型』，支持断点续传")
            v.busy, v.percent, v.can_download, v.can_cancel = False, 0.0, True, False
        if self.loading:
            v.load_text, v.can_load = "加载中…", False
        else:
            v.can_load = True
        self._emit()

    @staticmethod
    def mirrors() -> list[tuple[str, str]]:
        """[(镜像名, 中文文案)]"""
        return [(str(m["name"]), str(m["label"])) for m in MODEL_MIRROR_NAMES]

    def delete_model(self) -> None:
        """删当前后端的识别模型文件；正在用就先卸掉。"""
        if self.loading or self.downloader.running:
            return
        engine = self.ctx.engine
        if engine is not None and engine.asr is not None:
            engine.unload()                          # 扬声器通道跟着停
            self.ctx.bridge.post("speaker_state", {"on": False, "quiet": True})
        s = self.ctx.settings
        model_cleanup.delete_asr(s.asr_backend, s.asr_model)

    def unload(self) -> bool:
        """手动把识别模型从内存里卸掉；扬声器通道开着的话，下次加载完接上。"""
        engine = self.ctx.engine
        if self.loading or engine is None or engine.asr is None:
            return False
        speaker = self.ctx.speaker
        if speaker is not None and speaker.active():
            self._resume_speaker = True
        engine.unload()
        self.ctx.bridge.post("speaker_state", {"on": False, "quiet": True})
        self.refresh()
        self.ctx.flash(tr("识别模型已从内存卸载；下次说话时自动加载"))
        return True

    # ---------- 加载 ----------
    def start_load(self, auto: bool = False, force: bool = False) -> None:
        """后台加载 ASR 会话（vulkan 首次约 3 s，cpu 约 0.7 s）。"""
        engine = self.ctx.engine
        if self.loading or engine is None:
            return
        status = self._status()
        if not status["present"]:
            if not auto and self.ctx.host is not None:
                body = tr("先点『下载模型』把识别模型下载下来（{size}），再加载。",
                          size=status["size_label"])
                self.ctx.host.choice("还没有模型", body, [("知道了", True, "primary")])
            return
        if auto and not force and engine.asr is not None:
            return                                      # 自动加载不打断已经在用的会话
        reload = engine.asr is not None                # 「重新加载」要真的重载
        speaker = self.ctx.speaker
        resume = reload and speaker is not None and speaker.active()
        self._resume_speaker = self._resume_speaker or resume
        self.loading = True
        self.ctx.flash("正在加载识别模型…")
        self.view.hint = tr("下载完成，正在加载模型…")
        self.view.load_text, self.view.can_load = "加载中…", False
        self._emit()
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                if reload:
                    engine.unload()                    # 扬声器通道跟着停，加载完接回
                    if resume:
                        post("speaker_state", {"on": False, "quiet": True})
                post("model_loaded", engine.load())
            except EngineError as exc:
                post("model_load_failed", {"message": str(exc), "auto": auto})
            except Exception as exc:
                log.exception("加载模型失败")
                post("model_load_failed", {"message": f"加载模型失败：{exc}", "auto": auto})

        threading.Thread(target=work, name="model-load", daemon=True).start()
        self._favor_ui_while_loading()

    def _favor_ui_while_loading(self) -> None:
        """加载模型时（显卡编译着色器、几百 MB 读盘）让界面线程优先：不然按钮、滚动都慢半拍。

        只抬高界面线程的优先级，加载结束（成功或失败）就还原；不是 Windows 就什么都不做。
        """
        import os

        if os.name != "nt":
            return
        import ctypes

        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        kernel.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        handle = kernel.GetCurrentThread()                 # 伪句柄，只在本线程有效
        if not kernel.SetThreadPriority(handle, 1):         # ABOVE_NORMAL
            return
        timer = QTimer(self)
        timer.setInterval(400)

        def settle() -> None:
            if self.loading:
                return
            timer.stop()
            kernel.SetThreadPriority(handle, 0)             # NORMAL
            timer.deleteLater()

        timer.timeout.connect(settle)
        timer.start()

    # ---------- 测速 ----------
    def bench_wanted(self) -> bool:
        """第一次显卡和 CPU 都能用时自动测一次。"""
        engine = self.ctx.engine
        # 测的是 Qwen3-ASR 显卡 / CPU 哪个快；选了 SenseVoice 就跟它没关系
        return (engine is not None and not self.ctx.settings.asr_recommended
                and self.ctx.settings.asr_backend not in (SENSEVOICE, *ONLINE_ASR)
                and not self.loading and not self.downloader.running
                and engine.phase != PHASE_RECORDING and self._qwen_ready()
                and gpulib.effective_backend("vulkan")[0] == "vulkan")

    @staticmethod
    def _bench_times(seconds: dict) -> str:
        """「显卡 0.62 s · CPU 1.65 s」。"""
        parts = []
        for backend, took in seconds.items():
            name = "CPU" if backend == "cpu" else tr("显卡")
            parts.append(f"{name} {took:.2f} s" if took is not None
                         else tr("{name}跑不起来", name=name))
        return " · ".join(parts)

    def _on_bench_step(self, payload: dict) -> None:
        name = "CPU" if payload.get("backend") == "cpu" else tr("显卡")
        text = tr("正在用内置语音测试{name}…", name=name)
        done = self._bench_times(payload.get("seconds") or {})
        self.bench_text = f"{text}（{done}）" if done else text
        self._emit()

    def start_bench(self, load_after: bool = False) -> bool:
        """后台测速。原来加载着模型（或 `load_after`）的话测完按结果加载回来。"""
        engine = self.ctx.engine
        if engine is None or self.loading or not self._qwen_ready():
            return False
        if engine.phase == PHASE_RECORDING:
            self.ctx.flash(tr("正在录音，停下来再测"))
            return False
        loaded = engine.asr is not None
        speaker = self.ctx.speaker
        self._resume_speaker = bool(loaded and speaker is not None and speaker.active())
        self.loading = True
        previous = self.ctx.settings.asr_recommended
        self.ctx.settings.asr_recommended = asr_bench.PENDING
        self.ctx.save_now()                    # 立刻落盘：万一测崩了，下次别再自动跑
        self.view.hint = tr("正在测试显卡和 CPU 哪个识别更快…")
        self.bench_text = tr("准备测试…")
        self.view.load_text, self.view.can_load = "加载中…", False
        self.ctx.flash(self.view.hint)
        self._emit()
        post = self.ctx.bridge.post

        def work() -> None:
            payload: dict = {"load": loaded or load_after, "previous": previous}
            try:
                if loaded:
                    engine.unload()
                    if self._resume_speaker:
                        post("speaker_state", {"on": False, "quiet": True})
                result = engine.benchmark()
                payload["recommended"] = result.recommended
                payload["seconds"] = result.seconds
                payload["both"] = len(result.seconds) > 1
            except Exception:
                log.exception("识别后端测速失败")
            finally:
                post("asr_bench", payload)

        threading.Thread(target=work, name="asr-bench", daemon=True).start()
        return True

    def _on_bench(self, payload: dict) -> None:
        self.loading = False
        s = self.ctx.settings
        best = str(payload.get("recommended") or "")
        s.asr_recommended = best or str(payload.get("previous") or "")
        if best and not s.asr_backend_picked and s.asr_backend != best:
            s.asr_backend = best
            self.ctx.settings_changed.emit("asr_backend")
        self.ctx.save_now()
        if not best:
            message = tr("测试没跑成，识别后端保持不变")
            self.bench_text = message
        else:
            name = "CPU" if best == "cpu" else tr("显卡")
            message = tr("测试完成：推荐用{name}识别", name=name)
            self.bench_text = f"{self._bench_times(payload.get('seconds') or {})}，{message}"
        self.refresh()
        self.ctx.flash(message)
        reload = self._reload_pending
        self._reload_pending = False
        if payload.get("load") or reload:
            self.start_load(auto=True, force=True)

    def refill_gpu(self) -> bool:
        """模型还在、只差显卡加速库（从旧版升上来会这样）：后台静默补下，不弹框。

        下好后 `_on_progress` 会把后端就地切回显卡；开始下载返回 True。
        """
        s = self.ctx.settings
        if not gpulib.needed(s.asr_backend) or not self._status()["present"]:
            return False
        if self.downloader.running:
            return False
        self._silent = True
        self.ctx.flash(tr("正在下载显卡加速库（约 17 MB），下好自动用显卡识别"))
        self.start_download(None)
        return True

    def auto_load(self) -> None:
        """启动就加载：省掉第一次按热键时的等待。"""
        if self.refill_gpu():
            return
        if self.bench_wanted() and self.start_bench(self.ctx.settings.auto_load_model):
            return
        engine = self.ctx.engine
        if (not self.ctx.settings.auto_load_model or engine is None
                or engine.asr is not None
                or not self._status()["present"]):
            return
        self.start_load(auto=True)

    def unload_for_backend_change(self) -> None:
        """识别后端改了：原来加载着的就按新后端重新加载一次。"""
        engine = self.ctx.engine
        if engine is not None and self.loading:
            log.info("后端已改，等本次加载结束后再重载")
            self._reload_pending = True
            return
        if engine is None or engine.asr is None:
            if not self.downloader.running:
                self.refresh()                  # 换到 vulkan 可能多出要下的加速库
            return
        log.info("识别后端变了，按新后端重载")
        self.start_load(auto=True, force=True)

    def model_changed(self, previous: str, mirror: str | None = None,
                      previous_backend: str = "") -> None:
        """Qwen3-ASR 换了大小：下载过就按新的重新加载；没下载过先问，不下就换回 `previous`。"""
        status, host = self._status(), self.ctx.host
        if status["present"] or host is None:
            self.unload_for_backend_change()
            return

        def after(ok: object) -> None:
            if ok:
                self.unload()                   # 下载期间不能一边写着 1.7B、一边用 0.6B 识别
                self.start_download(mirror)
                return
            self.ctx.settings.asr_model = previous
            if previous_backend:                # 连同在哪跑一起换回去
                self.ctx.settings.asr_backend = previous_backend
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("asr_model")
            if previous_backend:
                self.ctx.settings_changed.emit("asr_backend")
            self.refresh()

        host.choice(tr("下载这个识别模型？"),
                    tr("要下载 {size}（中断了可以接着下）。下载完之前不能识别语音。",
                       size=status["size_label"]),
                    [("现在下载", True, "primary"), ("先不换", False, "ghost")], after)

    def _on_loaded(self, info: dict) -> None:
        self.loading = False
        if self._reload_pending:
            self._reload_pending = False
            self.start_load(auto=True, force=True)
            return
        if self._resume_speaker and self.ctx.speaker is not None:
            self._resume_speaker = False
            self.ctx.speaker.set_enabled(True, quiet=True)
        backend = str(info.get("backend") or "")
        load_s = info.get("load_s") or 0
        warm = info.get("warmup_s") or 0
        self.refresh()
        self.view.label = tr("已加载 · {backend}", backend=backend)
        self.view.hint = tr("下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s",
                            backend=backend or "—", s=load_s, warm=warm)
        self._emit()
        note = str(info.get("backend_note") or "")
        if note:
            message = GPU_RESTART_HINT if note == "restart" else GPU_MISSING_HINT
            self.view.hint = tr(message)
            self.view.can_download = note == "missing"
            self._emit()
            self.ctx.flash(tr(message))
        else:
            self.ctx.flash(tr("模型就绪：{backend} · 加载 {s}s · 预热 {warm}s",
                              backend=backend, s=load_s, warm=warm))
        self.loaded.emit(info)

    def _on_load_failed(self, payload: dict) -> None:
        self.loading = False
        self._resume_speaker = False
        message = str(payload.get("message") or "加载模型失败")
        self.refresh()
        self.view.load_text = "加载模型"
        self._emit()
        self.ctx.flash(message)
        host = self.ctx.host
        if not payload.get("auto") and host is not None:
            host.when_free(
                lambda: host.choice("加载模型失败", message, [("知道了", True, "primary")]))
        if self._reload_pending:                # 失败的那次用的是旧后端：按新的再试
            self._reload_pending = False
            self.start_load(auto=True)

    # ---------- 下载 ----------
    def start_download(self, mirror: str | None) -> None:
        self._dl_bytes = None
        self._dl_idle = 0.0
        self._cancelled = False
        s = self.ctx.settings
        self.downloader.start(mirror, backend=s.asr_backend, model=s.asr_model)
        v = self.view
        v.can_download, v.busy, v.can_cancel = False, True, True
        v.hint = "开始下载…"
        self._emit()
        self._timer.start()

    def cancel_download(self) -> None:
        """中断：已下好的分片保留，下次点「下载模型」从断点续传。"""
        if not self.downloader.running:
            return
        self._cancelled = True
        try:
            self.downloader.cancel()
        except Exception as exc:                # noqa: BLE001
            log.info("中断下载失败：%s", exc)
            return
        self.view.can_cancel = False
        self.view.hint = tr("正在中断…（已下好的分片会保留，下次续传）")
        self._emit()

    def _poll_download(self) -> None:
        if not self.downloader.running:
            self._timer.stop()
            return
        try:
            data = self.downloader.snapshot()
        except Exception:                       # noqa: BLE001
            return
        phase = str(data.get("phase") or "idle")
        task = getattr(self.downloader, "task", None)
        started = float(getattr(task, "started_at", 0) or 0)
        elapsed = max(0.0, time.time() - started) if started else 0.0
        done_bytes = int(data.get("done_bytes") or 0)
        if done_bytes != self._dl_bytes:
            self._dl_bytes, self._dl_idle = done_bytes, 0.0
        else:
            self._dl_idle += DOWNLOAD_POLL_MS / 1000.0
        v = self.view
        v.can_cancel = not self._cancelled
        if phase == "downloading":
            v.busy, v.percent = False, float(data.get("percent") or 0)
            conns = int(data.get("connections") or 1)
            lanes = " · " + tr("{n} 路并发", n=conns) if conns > 1 else ""
            text = (f"{data.get('done_label', '')} / {data.get('total_label', '')}"
                    f" · {data.get('speed_label') or '—'}{lanes}"
                    f" · {data.get('mirror') or ''} · " + tr("已用 {s}s", s=int(elapsed)))
            total_bytes = int(data.get("total_bytes") or 0)
            if 0 < done_bytes < total_bytes and self._dl_idle >= 3:
                text += tr("（已 {s}s 没有新数据）", s=int(self._dl_idle))
        else:
            v.busy = True
            message = str(data.get("message") or tr("准备下载…"))
            # 连 CDN、算 sha256 时确实没有字节进来；告诉用户「在做什么」，不是「干等了多久」
            if phase == "verifying":
                text = tr("{msg}（{s}s，不会重复下载）").format(msg=message, s=int(elapsed))
            else:
                text = tr("{msg}（{s}s）").format(msg=message, s=int(elapsed))
        v.hint = text
        self._emit()

    def _on_progress(self, payload: dict) -> None:
        phase = payload.get("phase")
        v = self.view
        if phase == "done":
            self._timer.stop()
            self._cancelled = False
            silent, self._silent = self._silent, False
            self.refresh()
            warning = str(payload.get("warning") or "")
            self.ctx.flash(warning or "下载完成")
            engine = self.ctx.engine
            if engine is not None and engine.asr is not None:
                if (self.ctx.settings.asr_backend == "vulkan"
                        and str(engine.asr_info.get("backend") or "") != "vulkan"
                        and gpulib.restart_required()):
                    # 显卡库刚补下：重载一次，引擎在后台线程里就地注册 vulkan，不用重启
                    self.start_load(auto=True, force=True)
                return
            if silent and not self.ctx.settings.auto_load_model:
                return                          # 静默补的库：没让自动加载就先不加载
            # 刚点完下载就去加载：这是他明确表达过的「我现在要用」
            if self.bench_wanted() and self.start_bench(load_after=True):
                return
            self.start_load(auto=True)
        elif phase in ("error", "canceled"):
            self._timer.stop()
            self._cancelled = False
            silent, self._silent = self._silent, False
            v.busy, v.percent, v.can_download, v.can_cancel = False, 0.0, True, False
            if phase == "error":
                v.hint = tr("下载失败：{err}", err=payload.get("error", ""))
                if silent:
                    self.ctx.flash(v.hint)      # 没弹过框，失败了要说一声
            else:
                v.hint = str(payload.get("message") or tr("已中断（下次会从断点继续）"))
            self._emit()

    def _on_event(self, name: str, payload: dict) -> None:
        if name == "model":
            self._on_progress(payload or {})
        elif name == "model_loaded":
            self._on_loaded(payload or {})
        elif name == "model_idle_unloaded":
            self.refresh()
            self.ctx.flash(tr("识别模型闲置太久，已卸载省内存；下次说话时自动加载"))
        elif name == "model_load_failed":
            self._on_load_failed(payload or {})
        elif name == "asr_bench_step":
            self._on_bench_step(payload or {})
        elif name == "asr_bench":
            self._on_bench(payload or {})


class SpeakerController(QObject):
    """扬声器通道的开关。`listening_changed(bool)`：采集开始 / 停止了。

    `pin_requested()`：要把扬声器窗口叫出来（窗口在 P6 接上）。
    """

    listening_changed = Signal(bool)
    pin_requested = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._busy = threading.Lock()
        ctx.bridge.engine_event.connect(self._on_event)

    def active(self) -> bool:
        engine = self.ctx.engine
        try:
            return bool(engine.speaker_active()) if engine is not None else False
        except Exception:                       # noqa: BLE001
            return False

    def set_enabled(self, on: bool, quiet: bool = False) -> None:
        """设置页 / 首页的开关：勾上就开始采集，取消就停（后台线程里做，界面不卡）。

        quiet=True：不往状态栏写「已开始 / 已暂停」（调用方自己写了更准确的那句）。
        """
        engine = self.ctx.engine
        if engine is None:
            return
        post = self.ctx.bridge.post
        if not on:                              # 「关」立刻记下，不等采集线程
            self.ctx.settings.speaker_enabled = False
            self.ctx.settings.speaker_resume = False
            self.ctx.schedule_save()

        def work() -> None:
            if on:                              # 打开通道就把窗口一起摆出来（点过 × 也一样）
                post("speaker_pin_open", {})
            with self._busy:                    # 连着切几个场景：前一次开 / 关做完再轮到这次
                state = {"on": bool(on), "quiet": quiet, "forget": not on}
                if bool(on) == self.active():
                    post("speaker_state", {**state, "quiet": True})
                    return
                try:
                    result = engine.begin_speaker() if on else engine.end_speaker()
                except Exception as exc:        # noqa: BLE001 - 失败要回显，不能吞
                    post("error", {"message": f"扬声器切换失败：{exc}"})
                    return
                if not result.get("ok", True):
                    post("error", {"message": result.get("error") or "扬声器启动失败"})
                    post("speaker_state", {"on": False})
                else:
                    post("speaker_state", state)

        threading.Thread(target=work, name="speaker-channel", daemon=True).start()

    def restart(self) -> None:
        """换了监听设备：正在听就停掉按新设备重开。"""
        engine = self.ctx.engine
        if engine is None or not self.active():
            return
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                engine.end_speaker()
                result = engine.begin_speaker()
            except Exception as exc:            # noqa: BLE001
                post("error", {"message": f"扬声器切换失败：{exc}"})
                result = {"ok": False}
            post("speaker_state", {"on": bool(result.get("ok", True)), "quiet": True})

        threading.Thread(target=work, name="speaker-device", daemon=True).start()

    def toggle(self) -> None:
        """扬声器热键：没在听就叫出窗口并开始；在听就只停识别，窗口留着。"""
        engine = self.ctx.engine
        if engine is None:
            return
        post = self.ctx.bridge.post

        def work() -> None:
            if self.active():
                try:
                    result = engine.end_speaker()
                except Exception as exc:        # noqa: BLE001
                    post("error", {"message": f"扬声器切换失败：{exc}"})
                    return
                if not result.get("ok", True):
                    post("error", {"message": result.get("error") or "扬声器切换失败"})
                    return
                post("speaker_state", {"on": False, "forget": True})
                return
            post("speaker_pin_open", {})        # 窗口先摆出来，第一下就能看见在哪显示
            try:
                result = engine.begin_speaker()
            except Exception as exc:            # noqa: BLE001
                post("error", {"message": f"扬声器切换失败：{exc}"})
                return
            if not result.get("ok", True):
                post("error", {"message": result.get("error") or "扬声器启动失败"})
                post("speaker_state", {"on": False})
                return
            post("speaker_state", {"on": True})

        threading.Thread(target=work, name="toggle-speaker", daemon=True).start()

    def close_window(self) -> None:
        """点了扬声器窗口 / 字幕上的 ×：窗口收掉，扬声器识别整条通道也关掉。"""
        s = self.ctx.settings
        s.speaker_pin = False
        s.speaker_enabled = False
        self.set_enabled(False, quiet=True)
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("speaker_pin")
        self.ctx.settings_changed.emit("speaker_enabled")
        self.ctx.flash(tr("扬声器窗口已关闭，扬声器识别已停止"))

    def _on_event(self, name: str, payload: dict) -> None:
        if name == "toggle_speaker":
            self.toggle()
        elif name == "speaker_device":
            data = payload or {}
            if data.get("ok"):
                self.ctx.flash(tr("默认播放设备变了，扬声器通道已切到：{name}",
                                  name=data.get("device", "")))
            else:
                self.ctx.settings.speaker_enabled = False
                self.ctx.schedule_save()
                self.listening_changed.emit(False)
        elif name == "speaker_pin_open":
            self.ctx.settings.speaker_pin = True
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("speaker_pin")
            self.pin_requested.emit()
        elif name == "speaker_state":
            on = bool((payload or {}).get("on"))
            self.ctx.settings.speaker_enabled = on
            # 用户自己关的才忘掉；启动失败、设备掉了下次照样接
            if on or (payload or {}).get("forget"):
                self.ctx.settings.speaker_resume = on
            self.ctx.schedule_save()
            if not (payload or {}).get("quiet"):
                self.ctx.flash(tr("扬声器识别已开始（窗口已打开）") if on
                               else tr("扬声器识别已暂停，窗口保留；再按一次继续"))
            self.listening_changed.emit(on)


class VoiceModelController(QObject):
    """说话人识别模型（约 34 MB）：开着识别又用得上时自己下，扬声器通道页也能手动下 / 中断。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.percent = 0
        self.have = self.total = 0
        self.note = ""                          # 上次下载失败或中断的说明
        self._cancel: threading.Event | None = None
        self._declined = False                  # 用户按过中断：这次启动不再自己下
        ctx.bridge.engine_event.connect(self._on_event)
        # 老用户升级后：弹一次确认窗，问要不要换成中英通用的声纹模型
        QTimer.singleShot(6000, self._remind)

    def _remind(self) -> None:
        from .dialogs.voice_upgrade import show_voice_upgrade

        show_voice_upgrade(self.ctx)

    @property
    def busy(self) -> bool:
        return self._cancel is not None

    def ensure(self) -> None:
        """要认人了而模型还没有：后台下载。"""
        s = self.ctx.settings
        if not (s.saves_voices and s.history_enabled) or self.busy or self._declined:
            return
        if getattr(self.ctx.engine, "journal", None) is None:
            return
        info = speaker_models.status(s.speaker_embed)
        if info["installed"]:
            return
        self.ctx.flash(tr("正在下载说话人识别模型（{size}），装好后自动开始认人",
                          size=human_mb(info["total_bytes"])))
        self.start()

    def switched(self) -> None:
        """声纹模型换了：新的没下载就下；装好的由认人线程下一次用到时自己换、重算声纹。"""
        self._declined = False
        have = speaker_models.status(self.ctx.settings.speaker_embed)["installed"]
        if not self.busy and not have:
            self.start()
        self.changed.emit()

    def start(self) -> None:
        if self.busy:
            return
        cancel = self._cancel = threading.Event()
        self.note, self.percent, self.have, self.total = "", 0, 0, 0
        key = self.ctx.settings.speaker_embed
        post = self.ctx.bridge.post
        last = [-1]

        def progress(have: int, total: int) -> None:
            percent = int(have * 100 / max(1, total))
            if percent != last[0]:
                last[0] = percent
                post("speaker_model_progress", {"percent": percent, "have": have, "total": total})

        def work() -> None:
            from ..models import DownloadCanceled

            try:
                speaker_models.download(progress, cancel=cancel, key=key)
            except DownloadCanceled:
                post("speaker_model_done", {"canceled": True})
            except Exception as exc:            # noqa: BLE001
                log.warning("下载说话人识别模型失败：%s", exc)
                post("speaker_model_done", {"error": str(exc)})
            else:
                post("speaker_model_done", {})

        self.changed.emit()
        threading.Thread(target=work, name="speaker-model-download", daemon=True).start()

    def stop(self) -> None:
        if self._cancel is not None:
            self._declined = True
            self._cancel.set()

    def release(self) -> None:
        """把声纹模型从内存里放掉。"""
        journal = getattr(self.ctx.engine, "journal", None)
        if journal is not None:
            journal.drop_models()

    def delete(self) -> None:
        """删声纹模型。这次启动不再自动下回来。"""
        if self.busy:
            return
        self.release()
        self._declined = True
        self.note = ""
        model_cleanup.delete_speaker()

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "speaker_model_needed" or (name == "speaker_state" and data.get("on")):
            self.ensure()
        elif name == "speaker_model_progress" and self.busy:
            self.percent = int(data.get("percent") or 0)
            self.have, self.total = int(data.get("have") or 0), int(data.get("total") or 0)
            self.changed.emit()
        elif name == "speaker_embed_ready":
            lost = int(data.get("lost") or 0)
            self.ctx.flash(tr("声纹已按新模型重算：{n} 条", n=int(data.get("done") or 0))
                           + (tr("，{lost} 条没有试听片段已丢弃", lost=lost) if lost else ""))
            self.changed.emit()
        elif name == "speaker_model_done":
            self._cancel = None
            if data.get("error"):
                self.note = tr("下载失败：{err}", err=str(data["error"])[:80])
                self.ctx.flash(self.note)
            elif data.get("canceled"):
                self.note = tr("已中断（下次从断点继续）")
            else:
                journal = getattr(self.ctx.engine, "journal", None)
                if journal is not None:
                    journal.reset_models()
                self.ctx.flash(tr("说话人识别模型已就绪"))
            self.changed.emit()


def voice_models(ctx: AppContext) -> VoiceModelController:
    if ctx.voice_models is None:
        ctx.voice_models = VoiceModelController(ctx, parent=ctx)
    return ctx.voice_models


def ensure_controllers(ctx: AppContext) -> tuple[ModelController, SpeakerController]:
    """拿到（没有就建）挂在 ctx 上的两个控制器。引擎要先挂到 ctx 上再调。"""
    if ctx.models is None:
        ctx.models = ModelController(ctx, parent=ctx)
    if ctx.speaker is None:
        ctx.speaker = SpeakerController(ctx, parent=ctx)
    voice_models(ctx)
    small_models(ctx)
    if ctx.mic_watch is None:
        from .mic_watch import MicWatch

        ctx.mic_watch = MicWatch(ctx, parent=ctx)
    if ctx.stall_watch is None:
        from .stall_watch import UiStallWatch

        ctx.stall_watch = UiStallWatch(parent=ctx)
    if ctx.session is None:
        from .session import SessionStore

        ctx.session = SessionStore(ctx.bridge, parent=ctx)
    if ctx.hotkeys is None:
        from .hotkeys import HotkeyController

        ctx.hotkeys = HotkeyController(ctx, parent=ctx)
    if ctx.scenes is None:
        from .scenes import SceneController

        ctx.scenes = SceneController(ctx, parent=ctx)
    if ctx.local_api is None:
        from .local_api_ctl import LocalApiController

        ctx.local_api = LocalApiController(ctx, parent=ctx)
    if ctx.health is None:
        from .status import StatusController

        ctx.health = StatusController(ctx, parent=ctx)
    if ctx.mute_sync is None:
        from .mute_sync import MuteSyncController

        ctx.mute_sync = MuteSyncController(ctx, parent=ctx)
    if ctx.avatar_link is None:
        from .avatar_link import AvatarLinkController

        ctx.avatar_link = AvatarLinkController(ctx, parent=ctx)
    return ctx.models, ctx.speaker


def ensure_vr(ctx: AppContext) -> VrController:
    """拿到（没有就建）VR 总控。主窗口画出来之后才建：没开 VR 的人启动时不用等它。

    要在 `ensure_controllers` 之后调：连接状态写进状态点。
    """
    if ctx.vr is None:
        from .vr.controller import VrController

        ctx.vr = VrController(ctx, parent=ctx)
    return ctx.vr
