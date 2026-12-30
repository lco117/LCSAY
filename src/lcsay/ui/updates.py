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

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QWidget,
)

from .. import __version__
from ..i18n import tr
from ..paths import is_appimage, is_onefile
from ..release_notes import version_arrow
from ..update import (
    DownloadProgress,
    ReleaseInfo,
    ReleaseNote,
    UpdateError,
    Updater,
    bad_versions,
    consume_update_result,
    is_due,
    load_state,
    mark_bad_version,
    save_state,
)
from .context import AppContext
from .dialogs.changelog import ChangelogCard
from .main_window import MainWindow

log = logging.getLogger("ui.updates")

#: 三种状态一样大，切换时卡片不跳
TOAST_WIDTH = 320
TOAST_HEIGHT = 78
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


class _Elided(QLabel):
    """单行，放不下就省略号；`text()` 仍是全文。版本号和错误原因来自网络：纯文本。"""

    def __init__(self, role: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setProperty("role", role)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                             rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


class UpdateToast(QFrame):
    """主窗口左下角的更新卡片，默认隐藏。

    平时是两行字加右边的按钮；下载中换成标题、进度条、进度数字。
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setProperty("role", "dialog")
        self.setFixedSize(TOAST_WIDTH, TOAST_HEIGHT)
        grid = self._grid = QGridLayout(self)
        grid.setContentsMargins(16, 8, 12, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        grid.setColumnStretch(0, 1)

        self.title = _Elided("h3", self)
        self.bar = QProgressBar(self)
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(4)
        self.under = QWidget(self)
        row = QHBoxLayout(self.under)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.detail = _Elided("hint", self.under)
        self.link = QPushButton(self.under)
        self.cancel = QPushButton(self.under)
        for button in (self.link, self.cancel):
            button.setProperty("kind", "link")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.detail)
        row.addWidget(self.link)
        row.addStretch(1)
        row.addWidget(self.cancel)

        self.primary = QPushButton(self)
        self.primary.setProperty("kind", "primary")
        self.close_button = QPushButton("×", self)
        self.close_button.setProperty("kind", "ghost")
        self.close_button.setFixedSize(22, 20)
        self.close_button.setStyleSheet("min-height:0; padding:0; font-size:16px;")
        self.downloading = False
        self._arrange()
        self.hide()
        parent.installEventFilter(self)

    def set_downloading(self, on: bool) -> None:
        if on != self.downloading:
            self.downloading = on
            self._arrange()

    def _arrange(self) -> None:
        grid, down = self._grid, self.downloading
        for widget in (self.title, self.bar, self.under, self.primary, self.close_button):
            grid.removeWidget(widget)
        middle = Qt.AlignmentFlag.AlignVCenter
        for row in range(3):
            grid.setRowStretch(row, 0)
        if down:
            grid.addWidget(self.title, 0, 0, 1, 2)
            grid.addWidget(self.close_button, 0, 2)
            grid.addWidget(self.bar, 1, 0, 1, 3)
            grid.addWidget(self.under, 2, 0, 1, 3)
        else:
            grid.setRowStretch(0, 1)            # 两行字在卡片里上下居中
            grid.setRowStretch(3, 1)
            grid.addWidget(self.title, 1, 0, Qt.AlignmentFlag.AlignBottom)
            grid.addWidget(self.under, 2, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(self.primary, 0, 1, 4, 1, middle)
            grid.addWidget(self.close_button, 0, 2, 4, 1, middle)
        if down:
            grid.setRowStretch(3, 0)
        self.bar.setVisible(down)
        self.cancel.setVisible(down)
        self.link.setVisible(not down)
        self.primary.setVisible(not down)

    def place(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.move(round(parent.width() * 0.014),
                  max(0, round(parent.height() * 0.985) - self.height()))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.place()
        return False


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
        self._error = ""                                # 上次下载 / 安装没成的原因
        self._note = ""                                 # 「已取消下载」之类，顶掉大小那一行
        self.silent = False                             # 正在后台悄悄下载
        #: 下好验过、还没装的那一份：(发布, 包路径, 验签时的 sha256)。有它就不再重新下载
        self.pending: tuple[ReleaseInfo, Path, str] | None = None
        self._applying: tuple[ReleaseInfo, Path, str] | None = None   # 替换脚本正在起
        self.session_ending = False                     # 系统在关机 / 注销：别动手
        #: 「下完再退出」：后台包验完签（或下载失败）时调它退出
        self._quit_when_ready: Callable[[], None] | None = None
        self.toast = UpdateToast(window.body_area)
        self.toast.close_button.clicked.connect(self._on_close)
        self.toast.link.clicked.connect(self.open_changelog)
        self.toast.primary.clicked.connect(self._on_primary)
        self.toast.cancel.clicked.connect(self._on_primary)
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
    def _retranslate(self) -> None:
        self.toast.link.setText(tr("更新内容 ›"))
        self.toast.cancel.setText(tr("取消"))
        self.toast.close_button.setToolTip(tr("稍后"))
        self._render()
        self._publish_status()

    def _render(self) -> None:
        """按当前状态重写卡片上的字。下载中的进度数字由 `_on_progress` 刷。"""
        info, toast = self.info, self.toast
        if info is None:
            return
        version = info.tag.lstrip("v")
        toast.set_downloading(self.busy)
        tip, primary = version_arrow(self.updater.current_version, info.tag), "更新"
        if self.busy:
            toast.title.setText(tr("正在下载 {tag}", tag=version))
        elif self._applying is not None:
            toast.title.setText(tr("{tag} 已就绪", tag=version))
            toast.detail.setText(tr("正在重启安装…"))
        elif self._error:
            toast.title.setText(tr("更新失败"))
            toast.detail.setText(tr(self._error))
            tip, primary = tr(self._error), "再试一次"
        elif self.pending is not None:
            auto = self.ctx.settings.auto_update
            toast.title.setText(tr("{tag} 已就绪", tag=version))
            toast.detail.setText(tr("关闭软件时安装" if auto else "已下载，还没安装"))
            tip = tr("{tag} 已下载并验过签，关闭软件时自动安装" if auto
                     else "{tag} 已下载并验过签，随时可以安装", tag=info.tag)
            primary = "重启安装"
        else:
            size = info.zip_asset.size if info.zip_asset else 0
            toast.title.setText(tr("LCSAY {tag} 可以更新", tag=version))
            toast.detail.setText(tr(self._note) if self._note
                                 else f"{size / 1024 / 1024:.1f} MB")
        toast.setToolTip(tip)
        toast.primary.setText(tr(primary))
        toast.primary.setEnabled(self._applying is None)

    def show_toast(self, info: ReleaseInfo) -> None:
        if self.busy:
            if self.silent:
                self._reveal()                  # 手动查更新撞上后台下载：把进度亮出来
            return                              # 正在下载上一次的：别把进度卡刷掉
        if self.pending is not None and self.pending[0].tag != info.tag:
            self.pending = None                 # 又出了更新的版本
        self._fill(info)
        self._reveal()
        self._ensure_notes(info)

    def _fill(self, info: ReleaseInfo) -> None:
        self.info = info
        self._error = self._note = ""
        self.toast.bar.setValue(0)
        self._render()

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

    def _on_close(self) -> None:
        """卡片上的 ×：下载中只是收起（照常下），其余等于「稍后」。"""
        if self.busy:
            self.dismiss()
        else:
            self.remind_later()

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
        if not self.ctx.settings.check_updates or is_appimage():   # 发布里还没有 Linux 的包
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
                    unseen = getattr(self.updater, "no_drafts_listed", False)
                    post("info", {"message": "没有看到草稿：token 可能没有写权限" if unseen
                                  else "已经是最新版本"})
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
        ready = self.pending is not None and self.pending[0].tag == info.tag
        self.changelog = ChangelogCard(
            host, self.updater.current_version, info.tag, web,
            on_install=None if self.busy else self.start_download,
            install_text="立即重启安装" if ready else "下载并安装",
            on_skip=self.skip_version,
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
        """卡片上的主按钮（更新 / 重启安装 / 再试一次），下载中是「取消」。"""
        if self.busy:
            self.cancel.set()
            self.toast.detail.setText(tr("正在取消…"))
            return
        if self.pending is not None:
            self._install_pending()
            return
        self.start_download()

    def _install_pending(self) -> None:
        assert self.pending is not None
        info, path, _digest = self.pending
        self.confirm_restart({"path": str(path), "tag": info.tag})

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
            text = ("{tag} 已下好，关闭软件时自动安装" if self.ctx.settings.auto_update
                    else "{tag} 已下好，还没安装")
            return tr(text, tag=self.pending[0].tag)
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
        if not manual and info.tag.lstrip("vV") in bad_versions():
            log.info("%s 在这台电脑上启动失败过，自动更新不再提供", info.tag)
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

    def _remember(self, path: Path) -> bool:
        """记下验过签的包：之后不管怎么点，都直接用它。"""
        info = self.info
        assert info is not None
        try:
            digest = Updater.sha256_of(path)
        except OSError as exc:
            self.failed(f"更新失败：{exc}")
            return False
        self.pending = (info, path, digest)
        self._error = self._note = ""
        return True

    def _hold(self, path: Path) -> None:
        if not self._remember(path):
            return
        self.busy = self.silent = False
        self.cancel.clear()
        self._progress_timer.stop()
        self._render()
        self._reveal()
        self._publish_status()
        self._quit_if_waiting()             # 选过「下完再退出」：退出时 install_on_exit 会装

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
            self._report_update_start(info.tag, "exit")
            self.updater.apply(path, restart=False, version=info.tag.lstrip("vV"))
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
        if self.pending is not None and self.pending[0].tag == info.tag:
            _info, path, digest = self.pending
            try:
                intact = Updater.sha256_of(path) == digest
            except OSError:
                intact = False                  # 临时目录被清过：只能重下
            if intact:
                self._install_pending()
                return
            self.pending = None
        if not self.updater.can_auto_install(info):
            self.hide_toast()
            if is_onefile():
                self.ctx.flash(tr("单文件版请下载新的 exe 替换旧的，已打开下载页"))
            elif is_appimage():
                self.ctx.flash(tr("Linux 版还不能自动更新，已打开下载页"))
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
        self._error = self._note = ""
        self.toast.bar.setValue(0)
        self.toast.detail.setText("")
        self._render()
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
            detail = tr("{pct}% · {done} / {total} MB",
                        pct=f"{progress.percent:.0f}",
                        done=f"{progress.done / 1024 / 1024:.1f}",
                        total=f"{total / 1024 / 1024:.1f}")
            self.toast.detail.setText(detail)
            self.toast.detail.setToolTip(progress.route or "")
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
                return                          # 包留着，下次直接装
            self._applying, self.pending = self.pending, None   # 现在就装，退出时别再装一遍
            self._error = ""
            self._render()
            post = self.ctx.bridge.post
            self._report_update_start(tag, "restart")

            def work() -> None:
                try:
                    post("update_done", self.updater.apply(
                        Path(path), restart=True, version=tag.lstrip("vV")))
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
        if self._applying is not None:          # 是安装没起来，包还在：重试不用再下
            self.pending, self._applying = self._applying, None
        if canceled:                            # 用户自己点的取消：回到初始状态，不算失败
            self._error, self._note = "", "已取消下载"
            self.ctx.flash(tr("已取消下载"))
        else:
            self._error = message
            self.ctx.flash(message)
        self._render()

    def finish(self, plan: dict) -> None:
        self.toast.detail.setText(tr("正在重启安装…"))
        self.progress.phase = "staged"
        log.info("替换脚本已启动（-EncodedCommand，不落盘）：工作目录 %s，日志 %s",
                 plan.get("work"), plan.get("log"))
        # 先关引擎和窗口，进程退出后替换脚本才会动手
        QTimer.singleShot(QUIT_DELAY_MS, self, self._quit)

    def _report_update_start(self, tag: str, how: str) -> None:
        """用户确认更新（或退出时装上后台下好的包）：报一条「从哪个版本到哪个版本」。

        软件马上就要退出，所以走 `push`（立刻发），而不是等定时上报。
        """
        telemetry = self.ctx.telemetry
        if telemetry is None:
            return
        try:
            telemetry.push("update_start", ver=tag.lstrip("vV"), where=how,
                           **{"from": __version__})
        except Exception:                               # 统计不能挡住更新
            log.debug("上报更新开始失败", exc_info=True)

    def report_last_failure(self) -> None:
        """替换脚本在程序之外跑，失败时用户只会看到「怎么还是旧版本」：这里把原因说出来。"""
        host = self.ctx.host
        result = consume_update_result()
        if result and result.get("rolledBack"):
            self._on_rolled_back(result)
            return
        if host is None or not result or result.get("ok", True):
            return
        reason = str(result.get("message") or tr("未知原因"))
        host.when_free(lambda: host.choice(
            "上次更新没有完成", tr("上次更新没有完成，原因：{reason}", reason=reason),
            [("知道了", True, "primary")]))

    def _on_rolled_back(self, result: dict) -> None:
        """新版本起不来、替换脚本已经把旧版本换了回来：记下这个版本、报上去、告诉用户。"""
        bad = str(result.get("badVersion") or "")
        mark_bad_version(bad)                           # 自动更新不再提供它，免得反复下载、反复回退
        telemetry = self.ctx.telemetry
        if telemetry is not None:
            try:
                telemetry.push("update_rollback", ver=bad, where=str(result.get("stage") or ""),
                               **{"from": __version__})
            except Exception:
                log.debug("上报回退失败", exc_info=True)
        host = self.ctx.host
        if host is None:
            return
        reason = str(result.get("message") or tr("未知原因"))
        host.when_free(lambda: host.choice(
            "新版本没能启动，已自动回退",
            tr("新版本 {ver} 没能在这台电脑上正常启动，已自动回到更新前的版本，之后不会再自动安装它。原因：{reason}",  # noqa: E501
               ver=bad, reason=reason),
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
            silent = self.silent
            self._hold(Path(str(data["path"])))     # 先记下包：问的时候点「稍后」也不用重下
            if not silent and self.pending is not None:
                self.confirm_restart(data)
        elif name == "update_error":
            self.failed(str(data.get("message", "")), canceled=bool(data.get("canceled")))
        elif name == "update_done":
            self.finish(data)
