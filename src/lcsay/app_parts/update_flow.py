"""更新提示 toast、更新说明与下载安装流程"""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path

from ..i18n import tr
from ..theme import (
    BASE_FONT,
    RoundButton,
)
from ..update import DownloadProgress, ReleaseNote, UpdateError, is_due, save_state
from ..update_ui import ChangelogDialog, ProgressBar, plain_summary, version_arrow

log = logging.getLogger("app")


class UpdateMixin:
    """更新提示 toast、更新说明与下载安装流程（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 更新提示（左下角卡片） ----------
    def _build_update_toast(self) -> None:
        """屏幕左下角的更新卡片：标题 + 版本胶囊 + 更新摘要 + 三个按钮，默认隐藏。"""
        p = self.palette
        self.toast = tk.Frame(self.root, bg=p.surface, bd=0, highlightthickness=1,
                              highlightbackground=p.border)
        inner = tk.Frame(self.toast, bg=p.surface)
        inner.pack(fill="both", expand=True, padx=16, pady=14)

        head = tk.Frame(inner, bg=p.surface)
        head.pack(fill="x")
        self.toast_title = tk.Label(head, text="", bg=p.surface, fg=p.text,
                                    font=(BASE_FONT, 11, "bold"), anchor="w")
        self.toast_title.pack(side="left")
        self.toast_pill = tk.Label(head, text="", bg=p.surface_alt, fg=p.accent,
                                   font=(BASE_FONT, 9, "bold"), padx=8, pady=1)
        self.toast_pill.pack(side="left", padx=(8, 0))
        self.toast_close = tk.Label(head, text="×", bg=p.surface, fg=p.text_dim,
                                    font=(BASE_FONT, 12), cursor="hand2")
        self.toast_close.pack(side="right")
        self.toast_close.bind("<Button-1>", lambda _e: self._hide_update_toast())

        # 摘要与「查看更新内容」：内容来自网络，用普通 Label（不过 tr）
        self._toast_notes = tk.Frame(inner, bg=p.surface)
        self._toast_notes.pack(fill="x", pady=(8, 0))
        self.toast_summary = tk.Label(self._toast_notes, text="", bg=p.surface, fg=p.text,
                                      font=(BASE_FONT, 10), anchor="w", justify="left",
                                      wraplength=330)
        self.toast_link = tk.Label(self._toast_notes, text="", bg=p.surface, fg=p.accent,
                                   font=(BASE_FONT, 10), anchor="w", cursor="hand2")
        self.toast_link.bind("<Button-1>", lambda _e: self._open_changelog())
        self.toast_link.bind("<Enter>", lambda _e: self.toast_link.configure(
            font=(BASE_FONT, 10, "underline")))
        self.toast_link.bind("<Leave>", lambda _e: self.toast_link.configure(
            font=(BASE_FONT, 10)))

        footer = tk.Frame(inner, bg=p.surface)
        footer.pack(fill="x", pady=(8, 10))
        self._toast_barwrap = tk.Frame(footer, bg=p.surface)
        self._toast_barwrap.pack(fill="x")
        self.toast_bar = ProgressBar(self._toast_barwrap, p, height=6, bg=p.surface)
        self.toast_detail = tk.Label(footer, text="", bg=p.surface, fg=p.text_dim,
                                     font=(BASE_FONT, 10), anchor="w", justify="left",
                                     wraplength=330)
        self.toast_detail.pack(fill="x")

        row = tk.Frame(inner, bg=p.surface)
        row.pack(fill="x")
        self.toast_primary = RoundButton(
            row, "下载并安装", self._update_primary, p, kind="primary",
            width=132, height=34, radius=9, font=(BASE_FONT, 10, "bold"), bg=p.surface)
        self.toast_primary.pack(side="left")
        self.toast_later = RoundButton(
            row, "稍后", self._later_update, p, kind="secondary",
            width=76, height=34, radius=9, font=(BASE_FONT, 10), bg=p.surface)
        self.toast_later.pack(side="left", padx=8)
        self.toast_skip = RoundButton(
            row, "跳过此版本", self._skip_update, p, kind="ghost",
            width=104, height=34, radius=9, font=(BASE_FONT, 10), bg=p.surface)
        self.toast_skip.pack(side="left")

        self._toast_visible = False

    def _toast_show_bar(self, show: bool) -> None:
        if show:
            if not self.toast_bar.winfo_manager():
                self.toast_bar.pack(fill="x", pady=(0, 6))
        else:
            self.toast_bar.pack_forget()
            self.toast_bar.set(0)

    def _toast_set_summary(self, text: str) -> None:
        """摘要为空就整行收起；「查看更新内容」始终在（对话框自己会去取全文）。"""
        self.toast_summary.pack_forget()
        self.toast_link.pack_forget()
        if text:
            self.toast_summary.configure(text=text)
            self.toast_summary.pack(fill="x")
        self.toast_link.configure(text=tr("查看更新内容 ›"))
        self.toast_link.pack(fill="x", pady=(4 if text else 0, 0))

    def _show_update_toast(self, info) -> None:
        self.update_info = info
        size = info.zip_asset.size if info.zip_asset else 0
        self.toast_title.configure(text=tr("发现新版本"))
        self.toast_pill.configure(
            text=version_arrow(self.updater.current_version, info.tag))
        self.toast_detail.configure(text=tr(
            "{size} MB · 下载后自动替换并重启", size=f"{size / 1024 / 1024:.1f}"))
        notes = self.update_notes if self.update_notes_tag == info.tag else None
        self._toast_set_summary(plain_summary(notes[0].body if notes else info.notes))
        self._toast_show_bar(False)
        self.toast_primary.configure_text("下载并安装")
        self.toast_primary.set_enabled(True)
        self.toast_later.set_enabled(True)
        self.toast_skip.set_enabled(True)
        self._toast_visible = True
        self.toast.place(relx=0.014, rely=0.985, anchor="sw")
        self.toast.lift()
        self._ensure_update_notes(info)

    # ---------- 更新内容 ----------
    def _ensure_update_notes(self, info) -> None:
        """后台取「当前版本 → 新版本」之间每个版本的更新说明（取不到不影响更新）。"""
        if self.update_notes_tag == info.tag:
            return
        self.update_notes_tag = info.tag
        self.update_notes = None

        def work() -> None:
            try:
                notes = self.updater.fetch_changelog(info)
            except Exception as exc:  # noqa: BLE001
                log.info("取更新内容失败：%s", exc)
                self.events.put(("update_notes", {"tag": info.tag, "notes": [],
                                                  "error": str(exc) or type(exc).__name__}))
                return
            self.events.put(("update_notes", {"tag": info.tag, "notes": notes}))

        threading.Thread(target=work, name="update-notes", daemon=True).start()

    def _on_update_notes(self, payload: dict) -> None:
        info = self.update_info
        if info is None or payload.get("tag") != info.tag:
            return
        error = str(payload.get("error") or "")
        if error:
            # 没取到 ≠ 没写说明：清掉「已取过」标记，对话框里的「重试」才能再来一次
            self.update_notes_tag = ""
            self.update_notes = None
            if self._changelog is not None and self._changelog.alive():
                self._changelog.set_error(error)
            return
        notes = list(payload.get("notes") or [])
        self.update_notes = notes
        if notes and self._toast_visible and not self.update_busy:
            self._toast_set_summary(plain_summary(notes[0].body))
        if self._changelog is not None and self._changelog.alive():
            self._changelog.set_notes(notes)

    def _open_changelog(self) -> None:
        info = self.update_info
        if info is None:
            return
        if self._changelog is not None and self._changelog.alive():
            self._changelog.lift()
            return
        home = self.updater.home
        web = f"{home}/changelog#{info.tag}" if home else info.html_url
        self._changelog = ChangelogDialog(
            self.root, self.palette, self.updater.current_version, info.tag, web,
            on_install=None if self.update_busy else self._start_update,
            on_retry=lambda: self._ensure_update_notes(info))
        if self.update_notes is not None:
            self._changelog.set_notes(self.update_notes)
        elif (info.notes or "").strip():
            self._changelog.set_notes([ReleaseNote(info.tag, info.name, info.published_at,
                                                   info.notes)])
        if self.update_notes is None and not self.update_notes_tag:
            self._ensure_update_notes(info)     # 上次没取到：打开时顺手再取一次
        self._changelog.lift()

    def _close_changelog(self) -> None:
        if self._changelog is not None:
            self._changelog.close()
            self._changelog = None

    def _hide_update_toast(self) -> None:
        self._toast_visible = False
        try:
            self.toast.place_forget()
        except Exception:  # noqa: BLE001
            pass

    def _later_update(self) -> None:
        self._cancel_update_download()
        self._hide_update_toast()
        save_state(last_check_ts=time.time())
        self.status_label.configure(text="稍后提醒（24 小时内不再检查）")

    def _skip_update(self) -> None:
        self._cancel_update_download()
        if self.update_info is not None:
            self.settings.skipped_version = self.update_info.tag.lstrip("v")
            try:
                self.settings.save()
            except Exception:  # noqa: BLE001
                pass
            save_state(skipped_version=self.settings.skipped_version, last_check_ts=time.time())
        self._hide_update_toast()
        self.status_label.configure(text="已跳过这个版本")

    def _schedule_update_check(self) -> None:
        """启动 6 秒后查一次（不阻塞界面、不打扰首次运行）。"""
        if not self.settings.check_updates or not is_due(24.0):
            return
        threading.Thread(target=self._check_update_worker, name="update-check",
                         daemon=True).start()

    def _check_update_worker(self, manual: bool = False) -> None:
        try:
            info = self.updater.check(manual=manual)
            save_state(last_check_ts=time.time())
            if info is None:
                if manual:
                    self.events.put(("info", {"message": "已经是最新版本"}))
                return
            if info.tag.lstrip("v") == (self.settings.skipped_version or ""):
                return
            self.events.put(("update", info))
        except UpdateError as exc:
            log.info("检查更新失败：%s", exc)
            if manual:
                self.events.put(("update_error", {"message": str(exc)}))
        except Exception as exc:                      # 更新坏了不能影响主功能
            # 这里以前只写一条 log.info，结果一个 NameError 被完全吞掉、
            # 界面上什么都不出现（踩过）。现在至少留 WARNING，手动点的时候还要回话。
            log.warning("检查更新异常：%s", exc, exc_info=True)
            if manual:
                self.events.put(("update_error", {"message": f"检查更新失败：{exc}"}))

    def _manual_update_check(self) -> None:
        self.status_label.configure(text="正在检查更新…")
        threading.Thread(target=self._check_update_worker, args=(True,),
                         name="update-check-manual", daemon=True).start()

    def _start_update(self) -> None:
        """下载 → 校验 → 起替换脚本 → 退出本进程（脚本负责覆盖并重启）。"""
        info = self.update_info
        if info is None or self.update_busy:
            return
        if not self.updater.can_auto_install(info):
            # JSON 过了代理：期望哈希也来自代理，校验是自证。不替换安装目录。
            self._hide_update_toast()
            self.status_label.configure(
                text=f"{info.tag} 没有 SHA256SUMS.txt.sig，已打开下载页手动安装")
            log.warning("拒绝自动安装：%s 无签名（Release 信息来自 %s）",
                        info.tag, info.route)
            try:
                webbrowser.open(info.html_url)
            except Exception:  # noqa: BLE001
                pass
            return
        self.update_busy = True
        self.update_cancel.clear()
        self.update_progress = DownloadProgress()
        self.toast_primary.configure_text("取消")
        self._toast_show_bar(True)
        self.toast_primary.set_enabled(True)       # 下载中点它 = 取消
        self.toast_later.set_enabled(True)
        self.toast_skip.set_enabled(True)

        def work() -> None:
            try:
                path = self.updater.download(info, progress=self.update_progress,
                                             cancel=self.update_cancel)
                self.updater.verify_package(info, path)
                # 到这里包已下完并验过签。真正「动手」（起替换脚本、关程序）要等用户确认：
                # 录音和本地翻译模型会被打断，不能在用户没留意时发生。
                self.events.put(("update_ready", {"path": str(path), "tag": info.tag}))
            except UpdateError as exc:
                self.events.put(("update_error", {"message": str(exc),
                                                  "canceled": self.update_cancel.is_set()}))
            except Exception as exc:
                log.exception("更新失败")
                self.events.put(("update_error", {"message": f"更新失败：{exc}"}))

        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _update_primary(self) -> None:
        """主按钮：空闲时「下载并安装」，下载中是「取消」。"""
        if self.update_busy:
            self.update_cancel.set()
            self.toast_detail.configure(text=tr("正在取消…"))
            return
        self._start_update()

    def _cancel_update_download(self) -> None:
        """「稍后 / 跳过」时如果还在下载，先把下载停掉（.part 留着，下次接着下）。"""
        if self.update_busy:
            self.update_cancel.set()

    def _confirm_update_restart(self, payload: dict) -> None:
        """包已校验通过：问一次，确认了才起替换脚本并退出。"""
        path, tag = payload["path"], payload.get("tag", "")

        def after(ok) -> None:
            if not ok:
                self._update_failed(tr("已取消安装，随时可以再点「下载并安装」"))
                return
            self.toast_detail.configure(text=tr("准备重启安装…"))

            def work() -> None:
                try:
                    plan = self.updater.apply(Path(path), restart=True)
                    self.events.put(("update_done", plan))
                except UpdateError as exc:
                    self.events.put(("update_error", {"message": str(exc)}))
                except Exception as exc:
                    log.exception("启动替换脚本失败")
                    self.events.put(("update_error", {"message": f"更新失败：{exc}"}))

            threading.Thread(target=work, name="update-apply", daemon=True).start()

        self._ask_styled(
            "安装更新并重启？",
            tr("{tag} 已下载并校验通过。点「立即重启安装」后 LCSAY 会关闭："
               "正在进行的录音和已加载的本地翻译模型会被中断，装完自动重新打开。",
               tag=tag),
            "立即重启安装", "稍后", on_done=after)

    def _on_update_progress(self) -> None:
        progress = self.update_progress
        if not self.update_busy:
            return
        total = progress.total or 0
        if progress.phase in ("downloading", "verifying", "staged"):
            self.toast_bar.set(1.0 if progress.phase != "downloading"
                               else progress.percent / 100.0)
        if progress.phase == "downloading":
            detail = tr("下载中 {pct}% · {done} / {total} MB",
                        pct=f"{progress.percent:.0f}",
                        done=f"{progress.done / 1024 / 1024:.1f}",
                        total=f"{total / 1024 / 1024:.1f}")
            if progress.route:
                detail = f"{detail} · {progress.route}"
            self.toast_detail.configure(text=detail)
        elif progress.phase == "verifying":
            self.toast_detail.configure(text=tr("校验安装包…"))
        elif progress.phase == "staged":
            self.toast_detail.configure(text=tr("准备重启安装…"))

    def _update_failed(self, message: str, canceled: bool = False) -> None:
        self.update_busy = False
        self.update_cancel.clear()
        if canceled:                      # 用户自己点的取消：回到初始状态，不算失败
            self._toast_show_bar(False)
            self.toast_primary.configure_text("下载并安装")
            self.toast_detail.configure(text=tr("已取消下载"))
            self.status_label.configure(text=tr("已取消下载"))
            return
        self._model_loading = False
        self._toast_show_bar(False)
        self.toast_primary.configure_text("重试")
        self.toast_primary.set_enabled(True)
        self.toast_later.set_enabled(True)
        self.toast_skip.set_enabled(True)
        self.toast_detail.configure(text=tr(message))
        self.status_label.configure(text=message)

    def _finish_update(self, plan: dict) -> None:
        self.toast_detail.configure(text=tr("正在重启安装，界面马上会关…"))
        self.update_progress.phase = "staged"
        log.info("替换脚本已启动（-EncodedCommand，不落盘）：工作目录 %s，日志 %s",
                 plan.get("work"), plan.get("log"))
        self.root.after(900, self._quit_for_update)

    def _quit_for_update(self) -> None:
        """先关引擎和窗口，进程退出后替换脚本才会动手。"""
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        self.quit()
