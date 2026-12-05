"""Qt 界面入口：建 QApplication、加载字体与样式、接上引擎、显示主窗口。

启动顺序：先定语言与语言表，再建引擎，再建界面。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import traceback

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import fonts, gpulib, secrets
from ..i18n import set_language, tr
from ..logsetup import set_level, setup_logging
from ..settings import Settings, read_ui_scale, refresh_languages
from .context import AppContext
from .hold import HoldToTalk
from .main_window import MainWindow
from .theme import build_qss

log = logging.getLogger("ui.app")

#: 退出时最多等这么久；真卡住了直接结束进程，绝不留一个没有窗口的僵尸
QUIT_WATCHDOG_S = 4.0
SMOKE_UI_MS = 2000


def _load_fonts() -> str:
    """当前界面语言的字体链里第一个装在本机上的字体族名。"""
    installed = set(QFontDatabase.families())
    for family in fonts.families():
        if family in installed:
            return family
    return QApplication.font().family()


def apply_fonts(app: QApplication) -> str:
    """按当前界面语言设置应用字体（启动时与切换语言后各一次）。"""
    family = _load_fonts()
    font = QFont()
    font.setFamilies([family, *fonts.families()])
    font.setPixelSize(13)
    app.setFont(font)
    return family


def _set_app_id() -> None:
    """任务栏按自己的图标分组（否则 python.exe 源码直跑时显示 Python 的图标）。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "LCSAY.RealtimeTranslate")
    except Exception:                           # noqa: BLE001
        pass


class LcsayQtApp:
    """把 QApplication、AppContext、引擎和主窗口串起来，并负责退出收尾。"""

    def __init__(self, app: QApplication, settings: Settings | None = None,
                 verbose: bool = False) -> None:
        self.app = app
        self.verbose = verbose                         # 命令行 -v 压过设置里的日志级别
        gpulib.cleanup_install()                       # 覆盖升级留下的旧文件
        settings = settings or Settings.load()
        settings.speaker_enabled = False               # 开关反映实际状态：启动时没有在采集
        if not verbose:
            set_level(settings.log_level)
        set_language(settings.ui_lang)                 # 建界面前先定语言
        refresh_languages(settings.custom_langs)       # 内置 + 自定义语言表
        self.ctx = AppContext(settings)
        self.font_family = apply_fonts(app)
        log.info("界面字体：%s", self.font_family)
        app.setStyleSheet(build_qss(self.ctx.tokens))
        self.ctx.theme_changed.connect(lambda t: app.setStyleSheet(build_qss(t)))
        # 要在建主窗口之前接上：换语言时先换字体，页面再重建
        self.ctx.rebuild_requested.connect(self._refont)

        secrets.set_failure_handler(
            lambda why: self.ctx.bridge.post("secret_error", {"why": why}))
        from ..engine import Engine

        self.engine = Engine(lambda: self.ctx.settings, on_event=self.ctx.bridge.post)
        self.ctx.engine = self.engine
        from ..telemetry import Telemetry

        self.telemetry = Telemetry(lambda: self.ctx.settings, lambda: self.engine.stats)
        self.ctx.telemetry = self.telemetry
        self.ctx.bridge.set_state_provider(self.engine.state)
        from .controllers import ensure_controllers

        ensure_controllers(self.ctx)

        self.hold = HoldToTalk(self.engine, self.ctx.bridge.post)
        self.ctx.saved.connect(self._after_save)
        self.ctx.bridge.engine_event.connect(self._on_engine_event)
        self._sent_summary = ""
        self.ctx.bridge.state.connect(self._on_state)
        self.window = MainWindow(self.ctx)
        from .ocr_flow import OcrController
        from .overlay_bar import OverlayDriver
        from .pins import SpeakerPinController
        from .startup import StartupController
        from .tray import TrayController
        from .updates import UpdateController

        self.overlay = OverlayDriver(self.ctx, on_open_settings=self.show_settings)
        self.speaker_pin = SpeakerPinController(self.ctx, parent=self.ctx)
        self.ocr = OcrController(self.ctx, parent=self.ctx)
        self.tray = TrayController(self.ctx, self.window, self.show_window, self.quit,
                                   parent=self.ctx)
        self.updates = UpdateController(self.ctx, self.window, self.quit, parent=self.ctx)
        app.commitDataRequest.connect(
            lambda _manager: setattr(self.updates, "session_ending", True))
        assert self.ctx.vr is not None
        self.ctx.vr.attach(self.window)
        self.startup = StartupController(self.ctx, self.window, self.updates, parent=self.ctx)
        app.aboutToQuit.connect(self._on_about_to_quit)
        self.ctx.restart_requested.connect(self.restart)
        self._quitting = False
        self.restarting = False

    def _refont(self) -> None:
        self.font_family = apply_fonts(self.app)
        self.app.setStyleSheet(build_qss(self.ctx.tokens))

    def show_window(self) -> None:
        """把主窗口叫到前面（托盘、悬浮条菜单、第二个实例都走这里）。"""
        window = self.window
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    def edit_bubble(self) -> None:
        """修正气泡热键：主窗口叫到前面，首页的气泡变成输入框。"""
        self.show_window()
        if os.name == "nt":
            try:
                import ctypes

                ctypes.windll.user32.SetForegroundWindow(int(self.window.winId()))
            except Exception:                   # noqa: BLE001
                pass
        self.window.show_page_key("home")
        page = self.window.current_page
        if hasattr(page, "edit_bubble"):
            page.edit_bubble()

    def show_settings(self) -> None:
        """悬浮条右键「打开设置」：主窗口叫到前面并切到「发送与悬浮条」页（开关在那儿）。"""
        self.show_window()
        self.window.show_page_key("output")

    def _after_save(self) -> None:
        """每次落盘后：日志级别生效，热词表热更新给已加载的会话。"""
        if not self.verbose:
            set_level(self.ctx.settings.log_level)
        try:
            self.engine.apply_hotwords()
        except Exception as exc:                # noqa: BLE001
            log.info("推送热词表失败：%s", exc)

    def _on_engine_event(self, name: str, payload: object) -> None:
        """跨页面的事件：主热键切换、状态栏消息。"""
        data = payload if isinstance(payload, dict) else {}
        if name == "toggle":
            self._do_toggle()
        elif name == "edit_bubble":
            self.edit_bubble()
        elif name == "hold_key":
            self.hold.set(bool(data.get("down")))
        elif name == "paste":
            self.ctx.flash(tr("已粘贴 {n} 字到前台窗口", n=data.get("chars", 0)))
        elif name in ("error", "info"):
            self.ctx.flash(str(data.get("message", "")))

    def _on_state(self, state: dict) -> None:
        """一段话发完后在状态栏写发送统计；只在数字变了时写，免得盖掉别的提示。"""
        incr = state.get("incr") or {}
        if state.get("phase") not in ("ready", "idle") or not incr.get("published"):
            return
        summary = tr("已发 {n} 句 · 平均 {ms} ms · 重试 {retries}", n=incr["published"],
                     ms=incr.get("avg_ms", 0), retries=incr.get("retries", 0))
        if summary != self._sent_summary:
            self._sent_summary = summary
            self.ctx.flash(summary)

    def _do_toggle(self) -> None:
        post = self.ctx.bridge.post
        engine = self.engine

        def work() -> None:
            from ..engine import EngineError

            try:
                result = engine.toggle()
                if result.get("reason"):
                    post("error", {"message": result["reason"]})
            except EngineError as exc:
                post("error", {"message": str(exc)})
                post("need_model", {})
            except Exception as exc:
                log.exception("toggle 失败")
                post("error", {"message": f"启动失败：{exc}"})

        threading.Thread(target=work, name="toggle", daemon=True).start()

    def start(self) -> None:
        self.window.show()
        self.tray.start()
        self.ctx.bridge.start()
        if self.ctx.hotkeys is not None:
            self.ctx.hotkeys.register_all()
        if self.telemetry.active:
            self.telemetry.install_hooks()
            self.telemetry.start()
        self.startup.start()
        self.engine.journal.maintain()              # 按保留天数与容量清理过期录音
        if self.ctx.health is not None:
            self.ctx.health.start()
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.start()
        if self.ctx.vr is not None:
            self.ctx.vr.start()
        log.info("界面已就绪")

    def restart(self) -> None:
        """存盘退出，等一切释放干净后再开一个新进程（见 `main`）。"""
        self.restarting = True
        self.quit()

    def quit(self) -> None:
        """真正退出：存盘、关引擎、退事件循环。"""
        if self._quitting:
            return
        self._quitting = True
        watchdog = threading.Timer(QUIT_WATCHDOG_S, self._force_exit)
        watchdog.daemon = True
        watchdog.start()
        self.ctx.closing = True
        self.ctx.bridge.stop()
        self.tray.stop()
        self.startup.close()
        self.updates.close()
        if self.ctx.hotkeys is not None:
            self.ctx.hotkeys.stop_all()
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.stop()
        if self.ctx.vr is not None:
            self.ctx.vr.close()
        self.overlay.close()
        self.speaker_pin.close()
        self.ocr.close()
        try:
            self.ctx.save_now()
        except Exception:                       # noqa: BLE001
            pass
        try:
            if not self.restarting:             # 马上要重开：这次不换文件
                self.updates.install_on_exit()  # 替换脚本等本进程退干净才动手
        except Exception as exc:                # noqa: BLE001
            log.warning("退出时安装更新失败：%s", exc)
        self.window.allow_close()
        self.window.close()
        self.app.quit()

    def _force_exit(self) -> None:
        """退出收尾卡住了：直接结束进程。"""
        if self.restarting:
            relaunch()
        os._exit(0)

    def _on_about_to_quit(self) -> None:
        try:
            self.engine.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.telemetry.stop()               # 引擎关完再收尾，最后一段用量也算上
        except Exception:                       # noqa: BLE001
            pass


SCALE_ENV = "QT_SCALE_FACTOR"
OUR_SCALE_ENV = "LCSAY_QT_SCALE"      # 记下是我们设的：重启出来的子进程会继承环境变量


def apply_ui_scale(scale: float) -> None:
    """整个界面（含字体）按比例缩放。必须在建 QApplication 之前；用户自己设的环境变量优先。"""
    current = os.environ.get(SCALE_ENV)
    if current is not None and current != os.environ.get(OUR_SCALE_ENV):
        return
    os.environ.pop(SCALE_ENV, None)
    os.environ.pop(OUR_SCALE_ENV, None)
    if scale != 1.0:
        os.environ[SCALE_ENV] = os.environ[OUR_SCALE_ENV] = f"{scale:g}"


def relaunch(args: list[str] | None = None) -> None:
    """按原来的参数再开一个自己。"""
    args = sys.argv[1:] if args is None else args
    head = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "lcsay"]
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")     # 单文件版要重新解包
    try:
        subprocess.Popen([*head, *args], env=env, close_fds=True)
    except OSError as exc:
        log.error("重启失败：%s", exc)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv     # 已由 cli 校验过
    verbose = "-v" in args or "--verbose" in args
    setup_logging("DEBUG" if verbose else "INFO")
    _set_app_id()
    apply_ui_scale(read_ui_scale())
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    app.setApplicationName("LCSAY")
    app.setQuitOnLastWindowClosed(False)        # 收进托盘时没有可见窗口，也不能退
    try:
        shell = LcsayQtApp(app, verbose=verbose)
    except Exception:
        log.exception("界面启动失败")
        QMessageBox.critical(None, tr("LCSAY 启动失败"), traceback.format_exc())
        return 1
    shell.start()
    if "--smoke-ui" in args:                    # 打包冒烟：界面起得来就退
        QTimer.singleShot(SMOKE_UI_MS, shell.quit)
    code = app.exec()
    if shell.restarting:
        relaunch(args)
    try:
        logging.shutdown()
    except Exception:                           # noqa: BLE001
        pass
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
