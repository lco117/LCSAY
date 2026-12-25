"""VR 功能的总控：跟着 SteamVR 开关连接，驱动悬浮条、手势和仪表盘设置界面。

功能默认关。开着时每两秒看一眼 SteamVR 在不在：在才连接，从不主动把它拉起来；
SteamVR 退出时断开，本程序照常运行。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget

from ...i18n import tr
from ...paths import asset_path, data_dir
from ...probes import BAD, OK, WARN, Probe
from ...vr import frame as geometry
from ...vr import gesture, host, shortcuts
from ...vr.openvr_api import OpenVrBackend
from ..context import AppContext
from .bar import VrBar
from .mirror import BLOCKED, TOO_LONG, TextRequest, WindowMirror, apply_text
from .ocr import VrOcr
from .pet import VrPet
from .speaker import VrSpeakerPanel
from .window import WIDTH_PER_SPAN, VrWindow

log = logging.getLogger("ui.vr")

#: 快捷键功能 → 发给主界面的事件（窗口和框选在这里自己处理）
ACTION_EVENTS = {"talk": "toggle", "speaker": "toggle_speaker", "tts": "tts_toggle",
                 "tts_stop": "tts_stop", "clear": "clear_chatbox", "scene": "scene_next",
                 "repeat": "repeat_bubble", "recall": "subtitle_recall",
                 "phrase1": "say_phrase1", "phrase2": "say_phrase2", "phrase3": "say_phrase3"}

DETECT_MS = 2000
FRAME_MS = 20
#: 仪表盘画面的刷新间隔（秒）：平时 / 刚操作过之后。整窗渲一次要几十毫秒，别刷太勤
DASHBOARD_S = 1 / 8
DASHBOARD_BUSY_S = 1 / 20
DASHBOARD_WIDTH_M = 2.5
#: 有人叫我时震两下，中间隔这么久
BUZZ_GAP_MS = 240
#: 连接失败后隔这么久再试
RETRY_S = 10.0
#: 连续出错这么多帧就断开重连
MAX_ERRORS = 25


def _uploader(adapter_index: int) -> Any:
    from .d3d import TextureUploader

    return TextureUploader(adapter_index)


class VrController(QObject):
    """`changed()`：连接状态变了（`probe` 是侧边栏状态点与设置页要显示的内容）。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None,
                 backend_factory: Callable[[], Any] = OpenVrBackend,
                 uploader_factory: Callable[[int], Any] = _uploader,
                 server_state: Callable[[], str] = host.server_state,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.clock = clock
        self._backend_factory = backend_factory
        self._uploader_factory = uploader_factory
        self._server_state = server_state
        self.probe = Probe(WARN, tr("VR 功能未开启"))
        self.window: QWidget | None = None
        self.mirror: WindowMirror | None = None
        self.backend: Any = None
        self.uploader: Any = None
        self.bar = VrBar(ctx, clock=clock, parent=self)
        self.gesture = gesture.ZoneEngine()
        self.flip = gesture.WristFlip()
        self.pull = gesture.TwoHandPull()
        self._pull_sized = False                # 这一次拉开已经把窗口展开了
        self.ocr = VrOcr(ctx, self._submit, clock=clock)
        self.speaker = VrSpeakerPanel(ctx, self._submit, clock=clock, parent=self)
        self.pet = VrPet(ctx, self._submit, clock=clock, parent=self)
        self.panel = VrWindow(self._submit, self._handle_pointer, clock=clock)
        self._pulled: dict[str, bool] = {}      # 上一帧扳机状态
        self.started = False
        self._closed = False
        self._bar_handle = 0
        self._dash_handle = 0
        self._bar_shown = False
        self._dash_shown = False
        self._dash_image: QImage | None = None
        self._dash_at = 0.0
        self._dash_stale = False                # 有操作还没画出来
        self._keyboard: TextRequest | None = None
        self._retry_at = 0.0
        self._wait_exit = False                 # SteamVR 正在退出：等它走干净再说
        self._errors = 0
        self._detect = QTimer(self)
        self._detect.setInterval(DETECT_MS)
        self._detect.timeout.connect(self.detect)
        self._frames = QTimer(self)
        self._frames.setInterval(FRAME_MS)
        self._frames.timeout.connect(self.frame)
        ctx.saved.connect(self.apply)
        ctx.bridge.engine_event.connect(self._on_event)

    @property
    def connected(self) -> bool:
        return self.backend is not None

    def attach(self, window: QWidget) -> None:
        """主窗口建好后挂上：仪表盘里显示的就是它。"""
        self.window = window
        self.mirror = WindowMirror(window)

    def start(self) -> None:
        self.started = True
        self.apply()

    def apply(self) -> None:
        """设置变了（含开关本身）。`start()` 之前什么都不做。"""
        if not self.started or self.ctx.closing:
            return
        s = self.ctx.settings
        if not s.vr_enabled:
            self._detect.stop()
            self.disconnect_vr()
            self._wait_exit = False
            self._retry_at = 0.0
            self._set(Probe(WARN, tr("VR 功能未开启")))
            return
        if not self._detect.isActive():
            self._detect.start()
            self.detect()
        if self.connected:
            self._trim_aim()
            self._guard(self._place_bar)
            self.bar.dirty = True
            self.speaker.apply()
            if not self._opens_window(shortcuts.resolve(s)):
                self._guard(self.panel.close)

    @staticmethod
    def _opens_window(active: list[shortcuts.Shortcut]) -> bool:
        return any(sc.enabled and sc.action == "window" for sc in active)

    def _trim_aim(self) -> None:
        s = self.ctx.settings
        self.backend.aim_trim = (s.vr_aim_up, s.vr_aim_out)

    def recenter_speaker(self) -> None:
        """VR 页「叫到面前」：固定在空间里的扬声器窗口重新摆到视线前方。"""
        self.speaker.recenter()

    def move_speaker_to_spot(self) -> None:
        """VR 页九宫格换了格。"""
        self.speaker.move_to_spot()

    def reset_speaker_pose(self) -> None:
        """VR 页「恢复默认位置」。"""
        self.speaker.reset_pose()

    def retry(self) -> None:
        self._retry_at = 0.0
        self.detect()

    def _set(self, probe: Probe) -> None:
        changed = probe != self.probe
        self.probe = probe
        if self.ctx.health is not None:
            self.ctx.health.set("vr", probe)
        if changed:
            log.info("SteamVR：%s", probe.reason)
            self.changed.emit()

    # ---------- 连接 ----------
    def detect(self) -> None:
        if not self.ctx.settings.vr_enabled or self.connected or self.ctx.closing:
            return
        state = self._server_state()
        if state == host.ABSENT:
            self._wait_exit = False
            self._retry_at = 0.0
            self._set(Probe(WARN, tr("SteamVR 没有运行")))
        elif state == host.ELEVATED:
            self._set(Probe(BAD, tr("SteamVR 以管理员身份运行，本程序连不上。请用普通权限重新启动 Steam 与 SteamVR")))  # noqa: E501
        elif not self._wait_exit and self.clock() >= self._retry_at:
            self.connect_vr()

    def connect_vr(self) -> None:
        backend = self._backend_factory()
        uploader = None
        try:
            backend.connect(asset_path("vr/actions.json"), data_dir() / "vr")
            uploader = self._uploader_factory(backend.adapter_index())
            self.backend, self.uploader = backend, uploader
            self._trim_aim()
            self._bar_handle = backend.create_bar()
            self._place_bar()
            self._dash_handle = backend.create_dashboard(asset_path("lcsay.png"),
                                                         DASHBOARD_WIDTH_M)
            self.ocr.attach(backend, uploader)
            self.speaker.attach(backend)
            self.pet.attach(backend)
            self.panel.attach(backend)
            if self.mirror is not None:
                self._push_dashboard(force=True)    # 先放一张，打开仪表盘时不是空白
        except Exception as exc:                # noqa: BLE001
            log.warning("连接 SteamVR 失败：%s", exc)
            self.backend = self.uploader = None
            self._release(backend, uploader)
            self._retry_at = self.clock() + RETRY_S
            self._set(Probe(BAD, tr("连接 SteamVR 失败：{why}", why=str(exc)[:120])))
            return
        self._errors = 0
        self._bar_shown = self._dash_shown = False
        self.bar.dirty = True
        self._stop_holds(self.gesture.reset())
        self._frames.start()
        self._set(Probe(OK, tr("已连接 SteamVR")))

    @staticmethod
    def _release(backend: Any, uploader: Any) -> None:
        for thing in (backend, uploader):
            if thing is None:
                continue
            try:
                thing.close()
            except Exception as exc:            # noqa: BLE001
                log.info("释放 VR 资源失败：%s", exc)

    def disconnect_vr(self) -> None:
        self._frames.stop()
        backend, uploader = self.backend, self.uploader
        self.backend = self.uploader = None
        self._keyboard = None
        self._dash_image = None
        self._stop_holds(self.gesture.reset())
        self.ocr.detach()
        self.speaker.detach()
        self.pet.detach()
        self.panel.detach()
        self._dash_shown = self._bar_shown = False
        if self.mirror is not None:
            self.mirror.leave()
        self._release(backend, uploader)

    # ---------- 每帧 ----------
    def _guard(self, work: Callable[[], None]) -> None:
        """SteamVR 的调用随时可能失败：连着失败太多次就断开，过会儿重连。"""
        if not self.connected:
            return
        try:
            work()
            self._errors = 0
        except Exception as exc:                # noqa: BLE001
            self._errors += 1
            if self._errors == 1:
                log.warning("VR 调用失败：%r", exc)
            if self._errors >= MAX_ERRORS:
                self.disconnect_vr()
                self._retry_at = self.clock() + RETRY_S
                self._set(Probe(BAD, tr("与 SteamVR 的连接出错：{why}",
                                        why=(str(exc) or type(exc).__name__)[:120])))

    def frame(self) -> None:
        self._guard(self._frame)

    def _frame(self) -> None:
        backend = self.backend
        if backend.quit_requested():
            self.disconnect_vr()
            self._wait_exit = True
            self._set(Probe(WARN, tr("SteamVR 已退出")))
            return
        if self.panel.is_open and backend.dashboard_open():
            self.panel.close()                  # 菜单里有同一个窗口，别两处一起用
        self._dashboard()
        self._gesture()
        self._bar()
        self.speaker.step()
        self.pet.step()
        self._window_events()

    def _gesture(self) -> None:
        backend = self.backend
        active = shortcuts.resolve(self.ctx.settings)
        wanted = any(sc.enabled for sc in active) or self.panel.is_open
        if not wanted or backend.dashboard_open():
            self._stop_holds(self.gesture.reset())  # 仪表盘开着时扳机是用来点界面的
            self.pull.reset()
            self.flip.reset()
            self.pet.hovered = False
            return
        hmd, hands = backend.poses()
        buttons = backend.buttons()
        triggers = {hand: "trigger" in buttons.get(hand, ()) for hand in gesture.HANDS}
        pulled = [hand for hand, on in triggers.items() if on and not self._pulled.get(hand)]
        self._pulled = dict(triggers)
        pull = next((sc for sc in active if sc.enabled and sc.gesture == "pull"), None)
        if pull is not None and self._two_hands(hmd, hands, buttons, pull, triggers):
            return
        found = {sc.id: sc for sc in active}
        if any(sc.enabled and sc.gesture == "flip" for sc in active):
            for event in self.flip.update(active, hmd, backend.hand_matrices(), self.clock()):
                if self._act(event, found.get(event.shortcut)):
                    return
        for event in self.gesture.update(active, hmd, hands, buttons, self.clock()):
            if self._act(event, found.get(event.shortcut)):
                return                          # 这一次别再喂给框选和窗口
        # 正被手势占着的那只手：扳机先不算数，免得当成点击或框选的起点
        for hand in gesture.HANDS:
            if self.gesture.holding(hand):
                triggers = {**triggers, hand: False}
                pulled = [other for other in pulled if other != hand]
        aimed = self._aim_pet(hmd, self._opens_window(active))
        clicked = next((hand for hand in pulled if hand in aimed), None)
        if clicked is not None:
            self.backend.haptic(clicked, 0.08, 0.8)
            self._toggle_window(clicked)
            return
        self.panel.step(triggers)
        self.ocr.step(triggers)

    def _act(self, event: gesture.GestureEvent, shortcut: shortcuts.Shortcut | None) -> bool:
        """一个手势事件。返回 True 表示这一帧的扳机已经用掉了。"""
        if event.kind == gesture.STOP:
            self._stop_holds([event])
            return False
        if shortcut is None:
            return False
        action = event.action
        if action == "ocr" and self.panel.is_open:
            return False
        if (action not in ("ocr", "window", "tts_stop") and "trigger" in shortcut.button
                and (self.ocr.picking or self.panel.is_open)):
            return False                        # 框选、点窗口时扳机另有用处
        if event.kind == gesture.ENTER:
            self.backend.haptic(event.hand, 0.02, 0.4)
            return False
        self.backend.haptic(event.hand, 0.12, 1.0)
        log.info("VR 手势：%s 手 → %s", event.hand, action)
        post = self.ctx.bridge.post
        if event.kind == gesture.START:
            post("hold_key", {"down": True})
        elif action == "window":
            self._toggle_window(event.hand)
            return True
        elif action == "ocr":
            self.ocr.begin(event.hand)
            return True
        else:
            post(ACTION_EVENTS[action], {})
        return False

    def _on_event(self, name: str, _payload: object) -> None:
        """有人叫我：两只手柄短短地震两下。房间里吵的时候比提示音容易察觉。"""
        if name == "speaker_called" and self.connected and self.ctx.settings.mention_haptic:
            self._buzz(0.1)
            QTimer.singleShot(BUZZ_GAP_MS, self, lambda: self._buzz(0.1))

    def _stop_holds(self, events: list[gesture.GestureEvent]) -> None:
        """「按住说话」松手（或被打断）。"""
        if any(event.kind == gesture.STOP for event in events):
            self.ctx.bridge.post("hold_key", {"down": False})

    def _two_hands(self, hmd: list | None, hands: dict, buttons: dict, pull: shortcuts.Shortcut,
                   triggers: dict[str, bool]) -> bool:
        """双手拉开 / 合拢。返回 True 表示按键这会儿归这个手势。"""
        if self.ocr.picking or self.mirror is None:
            return False
        needed = shortcuts.button_parts(pull.button)
        self.pull.pull_min = pull.distance
        event = self.pull.update(hmd, hands, {
            hand: needed <= set(buttons.get(hand, ())) for hand in gesture.HANDS})
        if self.pull.engaged:
            self.panel.hold()
            self._stop_holds(self.gesture.reset())
        if event is None:
            return self.pull.engaged
        kind, span = event
        if kind == gesture.PULL:
            if not self._pull_sized:            # 刚拉出来：按现在的位置重新摆到面前
                self.panel.close()
                if not self.panel.open(self.mirror, "right", span * WIDTH_PER_SPAN):
                    return True
                log.info("VR：双手拉开窗口")
                self._buzz(0.08)
                self.panel.hold()
                self._pull_sized = True
            self.ctx.settings.vr_window_width = self.panel.resize(span * WIDTH_PER_SPAN)
            self.panel.step(triggers)           # 边拉边出画面
        elif kind == gesture.PULL_END:
            self._pull_sized = False
            self.ctx.schedule_save()
        elif kind == gesture.FOLD and self.panel.is_open:
            self.panel.close()
            self._buzz(0.08)
        return True

    def _buzz(self, seconds: float) -> None:
        if self.backend is None:
            return
        for hand in gesture.HANDS:
            self.backend.haptic(hand, seconds, 0.8)

    def _aim_pet(self, hmd: list | None, opens_window: bool) -> list[str]:
        """哪些手正指着译译（指着它扣扳机 = 叫出 / 收起窗口）。刚指上时给反馈。"""
        aimed: list[str] = []
        if hmd is not None and not self.ocr.picking and opens_window:
            for hand, matrix in self.backend.aim_matrices().items():
                if matrix is None or self.panel.aim(matrix) is not None:    # 窗口挡在前面
                    continue
                if self.pet.hit(hmd, *geometry.pointer_ray(matrix)):
                    aimed.append(hand)
        if aimed and not self.pet.hovered:
            self.backend.haptic(aimed[0], 0.02, 0.4)
        self.pet.hovered = bool(aimed)
        return aimed

    def _toggle_window(self, hand: str) -> None:
        if self.panel.is_open:
            self.panel.close()
        elif self.mirror is not None and self.ocr.state != "picking":
            log.info("VR：游戏里叫出窗口")
            self.panel.open(self.mirror, hand, self.ctx.settings.vr_window_width)

    def _window_events(self) -> None:
        """游戏里那块窗口弹出的虚拟键盘，结果回在它自己的事件里。"""
        if not self.panel.handle:
            return
        for event in self.backend.events(self.panel.handle):
            if event[0] in ("key_done", "key_closed"):
                self._keyboard_event(event[0])

    def _keyboard_event(self, kind: str) -> bool:
        request, self._keyboard = self._keyboard, None
        if request is None or kind != "key_done":
            return False
        if not apply_text(request, self.backend.keyboard_text()):
            self.ctx.flash(tr("没能写入：请检查输入的内容"))
        return True

    def _submit(self, handle: int, key: str, image: QImage) -> None:
        """换一张画面。顺序不能动：写纹理 → 交给 SteamVR → 冲刷。"""
        self.backend.set_texture(handle, self.uploader.upload(key, image))
        self.uploader.flush()

    def _place_bar(self) -> None:
        s = self.ctx.settings
        self.backend.place_on_head(self._bar_handle, s.vr_bar_width, s.vr_bar_distance,
                                   s.vr_bar_drop)
        self.backend.set_alpha(self._bar_handle, s.overlay_opacity)

    def _bar(self) -> None:
        image = self.bar.take_image()
        if image is not None:
            self._submit(self._bar_handle, "bar", image)
        if self.bar.visible != self._bar_shown:
            self.backend.set_visible(self._bar_handle, self.bar.visible)
            self._bar_shown = self.bar.visible

    # ---------- 仪表盘里的设置界面 ----------
    def _push_dashboard(self, force: bool = False) -> None:
        assert self.mirror is not None
        image = self.mirror.frame()
        if not force and image == self._dash_image:
            return
        self._dash_image = image
        self.backend.set_mouse_scale(self._dash_handle, *self.mirror.logical_size())
        self._submit(self._dash_handle, "dashboard", image)

    def _dashboard(self) -> None:
        mirror = self.mirror
        if mirror is None:
            return
        backend = self.backend
        shown = backend.dashboard_shown(self._dash_handle)
        if shown != self._dash_shown:
            self._dash_shown = shown
            if shown:
                mirror.enter()
                self._dash_at = 0.0
            # 键盘开着时仪表盘可能短暂算作没显示；游戏里的窗口开着时镜像还要用
            elif self._keyboard is None and not self.panel.is_open:
                mirror.leave()
        touched = False
        for event in backend.events(self._dash_handle):
            kind = event[0]
            if kind in ("move", "down", "up"):
                self._handle_pointer(kind, event[1], event[2], self._dash_handle)
                touched = kind != "move" or touched
            elif kind == "scroll":
                mirror.scroll(event[1], event[2])
                touched = True
            elif kind in ("key_done", "key_closed"):
                touched = self._keyboard_event(kind) or touched
                if not shown and not self.panel.is_open:
                    mirror.leave()
        self._dash_stale = self._dash_stale or touched
        wait = DASHBOARD_BUSY_S if self._dash_stale else DASHBOARD_S
        if shown and self.clock() - self._dash_at >= wait:
            self._dash_at = self.clock()
            self._dash_stale = False
            self._push_dashboard()

    def _handle_pointer(self, kind: str, x: float, y: float, handle: int) -> None:
        assert self.mirror is not None
        result = self.mirror.pointer(kind, x, y)
        if result == BLOCKED:
            self.ctx.flash(tr("这个操作需要回到电脑上做"))
        elif result == TOO_LONG:
            self.ctx.flash(tr("内容太长，请在电脑上编辑"))
        elif isinstance(result, TextRequest):
            self._keyboard = result
            self.backend.show_keyboard(handle, result.text, result.password,
                                       result.multiline, "LCSAY")

    # ---------- 收尾 ----------
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.started = False
        self._detect.stop()
        self.disconnect_vr()
        self.bar.close()
        self.ocr.close()
        self.speaker.close()
        self.pet.close()
        try:
            self.ctx.saved.disconnect(self.apply)
            self.ctx.bridge.engine_event.disconnect(self._on_event)
        except (RuntimeError, TypeError):
            pass
