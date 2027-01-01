"""全局热键：注册、注册结果、录制时把 Qt 按键翻译成我们的写法。

注册仍走 `lcsay.hotkey.HotkeyListener`（Win32 RegisterHotKey 线程，与界面框架无关）；
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent

from ..hotkey import (
    _NAMED_KEYS,
    ERROR_HOTKEY_ALREADY_REGISTERED,
    HotkeyError,
    HotkeyListener,
    another_lcsay,
    canonical,
    format_hotkey,
    is_free,
)
from ..i18n import tr
from ..ui_common import HOTKEY_DEFAULTS, HOTKEY_ROWS
from .context import AppContext

log = logging.getLogger("ui.hotkeys")

#: 每个热键：(注册 id, 按下时发的引擎事件)
HOTKEY_TARGETS = {
    "hotkey": (None, "toggle"),
    "speaker_hotkey": (0xB002, "toggle_speaker"),
    "ocr_hotkey": (0xB003, "pick_ocr_region"),
    "edit_hotkey": (0xB004, "edit_bubble"),
    "tts_stop_hotkey": (0xB005, "tts_stop"),
    "tts_toggle_hotkey": (0xB006, "tts_toggle"),
    "type_hotkey": (0xB007, "quick_input"),
    "sound_stop_hotkey": (0xB008, "sound_stop"),
    "scene_hotkey": (0xB009, "scene_next"),
    "recall_hotkey": (0xB00A, "subtitle_recall"),
    "dictation_hotkey": (0xB00B, "dictation_toggle"),
}
#: 用得上时才注册的热键：(什么时候用得上, 没注册时的说明)
OPTIONAL = {
    "tts_stop_hotkey": (lambda s: s.tts_enabled, "开启同声传译后生效"),
    "scene_hotkey": (lambda s: bool(s.scenes), "存了场景后生效"),
    "recall_hotkey": (lambda s: s.speaker_view == "subtitle", "扬声器窗口选「屏幕字幕」时生效"),
}

#: 被别的程序占着的热键，隔多久看一次空出来没有（试一次不到 0.1 毫秒）
RETRY_MS = 4000

#: 只表示「按住修饰键」的虚拟键码（Shift / Ctrl / Alt / Win，左右各一）
_MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})
_MODIFIER_QT = frozenset({Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt,
                          Qt.Key.Key_Meta, Qt.Key.Key_AltGr, Qt.Key.Key_Super_L,
                          Qt.Key.Key_Super_R})
#: 虚拟键码 -> 名字（同一个码有多个名字时取 _NAMED_KEYS 里第一个出现的）
_VK_NAMES: dict[int, str] = {}
for _name, _vk in _NAMED_KEYS.items():
    _VK_NAMES.setdefault(_vk, _name)


def modifiers_from_qt(mods: Qt.KeyboardModifier) -> str:
    """Qt 修饰键 -> "ctrl+alt"（顺序随后由 canonical 统一）。"""
    parts = []
    if mods & Qt.KeyboardModifier.ControlModifier:
        parts.append("ctrl")
    if mods & Qt.KeyboardModifier.AltModifier:
        parts.append("alt")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        parts.append("shift")
    if mods & Qt.KeyboardModifier.MetaModifier:
        parts.append("win")
    return "+".join(parts)


def _x11_keycode(event: QKeyEvent) -> int:
    """Linux 上 Qt 给的「虚拟键码」是 X11 的 keysym，和 Windows 的不是一套，要按键码来认。"""
    return int(event.nativeScanCode() or 0) if sys.platform == "linux" else 0


def is_modifier_event(event: QKeyEvent) -> bool:
    if _x11_keycode(event):
        return event.key() in _MODIFIER_QT
    vk = int(event.nativeVirtualKey() or 0)
    return vk in _MODIFIER_VKS or event.key() in _MODIFIER_QT


def key_from_vk(vk: int) -> str | None:
    """Windows 虚拟键码 -> 主键写法（字母数字小写，F 键 f1…，其余走名字或 0xXX）。"""
    if not vk or vk in _MODIFIER_VKS:
        return None
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk).lower()
    if 0x70 <= vk <= 0x87:
        return f"f{vk - 0x6F}"
    name = _VK_NAMES.get(vk)
    return name if name else f"0x{vk:02x}"


def key_from_mouse(button: Qt.MouseButton) -> str | None:
    """能绑成热键的鼠标键只有两个侧键。"""
    return {Qt.MouseButton.BackButton: "mouse4",
            Qt.MouseButton.ForwardButton: "mouse5"}.get(button)


def key_from_qt(event: QKeyEvent) -> str | None:
    """录制时的一次按键 -> 主键写法。优先用系统虚拟键码（和 RegisterHotKey 同一套）。"""
    if is_modifier_event(event):
        return None
    if code := _x11_keycode(event):
        from ..linux import x11

        return key_from_vk(x11.vk_from_keycode(code))
    vk = int(event.nativeVirtualKey() or 0)
    if vk:
        return key_from_vk(vk)
    key = int(event.key())                      # 离屏/非 Windows：退回 Qt 键值
    if Qt.Key.Key_A.value <= key <= Qt.Key.Key_Z.value:
        return chr(key).lower()
    if Qt.Key.Key_0.value <= key <= Qt.Key.Key_9.value:
        return chr(key)
    if Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F24.value:
        return f"f{key - Qt.Key.Key_F1.value + 1}"
    named = {Qt.Key.Key_Space.value: "space", Qt.Key.Key_Return.value: "enter",
             Qt.Key.Key_Enter.value: "enter", Qt.Key.Key_Tab.value: "tab",
             Qt.Key.Key_Escape.value: "esc", Qt.Key.Key_Backspace.value: "backspace",
             Qt.Key.Key_Up.value: "up", Qt.Key.Key_Down.value: "down",
             Qt.Key.Key_Left.value: "left", Qt.Key.Key_Right.value: "right",
             Qt.Key.Key_Home.value: "home", Qt.Key.Key_End.value: "end",
             Qt.Key.Key_Insert.value: "insert", Qt.Key.Key_Delete.value: "delete",
             Qt.Key.Key_PageUp.value: "pageup", Qt.Key.Key_PageDown.value: "pagedown"}
    return named.get(key)


class HotkeyController(QObject):
    """`changed()`：注册结果或「已生效的那组」变了。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.listeners: dict[str, HotkeyListener] = {}
        #: 每行的注册结果：(文案, True=成功 / False=失败 / None=中性)
        self.notes: dict[str, tuple[str, bool | None]] = {}
        self.applied: dict[str, str] = self._current_specs()
        #: 被别的程序占着、等它让出来的：行 -> 组合
        self.waiting: dict[str, str] = {}
        #: 一批注册期间攒着失败说明，最后合成一条；None = 不在批里，当场说
        self._batch: list[str] | None = None
        self._retry = QTimer(self)
        self._retry.setInterval(RETRY_MS)
        self._retry.timeout.connect(self._try_waiting)
        ctx.settings_changed.connect(self._on_setting)

    def _on_setting(self, key: str) -> None:
        if key == "soundpad_hotkeys":
            self.sync_sounds()

    def _current_specs(self) -> dict[str, str]:
        return {key: canonical(getattr(self.ctx.settings, key, "") or "")
                for key, _label in HOTKEY_ROWS}

    def main_label(self) -> str:
        return format_hotkey(self.ctx.settings.hotkey or HOTKEY_DEFAULTS["hotkey"])

    def _main_down(self) -> None:
        """主热键按下（监听线程里）：按住说话发「按下」，其余照旧是开关一次。"""
        log.info("热键触发：hotkey")
        if self.ctx.settings.mode == "hold":
            self.ctx.bridge.post("hold_key", {"down": True})
        else:
            self.ctx.bridge.post("toggle", {})

    # ---------- 注册 ----------
    def stop_all(self) -> None:
        for listener in self.listeners.values():
            try:
                listener.stop()
            except Exception:                   # noqa: BLE001
                pass
        self.listeners.clear()
        self.waiting.clear()
        self._retry.stop()

    # ---------- 被占用的：对方退出后自动补上 ----------
    def _missed(self, key: str, spec: str, exc: HotkeyError, text: str = "") -> None:
        """这一行没注册上。只有「已被占用」才等；写法不对之类等也没用。"""
        owner = getattr(exc, "owner", "") or tr("其它程序")
        self.notes[key] = (tr("被 {owner} 占用").format(owner=owner) if sys.platform == "win32"
                           else str(exc) or tr("注册失败"), False)
        if getattr(exc, "code", 0) == ERROR_HOTKEY_ALREADY_REGISTERED:
            self.waiting[key] = spec
            self.notes[key] = (tr("被 {owner} 占用，等它退出后自动生效", owner=owner), False)
            self._retry.start()
        if self._batch is None:
            self.ctx.flash(text or str(exc))
        else:
            self._batch.append(text or str(exc))

    def _tell_batch(self) -> None:
        """一批里失败了好几个：状态栏一次只放得下一条，合起来说。"""
        batch, self._batch = self._batch or [], None
        if not batch:
            return
        if len(self.waiting) > 1 and another_lcsay():
            self.ctx.flash(tr("还开着另一个 LCSAY，热键多半被它占着。退出那一个，这边几秒内自动生效"))  # noqa: E501
        elif len(batch) == 1:
            self.ctx.flash(batch[0])
        else:
            keys = " / ".join(format_hotkey(spec) for spec in self.waiting.values())
            text = tr("有 {n} 组热键没有生效：{keys}", n=len(batch), keys=keys) if keys \
                else tr("有 {n} 组热键没有生效", n=len(batch))
            self.ctx.flash(text + " · " + tr("在「通用与关于」页看原因"))

    def _try_waiting(self) -> None:
        free = {key: spec for key, spec in self.waiting.items() if is_free(spec)}
        back = []
        for key, spec in free.items():
            del self.waiting[key]
            if key.startswith("sound:"):
                continue
            if self._register_one(key, spec):
                back.append(format_hotkey(spec))
        if any(key.startswith("sound:") for key in free):
            self.sync_sounds()
            back += [format_hotkey(spec) for key, spec in free.items()
                     if key.startswith("sound:") and key in self.listeners]
        if not self.waiting:
            self._retry.stop()
        if back:
            log.info("热键空出来了，已补上：%s", back)
            self.ctx.flash(tr("热键 {hk} 现在可以用了", hk=" / ".join(back)))
        if free:
            self.changed.emit()

    def register_all(self) -> None:
        """每个热键各自独立：谁注册失败只影响谁。"""
        self.stop_all()
        self.notes.clear()                      # 上一轮的「已生效」不能留到这一轮
        self._batch = []
        s = self.ctx.settings
        taken: dict[str, str] = {}              # 组合 -> 先占到它的那一行
        for key, label in HOTKEY_ROWS:
            spec = canonical((getattr(s, key, "") or "").strip()) or canonical(
                HOTKEY_DEFAULTS[key])
            setattr(s, key, spec)
            if key in OPTIONAL and not OPTIONAL[key][0](s):
                self._note_unused(key)          # 用不上就不占这组键
                continue
            if spec in taken:
                self._note_duplicate(key, label, spec, taken[spec])
                continue
            taken[spec] = label
            self._register_one(key, spec)
        self.applied = self._current_specs()
        self._register_sounds(taken)
        self._tell_batch()
        self.changed.emit()

    # ---------- 音效包：每条音效一个热键，动态注册 ----------
    SOUND_ID_BASE = 0xC000

    def _sound_specs(self) -> list[tuple[str, str, str, str, dict]]:
        """(监听键, 热键, 显示名, 事件, 载荷)，没设热键的不在里面。"""
        s = self.ctx.settings
        out = []
        for item in s.soundpad_items:
            spec = canonical(item.get("hotkey") or "")
            if spec:
                out.append((f"sound:{item['id']}", spec, item["name"], "sound_play",
                            {"id": item["id"]}))
        return out

    def _register_sounds(self, taken: dict[str, str]) -> None:
        for number, (key, spec, label, event, payload) in enumerate(self._sound_specs()):
            if spec in taken:
                self.notes[key] = (tr("和「{name}」重复，没有生效", name=taken[spec]), False)
                self.ctx.flash(tr("{name} {hk} 没有生效：和「{other}」用了同一组键",
                                  name=label, hk=format_hotkey(spec), other=taken[spec]))
                continue
            taken[spec] = label
            try:
                listener = HotkeyListener(
                    spec, lambda e=event, p=payload: self.ctx.bridge.post(e, dict(p)),
                    hotkey_id=self.SOUND_ID_BASE + number)
                listener.start()
                listener.wait_ready()
            except HotkeyError as exc:
                self._missed(key, spec, exc)
                continue
            except Exception as exc:            # noqa: BLE001
                log.warning("音效热键 %s 注册异常：%s", key, exc)
                self.notes[key] = (tr("注册失败"), False)
                continue
            self.listeners[key] = listener
            self.notes[key] = (tr("已生效"), True)

    def sync_sounds(self) -> None:
        """音效或它们的热键变了：只重来音效这一组，别的监听（比如按住说话）不动。"""
        for key in [k for k in self.listeners if k.startswith("sound:")]:
            self.listeners.pop(key).stop()
        for key in [k for k in self.notes if k.startswith("sound:")]:
            del self.notes[key]
            self.waiting.pop(key, None)
        taken = {spec: dict(HOTKEY_ROWS)[key] for key, spec in self.applied.items()
                 if key in self.listeners}
        self._register_sounds({k: tr(v) for k, v in taken.items()})
        self.changed.emit()

    def _note_duplicate(self, key: str, label: str, spec: str, first: str) -> None:
        self.notes[key] = (tr("和「{name}」重复，没有生效", name=tr(first)), False)
        self.ctx.flash(tr("{name} {hk} 没有生效：和「{other}」用了同一组键",
                          name=tr(label), hk=format_hotkey(spec), other=tr(first)))
        log.warning("热键 %s 与前面的重复：%s", key, spec)

    def sync_optional(self, key: str) -> None:
        """`OPTIONAL` 里的某个热键该不该占着变了：只动它，别的监听不重来（按住说话可能正按着）。"""
        self._renew(key)

    def _renew(self, key: str) -> None:
        listener = self.listeners.pop(key, None)
        if listener is not None:
            listener.stop()
        self.notes.pop(key, None)
        self.waiting.pop(key, None)
        s = self.ctx.settings
        if key not in OPTIONAL or OPTIONAL[key][0](s):
            spec = self.applied.get(key) or canonical(HOTKEY_DEFAULTS[key])
            first = next((label for other, label in HOTKEY_ROWS
                          if other != key and other in self.listeners
                          and self.applied.get(other) == spec), "")
            if first:
                self._note_duplicate(key, dict(HOTKEY_ROWS)[key], spec, first)
            else:
                self._register_one(key, spec)
        else:
            self._note_unused(key)
        self.changed.emit()

    def change(self, key: str, spec: str) -> None:
        """只换这一行：存下来、重新注册，别的监听不动（按住说话可能正按着）。"""
        setattr(self.ctx.settings, key, spec)
        self.ctx.save_now()
        self.applied[key] = spec
        self._renew(key)

    def _note_unused(self, key: str) -> None:
        self.notes[key] = (tr(OPTIONAL[key][1]), None)

    def _register_one(self, key: str, spec: str) -> bool:
        hotkey_id, event = HOTKEY_TARGETS[key]
        post = self.ctx.bridge.post
        try:
            if hotkey_id is None:
                listener = HotkeyListener(spec, self._main_down,
                                          on_release=lambda: post("hold_key", {"down": False}))
            else:
                def fire(e=event, name=key) -> None:
                    log.info("热键触发：%s", name)    # 「按了没反应」时先看有没有这行
                    post(e, {})

                listener = HotkeyListener(spec, fire, hotkey_id=hotkey_id)
            listener.start()
            listener.wait_ready()
        except HotkeyError as exc:
            # 失败原因里带着「被谁占着」：说「被 微信 占用」比甩一个 Win32 1409 有用
            text = ""
            if key == "speaker_hotkey":
                text = tr("扬声器热键 {hk} 注册失败：{why}").format(hk=spec, why=str(exc)[:60])
            elif key == "ocr_hotkey":
                text = tr("图像识别热键 {hk} 注册失败：{why}").format(hk=spec, why=str(exc)[:60])
            self._missed(key, spec, exc, text)
            log.warning("热键 %s 注册失败：%s", key, exc)
            return False
        except Exception as exc:                # noqa: BLE001
            log.warning("热键 %s 注册异常：%s", key, exc)
            self.notes[key] = (tr("注册失败"), False)
            if key == "hotkey":
                self.ctx.flash(tr("热键注册异常：{err}").format(err=str(exc)[:60]))
            return False
        self.listeners[key] = listener
        self.notes[key] = (tr("已生效"), True)
        return True
