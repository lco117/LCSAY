"""热键录制、校验与注册"""

from __future__ import annotations

import logging
import tkinter as tk

from ..hotkey import (
    HotkeyError,
    HotkeyListener,
    bare_key_allowed,
    canonical,
    format_hotkey,
    is_modifier_keysym,
    key_from_keysym,
    modifiers_from_state,
    parse_hotkey,
)
from ..i18n import tr
from .common import (
    HOTKEY_DEFAULTS,
    HOTKEY_ROWS,
)

log = logging.getLogger("app")


class HotkeyMixin:
    """热键录制、校验与注册（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    # ---------- 热键：录制 ----------
    def _record_button(self, key: str):
        buttons = getattr(self, "_hotkey_record_buttons", None) or {}
        button = buttons.get(key)
        return button if button is not None else getattr(self, "hotkey_record_btn", None)

    def _toggle_hotkey_record(self, key: str = "hotkey") -> None:
        """点「录制」之后，下一次按键就当成这一行的新热键。

        三行热键共用这一套录制：点哪一行就记哪一行，再点同一个按钮是取消。
        录制期间只在 root 上挂一个 <KeyPress>：单按修饰键时只更新按钮上的预览
        （Ctrl+Alt…），组合键一落地就收工并立刻试着注册 —— 注册不上会当场在
        下面那行提示「被 X 占用」，不用切到状态栏去找原因。
        """
        if getattr(self, "_hotkey_capture", None) is not None:
            same = getattr(self, "_hotkey_record_key", None) == key
            self._stop_hotkey_record(cancel=True)
            if same:
                return
        self._hotkey_record_key = key
        self._hotkey_capture = []
        try:
            funcid = self.root.bind("<KeyPress>", self._on_hotkey_key, add="+")
            self._hotkey_capture.append(("<KeyPress>", funcid))
        except tk.TclError:
            self._hotkey_capture = None
            self._hotkey_record_key = None
            return
        entry = (getattr(self, "_hotkey_entries", None) or {}).get(key)
        if entry is not None:
            try:
                entry.focus_set()
            except tk.TclError:
                pass
        button = self._record_button(key)
        if button is not None:
            try:
                button.configure_text(tr("按组合键…"))
            except Exception:                   # noqa: BLE001
                pass
        self._set_hotkey_hint(tr("按下想用的组合键；单按 Esc 取消"))

    def _on_hotkey_key(self, event):
        if getattr(self, "_hotkey_capture", None) is None:
            return None
        key_name = getattr(self, "_hotkey_record_key", "hotkey") or "hotkey"
        button = self._record_button(key_name)
        mods = modifiers_from_state(int(getattr(event, "state", 0) or 0))
        keysym = getattr(event, "keysym", "") or ""
        if is_modifier_keysym(keysym):
            if button is not None:
                try:
                    button.configure_text(mods or tr("按组合键…"))
                except Exception:               # noqa: BLE001
                    pass
            return "break"
        if keysym == "Escape" and not mods:
            self._stop_hotkey_record(cancel=True)
            return "break"
        key = key_from_keysym(keysym, getattr(event, "keycode", None))
        if key is None:
            return "break"
        if not mods and not bare_key_allowed(key):
            self._set_hotkey_hint(tr("热键至少要带一个修饰键（Ctrl / Alt / Shift / Win）"))
            return "break"
        # 只写进输入框：真正注册发生在「应用热键」。录一次就抢一次系统热键
        # 的话，录到一半的组合（比如先按出 Alt+Shift 又反悔）已经生效了。
        spec = canonical(f"{mods}+{key}" if mods else key)
        self._stop_hotkey_record(cancel=False)
        var = self.vars.get(key_name)
        if var is not None:
            var.set(spec)
        self._set_hotkey_hint(
            tr("已填入 {hk}；点「{apply}」生效",
               hk=format_hotkey(spec), apply=tr("应用热键")))
        return "break"

    def _stop_hotkey_record(self, cancel: bool = False) -> None:
        for sequence, funcid in getattr(self, "_hotkey_capture", None) or []:
            try:
                self.root.unbind(sequence, funcid)
            except Exception:                   # noqa: BLE001
                pass
        self._hotkey_capture = None
        self._hotkey_record_key = None
        buttons = getattr(self, "_hotkey_record_buttons", None) or {}
        for button in list(buttons.values()) or [getattr(self, "hotkey_record_btn", None)]:
            if button is None:
                continue
            try:
                button.configure_text(tr("录制"))
            except Exception:                   # noqa: BLE001
                pass
        if cancel:
            self._set_hotkey_hint(tr("已取消录制"))

    def _reset_hotkeys(self) -> None:
        """三行热键一起回到默认值（录坏了、记不清原来是什么的时候用）。

        只填输入框，不立刻生效：和「录制」一个规矩 —— 界面上的改动一律经过
        「应用热键」这一道闸。
        """
        for key, _label in HOTKEY_ROWS:
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(HOTKEY_DEFAULTS[key])
                except Exception:               # noqa: BLE001
                    pass
        self._refresh_hotkey_dirty()
        self._set_hotkey_hint(
            tr("已填入默认热键；点「{apply}」生效", apply=tr("应用热键")))

    # ---------- 热键：应用 / 未应用状态 ----------
    def _hotkey_applied(self) -> dict[str, str]:
        """已经真正注册到系统里的那三串热键（规范写法）。"""
        applied = getattr(self, "_hotkey_applied_specs", None)
        if applied is None:
            applied = {key: canonical(getattr(self.settings, key, "") or "")
                       for key, _label in HOTKEY_ROWS}
            self._hotkey_applied_specs = applied
        return applied

    def _normalize_hotkey_entry(self, key: str) -> None:
        """输入框失焦时把写法归一：同一组修饰键只有一种顺序。

        手输 `Alt+Shift+K` 也认，但留在框里会让人以为和默认值的
        `shift+alt+k` 是两个不同的热键。
        """
        var = self.vars.get(key)
        if var is None:
            return
        try:
            raw = (var.get() or "").strip()
        except tk.TclError:
            return
        if not raw:
            return
        try:
            parse_hotkey(raw)
        except HotkeyError:
            return
        spec = canonical(raw)
        if spec != raw:
            try:
                var.set(spec)
            except tk.TclError:
                pass

    def _hotkey_edit_value(self, key: str) -> str:
        """输入框里当前这串（空 = 用默认值，和注册时的处理一致）。"""
        var = self.vars.get(key)
        try:
            raw = (var.get() if var is not None else "") or ""
        except tk.TclError:
            raw = ""
        return canonical(raw.strip()) or canonical(HOTKEY_DEFAULTS[key])

    def _hotkey_dirty(self) -> bool:
        applied = self._hotkey_applied()
        return any(self._hotkey_edit_value(key) != applied.get(key, "")
                   for key, _label in HOTKEY_ROWS)

    def _on_hotkey_edit(self, key: str) -> None:
        """输入框改动：重算有没有待应用的改动，并把这一行标成「待应用」。

        注册结果那句话留着不删：改回原样时它会自己回来（`_paint_hotkey_status`
        只有在「和已生效的不一样」时才盖成「待应用」）。
        """
        self._refresh_hotkey_dirty()

    def _refresh_hotkey_dirty(self) -> None:
        """应用按钮的两种状态：没有改动 = 灰且点不动；有改动 = 主色可点。"""
        button = getattr(self, "hotkey_apply_btn", None)
        if button is None:
            return
        applied = self._hotkey_applied()
        dirty = False
        for key, _label in HOTKEY_ROWS:
            pending = self._hotkey_edit_value(key) != applied.get(key, "")
            dirty = dirty or pending
            self._paint_hotkey_status(key, pending)
        try:
            button.set_enabled(dirty)
        except Exception:                       # noqa: BLE001
            pass

    def _apply_hotkeys(self) -> None:
        """点「应用热键」才真的去 RegisterHotKey。"""
        specs: dict[str, str] = {}
        for key, _label in HOTKEY_ROWS:
            raw = self._hotkey_edit_value(key)
            try:
                parse_hotkey(raw)
            except HotkeyError as exc:
                self._set_hotkey_status(key, tr("格式不对"), False)
                self._set_hotkey_hint(
                    tr("热键 {hk} 认不出来：{why}").format(
                        hk=raw or "—", why=str(exc)[:60]), ok=False)
                return
            specs[key] = raw
        for key, spec in specs.items():
            setattr(self.settings, key, spec)
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(spec)       # 输入框里也统一成同一个顺序
                except tk.TclError:
                    pass
        self._save()
        self._register_all_hotkeys()
        self._refresh_hotkey_dirty()
        self._set_hotkey_hint(
            tr("热键已应用：{hk}", hk=format_hotkey(specs["hotkey"])))

    def _set_hotkey_status(self, key: str, text: str, ok: bool | None = None) -> None:
        """把一行热键的注册结果写在这行后面：已生效 / 被 X 占用。"""
        notes = getattr(self, "_hotkey_notes", None)
        if notes is None:
            notes = self._hotkey_notes = {}
        notes[key] = (text, ok)
        pending = self._hotkey_edit_value(key) != self._hotkey_applied().get(key, "")
        self._paint_hotkey_status(key, pending)

    def _paint_hotkey_status(self, key: str, pending: bool = False) -> None:
        """这一行显示什么：有未应用的改动就写「待应用」，否则写注册结果。"""
        labels = getattr(self, "_hotkey_status", None) or {}
        label = labels.get(key)
        if label is None:
            return
        if pending:
            text, ok = tr("待应用"), None
        else:
            text, ok = (getattr(self, "_hotkey_notes", None) or {}).get(key, ("", None))
        try:
            label.configure(text=text)
            if ok is None:
                label.configure(fg=self.palette.text_dim)
            else:
                label.configure(fg=self.palette.ok if ok else self.palette.danger)
        except tk.TclError:
            pass

    def _set_hotkey_hint(self, text: str, ok: bool | None = None) -> None:
        """录制提示与失败原因都走底部状态栏（关于页不再单留一行字）。"""
        level = "info" if ok is None or ok else "error"
        self._flash_status(text, level)

    # ---------- 热键：注册 ----------
    def _register_all_hotkeys(self) -> None:
        """三个热键一起管：主热键、扬声器通道、图像识别框选。

        以前只有主热键注册成功才会顺带注册另外两个 —— 主热键留空或被人占用时，
        框选快捷键就静默失效。现在三个各自独立，谁失败只影响谁。
        """
        for attr in ("hotkey", "speaker_hotkey", "ocr_hotkey"):
            listener = getattr(self, attr, None)
            if listener is not None:
                try:
                    listener.stop()
                except Exception:               # noqa: BLE001
                    pass
                setattr(self, attr, None)
        self._register_hotkey()
        self._register_speaker_hotkey()
        self._register_ocr_hotkey()
        # 注册到这里为止就是「已生效」的一组：界面上的改动从这里开始重新算
        self._hotkey_applied_specs = {
            key: canonical(getattr(self.settings, key, "") or "")
            for key, _label in HOTKEY_ROWS}
        self._refresh_hotkey_dirty()

    def _register_hotkey(self) -> bool:
        spec = (self.settings.hotkey or "").strip() or HOTKEY_DEFAULTS["hotkey"]
        self.settings.hotkey = spec
        if not spec:
            return False
        try:
            listener = HotkeyListener(spec, lambda: self.events.put(("toggle", {})))
            listener.start()
            listener.wait_ready()
            self.hotkey = listener
        except HotkeyError as exc:
            # 失败原因里带着「被谁占着」：说「被 微信 占用」比甩一个 Win32 1409 有用
            owner = getattr(exc, "owner", "") or tr("其它程序")
            self._set_hotkey_status("hotkey", tr("被 {owner} 占用").format(owner=owner), False)
            self._set_hotkey_hint(str(exc), ok=False)
            log.warning("%s", exc)
            return False
        except Exception as exc:                # noqa: BLE001
            log.warning("热键注册异常：%s", exc)
            self._set_hotkey_status("hotkey", tr("注册失败"), False)
            self._flash_status(tr("热键注册异常：{err}").format(err=str(exc)[:60]), "error")
            return False
        label = format_hotkey(spec)
        self._set_hotkey_status("hotkey", tr("已生效"), True)
        try:
            self.hotkey_label.configure(text=tr("   热键 {hk}", hk=label))
        except Exception:                       # noqa: BLE001
            pass
        return True

    def _register_speaker_hotkey(self) -> bool:
        """第二路（扬声器通道）的热键。失败只记日志，不挡住主热键。"""
        spec = (self.settings.speaker_hotkey or "").strip() or HOTKEY_DEFAULTS["speaker_hotkey"]
        self.settings.speaker_hotkey = spec
        if not spec or spec == (self.settings.hotkey or "").strip():
            return False
        try:
            listener = HotkeyListener(
                spec, lambda: self.events.put(("toggle_speaker", {})), hotkey_id=0xB002)
            listener.start()
            listener.wait_ready()
            self.speaker_hotkey = listener
            self._set_hotkey_status("speaker_hotkey", tr("已生效"), True)
            return True
        except HotkeyError as exc:
            log.warning("扬声器热键注册失败：%s", exc)
            owner = getattr(exc, "owner", "") or tr("其它程序")
            self._set_hotkey_status("speaker_hotkey",
                                    tr("被 {owner} 占用").format(owner=owner), False)
            self._set_hotkey_hint(
                tr("扬声器热键 {hk} 注册失败：{why}").format(hk=spec, why=str(exc)[:60]),
                ok=False)
            return False
        except Exception as exc:                # noqa: BLE001
            log.warning("扬声器热键异常：%s", exc)
            self._set_hotkey_status("speaker_hotkey", tr("注册失败"), False)
            return False

    def _register_ocr_hotkey(self) -> bool:
        """图像识别的快捷键（默认 shift+alt+g）。失败只记日志，不挡其他热键。"""
        spec = (self.settings.ocr_hotkey or "").strip() or HOTKEY_DEFAULTS["ocr_hotkey"]
        self.settings.ocr_hotkey = spec
        if not spec:
            return False
        try:
            listener = HotkeyListener(
                spec, lambda: self.events.put(("pick_ocr_region", {})), hotkey_id=0xB003)
            listener.start()
            listener.wait_ready()
            self.ocr_hotkey = listener
            self._set_hotkey_status("ocr_hotkey", tr("已生效"), True)
            return True
        except HotkeyError as exc:
            log.warning("图像识别热键注册失败：%s", exc)
            owner = getattr(exc, "owner", "") or tr("其它程序")
            self._set_hotkey_status("ocr_hotkey",
                                    tr("被 {owner} 占用").format(owner=owner), False)
            self._set_hotkey_hint(
                tr("图像识别热键 {hk} 注册失败：{why}").format(hk=spec, why=str(exc)[:60]),
                ok=False)
            return False
        except Exception as exc:                # noqa: BLE001
            log.warning("图像识别热键异常：%s", exc)
            self._set_hotkey_status("ocr_hotkey", tr("注册失败"), False)
            return False
