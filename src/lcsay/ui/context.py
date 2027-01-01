"""界面层共用的运行时状态：设置、引擎、桥、防抖保存、主题。

每页是独立的 QWidget，只拿一个 `AppContext`，需要什么从这里取，页面之间不互相引用。
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QTimer, Signal

from ..settings import Settings
from ..ui_common import SAVE_DEBOUNCE_MS
from .bridge import EngineBridge
from .theme import Tokens, set_accent, set_current_tokens, tokens_for

if TYPE_CHECKING:
    from ..engine import Engine
    from ..squeeze import SqueezeTask
    from ..telemetry import Telemetry
    from .avatar_link import AvatarLinkController
    from .board_ctl import BoardController
    from .controllers import ModelController, SpeakerController, VoiceModelController
    from .dialogs.host import OverlayHost
    from .hotkeys import HotkeyController
    from .local_api_ctl import LocalApiController
    from .mic_watch import MicWatch
    from .mute_sync import MuteSyncController
    from .pet.controller import PetController
    from .scenes import SceneController
    from .session import SessionStore
    from .small_models import SmallModels
    from .stall_watch import UiStallWatch
    from .status import StatusController
    from .subtitle import SubtitleController
    from .vr.controller import VrController

log = logging.getLogger("ui.context")


def system_theme_name(fallback: str = "dark") -> str:
    """Windows 当前是深色还是浅色；问不出来就用 fallback。"""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
        hints = QGuiApplication.styleHints()
        if hints is not None:
            scheme = hints.colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return "dark"
            if scheme == Qt.ColorScheme.Light:
                return "light"
    except Exception:  # noqa: BLE001
        pass
    return fallback if fallback in ("dark", "light") else "dark"


class AppContext(QObject):
    """`theme_changed(Tokens)`：换了主题；`status(text)`：往状态栏写一行；
    `saved()`：设置刚落盘（页面据此刷新依赖设置的显示）。"""

    theme_changed = Signal(object)
    #: 页面要整体重建（换界面语言、加了自定义语言）
    rebuild_requested = Signal()
    #: 「首次设置向导」/「检查更新」按钮（流程在 app 层接）
    wizard_requested = Signal()
    #: 跳到某一页（首页状态点）：参数是 PageSpec.key，可带「/子视图」
    navigate = Signal(str)
    #: 跳到某一项设置并圈出来：(页面键, 卡片标题或开关上的字)；页面键 `finder` = 打开搜索框
    show_setting = Signal(str, str)
    #: 把这句话放进首页的打字框，改了再发
    edit_requested = Signal(str)
    update_check_requested = Signal()
    #: 后台更新的一句状态（已翻译好；空串 = 没有在进行的更新），关于页显示
    update_status = Signal(str)
    #: 改了要重启才生效的设置（界面缩放）
    restart_requested = Signal()
    status = Signal(str)
    #: 带一个按钮的提示：(文字, 按钮文字, 点了做什么)
    offered = Signal(str, str, object)
    #: 页面之外改了某个设置（悬浮条右键关掉、托盘、热键…）：表单据此把控件刷回来
    settings_changed = Signal(str)
    #: 打字框的「不翻译」开了 / 关了
    type_raw_changed = Signal(bool)
    saved = Signal()
    #: 切了场景，一批设置一起换了：自己填内容的控件（声音下拉、规则）整个重填
    scene_applied = Signal()

    def __init__(self, settings: Settings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.applied_scale = settings.ui_scale    # 本次启动用的缩放
        set_accent(settings.accent)
        if settings.theme_follow_system:
            settings.theme = system_theme_name(settings.theme)
        self.tokens: Tokens = tokens_for(settings.theme)
        set_current_tokens(self.tokens)
        self._watch_system_theme()
        self.bridge = EngineBridge(parent=self)
        self.engine: Engine | None = None       # 由 ui.app 建好后挂上
        self.host: OverlayHost | None = None    # 主窗口里的浮层，由 MainWindow 挂上
        self.models: ModelController | None = None
        self.speaker: SpeakerController | None = None
        self.voice_models: VoiceModelController | None = None
        self.small_models: SmallModels | None = None
        self.hotkeys: HotkeyController | None = None
        self.local_api: LocalApiController | None = None
        self.pet: PetController | None = None
        self.board: BoardController | None = None
        self.subtitle: SubtitleController | None = None
        #: 音效包（第一次用到才建，由 ui.app 挂上取用函数）；页面据此查播放进度
        self.soundpad: Callable[[], Any] | None = None
        self.type_raw = False                     # 打字框「不翻译」；不存盘，重开软件就是翻译
        self.typed: list[str] = []                # 打字说话最近打过的几句（不落盘）
        self.session: SessionStore | None = None
        self.health: StatusController | None = None
        self.mic_watch: MicWatch | None = None
        self.stall_watch: UiStallWatch | None = None
        self.scenes: SceneController | None = None
        self.mute_sync: MuteSyncController | None = None
        self.avatar_link: AvatarLinkController | None = None
        self.vr: VrController | None = None
        self.telemetry: Telemetry | None = None
        self.closing = False
        self.squeezing: SqueezeTask | None = None   # 正在压缩旧录音；换语言重建页面时接着用
        #: 正在预览扬声器窗口的样式（扬声器页的按钮开，离开页面就关）
        self.speaker_preview = False
        #: 这一次预览从什么时候开始：示例句子的时间戳照它算，不会一秒一变
        self.preview_since = 0.0
        #: 屏幕翻译页那一行「上次识别结果」（框选流程写，页面读）
        self.last_ocr_result = ""
        #: 最近一次 `update_status` 的内容：页面重建时据此补上
        self.update_status_text = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._save_in_background)
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="settings-save")
        #: 落盘前各页把自己控件里的值写回 settings（FormBuilder 已经实时写，这里给特殊控件用）
        self._collectors: list[Callable[[Settings], None]] = []

    def set_speaker_preview(self, on: bool) -> None:
        if on != self.speaker_preview:
            self.speaker_preview = on
            self.preview_since = time.time() if on else 0.0
            self.settings_changed.emit("speaker_preview")

    # ---------- 保存 ----------
    def add_collector(self, collector: Callable[[Settings], None]) -> None:
        self._collectors.append(collector)

    def reset_collectors(self) -> None:
        self._collectors.clear()

    def schedule_save(self) -> None:
        if not self.closing:
            self._save_timer.start()

    def save_now(self) -> None:
        """马上写进硬盘才返回：退出、重启、测速之前这类不能丢的时候用。"""
        self._collect()
        try:
            self.settings.normalize()
            self.settings.save()
        except Exception as exc:                # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
            return
        self.saved.emit()

    def _save_in_background(self) -> None:
        """防抖到点：内容当场定格，写盘交给后台线程，硬盘忙也不卡界面。"""
        self._collect()
        try:
            self.settings.normalize()
            write = self.settings.snapshot()
        except Exception as exc:                # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
            return

        def work() -> None:
            try:
                write()
            except Exception as exc:            # noqa: BLE001
                log.warning("保存配置失败：%s", exc)

        self._writer.submit(work)
        self.saved.emit()                       # 订阅方读的是内存里的设置，不用等写完

    def _collect(self) -> None:
        self._save_timer.stop()
        for collector in list(self._collectors):
            try:
                collector(self.settings)
            except Exception as exc:            # noqa: BLE001 - 一页出错不该拖垮保存
                log.info("收集设置失败：%s", exc)

    # ---------- 主题 ----------
    def _watch_system_theme(self) -> None:
        try:
            from PySide6.QtGui import QGuiApplication
            hints = QGuiApplication.styleHints()
            if hints is not None:
                hints.colorSchemeChanged.connect(lambda *_: self._on_system_theme())
        except Exception:  # noqa: BLE001 - 没有 GUI（测试）时不挂
            pass

    def _on_system_theme(self) -> None:
        if self.settings.theme_follow_system:
            self.set_theme("system")

    def set_theme(self, name: str) -> None:
        name = (name or "dark").strip().lower()
        follow = name == "system"
        self.settings.theme_follow_system = follow
        if follow:
            name = system_theme_name(self.tokens.name)
        if name not in ("dark", "light"):
            name = "dark"
        if name == self.tokens.name:
            return
        self.settings.theme = name
        self._retheme(name)

    def set_accent(self, color: str) -> None:
        if color == self.settings.accent:
            return
        self.settings.accent = color
        set_accent(color)
        self._retheme(self.tokens.name)

    def _retheme(self, name: str) -> None:
        self.tokens = tokens_for(name)
        set_current_tokens(self.tokens)
        self.theme_changed.emit(self.tokens)
        self.schedule_save()

    def cycle_theme(self) -> None:
        self.set_theme("light" if self.tokens.name == "dark" else "dark")

    # ---------- 其它 ----------
    def open_path(self, path) -> None:
        """用系统默认程序打开文件或文件夹。"""
        if sys.platform == "linux":
            from ..linux.desktop import open_target

            if not open_target(str(path)):
                self.flash("打开失败：xdg-open")
            return
        try:
            os.startfile(str(path))
        except Exception as exc:                # noqa: BLE001
            log.info("打开 %s 失败：%s", path, exc)
            self.flash(f"打开失败：{exc}")

    # ---------- 状态栏 ----------
    def set_type_raw(self, on: bool) -> None:
        if on != self.type_raw:
            self.type_raw = on
            self.type_raw_changed.emit(on)

    def flash(self, text: str) -> None:
        self.status.emit(str(text or ""))

    def offer(self, text: str, action: str, run: Callable[[], None]) -> None:
        """提示一句话并给一个按钮；`text`、`action` 传已经翻译好的。"""
        self.offered.emit(text, action, run)
