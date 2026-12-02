"""扬声器通道与置顶字幕框（pin）"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from tkinter import ttk

from ..i18n import tr, untr
from ..theme import (
    BASE_FONT,
    RoundButton,
    ToggleSwitch,
)
from .common import (
    OVERLAY_THEME_LABELS,
    OVERLAY_THEME_VALUES,
)

log = logging.getLogger("app")


class PinSpeakerMixin:
    """扬声器通道与置顶字幕框（pin）（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    def _build_speaker_section(self, parent) -> None:
        body = self._section(
            parent, "扬声器通道",
            "采集电脑正在播放的声音（游戏对白、别人在语音里说的话），识别结果只显示在"
            "屏幕左上角那个固定窗口里，不进 VRChat 气泡。它跟着系统默认播放设备走，"
            "不需要装虚拟声卡。这条通道和麦克风走**同一套**实时字幕配置（重识别间隔、"
            "单句窗口、定稿静音三处设置共用），窗口只显示已经确定的部分，一句定稿就"
            "送进翻译，同时继续听下一句；关掉识别页的「实时字幕」会退回整段识别。")
        self.speaker_card = body.master
        self._check(body, 0, "speaker_enabled", "启用扬声器识别")
        self._field(body, 1, "采集设备")
        device_row = ttk.Frame(body, style="Card.TFrame")
        device_row.grid(row=1, column=1, sticky="we", pady=3)
        self.speaker_device_var = tk.StringVar()
        self.speaker_device_combo = ttk.Combobox(
            device_row, textvariable=self.speaker_device_var, state="readonly", width=42)
        self.speaker_device_combo.pack(side="left")
        self.speaker_device_combo.bind("<<ComboboxSelected>>",
                                       lambda _e: self._on_speaker_device_change())
        RoundButton(device_row, tr("刷新"), self._refresh_speaker_device, self.palette,
                    kind="ghost", width=72, height=26, font=(BASE_FONT, 9),
                    bg=self.palette.surface).pack(side="left", padx=(10, 0))
        self.speaker_device_label = ttk.Label(device_row, text="", style="CardHint.TLabel")
        self.speaker_device_label.pack(side="left", padx=(10, 0))
        self._lang_combo_row(body, 2, "源语言 → 目标语言", "speaker_source_var",
                             "speaker_target_var", allow_auto=True)
        self._field(body, 3, "句界静音 ms")
        self._spin(body, 3, "speaker_vad_silence_ms", 200, 2000, 50)
        self._check(body, 4, "speaker_pin", "显示窗口（可拖到任意位置，下次打开回到原位）")
        self._build_pin_style_rows(body, 5)
        self._hint(body, 13, "触发热键在「关于」页配置。采集走 WASAPI 回环，跟随系统默认播放设备，"
                            "所以不提供驱动选择：拔耳机或换默认设备时会提示重连。源语言选「自动」"
                            "由识别模型判断对方说的是什么语言，目标语言才是翻成什么语言（通常与麦克风相反）。")

    def _build_pin_style_rows(self, body, start_row: int) -> None:
        """扬声器窗口的显示配置：字号 / 行高 / 不透明度 / 历史条数 / 配色 / 两个开关。

        窗口右上角那个齿轮改的就是这几项，两处共用同一批设置字段 —— 在窗口里
        调完，这里跟着动；在这里改，窗口立刻变。
        """
        s = self.settings
        row = start_row

        self._field(body, row, "窗口字号")
        self.pin_font_var = tk.IntVar(value=int(s.speaker_pin_font_size))
        ttk.Spinbox(body, from_=8, to=32, increment=1, width=8,
                    textvariable=self.pin_font_var).grid(
            row=row, column=1, sticky="w", pady=3)

        self._field(body, row + 1, "窗口行高像素")
        self.pin_line_var = tk.IntVar(value=int(s.speaker_pin_line_height))
        ttk.Spinbox(body, from_=12, to=64, increment=2, width=8,
                    textvariable=self.pin_line_var).grid(
            row=row + 1, column=1, sticky="w", pady=3)

        self._field(body, row + 2, "窗口不透明度")
        self.pin_alpha_var = tk.DoubleVar(value=float(s.speaker_pin_opacity))
        ttk.Spinbox(body, from_=0.3, to=1.0, increment=0.02, width=8,
                    textvariable=self.pin_alpha_var).grid(
            row=row + 2, column=1, sticky="w", pady=3)

        self._field(body, row + 3, "窗口历史条数（0=无限）")
        self.pin_hist_var = tk.IntVar(value=int(s.speaker_pin_history_limit))
        ttk.Spinbox(body, from_=0, to=9999, increment=10, width=8,
                    textvariable=self.pin_hist_var).grid(
            row=row + 3, column=1, sticky="w", pady=3)

        self._field(body, row + 4, "窗口配色")
        self.pin_theme_var = tk.StringVar(
            value=tr(OVERLAY_THEME_LABELS.get(s.speaker_pin_theme, "跟随主界面")))
        pin_theme_combo = ttk.Combobox(
            body, textvariable=self.pin_theme_var, state="readonly", width=16,
            values=[tr(OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")])
        pin_theme_combo.grid(row=row + 4, column=1, sticky="w", pady=3)
        pin_theme_combo.bind("<<ComboboxSelected>>",
                             lambda _e: self._on_pin_style_widget_change())

        self.pin_time_var = tk.BooleanVar(value=bool(s.speaker_pin_show_time))
        self.pin_bar_var = tk.BooleanVar(value=bool(s.speaker_pin_show_scrollbar))
        for offset, text, var in ((5, "窗口里显示时间戳", self.pin_time_var),
                                  (6, "窗口里显示滚动条", self.pin_bar_var)):
            ToggleSwitch(body, tr(text), var, self.palette,
                         command=self._on_pin_style_widget_change,
                         bg=self.palette.surface).grid(
                row=row + offset, column=0, columnspan=2, sticky="w", pady=3)

        reset_row = ttk.Frame(body, style="Card.TFrame")
        reset_row.grid(row=row + 7, column=0, columnspan=2, sticky="w", pady=(4, 2))
        RoundButton(reset_row, tr("恢复默认样式与尺寸"), self._reset_pin_style,
                    self.palette, kind="ghost", width=168, height=28,
                    font=(BASE_FONT, 9), bg=self.palette.surface).pack(side="left")

        for var in (self.pin_font_var, self.pin_line_var, self.pin_alpha_var,
                    self.pin_hist_var, self.pin_time_var, self.pin_bar_var):
            var.trace_add("write", lambda *_: self._on_pin_style_widget_change())

    def _refresh_speaker_device(self) -> None:
        """刷新设备候选：默认的 WASAPI 回环排第一，其余回环与混音设备跟在后面。"""
        try:
            from ..audio_loop import default_output_name, list_loopback_devices, list_mix_devices

            default_name = default_output_name()
            devices = list_loopback_devices() + list_mix_devices()
        except Exception as exc:  # noqa: BLE001
            devices, default_name = [], ""
            log.info("探测扬声器设备失败：%s", exc)
        names: list[str] = []
        for device in devices:
            if device.name not in names:
                names.append(device.name)
        combo = getattr(self, "speaker_device_combo", None)
        if combo is None:
            return
        auto_text = tr("（自动：跟随默认播放设备）")
        combo["values"] = [auto_text, *names]
        wanted = (self.settings.speaker_device_name or "").strip()
        if wanted and wanted in names:
            self.speaker_device_var.set(wanted)
        else:
            self.speaker_device_var.set(auto_text)
        label = getattr(self, "speaker_device_label", None)
        if label is not None:
            label.configure(text=(tr("默认输出：{name}").format(name=default_name)
                                  if default_name else ""))

    def _on_speaker_device_change(self) -> None:
        raw = (self.speaker_device_var.get() or "").strip()
        auto_text = tr("（自动：跟随默认播放设备）")
        self.settings.speaker_device_name = "" if raw == auto_text else raw
        self.settings.speaker_device_index = -1
        self._schedule_save()
        try:
            self.status_label.configure(
                text=tr("扬声器设备已切换：{name}").format(name=raw or tr("自动")))
        except Exception:  # noqa: BLE001
            pass

    # ---------- 扬声器通道固定窗口 ----------
    def _init_speaker_pin(self) -> None:
        """左上角固定窗口 + 把它的 append 注册成 speaker/ocr 通道的出口。

        出口回调跑在翻译的发布线程里，Tk 不是线程安全的，所以这里只往事件队列
        塞一条消息，真正的绘制由 `_drain_events` 在主线程做。
        """
        previous = getattr(self, "speaker_pin", None)
        if previous is not None:
            try:
                previous.destroy()          # 主题切换会重建界面，旧窗口必须先收掉
            except Exception:  # noqa: BLE001
                pass
        self.speaker_pin = None
        if not self.settings.speaker_pin:
            return
        try:
            from ..pinbox import PinBox

            self.speaker_pin = PinBox(
                self.root, self.palette, title=tr("扬声器通道"),
                x=int(self.settings.speaker_pin_x), y=int(self.settings.speaker_pin_y),
                on_move=self._on_pin_moved, on_close=self._on_speaker_pin_closed,
                style=self._pin_style(), on_style_change=self._on_pin_style_change)
        except Exception as exc:  # noqa: BLE001
            log.info("创建扬声器通道固定窗口失败：%s", exc)
            self.speaker_pin = None
            return
        try:
            self.engine.router.register("speaker", self._on_pin_text)
        except Exception as exc:  # noqa: BLE001
            log.info("注册固定窗口出口失败：%s", exc)
        try:
            active = bool(self.engine.speaker_active())
        except Exception:  # noqa: BLE001
            active = False
        try:
            self.speaker_pin.set_status(tr("识别中") if active else tr("已暂停"))
        except Exception:  # noqa: BLE001
            pass

    def _show_ocr_pin(self, box) -> None:
        """在选区旁边开一个**全新的**小窗，显示这一次识别出来的原文 / 译文。

        无状态、一次性：每次框选都把上一个窗口整个销毁再新建（不复用、不清空
        重用），并换一个新的令牌 —— 上一次还没回来的译文带着旧令牌，到了也会
        被丢掉，不会混进这一次的窗口。没有时间戳，也不落盘任何样式 / 位置。
        位置取选区左下角；快贴到屏幕底部时改放到选区上方。
        """
        if not box:
            return
        over_left, over_top, over_right, over_bottom = (int(v) for v in box)
        try:
            from ..screen import virtual_screen

            _, _, _, height = virtual_screen()
        except Exception:  # noqa: BLE001
            height = 1080
        y = over_bottom + 6
        if y + 200 > height:
            y = max(0, over_top - 200)
        pin_width = max(320, min(720, over_right - over_left))
        self._ocr_token = int(getattr(self, "_ocr_token", 0)) + 1
        old, self.ocr_pin = self.ocr_pin, None
        if old is not None:
            try:
                old.destroy()
            except Exception:                   # noqa: BLE001
                pass
        try:
            from ..pinbox import PinBox

            self.ocr_pin = PinBox(self.root, self.palette, title=tr("图像识别"),
                                  x=over_left, y=y, lines=4, width=pin_width,
                                  show_time=False, stateless=True,
                                  placeholder=tr("正在识别这一块…"),
                                  on_close=self._on_ocr_pin_closed)
            # register 对同一个回调是幂等的；关窗时会注销
            self.engine.router.register("ocr", self._on_ocr_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("创建图像识别窗口失败：%s", exc)
            self.ocr_pin = None

    def _on_ocr_pin_text(self, text: str, meta: dict | None = None) -> None:
        self.events.put(("ocr_pin_append", {"text": text, "meta": dict(meta or {})}))

    def _on_ocr_pin_closed(self) -> None:
        """点了图像识别小窗的 ×：只关这个窗口，识别本身继续跑。

        识别是「启用图像文字识别」那个开关的事，关窗不等于停识别：窗口关掉之后
        文字只写日志，再按快捷键框一次会重新建窗并继续显示。
        """
        pin, self.ocr_pin = getattr(self, "ocr_pin", None), None
        if pin is not None:
            try:
                pin.destroy()
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.engine.router.unregister("ocr", self._on_ocr_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("注销图像识别出口失败：%s", exc)
        self._refresh_ocr_labels()
        self._flash_status(tr("图像识别窗口已关闭；再按快捷键可以重新框一次"))

    def _on_speaker_pin_closed(self) -> None:
        """点了扬声器通道小窗的 ×：窗口收掉，并且把扬声器识别整条通道关掉。"""
        pin, self.speaker_pin = getattr(self, "speaker_pin", None), None
        if pin is not None:
            try:
                pin.destroy()
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.engine.router.unregister("speaker", self._on_pin_text)
        except Exception as exc:                # noqa: BLE001
            log.info("注销扬声器通道出口失败：%s", exc)
        self.settings.speaker_pin = False
        self.settings.speaker_enabled = False
        for key in ("speaker_pin", "speaker_enabled"):
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(False)
                except Exception:               # noqa: BLE001
                    pass
        self._set_speaker_channel(False)        # 点叉 = 把扬声器识别整条通道关掉
        self._schedule_save()
        try:
            self.status_label.configure(
                text=tr("扬声器窗口已关闭，扬声器识别已停止"))
        except Exception:                       # noqa: BLE001
            pass

    def _on_pin_text(self, text: str, meta: dict | None = None) -> None:
        # 时间戳跟着一起递：窗口里要显示 HH:MM:SS，靠出口这一层的 meta 传
        payload = {"text": text, "meta": dict(meta or {})}
        payload["meta"].setdefault("ts", time.time())
        self.events.put(("pin_append", payload))

    def _apply_pin_visibility(self) -> None:
        """勾选框一变就生效：取消勾选立刻隐藏，重新勾选回到上次的位置。"""
        var = self.vars.get("speaker_pin")
        want = bool(var.get()) if var is not None else bool(self.settings.speaker_pin)
        self.settings.speaker_pin = want    # 先同步设置：_init_speaker_pin 会先看这个开关
        pin = getattr(self, "speaker_pin", None)
        if want:
            if pin is None:
                self._init_speaker_pin()          # 重建时按设置里的坐标摆放
            else:
                pin.show()
        elif pin is not None:
            pin.hide()

    # ---------- 扬声器窗口的显示配置 ----------
    def _pin_style(self):
        """设置 → `PinStyle`。窗口、齿轮菜单、设置页读的是同一份。"""
        from ..pinbox import PinStyle

        s = self.settings
        return PinStyle(
            font_size=int(s.speaker_pin_font_size),
            line_height=int(s.speaker_pin_line_height),
            opacity=float(s.speaker_pin_opacity),
            show_time=bool(s.speaker_pin_show_time),
            show_scrollbar=bool(s.speaker_pin_show_scrollbar),
            theme=str(s.speaker_pin_theme),
            history_limit=int(s.speaker_pin_history_limit),
            width=int(s.speaker_pin_width),
            height=int(s.speaker_pin_height),
        )

    def _apply_pin_style(self) -> None:
        """把设置里的样式灌给窗口（字号、行高、透明度、配色、滚动条……）。"""
        pin = getattr(self, "speaker_pin", None)
        if pin is None:
            return
        try:
            pin.apply_style(self._pin_style())
        except Exception as exc:                # noqa: BLE001
            log.info("应用扬声器窗口样式失败：%s", exc)

    def _on_pin_style_change(self, style) -> None:
        """窗口那边改了（齿轮菜单 / 拖边框）：写回设置，并回填设置页那几项。"""
        s = self.settings
        s.speaker_pin_font_size = int(style.font_size)
        s.speaker_pin_line_height = int(style.line_height)
        s.speaker_pin_opacity = float(style.opacity)
        s.speaker_pin_show_time = bool(style.show_time)
        s.speaker_pin_show_scrollbar = bool(style.show_scrollbar)
        s.speaker_pin_theme = str(style.theme)
        s.speaker_pin_history_limit = int(style.history_limit)
        s.speaker_pin_width = int(style.width)
        s.speaker_pin_height = int(style.height)
        self._sync_pin_style_widgets()
        self._schedule_save()

    def _sync_pin_style_widgets(self) -> None:
        """设置页上的那几个控件跟着窗口走（齿轮改完不用再来设置页改一遍）。"""
        s = self.settings
        pairs = (
            ("pin_font_var", s.speaker_pin_font_size),
            ("pin_line_var", s.speaker_pin_line_height),
            ("pin_alpha_var", s.speaker_pin_opacity),
            ("pin_hist_var", s.speaker_pin_history_limit),
            ("pin_time_var", s.speaker_pin_show_time),
            ("pin_bar_var", s.speaker_pin_show_scrollbar),
        )
        for name, value in pairs:
            var = getattr(self, name, None)
            if var is None:
                continue
            try:
                var.set(value)
            except (tk.TclError, ValueError):
                pass
        theme_var = getattr(self, "pin_theme_var", None)
        if theme_var is not None:
            try:
                theme_var.set(tr(OVERLAY_THEME_LABELS.get(
                    s.speaker_pin_theme, "跟随主界面")))
            except tk.TclError:
                pass

    def _on_pin_style_widget_change(self) -> None:
        """设置页动了那几项：立刻作用到窗口（不用等下一次保存）。"""
        s = self.settings
        for name, attr, cast in (
                ("pin_font_var", "speaker_pin_font_size", int),
                ("pin_line_var", "speaker_pin_line_height", int),
                ("pin_alpha_var", "speaker_pin_opacity", float),
                ("pin_hist_var", "speaker_pin_history_limit", int),
                ("pin_time_var", "speaker_pin_show_time", bool),
                ("pin_bar_var", "speaker_pin_show_scrollbar", bool)):
            var = getattr(self, name, None)
            if var is None:
                continue
            try:
                setattr(s, attr, cast(var.get()))
            except (tk.TclError, TypeError, ValueError):
                continue
        theme_var = getattr(self, "pin_theme_var", None)
        if theme_var is not None:
            try:
                s.speaker_pin_theme = OVERLAY_THEME_VALUES.get(
                    untr(theme_var.get()), s.speaker_pin_theme)
            except tk.TclError:
                pass
        s.normalize()
        self._apply_pin_style()
        self._schedule_save()

    def _reset_pin_style(self) -> None:
        """恢复默认样式，尺寸一起重置回「宽 520 × 约十行」。"""
        from ..pinbox import PinStyle, default_size

        width, height = default_size()
        fresh = PinStyle()
        s = self.settings
        s.speaker_pin_font_size = fresh.font_size
        s.speaker_pin_line_height = fresh.line_height
        s.speaker_pin_opacity = fresh.opacity
        s.speaker_pin_show_time = fresh.show_time
        s.speaker_pin_show_scrollbar = fresh.show_scrollbar
        s.speaker_pin_theme = fresh.theme
        s.speaker_pin_history_limit = fresh.history_limit
        s.speaker_pin_width = width
        s.speaker_pin_height = height
        self._sync_pin_style_widgets()
        pin = getattr(self, "speaker_pin", None)
        if pin is not None:
            try:
                pin.apply_style(self._pin_style())
                pin.apply_geometry(width, height)
            except Exception as exc:            # noqa: BLE001
                log.info("恢复窗口默认样式失败：%s", exc)
        self._schedule_save()
        self._flash_status(tr("扬声器窗口已恢复默认样式与尺寸"))

    def _on_pin_moved(self, x: int, y: int) -> None:
        self.settings.speaker_pin_x = int(x)
        self.settings.speaker_pin_y = int(y)
        self._schedule_save()

    def _toggle_speaker(self) -> None:
        """扬声器热键 = 这条通道的开关（在后台线程里跑，别卡 UI）。

        第一次按：把固定窗口叫出来（没有就建）并开始采集；
        再按一次：只停识别，**窗口留着**（标题写「已暂停」）—— 窗口一收掉，
        上一次听到的那几句也跟着没了，而用户想要的只是「先别听了」；
        之后每按一次就在这两个状态之间切。
        """
        try:
            active = bool(self.engine.speaker_active())
        except Exception:                    # noqa: BLE001
            active = False
        if active:
            try:
                result = self.engine.end_speaker()
            except Exception as exc:        # noqa: BLE001 - 失败要回显，不能吞
                self.events.put(("error", {"message": f"扬声器切换失败：{exc}"}))
                return
            if not result.get("ok", True):
                self.events.put(("error",
                                 {"message": result.get("error") or "扬声器切换失败"}))
                return
            self.events.put(("speaker_state", {"on": False}))
            return
        # 开始听：窗口先摆出来，用户第一下就能看见「哦，是这个窗口在显示」
        self.events.put(("speaker_pin_open", {}))
        try:
            result = self.engine.begin_speaker()
        except Exception as exc:            # noqa: BLE001
            self.events.put(("error", {"message": f"扬声器切换失败：{exc}"}))
            return
        if not result.get("ok", True):
            self.events.put(("error", {"message": result.get("error") or "扬声器启动失败"}))
            self.events.put(("speaker_state", {"on": False}))
            return
        self.events.put(("speaker_state", {"on": True}))

    def _open_speaker_pin(self) -> None:
        """把扬声器固定窗口叫出来（没有就建，有就显示）。主线程里调用。"""
        self.settings.speaker_pin = True
        var = self.vars.get("speaker_pin")
        if var is not None:
            try:
                var.set(True)
            except tk.TclError:
                pass
        self._apply_pin_visibility()
        self._schedule_save()

    def _set_speaker_listening_ui(self, on: bool) -> None:
        """热键开关的状态回填到界面：开关、窗口标题、状态栏。

        关掉的时候窗口留着，只是标题写「已暂停」：这样「停下」和「关窗」是两件
        不同的事，用户不必为了暂停去关窗，也不必为了继续重新框一次。
        """
        self.settings.speaker_enabled = bool(on)
        var = self.vars.get("speaker_enabled")
        if var is not None:
            try:
                var.set(bool(on))
            except tk.TclError:
                pass
        pin = getattr(self, "speaker_pin", None)
        if pin is not None:
            try:
                pin.set_status(tr("识别中") if on else tr("已暂停"))
                if not on:
                    pin.drop_caption()      # 停止时不留下半句「正在确定」的行
            except Exception:               # noqa: BLE001
                pass
        self._flash_status(
            tr("扬声器识别已开始（窗口已打开）") if on
            else tr("扬声器识别已暂停，窗口保留；再按一次继续"))
        self._schedule_save()
