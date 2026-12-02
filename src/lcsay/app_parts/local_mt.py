"""本地翻译模型（下载/加载/切换）"""

from __future__ import annotations

import logging
import threading

from ..i18n import tr
from ..settings import (
    ENGINE_INDEX,
    ENGINE_LOCAL,
    ENGINE_PRESETS,
    LOCAL_QUANTS,
)

log = logging.getLogger("app")


class LocalMtMixin:
    """本地翻译模型（下载/加载/切换）（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 翻译页：本地翻译模型分区 ----------
    def _quant_label(self, key: str) -> str:
        info = LOCAL_QUANTS.get(key) or LOCAL_QUANTS["standard"]
        return f"{tr(info['label'])}（{info['size_text']}，显存 {info['vram_text']}）"

    def _refresh_mt_local_labels(self) -> None:
        info = LOCAL_QUANTS.get(self.settings.mt_local_quant) or LOCAL_QUANTS["standard"]
        engine_info: dict = {}
        try:
            engine_info = self.engine.local_status()
        except Exception:  # noqa: BLE001
            engine_info = {}
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            installed = bool((engine_info.get("model") or {}).get("installed"))
            percent = 100.0 if installed else float(getattr(self, "_mt_percent", 0.0) or 0.0)
            try:
                bar.configure(value=percent)
            except Exception:  # noqa: BLE001
                pass
        label = getattr(self, "mt_size_label", None)
        if label is not None:
            label.configure(text=tr("文件 {size} · 加载后约占用 {vram} 显存").format(
                size=info["size_text"], vram=info["vram_text"]))
        var = getattr(self, "mt_quant_var", None)
        if var is not None:
            var.set(self._quant_label(self.settings.mt_local_quant))
        state = getattr(self, "mt_state_label", None)
        if state is not None:
            info = engine_info
            model = info.get("model") or {}
            runtime = info.get("runtime") or {}
            service = info.get("service") or {}
            parts = [
                tr("模型已下载") if model.get("installed") else tr("模型未下载"),
                tr("运行时已安装") if runtime.get("installed") else tr("运行时未安装"),
                (tr("服务运行中（端口 {port}）").format(port=service.get("port", 0))
                 if service.get("running") else tr("服务未运行")),
            ]
            state.configure(text=" · ".join(parts))

    def _mt_local_notice(self, action: str) -> None:
        """下载/加载/卸载入口。运行时与模型下载的落地实现排在下一批。"""
        text = {
            "download": tr("需要先下载推理运行时（约 30 MB），再下载模型文件。"),
            "load": tr("加载需要已下载的模型与运行时；这一版先把界面与配置接好。"),
            "unload": tr("当前没有已加载的本地模型。"),
        }.get(action, "")
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass
        log.info("本地翻译模型：%s", action)

    # ---------- 本地翻译模型：下载 / 加载 / 卸载 ----------
    def _apply_local_visibility(self) -> None:
        """「使用本地翻译模型」开关：云端那三行与本地那一块互斥显示。"""
        var = self.vars.get("mt_local_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.mt_local_enabled)
        for label, widget in getattr(self, "_remote_rows", []):
            try:
                holder = label.master
                holder.grid_remove() if enabled else holder.grid()
            except Exception:                   # noqa: BLE001
                pass
            try:
                widget.grid_remove() if enabled else widget.grid()
            except Exception:                   # noqa: BLE001
                pass
        local = getattr(self, "mt_local_frame", None)
        if local is not None:
            try:
                local.grid() if enabled else local.grid_remove()
            except Exception:                   # noqa: BLE001
                pass

    def _sync_engine_widgets(self) -> None:
        """把 settings 里那套端点写回控件（本地/云端切换之后调用）。"""
        preset = ENGINE_PRESETS.get(self.settings.engine) or ENGINE_PRESETS[ENGINE_INDEX]
        var = getattr(self, "engine_var", None)
        if var is not None:
            try:
                var.set(tr(preset["label"]))
            except Exception:                   # noqa: BLE001
                pass
        for key in ("base_url", "model", "api_key"):
            widget_var = self.vars.get(key)
            if widget_var is not None:
                try:
                    widget_var.set(getattr(self.settings, key, ""))
                except Exception:               # noqa: BLE001
                    pass

    def _switch_translate_profile(self, local: bool) -> None:
        """开关一动就把端点配置换过去：云端那份先记住，切回来原样还原。"""
        if local:
            if self.settings.engine != ENGINE_LOCAL:
                self._remote_profile = {
                    "engine": self.settings.engine,
                    "base_url": self.settings.base_url,
                    "model": self.settings.model,
                    "api_key": self.settings.api_key,
                }
            self.settings.apply_engine_preset(ENGINE_LOCAL)
        else:
            saved = getattr(self, "_remote_profile", None) or {"engine": ENGINE_INDEX}
            self.settings.apply_engine_preset(saved.get("engine") or ENGINE_INDEX)
            for field in ("base_url", "model", "api_key"):
                value = saved.get(field)
                if value:
                    setattr(self.settings, field, value)
        self._sync_engine_widgets()
        self._schedule_save()

    def _mt_local_download(self) -> None:

        if getattr(self, "_mt_downloading", False):
            return
        self._mt_downloading = True
        # 每次下载一个全新的事件：上一次按过中断不能把这一次立刻掐掉
        self._mt_cancel = threading.Event()
        cancel = self._mt_cancel
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(True)
        quant = self.settings.mt_local_quant

        def reporter(stage: str):
            def progress(have: int, total: int) -> None:
                self.events.put(("mt_local_bytes",
                                 {"stage": stage, "have": have, "total": total}))
            return progress

        def work() -> None:
            from ..models import DownloadCanceled

            try:
                from ..local_models import download_model, ensure_runtime

                payload = {"step": "runtime"}
                self.events.put(("mt_local_progress", payload))
                runtime = ensure_runtime(reporter("runtime"), cancel=cancel)
                payload = {"step": "model"}
                self.events.put(("mt_local_progress", payload))
                model = download_model(quant, reporter("model"), cancel=cancel)
                self.events.put(("mt_local_done", {"ok": True, "runtime": runtime,
                                                   "model": model}))
            except DownloadCanceled:
                self.events.put(("mt_local_done",
                                 {"ok": False, "canceled": True, "error": tr("已中断")}))
            except Exception as exc:            # noqa: BLE001
                self.events.put(("mt_local_done", {"ok": False, "error": str(exc)}))

        threading.Thread(target=work, name="mt-local-download", daemon=True).start()
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=0)
            except Exception:                   # noqa: BLE001
                pass
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            try:
                text_label.configure(text="0%")
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=tr("正在下载推理运行时（约 30 MB）…"))
        except Exception:  # noqa: BLE001
            pass

    def _mt_local_cancel(self) -> None:
        """中断本地模型/运行时的下载：已下好的部分保留，下次续传。"""
        event = getattr(self, "_mt_cancel", None)
        if event is None or not getattr(self, "_mt_downloading", False):
            return
        event.set()
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(False)
        label = getattr(self, "mt_progress_text", None)
        if label is not None:
            try:
                label.configure(text=tr("正在中断…（已下好的部分会保留）"))
            except Exception:                   # noqa: BLE001
                pass

    def _mt_local_load(self) -> None:

        if getattr(self, "_mt_loading", False):
            return
        self._mt_loading = True

        def work() -> None:
            try:
                result = self.engine.load_local_model()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            self.events.put(("mt_local_load_done", result))

        threading.Thread(target=work, name="mt-local-load", daemon=True).start()
        try:
            self.status_label.configure(text=tr("正在加载本地模型（首次约 3~8 秒）…"))
        except Exception:  # noqa: BLE001
            pass

    def _mt_local_unload(self) -> None:
        result = self.engine.unload_local_model()
        self._mt_loading = False
        self._refresh_mt_local_labels()
        try:
            self.status_label.configure(
                text=(
                    tr("已卸载本地模型") if result.get("was_running")
                    else tr("当前没有已加载的本地模型。")
                )
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_mt_local_progress(self, payload: dict) -> None:
        step = (payload or {}).get("step")
        self._mt_stage = step
        text = tr("正在下载推理运行时（约 30 MB）…") if step == "runtime" else tr(
            "正在下载模型文件（1.13~1.45 GB，取决于档位）…")
        bar = getattr(self, "mt_progress", None)
        if bar is not None:                     # 换阶段：条归零，别让 100% 挂着
            try:
                bar.configure(value=0)
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=text)
        except Exception:                       # noqa: BLE001
            pass

    def _on_mt_local_bytes(self, payload: dict) -> None:
        """下载字节进度：进度条 + 「阶段 已下/总量 MB · 百分比」。"""
        stage = payload.get("stage") or getattr(self, "_mt_stage", "")
        total = max(1, int(payload.get("total") or 1))
        have = int(payload.get("have") or 0)
        percent = min(100.0, have / total * 100.0)
        self._mt_percent = percent            # 换主题时按这个值画回去
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=percent)
            except Exception:                   # noqa: BLE001
                pass
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            name = tr("推理运行时") if stage == "runtime" else tr("模型文件")
            try:
                text_label.configure(
                    text=f"{name} {have / 1048576:.1f} / "
                         f"{total / 1048576:.1f} MB · {percent:.0f}%")
            except Exception:                   # noqa: BLE001
                pass

    def _on_mt_local_done(self, payload: dict) -> None:
        self._mt_downloading = False
        self._mt_cancel = None
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(False)
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=100 if payload.get("ok") else 0)
            except Exception:                   # noqa: BLE001
                pass
        canceled = bool(payload.get("canceled"))
        self._mt_percent = 100.0 if payload.get("ok") else 0.0
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            try:
                if payload.get("ok"):
                    text_label.configure(text="")
                elif canceled:
                    text_label.configure(text=tr("已中断（下次从断点继续）"))
                else:
                    text_label.configure(text=tr("下载失败：{err}").format(
                        err=str(payload.get("error"))[:80]))
            except Exception:                   # noqa: BLE001
                pass
        self._refresh_mt_local_labels()
        if canceled:
            try:
                self.status_label.configure(text=tr("已中断本地模型的下载"))
            except Exception:                   # noqa: BLE001
                pass
            return
        if payload.get("ok"):
            runtime = payload.get("runtime") or {}
            model = payload.get("model") or {}
            text = tr("下载完成：运行时 {tag}，模型 {size}").format(
                tag=runtime.get("tag") or tr("已安装"),
                size=f"{int(model.get('bytes', 0)) / 1073741824:.2f} GB")
        else:
            text = tr("下载失败：{err}").format(err=str(payload.get("error"))[:90])
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass

    def _on_mt_local_load_done(self, payload: dict) -> None:
        self._mt_loading = False
        self._refresh_mt_local_labels()
        if payload.get("ok"):
            self.settings.apply_engine_preset("local")
            self.settings.base_url = payload.get("base_url") or self.settings.base_url
            self._schedule_save()
            if hasattr(self, "engine_var"):
                self.engine_var.set(tr(ENGINE_PRESETS["local"]["label"]))
                if hasattr(self, "vars"):
                    self.vars["base_url"].set(self.settings.base_url)
                    self.vars["model"].set(self.settings.model)
            text = tr("本地翻译服务已就绪（端口 {port}，{s} 秒）").format(
                port=payload.get("port", 0), s=payload.get("ready_s", 0))
        else:
            text = tr("加载失败：{err}").format(err=str(payload.get("error"))[:90])
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass
