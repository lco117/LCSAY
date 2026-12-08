"""「一键安装 VB-CABLE」按钮：下载（镜像优先、官网兜底）→ 核对哈希 → 打开官方安装程序。

「同声传译」页和「开启步骤」弹窗各放一个；同一时间只跑一次下载。
"""

from __future__ import annotations

import logging
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ... import vbcable
from ...downloader import DownloadCanceled
from ...i18n import tr

log = logging.getLogger("ui.vbcable")

_busy = threading.Lock()


class CableInstallButton(QPushButton):
    _progress = Signal(int, int)
    _fetched = Signal(str)
    _failed = Signal(str)

    def __init__(self, flash: Callable[[str], None], parent: QWidget | None = None,
                 fetch: Callable[..., Path] = vbcable.fetch,
                 launch: Callable[[Path], None] = vbcable.launch) -> None:
        super().__init__(tr("一键安装 VB-CABLE"), parent)
        self.flash = flash
        self._fetch = fetch
        self._launch = launch
        self.clicked.connect(self.start)
        self._progress.connect(self._on_progress)
        self._fetched.connect(self._on_fetched)
        self._failed.connect(self._on_failed)

    def start(self) -> None:
        if not _busy.acquire(blocking=False):
            return                              # 另一个按钮正在下
        self.setEnabled(False)
        self.setText(tr("正在下载…"))

        def work() -> None:
            try:
                setup = self._fetch(progress=lambda done, total: self._progress.emit(done, total))
            except DownloadCanceled:
                self._failed.emit("")
            except Exception as exc:            # noqa: BLE001
                log.warning("下载 VB-CABLE 失败：%s", exc)
                self._failed.emit(str(exc) or type(exc).__name__)
            else:
                self._fetched.emit(str(setup))
            finally:
                _busy.release()

        threading.Thread(target=work, name="vbcable", daemon=True).start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.setText(tr("正在下载… {pct}%", pct=min(100, done * 100 // total)))

    def _on_fetched(self, setup: str) -> None:
        self.setEnabled(True)
        try:
            self._launch(Path(setup))
        except vbcable.SetupCancelled:
            self.setText(tr("一键安装 VB-CABLE"))
            self.flash(tr("没有授权，安装没开始"))
            return
        except Exception as exc:                # noqa: BLE001
            self._on_failed(str(exc))
            return
        self.setText(tr("重新打开安装程序"))
        self.flash(tr("已打开 VB-CABLE 安装程序：点「Install Driver」，装完重启电脑"))

    def _on_failed(self, why: str) -> None:
        self.setEnabled(True)
        self.setText(tr("一键安装 VB-CABLE"))
        if why:
            self.flash(tr("下载 VB-CABLE 失败，已打开官网下载页：{err}", err=why[:80]))
            webbrowser.open(vbcable.HOME_URL)


def cable_credit(parent: QWidget | None = None) -> QLabel:
    """注明来源（VB-CABLE 的许可要求写明出处与捐赠软件）。"""
    label = QLabel(f'{tr("VB-CABLE 由 VB-Audio 出品，是捐赠软件：")}'
                   f'<a href="{vbcable.HOME_URL}">www.vb-cable.com</a>', parent)
    label.setProperty("role", "hint")
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setOpenExternalLinks(True)
    label.setWordWrap(True)
    return label
