"""Qt 界面入口：建 QApplication、加载字体与样式、接上引擎、显示主窗口。

启动顺序：Windows 上原生启动画面已经挂好（打包版在运行时钩子里，源码直跑在 `__main__`）；
这里建 QApplication，
让字体库在后台线程里填着（见 `fontwarm`），同时导入界面模块、定语言、建引擎，
最后才设字体、建主窗口。主窗口第一次画出来时收起启动画面、记一行启动耗时。
"""

from __future__ import annotations

import importlib
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
from typing import TYPE_CHECKING

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from .. import __version__, fonts, startup_marker, winsplash
from ..boot import BootTimer
from ..i18n import set_language, tr
from ..logsetup import set_level, setup_logging
from ..paths import is_appimage
from ..settings import LANG_LABELS, Settings, read_ui_scale, refresh_languages
from . import fontwarm
from .appicon import app_icon
from .fontwarm import installed, warm_in_background
from .splash import show_splash

if TYPE_CHECKING:
    from ..engine import Engine
    from ..history_backup import Recovery
    from ..soundpad import SoundPad
    from .quick_input import QuickInput

log = logging.getLogger("ui.app")

#: 退出时最多等这么久；真卡住了直接结束进程，绝不留一个没有窗口的僵尸
QUIT_WATCHDOG_S = 4.0
SMOKE_UI_MS = 2000
#: 主窗口出来后隔这么久再做切页用的预热，别和开头那阵抢
WARM_DELAY_MS = 800
#: 主窗口迟迟画不出来时，最多等这么久就收起启动画面、照常起后台服务
FIRST_FRAME_TIMEOUT_MS = 5000
#: 主窗口淡入的时长（启动画面同时淡出）
FADE_MS = 200

#: 建界面要用到的模块，启动时按这个顺序导入（顺序即处理消息的间隔）。都放在建好
#: QApplication 之后：那时字体库已经在后台填着，导入跟它同时进行
#: （`gpulib` 会带进 urllib，也是因此没放在文件顶上）
UI_MODULES = (
    "..engine", "..telemetry", ".context", ".controllers", ".dictation_window", ".hold",
    ".main_window", ".ocr_flow", ".overlay_bar", ".pet.controller", ".pins", ".startup",
    ".subtitle", ".theme", ".tray", ".updates",
)


def _load_fonts() -> str:
    """当前界面语言的字体链里第一个装在本机上的字体族名。"""
    chain = fonts.families()
    found = installed(chain)                    # Windows 上问 GDI，不等后台填字体库
    if found is None:
        found = set(QFontDatabase.families())
    for family in chain:
        if family in found:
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
    """源码直跑时让任务栏按自己的图标分组（否则显示 Python 的图标）。

    打包版不设：安装程序的快捷方式不带这个 ID，设了之后任务栏对不上号，
    会显示成 Windows 默认的程序图标。
    """
    if os.name != "nt" or getattr(sys, "frozen", False):
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "LCSAY.RealtimeTranslate")
    except Exception:                           # noqa: BLE001
        pass


class FirstFrame(QObject):
    """窗口第一次画出来之后调一次 `on_done`（画完、贴上屏之后，不在绘制过程中）。"""

    def __init__(self, window: QWidget, on_done) -> None:
        super().__init__(window)
        self._on_done = on_done
        self._fired = False
        window.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Paint and not self._fired:
            self._fired = True
            watched.removeEventFilter(self)
            QTimer.singleShot(0, self._on_done)
        return False


class LcsayQtApp:
    """把 QApplication、AppContext、引擎和主窗口串起来，并负责退出收尾。"""

    def __init__(self, app: QApplication, settings: Settings | None = None,
                 verbose: bool = False, boot: BootTimer | None = None) -> None:
        boot = boot or BootTimer()
        self.app = app
        self._quick: QuickInput | None = None
        self._soundpad: SoundPad | None = None
        # Qt 画的启动画面跟主线程同住：逐个导入、每步之间处理一次窗口消息，它才不会被系统
        # 当成「无响应」（转圈光标）。原生启动画面有自己的线程，不用管。
        breathe = app.processEvents if winsplash.shown_ms() is None else (lambda: None)
        for name in UI_MODULES:
            importlib.import_module(name, __package__)
            breathe()
        from .. import gpulib, secrets
        from ..engine import Engine
        from ..telemetry import Telemetry
        from .board_ctl import BoardController
        from .context import AppContext
        from .controllers import ensure_controllers
        from .dictation_window import DictationController
        from .hold import HoldToTalk
        from .main_window import MainWindow
        from .ocr_flow import OcrController
        from .overlay_bar import OverlayDriver
        from .pet.controller import PetController
        from .pins import SpeakerPinController
        from .startup import StartupController
        from .subtitle import SubtitleController
        from .theme import apply_stylesheet
        from .tray import TrayController
        from .updates import UpdateController

        boot.mark("导入界面模块")
        self.boot = boot
        self.verbose = verbose                         # 命令行 -v 压过设置里的日志级别
        gpulib.cleanup_install()                       # 覆盖升级留下的旧文件
        settings = settings or Settings.load()
        # 开关反映实际状态：启动时还没在采集；上次开着的记下来，界面出来后接上
        settings.speaker_resume = settings.speaker_resume or settings.speaker_enabled
        settings.speaker_enabled = False
        if not verbose:
            set_level(settings.log_level)
        set_language(settings.ui_lang)                 # 建界面前先定语言
        refresh_languages(settings.custom_langs)       # 内置 + 自定义语言表
        boot.mark("读设置")
        breathe()
        self.ctx = AppContext(settings)
        secrets.set_failure_handler(
            lambda why: self.ctx.bridge.post("secret_error", {"why": why}))
        self.engine: Engine = Engine(lambda: self.ctx.settings, on_event=self.ctx.bridge.post)
        self.ctx.engine = self.engine
        self.telemetry = Telemetry(lambda: self.ctx.settings, lambda: self.engine.stats)
        self.ctx.telemetry = self.telemetry
        self.ctx.bridge.set_state_provider(self.engine.state)
        ensure_controllers(self.ctx)
        boot.mark("引擎与控制器")
        breathe()

        # 字体放到这里才设：前面这些都不碰字体，后台线程正好趁这段时间填字体库
        self.font_family = apply_fonts(app)
        log.info("界面字体：%s", self.font_family)
        apply_stylesheet(app, self.ctx.tokens)
        self.ctx.theme_changed.connect(lambda t: apply_stylesheet(app, t))
        boot.mark("字体与样式")
        breathe()
        # 要在建主窗口之前接上：换语言时先换字体，页面再重建
        self.ctx.rebuild_requested.connect(self._refont)
        self.ctx.rebuild_requested.connect(self._drop_quick_input)

        self.hold = HoldToTalk(self.engine, self.ctx.bridge.post)
        self.ctx.saved.connect(self._after_save)
        self.ctx.bridge.engine_event.connect(self._on_engine_event)
        self.ctx.bridge.state.connect(self._on_state)
        self.ctx.board = BoardController(self.ctx, parent=self.ctx)
        self.window = MainWindow(self.ctx)
        boot.mark("主窗口")
        breathe()
        self.overlay = OverlayDriver(self.ctx, on_open_settings=self.show_settings)
        self.dictation = DictationController(self.ctx, parent=self.ctx)
        self.speaker_pin = SpeakerPinController(self.ctx, parent=self.ctx)
        self.subtitle = SubtitleController(self.ctx, parent=self.ctx)
        self.subtitle.settings_requested.connect(self.show_speaker_settings)
        self.subtitle.main_window = self.window
        self.ctx.subtitle = self.subtitle
        self.ocr = OcrController(self.ctx, parent=self.ctx)
        self.ctx.pet = PetController(self.ctx, parent=self.ctx)
        self.ctx.soundpad = lambda: self._soundpad
        self.ctx.pet.open_window.connect(self.show_window)
        self.tray = TrayController(self.ctx, self.window, self.show_window, self.request_quit,
                                   parent=self.ctx)
        self.updates = UpdateController(self.ctx, self.window, self.quit, parent=self.ctx)
        app.commitDataRequest.connect(
            lambda _manager: setattr(self.updates, "session_ending", True))
        self.startup = StartupController(self.ctx, self.window, self.updates, parent=self.ctx)
        app.aboutToQuit.connect(self._on_about_to_quit)
        self.ctx.restart_requested.connect(self.restart)
        self._quitting = False
        self.restarting = False
        boot.mark("悬浮条与托盘等")

    def _refont(self) -> None:
        self.font_family = apply_fonts(self.app)
        from .theme import apply_stylesheet

        apply_stylesheet(self.app, self.ctx.tokens)

    def show_window(self) -> None:
        """把主窗口叫到前面（托盘、悬浮条菜单、第二个实例都走这里）。"""
        window = self.window
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    def show_speaker_settings(self) -> None:
        """字幕工具条上的齿轮：主窗口叫到前面并切到「扬声器通道」页。"""
        self.show_window()
        self.window.show_page_key("speaker/subtitle")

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

    def soundpad(self):
        """音效包：第一次用到才建；界面的试听按钮和热键共用这一个。"""
        if self._soundpad is None:
            from ..soundpad import SoundPad

            self._soundpad = SoundPad(lambda: self.ctx.settings)
            self._soundpad.on_error = lambda why: self.ctx.flash(
                tr("音效没放出来：{err}", err=why[:80]))
        return self._soundpad

    def quick_input(self) -> None:
        """打字热键：屏幕下方弹出一条输入框，发完焦点还给游戏。"""
        if self._quick is None:
            from .quick_input import QuickInput

            self._quick = QuickInput(self.ctx)
        self._quick.toggle()

    def _drop_quick_input(self) -> None:
        """换了界面语言：输入条下次呼出时按新语言重建。"""
        quick, self._quick = self._quick, None
        if quick is not None:
            quick.hide()
            quick.deleteLater()

    def show_settings(self) -> None:
        """悬浮条右键「打开设置」：主窗口叫到前面并切到「发送与悬浮条」页（开关在那儿）。"""
        self.show_window()
        self.window.show_page_key("output/overlay")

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
        elif name == "clear_chatbox":
            self.engine.clear_chatbox()
        elif name == "repeat_bubble":
            self.engine.repeat_last()
        elif name.startswith("say_phrase"):
            from .phrase_menu import say_number

            say_number(self.ctx, int(name[-1]))
        elif name == "subtitle_recall":
            shown = self.subtitle.recall()
            if self.ctx.vr is not None:
                shown = self.ctx.vr.speaker.recall() or shown
            if not shown:
                self.ctx.flash(tr("没有可以再看的字幕"))
        elif name == "edit_bubble":
            self.edit_bubble()
        elif name == "quick_input":
            self.quick_input()
        elif name == "sound_play":
            self.soundpad().play(str(data.get("id") or ""))
        elif name == "sound_toggle":
            self.soundpad().toggle(str(data.get("id") or ""))
        elif name == "sound_seek":
            self.soundpad().seek(str(data.get("id") or ""), float(data.get("fraction") or 0.0))
        elif name == "sound_stop":
            self.soundpad().stop_all()
        elif name == "api_say":
            self._say_text(str(data.get("text") or ""))
        elif name == "plugin_note":             # 字幕那边自己收；这里是字幕关着时也看得到
            self.ctx.flash(f"[{data.get('who')}] {data.get('text')}")
        elif name == "plugin_control":
            self._plugin_control(data)
        elif name == "follow_lang":
            self._follow_lang(str(data.get("lang") or ""))
        elif name == "history_recovered":
            self._history_recovered(data["recovery"])
        elif name == "tts_stop":
            self.engine.tts.stop_speaking()
        elif name == "tts_toggle":
            self._toggle_tts()
        elif name == "dictation_toggle":
            self._toggle_dictation()
        elif name == "tts_no_voice":
            self.ctx.flash(tr("系统里没装这个目标语言的语音（Windows 设置 → 时间和语言 → 语音）"))
        elif name == "tts_fallback":
            why = str(data.get("message", ""))
            self.ctx.flash(tr("本机小模型读不了，这句改用系统语音：{err}", err=why)
                           if data.get("engine") == "local"
                           else tr("在线语音失败，这句改用系统语音：{err}", err=why))
        elif name == "tts_error":
            self.ctx.flash(tr("朗读失败：{err}", err=str(data.get("message", ""))))
        elif name == "hold_key":
            self.hold.set(bool(data.get("down")))
        elif name == "dictation_stopped":
            text = tr("{s} 秒没有新的字，已停止录音", s=data.get("seconds", 0))
            self.ctx.flash(text)
            self.ctx.bridge.post("overlay_note", {"text": text})
        elif name == "paste":
            self.ctx.flash(tr("已粘贴 {n} 字到前台窗口", n=data.get("chars", 0)))
        elif name in ("error", "info"):
            self.ctx.flash(str(data.get("message", "")))

    def _toggle_dictation(self) -> None:
        """热键多半是在别的窗口里按的：开还是关，悬浮条上说一声。"""
        on = not self.ctx.settings.dictation_paste
        self.dictation.set_paste(on)
        text = tr("边说边粘贴：已打开") if on else tr("边说边粘贴：已关闭")
        self.ctx.flash(text)
        self.ctx.bridge.post("overlay_note", {"text": text})

    def _say_text(self, text: str) -> None:
        try:
            self.engine.say_text(text)
        except Exception as exc:                # noqa: BLE001
            log.warning("接口发来的话没发出去：%s", exc)
            self.ctx.flash(tr("发送失败：{err}", err=str(exc)[:60]))

    def _plugin_control(self, data: dict) -> None:
        """插件要求开关通道或切场景。"""
        what, on = data.get("what"), bool(data.get("on"))
        if what == "mic" and self.ctx.mute_sync is not None:
            self.ctx.mute_sync.request(on)
        elif what == "speaker" and self.ctx.speaker is not None:
            self.ctx.speaker.set_enabled(on)
        elif what == "tts" and on != self.ctx.settings.tts_enabled:
            self._toggle_tts()
        elif what == "scene" and self.ctx.scenes is not None:
            self.ctx.scenes.switch(str(data.get("id") or ""))

    def _history_recovered(self, done: Recovery) -> None:
        """会话历史的文件坏过、刚恢复好：说清楚现在有多少，坏的留在哪。"""
        host = self.ctx.host
        if host is None:
            return
        if done.backed_up:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(done.backed_up))
            text = tr("已经用 {when} 的备份恢复，之后的也尽量补回来了，现在一共 {n} 句。",
                      when=when, n=done.lines)
        else:
            text = tr("之前没有备份，从坏文件里读回了 {n} 句。", n=done.lines)
        text += "\n\n" + tr("坏掉的文件没有删，留在：{path}", path=done.kept)
        host.when_free(lambda: host.choice(
            "会话历史的文件损坏过，已经恢复", text, [("知道了", True, "primary")]))

    def _follow_lang(self, lang: str) -> None:
        """对方换了一种语言说话：把我的气泡也换成那种，悬浮条上说一声。"""
        s = self.ctx.settings
        if not s.follow_lang or lang not in LANG_LABELS or lang == s.target_lang:
            return
        keys = ["target_lang"]
        if s.second_lang_enabled and s.second_target_lang == lang:
            s.second_target_lang = s.target_lang        # 两种都在发：对调一下，别变成两份一样的
            keys.append("second_target_lang")
        s.target_lang = lang
        self.ctx.schedule_save()
        for key in keys:
            self.ctx.settings_changed.emit(key)
        text = tr("对方在说{lang}，气泡改翻成{lang}", lang=tr(LANG_LABELS[lang]))
        self.ctx.flash(text)
        self.ctx.bridge.post("overlay_note", {"text": text})

    def _toggle_tts(self) -> None:
        """开关同声传译（热键）。放在这一层：同声传译页没打开过也要能用。"""
        s = self.ctx.settings
        s.tts_enabled = not s.tts_enabled
        self.engine.tts.sync()
        if self.ctx.hotkeys is not None:
            self.ctx.hotkeys.sync_optional("tts_stop_hotkey")
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("tts_enabled")
        self.ctx.flash(tr("同声传译已开启") if s.tts_enabled else tr("同声传译已关闭"))

    def _on_state(self, state: dict) -> None:
        """一段话发完后在状态栏右侧写发送统计。"""
        incr = state.get("incr") or {}
        if state.get("phase") not in ("ready", "idle") or not incr.get("published"):
            return
        summary = tr("已发 {n} 句 · 平均 {ms} ms · 重试 {retries}", n=incr["published"],
                     ms=incr.get("avg_ms", 0), retries=incr.get("retries", 0))
        self.window.sent_label.setText(summary)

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

    def start(self, on_first_frame=None, fade: bool = False) -> None:
        """显示主窗口，接上热键。

        不影响第一帧的服务（托盘、静音联动、状态探测、录音清理、VR）等主窗口画出来再起：
        它们要么费时（静音联动要导入 asyncio、占端口），要么开线程跟绘制抢 GIL。
        `on_first_frame`：主窗口第一次画出来时调（收起启动画面，它自己淡出）。
        `fade`：主窗口先透明着显示，画出来后跟启动画面交叉淡入。
        """
        done = False

        def first_frame() -> None:
            nonlocal done
            if done:
                return
            done = True
            self.boot.mark("首帧")
            self.boot.detail("建系统窗口", self.window.native_ms)
            self.boot.detail("后台字体库", fontwarm.fill_ms)
            self.boot.report()
            if on_first_frame is not None:
                on_first_frame()
            if fade:
                self._fade_in(self._start_services)
            else:
                self._start_services()

        FirstFrame(self.window, first_frame)
        QTimer.singleShot(FIRST_FRAME_TIMEOUT_MS, first_frame)    # 一直画不出来也不能耽误
        if fade:
            self.window.setWindowOpacity(0.0)
        self.window.show()
        self.boot.mark("显示窗口")
        self.ctx.bridge.start()
        if self.ctx.hotkeys is not None:
            self.ctx.hotkeys.register_all()
        if self.telemetry.active:
            self.telemetry.install_hooks()
            self.telemetry.start()
            failed = startup_marker.previous_failure()
            if failed is not None:              # 上一次没启动成功：现在就报，不等定时发送
                self.telemetry.push("startup_failed", ver=failed["version"])
        self.startup.start()
        self.boot.mark("热键等")
        log.info("界面已就绪")
        startup_marker.mark_ok(__version__)     # 没写过「正在启动」的（冒烟测试）它自己会跳过
        # 已启用的插件启动后就载入（以前要等第一次录音才载入，期间说“点歌”没人听）
        QTimer.singleShot(1500, self._load_plugins)

    def _load_plugins(self) -> None:
        try:
            self.engine.plugins.load_enabled()
        except Exception:
            log.warning("启动时载入插件失败", exc_info=True)

    def _fade_in(self, on_done) -> None:
        animation = QPropertyAnimation(self.window, b"windowOpacity", self.window)
        animation.setDuration(FADE_MS)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        def done() -> None:
            self.window.setWindowOpacity(1.0)
            on_done()

        animation.finished.connect(done)
        animation.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _warm_up(self) -> None:
        """切页要用到的慢东西提前备好：历史库（收紧权限要跑系统命令）、日语词典、各页排版。"""
        settings = self.ctx.settings
        journal = getattr(self.ctx.engine, "journal", None)

        def work() -> None:
            from .. import ja_dict

            try:
                if journal is not None:
                    _ = journal.store
                if (settings.ja_bubble_enabled or settings.ja_speaker_enabled
                        or settings.ja_source_enabled
                        or settings.ja_bubble_source_enabled):
                    ja_dict.tokenizer()
            except Exception as exc:  # noqa: BLE001 - 预热失败不影响使用
                log.info("预热失败：%s", exc)

        threading.Thread(target=work, name="warm-up", daemon=True).start()
        self.window.warm_pages()

    def _start_services(self) -> None:
        if self._quitting:
            return
        self.tray.start()
        self.engine.journal.maintain()              # 按保留天数与容量清理过期录音
        self.engine.tts.sync()                      # 朗读开着就把虚拟声卡那路接上
        self.engine.relay.start()                   # 选了要送进 CABLE 的软件就接上
        if self.ctx.settings.speaker_resume and self.ctx.speaker is not None:
            self.ctx.speaker.set_enabled(True, quiet=True)
        if self.ctx.health is not None:
            self.ctx.health.start()
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.start()
        if self.ctx.avatar_link is not None:
            self.ctx.avatar_link.start()
        if self.ctx.local_api is not None:
            self.ctx.local_api.sync()                # 默认关：关着时什么都不开
        if self.ctx.pet is not None:
            self.ctx.pet.sync()
        self.dictation.start()
        from .controllers import ensure_vr

        vr = ensure_vr(self.ctx)
        vr.attach(self.window)
        vr.start()
        QTimer.singleShot(WARM_DELAY_MS, self.window, self._warm_up)

    def restart(self) -> None:
        """存盘退出，等一切释放干净后再开一个新进程（见 `main`）。"""
        self.restarting = True
        self.quit()

    def request_quit(self) -> None:
        """用户点「退出」：后台更新还在下的话先问一句（见 `UpdateController.guard_quit`）。"""
        self.updates.guard_quit(self.quit)

    def quit(self) -> None:
        """真正退出：存盘、关引擎、退事件循环。"""
        if self._quitting:
            return
        self._quitting = True
        watchdog = threading.Timer(QUIT_WATCHDOG_S, self._force_exit)
        watchdog.daemon = True
        watchdog.start()
        self.ctx.closing = True
        if self.ctx.board is not None:
            self.ctx.board.stop()                    # 别把看板留在头顶
        self.ctx.bridge.stop()
        self.tray.stop()
        self.startup.close()
        self.updates.close()
        if self.ctx.hotkeys is not None:
            self.ctx.hotkeys.stop_all()
        if self._soundpad is not None:
            self._soundpad.stop_all()
        if self.ctx.mute_sync is not None:
            self.ctx.mute_sync.stop()
        if self.ctx.avatar_link is not None:
            self.ctx.avatar_link.stop()
        if self.ctx.local_api is not None:
            self.ctx.local_api.close()
        if self.ctx.vr is not None:
            self.ctx.vr.close()
        self.overlay.close()
        self.dictation.close()
        self.speaker_pin.close()
        self.subtitle.close()
        self.ocr.close()
        if self._quick is not None:
            self._quick.close()
        if self.ctx.pet is not None:
            self.ctx.pet.close()                     # 记下它站在哪儿，下面一起存盘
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
        # 收尾可能就是卡在写盘上：日志另开一个线程写，写不进去也照样结束
        note = threading.Thread(target=_log_stuck, name="exit-note", daemon=True)
        note.start()
        note.join(0.5)
        if self.restarting:
            relaunch()
        end_now()

    def _on_about_to_quit(self) -> None:
        try:
            self.engine.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.telemetry.stop()               # 引擎关完再收尾，最后一段用量也算上
        except Exception:                       # noqa: BLE001
            pass


def _log_stuck() -> None:
    main = threading.main_thread()
    frame = sys._current_frames().get(main.ident or 0)
    stack = traceback.extract_stack(frame)[-4:] if frame is not None else []
    log.warning(
        "退出收尾超过 %.0f 秒，直接结束。主线程停在：%s；还没停下的线程：%s", QUIT_WATCHDOG_S,
        " → ".join(f"{os.path.basename(s.filename)}:{s.lineno} {s.name}" for s in stack) or "?",
        "、".join(t.name for t in threading.enumerate() if not t.daemon and t is not main) or "无")


def end_now() -> None:
    """马上结束本进程。

    `os._exit` 会先挨个卸载 DLL，PySide 在那一步要用到已经停掉的 Python 线程，会崩，
    Windows 还要为此写一份几十 MB 的崩溃转储。直接让系统把进程收走就没有这一步。
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateProcess(kernel32.GetCurrentProcess(), 0)
        except Exception:                       # noqa: BLE001 - 不行就走下面那条
            pass
    os._exit(0)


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
    if is_appimage() and os.environ.get("APPIMAGE"):
        head = [os.environ["APPIMAGE"]]         # 里面那个程序在挂载点上，我们一退就没了
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")     # 单文件版要重新解包
    try:
        subprocess.Popen([*head, *args], env=env, close_fds=True)
    except OSError as exc:
        log.error("重启失败：%s", exc)


def main(argv: list[str] | None = None) -> int:
    boot = BootTimer()
    args = sys.argv[1:] if argv is None else argv     # 已由 cli 校验过
    verbose = "-v" in args or "--verbose" in args
    setup_logging("DEBUG" if verbose else "INFO")
    _set_app_id()
    if sys.platform == "linux":
        from ..linux.desktop import prefer_x11, use_bundled_input_method

        prefer_x11(os.environ)
        use_bundled_input_method(os.environ)
    apply_ui_scale(read_ui_scale())
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    instance = None
    # 冒烟测试也要导入：打包时裁掉了它依赖的模块，只有真的导入才发现得了
    from ..single_instance import InstanceServer, notify_running

    if "--smoke-ui" not in args:                # 冒烟测试不管有没有别的实例在跑
        if notify_running():                    # 已有一个在跑（多半收在托盘）：叫它出来，自己不开
            log.info("已有 LCSAY 在运行，已通知它显示窗口，本进程退出")
            winsplash.close()
            return 0
        instance = InstanceServer(app)
        instance.listen()
        startup_marker.begin(__version__)       # 写「正在启动」；窗口出来后才改成「已启动」
    warm_in_background()                      # 越早越好：它跟后面的导入、建引擎同时跑
    app.setApplicationName("LCSAY")
    app.setQuitOnLastWindowClosed(False)        # 收进托盘时没有可见窗口，也不能退
    app.setWindowIcon(app_icon())
    boot.mark("QApplication")
    boot.splash_ms = winsplash.wait_shown()     # 入口处已经开始挂了，这时多半早就出来了
    splash = None
    if boot.splash_ms is None:                  # 原生的没挂上（不是 Windows，或者失败了）
        splash = show_splash(app)
        boot.mark("启动画面")

    def drop_splash() -> None:
        frames = winsplash.stats()
        winsplash.close()
        if splash is not None:
            splash.close()
        if frames is not None:
            count, worst, started, stalls = frames
            stalled = "，".join(f"{at - ms:.0f}~{at:.0f}" for at, ms in stalls) or "无"
            log.info("启动画面（%.0f ms 时开始挂）：动画 %d 帧，拼图标时相邻两帧最长隔 %.0f ms，"
                     "卡住的时段（ms）：%s", started, count, worst, stalled)

    try:
        shell = LcsayQtApp(app, verbose=verbose, boot=boot)
        shell.start(on_first_frame=drop_splash, fade=boot.splash_ms is not None)
        if instance is not None:
            instance.set_handler(shell.show_window)
    except Exception:
        drop_splash()
        log.exception("界面启动失败")
        QMessageBox.critical(None, tr("LCSAY 启动失败"), traceback.format_exc())
        return 1
    if "--smoke-ui" in args:                    # 打包冒烟：界面起得来就退
        from .pictures import missing_formats

        if missing := missing_formats():        # 只记下来：更新前的试跑也走这里，不该因此拦住更新
            log.warning("读不了这些图片格式：%s", "、".join(missing))
        QTimer.singleShot(SMOKE_UI_MS, shell.quit)
    code = app.exec()
    if instance is not None:
        instance.close()                        # 重启的新进程要用同一个名字
    if shell.restarting:
        relaunch(args)
    try:
        logging.shutdown()
    except Exception:                           # noqa: BLE001
        pass
    return int(code)


if __name__ == "__main__":
    raise SystemExit(main())
