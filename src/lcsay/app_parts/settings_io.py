"""设置与控件互转、保存、设备/模型状态刷新"""

from __future__ import annotations

import logging
import threading
import tkinter as tk

from ..audio import list_devices
from ..hotkey import (
    canonical,
)
from ..i18n import language_label, tr, untr
from ..models import model_status
from ..paths import models_dir
from ..settings import (
    ENGINE_LOCAL,
    ENGINE_PRESETS,
    LANG_LABELS,
    LOCAL_QUANTS,
    Settings,
)
from ..theme import (
    palette_for,
)
from .common import (
    BACKEND_LABELS,
    BACKEND_VALUES,
    CLIP_MODE_LABELS,
    CLIP_MODE_VALUES,
    ENGINE_VALUES,
    HOTKEY_DEFAULTS,
    HOTKEY_ROWS,
    MODE_LABELS,
    MODE_VALUES,
    OCR_CLIP_LABELS,
    OVERLAY_SIZE_LABELS,
    OVERLAY_SIZE_VALUES,
    OVERLAY_THEME_LABELS,
    OVERLAY_THEME_VALUES,
    PASTE_WHEN_LABELS,
    PASTE_WHEN_VALUES,
    SAVE_DEBOUNCE_MS,
    SEP_LABELS,
    SEP_VALUES,
)

log = logging.getLogger("app")


class SettingsIoMixin:
    """设置与控件互转、保存、设备/模型状态刷新（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 值 <-> 控件 ----------
    def _load_into_widgets(self) -> None:
        s = self.settings
        for key, var in self.vars.items():
            value = getattr(s, key, None)
            try:
                if isinstance(var, tk.BooleanVar):
                    var.set(bool(value))
                elif isinstance(var, tk.IntVar):
                    var.set(int(value or 0))
                else:
                    var.set("" if value is None else str(value))
            except (tk.TclError, ValueError):
                pass
        # 热键：存进去的一律是规范写法（Ctrl → Shift → Alt → Win），老配置顺手升级
        for key, _label in HOTKEY_ROWS:
            spec = canonical(getattr(s, key, "") or "") or canonical(HOTKEY_DEFAULTS[key])
            setattr(s, key, spec)
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(spec)
                except tk.TclError:
                    pass
        self.mode_var.set(tr(MODE_LABELS.get(s.mode, MODE_LABELS["ptt"])))
        self.backend_var.set(tr(BACKEND_LABELS.get(s.asr_backend, BACKEND_LABELS["cpu"])))
        self.engine_var.set(tr(ENGINE_PRESETS.get(s.engine, ENGINE_PRESETS["index"])["label"]))
        self.source_var.set(f"{s.source_lang} {tr(LANG_LABELS.get(s.source_lang, s.source_lang))}")
        self.target_var.set(f"{s.target_lang} {tr(LANG_LABELS.get(s.target_lang, s.target_lang))}")
        self.sep_var.set(tr(SEP_LABELS.get(s.separator, SEP_LABELS["nl"])))
        self.log_level_var.set(str(s.log_level or "INFO"))
        self.lang_var.set(f"{s.ui_lang} {language_label(s.ui_lang)}")
        self.overlay_size_var.set(tr(OVERLAY_SIZE_LABELS.get(s.overlay_size, "中")))
        self.overlay_theme_var.set(tr(OVERLAY_THEME_LABELS.get(s.overlay_theme, "跟随主界面")))
        self.clip_mode_var.set(tr(CLIP_MODE_LABELS.get(s.clipboard_mode, "译文")))
        self.paste_when_var.set(PASTE_WHEN_LABELS.get(
            s.clipboard_paste_when, "会话结束时粘一次"))
        self.prompt_text.delete("1.0", "end")
        self.prompt_text.insert("1.0", s.system_prompt or "")
        self.hotword_text.delete("1.0", "end")
        self.hotword_text.insert("1.0", s.hotwords or "")
        self._refresh_hotword_status()
        self._set_hotword_dirty(False)
        speaker_src = getattr(self, "speaker_source_var", None)
        if speaker_src is not None:
            speaker_src.set(f"{s.speaker_source_lang} " + (
                tr("自动") if s.speaker_source_lang == "auto"
                else tr(LANG_LABELS.get(s.speaker_source_lang, s.speaker_source_lang))))
        speaker_dst = getattr(self, "speaker_target_var", None)
        if speaker_dst is not None:
            speaker_dst.set(
                f"{s.speaker_target_lang} "
                f"{tr(LANG_LABELS.get(s.speaker_target_lang, s.speaker_target_lang))}")
        clip_var = getattr(self, "ocr_clip_var", None)
        if clip_var is not None:
            clip_var.set(tr(OCR_CLIP_LABELS.get(s.ocr_clipboard_mode, "识别原文")))
        ocr_var = getattr(self, "ocr_lang_var", None)
        if ocr_var is not None:
            ocr_var.set(
                f"{s.ocr_source_lang} "
                f"{tr(LANG_LABELS.get(s.ocr_source_lang, s.ocr_source_lang))}")
        if hasattr(self, "_refresh_mt_local_labels"):
            self._refresh_mt_local_labels()
        if hasattr(self, "_refresh_speaker_device"):
            self._refresh_speaker_device()
        if hasattr(self, "_refresh_ocr_labels"):
            self._refresh_ocr_labels()
        if hasattr(self, "_apply_local_visibility"):
            self._apply_local_visibility()
        if hasattr(self, "_apply_ocr_visibility"):
            self._apply_ocr_visibility()
        if hasattr(self, "_apply_hotword_visibility"):
            self._apply_hotword_visibility()
        self.mirror_var.set("")
        self._refresh_devices()
        self._refresh_model_status()

    def _refresh_devices(self) -> None:
        """刷新驱动列表与麦克风列表（麦克风按当前驱动过滤）。"""
        devices = list_devices()
        self._devices = devices
        self._loading_devices = True
        try:
            hosts = []
            for device in devices:
                if device["hostapi"] not in hosts:
                    hosts.append(device["hostapi"])
            # 常用顺序靠前：WASAPI 延迟最低，其次 DirectSound、MME，WDM-KS 兼容性最差
            order = ["Windows WASAPI", "Windows DirectSound", "MME", "Windows WDM-KS"]
            hosts.sort(key=lambda h: order.index(h) if h in order else len(order))
            self.host_combo["values"] = hosts

            want = (self.settings.mic_hostapi or "").strip()
            if want not in hosts:
                current = next((d for d in devices if d["index"] == self.settings.mic_device), None)
                want = current["hostapi"] if current else (hosts[0] if hosts else "")
            if want:
                self.host_var.set(want)
            self._refresh_device_list()
        finally:
            self._loading_devices = False

    def _refresh_device_list(self) -> None:
        """按当前驱动列出麦克风（不再带 [hostapi] 后缀，也不再有同名重复项）。"""
        host = self.host_var.get()
        devices = [d for d in getattr(self, "_devices", []) if d["hostapi"] == host]
        self._host_devices = devices
        self.device_combo["values"] = [tr("系统默认")] + [
            f"{d['index']}: {d['name']}" for d in devices]
        current = self.settings.mic_device
        if current is None or current < 0:
            self.device_combo.current(0)
            return
        for i, device in enumerate(devices):
            if device["index"] == current:
                self.device_combo.current(i + 1)
                return
        self.device_combo.current(0)

    def _on_host_change(self) -> None:
        if getattr(self, "_loading_devices", False):
            return
        self.settings.mic_hostapi = self.host_var.get()
        self._refresh_device_list()
        self._schedule_save()

    def _model_hint_text(self) -> str:
        """模型区那行提示现在写的是什么（换主题时要原样搬过去）。"""
        label = getattr(self, "model_hint", None)
        if label is None:
            return ""
        try:
            return str(label.cget("text") or "")
        except Exception:                       # noqa: BLE001
            return ""

    def _restore_model_progress(self, note: str = "") -> None:
        """重建之后把下载进度条与那行提示放回去。

        正在下载：直接按下载器当前快照重画一次（不重开线程，也不从 0 开始）；
        已经下好了：满格 —— 换一次浅色主题不该看起来像「又要重下一遍」。
        """
        try:
            running = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            running = False
        if running:
            self._bar_mode = ""                 # 让 _set_progress_bar 重新设一次模式
            self._refresh_download_status()
            self._refresh_download_cancel()
            return
        try:
            present = bool(model_status()["present"])
        except Exception:                       # noqa: BLE001
            present = False
        percent = 100.0 if present else float(getattr(self, "_dl_percent", 0.0) or 0.0)
        if percent:
            self._set_progress_bar("determinate", percent)
        if note:
            try:
                self.model_hint.configure(text=note)
            except Exception:                   # noqa: BLE001
                pass

    def _refresh_model_status(self) -> None:
        status = model_status()
        mirrors = status["mirrors"]
        self.mirror_combo["values"] = [tr(m["label"]) for m in mirrors]
        if not self.mirror_var.get():
            self.mirror_var.set(tr(mirrors[0]["label"]))
        downloading = False
        try:
            downloading = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            downloading = False
        if downloading:
            # 下载线程才是这条提示的主人：这里只把按钮状态摆对，别去改进度条
            self.model_label.configure(text=tr("正在下载 · {size}", size=status["size_label"]))
            self.download_btn.configure(state="disabled")
            self._refresh_download_cancel()
            self._refresh_hotword_status()
            return
        if self.engine.asr is not None:
            backend = str(self.engine.asr_info.get("backend") or "")
            self.model_label.configure(text=tr("已加载 · {backend} · {size}",
                                               backend=backend, size=status["size_label"]))
            # 加载完了就说「加载完了」：以前这里留的是模型路径，配上上一层
            # 那句「校验模型文件… · 已等 23s」，看起来像还卡在校验里没出来。
            self.model_hint.configure(
                text=tr("下载完成 · 模型已加载（{backend}）· {size}",
                        backend=backend or "—", size=status["size_label"]))
            self._set_progress_bar("determinate", 100)
            try:
                self.load_btn.configure_text("重新加载")
            except Exception:  # noqa: BLE001
                pass
        elif status["present"]:
            self.model_label.configure(text=tr("已下载 · {size}", size=status["size_label"]))
            self.model_hint.configure(
                text=tr("下载完成 · {size} · 点「加载模型」开始用 · {path}",
                        size=status["size_label"], path=status["path"]))
            self.download_btn.configure(state="disabled")
            self._set_progress_bar("determinate", 100)
        else:
            self.model_label.configure(text=tr("未下载 · 需要 {size}", size=status["size_label"]))
            self.model_hint.configure(text="点『下载模型』，支持断点续传（下载到 "
                                           f"{models_dir()}）")
            self.download_btn.configure(state="normal")
            self._set_progress_bar("determinate", 0)
        self._refresh_download_cancel()
        self._refresh_hotword_status()

    # ---------- 保存 ----------
    def _schedule_save(self) -> None:
        if self._closing:
            return
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except Exception:  # noqa: BLE001
                pass
        self._save_job = self.root.after(SAVE_DEBOUNCE_MS, self._save)

    def _collect(self) -> Settings:
        s = self.settings
        # 三个热键只在「应用热键」时写进设置：输入框里的半成品不许落盘，
        # 否则下次启动会直接按半成品注册（用户以为还没生效）。
        pending_hotkeys = {key for key, _label in HOTKEY_ROWS}
        for key, var in list(self.vars.items()):
            if key in pending_hotkeys:
                continue
            if not hasattr(s, key):
                continue
            current = getattr(s, key)
            try:
                raw = var.get()
            except tk.TclError:
                continue
            try:
                if isinstance(current, bool):
                    setattr(s, key, bool(raw))
                elif isinstance(current, int):
                    setattr(s, key, int(float(raw)))
                elif isinstance(current, float):
                    setattr(s, key, float(raw))
                else:
                    setattr(s, key, str(raw))
            except (TypeError, ValueError):
                continue
        s.mode = MODE_VALUES.get(untr(self.mode_var.get()), s.mode)
        s.asr_backend = BACKEND_VALUES.get(untr(self.backend_var.get()), s.asr_backend)
        s.engine = ENGINE_VALUES.get(untr(self.engine_var.get()), s.engine)
        if self.source_var.get():
            s.source_lang = self.source_var.get().split()[0]
        for attr, field_name, allow_auto in (
                ("speaker_source_var", "speaker_source_lang", True),
                ("speaker_target_var", "speaker_target_lang", False),
                ("ocr_lang_var", "ocr_source_lang", True)):
            var = getattr(self, attr, None)
            if var is None:
                continue
            token = (var.get() or "").split(" ")[0]
            if not token or (token == "auto" and not allow_auto):
                continue
            setattr(s, field_name, token)
        quant = getattr(self, "mt_quant_var", None)
        if quant is not None:
            raw = quant.get() or ""
            for key, info in LOCAL_QUANTS.items():
                if raw.startswith(tr(info["label"])):
                    s.mt_local_quant = key
                    break
        if self.target_var.get():
            s.target_lang = self.target_var.get().split()[0]
        s.separator = SEP_VALUES.get(untr(self.sep_var.get()), s.separator)
        s.log_level = self.log_level_var.get() or s.log_level
        s.system_prompt = self.prompt_text.get("1.0", "end").strip()
        s.hotwords = self.hotword_text.get("1.0", "end").strip()
        # 扬声器窗口的显示配置：只在控件存在时读（设置页没建起来就不动）
        for name, attr, cast in (
                ("pin_font_var", "speaker_pin_font_size", int),
                ("pin_line_var", "speaker_pin_line_height", int),
                ("pin_alpha_var", "speaker_pin_opacity", float),
                ("pin_hist_var", "speaker_pin_history_limit", int),
                ("pin_time_var", "speaker_pin_show_time", bool),
                ("pin_bar_var", "speaker_pin_show_scrollbar", bool)):
            var = getattr(self, name, None)
            if var is None:
                continue
            try:
                setattr(s, attr, cast(var.get()))
            except (tk.TclError, TypeError, ValueError):
                continue
        pin_theme_var = getattr(self, "pin_theme_var", None)
        if pin_theme_var is not None:
            s.speaker_pin_theme = OVERLAY_THEME_VALUES.get(
                untr(pin_theme_var.get()), s.speaker_pin_theme)
        s.mic_hostapi = self.host_var.get() if hasattr(self, "host_var") else s.mic_hostapi
        idx = self.device_combo.current()
        devices = getattr(self, "_host_devices", [])
        if idx <= 0 or idx - 1 >= len(devices):
            s.mic_device, s.mic_device_name = -1, ""
        else:
            device = devices[idx - 1]
            s.mic_device, s.mic_device_name = device["index"], device["name"]
        s.normalize()
        return s

    def _save(self) -> None:
        self._save_job = None
        previous_backend = self.settings.asr_backend
        try:
            self.settings = self._collect()
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
            return
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        # 热词表热更新：已加载的会话下一轮解码就用新表（没加载则等下次加载带上）
        try:
            self.engine.apply_hotwords()
        except Exception as exc:  # noqa: BLE001
            log.info("推送热词表失败：%s", exc)
        if self.settings.asr_backend != previous_backend and self.engine.asr is not None:
            if self._model_loading:
                # 正在加载时别插一脚，等它加载完再按新后端处理
                log.info("后端已改，等本次加载结束后再生效")
            else:
                log.info("识别后端变了，卸载旧会话")
                self.engine.unload()
                # 原来是加载着的，就按新后端重新加载一次；auto_load_model
                # 只管「启动那一次」，不该连这里也一起管。
                self._start_model_load(auto=True)

    def _on_combo(self, key: str) -> None:
        self._schedule_save()

    def _on_check(self, key: str) -> None:
        if key == "hotword_enabled":
            var = self.vars.get("hotword_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.hotword_enabled)
            self.settings.hotword_enabled = want
            self._apply_hotword_visibility()
            self._refresh_hotword_status()
        elif key == "speaker_pin":
            self._apply_pin_visibility()
        elif key == "speaker_enabled":
            var = self.vars.get("speaker_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.speaker_enabled)
            self.settings.speaker_enabled = want
            self._set_speaker_channel(want)     # 勾上就开始采集，取消就停，和热键一致
        elif key == "ocr_enabled":
            var = self.vars.get("ocr_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
            self.settings.ocr_enabled = want
            self._apply_ocr_visibility()
            self._refresh_ocr_labels()
            if not want:
                self._ocr_last_result = ""
                if self.ocr_pin is not None:      # 关掉功能就把窗口收掉
                    self.ocr_pin.close()
        elif key == "mt_local_enabled":
            var = self.vars.get("mt_local_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.mt_local_enabled)
            self.settings.mt_local_enabled = want
            self._apply_local_visibility()
            self._switch_translate_profile(want)     # 开关一动，端点配置跟着换
        self._schedule_save()

    def _set_speaker_channel(self, on: bool) -> None:
        """扬声器通道采集的开关：开始或停止都在后台线程里做，界面不卡。"""
        def work() -> None:
            try:
                active = bool(self.engine.speaker_active())
            except Exception:                   # noqa: BLE001
                active = False
            if on == active:
                return
            try:
                result = self.engine.begin_speaker() if on else self.engine.end_speaker()
            except Exception as exc:            # noqa: BLE001 - 失败要回显，不能吞
                self.events.put(("error", {"message": f"扬声器切换失败：{exc}"}))
                return
            if not result.get("ok", True):
                self.events.put(("error", {"message": result.get("error") or "扬声器启动失败"}))
                self.events.put(("speaker_state", {"on": False}))
            else:
                self.events.put(("speaker_state", {"on": on}))

        threading.Thread(target=work, name="speaker-channel", daemon=True).start()

    def _on_clip_change(self) -> None:
        self.settings.clipboard_mode = CLIP_MODE_VALUES.get(
            untr(self.clip_mode_var.get()), self.settings.clipboard_mode)
        self.settings.clipboard_paste_when = PASTE_WHEN_VALUES.get(
            untr(self.paste_when_var.get()), self.settings.clipboard_paste_when)
        self._schedule_save()

    def _on_overlay_change(self) -> None:
        self.settings.overlay_size = OVERLAY_SIZE_VALUES.get(
            untr(self.overlay_size_var.get()), self.settings.overlay_size)
        self.settings.overlay_theme = OVERLAY_THEME_VALUES.get(
            untr(self.overlay_theme_var.get()), self.settings.overlay_theme)
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        self._schedule_save()

    def _on_theme_pick(self) -> None:
        label = self.theme_var.get()
        for name in ("dark", "light"):
            if tr(palette_for(name).label) == label:
                self._apply_theme(name)
                return

    def _on_engine_change(self) -> None:
        label = self.engine_var.get()
        engine = ENGINE_VALUES.get(untr(label))
        if engine:
            preset = ENGINE_PRESETS[engine]
            self.vars["base_url"].set(preset["base_url"])
            self.vars["model"].set(preset["model"])
            self.vars["api_key"].set(preset["api_key"])
            is_local = engine == ENGINE_LOCAL
            var = self.vars.get("mt_local_enabled")
            if var is not None and bool(var.get()) != is_local:
                var.set(is_local)               # 选本地预设 = 打开本地开关，反之亦然
                self.settings.mt_local_enabled = is_local
                self._apply_local_visibility()
        self._schedule_save()
