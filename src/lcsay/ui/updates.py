"""更新流程：左下角提示卡、更新内容、下载进度、重启确认。

下载、验签、替换脚本都在 `lcsay.update`（与界面无关）；这里只管界面与线程。
"""

from __future__ import annotations

import logging
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..paths import is_onefile
from ..release_notes import plain_summary, version_arrow
from ..update import (
    DownloadProgress,
    ReleaseInfo,
    ReleaseNote,
    UpdateError,
    Updater,
    consume_update_result,
    is_due,
    load_state,
    save_state,
)
from .context import AppContext
from .dialogs.changelog import ChangelogCard
from .main_window import MainWindow

log = logging.getLogger("ui.updates")

TOAST_WIDTH = 372
#: 启动后多久查一次更新（不阻塞界面、不打扰首次运行）
CHECK_DELAY_MS = 6000
#: 开着的时候每隔这么久再查一次
CHECK_EVERY_MS = 30 * 60 * 1000
#: 提示卡被收起后，同一个版本多久内不再自己弹出来
SNOOZE_HOURS = 24.0
#: 下载期间刷进度的间隔
PROGRESS_MS = 80
#: 替换脚本起来之后多久退出本进程
QUIT_DELAY_MS = 900


class UpdateToast(QFrame):
    """主窗口左下角的更新卡片：标题 + 版本胶囊 + 更新摘要 + 三个按钮，默认隐藏。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setProperty("role", "dialog")
        self.setFixedWidth(TOAST_WIDTH)
        column = self._column = QVBoxLayout(self)
        column.setContentsMargins(18, 14, 18, 14)
        column.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = QLabel(self)
        self.title.setProperty("role", "h3")
        self.pill = self._plain("chip")
        self.pill.setContentsMargins(8, 1, 8, 1)
        self.close_button = QPushButton("×", self)
        self.close_button.setProperty("kind", "ghost")
        self.close_button.setFixedWidth(30)
        head.addWidget(self.title)
        head.addWidget(self.pill)
        head.addStretch(1)
        head.addWidget(self.close_button)
        column.addLayout(head)

        self.summary = self._plain("body")
        column.addWidget(self.summary)
        self.link = QPushButton(self)
        self.link.setProperty("kind", "link")
        self.link.setCursor(Qt.CursorShape.PointingHandCursor)
        column.addWidget(self.link, 0, Qt.AlignmentFlag.AlignLeft)

        self.bar = QProgressBar(self)
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        column.addWidget(self.bar)
        self.detail = self._plain("hint")
        column.addWidget(self.detail)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.primary = QPushButton(self)
        self.primary.setProperty("kind", "primary")
        self.later = QPushButton(self)
        self.skip = QPushButton(self)
        self.skip.setProperty("kind", "ghost")
        row.addWidget(self.primary)
        row.addWidget(self.later)
        row.addWidget(self.skip)
        row.addStretch(1)
        column.addLayout(row)
        self.hide()
        parent.installEventFilter(self)

    def _plain(self, role: str) -> QLabel:
        """版本号、摘要、错误原因都可能来自网络：一律纯文本。"""
        label = QLabel(self)
        label.setProperty("role", role)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(role != "chip")
        return label

    def set_summary(self, text: str) -> None:
        self.summary.setText(text)
        self.summary.setVisible(bool(text))
        self.place()

    def place(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self._column.activate()
        self.resize(TOAST_WIDTH, self._height())
        self.move(round(parent.width() * 0.014),
                  max(0, round(parent.height() * 0.985) - self.height()))

    def _height(self) -> int:
        if self._column.hasHeightForWidth():
            return self._column.totalHeightForWidth(TOAST_WIDTH)
        return self.sizeHint().height()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.place()
        return False

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            height = self._height()
            if height > 0 and height != self.height():
                self.place()
        return result


class UpdateController(QObject):
    """查更新 → 提示卡 → 下载验签 → 确认 → 起替换脚本并退出。"""

    def __init__(self, ctx: AppContext, window: MainWindow, quit_app: Callable[[], None],
                 updater: Updater | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.window = window
        self._quit = quit_app
        self.updater = updater or Updater(lambda: ctx.settings)
        self.info: ReleaseInfo | None = None
        self.progress = DownloadProgress()
        self.cancel = threading.Event()
        self.busy = False
        self.notes: list[ReleaseNote] | None = None     # None = 还在取
        self.notes_tag = ""
        self.changelog: ChangelogCard | None = None
        self._primary_text = "下载并安装"
        self.silent = False                             # 正在后台悄悄下载
        #: 下好验过、等关软件时装的那一份：(发布, 包路径, 验签时的 sha256)
        self.pending: tuple[ReleaseInfo, Path, str] | None = None
        self.session_ending = False                     # 系统在关机 / 注销：别动手
        #: 「下完再退出」：后台包验完签（或下载失败）时调它退出
        self._quit_when_ready: Callable[[], None] | None = None
        self.toast = UpdateToast(window.body_area)
        self.toast.close_button.clicked.connect(self.dismiss)
        self.toast.link.clicked.connect(self.open_changelog)
        self.toast.primary.clicked.connect(self._on_primary)
        self.toast.later.clicked.connect(self.remind_later)
        self.toast.skip.clicked.connect(self.skip_version)
        self._retranslate()
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(PROGRESS_MS)
        self._progress_timer.timeout.connect(self._on_progress)
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(CHECK_DELAY_MS)
        self._check_timer.timeout.connect(self.auto_check)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(CHECK_EVERY_MS)
        self._poll_timer.timeout.connect(self.auto_check)
        ctx.bridge.engine_event.connect(self._on_event)
        ctx.update_check_requested.connect(self.manual_check)
        ctx.rebuild_requested.connect(self._retranslate)

    def schedule_check(self) -> None:
        self._check_timer.start()
        self._poll_timer.start()

    def close(self) -> None:
        self._check_timer.stop()
        self._poll_timer.stop()
        self._progress_timer.stop()
        for signal, slot in ((self.ctx.bridge.engine_event, self._on_event),
                             (self.ctx.update_check_requested, self.manual_check),
                             (self.ctx.rebuild_requested, self._retranslate)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    # ---------- 提示卡 ----------
    def _set_primary(self, text: str) -> None:
        self._primary_text = text
        self.toast.primary.setText(tr(text))

    def _retranslate(self) -> None:
        toast = self.toast
        toast.title.setText(tr("发现新版本"))
        toast.link.setText(tr("查看更新内容 ›"))
        toast.later.setText(tr("稍后"))
        toast.skip.setText(tr("跳过此版本"))
        self._set_primary(self._primary_text)
        if self.pending is not None and not self.busy:
            self._show_pending()
        elif self.info is not None and not self.busy:
            self._set_size_detail()
        self._publish_status()

    def _set_size_detail(self) -> None:
        asset = self.info.zip_asset if self.info is not None else None
        size = asset.size if asset else 0
        self.toast.detail.setText(tr("{size} MB · 下载后自动替换并重启",
                                     size=f"{size / 1024 / 1024:.1f}"))

    def _show_bar(self, show: bool) -> None:
        self.toast.bar.setVisible(show)
        if not show:
            self.toast.bar.setValue(0)
        self.toast.place()

    def show_toast(self, info: ReleaseInfo) -> None:
        if self.busy:
            if self.silent:
                self._reveal()                  # 手动查更新撞上后台下载：把进度亮出来
            return                              # 正在下载上一次的：别把进度卡刷掉
        if self.pending is not None and self.pending[0].tag != info.tag:
            self.pending = None                 # 又出了更新的版本
        self._fill(info)
        if self.pending is not None:
            self._show_pending()
        self._reveal()
        self._ensure_notes(info)

    def _fill(self, info: ReleaseInfo) -> None:
        self.info = info
        self.toast.pill.setText(version_arrow(self.updater.current_version, info.tag))
        self.toast.later.setText(tr("稍后"))
        self._set_size_detail()
        notes = self.notes if self.notes_tag == info.tag else None
        self.toast.set_summary(plain_summary(notes[0].body if notes else info.notes))
        self._set_primary("下载并安装")
        self._show_bar(False)

    def _reveal(self) -> None:
        self.toast.show()
        self.toast.place()
        self.toast.raise_()
        host = self.ctx.host
        if host is not None and host.active:    # 对话框开着：提示卡垫在它下面
            host.raise_()

    def hide_toast(self) -> None:
        self.toast.hide()

    def dismiss(self) -> None:
        """用户自己收起的：记下来，定时检查别过一会儿又弹出来。"""
        if self.info is not None:
            save_state(snoozed_tag=self.info.tag, snoozed_ts=time.time())
        self.hide_toast()

    def _snoozed(self, tag: str) -> bool:
        return load_state().get("snoozed_tag") == tag and not is_due(SNOOZE_HOURS, "snoozed_ts")

    def remind_later(self) -> None:
        if self.pending is not None and not self.busy:
            self.dismiss()                      # 包留着，关软件时照装
            return
        self._cancel_download()
        self.dismiss()
        self.ctx.flash("24 小时内不再提醒这个版本")

    def skip_version(self) -> None:
        self.pending = None
        self._cancel_download()
        self._publish_status()
        if self.info is not None:
            s = self.ctx.settings
            s.skipped_version = self.info.tag.lstrip("v")
            self.ctx.schedule_save()
            save_state(skipped_version=s.skipped_version, last_check_ts=time.time())
        self.hide_toast()
        self.ctx.flash("已跳过这个版本")

    # ---------- 检查 ----------
    def auto_check(self) -> None:
        if not self.ctx.settings.check_updates:
            return
        threading.Thread(target=self._check_worker, name="update-check", daemon=True).start()

    def manual_check(self) -> None:
        self.ctx.flash("正在检查更新…")
        threading.Thread(target=self._check_worker, args=(True,),
                         name="update-check-manual", daemon=True).start()

    def _check_worker(self, manual: bool = False) -> None:
        post = self.ctx.bridge.post
        try:
            # 定时查得勤，自家入口一天只计一次数
            poll = not manual and not is_due(24.0, "counted_ts")
            info = self.updater.check(manual=manual, poll=poll)
            save_state(last_check_ts=time.time())
            if not manual and not poll:
                save_state(counted_ts=time.time())
            if info is None:
                if manual:
                    post("info", {"message": "已经是最新版本"})
                return
            if info.tag.lstrip("v") == (self.ctx.settings.skipped_version or ""):
                return
            post("update", {"info": info, "manual": manual})
        except UpdateError as exc:
            log.info("检查更新失败：%s", exc)
            if manual:
                post("update_error", {"message": str(exc)})
        except Exception as exc:                # 更新坏了不能影响主功能
            log.warning("检查更新异常：%s", exc, exc_info=True)
            if manual:
                post("update_error", {"message": f"检查更新失败：{exc}"})

    # ---------- 更新内容 ----------
    def _ensure_notes(self, info: ReleaseInfo) -> None:
        """后台取「当前版本 → 新版本」之间每个版本的更新说明（取不到不影响更新）。"""
        if self.notes_tag == info.tag:
            return
        self.notes_tag = info.tag
        self.notes = None
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                notes = self.updater.fetch_changelog(info)
            except Exception as exc:            # noqa: BLE001
                log.info("取更新内容失败：%s", exc)
                post("update_notes", {"tag": info.tag, "notes": [],
                                      "error": str(exc) or type(exc).__name__})
                return
            post("update_notes", {"tag": info.tag, "notes": notes})

        threading.Thread(target=work, name="update-notes", daemon=True).start()

    def _on_notes(self, payload: dict) -> None:
        info = self.info
        if info is None or payload.get("tag") != info.tag:
            return
        changelog = self.changelog if self.changelog and self.changelog.alive() else None
        error = str(payload.get("error") or "")
        if error:
            # 没取到 ≠ 没写说明：清掉「已取过」标记，对话框里的「重试」才能再来一次
            self.notes_tag, self.notes = "", None
            if changelog is not None:
                changelog.set_error(error)
            return
        notes = list(payload.get("notes") or [])
        self.notes = notes
        if notes and self.toast.isVisible() and not self.busy:
            self.toast.set_summary(plain_summary(notes[0].body))
        if changelog is not None:
            changelog.set_notes(notes)

    def open_changelog(self) -> None:
        info, host = self.info, self.ctx.host
        if info is None or host is None:
            return
        if self.changelog is not None and self.changelog.alive():
            return
        home = self.updater.home
        web = f"{home}/changelog#{info.tag}" if home else info.html_url
        self.changelog = ChangelogCard(
            host, self.updater.current_version, info.tag, web,
            on_install=None if self.busy else self.start_download,
            on_retry=lambda: self._ensure_notes(info))
        if self.notes is not None:
            self.changelog.set_notes(self.notes)
        elif (info.notes or "").strip():
            self.changelog.set_notes([ReleaseNote(info.tag, info.name, info.published_at,
                                                  info.notes)])
        if self.notes is None and not self.notes_tag:
            self._ensure_notes(info)            # 上次没取到：打开时顺手再取一次

    # ---------- 下载与安装 ----------
    def _on_primary(self) -> None:
        """主按钮：空闲时「下载并安装」，下载中是「取消」。"""
        if self.busy:
            self.cancel.set()
            self.toast.detail.setText(tr("正在取消…"))
            return
        if self.pending is not None:
            info, path, _digest = self.pending
            self.confirm_restart({"path": str(path), "tag": info.tag})
            return
        self.start_download()

    def _cancel_download(self) -> None:
        """「稍后 / 跳过」时如果还在下载，先把下载停掉（.part 留着，下次接着下）。"""
        if self.busy:
            self.cancel.set()

    # ---------- 后台更新的状态与退出 ----------
    def status_text(self) -> str:
        """给关于页的一句话：后台下载进度，或「已下好、关软件时装」。"""
        if self.busy and self.silent and self.info is not None:
            pct = self.progress.percent if self.progress.phase == "downloading" else 100.0
            return tr("正在后台下载 {tag}：{pct}%", tag=self.info.tag, pct=f"{pct:.0f}")
        if self.pending is not None:
            return tr("{tag} 已下好，关闭软件时自动安装", tag=self.pending[0].tag)
        return ""

    def _publish_status(self) -> None:
        text = self.status_text()
        if text != self.ctx.update_status_text:
            self.ctx.update_status_text = text
            self.ctx.update_status.emit(text)

    def guard_quit(self, proceed: Callable[[], None]) -> None:
        """退出前：后台还在下更新就问一句，免得下载被悄悄掐断、下次从头再下。"""
        host = self.ctx.host
        if not (self.busy and self.silent) or host is None or self.session_ending:
            proceed()
            return

        def done(choice: object) -> None:
            if choice == "quit":
                proceed()
            elif choice == "wait":
                self._quit_when_ready = proceed
                self._reveal()                  # 把进度亮出来，看得到还要等多久
                self.ctx.flash(tr("下完会自动安装并退出"))

        pct = f"{self.progress.percent:.0f}"
        tag = self.info.tag if self.info is not None else ""
        host.when_free(lambda: host.choice(
            "更新还没下完",
            tr("{tag} 正在后台下载（{pct}%）。现在退出会中断下载，下次启动要从头再下。",
               tag=tag, pct=pct),
            [("下完再退出", "wait", "primary"), ("直接退出", "quit", ""),
             ("取消", "cancel", "ghost")],
            on_done=done, width=440))

    def _quit_if_waiting(self) -> None:
        proceed, self._quit_when_ready = self._quit_when_ready, None
        if proceed is not None:
            proceed()

    # ---------- 后台下载，关软件时安装 ----------
    def _may_auto(self, info: ReleaseInfo) -> bool:
        """只有能验签、能原地替换的安装版才悄悄下。"""
        root = getattr(self.updater, "install_root", None)
        return (bool(self.ctx.settings.auto_update) and info.sig_asset is not None
                and self.updater.can_auto_install(info) and (root is None or root() is not None))

    def _offer(self, info: ReleaseInfo, manual: bool) -> None:
        if not manual and (self._snoozed(info.tag) or self._on_screen(info.tag)):
            return
        if manual or not self._may_auto(info) or self.busy or self.pending is not None:
            self.show_toast(info)
            return
        self._fill(info)
        self._ensure_notes(info)
        self.start_download(silent=True)

    def _on_screen(self, tag: str) -> bool:
        """这个版本已经在卡片上，或已下好等着装：定时检查不用再动它。"""
        if self.pending is not None and self.pending[0].tag == tag:
            return True
        return self.toast.isVisible() and self.info is not None and self.info.tag == tag

    def _hold(self, path: Path) -> None:
        info = self.info
        assert info is not None
        try:
            digest = Updater.sha256_of(path)
        except OSError as exc:
            self.failed(f"更新失败：{exc}")
            return
        self.pending = (info, path, digest)
        self.busy = self.silent = False
        self.cancel.clear()
        self._progress_timer.stop()
        self._show_bar(False)
        self._show_pending()
        self._reveal()
        self._publish_status()
        self._quit_if_waiting()             # 选过「下完再退出」：退出时 install_on_exit 会装

    def _show_pending(self) -> None:
        assert self.pending is not None
        self._set_primary("立即重启安装")
        self.toast.later.setText(tr("知道了"))
        self.toast.detail.setText(tr("{tag} 已下载并验过签，关闭软件时自动安装",
                                     tag=self.pending[0].tag))
        self.toast.place()

    def install_on_exit(self) -> bool:
        """用户退出软件时装上后台下好的包（不重启）。系统关机时不装。"""
        pending, self.pending = self.pending, None
        if pending is None or self.session_ending or not self.ctx.settings.auto_update:
            return False
        info, path, digest = pending
        try:
            if Updater.sha256_of(path) != digest:
                log.warning("待安装的包在下载后变了，放弃安装 %s", info.tag)
                return False
            self.updater.apply(path, restart=False)
        except (OSError, UpdateError) as exc:
            log.warning("退出时安装 %s 失败：%s", info.tag, exc)
            return False
        log.info("退出后安装 %s", info.tag)
        return True

    def start_download(self, silent: bool = False) -> None:
        """下载 → 校验 → 问一次 → 起替换脚本 → 退出本进程（脚本负责覆盖并重启）。"""
        info = self.info
        if info is None or self.busy:
            return
        if not self.updater.can_auto_install(info):
            self.hide_toast()
            if is_onefile():
                self.ctx.flash(tr("单文件版请下载新的 exe 替换旧的，已打开下载页"))
            else:
                # JSON 过了代理：期望哈希也来自代理，校验是自证。不替换安装目录。
                self.ctx.flash(tr("{tag} 没有 SHA256SUMS.txt.sig，已打开下载页手动安装",
                                  tag=info.tag))
                log.warning("拒绝自动安装：%s 无签名（Release 信息来自 %s）",
                            info.tag, info.route)
            try:
                webbrowser.open(info.html_url)
            except Exception:                   # noqa: BLE001
                pass
            return
        self.busy, self.silent = True, silent
        self.cancel.clear()
        self.progress = DownloadProgress()
        self._set_primary("取消")               # 下载中点它 = 取消
        self._show_bar(True)
        self._progress_timer.start()
        progress, cancel, post = self.progress, self.cancel, self.ctx.bridge.post

        def work() -> None:
            try:
                path = self.updater.download(info, progress=progress, cancel=cancel)
                self.updater.verify_package(info, path)
                # 到这里包已下完并验过签。真正「动手」（起替换脚本、关程序）要等用户确认：
                # 录音和本地翻译模型会被打断，不能在用户没留意时发生。
                post("update_ready", {"path": str(path), "tag": info.tag})
            except UpdateError as exc:
                post("update_error", {"message": str(exc), "canceled": cancel.is_set()})
            except Exception as exc:
                log.exception("更新失败")
                post("update_error", {"message": f"更新失败：{exc}"})

        threading.Thread(target=work, name="update-download", daemon=True).start()
        self._publish_status()

    def _on_progress(self) -> None:
        if not self.busy:
            self._progress_timer.stop()
            return
        progress = self.progress
        total = progress.total or 0
        if self.silent:
            self._publish_status()
        if progress.phase in ("downloading", "verifying", "staged"):
            fraction = 1.0 if progress.phase != "downloading" else progress.percent / 100.0
            self.toast.bar.setValue(round(fraction * 1000))
        if progress.phase == "downloading":
            detail = tr("下载中 {pct}% · {done} / {total} MB",
                        pct=f"{progress.percent:.0f}",
                        done=f"{progress.done / 1024 / 1024:.1f}",
                        total=f"{total / 1024 / 1024:.1f}")
            if progress.route:
                detail = f"{detail} · {progress.route}"
            self.toast.detail.setText(detail)
        elif progress.phase == "verifying":
            self.toast.detail.setText(tr("校验安装包…"))
        elif progress.phase == "staged":
            self.toast.detail.setText(tr("准备重启安装…"))

    def confirm_restart(self, payload: dict) -> None:
        """包已校验通过：问一次，确认了才起替换脚本并退出。"""
        host = self.ctx.host
        if host is None:
            return
        self._progress_timer.stop()
        path, tag = str(payload["path"]), str(payload.get("tag", ""))

        def after(ok: object) -> None:
            if not ok:
                if self.info is not None and self._may_auto(self.info):
                    self._hold(Path(path))
                else:
                    self.failed(tr("已取消安装，随时可以再点「下载并安装」"))
                return
            self.pending = None                 # 现在就装，退出时别再装一遍
            self.toast.detail.setText(tr("准备重启安装…"))
            post = self.ctx.bridge.post

            def work() -> None:
                try:
                    post("update_done", self.updater.apply(Path(path), restart=True))
                except UpdateError as exc:
                    post("update_error", {"message": str(exc)})
                except Exception as exc:
                    log.exception("启动替换脚本失败")
                    post("update_error", {"message": f"更新失败：{exc}"})

            threading.Thread(target=work, name="update-apply", daemon=True).start()

        host.when_free(lambda: host.choice(
            "安装更新并重启？",
            tr("{tag} 已下载并校验通过。点「立即重启安装」后 LCSAY 会关闭：正在进行的录音和已加载的本地翻译模型会被中断，装完自动重新打开。",  # noqa: E501
               tag=tag),
            [("立即重启安装", True, "primary"), ("稍后", False, "ghost")],
            on_done=after))

    def failed(self, message: str, canceled: bool = False) -> None:
        if self.silent:                         # 后台下载没成：退回普通提示卡，让用户自己决定
            self.busy = self.silent = False
            self._progress_timer.stop()
            log.info("后台下载更新失败：%s", message)
            self._publish_status()
            if canceled:
                self._quit_when_ready = None    # 自己点了取消：那就不替他退出
            elif self._quit_when_ready is not None:
                self._quit_if_waiting()         # 下不成也照他说的退出，下次启动再来
                return
            if self.info is not None and not canceled:
                self._fill(self.info)
                self._reveal()
            return
        self.busy = False
        self.cancel.clear()
        self._progress_timer.stop()
        self._show_bar(False)
        if canceled:                            # 用户自己点的取消：回到初始状态，不算失败
            self._set_primary("下载并安装")
            self.toast.detail.setText(tr("已取消下载"))
            self.ctx.flash(tr("已取消下载"))
        else:
            self._set_primary("重试")
            self.toast.detail.setText(tr(message))
            self.ctx.flash(message)
        self.toast.place()

    def finish(self, plan: dict) -> None:
        self.toast.detail.setText(tr("正在重启安装，界面马上会关…"))
        self.progress.phase = "staged"
        log.info("替换脚本已启动（-EncodedCommand，不落盘）：工作目录 %s，日志 %s",
                 plan.get("work"), plan.get("log"))
        # 先关引擎和窗口，进程退出后替换脚本才会动手
        QTimer.singleShot(QUIT_DELAY_MS, self, self._quit)

    def report_last_failure(self) -> None:
        """替换脚本在程序之外跑，失败时用户只会看到「怎么还是旧版本」：这里把原因说出来。"""
        host = self.ctx.host
        result = consume_update_result()
        if host is None or not result or result.get("ok", True):
            return
        reason = str(result.get("message") or tr("未知原因"))
        host.when_free(lambda: host.choice(
            "上次更新没有完成", tr("上次更新没有完成，原因：{reason}", reason=reason),
            [("知道了", True, "primary")]))

    # ---------- 事件 ----------
    def _on_event(self, name: str, payload: object) -> None:
        if name == "update" and isinstance(payload, ReleaseInfo):
            self.show_toast(payload)
            return
        data = payload if isinstance(payload, dict) else {}
        if name == "update" and isinstance(data.get("info"), ReleaseInfo):
            self._offer(data["info"], bool(data.get("manual")))
        elif name == "update_notes":
            self._on_notes(data)
        elif name == "update_ready":
            if self.silent:
                self._hold(Path(str(data["path"])))
            else:
                self.confirm_restart(data)
        elif name == "update_error":
            self.failed(str(data.get("message", "")), canceled=bool(data.get("canceled")))
        elif name == "update_done":
            self.finish(data)
