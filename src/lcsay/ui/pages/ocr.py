"""屏幕翻译页：开关、框选入口、识别语言与剪贴板、OCR 模型下载/加载。

框选本身（全屏遮罩）与识别结果窗口
是浮动窗口，这一页只发「要框选」的事件。
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QWidget

from ...hotkey import format_hotkey
from ...i18n import tr
from ...model_cleanup import delete_ocr, ocr_deletable
from ...ui_common import OCR_CLIP_LABELS
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox, lang_options
from ..widgets.controls import Combo
from ..widgets.model_files import delete_button, move_button, path_label, path_row, show_path
from . import Page, PageSpec

log = logging.getLogger("ui.ocr")


def _mb(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


class OcrPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._downloading = False
        self._cancel: threading.Event | None = None
        self._percent = 0.0
        # 默认关闭。开关只管「准不准用」；识别是一次性的：按一次快捷键 = 框一次 + 识别一次
        head = Card(parent=self)
        self.enable_switch = FormBuilder(ctx, head.grid, head).check(
            "ocr_enabled", "启用屏幕翻译", on_change=self._on_enabled)
        self.body.addWidget(head)

        # 框选：一行，按钮加当前的快捷键
        pick_card = Card(parent=self)
        form = FormBuilder(ctx, pick_card.grid, pick_card)
        pick = QPushButton(tr("框选并识别"), pick_card)
        pick.setProperty("desktopOnly", True)      # 在电脑屏幕上框
        pick.clicked.connect(lambda: ctx.bridge.post("pick_ocr_region", {}))
        self.hotkey_label = QLabel(pick_card)
        self._show_hotkey()
        ctx.settings_changed.connect(
            lambda key: self._show_hotkey() if key == "ocr_hotkey" else None)
        row = QWidget(pick_card)
        line = hbox(pick, 12, self.hotkey_label, -1)
        line.setContentsMargins(0, 0, 0, 0)
        row.setLayout(line)
        form.add_full(row)
        self.body.addWidget(pick_card)

        # 识别与翻译：认出来之后翻成什么
        read_card = Card("识别与翻译", parent=self)
        form = FormBuilder(ctx, read_card.grid, read_card)
        form.hint("图像里的文字自动识别，不用选语言：默认能认中文、日文、英文；下载下面的文字识别扩展后，还能认韩文。")
        form.combo("ocr_target_lang", "翻译成的语言", lang_options(False), translate=False,
                   width=240, search=True)
        form.check("ocr_translate", "识别后翻译（关掉只显示原文）")
        self.state_label = QLabel("", read_card)           # 上一次识别出的文字
        self.state_label.setProperty("role", "hint")
        form.add_full(self.state_label)
        self.body.addWidget(read_card)

        # 结果窗口：译文出来之后怎么摆、停多久
        window_card = Card("结果窗口", parent=self)
        form = FormBuilder(ctx, window_card.grid, window_card)
        form.check("ocr_pin_fixed", "识别结果窗口固定位置（拖到哪里，之后每次都出现在哪里）")
        form.check("ocr_auto_close", "结果窗口自动关闭（VR 里走开也关）")
        form.spin("ocr_auto_close_s", "停留时间", 3, 120, 1, unit="秒")
        form.hint("从译文出齐开始算；鼠标或手柄指着结果时不关。")
        self.body.addWidget(window_card)

        # 剪贴板：识别结果要不要同时复制
        clip_card = Card("剪贴板", parent=self)
        form = FormBuilder(ctx, clip_card.grid, clip_card)
        form.check("ocr_clipboard", "识别后写入剪贴板")
        form.combo("ocr_clipboard_mode", "剪贴板内容",
                   [(k, OCR_CLIP_LABELS[k]) for k in ("source", "translation")], width=200)
        self.body.addWidget(clip_card)
        self.detail_cards = (pick_card, read_card, window_card, clip_card)

        model = Card("图像识别模型",
                     "首次使用要下载约 30 MB 模型（魔搭社区，Apache-2.0）。", more='下载源已核实（魔搭社区，Apache-2.0）：检测 9.4 MB + 识别 20.2 MB，合计约 29.6 MB；下载后自动提取字符表（18708 个字符）。', parent=self)  # noqa: E501
        self.model_card = model
        mform = FormBuilder(ctx, model.grid, model)
        self.model_label = QLabel("…", model)
        mform.add_row("状态", self.model_label)
        source = Combo(model)
        source.addItem(tr("ModelScope 魔搭（魔搭社区，已核实）"))
        mform.add_row("下载源", source, stretch=False)
        self.download_btn = QPushButton(tr("下载模型"), model)
        self.download_btn.clicked.connect(self._download)
        # 中断：四个文件是挨着下的，中断后已下好的留着，下次只补缺的那个
        self.cancel_btn = QPushButton(tr("中断"), model)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_download)
        self.load_btn = QPushButton(tr("加载模型"), model)
        self.load_btn.clicked.connect(self._load)
        self.unload_btn = QPushButton(tr("卸载"), model)
        self.unload_btn.setToolTip(tr("从内存里卸掉，模型文件还在"))
        self.unload_btn.setEnabled(False)
        self.unload_btn.clicked.connect(self._unload)
        self.delete_btn = delete_button(ctx, model, self._delete_models, self.refresh_labels)
        move = move_button(ctx, model, lambda: "ocr", self._release_models, self.refresh_labels,
                           busy=lambda: self._downloading)
        holder = QWidget(model)
        holder.setLayout(hbox(self.download_btn, self.cancel_btn, self.load_btn,
                              self.unload_btn, self.delete_btn, -1))
        mform.add_full(holder)
        self.progress = QProgressBar(model)
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(6)
        mform.add_full(self.progress)
        self.progress_text = QLabel("", model)
        self.progress_text.setProperty("role", "hint")
        self.progress_text.hide()                # 没在下载时不占那一行高度
        mform.add_full(self.progress_text)
        self.path_label = path_label(model)
        mform.add_full(path_row(model, self.path_label, move))
        self.body.addWidget(model)

        # 文字识别扩展：官方多语言识别模型。每行先用主模型读，读不准再自动换包试，用户不用选语言
        from ...ocr_models import PACKS_BYTES

        packs = Card("文字识别扩展", "", parent=self)
        self.packs_card = packs
        pform = FormBuilder(ctx, packs.grid, packs)
        pform.hint(tr("包含：韩文，约 {size}。读不准的行会自动换扩展试，不用选语言。"),
                   size=_mb(PACKS_BYTES))
        self.packs_label = QLabel("…", packs)
        pform.add_row("状态", self.packs_label)
        self.packs_btn = QPushButton(tr("一键下载全部扩展"), packs)
        self.packs_btn.clicked.connect(lambda: self._download(packs=True))
        pform.add_full(self.packs_btn)
        self.body.addWidget(packs)
        self.body.addStretch(1)

        ctx.bridge.engine_event.connect(self._on_engine_event)
        self.refresh_labels()
        self._apply_visibility()

    # ---------- 显示 ----------
    def _apply_visibility(self) -> None:
        """关闭时整页只剩那个开关：状态行、配置、模型区全部收起。"""
        enabled = bool(self.ctx.settings.ocr_enabled)
        for card in self.detail_cards:
            card.setVisible(enabled)
        # 看名牌用的也是这份模型：只开了那边的，也要能在这里看状态、删除
        self.model_card.setVisible(enabled or bool(self.ctx.settings.spatial_read_name))
        self.packs_card.setVisible(enabled)

    def _on_enabled(self, on: object) -> None:
        self._apply_visibility()
        self.refresh_labels()
        if not on:
            self.ctx.last_ocr_result = ""
            self.ctx.bridge.post("ocr_disabled", {})   # 结果窗口跟着收掉

    def _set_progress_text(self, text: str) -> None:
        self.progress_text.setText(text)
        self.progress_text.setVisible(bool(text))

    def refresh_labels(self) -> None:
        try:
            from ...ocr_models import status as ocr_status

            info = ocr_status()
        except Exception as exc:                # noqa: BLE001 - 状态读不到不该崩页面
            info = {"installed": False, "total_bytes": 0, "present_bytes": 0}
            log.info("读取 OCR 模型状态失败：%s", exc)
        snap: dict = {}
        engine = self.ctx.engine
        if engine is not None:
            try:
                snap = engine.ocr_status()
            except Exception:                   # noqa: BLE001
                snap = {}
        loaded = bool(snap.get("loaded"))
        installed = bool(info.get("installed"))
        if installed:
            state = tr("已加载") if loaded else tr("未加载")
            text = "{} · {}（{}）".format(tr("已下载"), state, _mb(info["total_bytes"]))
        elif info.get("present_bytes"):
            text = tr("下载中/未完成（{have} / {total}）").format(
                have=_mb(info["present_bytes"]), total=_mb(info["total_bytes"]))
        else:
            text = tr("未下载（{size}）").format(size=_mb(info["total_bytes"]))
        self.model_label.setText(text)
        show_path(self.path_label, info.get("dir", ""), "ocr")
        self.delete_btn.setEnabled(not self._downloading and ocr_deletable())
        # 下载完就变灰：按钮该灰的时候得真的点不动
        self.download_btn.setEnabled(not installed and not self._downloading)
        self.load_btn.setEnabled(installed and not loaded)
        self.unload_btn.setEnabled(bool(loaded))
        self.progress.setValue(100 if installed else round(self._percent))
        self.state_label.setText(self.ctx.last_ocr_result or tr("还没有识别过"))
        self._refresh_packs(snap)

    def _show_hotkey(self) -> None:
        self.hotkey_label.setText(
            f"{tr('快捷键')}  {format_hotkey(self.ctx.settings.ocr_hotkey)}")

    def _refresh_packs(self, snap: dict) -> None:
        try:
            from ...ocr_models import packs_status

            packs = snap.get("packs") or packs_status()
        except Exception:                       # noqa: BLE001
            packs = {"installed": [], "total": 0, "total_bytes": 0, "present_bytes": 0,
                     "complete": False}
        have, total = len(packs.get("installed") or []), int(packs.get("total") or 0)
        if packs.get("complete"):
            text = tr("已装 {n} / {total} 个（{size}）").format(
                n=have, total=total, size=_mb(packs["total_bytes"]))
        elif have or packs.get("present_bytes"):
            text = tr("已装 {n} / {total} 个（{size}）").format(
                n=have, total=total, size=_mb(packs["present_bytes"]))
        else:
            text = tr("未下载（{size}）").format(size=_mb(packs.get("total_bytes", 0)))
        self.packs_label.setText(text)
        self.packs_btn.setEnabled(not packs.get("complete") and not self._downloading)

    # ---------- 下载 / 加载 ----------
    def _release_models(self) -> None:
        if self.ctx.engine is not None:
            self.ctx.engine.unload_ocr_models()

    def _delete_models(self) -> None:
        if self._downloading:
            return
        if self.ctx.engine is not None:
            self.ctx.engine.unload_ocr_models()
        self._percent = 0.0
        delete_ocr()

    def _download(self, packs: bool = False) -> None:
        """`packs=True`：识别模型（没装的话）加全部扩展，一条进度。"""
        if self._downloading:
            return
        self._downloading = True
        cancel = threading.Event()               # 每次一个新的：上次的中断不能掐掉这次
        self._cancel = cancel
        post = self.ctx.bridge.post

        def work() -> None:
            from ...models import DownloadCanceled
            from ...ocr_models import download, download_everything

            def progress(have: int, total: int) -> None:
                post("ocr_progress", {"have": have, "total": total})

            try:
                result = (download_everything if packs else download)(progress, cancel=cancel)
            except DownloadCanceled:
                post("ocr_download_done", {"ok": False, "canceled": True, "error": tr("已中断")})
                return
            except Exception as exc:            # noqa: BLE001
                post("ocr_download_done", {"ok": False, "error": str(exc)})
                return
            post("ocr_download_done", {"ok": True, "result": result})

        threading.Thread(target=work, name="ocr-download", daemon=True).start()
        self.progress.setValue(0)
        self._set_progress_text(tr("0% · 已下载 0.0 / 29.6 MB"))
        self.download_btn.setEnabled(False)
        self.packs_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        if packs:
            from ...ocr_models import PACKS_BYTES, TOTAL_BYTES

            self.ctx.flash(tr("正在下载图像识别模型和文字识别扩展（约 {size}）…").format(
                size=_mb(TOTAL_BYTES + PACKS_BYTES)))
        else:
            self.ctx.flash(tr("正在下载图像识别模型（约 29.6 MB）…"))

    def _unload(self) -> None:
        engine = self.ctx.engine
        if engine is None:
            return
        engine.unload_ocr_models()
        self.refresh_labels()
        self.ctx.flash(tr("图像识别模型已从内存卸载"))

    def _cancel_download(self) -> None:
        """中断：`.part` 留着，下次续传。"""
        if self._cancel is None or not self._downloading:
            return
        self._cancel.set()
        self.cancel_btn.setEnabled(False)
        self._set_progress_text(tr("正在中断…（已下好的文件会保留）"))

    def _load(self) -> None:
        """「加载模型」：把两个 ONNX 会话建起来（首次一两秒），后台做。"""
        engine = self.ctx.engine
        if engine is None:
            return
        self.ctx.flash(tr("正在加载图像识别模型…"))
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                result = engine.load_ocr_models()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if not result.get("ok"):
                post("ocr_error", {"message": str(result.get("error") or "加载失败")})
            else:
                post("info", {"message": tr("图像识别模型已加载")})
            post("refresh_ocr", {})

        threading.Thread(target=work, name="ocr-load", daemon=True).start()

    # ---------- 引擎事件 ----------
    def _on_engine_event(self, name: str, payload: dict) -> None:
        payload = payload or {}
        if name == "ocr_progress":
            total = max(1, int(payload.get("total") or 1))
            have = int(payload.get("have") or 0)
            self._percent = min(100.0, have / total * 100.0)
            self.progress.setValue(round(self._percent))
            self._set_progress_text(
                f"{self._percent:.0f}% · {have / 1048576:.1f} / {total / 1048576:.1f} MB")
        elif name == "ocr_download_done":
            self._on_download_done(payload)
        elif name in ("refresh_ocr", "ocr_text", "ocr_error", "ocr_empty"):
            self.refresh_labels()

    def _on_download_done(self, payload: dict) -> None:
        self._downloading = False
        self._cancel = None
        self.cancel_btn.setEnabled(False)
        ok = bool(payload.get("ok"))
        self._percent = 100.0 if ok else 0.0
        if payload.get("canceled"):
            self.refresh_labels()
            self._set_progress_text(tr("已中断（下次从断点继续）"))
            self.ctx.flash(tr("已中断图像识别模型的下载"))
            return
        self.refresh_labels()
        error = tr("下载失败：{err}").format(err=str(payload.get("error"))[:80])
        self._set_progress_text("" if ok else error)
        if ok:
            result = payload.get("result") or {}
            if self.ctx.engine is not None:
                self.ctx.engine.sync_ocr_packs()         # 模型已加载的话，把新装的扩展补进去
            if result.get("packs"):
                self.ctx.flash(tr("文字识别扩展已就绪（共 {n} 个）").format(n=int(result["packs"])))
                return
            self.ctx.flash(tr("图像识别模型已就绪（{n} 个字符，{s} 秒）").format(
                n=int(result.get("charset", 0)), s=result.get("seconds", 0)))
        else:
            self.ctx.flash(error)

    def on_shown(self) -> None:
        self._apply_visibility()
        self.refresh_labels()
