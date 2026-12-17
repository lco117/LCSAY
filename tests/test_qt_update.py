"""更新流程：提示卡、更新内容、下载进度、重启确认。网络与替换脚本全部换成假的。"""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QPushButton, QTextEdit

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui import updates as updates_module
from lcsay.ui.context import AppContext
from lcsay.ui.main_window import MainWindow
from lcsay.update import Asset, ReleaseInfo, ReleaseNote, UpdateError


class FakeUpdater:
    current_version = "1.1.0"
    home = "https://example.invalid"

    def __init__(self) -> None:
        self.installable = True
        self.notes = [ReleaseNote("v2.0.0", "v2.0.0", "2026-12-03T00:00:00Z",
                                  "## 新增\n\n- **Qt** 界面\n\n<script>x</script>\n")]
        self.download_error: Exception | None = None
        self.applied: list[str] = []
        self.polls: list[bool] = []

    latest: ReleaseInfo | None = None

    def check(self, manual: bool = False, poll: bool = False):
        self.polls.append(poll)
        return self.latest

    def fetch_changelog(self, info):
        return self.notes

    def can_auto_install(self, info):
        return self.installable

    def download(self, info, progress=None, cancel=None):
        if self.download_error is not None:
            raise self.download_error
        return self.package

    def verify_package(self, info, path):
        return True

    def apply(self, path, restart=True, **_kw):
        self.applied.append(str(path))
        return {"work": "w", "log": "l"}


def release() -> ReleaseInfo:
    asset = Asset("LCSAY.zip", 3 * 1024 * 1024, "https://example.invalid/x.zip")
    return ReleaseInfo(tag="v2.0.0", version="2.0.0", name="v2.0.0", notes="**重写界面**",
                       published_at="2026-12-03T00:00:00Z",
                       html_url="https://example.invalid/r", zip_asset=asset)


@pytest.fixture()
def setup(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(updates_module, "QUIT_DELAY_MS", 1)
    previous = current_language()
    set_language("zh")
    ctx = AppContext(Settings(theme="dark", ui_lang="zh"))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    updater = FakeUpdater()
    updater.package = tmp_path / "download.zip"      # 下完要算哈希，得是真文件
    updater.package.write_bytes(b"package")
    quits: list[bool] = []
    ctl = updates_module.UpdateController(ctx, win, lambda: quits.append(True),
                                          updater=updater)
    messages: list[str] = []
    ctx.status.connect(messages.append)
    win.show()
    yield ctx, win, ctl, updater, quits, messages
    ctl.close()
    win.allow_close()
    win.close()
    set_language(previous)


def _button(widget, text: str) -> QPushButton:
    return next(b for b in widget.findChildren(QPushButton)
                if b.text() == text and not b.isHidden())


def _offer(ctx, ctl, qtbot) -> None:
    ctx.bridge.post("update", release())
    qtbot.waitUntil(lambda: ctl.notes is not None, timeout=3000)


def test_toast_shows_version_and_summary(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _offer(ctx, ctl, qtbot)
    assert ctl.toast.isVisible()
    assert ctl.toast.title.text() == "LCSAY 2.0.0 可以更新"
    assert ctl.toast.detail.text() == "3.0 MB"
    assert ctl.toast.toolTip() == "1.1.0 → 2.0.0"


@pytest.mark.parametrize("lang", ["zh", "en", "ja", "ko", "de", "es", "ru"])
def test_toast_keeps_one_size_in_every_state(setup, qtbot, tmp_path, lang):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    set_language(lang)
    ctl._retranslate()
    _offer(ctx, ctl, qtbot)
    sizes = []

    def look() -> None:
        ctl.toast.layout().activate()
        sizes.append((ctl.toast.width(), ctl.toast.height()))
        assert ctl.toast.layout().minimumSize().width() <= ctl.toast.width()
        assert ctl.toast.layout().minimumSize().height() <= ctl.toast.height()

    look()
    _downloading_quietly(ctl)
    ctl._render()
    look()
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")
    ctl._hold(package)
    look()
    assert len(set(sizes)) == 1


def test_changelog_is_plain_readonly_text(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _offer(ctx, ctl, qtbot)
    ctl.toast.link.click()
    assert ctl.changelog is not None and ctl.changelog.alive()
    view = ctx.host.card.findChild(QTextEdit)
    assert view.isReadOnly()
    assert "<script>x</script>" in view.toPlainText()
    assert "•  Qt 界面" in view.toPlainText()
    _button(ctx.host.card, "关闭").click()
    assert not ctx.host.active


def test_changelog_error_offers_retry(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _offer(ctx, ctl, qtbot)
    ctl.open_changelog()
    ctx.bridge.post("update_notes", {"tag": "v2.0.0", "notes": [], "error": "超时"})
    assert "超时" in ctl.changelog.text.toPlainText()
    _button(ctx.host.card, "重试").click()
    qtbot.waitUntil(lambda: ctl.notes is not None, timeout=3000)


def test_download_confirm_then_quit(setup, qtbot):
    ctx, _win, ctl, updater, quits, _messages = setup
    _offer(ctx, ctl, qtbot)
    ctl.toast.primary.click()
    assert ctl.busy and ctl.toast.downloading and not ctl.toast.cancel.isHidden()
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    assert updater.applied == []                # 确认之前绝不动手
    _button(ctx.host.card, "立即重启安装").click()
    qtbot.waitUntil(lambda: bool(quits), timeout=3000)
    assert updater.applied == [str(updater.package)]


def test_signed_release_downloads_quietly_and_installs_on_exit(setup, qtbot, tmp_path):
    ctx, _win, ctl, updater, quits, _messages = setup
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")
    updater.download = lambda info, progress=None, cancel=None: package
    info = release()
    info = replace(info, sig_asset=info.zip_asset)
    ctx.bridge.post("update", {"info": info, "manual": False})
    qtbot.waitUntil(lambda: ctl.pending is not None, timeout=3000)
    assert ctl.toast.isVisible() and ctl.toast.detail.text() == "关闭软件时安装"
    assert not ctx.host.active and updater.applied == [] and quits == []
    ctl.toast.close_button.click()
    assert ctl.pending is not None
    assert ctl.install_on_exit() and updater.applied == [str(package)]


def test_exit_install_is_refused_for_changed_package_or_shutdown(setup, qtbot, tmp_path):
    _ctx, _win, ctl, updater, _quits, _messages = setup
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")
    ctl.info = release()
    ctl._hold(package)
    package.write_bytes(b"tampered")
    assert not ctl.install_on_exit()
    ctl._hold(package)
    ctl.session_ending = True
    assert not ctl.install_on_exit() and updater.applied == []


def test_confirm_declined_keeps_the_package(setup, qtbot, tmp_path):
    ctx, _win, ctl, updater, quits, _messages = setup
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")
    downloads: list[bool] = []

    def download(info, progress=None, cancel=None):
        downloads.append(True)
        return package

    updater.download = download
    _offer(ctx, ctl, qtbot)
    ctl.start_download()
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "稍后").click()
    assert not ctl.busy and ctl.toast.primary.text() == "重启安装"
    assert not updater.applied and not quits
    ctl.open_changelog()                        # 更新内容里也不能再给「下载并安装」
    _button(ctx.host.card, "立即重启安装").click()
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "立即重启安装").click()
    qtbot.waitUntil(lambda: bool(quits), timeout=3000)
    assert downloads == [True] and updater.applied == [str(package)]


def test_failed_install_keeps_the_package(setup, qtbot, tmp_path):
    ctx, _win, ctl, updater, _quits, _messages = setup
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")

    def apply(path, restart=True, **_kw):
        raise UpdateError("目录被占用")

    updater.apply = apply
    ctl.info = release()
    ctl._hold(package)
    ctl.toast.primary.click()
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "立即重启安装").click()
    qtbot.waitUntil(lambda: ctl.pending is not None, timeout=3000)
    assert ctl.toast.primary.text() == "再试一次" and ctl.toast.detail.text() == "目录被占用"


def test_confirm_waits_behind_open_dialog(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _offer(ctx, ctl, qtbot)
    ctx.host.choice("别的对话框", "", [("好", True, "primary")])
    ctl.start_download()
    qtbot.waitUntil(lambda: bool(ctx.host._queue), timeout=3000)
    _button(ctx.host.card, "好").click()
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "立即重启安装")


def test_download_error_and_cancel(setup, qtbot):
    ctx, _win, ctl, updater, _quits, messages = setup
    updater.download_error = UpdateError("网络断了")
    _offer(ctx, ctl, qtbot)
    ctl.start_download()
    qtbot.waitUntil(lambda: not ctl.busy, timeout=3000)
    assert ctl.toast.primary.text() == "再试一次" and messages[-1] == "网络断了"
    ctl.failed("x", canceled=True)
    assert ctl.toast.detail.text() == "已取消下载" == messages[-1]


def test_unsigned_release_opens_page_only(setup, qtbot, monkeypatch):
    ctx, _win, ctl, updater, _quits, messages = setup
    opened: list[str] = []
    monkeypatch.setattr(updates_module.webbrowser, "open", opened.append)
    updater.installable = False
    _offer(ctx, ctl, qtbot)
    ctl.start_download()
    assert opened == ["https://example.invalid/r"] and not ctl.toast.isVisible()
    assert "SHA256SUMS.txt.sig" in messages[-1]


def test_skip_and_manual_check(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, messages = setup
    _offer(ctx, ctl, qtbot)
    ctl.open_changelog()
    _button(ctx.host.card, "跳过此版本").click()
    assert ctx.settings.skipped_version == "2.0.0" and not ctl.toast.isVisible()
    events: list[tuple] = []
    ctx.bridge.engine_event.connect(lambda n, p: events.append((n, p)))
    ctx.update_check_requested.emit()
    assert messages[-1] == "正在检查更新…"
    qtbot.waitUntil(lambda: ("info", {"message": "已经是最新版本"}) in events, timeout=3000)


def test_last_failure_is_reported(setup, monkeypatch):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    monkeypatch.setattr(updates_module, "consume_update_result",
                        lambda: {"ok": False, "message": "占用中"})
    ctl.report_last_failure()
    assert ctx.host.active
    _button(ctx.host.card, "知道了").click()


# ---------------------------------------------------------------- 后台下载中退出
def _downloading_quietly(ctl) -> None:
    """装成「后台正在悄悄下载」：不真起下载线程。"""
    ctl.info = release()
    ctl.busy = ctl.silent = True
    ctl.progress.phase, ctl.progress.total, ctl.progress.done = "downloading", 100, 40


def test_quit_goes_straight_through_when_nothing_downloads(setup):
    _ctx, _win, ctl, _updater, _quits, _messages = setup
    proceeded: list[bool] = []
    ctl.guard_quit(lambda: proceeded.append(True))
    assert proceeded == [True]


def test_quit_during_quiet_download_asks_and_can_wait(setup, qtbot, tmp_path):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _downloading_quietly(ctl)
    ctl._publish_status()
    assert ctx.update_status_text == "正在后台下载 v2.0.0：40%"
    proceeded: list[bool] = []
    ctl.guard_quit(lambda: proceeded.append(True))
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "下完再退出").click()
    assert proceeded == [] and ctl.toast.isVisible()
    package = tmp_path / "pkg.zip"
    package.write_bytes(b"package")
    ctl._hold(package)                          # 下完验过签
    assert proceeded == [True] and ctl.pending is not None
    assert ctx.update_status_text == "v2.0.0 已下好，关闭软件时自动安装"


def test_quit_during_quiet_download_can_quit_now(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _downloading_quietly(ctl)
    proceeded: list[bool] = []
    ctl.guard_quit(lambda: proceeded.append(True))
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "直接退出").click()
    assert proceeded == [True]


def test_waiting_quit_still_quits_when_quiet_download_fails(setup, qtbot):
    ctx, _win, ctl, _updater, _quits, _messages = setup
    _downloading_quietly(ctl)
    proceeded: list[bool] = []
    ctl.guard_quit(lambda: proceeded.append(True))
    qtbot.waitUntil(lambda: ctx.host.active, timeout=3000)
    _button(ctx.host.card, "下完再退出").click()
    ctl.failed("网络断了")
    assert proceeded == [True] and ctx.update_status_text == ""


def test_periodic_check_counts_once_and_respects_dismiss(setup, qtbot):
    ctx, ctl, updater = setup[0], setup[2], setup[3]
    ctx.settings.auto_update = False
    updater.latest = release()
    ctl._check_worker()
    qtbot.waitUntil(lambda: not ctl.toast.isHidden(), timeout=2000)
    ctl.dismiss()
    ctl._check_worker()                     # 半小时后又查到同一个版本
    qtbot.wait(50)
    assert ctl.toast.isHidden()
    assert updater.polls == [False, True]   # 一天只有第一次算数
    ctl._check_worker(manual=True)          # 手动查照样弹
    qtbot.waitUntil(lambda: not ctl.toast.isHidden(), timeout=2000)
