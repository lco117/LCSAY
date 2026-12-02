"""图像识别（OCR）页与框选识别"""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from tkinter import ttk

from ..i18n import tr, untr
from ..outputs import set_clipboard
from ..settings import (
    LANG_LABELS,
)
from ..theme import (
    BASE_FONT,
    RoundButton,
)
from .common import (
    OCR_CLIP_LABELS,
    OCR_CLIP_VALUES,
)

log = logging.getLogger("app")


class OcrMixin:
    """图像识别（OCR）页与框选识别（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- OCR 页：下载、框选、启停 ----------
    def _refresh_ocr_labels(self) -> None:
        try:
            from ..ocr_models import status as ocr_status

            info = ocr_status()
        except Exception as exc:                # noqa: BLE001 - 状态读不到不该崩页面
            info = {"installed": False, "total_bytes": 0, "present_bytes": 0}
            log.info("读取 OCR 模型状态失败：%s", exc)
        try:
            snap = self.engine.ocr_status()
        except Exception:                       # noqa: BLE001
            snap = {}
        loaded = bool(snap.get("loaded"))
        def size(n: int) -> str:
            return f"{n / 1048576:.1f} MB"
        installed = bool(info.get("installed"))

        label = getattr(self, "ocr_model_label", None)
        if label is not None:
            if installed:
                state = tr("已加载") if loaded else tr("未加载")
                text = "{} · {}（{}）".format(tr("已下载"), state, size(info["total_bytes"]))
            elif info.get("present_bytes"):
                text = tr("下载中/未完成（{have} / {total}）").format(
                    have=size(info["present_bytes"]), total=size(info["total_bytes"]))
            else:
                text = tr("未下载（{size}）").format(size=size(info["total_bytes"]))
            label.configure(text=text)

        path_label = getattr(self, "ocr_model_path", None)
        if path_label is not None:
            path_label.configure(text=str(info.get("dir", "")))

        # 下载完就变灰：按钮该灰的时候得真的点不动
        download = getattr(self, "ocr_download_btn", None)
        if download is not None:
            try:
                download.configure(state="disabled" if installed else "normal")
            except Exception:                   # noqa: BLE001
                pass
        load_btn = getattr(self, "ocr_load_btn", None)
        if load_btn is not None:
            try:
                load_btn.configure(
                    state="normal" if (installed and not loaded) else "disabled")
            except Exception:                   # noqa: BLE001
                pass

        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            # 下完就是满格；正在下就用上次记下的百分比（换主题不该归零）
            percent = 100.0 if installed else float(getattr(self, "_ocr_percent", 0.0) or 0.0)
            try:
                bar.configure(value=percent)
            except Exception:                   # noqa: BLE001
                pass

        state_label = getattr(self, "ocr_state_label", None)
        if state_label is not None:
            text = getattr(self, "_ocr_last_result", "") or tr("还没有识别过")
            try:
                state_label.configure(text=text)
            except Exception:                   # noqa: BLE001
                pass

    def _set_ocr_progress_text(self, text: str) -> None:
        """进度文案：有内容才占那一行，空着就收起来（不然进度条和路径之间空一大块）。"""
        label = getattr(self, "ocr_progress_text", None)
        if label is None:
            return
        try:
            label.configure(text=text)
            if text:
                label.grid()
            else:
                label.grid_remove()
        except Exception:                       # noqa: BLE001
            pass

    def _ocr_download(self) -> None:
        import threading

        try:
            self.root.focus_set()
        except Exception:                       # noqa: BLE001
            pass

        if getattr(self, "_ocr_downloading", False):
            return
        self._ocr_downloading = True
        # 每次下载一个全新的事件：上一次按过中断不能把这一次立刻掐掉
        self._ocr_cancel = threading.Event()
        cancel = self._ocr_cancel

        def work() -> None:
            from ..models import DownloadCanceled
            from ..ocr_models import download

            def progress(have: int, total: int) -> None:
                self.events.put(("ocr_progress", {"have": have, "total": total}))

            try:
                result = download(progress, cancel=cancel)
            except DownloadCanceled:
                self.events.put(("ocr_download_done",
                                 {"ok": False, "canceled": True, "error": tr("已中断")}))
                return
            except Exception as exc:            # noqa: BLE001
                self.events.put(("ocr_download_done", {"ok": False, "error": str(exc)}))
                return
            self.events.put(("ocr_download_done", {"ok": True, "result": result}))

        threading.Thread(target=work, name="ocr-download", daemon=True).start()
        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            try:
                bar.configure(value=0)
            except Exception:  # noqa: BLE001
                pass
        self._set_ocr_progress_text(tr("0% · 已下载 0.0 / 29.6 MB"))
        button = getattr(self, "ocr_download_btn", None)
        if button is not None:
            try:
                button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        cancel_button = getattr(self, "ocr_cancel_btn", None)
        if cancel_button is not None:
            try:
                cancel_button.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=tr("正在下载图像识别模型（约 29.6 MB）…"))
        except Exception:  # noqa: BLE001
            pass

    def _ocr_cancel_download(self) -> None:
        """中断图像识别模型的下载：`.part` 留着，下次续传。"""
        event = getattr(self, "_ocr_cancel", None)
        if event is None or not self._ocr_downloading:
            return
        event.set()
        button = getattr(self, "ocr_cancel_btn", None)
        if button is not None:
            try:
                button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        self._set_ocr_progress_text(tr("正在中断…（已下好的文件会保留）"))

    def _on_ocr_download_done(self, payload: dict) -> None:
        self._ocr_downloading = False
        self._ocr_cancel = None
        button = getattr(self, "ocr_download_btn", None)
        if button is not None:
            try:
                button.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        cancel_button = getattr(self, "ocr_cancel_btn", None)
        if cancel_button is not None:
            try:
                cancel_button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        self._ocr_percent = 100.0 if payload.get("ok") else 0.0
        if payload.get("canceled"):
            bar = getattr(self, "ocr_progress", None)
            if bar is not None:
                try:
                    bar.configure(value=0)
                except Exception:  # noqa: BLE001
                    pass
            self._refresh_ocr_labels()
            self._set_ocr_progress_text(tr("已中断（下次从断点继续）"))
            try:
                self.status_label.configure(text=tr("已中断图像识别模型的下载"))
            except Exception:  # noqa: BLE001
                pass
            return
        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            try:
                bar.configure(value=100 if payload.get("ok") else 0)
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ocr_labels()
        self._set_ocr_progress_text(
            "" if payload.get("ok")
            else tr("下载失败：{err}").format(err=str(payload.get("error"))[:80]))
        if payload.get("ok"):
            result = payload.get("result") or {}
            try:
                self.status_label.configure(
                    text=tr("图像识别模型已就绪（{n} 个字符，{s} 秒）").format(
                        n=int(result.get("charset", 0)), s=result.get("seconds", 0)))
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                self.status_label.configure(
                    text=tr("下载失败：{err}").format(err=str(payload.get("error"))[:80]))
            except Exception:  # noqa: BLE001
                pass

    def _ocr_pick_region(self) -> None:
        """全屏半透明覆盖层：拖出一个矩形 = 一块识别区域，松手就投进识别管线。

        页面上的「框选区域」和全局快捷键都走这里。区域不记忆，每次重新框；
        框完立刻建（或复用）选区旁的小窗来显示识别结果。
        """
        if not self._ocr_enabled_now():
            self._flash_status(tr("图像识别没启用：先在「图像识别」页打开开关"))
            return
        try:
            from ..screen import virtual_screen

            left, top, width, height = virtual_screen()
        except Exception as exc:                # noqa: BLE001
            log.info("取虚拟屏幕失败：%s", exc)
            return
        previous = getattr(self, "_region_win", None)
        if previous is not None:                # 连按两次快捷键：先收掉上一块覆盖层
            try:
                previous.destroy()
            except Exception:  # noqa: BLE001
                pass
        win = tk.Toplevel(self.root)
        self._region_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.35)
        except Exception:  # noqa: BLE001
            pass
        win.geometry(f"{width}x{height}+{left}+{top}")
        canvas = tk.Canvas(win, bg="#000000", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        # armed：必须先在这一层里按下过鼠标，松手才算数。
        # 覆盖层是突然盖在屏幕上的，如果这时鼠标正好在别处按着（游戏里按住右键、
        # 按住拖动），Windows 会把那次松手投给新窗口 —— 没有这个标记就会拿
        # 一个从 (0,0) 到松手点的假矩形直接投进管线。
        state = {"x0": 0, "y0": 0, "rect": None, "armed": False}

        def close_win() -> None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
            if getattr(self, "_region_win", None) is win:
                self._region_win = None

        def on_press(event) -> None:
            state["armed"] = True
            state["x0"], state["y0"] = event.x, event.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(
                event.x, event.y, event.x, event.y, outline="#4da3ff", width=2)

        def on_drag(event) -> None:
            if state["rect"] is not None:
                canvas.coords(state["rect"], state["x0"], state["y0"], event.x, event.y)

        def on_release(event) -> None:
            if not state["armed"]:
                return                          # 没在这里按下过：这次松手不是我的
            state["armed"] = False
            x0, y0, x1, y1 = state["x0"], state["y0"], event.x, event.y
            box = (min(x0, x1) + left, min(y0, y1) + top,
                   max(x0, x1) + left, max(y0, y1) + top)
            close_win()
            if box[2] - box[0] < 16 or box[3] - box[1] < 16:
                return                          # 只点了一下：当取消，别拿一个 1px 的区去识别
            self._run_ocr_once(box)

        canvas.bind("<Button-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        win.bind("<Escape>", lambda _e: close_win())
        win.focus_force()
        try:
            canvas.create_text(width // 2, 60, fill="#ffffff",
                               font=(BASE_FONT, 16), text=tr("拖动鼠标框住要识别的区域，Esc 取消"))
        except Exception:  # noqa: BLE001
            pass

    def _ocr_enabled_now(self) -> bool:
        """以界面上的开关为准（设置文件有 600 ms 防抖，别拿它判断当下状态）。"""
        var = self.vars.get("ocr_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
        self.settings.ocr_enabled = enabled
        return enabled

    def _flash_status(self, text: str, level: str = "info") -> None:
        """写状态栏。level: info / warn / error（不给就让控件按文字自己判）。"""
        style = {"warn": "StatusWarn.TLabel", "error": "StatusError.TLabel"}.get(level)
        try:
            if style is None:
                self.status_label.configure(text=text)
            else:
                self.status_label.configure(text=text, style=style)
        except Exception:                       # noqa: BLE001
            pass

    # ---------- 图像识别：一次性的那一次 ----------
    def _run_ocr_once(self, box) -> None:
        """框好了：小窗先摆到选区旁边，抓屏识别交给后台线程，识别完就停。

        没有「持续识别」这条路：每次都是这样一次，区域也不进设置。
        """
        self._show_ocr_pin(box)
        self._ocr_last_result = tr("正在识别这一块…")
        self._refresh_ocr_labels()
        self._flash_status(tr("正在识别选区…"))
        token = getattr(self, "_ocr_token", 0)
        threading.Thread(target=self._ocr_once_worker, args=(tuple(box), token),
                         name="ocr-once", daemon=True).start()

    def _ocr_once_worker(self, box, token: int = 0) -> None:
        try:
            result = self.engine.ocr_once(box)
        except Exception as exc:                # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        if not result.get("ok"):
            self.events.put(("ocr_error", {"message": str(result.get("error") or "识别失败"),
                                           "token": token}))
            return
        text = (result.get("text") or "").strip()
        if not text:
            self.events.put(("ocr_empty", {"ms": result.get("ms"), "token": token}))
            return
        self.events.put(("ocr_text", {"text": text, "ms": result.get("ms"),
                                      "token": token}))

    def _ocr_stale(self, payload: dict) -> bool:
        """这条结果属于上一次框选：用户已经框了新的一块，旧结果不再显示。"""
        token = (payload or {}).get("token")
        return token is not None and token != getattr(self, "_ocr_token", 0)

    def _on_ocr_once_text(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        text = str(payload.get("text") or "").strip()
        ms = int(payload.get("ms") or 0)
        lines = len(text.splitlines())
        self._ocr_last_result = tr("上次识别：{n} 行 · {ms} ms").format(n=lines, ms=ms)
        self._refresh_ocr_labels()
        log.info("图像识别（一次性）：%d 行 / %d ms", lines, ms)
        self._flash_status(tr("识别完成：{n} 行 · {ms} ms").format(n=lines, ms=ms))
        clip_on, clip_mode = self._ocr_clip_prefs()
        if clip_on and clip_mode == "source" and set_clipboard(text):
            self._flash_status(tr("识别原文已写入剪贴板（{n} 字）").format(n=len(text)))
        translate = bool(getattr(self.settings, "ocr_translate", True))
        token = getattr(self, "_ocr_token", 0)
        # 原文先上窗口，一行一条；要翻译的话这些行等着译文按原句挂到下面
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append(text, pairable=translate)
            except Exception as exc:            # noqa: BLE001
                log.info("写原文到图像识别窗口失败：%s", exc)
        if not translate:
            # 不翻译也要进统计：这条路不走发布回调，不在这里记就永远是 0
            self.engine.record_channel_display("ocr", text)
            # 不翻译也要进「本次会话」：以前只在窗口里显示，控制页一条都没有
            self._record_ocr_row(text)
            return
        # 每行单独翻：屏幕上多半是菜单/说明，一行一句更像话。
        # 令牌跟着每一句走到出口：译文回来时如果用户已经框了下一块，就丢掉
        for line in text.splitlines() or [text]:
            line = line.strip()
            if line:
                try:
                    self.engine.feed_sentence(line, None, channel="ocr",
                                              meta={"token": token})
                except Exception as exc:        # noqa: BLE001
                    log.info("图像识别投递翻译失败：%s", exc)

    def _record_ocr_row(self, text: str) -> None:
        """把一次识别的原文记进「本次会话」：译文列、耗时列都是 —。"""
        item = {"dst": "", "src": (text or "").strip(), "channel": "ocr",
                "ts": time.time(), "stt_ms": None, "translate_ms": None,
                "chatbox": [], "untranslated": True}
        if not item["src"]:
            return
        self.pairs.append(item)
        self._append_row(item)

    def _on_ocr_once_error(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        message = str(payload.get("message") or "识别失败")
        log.warning("图像识别失败：%s", message)
        self._ocr_last_result = tr("上次识别失败：{err}").format(err=message[:80])
        self._refresh_ocr_labels()
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append_error(tr("识别失败：{err}").format(err=message[:120]))
            except Exception as exc:            # noqa: BLE001
                log.info("写错误到小窗失败：%s", exc)
        self._flash_status(tr("图像识别失败：{err}").format(err=message[:80]))

    def _on_ocr_once_empty(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        ms = int(payload.get("ms") or 0)
        self._ocr_last_result = tr("上次识别：没认出文字 · {ms} ms").format(ms=ms)
        self._refresh_ocr_labels()
        log.info("图像识别（一次性）：没认出文字（%d ms）", ms)
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append_note(tr("这一块没认出文字（{ms} ms）").format(ms=ms))
            except Exception as exc:            # noqa: BLE001
                log.info("写提示到小窗失败：%s", exc)
        self._flash_status(tr("这一块没认出文字"))

    def _on_ocr_clip_change(self) -> None:
        var = getattr(self, "ocr_clip_var", None)
        if var is None:
            return
        self.settings.ocr_clipboard_mode = OCR_CLIP_VALUES.get(
            untr(var.get()), self.settings.ocr_clipboard_mode)
        self._schedule_save()

    def _ocr_clip_prefs(self) -> tuple[bool, str]:
        """(要不要写剪贴板, 写原文还是译文) —— 以界面上的控件为准。"""
        var = self.vars.get("ocr_clipboard")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_clipboard)
        self.settings.ocr_clipboard = enabled
        mode = self.settings.ocr_clipboard_mode or "source"
        return enabled, mode

    def _ocr_load(self) -> None:
        """「加载模型」：把两个 ONNX 会话建起来（首次一两秒），后台做。"""
        try:
            self.root.focus_set()               # 焦点留在按钮上会画出一圈虚线
        except Exception:                       # noqa: BLE001
            pass
        self._flash_status(tr("正在加载图像识别模型…"))

        def work() -> None:
            try:
                result = self.engine.load_ocr_models()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if not result.get("ok"):
                self.events.put(("ocr_error", {"message": str(result.get("error") or "加载失败")}))
            else:
                self.events.put(("info", {"message": tr("图像识别模型已加载")}))
            self.events.put(("refresh_ocr", {}))

        threading.Thread(target=work, name="ocr-load", daemon=True).start()

    # ---------- OCR 页 ----------
    def _build_ocr(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 默认关闭。开关只管「准不准用」；识别本身是一次性的：
        # 按一次快捷键 = 框一次 + 识别一次，识别完就停。
        self._check(parent, 0, "ocr_enabled", "启用图像文字识别")

        body = ttk.Frame(parent)
        body.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        body.columnconfigure(1, weight=1)
        self.ocr_body = body

        self._hint(body, 0, "按快捷键 → 整屏变暗 → 拖出矩形松手：只识别这一次，识别完就停，"
                            "不会一直盯着屏幕，也不记住上次框在哪里。")
        self._field(body, 1, "框选并识别")
        pick_row = ttk.Frame(body)
        pick_row.grid(row=1, column=1, sticky="w", pady=3)
        RoundButton(pick_row, tr("框选并识别一次"), self._ocr_pick_region, self.palette,
                    kind="secondary", width=150, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        ttk.Label(pick_row, text=tr("快捷键在「关于」页配置"),
                  style="CardHint.TLabel").pack(side="left", padx=(10, 0))

        self._field(body, 2, "识别语言")
        self.ocr_lang_var = tk.StringVar()
        self.ocr_lang_var.trace_add("write", lambda *_: self._schedule_save())
        self.ocr_lang_combo = ttk.Combobox(
            body, textvariable=self.ocr_lang_var, state="readonly", width=30,
            values=[f"auto {tr('自动')}"] +
                   [f"{code} {tr(name)}" for code, name in LANG_LABELS.items()])
        self.ocr_lang_combo.grid(row=2, column=1, sticky="w", pady=3)
        self._check(body, 3, "ocr_translate", "识别后翻译（关掉只显示原文）")
        self._check(body, 4, "ocr_clipboard", "识别后写入剪贴板")
        self._field(body, 5, "剪贴板内容")
        self.ocr_clip_var = tk.StringVar()
        self.ocr_clip_var.trace_add("write", lambda *_: self._on_ocr_clip_change())
        self.ocr_clip_combo = ttk.Combobox(
            body, textvariable=self.ocr_clip_var, state="readonly", width=18,
            values=[tr(OCR_CLIP_LABELS[k]) for k in ("source", "translation")])
        self.ocr_clip_combo.grid(row=5, column=1, sticky="w", pady=3)
        self.ocr_state_label = ttk.Label(body, text="", style="CardHint.TLabel")
        self.ocr_state_label.grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # ---- 图像识别模型：整块（标题 → 路径）套一个外框 ----
        panel = tk.Frame(body, bg=self.palette.bg, highlightthickness=1,
                         highlightbackground=self.palette.border)
        panel.grid(row=7, column=0, columnspan=2, sticky="we", pady=(16, 2))
        card = ttk.Frame(panel)
        card.pack(fill="both", expand=True, padx=12, pady=10)
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text=tr("图像识别模型"), style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")

        # 说明文字跟着容器宽度重排（写死 wraplength 会在「合计约 29.6 / MB」处断句）
        hint = tk.Label(
            card, text=tr("下载源已核实（魔搭社区，Apache-2.0）：检测 9.4 MB + 识别 20.2 MB，"
                          "合计约 29.6 MB；下载后自动提取字符表（18708 个字符）。"),
            bg=self.palette.bg, fg=self.palette.text_dim, anchor="w",
            justify="left", font=(BASE_FONT, 9), wraplength=700)
        hint.grid(row=1, column=0, columnspan=2, sticky="we", pady=(2, 8))
        card.bind("<Configure>",
                  lambda e: hint.configure(wraplength=max(200, e.width - 24)))

        self._field(card, 2, "状态")
        self.ocr_model_label = ttk.Label(card, text="…")
        self.ocr_model_label.grid(row=2, column=1, sticky="w", pady=3)
        self._field(card, 3, "下载源")
        self.ocr_source_var = tk.StringVar(value=tr("ModelScope 魔搭（魔搭社区，已核实）"))
        self.ocr_source_combo = ttk.Combobox(
            card, textvariable=self.ocr_source_var, state="readonly", width=32,
            values=[tr("ModelScope 魔搭（魔搭社区，已核实）")])
        self.ocr_source_combo.grid(row=3, column=1, sticky="w", pady=3)
        buttons = ttk.Frame(card)
        buttons.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 2))
        # takefocus=False：点完不要留一圈蓝色虚线（那是 ttk 的键盘焦点框）
        self.ocr_download_btn = ttk.Button(buttons, text=tr("下载模型"), takefocus=False,
                                           command=self._ocr_download)
        self.ocr_download_btn.pack(side="left")
        # 中断：四个文件是挨着下的，中断后已下好的留着，下次只补缺的那个
        self.ocr_cancel_btn = ttk.Button(buttons, text=tr("中断"), takefocus=False,
                                         command=self._ocr_cancel_download, state="disabled")
        self.ocr_cancel_btn.pack(side="left", padx=(8, 0))
        self.ocr_load_btn = ttk.Button(buttons, text=tr("加载模型"), takefocus=False,
                                       command=self._ocr_load)
        self.ocr_load_btn.pack(side="left", padx=(8, 0))
        self.ocr_progress = ttk.Progressbar(card, mode="determinate", maximum=100)
        self.ocr_progress.grid(row=5, column=0, columnspan=2, sticky="we", pady=(4, 2))
        self.ocr_progress_text = ttk.Label(card, text="", style="CardHint.TLabel")
        self.ocr_progress_text.grid(row=6, column=0, columnspan=2, sticky="w")
        self.ocr_progress_text.grid_remove()    # 没在下载时不占那一行高度
        self.ocr_model_path = ttk.Label(card, text="", style="Dim.TLabel",
                                        wraplength=760, justify="left")
        self.ocr_model_path.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._refresh_ocr_labels()

    def _apply_ocr_visibility(self) -> None:
        """关闭时整页只剩那个开关：状态行、配置、模型区全部收起。"""
        body = getattr(self, "ocr_body", None)
        if body is None:
            return
        var = self.vars.get("ocr_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
        try:
            body.grid() if enabled else body.grid_remove()
        except Exception:                       # noqa: BLE001
            pass
        self._scroll_to_top(getattr(self, "tab_ocr", None))

    def _ocr_notice(self, action: str) -> None:
        try:
            self.status_label.configure(
                text=tr("图像识别需要下载检测与识别两个模型文件（约 29.6 MB）。"))
        except Exception:  # noqa: BLE001
            pass
        log.info("图像识别模型：%s", action)
