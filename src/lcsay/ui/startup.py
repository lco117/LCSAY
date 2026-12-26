"""启动收尾：上次更新结果、首次设置向导、首次运行下模型、自动加载、密钥没存上的警告。

所有对话框都是回调式的，经 `OverlayHost.when_free` 排队，互相不顶掉。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from .. import gpulib
from ..i18n import tr
from ..models import NEMOTRON_EN, model_status
from .context import AppContext
from .dialogs.wizard import Wizard
from .main_window import MainWindow
from .pages import page_index
from .updates import UpdateController

log = logging.getLogger("ui.startup")

AUTO_LOAD_DELAY_MS = 500
CHECKS_DELAY_MS = 900
#: 向导关掉后隔一拍再问要不要下模型
AFTER_WIZARD_MS = 400


class StartupController(QObject):
    def __init__(self, ctx: AppContext, window: MainWindow, updates: UpdateController,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window = window
        self.updates = updates
        self.wizard: Wizard | None = None
        self._secret_warned = False
        self._asking_model = False
        self._timers: list[QTimer] = []
        ctx.wizard_requested.connect(self.start_wizard)
        ctx.bridge.engine_event.connect(self._on_event)

    def _later(self, ms: int, slot) -> None:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(slot)
        timer.start(ms)
        self._timers.append(timer)

    def start(self) -> None:
        self._later(AUTO_LOAD_DELAY_MS, self._auto_load)
        self._later(CHECKS_DELAY_MS, self.after_start_checks)
        self.updates.schedule_check()

    def close(self) -> None:
        for timer in self._timers:
            timer.stop()
        for signal, slot in ((self.ctx.wizard_requested, self.start_wizard),
                             (self.ctx.bridge.engine_event, self._on_event)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def _auto_load(self) -> None:
        if self.ctx.models is not None:
            self.ctx.models.auto_load()

    def after_start_checks(self) -> None:
        """启动后「先问什么」的顺序：没走过向导就先走向导，再问模型。"""
        self.updates.report_last_failure()
        if not self.ctx.settings.wizard_done:
            self.start_wizard()
        else:
            self.first_run_check()
        # 本地翻译模型开着但服务没起：说一声它会在第一次说话时加载
        if self.ctx.settings.mt_local_enabled and self.ctx.engine is not None:
            try:
                service = self.ctx.engine.local_status().get("service") or {}
                running = bool(service.get("running"))
            except Exception:                   # noqa: BLE001
                running = False
            if not running:
                self.ctx.flash(tr("本地翻译模型还没加载：第一次按说话热键时会自动加载"))

    # ---------- 向导 ----------
    def start_wizard(self) -> None:
        if self.wizard is not None:
            self.wizard.render()
            return
        try:
            wizard = Wizard(self.ctx, self.window, parent=self)
            wizard.finished.connect(self._on_wizard_done)
            self.wizard = wizard
            wizard.render()
        except Exception as exc:
            log.warning("向导打不开（跳过）：%s", exc, exc_info=True)
            self.wizard = None
            self._on_wizard_done(True)

    def _on_wizard_done(self, skipped: bool) -> None:
        wizard, self.wizard = self.wizard, None
        if wizard is not None:
            wizard.deleteLater()
        self.ctx.settings.wizard_done = True
        self.ctx.schedule_save()
        if skipped:
            self.ctx.flash(tr("向导已跳过（「通用与关于」页可以重看）"))
        self._later(AFTER_WIZARD_MS, self.first_run_check)

    # ---------- 首次运行 ----------
    def first_run_check(self) -> None:
        """没有模型就问一次要不要现在下。"""
        host = self.ctx.host
        models = self.ctx.models
        if host is None or models is None or self._asking_model or models.downloader.running:
            return
        sensevoice = self.ctx.settings.asr_backend == "sensevoice"
        size = self.ctx.settings.asr_model
        status = model_status(self.ctx.settings.asr_backend, size)
        present = status["present"]
        if present and not gpulib.needed(self.ctx.settings.asr_backend):
            return
        self._asking_model = True
        if not present:                         # 留一条线索：下次再有人说「明明有模型」时查得到
            from ..models import _hf_hub_dirs, qwen3_target

            log.info("没找到识别模型（后端 %s）：数据目录 %s；HF 缓存找过 %s；用户目录 %s",
                     self.ctx.settings.asr_backend, qwen3_target(size),
                     [str(p) for p in _hf_hub_dirs()], Path.home())

        def after(ok: object) -> None:
            self._asking_model = False
            if not ok:
                return
            index = page_index("asr")
            self.window.show_page(index)
            combo = getattr(self.window.pages[index], "mirror_combo", None)
            models.start_download(combo.currentData() if combo is not None else None)

        if present:
            title = "需要下载显卡加速库"
            body = "用显卡识别（vulkan）还需要下载约 17 MB 的加速库；不下载的话暂时用 CPU 识别。\n也可以稍后到「语音识别」页点『下载模型』。"  # noqa: E501
        elif sensevoice:
            title = "需要下载识别模型"
            body = "SenseVoice 模型约 231 MiB（支持断点续传），只用 CPU，不占显卡。\n下载完就能开始说话，也可以稍后到「语音识别」页点『下载模型』。"  # noqa: E501
        elif size == NEMOTRON_EN.key:
            title = "需要下载识别模型"
            body = tr("本地原生流式识别需要下载 Nemotron 3 英语模型（{size}）。也可以稍后到「语音识别」页下载。",  # noqa: E501
                      size=status["size_label"])
        elif size == "nemotron":
            title = "需要下载识别模型"
            body = tr("本地原生流式识别需要下载 Nemotron 3.5 多语言模型（{size}）。也可以稍后到「语音识别」页下载。",  # noqa: E501
                      size=status["size_label"])
        elif size != "0.6b":
            title = "需要下载识别模型"
            body = tr("选的识别模型 Qwen3-ASR {model} 还没下载（{size}，中断了可以接着下）。\n也可以稍后到「语音识别」页下载，或在那里换回 0.6B。",  # noqa: E501
                      model=size.upper(), size=status["size_label"])
        else:
            title = "需要下载识别模型"
            body = "首次运行需要下载 Qwen3-ASR 模型（约 811 MiB，支持断点续传）；用显卡识别（vulkan）时另带约 17 MB 的加速库。\n下载完就能开始说话，也可以稍后到「语音识别」页点『下载模型』。"  # noqa: E501
        host.when_free(lambda: host.choice(
            title, body,
            [("现在下载", True, "primary"), ("稍后", False, "ghost")],
            on_done=after))

    # ---------- 事件 ----------
    def _warn_secret_not_saved(self, why: str) -> None:
        """DPAPI 加密失败：密钥没有写进配置文件。说清楚，每个会话只弹一次。"""
        log.warning("API 密钥没有保存（加密失败）：%s", why)
        host = self.ctx.host
        if self._secret_warned or host is None:
            return
        self._secret_warned = True
        host.when_free(lambda: host.choice(
            "API 密钥没有保存",
            "系统加密（Windows DPAPI）失败，所以没有把 API 密钥写进配置文件（我们不会把密钥以明文存盘）。本次运行里它仍然可用，但下次启动需要重新填写。",  # noqa: E501
            [("知道了", True, "primary")]))

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "secret_error":
            self._warn_secret_not_saved(str(data.get("why", "")))
        elif name == "need_model" and self.wizard is None:
            self.first_run_check()              # 开始说话时发现没模型：直接问要不要下
