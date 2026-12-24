"""侧边栏四个状态点背后的数据：定时在后台线程里探测，翻译一项平时跟着实际结果走。

`start()` 之前什么都不探测（测试与截图脚本里不联网、不枚举进程）。
"""

from __future__ import annotations

import copy
import logging
import threading
import time

from PySide6.QtCore import QObject, Signal

from ..audio import list_devices
from ..hotkey import process_table
from ..i18n import tr
from ..models import model_status
from ..probes import (
    BAD,
    OK,
    WARN,
    Probe,
    asr_probe,
    check_translator,
    mic_probe,
    osc_probe,
    udp_port_owners,
)
from .context import AppContext

log = logging.getLogger("ui.status")

#: 主窗口看得见时多久重探一次
REFRESH_S = 3.0
NAMES = ("osc", "asr", "mt", "mic")


class StatusController(QObject):
    """`changed()`：`probes` 里有项变了。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.probes: dict[str, Probe] = {name: Probe(WARN, tr("还没检查")) for name in NAMES}
        self.probes["vr"] = Probe(WARN, tr("VR 功能未开启"))    # 由 VrController 写入
        self.started = False
        self._busy = False
        self._next = 0.0
        self._mt_key: tuple | None = None
        self._mt_check = 0                       # 只认最后一次检查的结果
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.saved.connect(self._on_saved)

    def start(self) -> None:
        self.started = True
        self.tick()

    def set(self, name: str, probe: Probe) -> None:
        if self.probes.get(name) != probe:
            self.probes[name] = probe
            self.changed.emit()

    # ---------- 周期探测 ----------
    def tick(self) -> None:
        """主窗口每帧都会调：到点了才真的探测。"""
        if not self.started or self.ctx.closing or time.monotonic() < self._next:
            return
        if self._mt_key != self._translation_key():
            self.check_translation()
        self.refresh()

    def refresh(self) -> None:
        if self._busy or not self.started:
            return
        self._busy = True
        self._next = time.monotonic() + REFRESH_S
        s = copy.copy(self.ctx.settings)
        engine = self.ctx.engine
        loaded = engine is not None and engine.asr is not None
        backend = str(engine.asr_info.get("backend") or "") if loaded and engine else ""
        loading = bool(self.ctx.models is not None and self.ctx.models.loading)
        asr_error = str(getattr(engine, "asr_error", "") or "")
        failed_on, mic_error = getattr(engine, "mic_error", None) or ("", "")
        if failed_on != s.mic_device_name:       # 换过设备了，旧的失败不算数
            mic_error = ""
        post = self.ctx.bridge.post

        def work() -> None:
            result: dict[str, Probe] = {}
            try:
                remote = not s.osc_enabled
                processes = {} if remote else process_table()
                owners = None if remote else udp_port_owners(int(s.osc_port))
                result["osc"] = osc_probe(s.osc_enabled, s.osc_host, int(s.osc_port),
                                          processes, owners)
                present = loaded or bool(
                    model_status(s.asr_backend, s.asr_model)["present"])
                result["asr"] = asr_probe(loaded, loading, asr_error, present, backend)
                result["mic"] = mic_probe(list_devices(), s.mic_device, s.mic_device_name,
                                          s.mic_hostapi, mic_error)
            except Exception as exc:             # noqa: BLE001 - 探测失败保留上一次的状态
                log.info("状态探测失败：%s", exc)
            post("status_probe", result)

        threading.Thread(target=work, name="status-probe", daemon=True).start()

    # ---------- 翻译 ----------
    def _translation_key(self) -> tuple:
        s = self.ctx.settings
        return (s.engine, s.base_url, s.model, s.api_key, s.deepl_api_key, s.google_api_key,
                s.microsoft_api_key, s.microsoft_region,
                s.translate_proxy, s.mt_local_enabled, s.ui_lang)

    def check_translation(self) -> None:
        """启动、改了翻译配置、点圆点时连一次端点；不带任何文本。"""
        if not self.started:
            return
        self._mt_key = self._translation_key()
        self._mt_check += 1
        if self.ctx.settings.mt_local_enabled:
            self._set_local()
            return
        ticket = self._mt_check
        s = copy.copy(self.ctx.settings)
        self.set("mt", Probe(WARN, tr("正在检查翻译端点…")))
        post = self.ctx.bridge.post

        def work() -> None:
            post("status_mt", {"ticket": ticket, "probe": check_translator(s)})

        threading.Thread(target=work, name="status-mt", daemon=True).start()

    def _set_local(self) -> None:
        engine = self.ctx.engine
        service = getattr(engine, "_local_engine", None)
        if service is not None and service.running:
            self.set("mt", Probe(OK, tr("本地翻译模型运行中")))
        else:
            self.set("mt", Probe(WARN, tr("本地翻译模型还没启动")))

    def _on_saved(self) -> None:
        if self.started and self._mt_key != self._translation_key():
            self.check_translation()
        self._next = 0.0

    def _on_event(self, name: str, payload: object) -> None:
        data = payload if isinstance(payload, dict) else {}
        if name == "status_probe":
            self._busy = False
            for key, probe in data.items():
                self.set(key, probe)
        elif name == "status_mt":
            if data.get("ticket") == self._mt_check:
                self.set("mt", data["probe"])
        elif name == "published":
            if data.get("translate_ms"):         # 缓存命中是 0：没问过端点，不算数
                self.set("mt", Probe(OK, tr("最近一次翻译成功（{ms} ms）",
                                            ms=int(data["translate_ms"]))))
        elif name == "untranslated":
            engine = self.ctx.engine
            detail = str(getattr(getattr(engine, "_translator", None), "last_error", "") or "")
            self.set("mt", Probe(BAD, detail or tr("最近一次翻译失败")))
        elif (name in ("mt_local_done", "mt_local_load_done", "local_model") and self.started
              and self.ctx.settings.mt_local_enabled):
            self._set_local()
