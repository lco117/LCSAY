"""桌面应用（tkinter）：设置 + 控制 + 实时字幕 + 译文历史。

只有一个窗口 + 一条底部悬浮条（OverlayBar 是主窗口的 Toplevel）。
线程模型很朴素：引擎在别的线程干活，把事件塞进 queue；主线程每 80 ms 排空队列、
刷新界面。tkinter 不是线程安全的，所有控件操作都发生在主线程。
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox

from . import APP_TITLE, __version__, secrets
from .app_parts.common import (  # noqa: F401  (部分名字只为兼容 `from lcsay.app import ...`)
    _OVERLAY_HOLD_S,
    BACKEND_LABELS,
    BACKEND_VALUES,
    CHANNEL_LABELS,
    CHANNEL_ROWS,
    CLIP_MODE_LABELS,
    CLIP_MODE_VALUES,
    CSV_COLUMNS,
    ENGINE_VALUES,
    HELP_TIPS,
    HOTKEY_DEFAULTS,
    HOTKEY_ROWS,
    LOG_TAIL_LINES,
    MODE_LABELS,
    MODE_VALUES,
    MODEL_MIRROR_NAMES,
    NL,
    OCR_CLIP_LABELS,
    OCR_CLIP_VALUES,
    OVERLAY_SIZE_LABELS,
    OVERLAY_SIZE_VALUES,
    OVERLAY_THEME_LABELS,
    OVERLAY_THEME_VALUES,
    PASTE_WHEN_LABELS,
    PASTE_WHEN_VALUES,
    POLL_MS,
    SAVE_DEBOUNCE_MS,
    SEP_LABELS,
    SEP_ORDER,
    SEP_VALUES,
    STATUS_COLORS,
    STATUS_ERROR_WORDS,
    STATUS_WARN_WORDS,
    TAB,
    TIP_LINGER_MS,
    StatusLabel,
    _chatbox_badge,
    _clock,
    _mix,
    _row_detail,
    _row_matches,
    _rows_to_csv,
    _rows_to_srt,
    _srt_stamp,
    _TrLabel,
    button_label,
    status_text,
)
from .app_parts.engine_loop import EngineLoopMixin
from .app_parts.form_widgets import FormWidgetsMixin
from .app_parts.hotkeys import HotkeyMixin
from .app_parts.hotwords import HotwordMixin
from .app_parts.layout import LayoutMixin
from .app_parts.local_mt import LocalMtMixin
from .app_parts.log_page import LogMixin
from .app_parts.model_load import ModelMixin
from .app_parts.ocr_panel import OcrMixin
from .app_parts.pin_speaker import PinSpeakerMixin
from .app_parts.settings_io import SettingsIoMixin
from .app_parts.settings_pages import SettingsPagesMixin
from .app_parts.stats_pages import StatsMixin
from .app_parts.table_export import TableMixin
from .app_parts.translate_tab import TranslateTabMixin
from .app_parts.tray_window import TrayMixin
from .app_parts.update_flow import UpdateMixin
from .app_parts.wizard_flow import WizardMixin
from .chrome import WindowChrome
from .engine import Engine
from .hotkey import (
    HotkeyListener,
)
from .i18n import set_language, tr
from .logsetup import setup_logging
from .models import ModelDownloader, model_status
from .overlay import OverlayBar
from .paths import asset_path
from .settings import (
    Settings,
    refresh_languages,
)
from .theme import (
    BASE_FONT,
    RoundButton,
    palette_for,
    ui_scaling,
)
from .update import DownloadProgress, ReleaseNote, Updater
from .update_ui import ChangelogDialog

log = logging.getLogger("app")












class LCSAYApp(
    UpdateMixin,
    OcrMixin,
    PinSpeakerMixin,
    LocalMtMixin,
    HotwordMixin,
    HotkeyMixin,
    TableMixin,
    ModelMixin,
    StatsMixin,
    TrayMixin,
    WizardMixin,
    LogMixin,
    TranslateTabMixin,
    FormWidgetsMixin,
    SettingsPagesMixin,
    SettingsIoMixin,
    EngineLoopMixin,
    LayoutMixin,
):
    def __init__(self, root: tk.Tk, settings: Settings | None = None) -> None:
        self.root = root
        self.settings = settings or Settings.load()
        set_language(self.settings.ui_lang)   # 建界面前先定语言
        refresh_languages(self.settings.custom_langs)   # 内置 + 自定义语言表
        try:
            from .fonts import describe

            log.info("界面字体：%s", describe())
        except Exception:  # noqa: BLE001
            pass
        self.events: queue.Queue = queue.Queue()
        self._secret_warned = False
        secrets.set_failure_handler(lambda why: self.events.put(("secret_error", {"why": why})))
        self.engine = Engine(lambda: self.settings, on_event=self._on_engine_event)
        self.downloader = ModelDownloader(on_progress=lambda d: self.events.put(("model", d)))
        # 自更新：查 GitHub Release（私有仓库要只读 token），左下角提示卡一键装
        self.updater = Updater(lambda: self.settings)
        self.update_info = None
        self.update_progress = DownloadProgress()
        self.update_cancel = threading.Event()
        self.update_busy = False
        self.update_notes: list[ReleaseNote] | None = None   # None = 还在取
        self.update_notes_tag = ""
        self._changelog: ChangelogDialog | None = None
        self._model_loading = False
        self.hotkey: HotkeyListener | None = None
        self.speaker_hotkey: HotkeyListener | None = None
        self.ocr_hotkey: HotkeyListener | None = None
        self.speaker_pin = None
        self.ocr_pin = None
        self._ocr_token = 0              # 每次框选 +1：迟到的旧结果靠它丢弃
        self._save_job = None
        self._closing = False
        self.vars: dict[str, tk.Variable] = {}
        self.widgets: dict[str, tk.Widget] = {}
        self.pairs: list[dict] = []
        # 「?」说明气泡：同一时刻只有一个；点别处/切页/换主题都收掉
        self.tray = None
        self.wizard = None
        self._tip_frame: tk.Frame | None = None
        self._tip_anchor = None
        self._tip_job = None
        self._dialog_inputs: list[str] = []

        self.palette = palette_for(self.settings.theme)
        self._toast_visible = False
        self._overlay_idle_since = None

        self.root.title(f"{tr(APP_TITLE)} v{__version__}")
        self._icon_image = self._load_window_icon()
        self.root.minsize(1000, 760)
        # 居中：overrideredirect 的窗口不会自己居中，不显式给坐标就落在左上角
        from .chrome import work_area

        _wx, _wy, _ww, _wh = work_area(self.root)
        _w, _h = min(1120, max(800, _ww - 80)), min(880, max(600, _wh - 80))
        self.root.geometry(f"{_w}x{_h}+{_wx + (_ww - _w) // 2}+{_wy + (_wh - _h) // 2}")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_click)
        # tkinter 默认把回调里的异常打到 stderr —— 打包成窗口程序后 stderr 是空的，
        # 出错就等于凭空消失。挂进日志至少能查。
        self.root.report_callback_exception = self._on_callback_error
        try:                      # 高分屏下别糊
            self.root.tk.call("tk", "scaling", ui_scaling(self.root.winfo_fpixels("1i")))
        except tk.TclError:
            pass

        # 自绘窗口栏：先建，pack 顺序保证它永远在最上面
        self.chrome = WindowChrome(
            self.root, self.palette, f"{tr(APP_TITLE)} v{__version__}",
            on_close=self._on_close_click)

        from .overlay_ui import OverlayHost

        self.host = OverlayHost(self)
        try:      # 切到别的窗口时收掉展开的下拉列表（否则切回来会闪一下）
            self.chrome.host.on_deactivate = self._mark_deactivated
        except Exception:                       # noqa: BLE001
            pass
        self.root.bind("<MouseWheel>", self._on_wheel, add="+")
        # 问号气泡画在窗口里，所以「点别处就收掉」得自己挂：全局点击一次判断
        self.root.bind_all("<Button-1>", self._on_global_click, add="+")

        self.overlay = OverlayBar(
            self.root, self._overlay_palette(), self.settings.overlay_size,
            self.settings.overlay_opacity, self.settings.overlay_gap,
            on_open_settings=self._open_settings_from_overlay,
            on_disable=self._disable_overlay_from_menu)
        self._build_styles()
        self._build_layout()
        self._init_speaker_pin()
        self._load_into_widgets()
        chrome = getattr(self, "chrome", None)
        if chrome is not None:
            chrome.apply_palette(self.palette)
            chrome.set_title(f"{tr(APP_TITLE)} v{__version__}")
        self._register_all_hotkeys()
        self.root.after(POLL_MS, self._tick)
        self.root.after(900, self._after_start_checks)
        self.root.after(500, self._auto_load_model)
        self.root.after(400, self._start_tray)
        self.root.after(6000, self._schedule_update_check)

    def _asset_image(self, name: str) -> tk.PhotoImage | None:
        """读一张随包 PNG（Tk 只认 GIF/PNG）。读不到就返回 None，按钮退化成纯文字。"""
        try:
            path = asset_path(name)
            if not path.is_file():
                return None
            return tk.PhotoImage(file=str(path))
        except Exception as exc:                # noqa: BLE001
            log.info("图标 %s 加载失败：%s", name, exc)
            return None

    def _on_callback_error(self, exc_type, exc_value, exc_tb) -> None:
        """Tk 回调里没接住的异常：写日志（窗口程序没有 stderr 可看）。"""
        log.error("界面回调异常：%s", exc_value,
                  exc_info=(exc_type, exc_value, exc_tb))

    def _load_window_icon(self) -> tk.PhotoImage | None:
        """任务栏 / Alt+Tab 的窗口图标，和顶栏那张是同一张图。

        成品 exe 的图标由 PyInstaller 打进可执行文件，源码直跑时没有，
        所以这里补一次 iconphoto。返回值必须留在实例上：Tk 的图片不参与
        Python 的引用计数，局部变量一回收窗口图标就变空白。
        """
        try:
            path = asset_path("lcsay.png")
            if not path.is_file():
                return None
            image = tk.PhotoImage(file=str(path))
            self.root.iconphoto(True, image)
            return image
        except Exception as exc:                # noqa: BLE001
            log.info("窗口图标加载失败：%s", exc)
            return None

    # ---------- 悬浮条样式 ----------
    def _overlay_palette(self):
        mode = (self.settings.overlay_theme or "auto").lower()
        return self.palette if mode == "auto" else palette_for(mode)

    def _apply_overlay_style(self) -> None:
        """把 尺寸/主题/透明度/间距 灌给悬浮条（改了配置立刻生效）。"""
        self.overlay.configure_style(
            palette=self._overlay_palette(),
            size=self.settings.overlay_size,
            opacity=self.settings.overlay_opacity,
            gap=self.settings.overlay_gap,
        )

    # ---------- 悬浮条右键菜单 ----------

    def _open_settings_from_overlay(self) -> None:
        """右键菜单「打开设置」：主窗口叫到前面并切到「输出」页（开关在那儿）。"""
        try:
            self.root.deiconify()
            self.root.lift()
            self._switch_tab(5)
            self.root.focus_force()
        except tk.TclError:
            pass

    def _disable_overlay_from_menu(self) -> None:
        """右键菜单「关闭悬浮栏」：只改显示开关，其余链路一概不动。"""
        self.settings.overlay_enabled = False
        var = getattr(self, "vars", {}).get("overlay_enabled")
        if var is not None:
            var.set(False)
        self._schedule_save()
        try:
            self.status_label.configure(text="悬浮条已关闭（「输出」页可重新打开）")
        except tk.TclError:
            pass

    # ---------- 主题 ----------
    def _toggle(self) -> None:
        self.events.put(("toggle", {}))

    # ---------- 其它 ----------
    def _open_osc_guide(self) -> None:
        """输出页那个「开启步骤」按钮：三张实机截图 + 一句一步的说明。

        以前是个模态 Toplevel，切窗口回来会留一个看不见的抓取，主界面点不动；
        现在跟其它浮层一样画在主窗口里。
        """
        try:
            from .osc_guide import OscGuide

            OscGuide(self).show()
        except Exception as exc:  # noqa: BLE001
            log.info("OSC 教程打不开：%s", exc)

    def _ask_styled(self, title: str, message: str, ok_text: str,
                    cancel_text: str | None = None, on_done=None) -> None:
        """两按钮确认框（确定 / 取消），选完调 on_done(True/False)。"""
        options = [(ok_text, True, "primary")]
        if cancel_text:
            options.append((cancel_text, False, "ghost"))
        self._choice_dialog(title, message, options, on_done=on_done)

    def _choice_dialog(self, title: str, message: str,
                       options: list[tuple[str, str, str]],
                       fields: list[tuple[str, str]] | None = None,
                       body: str = "", on_done=None) -> None:
        """自绘多选对话框；选完（或取消）调用 `on_done(value)`。

        **为什么是异步回调，不是阻塞返回**：阻塞只能靠 `root.wait_variable()`，它会
        释放 GIL 进入 Tcl 的嵌套事件循环；这时只要窗口过程（我们的 ctypes 回调）
        进来一次，CPython 就会抛
        `Fatal Python error: PyEval_RestoreThread ... the GIL is released`
        —— 进程当场消失，没有 traceback。实测复现：对话框开着的时候切一下窗口，
        系统发 WM_ACTIVATE 到窗口过程，必崩（用户报的「添加语言时切窗口闪退」）。
        改成回调之后全程跑在普通事件循环里，没有嵌套等待，这个坑就不存在了。

        整个对话框画在主窗口里（`OverlayHost`），不用 Toplevel、不用 grab。
        options 是 (按钮文案, 返回值, kind)，按**从左到右**的顺序给。
        fields 非空时先画若干输入框，填的值放在 self._dialog_inputs 里。
        """
        self._dialog_inputs = []
        entries: list[tk.Entry] = []
        settled = {"done": False}
        palette = self.palette
        wizard = self.wizard

        def finish(value) -> None:
            if settled["done"]:
                return
            settled["done"] = True
            self._dialog_inputs = [entry.get() for entry in entries]
            self.host.close(notify=False)
            # 对话框和向导共用同一层浮层：对话框把向导顶掉了，关掉之后画回来
            if wizard is not None and wizard is self.wizard:
                try:
                    wizard.render()
                except Exception as exc:        # noqa: BLE001
                    log.info("向导重画失败：%s", exc)
            if callable(on_done):
                try:
                    on_done(value)
                except Exception as exc:
                    log.warning("对话框回调失败：%s", exc, exc_info=True)

        def build(card: tk.Frame) -> None:
            tk.Label(card, text=tr(title), bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 13, "bold"), anchor="w").pack(
                fill="x", padx=24, pady=(20, 8))
            tk.Label(card, text=tr(message), bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 10), justify="left", wraplength=540,
                     anchor="w").pack(fill="x", padx=24)
            if body:
                tk.Label(card, text=tr(body), bg=palette.surface, fg=palette.text_dim,
                         font=(BASE_FONT, 9), justify="left", wraplength=520,
                         anchor="w").pack(fill="x", padx=24, pady=(6, 0))
            if fields:
                form = tk.Frame(card, bg=palette.surface)
                form.pack(fill="x", padx=24, pady=(14, 0))
                for index, (label, default) in enumerate(fields):
                    tk.Label(form, text=tr(label), bg=palette.surface,
                             fg=palette.text_dim, font=(BASE_FONT, 10),
                             anchor="w").grid(row=index, column=0, sticky="w",
                                              pady=(0, 4), padx=(0, 12))
                    entry = tk.Entry(form, bg=palette.surface_alt, fg=palette.text,
                                     insertbackground=palette.text, relief="flat",
                                     bd=0, highlightthickness=1,
                                     highlightbackground=palette.border,
                                     font=(BASE_FONT, 10), width=26)
                    entry.insert(0, default)
                    entry.grid(row=index, column=1, sticky="we", pady=(0, 4))
                    entries.append(entry)
                form.columnconfigure(1, weight=1)
                if entries:
                    card.after(60, lambda: self._focus_entry(entries[0]))
            buttons = tk.Frame(card, bg=palette.surface)
            buttons.pack(fill="x", padx=24, pady=(18, 18))
            # side="right" 从右往左堆，所以倒着装 —— 传进来的顺序就是屏幕上的顺序
            for label, value, kind in reversed(options):
                font = (BASE_FONT, 10, "bold") if kind == "primary" else (BASE_FONT, 10)
                # 按钮宽度跟着文字走：英文比中文长得多，固定宽度会把字挤出去
                try:
                    text_width = tkfont.Font(font=font).measure(tr(label))
                except Exception:               # noqa: BLE001
                    text_width = len(label) * 10
                width = max(128 if kind == "primary" else 112, text_width + 40)
                RoundButton(buttons, tr(label), lambda v=value: finish(v), palette,
                            kind=kind, width=width, height=34, font=font,
                            bg=palette.surface).pack(side="right", padx=(8, 0))

        self.host.show(build, width=600, anchor="center", dim=True,
                       escape=lambda: finish(None),
                       enter=(lambda: finish(options[0][1])) if options else None,
                       on_close=lambda: finish(None))

    @staticmethod
    def _focus_entry(entry: tk.Entry) -> None:
        try:
            entry.focus_set()
            entry.icursor("end")
        except tk.TclError:
            pass

    # ---------- 首次运行向导 ----------
    def _after_start_checks(self) -> None:
        """启动后的「先问什么」顺序：没走过向导就先走向导，再问模型。"""
        self._report_last_update_failure()
        if not self.settings.wizard_done:
            self.start_wizard()
        else:
            self._first_run_check()
        # 上次退出时图像识别是开着的就接着跑：开关开着、引擎却没跑，
        # 状态行会一直写「未运行」，看着像坏了。
        # 图像识别是一次性的：启动时不恢复任何常驻进程，也不开窗。
        # 本地翻译模型开着但服务没起：译文一定出不来。提前说清楚，
        # 别让用户对着一个空窗口猜是识别坏了还是翻译坏了。
        if self.settings.mt_local_enabled:
            try:
                service = self.engine.local_status().get("service") or {}
                running = bool(service.get("running"))
            except Exception:                   # noqa: BLE001
                running = False
            if not running:
                self._flash_status(tr("本地翻译模型还没加载：到「翻译」页点「加载模型」；在那之前窗口里只显示识别到的原文"))

    def _report_last_update_failure(self) -> None:
        """替换脚本在程序之外跑，失败时用户只会看到「怎么还是旧版本」：这里把原因说出来。"""
        from .update import consume_update_result

        result = consume_update_result()
        if not result or result.get("ok", True):
            return
        reason = str(result.get("message") or "未知原因")
        self._ask_styled("上次更新没有完成",
                         tr("上次更新没有完成，原因：{reason}", reason=reason),
                         "知道了")

    def _first_run_check(self) -> None:
        """没有模型就问一次要不要现在下。

        注意是**回调式**：`_ask_styled` 没有返回值（见 `_choice_dialog` 里那段
        「阻塞等待会撞 GIL，进程当场消失」的说明），所以点「现在下载」之后的动作
        必须写进 `on_done`。以前这里写成 `if self._ask_styled(...)`，回调永远拿不到
        True —— 对话框点下去毫无反应，就是这么来的。
        """
        if model_status()["present"]:
            return

        def after(ok) -> None:
            if not ok:
                return
            self._switch_tab(self._tab_index(tr("语音识别")))
            self._start_download()

        self._ask_styled(
            "需要下载识别模型",
            "首次运行需要下载 Qwen3-ASR 模型（约 811 MiB，支持断点续传）。" + chr(10) +
            "下载完就能开始说话，也可以稍后到「模型与关于」页自己点下载。",
            "现在下载", "稍后", on_done=after,
        )

    def _open(self, path: Path) -> None:
        try:
            import os

            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            messagebox.showinfo(tr("打开失败"), tr(str(exc)))

    def quit(self) -> None:
        """真正退出：托盘菜单、关闭对话框、向导都会走到这里。

        为什么销毁要排到 after(0)：菜单项的命令是在 `tk_popup` 的全局 grab 里跑
        的，在 grab 还活着的时候销毁根窗口，Tk 会卡在菜单那层嵌套事件循环里不再
        返回 —— 现象就是「点退出没反应，进程还在」。所以这里先把能干的活干完
        （停托盘、存盘），把销毁挪到下一轮事件循环，那时 grab 已经释放。

        另外挂一条 4 秒看门狗：真卡住了也把进程打死，绝不留一个没有窗口的僵尸。
        """
        if self._closing:
            return
        self._closing = True
        watchdog = threading.Timer(4.0, lambda: os._exit(0))
        watchdog.daemon = True
        watchdog.start()
        try:
            self._hide_tip()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.tray is not None:
                self.tray.stop()      # 托盘线程要自己退出，否则进程退不干净
                self.tray = None
        except Exception:  # noqa: BLE001
            pass
        # 托盘菜单是 Win32 原生菜单，动作通过队列回到主线程，此时不在任何 Tk 嵌套
        # 循环里 —— 可以就地收尾。以前要绕 after(0) 是因为动作跑在 tk_popup 的
        # 全局 grab 里，那正是「点退出没反应」的来源。
        self._shutdown_engine()

    def _shutdown_engine(self) -> None:
        try:
            if self.hotkey is not None:
                self.hotkey.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._save()              # 必须在控件还活着的时候收配置
        except Exception:  # noqa: BLE001
            pass
        try:
            self.overlay.destroy()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.engine.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            from .fonts import unregister

            unregister()          # 撤销进程内的字体私有注册
        except Exception:  # noqa: BLE001
            pass
        try:
            chrome = getattr(self, "chrome", None)
            if chrome is not None:
                chrome.destroy()  # 恢复原始窗口过程，别把 ctypes 回调留到收尾
        except Exception:  # noqa: BLE001
            pass
        for step in (self.root.quit, self.root.destroy):
            try:
                step()
            except Exception:  # noqa: BLE001
                pass
        try:
            logging.shutdown()        # 日志落盘，再走人
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)








def main(argv: list[str] | None = None) -> int:
    setup_logging("INFO")
    root = tk.Tk()
    try:
        # 实例不在这里留引用：tkinter 的 after / command 会持有绑定方法，
        # 主窗口存活期间它不会被回收。
        LCSAYApp(root)
    except Exception:
        log.exception("界面启动失败")
        messagebox.showerror(tr("LCSAY 启动失败"), traceback.format_exc())
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
