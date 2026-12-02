"""桌面应用（tkinter）：设置 + 控制 + 实时字幕 + 译文历史。

只有一个窗口 + 一条底部悬浮条（OverlayBar 是主窗口的 Toplevel）。
线程模型很朴素：引擎在别的线程干活，把事件塞进 queue；主线程每 80 ms 排空队列、
刷新界面。tkinter 不是线程安全的，所有控件操作都发生在主线程。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from . import APP_TITLE, __version__
from .audio import list_devices
from .chrome import WindowChrome
from .engine import PHASE_RECORDING, Engine, EngineError
from .hotkey import (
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
from .i18n import LANGUAGES as UI_LANGUAGES
from .i18n import apply_to_tree, current_language, language_label, set_language, tr, untr
from .logsetup import setup_logging
from .models import ModelDownloader, model_status
from .outputs import set_clipboard
from .overlay import OverlayBar
from .paths import asset_path, data_dir, history_path, logs_dir, models_dir
from .settings import (
    ENGINE_INDEX,
    ENGINE_LOCAL,
    ENGINE_PRESETS,
    HOTWORD_EXAMPLE,
    HOTWORD_MAX,
    HOTWORD_WARN,
    ISO_LANGS,
    LANG_LABELS,
    LOCAL_QUANTS,
    Settings,
    parse_hotwords,
    refresh_languages,
)
from .theme import (
    BASE_FONT,
    IconButton,
    LevelBar,
    RoundButton,
    SegmentedTabs,
    StatusPill,
    ToggleSwitch,
    apply_style,
    palette_for,
)
from .update import DownloadProgress, ReleaseNote, UpdateError, Updater, is_due, save_state
from .update_ui import ChangelogDialog, ProgressBar, plain_summary

log = logging.getLogger("app")

POLL_MS = 80
#: 悬浮条在一句话结束后多留多久（秒）：短句连读时避免反复 withdraw/deiconify
_OVERLAY_HOLD_S = 0.3
SAVE_DEBOUNCE_MS = 600
#: 「?」气泡自己消失的时间：够读完一段说明，又不至于一直挡着
TIP_LINGER_MS = 20000
#: 日志页只渲染最后这么多行：lcsay.log 上限 2 MB × 4 个归档，全塞进 Text 会卡
LOG_TAIL_LINES = 2000

#: 三个热键：配置统一在「关于」页，顺序就是这里的顺序
HOTKEY_ROWS = (
    ("hotkey", "说话热键（麦克风）"),
    ("speaker_hotkey", "扬声器热键"),
    ("ocr_hotkey", "图像识别框选热键"),
)
#: 清空或填错时的兜底值
HOTKEY_DEFAULTS = {
    "hotkey": "shift+alt+t",
    "speaker_hotkey": "shift+alt+r",
    "ocr_hotkey": "shift+alt+g",
}


def _clock(ts) -> str:
    """时间戳 -> HH:MM:SS。"""
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "—"


#: 控制页「来源」列的显示名。通道是内部键，界面要说人话。
CHANNEL_LABELS = {"mic": "麦克风", "speaker": "扬声器", "ocr": "屏幕"}
#: 分通道统计固定的三行：顺序就是饼图与横条的绘制顺序
CHANNEL_ROWS = (("mic", "麦克风（我说的话）"), ("speaker", "扬声器通道"),
                ("ocr", "屏幕文字"))


def _mix(color_a: str, color_b: str, ratio: float) -> str:
    """两个 #rrggbb 按比例混色（0 → color_a，1 → color_b）。"""
    def parts(color: str):
        color = color.lstrip("#")
        return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))

    a, b = parts(color_a), parts(color_b)
    mixed = tuple(round(x + (y - x) * ratio) for x, y in zip(a, b, strict=True))
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def _chatbox_badge(items) -> str:
    """chatbox 那一列只放摘要，完整报文体在双击展开里看。"""
    n = len(items or [])
    if not n:
        return "—"
    return "1 条" if n == 1 else f"{n} 条（翻页）"


def _row_detail(item: dict) -> str:
    """一行数据的完整视图（展开面板用）：时间、耗时、原文、译文、chatbox 报文。"""
    stt = item.get("stt_ms")
    tr_ms = item.get("translate_ms")
    channel = str(item.get("channel") or "mic")
    out = [f"{_clock(item.get('ts'))}    来源 {CHANNEL_LABELS.get(channel, channel)}"
           f"    STT {int(stt) if stt else '—'} ms"
           f"    翻译 {int(tr_ms) if tr_ms else '—'} ms", ""]
    out.append(f"原文：{item.get('src') or ''}")
    out.append(f"译文：{item.get('dst') or ''}")
    out.append("")
    payloads = item.get("chatbox") or []
    if not payloads:
        out.append("chatbox 报文：无（OSC 关闭，或这一句没发出去）")
    else:
        out.append(f"chatbox 报文（{len(payloads)} 条，一次发送一个 JSON 元素）：")
        for index, payload in enumerate(payloads, 1):
            args = payload.get("args") or []
            text = args[0] if args else ""
            out.append(f"  [{index}] {_clock(payload.get('ts'))}  {len(text)} 字")
            pretty = json.dumps({k: payload.get(k) for k in ("address", "args")},
                                ensure_ascii=False, indent=2)
            out.extend("  " + part for part in pretty.splitlines())
    out.append("")
    out.append("（双击同一行、点右上角 ✕ 或按 Esc 收起）")
    return chr(10).join(out)

#: 「?」气泡的正文。key 就是界面上那一行的中文原文（tr() 之前），
#: 所以查表在翻译之前发生，换界面语言不影响命中。
HELP_TIPS: dict[str, str] = {
    # 只给「名字看不出含义」的项挂问号，一看就懂的（麦克风、主题、日志级别……）不挂。
    # key 是界面上那行的中文原文（tr() 之前），换界面语言不影响命中。
    "驱动": "用哪套音频接口跟麦克风说话。MME 兼容性最好，几乎什么麦克风都能用，"
            "所以默认选它；WASAPI 延迟最低但偶尔列不全设备；WDM-KS 最挑设备。"
            "换驱动之后，下面的麦克风列表会整份换掉。",
    "说话方式": "两种用法。按一下热键开始、再按一下结束，一句话从哪儿到哪儿由你自己切；"
               "或者开常开连续监听，让程序自己判断你什么时候说完，适合长时间连着说。",
    "识别后端": "用 CPU 还是显卡来识别。显卡快很多（约 30 倍实时，字幕跟得上），"
               "但要占大约 800 MB 显存，会和游戏抢显卡；CPU 慢一些（约 4 倍实时），"
               "不占显存，边玩游戏边用更稳。",
    "实时字幕": "边说边出字：一句话还没说完，下面那一行就开始滚动了。"
               "按热键说话和常开连续监听都会显示。它只负责「看着像在实时」，"
               "送去翻译的仍然是整段识别结果 —— 所以字幕可能有错字，最终译文更准。",
    "字幕窗口秒数": "滚动字幕每一轮最多往回看这么长的音频。"
                  "调大：长句不容易被从中间切断，但每轮要解的音频更长、字幕更钝"
                  "（实测 5 秒约 0.25 秒、10 秒约 0.5 秒、20 秒约 1 秒一轮）；"
                  "调小：更跟手，长句容易被切成两截。",
    "字幕重识别间隔 ms（0=自动）": "字幕多久重新解一次。0 = 按后端自动（cpu 900 ms、"
                                 "vulkan 400 ms）。调小更跟手，但更吃 CPU/显存；"
                                 "cpu 后端建议就留 0 —— 它本来就追不上，调小只是白烧 CPU。",
    "单段上限秒": "一段录音最多攒这么长。到点就强制切一刀送去翻译，"
                 "免得一直不停地说、攒出一大坨，译文迟迟不出来。"
                 "调大句子更完整，但每句要等的时间也变长。",
    "单条最短停留秒": "上一条游戏气泡至少停这么久，才发下一条 —— 免得刷屏刷得看不清。"
                     "发得比这更快时，新译文会排队，或者并进上一条往上加。"
                     "嫌气泡翻得太慢就调小，嫌刷得太快就调大。",
    "翻页上限 / 每页秒": "一句译文太长时会被拆成几条气泡轮流显示："
                        "翻页上限是最多分几条（再多就并进最后一条并截断），"
                        "每页秒是每条停留多久再翻到下一页。",
    "句间分隔": "一次发出去好几句时，句子之间怎么接：一句一行、空格隔开，"
               "或者干脆不分行直接接在后面（最省字符，但读起来最挤）。",
    "字幕定稿静音 ms": "一句话之后安静多久，才算这句说完了、可以送去翻译和显示。"
                      "调小出译文更快，但换气时容易把一句话切成两半；"
                      "调大不容易切碎，但每句译文会晚一点出来。",
    "静音判定 ms（连续监听）": "只在常开连续监听时有用：安静多久算一段话结束。"
                              "它决定一整段什么时候收尾，不影响单句什么时候出译文。",
    "翻译引擎": "用哪个翻译服务。Index-Translate 是 B 站公开的免费接口，不用填密钥；"
               "另一个用来接自己的网关、DeepSeek 或者本地跑的 Ollama。"
               "切换会顺带换掉下面的接口地址和模型名。",
    "并发 / 并条句数": "并发是最多同时发几个翻译请求，调大出译文更快，但容易被对方限速；"
                      "并条句数是一条游戏气泡里最多把几句并在一起发。",
    "前文句数": "翻译这一句时，把前面几句一起交给模型看，让它保持人称和用词一致。"
               "0 = 完全不带上文，逐句独立翻；1 = 只带上一条（默认）；"
               "2~3 = 句子短、指代多（他／那个／那里）时更连贯，但每句要多花一点时间。"
               "给太多反而会让它顺着上文继续往下说，所以上限就是 3。",
    "短句并条上限字数": "上一条译文太短时，把下一句接着往上加，省一次气泡刷新。"
                      "填 0 就不合并。",
    "自定义系统提示词（留空用内置）": "给翻译模型的身份说明，留空就用内置那句。"
                                   "写自己的要注意：逐句同传时，这段话里只要出现 json、"
                                   "数组、array 这几个词，程序就会退回极简提示词，"
                                   "免得它把译文包成 JSON。",
    "单条字符上限": "一条游戏气泡最多放多少字符。VRChat 硬限 144，"
                   "默认留 4 个字符给 1/3 这种翻页标记。",
    "源语言 → 目标语言": "左边是你说的话的语言，右边是要翻成的语言。"
                       "内置表只列了翻译端点见过的语种；没有你要的，点右边的"
                       "「添加语言」自己加一行（代码 + 名称），加完立刻能选。",
    "启用热词表": "关掉就让整张表不起作用，写的内容还留着，勾上就恢复。"
                 "热词只影响识别时把它听成哪个写法，不会改变翻译结果。",
    "热词表": "一行一个词，也可以用逗号或顿号分开，写在前面的更优先。"
             "只放名词：朋友昵称、人名、游戏名、平台名。不要放整句话，"
             "单个词超过 40 个字会被丢掉。",
}


#: 状态栏三档颜色（都是页面上别处没用过的柔和色；错误用主题的 danger）
STATUS_COLORS = {"dark": {"info": "#7fc7b6", "warn": "#e0bd6a"},
                 "light": {"info": "#0f6b60", "warn": "#8a5b00"}}
#: 判档用的关键词：调用点有四十多处，与其一个个标注，不如在这里认字
STATUS_ERROR_WORDS = ("失败", "错误", "占用", "无法", "异常", "超时", "拒绝", "缺少", "没启用",
                      "failed", "error", "occupied", "unable", "denied", "missing")
STATUS_WARN_WORDS = ("注意", "警告", "建议", "还没", "请先", "稍等",
                     "note", "warning", "please")


class StatusLabel(ttk.Label):
    """底部状态栏：字体跟原来一样，颜色按内容自动分「普通 / 警告 / 错误」。

    调用点太多（`self.status_label.configure(text=...)` 四十多处），逐个改成带
    level 参数的写法既啰嗦又容易漏；这里在控件上判一次，到处都不用动。
    需要强制档位时传 `style=` 或走 `app._flash_status(text, level)`。
    """

    def __init__(self, master, **kw) -> None:
        kw.setdefault("style", "Status.TLabel")
        super().__init__(master, **kw)

    @staticmethod
    def _style_for(text: str) -> str:
        if any(word in text for word in STATUS_ERROR_WORDS):
            return "StatusError.TLabel"
        if any(word in text for word in STATUS_WARN_WORDS):
            return "StatusWarn.TLabel"
        return "Status.TLabel"

    def configure(self, cnf=None, **kw):
        text = kw.get("text")
        if text is not None and "style" not in kw:
            kw["style"] = self._style_for(str(text))
        return super().configure(cnf, **kw)

    config = configure


class _TrLabel:
    """给会动态改文案的 Label 套一层：之后任何 configure(text=…) 都过 tr()。

    为什么不在每个调用点写 tr()：状态栏有十几处 `configure(text="…")`，
    而且还会被 engine 事件直接写。包一层之后新增文案自动走翻译，漏不了。
    """

    def __init__(self, widget) -> None:
        self._widget = widget

    def configure(self, **kw):
        text = kw.get("text")
        if isinstance(text, str) and text:
            kw["text"] = tr(text)
        return self._widget.configure(**kw)

    def __getattr__(self, name):
        return getattr(self._widget, name)


def button_label(mode: str, recording: bool) -> str:
    """主按钮文案：连续监听叫「监听」，按次说话叫「说话」。"""
    if mode == "vad":
        return tr("停止监听") if recording else tr("开始监听")
    return tr("结束") if recording else tr("开始说话")


def status_text(mode: str, seconds: float) -> str:
    if mode == "vad":
        return tr("监听中 {s}s", s=f"{seconds:.0f}")
    return tr("录音中 {s}s", s=f"{seconds:.0f}")


class LCSAYApp:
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
            self.root.tk.call("tk", "scaling", 1.25)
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

    # ---------- 样式与布局 ----------
    def _tab_index(self, name: str) -> int:
        """按名字取分页序号。向导里跳页必须用它 —— 硬编码的数字会在加页后指错。"""
        try:
            labels = list(self.tabs_bar.labels)     # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            labels = []
        for index, label in enumerate(labels):
            if label == name or untr(label) == name:
                return index
        return 0

    def _switch_tab(self, index: int) -> None:
        self._hide_tip()
        frames = getattr(self, "_tab_frames", [])
        if 0 <= index < len(frames):
            # 六个页签以前是全叠在一起（tkraise 切），每次改窗口尺寸都要把六页
            # 全部重排一遍 —— 最大化时那 300~400 ms 有一大半花在这。
            # 现在只让当前页参与布局，其余 grid_remove。
            for position, frame in enumerate(frames):
                if position == index:
                    frame.grid()
                else:
                    frame.grid_remove()
            frames[index].tkraise()
        bar = getattr(self, "tabs_bar", None)
        # select() 会回调 _on_change（也就是本函数），索引不同才通知，否则无限递归
        if bar is not None and hasattr(bar, "select") and getattr(bar, "index", index) != index:
            bar.select(index)
        frame = frames[index] if 0 <= index < len(frames) else None
        self._active_scroll = self._tab_scroll.get(str(frame)) if frame is not None else None
        if index == 1 and hasattr(self, "_stat_cards"):
            self._refresh_stats()
        if index == self._tab_index("日志") and hasattr(self, "log_text"):
            self._refresh_log()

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

    def _cycle_theme(self) -> None:
        self._apply_theme("light" if self.palette.name == "dark" else "dark")

    # ---------- 界面语言 ----------
    def _i18n_wrap_labels(self) -> None:
        """给会动态改文案的 Label 套 tr 代理（见 _TrLabel）。重建界面后要重套。"""
        for attr in ("status_label", "model_label", "model_hint", "hotkey_label",
                     "hotkey_hint", "toast_title", "toast_detail", "table_hint",
                     "search_hint"):
            widget = getattr(self, attr, None)
            if widget is None or isinstance(widget, _TrLabel):
                continue
            setattr(self, attr, _TrLabel(widget))

    def _on_lang_change(self) -> None:
        """换界面语言：存盘 + 重建界面（同一条 _apply_theme 路径，不用重启）。

        注意：`_load_into_widgets` 回填下拉时会触发一次 trace，那时候控件正在
        重建中，这里必须判“真的变了”才动手，否则会把 Text 之类的旧引用打废。
        """
        raw = self.lang_var.get()
        code = (raw.split()[0] if raw else "zh").strip()
        if not code or (code == self.settings.ui_lang == current_language()):
            return
        # 第一次选界面语言：顺手把三条通道的语言对定下来。
        # 之后（换语言、再进向导）都不再改动 —— 用户改过的目标语言不能被覆盖。
        if self.settings.apply_first_run_languages(code):
            self._schedule_save()
        self.settings.ui_lang = set_language(code)
        self._schedule_save()
        self._apply_theme(self.settings.theme, force=True)

    def _apply_theme(self, name: str, force: bool = False) -> None:
        """换主题 = 换调色板 + 重建界面。

        逐个控件改色要维护一张长长的清单（还得记住哪些是 tk、哪些是 ttk），
        重建虽然闪一下，但永远不会漏色 —— 界面建起来本来就只要几十毫秒。
        """
        self._hide_tip()
        # 浮层（对话框/向导/教程）都画在主窗口里，重建会把它们连根拔掉：
        # 浮层都画在主窗口里，重建会连根拔掉；先收掉，重建后向导会重新画回来。
        try:
            self.host.close()
        except Exception:                       # noqa: BLE001
            pass
        try:
            self._stop_hotkey_record()          # 重建会把按钮拆掉，先撤掉按键钩子
        except Exception:                       # noqa: BLE001
            pass
        name = (name or "dark").strip().lower()
        if name not in ("dark", "light"):
            name = "dark"
        if not force and name == self.palette.name and getattr(self, "nb", None) is not None:
            return
        self.settings.theme = name
        self.palette = palette_for(name)
        self.vars = {}
        self.widgets = {}
        # 悬浮条是 root 的 Toplevel（胶囊本体 + 右端 grip 热区，两个都算）：
        # 重建界面时必须原样留下，否则换一次主题悬浮条的右键菜单就没了。
        keep = set()
        overlay = getattr(self, "overlay", None)
        if overlay is not None:
            for attr in ("win", "grip"):
                window = getattr(overlay, attr, None)
                if window is not None:
                    keep.add(window)
        chrome = getattr(self, "chrome", None)
        if chrome is not None:
            keep.add(chrome.bar)
            for _name, grip in getattr(chrome, "_grips", []):
                keep.add(grip)
        for child in list(self.root.winfo_children()):
            if child in keep:
                continue
            try:
                child.destroy()
            except Exception:  # noqa: BLE001
                pass
        # 换主题会把每一页都重建一遍。设置项由 _load_into_widgets 回填，
        # 但下面这些东西不在设置里，重建前要先抓在手上：
        #   * 控制页那张表（本次会话的记录）—— 不搬过去就等于点了「清空」；
        #   * 模型下载的进度条与状态文案 —— 不搬过去就回到 0，像是没在下。
        kept_rows = list(getattr(self, "_items", None) or [])
        kept_search = self._search_query()
        kept_model_note = self._model_hint_text()
        self._build_styles()
        self._build_layout()
        self._init_speaker_pin()
        self._load_into_widgets()
        self._restore_rows(kept_rows, kept_search)
        self._restore_model_progress(kept_model_note)
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        wizard = getattr(self, "wizard", None)
        if wizard is not None:
            try:
                wizard.render()           # 文案跟着新语言重画，圈还圈在新控件上
            except Exception as exc:      # noqa: BLE001
                log.info("向导重画失败：%s", exc)
        self._close_changelog()           # 对话框没跟着重建，旧配色的直接关掉
        if self._toast_visible and self.update_info is not None:
            self._show_update_toast(self.update_info)
        self._schedule_save()

    def _build_styles(self) -> None:
        apply_style(self.root, self.palette)
        # 状态栏：字体保持原样（不设 font，等于跟 Dim 一样的默认字体），只按档位换颜色
        colors = STATUS_COLORS.get(self.palette.name, STATUS_COLORS["dark"])
        try:
            style = ttk.Style(self.root)
            style.configure("Status.TLabel", background=self.palette.bg,
                            foreground=colors["info"])
            style.configure("StatusWarn.TLabel", background=self.palette.bg,
                            foreground=colors["warn"])
            style.configure("StatusError.TLabel", background=self.palette.bg,
                            foreground=self.palette.danger)
        except Exception:                       # noqa: BLE001
            pass
        self._guard_wheel_on_inputs()

    def _guard_wheel_on_inputs(self) -> None:
        """滚轮滑过下拉框 / 数字框时只滚页面，绝不改里面的值。

        ttk 的类绑定 `<MouseWheel>` 会做两件事：Combobox 直接翻到下一项
        （readonly 也翻），Spinbox 加减一格。用户只是想把设置页滚下去，配置
        就被悄悄改了 —— 这是最常见的一种「误伤」，而且改完还不一定看得出。
        这里把这两条类绑定整条换掉（不是 add="+"，追加在原来的后面就来不及了），
        滚轮改成滚当前页，并 return "break" 吃掉这次事件。
        """
        for cls in ("TCombobox", "TSpinbox"):
            try:
                self.root.unbind_class(cls, "<MouseWheel>")
            except Exception:                   # noqa: BLE001
                pass
            try:
                self.root.bind_class(cls, "<MouseWheel>", self._on_wheel_over_input)
            except Exception:                   # noqa: BLE001
                pass

    def _on_wheel_over_input(self, event):
        """下拉框/数字框上的滚轮：滚页面，不碰控件自己的值。"""
        self._on_wheel(event)
        return "break"

    def _build_layout(self) -> None:
        pad = 16
        # ---- 顶部：品牌 + 状态胶囊 + 主按钮 + 主题切换 ----
        hero = ttk.Frame(self.root, style="Card.TFrame", padding=(22, 18))
        hero.pack(fill="x", padx=pad, pady=(pad, 10))

        left = ttk.Frame(hero, style="Card.TFrame")
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text="LCSAY", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(left, text="说一句话，VRChat 气泡与悬浮条里直接出译文",
                  style="CardHint.TLabel").pack(anchor="w", pady=(2, 8))

        chips = ttk.Frame(left, style="Card.TFrame")
        chips.pack(anchor="w")
        self.status_pill = StatusPill(chips, self.palette, "就绪", "dim",
                                      bg=self.palette.surface)
        self.status_pill.pack(side="left")
        self.hotkey_label = ttk.Label(
            chips, text=tr("   热键 {hk}", hk=format_hotkey(self.settings.hotkey)),
            style="CardHint.TLabel")
        self.hotkey_label.pack(side="left")

        right = ttk.Frame(hero, style="Card.TFrame")
        right.pack(side="right")
        self.toggle_btn = RoundButton(
            right, "开始说话", self._toggle, self.palette, kind="primary",
            width=186, height=48, radius=12, font=(BASE_FONT, 12, "bold"),
            bg=self.palette.surface)
        self.toggle_btn.pack(side="right")
        self.theme_btn = RoundButton(
            right, tr("主题：{label}", label=tr(self.palette.label)),
            self._cycle_theme, self.palette,
            kind="ghost", width=126, height=34, radius=9,
            font=(BASE_FONT, 10), bg=self.palette.surface)
        self.theme_btn.pack(side="right", padx=(0, 10))

        # ---- 中部：实时字幕 + 电平 ----
        meter = ttk.Frame(self.root, style="Card.TFrame", padding=(22, 14))
        meter.pack(fill="x", padx=pad, pady=(0, 10))
        self.caption_label = ttk.Label(
            meter, text="按热键开始说话；字幕会在这里和屏幕底部同时出现",
            style="CardCaption.TLabel")
        self.caption_label.pack(fill="x", pady=(0, 10))
        self.level_bar = LevelBar(meter, self.palette, height=12,
                                  bg=self.palette.surface)
        self.level_bar.pack(fill="x")

        # ---- 页签（自绘分段控件 + 叠放的页面）----
        self.tabs_bar = SegmentedTabs(
            self.root, ["控制", "统计", "语音识别", "热词表", "图像识别",
                        "翻译", "输出", "日志", "关于"],
            self.palette, self._switch_tab)
        self.tabs_bar.pack(fill="x", padx=pad, pady=(0, 8))

        self.tab_host = ttk.Frame(self.root)
        self.tab_host.pack(fill="both", expand=True, padx=pad, pady=(0, 8))
        self.tab_host.rowconfigure(0, weight=1)
        self.tab_host.columnconfigure(0, weight=1)

        # 控制页的表格自适应高度，不套滚动；其余设置页在小窗口下会被裁掉，
        # 一律套「Canvas + 滚动条」，滚轮可用。
        self.tab_home = ttk.Frame(self.tab_host, padding=14)
        self.tab_stats, stats_body = self._scroll_tab(self.tab_host)
        self.tab_asr, asr_body = self._scroll_tab(self.tab_host)
        self.tab_hotword, hotword_body = self._scroll_tab(self.tab_host)
        self.tab_ocr, ocr_body = self._scroll_tab(self.tab_host)
        self.tab_translate, translate_body = self._scroll_tab(self.tab_host)
        self.tab_output, output_body = self._scroll_tab(self.tab_host)
        # 日志页不套滚动容器：里面的 Text 自己滚
        self.tab_log = ttk.Frame(self.tab_host, padding=14)
        self.tab_about, about_body = self._scroll_tab(self.tab_host)
        self._tab_frames = [self.tab_home, self.tab_stats, self.tab_asr,
                            self.tab_hotword, self.tab_ocr, self.tab_translate,
                            self.tab_output, self.tab_log, self.tab_about]
        for frame in self._tab_frames:
            frame.grid(row=0, column=0, sticky="nsew")
            frame.grid_remove()

        self._build_home(self.tab_home)
        self._build_stats(stats_body)
        self._build_stats_channels(stats_body)
        self._build_stt_model_section(asr_body)
        self._build_asr(asr_body)
        self._build_speaker_section(asr_body)
        self._build_hotwords(hotword_body)
        self._build_ocr(ocr_body)
        self._build_translate(translate_body)
        self._build_output(output_body)
        self._build_log(self.tab_log)
        self._build_about(about_body)

        self.nb = self.tabs_bar          # 兼容旧引用（_apply_theme 里判空用）
        self._switch_tab(0)

        bottom = ttk.Frame(self.root, padding=(pad + 2, 0, pad + 2, 10))
        bottom.pack(fill="x")
        self.status_label = StatusLabel(bottom, text="")
        self.status_label.pack(side="left")

        self._build_update_toast()

        self._i18n_wrap_labels()
        apply_to_tree(self.root)         # 静态文案整体过一遍当前语言

    # ---------- 滚动页 ----------
    def _scroll_tab(self, parent) -> tuple[ttk.Frame, ttk.Frame]:
        """把一个设置页包成可滚动容器，返回 (放进 tab_host 的容器, 放控件的内容帧)。

        小窗口下设置项会被裁掉，以前既看不见也滚不动；现在每页套一层
        Canvas + Scrollbar，滚轮由 _on_wheel 统一路由到当前页。
        """
        container = ttk.Frame(parent)
        canvas = tk.Canvas(container, highlightthickness=0, bd=0, bg=self.palette.bg)
        bar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        body = ttk.Frame(canvas, padding=14)
        window = canvas.create_window((0, 0), window=body, anchor="nw")

        def sync_scroll(_event=None) -> None:
            """滚动区只跟内容走；内容不到一屏就钉死在顶部。

            页面内容会因为开关变短（热词表 / 图像识别只剩一个开关），旧的滚动
            偏移或者旧的 scrollregion 留着，就会出现「上面明明没东西却能往上滚」。
            """
            try:
                box = canvas.bbox("all")
                canvas.configure(scrollregion=box or (0, 0, 0, 0))
                if not box or (box[3] - box[1]) <= canvas.winfo_height():
                    canvas.yview_moveto(0.0)
            except Exception:                   # noqa: BLE001
                pass

        body.bind("<Configure>", sync_scroll)

        def on_canvas_resize(event) -> None:
            try:
                canvas.itemconfigure(window, width=event.width)
            except Exception:                   # noqa: BLE001
                pass
            sync_scroll()

        canvas.bind("<Configure>", on_canvas_resize)

        if not hasattr(self, "_tab_scroll"):
            self._tab_scroll = {}
        self._tab_scroll[str(container)] = canvas
        return container, body

    def _scroll_to_top(self, frame) -> None:
        """把某一页的滚动位置拉回顶部。

        页面内容会因为开关而变短（热词表、图像识别都只剩一个开关），
        之前滚到下面的偏移会留着，看起来就是「只有一个按钮却在页面底下」。
        """
        canvas = getattr(self, "_tab_scroll", {}).get(str(frame))
        if canvas is None:
            return
        try:
            canvas.update_idletasks()
            canvas.yview_moveto(0.0)
        except Exception:                       # noqa: BLE001
            pass

    def _on_wheel(self, event) -> None:
        """滚轮统一路由：只滚当前页那块 canvas，内容不到一屏就一点都不动。"""
        canvas = getattr(self, "_active_scroll", None)
        if canvas is None or not canvas.winfo_exists():
            return
        try:
            box = canvas.bbox("all")
            if not box or (box[3] - box[1]) <= canvas.winfo_height():
                canvas.yview_moveto(0.0)        # 内容装得下：永远贴顶
                return
        except Exception:                       # noqa: BLE001
            return
        delta = int(-event.delta / 120) if event.delta else 1
        canvas.yview_scroll(delta, "units")

    def _build_home(self, parent: ttk.Frame) -> None:
        # 整页只有这一行抬头：左边标题，右边「搜索 + 三个同款按钮」贴到最右。
        # 搜索和导出是一类动作（都是「在已有内容里找 / 拿走」），没必要各占一行。
        head = ttk.Frame(parent)
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text="本次会话", style="H1.TLabel").pack(side="left")
        ttk.Label(head, text="双击任意一行展开完整内容",
                  style="Dim.TLabel").pack(side="left", padx=(12, 0))

        # 从右往左挂：先挂的贴最右，所以视觉顺序是 打开历史 → 导出 CSV → 导出 SRT
        for text, command in (("导出 SRT", self._export_srt),
                              ("导出 CSV", self._export_csv),
                              ("打开历史", lambda: self._open(history_path()))):
            RoundButton(head, text, command, self.palette, kind="secondary",
                        width=104, height=30, font=(BASE_FONT, 10),
                        bg=self.palette.bg).pack(side="right", padx=(8, 0))

        self.search_hint = ttk.Label(head, text="", style="Dim.TLabel")
        self.search_hint.pack(side="right", padx=(16, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._filter_rows())
        self.search_entry = ttk.Entry(head, textvariable=self.search_var, width=24)
        self.search_entry.pack(side="right")
        ttk.Label(head, text="搜索", style="Dim.TLabel").pack(side="right", padx=(0, 6))

        row = ttk.Frame(parent)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        RoundButton(row, "复制选中", self._copy_selected, self.palette, kind="secondary",
                    width=112, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        RoundButton(row, "复制表格", self._copy_all, self.palette, kind="ghost",
                    width=112, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=8)
        RoundButton(row, "清空", self._clear_text, self.palette, kind="ghost",
                    width=76, height=34, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        self.table_hint = ttk.Label(row, text="", style="Dim.TLabel")
        self.table_hint.pack(side="right")

        # 展开面板：双击一行时插在表格和按钮之间。Treeview 的行高是固定的，
        # 没有 wordwrap，所以「展开」做成表格下方的一块只读文本 —— 内容完整换行，
        # 列宽一个像素都不动。
        self.detail_box = tk.Frame(parent, bg=self.palette.surface_alt,
                                   highlightthickness=1,
                                   highlightbackground=self.palette.border)
        self.detail_text = tk.Text(self.detail_box, height=6, wrap="word", bd=0,
                                   highlightthickness=0, padx=12, pady=8,
                                   bg=self.palette.surface_alt, fg=self.palette.text,
                                   selectbackground=self.palette.border,
                                   font=(BASE_FONT, 10), cursor="arrow",
                                   state="disabled")
        self.detail_text.pack(fill="both", expand=True, side="left")
        self.detail_close = tk.Label(self.detail_box, text="✕",
                                     bg=self.palette.surface_alt,
                                     fg=self.palette.text_dim, cursor="hand2",
                                     font=(BASE_FONT, 11))
        self.detail_close.pack(side="right", anchor="n", padx=(0, 10), pady=8)
        self.detail_close.bind("<Button-1>", lambda _e: self._hide_detail())
        self._detail_open = ""

        box = tk.Frame(parent, bg=self.palette.surface, highlightthickness=1,
                       highlightbackground=self.palette.border)
        box.pack(fill="both", expand=True)
        self.table_box = box
        columns = ("time", "source", "src", "dst", "stt", "tr", "cb")
        self.table = ttk.Treeview(box, columns=columns, show="headings", height=12,
                                  selectmode="extended")
        self.table.heading("time", text="时间")
        self.table.heading("source", text="来源")
        self.table.heading("src", text="原文（STT/OCR）")
        self.table.heading("dst", text="译文")
        self.table.heading("stt", text="STT")
        self.table.heading("tr", text="翻译")
        self.table.heading("cb", text="chatbox")
        self.table.column("time", width=78, anchor="w", stretch=False)
        self.table.column("source", width=76, anchor="center", stretch=False)
        self.table.column("src", width=300, anchor="w", stretch=True)
        self.table.column("dst", width=300, anchor="w", stretch=True)
        self.table.column("stt", width=68, anchor="e", stretch=False)
        self.table.column("tr", width=68, anchor="e", stretch=False)
        self.table.column("cb", width=88, anchor="center", stretch=False)
        self.table.pack(fill="both", expand=True, side="left")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.table.yview)
        scroll.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.tag_configure("odd", background=self.palette.surface)
        self.table.tag_configure("even", background=self.palette.surface_alt)
        self.table.bind("<Double-1>", self._on_row_double_click)
        self.table.bind("<Escape>", lambda _e: self._hide_detail())
        # Ctrl+C 复制选中行：Treeview 自己不绑这个键，按下去没反应会让人以为坏了。
        # 绑在表格上（不是 root），所以在搜索框里按 Ctrl+C 还是复制文字。
        for sequence in ("<Control-c>", "<Control-C>"):
            self.table.bind(sequence, self._on_copy_shortcut)
        self._row_index = 0
        self._items: list[dict] = []
        self._rows: dict[str, dict] = {}

    def _restore_rows(self, items: list[dict], query: str = "") -> None:
        """把重建之前那张表原样装回去。

        `_build_home` 会把 `_items` 清空（它以为自己在建一张新的空表），
        所以换主题/换界面语言等于替用户按了「清空本次会话」—— 这里补回来。
        """
        if not items:
            return
        try:
            self._items = []
            self._rows = {}
            for item in items:
                self._append_row(item)
            if query:
                self.search_var.set(query)     # 触发一次过滤，把搜索框的状态也还回去
            else:
                self._update_table_hint()
        except Exception as exc:                # noqa: BLE001
            log.info("恢复会话历史失败：%s", exc)

    # ---------- 控件工厂 ----------
    def _var(self, key: str, kind: str = "str"):
        make = {"str": tk.StringVar, "int": tk.IntVar, "bool": tk.BooleanVar}[kind]
        var = make()
        var.trace_add("write", lambda *_: self._schedule_save())
        self.vars[key] = var
        return var

    def _auto_kind(self, key: str) -> str:
        current = getattr(self.settings, key)
        if isinstance(current, bool):
            return "bool"
        if isinstance(current, int):
            return "int"
        return "str"

    def _entry(self, parent, row: int, key: str, width: int = 30, show: str | None = None):
        var = self._var(key)
        widget = ttk.Entry(parent, textvariable=var, width=width, show=show or "")
        widget.grid(row=row, column=1, sticky="we", pady=3)
        self.widgets[key] = widget
        return widget

    def _spin(self, parent, row: int, key: str, low, high, inc=1.0, width: int = 8):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = (self._var(key, "int") if kind == "int" else tk.StringVar())
        if kind != "int":
            var.trace_add("write", lambda *_: self._schedule_save())
            self.vars[key] = var
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.grid(row=row, column=1, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _spin_in_row(self, parent, row: int, key: str, low, high, inc=1.0,
                     width: int = 6, column: int = 1):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = self._var(key, "int") if kind == "int" else self._var(key)
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.grid(row=row, column=column, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _combo(self, parent, row: int, key: str, values: list[str], width: int = 26,
               labels: dict | None = None):
        var = self._var(key)
        widget = ttk.Combobox(parent, textvariable=var, values=values, width=width,
                              state="readonly")
        widget.grid(row=row, column=1, sticky="we", pady=3)
        widget.bind("<<ComboboxSelected>>", lambda _e: self._on_combo(key))
        self.widgets[key] = widget
        if labels:
            self.widgets[key + ":labels"] = labels  # type: ignore[assignment]
        return widget

    def _check(self, parent, row: int, key: str, text: str):
        var = self._var(key, "bool")
        tip = HELP_TIPS.get(text)
        if tip:
            # 有说明的行：开关和「?」都是 holder 的子控件（别先建在 parent 上再
            # pack(in_=...)：那样开关会拿到 parent 的几何管理，画不出来）
            holder = ttk.Frame(parent)
            holder.grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
            widget = ToggleSwitch(holder, text, var, self.palette,
                                  command=lambda: self._on_check(key),
                                  bg=self.palette.bg)
            widget.pack(side="left")
            self._help_dot(holder, tip).pack(side="left", padx=(6, 0))
        else:
            widget = ToggleSwitch(parent, text, var, self.palette,
                                  command=lambda: self._on_check(key))
            widget.grid(row=row, column=0, columnspan=2, sticky="w", pady=3)
        self.widgets[key] = widget
        return widget

    def _hint(self, parent, row: int, text: str) -> None:
        ttk.Label(parent, text=text, style="Dim.TLabel").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(0, 6))

    # ---------- 行首标签 + 「?」气泡 ----------
    def _field(self, parent, row: int, text: str, sticky: str = "w", column: int = 0):
        """设置项的行首标签；HELP_TIPS 里有这条就挂个「?」，点开是详细说明。"""
        holder = ttk.Frame(parent)
        holder.grid(row=row, column=column, sticky=sticky, pady=3, padx=(0, 10))
        label = ttk.Label(holder, text=text)
        label.pack(side="left", anchor="w")
        tip = HELP_TIPS.get(text)
        if tip:
            self._help_dot(holder, tip).pack(side="left", padx=(6, 0), anchor="n")
        return label

    def _help_dot(self, parent, tip: str):
        dot = tk.Label(parent, text="?", width=2, cursor="hand2", bd=0,
                       bg=self.palette.bg, fg=self.palette.text_dim,
                       font=(BASE_FONT, 9, "bold"), padx=1, pady=0)
        dot.bind("<Button-1>", lambda _e, w=dot, t=tip: self._toggle_tip(w, t))
        dot.bind("<Enter>", lambda _e, w=dot: w.configure(fg=self.palette.accent))
        dot.bind("<Leave>", lambda _e, w=dot: w.configure(fg=self.palette.text_dim))
        return dot

    def _toggle_tip(self, anchor, tip: str) -> None:
        """点同一个问号 = 收起；点另一个 = 换内容。"""
        if self._tip_anchor is anchor and self._tip_frame is not None:
            self._hide_tip()
            return
        self._show_tip(anchor, tip)

    def _show_tip(self, anchor, tip: str) -> None:
        """问号气泡：直接画在主窗口里，贴着问号下方。

        以前是独立 Toplevel + `grab_set()`。抓取是「切窗口后整个界面点不动」的元凶：
        抓取留在那个看不见的小窗口上，主窗口看着好好的，点哪儿都没反应。
        现在只是一个 Frame，靠 `place` 摆到问号下面；点别处由全局点击钩子收掉。
        气泡只在第一次点击时建，之后再点别的问号是**复用**同一个 Frame ——
        每点一次都 destroy + 重建会连带整窗重排，手感就是卡一下。
        """
        try:
            if not anchor.winfo_exists():
                return
        except tk.TclError:
            return
        job = getattr(self, "_tip_job", None)
        if job is not None:                     # 上一颗气泡的自动收起先撤掉
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
            self._tip_job = None
        p = self.palette
        frame = getattr(self, "_tip_frame", None)
        label = getattr(self, "_tip_label", None)
        try:
            alive = frame is not None and label is not None and frame.winfo_exists()
        except tk.TclError:
            alive = False
        if alive:
            label.configure(text=tr(tip))
        else:
            frame = tk.Frame(self.root, bg=p.surface_alt, highlightthickness=1,
                             highlightbackground=p.border)
            label = tk.Label(frame, text=tr(tip), wraplength=520, justify="left",
                             bg=p.surface_alt, fg=p.text, font=(BASE_FONT, 10),
                             padx=12, pady=10)
            label.pack(fill="both", expand=True)
            self._tip_frame, self._tip_label = frame, label
        frame.update_idletasks()
        width = min(frame.winfo_reqwidth(), max(200, self.root.winfo_width() - 16))
        height = frame.winfo_reqheight()
        x = anchor.winfo_rootx() - self.root.winfo_rootx()
        y = anchor.winfo_rooty() - self.root.winfo_rooty() + anchor.winfo_height() + 6
        x = max(8, min(x, self.root.winfo_width() - width - 8))
        if y + height > self.root.winfo_height() - 8:      # 下方放不下就翻到上面
            y = max(8, anchor.winfo_rooty() - self.root.winfo_rooty() - height - 6)
        frame.place(x=x, y=y, width=width, height=height)
        frame.lift()
        self._tip_anchor = anchor
        self._tip_job = self.root.after(TIP_LINGER_MS, self._hide_tip)

    def _on_global_click(self, event) -> None:
        """任何点击都可能该收掉问号气泡（气泡自己身上的除外）。

        bind_all 排在控件自己的绑定之后：点「?」时 `_toggle_tip` 刚把气泡画出来，
        马上就被这里收掉，界面看起来就是「点了没反应」。所以点中当前锚点直接放过。
        """
        frame = getattr(self, "_tip_frame", None)
        if frame is None:
            return
        if getattr(event, "widget", None) is getattr(self, "_tip_anchor", None):
            return
        widget = getattr(event, "widget", None)
        while widget is not None:
            if widget is frame:
                return
            widget = getattr(widget, "master", None)
        self._hide_tip()

    def _hide_tip(self) -> None:
        job = getattr(self, "_tip_job", None)
        self._tip_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
        frame = getattr(self, "_tip_frame", None)
        self._tip_frame, self._tip_label, self._tip_anchor = None, None, None
        if frame is not None:
            try:
                frame.destroy()
            except tk.TclError:
                pass

    # ---------- 识别页 ----------
    def _build_asr(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 驱动（host API）单独一栏：同一支麦克风在 MME / DirectSound / WASAPI /
        # WDM-KS 下会各出现一次，全塞一个下拉里会变成几十项还重名。
        self._field(parent, 0, "驱动")
        self.host_var = tk.StringVar()
        self.host_combo = ttk.Combobox(parent, textvariable=self.host_var,
                                       state="readonly", width=40)
        self.host_combo.grid(row=0, column=1, sticky="we", pady=3)
        self.host_var.trace_add("write", lambda *_: self._on_host_change())

        self._field(parent, 1, "麦克风")
        self.device_combo = ttk.Combobox(parent, state="readonly", width=40)
        self.device_combo.grid(row=1, column=1, sticky="we", pady=3)
        self.device_combo.bind("<<ComboboxSelected>>", lambda _e: self._schedule_save())
        ttk.Button(parent, text="刷新", command=self._refresh_devices).grid(
            row=1, column=2, padx=(6, 0))

        self._field(parent, 2, "说话方式")
        self.mode_var = tk.StringVar()
        self.mode_var.trace_add("write", lambda *_: self._schedule_save())
        self.mode_combo = ttk.Combobox(
            parent, textvariable=self.mode_var, state="readonly", width=40,
            values=[tr("按住/按一下热键定界（ptt）"),
                    tr("常开连续监听，VAD 自动切句（vad）")])
        self.mode_combo.grid(row=2, column=1, sticky="we", pady=3)

        self._field(parent, 3, "识别后端")
        self.backend_var = tk.StringVar()
        self.backend_var.trace_add("write", lambda *_: self._schedule_save())
        self.backend_combo = ttk.Combobox(
            parent, textvariable=self.backend_var, state="readonly", width=40,
            values=[tr(BACKEND_LABELS["cpu"]), tr(BACKEND_LABELS["vulkan"])])
        self.backend_combo.grid(row=3, column=1, sticky="we", pady=3)

        self._check(parent, 4, "live_caption", "实时字幕")
        self._field(parent, 5, "字幕重识别间隔 ms（0=自动）")
        self._spin(parent, 5, "caption_step_ms", 0, 3000, 100)
        self._field(parent, 6, "字幕窗口秒数")
        self._spin(parent, 6, "caption_window_s", 2, 30, 1)
        self._field(parent, 7, "字幕定稿静音 ms")
        self._spin(parent, 7, "caption_min_silence_ms", 200, 2000, 50)
        self._field(parent, 8, "静音判定 ms（连续监听）")
        self._spin(parent, 8, "vad_min_silence_ms", 200, 2000, 50)
        self._field(parent, 9, "单段上限秒")
        self._spin(parent, 9, "max_speech_s", 3, 60, 1)
        self._hint(
            parent, 10,
            "字幕是滚动重解码，和最终译文用的整段识别是两条路："
            "cpu 下会落后（自动放宽到 900 ms 一轮），vulkan 才跟得上。",
        )
        self._hint(
            parent, 11,
            "「字幕定稿静音」就是 ptt 模式下的一句边界："
            "连续静音到这么久才封句投给翻译 —— 调小出译文更快，"
            "但换气会被切断，调大更稳但句末更慢。",
        )
        self._hint(
            parent, 12,
            "连续监听：字幕只做显示，译文仍按 VAD 静音定段后整段识别，"
            "避免同一句被翻两次；最后半句在停止时也会补上。",
        )

    # ---------- OCR 页：下载、框选、启停 ----------
    def _refresh_ocr_labels(self) -> None:
        try:
            from .ocr_models import status as ocr_status

            info = ocr_status()
        except Exception as exc:                # noqa: BLE001 - 状态读不到不该崩页面
            info = {"installed": False, "total_bytes": 0, "present_bytes": 0}
            log.info("读取 OCR 模型状态失败：%s", exc)
        try:
            snap = self.engine.ocr_status()
        except Exception:                       # noqa: BLE001
            snap = {}
        loaded = bool(snap.get("loaded"))
        def size(n: int) -> str:
            return f"{n / 1048576:.1f} MB"
        installed = bool(info.get("installed"))

        label = getattr(self, "ocr_model_label", None)
        if label is not None:
            if installed:
                state = tr("已加载") if loaded else tr("未加载")
                text = "{} · {}（{}）".format(tr("已下载"), state, size(info["total_bytes"]))
            elif info.get("present_bytes"):
                text = tr("下载中/未完成（{have} / {total}）").format(
                    have=size(info["present_bytes"]), total=size(info["total_bytes"]))
            else:
                text = tr("未下载（{size}）").format(size=size(info["total_bytes"]))
            label.configure(text=text)

        path_label = getattr(self, "ocr_model_path", None)
        if path_label is not None:
            path_label.configure(text=str(info.get("dir", "")))

        # 下载完就变灰：按钮该灰的时候得真的点不动
        download = getattr(self, "ocr_download_btn", None)
        if download is not None:
            try:
                download.configure(state="disabled" if installed else "normal")
            except Exception:                   # noqa: BLE001
                pass
        load_btn = getattr(self, "ocr_load_btn", None)
        if load_btn is not None:
            try:
                load_btn.configure(
                    state="normal" if (installed and not loaded) else "disabled")
            except Exception:                   # noqa: BLE001
                pass

        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            # 下完就是满格；正在下就用上次记下的百分比（换主题不该归零）
            percent = 100.0 if installed else float(getattr(self, "_ocr_percent", 0.0) or 0.0)
            try:
                bar.configure(value=percent)
            except Exception:                   # noqa: BLE001
                pass

        state_label = getattr(self, "ocr_state_label", None)
        if state_label is not None:
            text = getattr(self, "_ocr_last_result", "") or tr("还没有识别过")
            try:
                state_label.configure(text=text)
            except Exception:                   # noqa: BLE001
                pass

    def _set_ocr_progress_text(self, text: str) -> None:
        """进度文案：有内容才占那一行，空着就收起来（不然进度条和路径之间空一大块）。"""
        label = getattr(self, "ocr_progress_text", None)
        if label is None:
            return
        try:
            label.configure(text=text)
            if text:
                label.grid()
            else:
                label.grid_remove()
        except Exception:                       # noqa: BLE001
            pass

    def _ocr_download(self) -> None:
        import threading

        try:
            self.root.focus_set()
        except Exception:                       # noqa: BLE001
            pass

        if getattr(self, "_ocr_downloading", False):
            return
        self._ocr_downloading = True
        # 每次下载一个全新的事件：上一次按过中断不能把这一次立刻掐掉
        self._ocr_cancel = threading.Event()
        cancel = self._ocr_cancel

        def work() -> None:
            from .models import DownloadCanceled
            from .ocr_models import download

            def progress(have: int, total: int) -> None:
                self.events.put(("ocr_progress", {"have": have, "total": total}))

            try:
                result = download(progress, cancel=cancel)
            except DownloadCanceled:
                self.events.put(("ocr_download_done",
                                 {"ok": False, "canceled": True, "error": tr("已中断")}))
                return
            except Exception as exc:            # noqa: BLE001
                self.events.put(("ocr_download_done", {"ok": False, "error": str(exc)}))
                return
            self.events.put(("ocr_download_done", {"ok": True, "result": result}))

        threading.Thread(target=work, name="ocr-download", daemon=True).start()
        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            try:
                bar.configure(value=0)
            except Exception:  # noqa: BLE001
                pass
        self._set_ocr_progress_text(tr("0% · 已下载 0.0 / 29.6 MB"))
        button = getattr(self, "ocr_download_btn", None)
        if button is not None:
            try:
                button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        cancel_button = getattr(self, "ocr_cancel_btn", None)
        if cancel_button is not None:
            try:
                cancel_button.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=tr("正在下载图像识别模型（约 29.6 MB）…"))
        except Exception:  # noqa: BLE001
            pass

    def _ocr_cancel_download(self) -> None:
        """中断图像识别模型的下载：`.part` 留着，下次续传。"""
        event = getattr(self, "_ocr_cancel", None)
        if event is None or not self._ocr_downloading:
            return
        event.set()
        button = getattr(self, "ocr_cancel_btn", None)
        if button is not None:
            try:
                button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        self._set_ocr_progress_text(tr("正在中断…（已下好的文件会保留）"))

    def _on_ocr_download_done(self, payload: dict) -> None:
        self._ocr_downloading = False
        self._ocr_cancel = None
        button = getattr(self, "ocr_download_btn", None)
        if button is not None:
            try:
                button.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        cancel_button = getattr(self, "ocr_cancel_btn", None)
        if cancel_button is not None:
            try:
                cancel_button.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        self._ocr_percent = 100.0 if payload.get("ok") else 0.0
        if payload.get("canceled"):
            bar = getattr(self, "ocr_progress", None)
            if bar is not None:
                try:
                    bar.configure(value=0)
                except Exception:  # noqa: BLE001
                    pass
            self._refresh_ocr_labels()
            self._set_ocr_progress_text(tr("已中断（下次从断点继续）"))
            try:
                self.status_label.configure(text=tr("已中断图像识别模型的下载"))
            except Exception:  # noqa: BLE001
                pass
            return
        bar = getattr(self, "ocr_progress", None)
        if bar is not None:
            try:
                bar.configure(value=100 if payload.get("ok") else 0)
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ocr_labels()
        self._set_ocr_progress_text(
            "" if payload.get("ok")
            else tr("下载失败：{err}").format(err=str(payload.get("error"))[:80]))
        if payload.get("ok"):
            result = payload.get("result") or {}
            try:
                self.status_label.configure(
                    text=tr("图像识别模型已就绪（{n} 个字符，{s} 秒）").format(
                        n=int(result.get("charset", 0)), s=result.get("seconds", 0)))
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                self.status_label.configure(
                    text=tr("下载失败：{err}").format(err=str(payload.get("error"))[:80]))
            except Exception:  # noqa: BLE001
                pass

    def _ocr_pick_region(self) -> None:
        """全屏半透明覆盖层：拖出一个矩形 = 一块识别区域，松手就投进识别管线。

        页面上的「框选区域」和全局快捷键都走这里。区域不记忆，每次重新框；
        框完立刻建（或复用）选区旁的小窗来显示识别结果。
        """
        if not self._ocr_enabled_now():
            self._flash_status(tr("图像识别没启用：先在「图像识别」页打开开关"))
            return
        try:
            from .screen import virtual_screen

            left, top, width, height = virtual_screen()
        except Exception as exc:                # noqa: BLE001
            log.info("取虚拟屏幕失败：%s", exc)
            return
        previous = getattr(self, "_region_win", None)
        if previous is not None:                # 连按两次快捷键：先收掉上一块覆盖层
            try:
                previous.destroy()
            except Exception:  # noqa: BLE001
                pass
        win = tk.Toplevel(self.root)
        self._region_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.35)
        except Exception:  # noqa: BLE001
            pass
        win.geometry(f"{width}x{height}+{left}+{top}")
        canvas = tk.Canvas(win, bg="#000000", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        # armed：必须先在这一层里按下过鼠标，松手才算数。
        # 覆盖层是突然盖在屏幕上的，如果这时鼠标正好在别处按着（游戏里按住右键、
        # 按住拖动），Windows 会把那次松手投给新窗口 —— 没有这个标记就会拿
        # 一个从 (0,0) 到松手点的假矩形直接投进管线。
        state = {"x0": 0, "y0": 0, "rect": None, "armed": False}

        def close_win() -> None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
            if getattr(self, "_region_win", None) is win:
                self._region_win = None

        def on_press(event) -> None:
            state["armed"] = True
            state["x0"], state["y0"] = event.x, event.y
            if state["rect"] is not None:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(
                event.x, event.y, event.x, event.y, outline="#4da3ff", width=2)

        def on_drag(event) -> None:
            if state["rect"] is not None:
                canvas.coords(state["rect"], state["x0"], state["y0"], event.x, event.y)

        def on_release(event) -> None:
            if not state["armed"]:
                return                          # 没在这里按下过：这次松手不是我的
            state["armed"] = False
            x0, y0, x1, y1 = state["x0"], state["y0"], event.x, event.y
            box = (min(x0, x1) + left, min(y0, y1) + top,
                   max(x0, x1) + left, max(y0, y1) + top)
            close_win()
            if box[2] - box[0] < 16 or box[3] - box[1] < 16:
                return                          # 只点了一下：当取消，别拿一个 1px 的区去识别
            self._run_ocr_once(box)

        canvas.bind("<Button-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        win.bind("<Escape>", lambda _e: close_win())
        win.focus_force()
        try:
            canvas.create_text(width // 2, 60, fill="#ffffff",
                               font=(BASE_FONT, 16), text=tr("拖动鼠标框住要识别的区域，Esc 取消"))
        except Exception:  # noqa: BLE001
            pass

    def _ocr_enabled_now(self) -> bool:
        """以界面上的开关为准（设置文件有 600 ms 防抖，别拿它判断当下状态）。"""
        var = self.vars.get("ocr_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
        self.settings.ocr_enabled = enabled
        return enabled

    def _flash_status(self, text: str, level: str = "info") -> None:
        """写状态栏。level: info / warn / error（不给就让控件按文字自己判）。"""
        style = {"warn": "StatusWarn.TLabel", "error": "StatusError.TLabel"}.get(level)
        try:
            if style is None:
                self.status_label.configure(text=text)
            else:
                self.status_label.configure(text=text, style=style)
        except Exception:                       # noqa: BLE001
            pass

    # ---------- 图像识别：一次性的那一次 ----------
    def _run_ocr_once(self, box) -> None:
        """框好了：小窗先摆到选区旁边，抓屏识别交给后台线程，识别完就停。

        没有「持续识别」这条路：每次都是这样一次，区域也不进设置。
        """
        self._show_ocr_pin(box)
        self._ocr_last_result = tr("正在识别这一块…")
        self._refresh_ocr_labels()
        self._flash_status(tr("正在识别选区…"))
        token = getattr(self, "_ocr_token", 0)
        threading.Thread(target=self._ocr_once_worker, args=(tuple(box), token),
                         name="ocr-once", daemon=True).start()

    def _ocr_once_worker(self, box, token: int = 0) -> None:
        try:
            result = self.engine.ocr_once(box)
        except Exception as exc:                # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        if not result.get("ok"):
            self.events.put(("ocr_error", {"message": str(result.get("error") or "识别失败"),
                                           "token": token}))
            return
        text = (result.get("text") or "").strip()
        if not text:
            self.events.put(("ocr_empty", {"ms": result.get("ms"), "token": token}))
            return
        self.events.put(("ocr_text", {"text": text, "ms": result.get("ms"),
                                      "token": token}))

    def _ocr_stale(self, payload: dict) -> bool:
        """这条结果属于上一次框选：用户已经框了新的一块，旧结果不再显示。"""
        token = (payload or {}).get("token")
        return token is not None and token != getattr(self, "_ocr_token", 0)

    def _on_ocr_once_text(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        text = str(payload.get("text") or "").strip()
        ms = int(payload.get("ms") or 0)
        lines = len(text.splitlines())
        self._ocr_last_result = tr("上次识别：{n} 行 · {ms} ms").format(n=lines, ms=ms)
        self._refresh_ocr_labels()
        log.info("图像识别（一次性）：%d 行 / %d ms", lines, ms)
        self._flash_status(tr("识别完成：{n} 行 · {ms} ms").format(n=lines, ms=ms))
        clip_on, clip_mode = self._ocr_clip_prefs()
        if clip_on and clip_mode == "source" and set_clipboard(text):
            self._flash_status(tr("识别原文已写入剪贴板（{n} 字）").format(n=len(text)))
        translate = bool(getattr(self.settings, "ocr_translate", True))
        token = getattr(self, "_ocr_token", 0)
        # 原文先上窗口，一行一条；要翻译的话这些行等着译文按原句挂到下面
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append(text, pairable=translate)
            except Exception as exc:            # noqa: BLE001
                log.info("写原文到图像识别窗口失败：%s", exc)
        if not translate:
            # 不翻译也要进统计：这条路不走发布回调，不在这里记就永远是 0
            self.engine.record_channel_display("ocr", text)
            # 不翻译也要进「本次会话」：以前只在窗口里显示，控制页一条都没有
            self._record_ocr_row(text)
            return
        # 每行单独翻：屏幕上多半是菜单/说明，一行一句更像话。
        # 令牌跟着每一句走到出口：译文回来时如果用户已经框了下一块，就丢掉
        for line in text.splitlines() or [text]:
            line = line.strip()
            if line:
                try:
                    self.engine.feed_sentence(line, None, channel="ocr",
                                              meta={"token": token})
                except Exception as exc:        # noqa: BLE001
                    log.info("图像识别投递翻译失败：%s", exc)

    def _record_ocr_row(self, text: str) -> None:
        """把一次识别的原文记进「本次会话」：译文列、耗时列都是 —。"""
        item = {"dst": "", "src": (text or "").strip(), "channel": "ocr",
                "ts": time.time(), "stt_ms": None, "translate_ms": None,
                "chatbox": [], "untranslated": True}
        if not item["src"]:
            return
        self.pairs.append(item)
        self._append_row(item)

    def _on_ocr_once_error(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        message = str(payload.get("message") or "识别失败")
        log.warning("图像识别失败：%s", message)
        self._ocr_last_result = tr("上次识别失败：{err}").format(err=message[:80])
        self._refresh_ocr_labels()
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append_error(tr("识别失败：{err}").format(err=message[:120]))
            except Exception as exc:            # noqa: BLE001
                log.info("写错误到小窗失败：%s", exc)
        self._flash_status(tr("图像识别失败：{err}").format(err=message[:80]))

    def _on_ocr_once_empty(self, payload: dict) -> None:
        if self._ocr_stale(payload):
            return
        ms = int(payload.get("ms") or 0)
        self._ocr_last_result = tr("上次识别：没认出文字 · {ms} ms").format(ms=ms)
        self._refresh_ocr_labels()
        log.info("图像识别（一次性）：没认出文字（%d ms）", ms)
        if self.ocr_pin is not None:
            try:
                self.ocr_pin.append_note(tr("这一块没认出文字（{ms} ms）").format(ms=ms))
            except Exception as exc:            # noqa: BLE001
                log.info("写提示到小窗失败：%s", exc)
        self._flash_status(tr("这一块没认出文字"))

    def _on_ocr_clip_change(self) -> None:
        var = getattr(self, "ocr_clip_var", None)
        if var is None:
            return
        self.settings.ocr_clipboard_mode = OCR_CLIP_VALUES.get(
            untr(var.get()), self.settings.ocr_clipboard_mode)
        self._schedule_save()

    def _ocr_clip_prefs(self) -> tuple[bool, str]:
        """(要不要写剪贴板, 写原文还是译文) —— 以界面上的控件为准。"""
        var = self.vars.get("ocr_clipboard")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_clipboard)
        self.settings.ocr_clipboard = enabled
        mode = self.settings.ocr_clipboard_mode or "source"
        return enabled, mode

    def _ocr_load(self) -> None:
        """「加载模型」：把两个 ONNX 会话建起来（首次一两秒），后台做。"""
        try:
            self.root.focus_set()               # 焦点留在按钮上会画出一圈虚线
        except Exception:                       # noqa: BLE001
            pass
        self._flash_status(tr("正在加载图像识别模型…"))

        def work() -> None:
            try:
                result = self.engine.load_ocr_models()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if not result.get("ok"):
                self.events.put(("ocr_error", {"message": str(result.get("error") or "加载失败")}))
            else:
                self.events.put(("info", {"message": tr("图像识别模型已加载")}))
            self.events.put(("refresh_ocr", {}))

        threading.Thread(target=work, name="ocr-load", daemon=True).start()

    # ---------- 统计页：分通道 ----------
    def _build_stats_channels(self, parent) -> None:
        body = self._section(
            parent, "分通道统计",
            "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
            "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
            "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。")
        wrap = ttk.Frame(body, style="Card.TFrame")
        wrap.grid(row=0, column=0, columnspan=2, sticky="we")
        self.stats_channel_pie = tk.Canvas(
            wrap, width=200, height=200, highlightthickness=0, bd=0,
            bg=self.palette.surface)
        self.stats_channel_pie.pack(side="left")
        self.stats_channel_bars = tk.Canvas(
            wrap, height=200, highlightthickness=0, bd=0, bg=self.palette.surface)
        self.stats_channel_bars.pack(side="left", fill="both", expand=True, padx=(18, 0))
        self.stats_channel_bars.bind("<Configure>", lambda _e: self._refresh_stats_soon())

    def _channel_color(self, key: str) -> str:
        """每个通道一个固定的颜色：饼图、横条、控制页那列用的是同一套。"""
        p = self.palette
        if key == "speaker":
            return p.ok
        if key == "ocr":
            return STATUS_COLORS.get(p.name, STATUS_COLORS["dark"])["warn"]
        if key == "mic":
            return p.accent
        return p.text_dim

    def _refresh_channel_stats(self, summary: dict | None = None) -> None:
        pie = getattr(self, "stats_channel_pie", None)
        bars = getattr(self, "stats_channel_bars", None)
        if pie is None or bars is None:
            return
        data = (summary or {}).get("channels") or {}
        self._draw_channel_donut(data)
        self._draw_channel_bars(data)

    def _channel_rows(self, data: dict) -> list[tuple[str, str, dict]]:
        """三个通道固定三行（哪怕这一路一句都没有），顺序就是使用频率的顺序。"""
        return [(key, label, dict(data.get(key) or {})) for key, label in CHANNEL_ROWS]

    def _draw_channel_donut(self, data: dict) -> None:
        canvas = self.stats_channel_pie
        canvas.delete("all")
        p = self.palette
        size = 200
        cx = cy = size / 2
        radius = 74
        ring = 20
        rows = self._channel_rows(data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        if total <= 0:
            canvas.create_oval(cx - radius, cy - radius, cx + radius, cy + radius,
                               outline=p.track, width=ring)
            canvas.create_text(cx, cy - 6, text=tr("还没有数据"), fill=p.text_dim,
                               font=("TkDefaultFont", 10))
            canvas.create_text(cx, cy + 12, text=tr("说几句话就有了"), fill=p.text_dim,
                               font=("TkDefaultFont", 9))
            return
        # 从 12 点方向顺时针：起始角取 90 再逐段減掉，视觉上最像常见的环形图
        start = 90.0
        box = (cx - radius, cy - radius, cx + radius, cy + radius)
        drawn = 0
        for key, _label, info in rows:
            count = int(info.get("sentences") or 0)
            if count <= 0:
                continue
            extent = -360.0 * count / total
            # 只剩最后一段时补足整圈：浮点误差会留一条一像素的缝
            drawn += 1
            remaining = sum(1 for _k, _l, i in rows if int(i.get("sentences") or 0) > 0) - drawn
            if remaining == 0:
                extent = -(360.0 - (90.0 - start) % 360.0) if start != 90.0 else -360.0
            canvas.create_arc(*box, start=start, extent=extent, style="arc",
                              outline=self._channel_color(key), width=ring)
            start += extent
        canvas.create_text(cx, cy - 12, text=f"{total:,}", fill=p.text,
                           font=(BASE_FONT, 20, "bold"))
        canvas.create_text(cx, cy + 12, text=tr("总句数"), fill=p.text_dim,
                           font=(BASE_FONT, 9))

    def _draw_channel_bars(self, data: dict) -> None:
        canvas = self.stats_channel_bars
        canvas.delete("all")
        p = self.palette
        width = max(320, canvas.winfo_width())
        height = max(160, canvas.winfo_height())
        rows = self._channel_rows(data)
        total = sum(int(info.get("sentences") or 0) for _k, _l, info in rows)
        peak_stt = max([float(i.get("avg_stt_ms") or 0) for _k, _l, i in rows] + [1.0])
        peak_tr = max([float(i.get("avg_translate_ms") or 0) for _k, _l, i in rows] + [1.0])
        row_h = (height - 10) / max(1, len(rows))
        bar_x = 62
        value_w = 74
        bar_max = max(40.0, width - bar_x - value_w)
        bar_h = 7
        for index, (key, label, info) in enumerate(rows):
            y = 6 + index * row_h
            color = self._channel_color(key)
            count = int(info.get("sentences") or 0)
            share = (count / total * 100.0) if total else 0.0
            canvas.create_oval(8, y + 3, 18, y + 13, fill=color, outline="")
            canvas.create_text(24, y + 8, anchor="w", text=tr(label), fill=p.text,
                               font=(BASE_FONT, 10, "bold"))
            canvas.create_text(width - 4, y + 8, anchor="e",
                               text=(tr("{n} 句 · {pct}%").format(n=count, pct=f"{share:.0f}")
                                     if count else tr("0 句")),
                               fill=p.text_dim, font=(BASE_FONT, 9))
            for line, name, value, peak in (
                    (1, "识别", float(info.get("avg_stt_ms") or 0), peak_stt),
                    (2, "翻译", float(info.get("avg_translate_ms") or 0), peak_tr)):
                by = y + 24 + (line - 1) * (bar_h + 8)
                canvas.create_text(24, by + bar_h / 2, anchor="w", text=tr(name),
                                   fill=p.text_dim, font=(BASE_FONT, 8))
                canvas.create_rectangle(bar_x, by, bar_x + bar_max, by + bar_h,
                                        fill=p.track, outline="")
                fill_w = bar_max * (value / peak) if (peak and value) else 0.0
                if fill_w >= 1:
                    fill = color if line == 1 else _mix(color, p.surface, 0.45)
                    canvas.create_rectangle(bar_x, by, bar_x + max(2.0, fill_w),
                                            by + bar_h, fill=fill, outline="")
                canvas.create_text(width - 4, by + bar_h / 2, anchor="e",
                                   text=f"{round(value)} ms" if value else "—",
                                   fill=p.text if value else p.text_dim,
                                   font=(BASE_FONT, 8))

    # ---------- 分区卡片 ----------
    def _section(self, parent, title: str, hint: str = "") -> ttk.Frame:
        """在既有内容下方追加一个分区卡片。

        必须用 grid：同一个父容器里混用 pack 与 grid 会直接抛 TclError
        （`_scroll_tab` 的 body 已经用 grid 摆了控件）。行号从一个很大的数
        往后排，这样不用数上面到底有多少行。
        """
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        # 同一个父容器不能混用 pack 与 grid：统计页的 body 是 pack 摆的，
        # 设置页的 body 是 grid 摆的，这里按已有子控件判断，两种都支持。
        existing = []
        for getter in ("pack_slaves", "grid_slaves"):
            try:
                existing.extend(getattr(parent, getter)() or [])
            except Exception:  # noqa: BLE001
                pass
        if existing and parent.pack_slaves():
            card.pack(fill="x", pady=(14, 2))
        else:
            row = getattr(self, "_section_row", 900)
            self._section_row = row + 1
            card.grid(row=row, column=0, columnspan=2, sticky="we", pady=(14, 2))
        ttk.Label(card, text=tr(title), style="CardTitle.TLabel").pack(anchor="w")
        if hint:
            ttk.Label(card, text=tr(hint), style="CardHint.TLabel",
                      wraplength=760, justify="left").pack(anchor="w", pady=(2, 0))
        body = ttk.Frame(card, style="Card.TFrame")
        body.pack(fill="x", pady=(8, 0))
        body.columnconfigure(1, weight=1)
        return body

    def _lang_combo_row(self, body, row: int, text: str, source_attr: str,
                        target_attr: str, allow_auto: bool) -> None:
        """一行两个语言下拉：源 → 目标。值形如 "zh 中文"，保存时取第一段。"""
        self._field(body, row, text)
        holder = ttk.Frame(body, style="Card.TFrame")
        holder.grid(row=row, column=1, sticky="we", pady=3)
        values = [f"{code} {tr(name)}" for code, name in LANG_LABELS.items()]
        if allow_auto:
            values = [f"auto {tr('自动')}", *values]
        source_var = tk.StringVar()
        target_var = tk.StringVar()
        for var in (source_var, target_var):
            var.trace_add("write", lambda *_: self._schedule_save())
        setattr(self, source_attr, source_var)
        setattr(self, target_attr, target_var)
        ttk.Combobox(holder, textvariable=source_var, state="readonly", width=16,
                     values=values).pack(side="left")
        ttk.Label(holder, text="→").pack(side="left", padx=6)
        ttk.Combobox(holder, textvariable=target_var, state="readonly", width=16,
                     values=[v for v in values if not v.startswith("auto ")]
                     ).pack(side="left")

    # ---------- STT 页：扬声器通道分区 ----------
    def _build_stt_model_section(self, parent) -> None:
        """识别模型下载的入口放在 STT 页：这里是用户真正会用到的页面。"""
        body = self._section(
            parent, "语音识别模型",
            "首次使用需要下载 Qwen3-ASR 模型（约 811 MiB，可断点续传）。"
            "下载源可在下面切换；模型只影响识别，不影响翻译。")
        self._field(body, 0, "状态")
        self.model_label = ttk.Label(body, text="…")
        self.model_label.grid(row=0, column=1, sticky="w", pady=3)
        self._field(body, 1, "下载源")
        self.mirror_var = tk.StringVar()
        self.mirror_combo = ttk.Combobox(
            body, textvariable=self.mirror_var, state="readonly", width=30)
        self.mirror_combo.grid(row=1, column=1, sticky="w", pady=3)
        row = ttk.Frame(body, style="Card.TFrame")
        row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.download_btn = ttk.Button(row, text=tr("下载模型"), command=self._start_download)
        self.download_btn.pack(side="left")
        # 中断：只在真正下载时亮着。已下好的分片留在盘上，下次接着下。
        self.download_cancel_btn = RoundButton(
            row, tr("中断"), self._cancel_download, self.palette,
            kind="secondary", width=72, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.surface)
        self.download_cancel_btn.pack(side="left", padx=(8, 0))
        try:
            self.download_cancel_btn.set_enabled(False)
        except Exception:                       # noqa: BLE001
            pass
        self.load_btn = RoundButton(row, tr("加载模型"), self._start_model_load, self.palette,
                                    kind="secondary", width=118, height=32,
                                    font=(BASE_FONT, 10), bg=self.palette.surface)
        self.load_btn.pack(side="left", padx=8)
        self.progress = ttk.Progressbar(body, mode="determinate", maximum=100)
        self.progress.grid(row=3, column=0, columnspan=2, sticky="we", pady=6)
        self.model_hint = ttk.Label(body, text="", style="Dim.TLabel",
                                    wraplength=760, justify="left")
        self.model_hint.grid(row=4, column=0, columnspan=2, sticky="w")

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
            from .audio_loop import default_output_name, list_loopback_devices, list_mix_devices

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

    # ---------- 翻译页：本地翻译模型分区 ----------
    def _quant_label(self, key: str) -> str:
        info = LOCAL_QUANTS.get(key) or LOCAL_QUANTS["standard"]
        return f"{tr(info['label'])}（{info['size_text']}，显存 {info['vram_text']}）"

    def _refresh_mt_local_labels(self) -> None:
        info = LOCAL_QUANTS.get(self.settings.mt_local_quant) or LOCAL_QUANTS["standard"]
        engine_info: dict = {}
        try:
            engine_info = self.engine.local_status()
        except Exception:  # noqa: BLE001
            engine_info = {}
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            installed = bool((engine_info.get("model") or {}).get("installed"))
            percent = 100.0 if installed else float(getattr(self, "_mt_percent", 0.0) or 0.0)
            try:
                bar.configure(value=percent)
            except Exception:  # noqa: BLE001
                pass
        label = getattr(self, "mt_size_label", None)
        if label is not None:
            label.configure(text=tr("文件 {size} · 加载后约占用 {vram} 显存").format(
                size=info["size_text"], vram=info["vram_text"]))
        var = getattr(self, "mt_quant_var", None)
        if var is not None:
            var.set(self._quant_label(self.settings.mt_local_quant))
        state = getattr(self, "mt_state_label", None)
        if state is not None:
            info = engine_info
            model = info.get("model") or {}
            runtime = info.get("runtime") or {}
            service = info.get("service") or {}
            parts = [
                tr("模型已下载") if model.get("installed") else tr("模型未下载"),
                tr("运行时已安装") if runtime.get("installed") else tr("运行时未安装"),
                (tr("服务运行中（端口 {port}）").format(port=service.get("port", 0))
                 if service.get("running") else tr("服务未运行")),
            ]
            state.configure(text=" · ".join(parts))

    def _mt_local_notice(self, action: str) -> None:
        """下载/加载/卸载入口。运行时与模型下载的落地实现排在下一批。"""
        text = {
            "download": tr("需要先下载推理运行时（约 30 MB），再下载模型文件。"),
            "load": tr("加载需要已下载的模型与运行时；这一版先把界面与配置接好。"),
            "unload": tr("当前没有已加载的本地模型。"),
        }.get(action, "")
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass
        log.info("本地翻译模型：%s", action)

    # ---------- 本地翻译模型：下载 / 加载 / 卸载 ----------
    def _apply_local_visibility(self) -> None:
        """「使用本地翻译模型」开关：云端那三行与本地那一块互斥显示。"""
        var = self.vars.get("mt_local_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.mt_local_enabled)
        for label, widget in getattr(self, "_remote_rows", []):
            try:
                holder = label.master
                holder.grid_remove() if enabled else holder.grid()
            except Exception:                   # noqa: BLE001
                pass
            try:
                widget.grid_remove() if enabled else widget.grid()
            except Exception:                   # noqa: BLE001
                pass
        local = getattr(self, "mt_local_frame", None)
        if local is not None:
            try:
                local.grid() if enabled else local.grid_remove()
            except Exception:                   # noqa: BLE001
                pass

    def _sync_engine_widgets(self) -> None:
        """把 settings 里那套端点写回控件（本地/云端切换之后调用）。"""
        preset = ENGINE_PRESETS.get(self.settings.engine) or ENGINE_PRESETS[ENGINE_INDEX]
        var = getattr(self, "engine_var", None)
        if var is not None:
            try:
                var.set(tr(preset["label"]))
            except Exception:                   # noqa: BLE001
                pass
        for key in ("base_url", "model", "api_key"):
            widget_var = self.vars.get(key)
            if widget_var is not None:
                try:
                    widget_var.set(getattr(self.settings, key, ""))
                except Exception:               # noqa: BLE001
                    pass

    def _switch_translate_profile(self, local: bool) -> None:
        """开关一动就把端点配置换过去：云端那份先记住，切回来原样还原。"""
        if local:
            if self.settings.engine != ENGINE_LOCAL:
                self._remote_profile = {
                    "engine": self.settings.engine,
                    "base_url": self.settings.base_url,
                    "model": self.settings.model,
                    "api_key": self.settings.api_key,
                }
            self.settings.apply_engine_preset(ENGINE_LOCAL)
        else:
            saved = getattr(self, "_remote_profile", None) or {"engine": ENGINE_INDEX}
            self.settings.apply_engine_preset(saved.get("engine") or ENGINE_INDEX)
            for field in ("base_url", "model", "api_key"):
                value = saved.get(field)
                if value:
                    setattr(self.settings, field, value)
        self._sync_engine_widgets()
        self._schedule_save()

    def _mt_local_download(self) -> None:
        import threading

        if getattr(self, "_mt_downloading", False):
            return
        self._mt_downloading = True
        # 每次下载一个全新的事件：上一次按过中断不能把这一次立刻掐掉
        self._mt_cancel = threading.Event()
        cancel = self._mt_cancel
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(True)
        quant = self.settings.mt_local_quant

        def reporter(stage: str):
            def progress(have: int, total: int) -> None:
                self.events.put(("mt_local_bytes",
                                 {"stage": stage, "have": have, "total": total}))
            return progress

        def work() -> None:
            from .models import DownloadCanceled

            try:
                from .local_models import download_model, ensure_runtime

                payload = {"step": "runtime"}
                self.events.put(("mt_local_progress", payload))
                runtime = ensure_runtime(reporter("runtime"), cancel=cancel)
                payload = {"step": "model"}
                self.events.put(("mt_local_progress", payload))
                model = download_model(quant, reporter("model"), cancel=cancel)
                self.events.put(("mt_local_done", {"ok": True, "runtime": runtime,
                                                   "model": model}))
            except DownloadCanceled:
                self.events.put(("mt_local_done",
                                 {"ok": False, "canceled": True, "error": tr("已中断")}))
            except Exception as exc:            # noqa: BLE001
                self.events.put(("mt_local_done", {"ok": False, "error": str(exc)}))

        threading.Thread(target=work, name="mt-local-download", daemon=True).start()
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=0)
            except Exception:                   # noqa: BLE001
                pass
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            try:
                text_label.configure(text="0%")
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=tr("正在下载推理运行时（约 30 MB）…"))
        except Exception:  # noqa: BLE001
            pass

    def _mt_local_cancel(self) -> None:
        """中断本地模型/运行时的下载：已下好的部分保留，下次续传。"""
        event = getattr(self, "_mt_cancel", None)
        if event is None or not getattr(self, "_mt_downloading", False):
            return
        event.set()
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(False)
        label = getattr(self, "mt_progress_text", None)
        if label is not None:
            try:
                label.configure(text=tr("正在中断…（已下好的部分会保留）"))
            except Exception:                   # noqa: BLE001
                pass

    def _mt_local_load(self) -> None:
        import threading

        if getattr(self, "_mt_loading", False):
            return
        self._mt_loading = True

        def work() -> None:
            try:
                result = self.engine.load_local_model()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            self.events.put(("mt_local_load_done", result))

        threading.Thread(target=work, name="mt-local-load", daemon=True).start()
        try:
            self.status_label.configure(text=tr("正在加载本地模型（首次约 3~8 秒）…"))
        except Exception:  # noqa: BLE001
            pass

    def _mt_local_unload(self) -> None:
        result = self.engine.unload_local_model()
        self._mt_loading = False
        self._refresh_mt_local_labels()
        try:
            self.status_label.configure(
                text=(
                    tr("已卸载本地模型") if result.get("was_running")
                    else tr("当前没有已加载的本地模型。")
                )
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_mt_local_progress(self, payload: dict) -> None:
        step = (payload or {}).get("step")
        self._mt_stage = step
        text = tr("正在下载推理运行时（约 30 MB）…") if step == "runtime" else tr(
            "正在下载模型文件（1.13~1.45 GB，取决于档位）…")
        bar = getattr(self, "mt_progress", None)
        if bar is not None:                     # 换阶段：条归零，别让 100% 挂着
            try:
                bar.configure(value=0)
            except Exception:                   # noqa: BLE001
                pass
        try:
            self.status_label.configure(text=text)
        except Exception:                       # noqa: BLE001
            pass

    def _on_mt_local_bytes(self, payload: dict) -> None:
        """下载字节进度：进度条 + 「阶段 已下/总量 MB · 百分比」。"""
        stage = payload.get("stage") or getattr(self, "_mt_stage", "")
        total = max(1, int(payload.get("total") or 1))
        have = int(payload.get("have") or 0)
        percent = min(100.0, have / total * 100.0)
        self._mt_percent = percent            # 换主题时按这个值画回去
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=percent)
            except Exception:                   # noqa: BLE001
                pass
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            name = tr("推理运行时") if stage == "runtime" else tr("模型文件")
            try:
                text_label.configure(
                    text=f"{name} {have / 1048576:.1f} / "
                         f"{total / 1048576:.1f} MB · {percent:.0f}%")
            except Exception:                   # noqa: BLE001
                pass

    def _on_mt_local_done(self, payload: dict) -> None:
        self._mt_downloading = False
        self._mt_cancel = None
        if hasattr(self, "mt_cancel_btn"):
            self.mt_cancel_btn.set_enabled(False)
        bar = getattr(self, "mt_progress", None)
        if bar is not None:
            try:
                bar.configure(value=100 if payload.get("ok") else 0)
            except Exception:                   # noqa: BLE001
                pass
        canceled = bool(payload.get("canceled"))
        self._mt_percent = 100.0 if payload.get("ok") else 0.0
        text_label = getattr(self, "mt_progress_text", None)
        if text_label is not None:
            try:
                if payload.get("ok"):
                    text_label.configure(text="")
                elif canceled:
                    text_label.configure(text=tr("已中断（下次从断点继续）"))
                else:
                    text_label.configure(text=tr("下载失败：{err}").format(
                        err=str(payload.get("error"))[:80]))
            except Exception:                   # noqa: BLE001
                pass
        self._refresh_mt_local_labels()
        if canceled:
            try:
                self.status_label.configure(text=tr("已中断本地模型的下载"))
            except Exception:                   # noqa: BLE001
                pass
            return
        if payload.get("ok"):
            runtime = payload.get("runtime") or {}
            model = payload.get("model") or {}
            text = tr("下载完成：运行时 {tag}，模型 {size}").format(
                tag=runtime.get("tag") or tr("已安装"),
                size=f"{int(model.get('bytes', 0)) / 1073741824:.2f} GB")
        else:
            text = tr("下载失败：{err}").format(err=str(payload.get("error"))[:90])
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass

    def _on_mt_local_load_done(self, payload: dict) -> None:
        self._mt_loading = False
        self._refresh_mt_local_labels()
        if payload.get("ok"):
            self.settings.apply_engine_preset("local")
            self.settings.base_url = payload.get("base_url") or self.settings.base_url
            self._schedule_save()
            if hasattr(self, "engine_var"):
                self.engine_var.set(tr(ENGINE_PRESETS["local"]["label"]))
                if hasattr(self, "vars"):
                    self.vars["base_url"].set(self.settings.base_url)
                    self.vars["model"].set(self.settings.model)
            text = tr("本地翻译服务已就绪（端口 {port}，{s} 秒）").format(
                port=payload.get("port", 0), s=payload.get("ready_s", 0))
        else:
            text = tr("加载失败：{err}").format(err=str(payload.get("error"))[:90])
        try:
            self.status_label.configure(text=text)
        except Exception:  # noqa: BLE001
            pass

    # ---------- OCR 页 ----------
    def _build_ocr(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 默认关闭。开关只管「准不准用」；识别本身是一次性的：
        # 按一次快捷键 = 框一次 + 识别一次，识别完就停。
        self._check(parent, 0, "ocr_enabled", "启用图像文字识别")

        body = ttk.Frame(parent)
        body.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        body.columnconfigure(1, weight=1)
        self.ocr_body = body

        self._hint(body, 0, "按快捷键 → 整屏变暗 → 拖出矩形松手：只识别这一次，识别完就停，"
                            "不会一直盯着屏幕，也不记住上次框在哪里。")
        self._field(body, 1, "框选并识别")
        pick_row = ttk.Frame(body)
        pick_row.grid(row=1, column=1, sticky="w", pady=3)
        RoundButton(pick_row, tr("框选并识别一次"), self._ocr_pick_region, self.palette,
                    kind="secondary", width=150, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        ttk.Label(pick_row, text=tr("快捷键在「关于」页配置"),
                  style="CardHint.TLabel").pack(side="left", padx=(10, 0))

        self._field(body, 2, "识别语言")
        self.ocr_lang_var = tk.StringVar()
        self.ocr_lang_var.trace_add("write", lambda *_: self._schedule_save())
        self.ocr_lang_combo = ttk.Combobox(
            body, textvariable=self.ocr_lang_var, state="readonly", width=30,
            values=[f"auto {tr('自动')}"] +
                   [f"{code} {tr(name)}" for code, name in LANG_LABELS.items()])
        self.ocr_lang_combo.grid(row=2, column=1, sticky="w", pady=3)
        self._check(body, 3, "ocr_translate", "识别后翻译（关掉只显示原文）")
        self._check(body, 4, "ocr_clipboard", "识别后写入剪贴板")
        self._field(body, 5, "剪贴板内容")
        self.ocr_clip_var = tk.StringVar()
        self.ocr_clip_var.trace_add("write", lambda *_: self._on_ocr_clip_change())
        self.ocr_clip_combo = ttk.Combobox(
            body, textvariable=self.ocr_clip_var, state="readonly", width=18,
            values=[tr(OCR_CLIP_LABELS[k]) for k in ("source", "translation")])
        self.ocr_clip_combo.grid(row=5, column=1, sticky="w", pady=3)
        self.ocr_state_label = ttk.Label(body, text="", style="CardHint.TLabel")
        self.ocr_state_label.grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # ---- 图像识别模型：整块（标题 → 路径）套一个外框 ----
        panel = tk.Frame(body, bg=self.palette.bg, highlightthickness=1,
                         highlightbackground=self.palette.border)
        panel.grid(row=7, column=0, columnspan=2, sticky="we", pady=(16, 2))
        card = ttk.Frame(panel)
        card.pack(fill="both", expand=True, padx=12, pady=10)
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text=tr("图像识别模型"), style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")

        # 说明文字跟着容器宽度重排（写死 wraplength 会在「合计约 29.6 / MB」处断句）
        hint = tk.Label(
            card, text=tr("下载源已核实（魔搭社区，Apache-2.0）：检测 9.4 MB + 识别 20.2 MB，"
                          "合计约 29.6 MB；下载后自动提取字符表（18708 个字符）。"),
            bg=self.palette.bg, fg=self.palette.text_dim, anchor="w",
            justify="left", font=(BASE_FONT, 9), wraplength=700)
        hint.grid(row=1, column=0, columnspan=2, sticky="we", pady=(2, 8))
        card.bind("<Configure>",
                  lambda e: hint.configure(wraplength=max(200, e.width - 24)))

        self._field(card, 2, "状态")
        self.ocr_model_label = ttk.Label(card, text="…")
        self.ocr_model_label.grid(row=2, column=1, sticky="w", pady=3)
        self._field(card, 3, "下载源")
        self.ocr_source_var = tk.StringVar(value=tr("ModelScope 魔搭（魔搭社区，已核实）"))
        self.ocr_source_combo = ttk.Combobox(
            card, textvariable=self.ocr_source_var, state="readonly", width=32,
            values=[tr("ModelScope 魔搭（魔搭社区，已核实）")])
        self.ocr_source_combo.grid(row=3, column=1, sticky="w", pady=3)
        buttons = ttk.Frame(card)
        buttons.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 2))
        # takefocus=False：点完不要留一圈蓝色虚线（那是 ttk 的键盘焦点框）
        self.ocr_download_btn = ttk.Button(buttons, text=tr("下载模型"), takefocus=False,
                                           command=self._ocr_download)
        self.ocr_download_btn.pack(side="left")
        # 中断：四个文件是挨着下的，中断后已下好的留着，下次只补缺的那个
        self.ocr_cancel_btn = ttk.Button(buttons, text=tr("中断"), takefocus=False,
                                         command=self._ocr_cancel_download, state="disabled")
        self.ocr_cancel_btn.pack(side="left", padx=(8, 0))
        self.ocr_load_btn = ttk.Button(buttons, text=tr("加载模型"), takefocus=False,
                                       command=self._ocr_load)
        self.ocr_load_btn.pack(side="left", padx=(8, 0))
        self.ocr_progress = ttk.Progressbar(card, mode="determinate", maximum=100)
        self.ocr_progress.grid(row=5, column=0, columnspan=2, sticky="we", pady=(4, 2))
        self.ocr_progress_text = ttk.Label(card, text="", style="CardHint.TLabel")
        self.ocr_progress_text.grid(row=6, column=0, columnspan=2, sticky="w")
        self.ocr_progress_text.grid_remove()    # 没在下载时不占那一行高度
        self.ocr_model_path = ttk.Label(card, text="", style="Dim.TLabel",
                                        wraplength=760, justify="left")
        self.ocr_model_path.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._refresh_ocr_labels()

    def _apply_ocr_visibility(self) -> None:
        """关闭时整页只剩那个开关：状态行、配置、模型区全部收起。"""
        body = getattr(self, "ocr_body", None)
        if body is None:
            return
        var = self.vars.get("ocr_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
        try:
            body.grid() if enabled else body.grid_remove()
        except Exception:                       # noqa: BLE001
            pass
        self._scroll_to_top(getattr(self, "tab_ocr", None))

    def _ocr_notice(self, action: str) -> None:
        try:
            self.status_label.configure(
                text=tr("图像识别需要下载检测与识别两个模型文件（约 29.6 MB）。"))
        except Exception:  # noqa: BLE001
            pass
        log.info("图像识别模型：%s", action)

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
            from .pinbox import PinBox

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
            from .screen import virtual_screen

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
            from .pinbox import PinBox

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
        from .pinbox import PinStyle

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
        from .pinbox import PinStyle, default_size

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

    # ---------- 热词表页 ----------
    def _build_hotwords(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 关闭状态这一页只有开关本身（和图像识别页一个规矩）
        self._check(parent, 0, "hotword_enabled", "启用热词表")

        body = ttk.Frame(parent)
        body.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        body.columnconfigure(1, weight=1)
        self.hotword_body = body

        self._hint(body, 0, "热词只作用于识别阶段：它决定 ASR 把你的口语听成哪个写法"
                            "（小玲 → 小绫、同古何人 → 桐谷和人），不改变翻译层怎么译。")

        self._field(body, 1, "热词表", sticky="nw")
        box = ttk.Frame(body)
        box.grid(row=1, column=1, sticky="we", pady=3)
        self.hotword_text = tk.Text(box, height=12, wrap="none", relief="flat", bd=0,
                                    highlightthickness=1,
                                    highlightbackground=self.palette.border,
                                    font=(BASE_FONT, 11), padx=8, pady=6,
                                    bg=self.palette.surface, fg=self.palette.text,
                                    insertbackground=self.palette.text)
        self.hotword_text.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.hotword_text.yview)
        bar.pack(side="right", fill="y")
        self.hotword_text.configure(yscrollcommand=bar.set)
        self.hotword_text.bind("<KeyRelease>", lambda _e: self._on_hotword_edit())
        self.hotword_text.bind("<FocusOut>", lambda _e: self._schedule_save())

        self.hotword_count = tk.Label(body, text="", anchor="w", justify="left",
                                      bg=self.palette.bg, fg=self.palette.text_dim,
                                      font=(BASE_FONT, 10))
        self.hotword_count.grid(row=2, column=0, columnspan=2, sticky="we", pady=(4, 2))
        self.hotword_state = tk.Label(body, text="", anchor="w", justify="left",
                                      bg=self.palette.bg, fg=self.palette.text_dim,
                                      font=(BASE_FONT, 10), wraplength=880)
        self.hotword_state.grid(row=3, column=0, columnspan=2, sticky="we", pady=(0, 6))

        row = ttk.Frame(body)
        row.grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        RoundButton(row, "填入示例", self._fill_hotword_example, self.palette,
                    kind="secondary", width=104, height=32,
                    font=(BASE_FONT, 10), bg=self.palette.bg).pack(side="left")
        RoundButton(row, "清空", self._clear_hotwords, self.palette, kind="ghost",
                    width=76, height=32, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=8)
        # 「保存」：默认灰着（没有改动），一改就亮成主色 —— 用户能一眼看出
        # 「我改的东西生效了没有」，比一个永远亮着的「立即生效」清楚。
        self.hotword_save_btn = RoundButton(
            row, tr("保存"), self._apply_hotwords_now, self.palette,
            kind="primary", width=104, height=32,
            font=(BASE_FONT, 10, "bold"), bg=self.palette.bg)
        self.hotword_save_btn.pack(side="left")
        self.hotword_dirty_hint = tk.Label(
            row, text="", anchor="w", bg=self.palette.bg,
            fg=self.palette.text_dim, font=(BASE_FONT, 10))
        self.hotword_dirty_hint.pack(side="left", padx=(10, 0))
        self._hotword_dirty = False
        self._set_hotword_dirty(False)

        self._hint(body, 5, "一行一个，也认逗号 / 顿号 / 分号；先写的更优先"
                            "（词表按顺序进解码上下文）。")
        self._hint(body, 6, f"建议 40~60 条以内。实测 cpu 后端每多 1 条约 +45 ms 预填充："
                            f"10 条 1.56 s、40 条 2.89 s、120 条 8.8 s（裸跑 1.43 s，4.3 s 音频）；"
                            f"vulkan 后端几乎不涨。超过 {HOTWORD_MAX} 条只取前 {HOTWORD_MAX} 条，"
                            f"单条超过 40 字会被丢掉。")
        self._hint(body, 7, "只放名词：朋友昵称、人名、游戏名、平台名。别放整句 —— "
                            "热词是偏置不是替换，放句子只会白付预填充时间。")
        self._refresh_hotword_status()
        self._apply_hotword_visibility()

    def _apply_hotword_visibility(self) -> None:
        """热词表开关关闭时，这一页只剩开关本身。"""
        body = getattr(self, "hotword_body", None)
        if body is None:
            return
        var = self.vars.get("hotword_enabled")
        enabled = bool(var.get()) if var is not None else bool(self.settings.hotword_enabled)
        try:
            body.grid() if enabled else body.grid_remove()
        except Exception:                       # noqa: BLE001
            pass
        self._scroll_to_top(getattr(self, "tab_hotword", None))

    def _set_hotword_dirty(self, dirty: bool) -> None:
        """热词表有没有没保存的改动：按钮亮/灰 + 旁边一句话。"""
        self._hotword_dirty = bool(dirty)
        button = getattr(self, "hotword_save_btn", None)
        if button is not None:
            try:
                button.set_enabled(self._hotword_dirty)
            except Exception:                   # noqa: BLE001
                pass
        hint = getattr(self, "hotword_dirty_hint", None)
        if hint is not None:
            try:
                hint.configure(text=tr("有改动，点「保存」生效") if self._hotword_dirty
                               else tr("已保存"))
            except Exception:                   # noqa: BLE001
                pass

    def _on_hotword_edit(self) -> None:
        self._refresh_hotword_status()
        self._set_hotword_dirty(True)
        self._schedule_save()

    def _hotword_terms(self) -> list[str]:
        if not hasattr(self, "hotword_text"):
            return []
        return parse_hotwords(self.hotword_text.get("1.0", "end"))

    def _fill_hotword_example(self) -> None:
        self.hotword_text.delete("1.0", "end")
        self.hotword_text.insert("1.0", HOTWORD_EXAMPLE)
        self._on_hotword_edit()

    def _clear_hotwords(self) -> None:
        self.hotword_text.delete("1.0", "end")
        self._on_hotword_edit()

    def _apply_hotwords_now(self) -> None:
        """立即推给已加载的会话：不用重载模型，下一轮解码就用新表。"""
        try:
            self.settings = self._collect()
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
        info: dict = {}
        try:
            info = self.engine.apply_hotwords()
        except Exception as exc:  # noqa: BLE001
            log.info("推送热词表失败：%s", exc)
        self._refresh_hotword_status(info)
        count = info.get("count", len(self._hotword_terms()))
        self._set_hotword_dirty(False)
        if info.get("loaded"):
            self.status_label.configure(text=tr("热词表已生效：{n} 条", n=count))
        else:
            self.status_label.configure(
                text=tr("已保存；模型未加载，热词表会在下次加载时带上"))

    def _refresh_hotword_status(self, info: dict | None = None) -> None:
        if not hasattr(self, "hotword_count"):
            return
        terms = self._hotword_terms()
        count = len(terms)
        if count > HOTWORD_WARN:
            text = (f"已输入 {count} 条 · 偏多：建议 40~60 条以内"
                    f"（cpu 后端每多一条约 +45 ms 预填充）")
            color = self.palette.danger
        else:
            text = f"已输入 {count} 条 · 建议 40~60 条以内"
            color = self.palette.text_dim
        extra = [f"实际生效 {min(count, HOTWORD_MAX)} 条" if count > HOTWORD_MAX else ""]
        self.hotword_count.configure(text=" · ".join(x for x in [text, *extra] if x),
                                     fg=color)

        enabled = True
        var = self.vars.get("hotword_enabled")
        if var is not None:
            try:
                enabled = bool(var.get())
            except tk.TclError:
                enabled = True
        asr = self.engine.asr
        if not enabled:
            state = "已关闭：整张表不生效（内容保留，勾上就恢复）。"
        elif asr is None:
            state = "模型未加载：下次加载时带上这张表。"
        elif getattr(asr, "supports_vocabulary", False):
            state = (f"已生效：当前会话在用 {len(asr.hotwords)} 条热词，"
                     f"改完直接热更新，不用重载模型。")
        else:
            state = "当前模型没有 vocabulary 能力，热词表不会生效（换支持该能力的模型才会变）。"
        self.hotword_state.configure(text=state)

    # ---------- 翻译页 ----------
    def _build_translate(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 本地 / 云端 是两套互斥的端点配置：开关放在最上面，一拨连配置一起换，
        # 底下「接口地址 / 模型名 / API Key」跟着换成本地那套或云端那套。
        self._check(parent, 0, "mt_local_enabled", "使用本地翻译模型（关闭走云端端点）")

        self._field(parent, 1, "翻译引擎")
        self.engine_var = tk.StringVar()
        self.engine_var.trace_add("write", lambda *_: self._schedule_save())
        self.engine_combo = ttk.Combobox(
            parent, textvariable=self.engine_var, state="readonly", width=46,
            values=[tr(ENGINE_PRESETS[k]["label"]) for k in ENGINE_PRESETS],
        )
        self.engine_combo.grid(row=1, column=1, sticky="we", pady=3)
        self.engine_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_engine_change())

        # 云端三项：本地模式下整行收起。直接摆在这张网格里，标签列才和上面那行对齐
        # （塞进子 Frame 会自己另起一套列宽，两行输入框就会错开）。
        self._remote_rows = [
            self._labelled_entry(parent, 2, "接口地址 base_url", "base_url", 46),
            self._labelled_entry(parent, 3, "模型名", "model", 46),
            self._labelled_entry(parent, 4, "API Key", "api_key", 46, show="*"),
        ]

        # 本地模型块：整块一个 Frame，标签列宽对齐到上面那张网格
        local = ttk.Frame(parent)
        local.grid(row=5, column=0, columnspan=2, sticky="we", pady=(2, 0))
        local.columnconfigure(1, weight=1)
        self.mt_local_frame = local
        self.mt_local_body = local
        self._field(local, 0, "本地模型")
        self.mt_quant_var = tk.StringVar()
        self.mt_quant_var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(local, textvariable=self.mt_quant_var, state="readonly", width=46,
                     values=[self._quant_label(key) for key in LOCAL_QUANTS]
                     ).grid(row=0, column=1, sticky="we", pady=3)
        self.mt_size_label = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_size_label.grid(row=1, column=1, sticky="w", pady=(0, 4))
        row = ttk.Frame(local)
        row.grid(row=2, column=1, sticky="w", pady=(4, 0))
        RoundButton(row, tr("下载模型"), self._mt_local_download, self.palette,
                    kind="ghost", width=110, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left")
        # 中断：运行时和模型文件分两段下，中断在哪一段都只丢当前那一小段
        self.mt_cancel_btn = RoundButton(
            row, tr("中断"), self._mt_local_cancel, self.palette,
            kind="secondary", width=76, height=30, font=(BASE_FONT, 10),
            bg=self.palette.bg)
        self.mt_cancel_btn.pack(side="left", padx=(8, 0))
        self.mt_cancel_btn.set_enabled(False)
        RoundButton(row, tr("加载模型"), self._mt_local_load, self.palette,
                    kind="ghost", width=110, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(8, 0))
        RoundButton(row, tr("卸载"), self._mt_local_unload, self.palette,
                    kind="ghost", width=90, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(8, 0))
        self.mt_progress = ttk.Progressbar(local, mode="determinate", maximum=100)
        self.mt_progress.grid(row=3, column=0, columnspan=2, sticky="we", pady=(8, 2))
        self.mt_progress_text = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_progress_text.grid(row=4, column=0, columnspan=2, sticky="w")
        self.mt_state_label = ttk.Label(local, text="", style="CardHint.TLabel")
        self.mt_state_label.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.mt_warn_label = tk.Label(
            local, text=tr("注意：本地模型常驻显存，与语音识别同时使用约需 2.6 GB；"
                          "六吉字节显卡运行 VRChat 时可能不足，建议需要时再加载。"),
            fg=self.palette.danger, bg=self.palette.bg, anchor="w", justify="left",
            wraplength=760, font=(BASE_FONT, 9))
        self.mt_warn_label.grid(row=6, column=0, columnspan=2, sticky="we", pady=(8, 0))

        self._field(parent, 6, "源语言 → 目标语言")
        lang_row = ttk.Frame(parent)
        lang_row.grid(row=6, column=1, sticky="we", pady=3)
        self.source_var = tk.StringVar()
        self.target_var = tk.StringVar()
        for var in (self.source_var, self.target_var):
            var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(lang_row, textvariable=self.source_var, state="readonly", width=12,
                     values=[f"{code} {tr(name)}" for code, name in LANG_LABELS.items()]
                     ).pack(side="left")
        ttk.Label(lang_row, text="→").pack(side="left", padx=6)
        self.target_combo = ttk.Combobox(
            lang_row, textvariable=self.target_var, state="readonly", width=12,
            values=[f"{code} {tr(name)}" for code, name in LANG_LABELS.items()])
        self.target_combo.pack(side="left")
        RoundButton(lang_row, tr("添加语言"), self._add_custom_language, self.palette,
                    kind="ghost", width=100, height=30, radius=8,
                    font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="left", padx=(10, 0))

        self._field(parent, 7, "并发 / 并条句数")
        pair_row = ttk.Frame(parent)
        pair_row.grid(row=7, column=1, sticky="w", pady=3)
        self._spin_in(pair_row, "concurrency", 1, 4, 1)
        self._spin_in(pair_row, "batch_sentences", 1, 5, 1)
        # 「前文句数」光看名字猜不出 0/1/2 各是什么效果，挂个问号说清楚
        ttk.Label(pair_row, text="前文句数").pack(side="left", padx=(10, 0))
        self._help_dot(pair_row, HELP_TIPS["前文句数"]).pack(side="left", padx=(4, 4))
        self._spin_in(pair_row, "context_sentences", 0, 3, 1)

        self._field(parent, 8, "短句并条上限字数")
        self._spin(parent, 8, "merge_below_chars", 0, 200, 10)
        self._field(parent, 9, "单条最短停留秒")
        self._spin(parent, 9, "min_interval_s", 0.5, 30, 0.5)
        self._field(parent, 10, "请求超时秒")
        self._spin(parent, 10, "timeout_s", 2, 60, 1)
        self._check(parent, 11, "show_source", "译文后面带上原文（译文 (原文)）")
        self._field(parent, 12, "自定义系统提示词（留空用内置）", sticky="nw")
        self.prompt_text = tk.Text(parent, height=3, wrap="word", relief="flat", bd=0,
                                   highlightthickness=1,
                                   highlightbackground=self.palette.border,
                                   font=(BASE_FONT, 11), padx=8, pady=6,
                                   bg=self.palette.surface, fg=self.palette.text,
                                   insertbackground=self.palette.text)
        self.prompt_text.grid(row=12, column=1, sticky="we", pady=3)
        self.prompt_text.bind("<FocusOut>", lambda _e: self._schedule_save())
        self._hint(parent, 13, "Index-Translate 是免费公开端点、不校验 Key；换成自己的网关时改 "
                              "base_url/model 即可。本地模型那套地址/模型名由开关自动切换。")

        # 对齐：本地那块是独立容器，把它的标签列宽对齐到上面这张网格的标签列。
        # 用 grid_bbox 而不是 winfo_reqwidth：标签格的 padx 也算进去了，差 10 px
        # 就会看出一整列控件错位。
        try:
            parent.update_idletasks()
            widest = 0
            for row in range(14):
                bbox = parent.grid_bbox(column=0, row=row)
                if bbox and bbox[2]:
                    widest = max(widest, bbox[2])
            if widest:
                local.columnconfigure(0, minsize=widest)
        except Exception:                       # noqa: BLE001
            pass
        self._refresh_mt_local_labels()
        self._apply_local_visibility()

    def _pending_iso_langs(self) -> list[tuple[str, str, str]]:
        """还没进语言下拉框的 ISO 语种（内置的、已经加过的都排除）。"""
        taken = {str(code).lower() for code in LANG_LABELS}
        return [(code, en, cn) for code, en, cn in ISO_LANGS
                if code.lower() not in taken]

    def _add_custom_language(self) -> None:
        """添加语言：从 ISO 639-1 全表里**下拉选**，不用自己敲代码和名字。

        内置表只列了翻译端点见过的语种；语言有 180 多种，让用户手打代码既容易写错，
        也记不住。所以这里直接把全表摆成一个下拉框，选完就加进语言表 ——
        加完重建一次界面，「源语言 / 目标语言」两个下拉框里立刻能选到。
        """
        pending = self._pending_iso_langs()
        if not pending:
            self.status_label.configure(text=tr("内置列表已经包含全部 ISO 语言"))
            return
        palette = self.palette
        labels = [f"{code} · {(cn or en)}" for code, en, cn in pending]
        picked = {"index": -1}
        selected = {"combo": None}
        settled = {"done": False}

        def finish(ok: bool) -> None:
            if settled["done"]:
                return
            settled["done"] = True
            combo = selected["combo"]
            if ok and combo is not None and combo.current() >= 0:
                picked["index"] = combo.current()
            self.host.close(notify=False)
            if 0 <= picked["index"] < len(pending):
                self._commit_custom_language(pending[picked["index"]])

        def build(card: tk.Frame) -> None:
            tk.Label(card, text=tr("添加语言"), bg=palette.surface, fg=palette.text,
                     font=(BASE_FONT, 13, "bold"), anchor="w").pack(
                fill="x", padx=24, pady=(20, 8))
            tk.Label(card,
                     text=tr("从 ISO 639-1 全表里选一门语言，选完它就会出现在上面两个语言下拉框里。"),  # noqa: E501
                     bg=palette.surface, fg=palette.text, font=(BASE_FONT, 10),
                     justify="left", wraplength=460, anchor="w").pack(
                fill="x", padx=24)
            form = tk.Frame(card, bg=palette.surface)
            form.pack(fill="x", padx=24, pady=(14, 0))
            combo = ttk.Combobox(form, values=labels, state="readonly", width=38)
            combo.current(0)
            combo.pack(fill="x")
            selected["combo"] = combo
            buttons = tk.Frame(card, bg=palette.surface)
            buttons.pack(fill="x", padx=24, pady=(18, 18))
            RoundButton(buttons, tr("确定"), lambda: finish(True), palette,
                        kind="primary", width=112, height=34,
                        font=(BASE_FONT, 10, "bold"),
                        bg=palette.surface).pack(side="right")
            RoundButton(buttons, tr("取消"), lambda: finish(False), palette,
                        kind="ghost", width=96, height=34, font=(BASE_FONT, 10),
                        bg=palette.surface).pack(side="right", padx=(0, 8))

        # 异步：选完在 finish 里继续，不阻塞事件循环（阻塞会释放 GIL，
        # 窗口过程一回调就 Fatal Python error，见 _choice_dialog 的说明）
        self.host.show(build, width=520, anchor="center", dim=True,
                       escape=lambda: finish(False), enter=lambda: finish(True))

    def _commit_custom_language(self, entry: tuple[str, str, str]) -> None:
        """把选中的 ISO 语种写进 custom_langs，并重建界面让下拉立刻能选到。"""
        code, english, chinese = entry
        lines = [ln.strip() for ln in (self.settings.custom_langs or "").splitlines()
                 if ln.strip()]
        lines = [ln for ln in lines
                 if ln.partition("=")[0].strip().lower() != code.lower()]
        lines.append(f"{code}={english}")
        self.settings.custom_langs = chr(10).join(lines)
        refresh_languages(self.settings.custom_langs)
        self.status_label.configure(text=tr("已添加语言：{name}",
                                            name=(chinese or english)))
        self._apply_theme(self.settings.theme, force=True)   # 下拉里立刻能选

    def _labelled_entry(self, parent, row: int, text: str, key: str, width: int = 30,
                        show: str | None = None):
        """一行「标签 + 输入框」，返回两个控件：整行要隐藏时两个都得收。"""
        label = self._field(parent, row, text)
        widget = self._entry(parent, row, key, width, show)
        return label, widget

    def _spin_in(self, parent, key: str, low, high, inc=1.0, width: int = 6):
        kind = "int" if isinstance(getattr(self.settings, key), int) else "str"
        var = self._var(key, "int") if kind == "int" else self._var(key)
        widget = ttk.Spinbox(parent, from_=low, to=high, increment=inc, width=width,
                             textvariable=var)
        widget.pack(side="left")
        self.widgets[key] = widget
        return widget

    # ---------- 输出页 ----------
    def _build_output(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        self._check(parent, 0, "osc_enabled", "发送到 VRChat chatbox（OSC）")
        self._field(parent, 1, "OSC 地址 / 端口")
        osc_row = ttk.Frame(parent)
        osc_row.grid(row=1, column=1, sticky="w", pady=3)
        ttk.Entry(osc_row, textvariable=self._var("osc_host"), width=16).pack(side="left")
        ttk.Label(osc_row, text=" : ").pack(side="left")
        ttk.Spinbox(osc_row, from_=1, to=65535, width=8,
                    textvariable=self._var("osc_port", "int")).pack(side="left")
        self.osc_guide_btn = ttk.Button(osc_row, text=tr("开启步骤"),
                                       command=self._open_osc_guide)
        self.osc_guide_btn.pack(side="left", padx=(12, 0))
        self._check(parent, 2, "play_sound", "发送时播放提示音")

        ttk.Separator(parent).grid(row=3, column=0, columnspan=2, sticky="we", pady=8)
        self._check(parent, 4, "clipboard_enabled", "同时写入系统剪贴板")
        self._field(parent, 5, "剪贴板内容")
        self.clip_mode_var = tk.StringVar()
        self.clip_mode_var.trace_add("write", lambda *_: self._on_clip_change())
        ttk.Combobox(parent, textvariable=self.clip_mode_var, state="readonly", width=22,
                     values=[tr(CLIP_MODE_LABELS[k]) for k in ("translation", "source", "both")]
                     ).grid(row=5, column=1, sticky="w", pady=3)

        self._check(parent, 6, "clipboard_auto_paste", "自动粘贴到当前前台窗口（Ctrl+V）")
        self._field(parent, 7, "粘贴时机")
        self.paste_when_var = tk.StringVar()
        self.paste_when_var.trace_add("write", lambda *_: self._on_clip_change())
        ttk.Combobox(parent, textvariable=self.paste_when_var, state="readonly", width=22,
                     values=[tr(PASTE_WHEN_LABELS[k]) for k in ("session", "each")]
                     ).grid(row=7, column=1, sticky="w", pady=3)
        self._field(parent, 8, "粘贴前延迟 ms")
        self._spin_in_row(parent, 8, "clipboard_paste_delay_ms", 0, 5000, 50, 7)

        ttk.Separator(parent).grid(row=9, column=0, columnspan=2, sticky="we", pady=8)
        self._field(parent, 10, "单条字符上限")
        self._spin(parent, 10, "chunk_limit", 20, 144, 4)
        self._field(parent, 11, "翻页上限 / 每页秒")
        page_row = ttk.Frame(parent)
        page_row.grid(row=11, column=1, sticky="w", pady=3)
        self._spin_in(page_row, "page_max", 1, 40, 1)
        self._spin_in(page_row, "page_dwell_s", 1, 30, 0.5)
        self._field(parent, 12, "句间分隔")
        self.sep_var = tk.StringVar()
        self.sep_var.trace_add("write", lambda *_: self._schedule_save())
        # 三档都要列出来：nl 一句一行 / space 空格隔开 / none 直接接在后面
        # （不分行也不空格，最省字符）。选项文案跟界面语言走，所以用 tr(SEP_LABELS)。
        self.sep_combo = ttk.Combobox(parent, textvariable=self.sep_var,
                                      state="readonly", width=24,
                                      values=[tr(SEP_LABELS[k]) for k in SEP_ORDER])
        self.sep_combo.grid(row=12, column=1, sticky="w", pady=3)

        self._hint(parent, 13, "VRChat 侧要开：Action Menu → Options → OSC → Enabled。"
                              "气泡单条硬限 144 字符。")
        self._hint(parent, 14, "自动粘贴会向前台窗口发 Ctrl+V；焦点在游戏里时小心它把键吞掉，"
                              "默认关闭。")

        # 底部悬浮条单独成组，放在整页最下面：「看着不满意随手改」的一组动作，
        # 向导最后一步也指着这里。
        ttk.Separator(parent).grid(row=15, column=0, columnspan=2, sticky="we",
                                   pady=(14, 6))
        self.overlay_heading = ttk.Label(parent, text="底部悬浮条", style="H1.TLabel")
        self.overlay_heading.grid(row=16, column=0, columnspan=2, sticky="w",
                                  pady=(0, 4))
        self.overlay_switch = self._check(parent, 17, "overlay_enabled",
                                          "显示底部悬浮条（鼠标穿透）")
        self._field(parent, 18, "悬浮条尺寸")
        self.overlay_size_var = tk.StringVar()
        self.overlay_size_var.trace_add("write", lambda *_: self._on_overlay_change())
        self.overlay_size_combo = ttk.Combobox(
            parent, textvariable=self.overlay_size_var, state="readonly", width=24,
            values=[tr(OVERLAY_SIZE_LABELS[k]) for k in ("small", "medium", "large")])
        self.overlay_size_combo.grid(row=18, column=1, sticky="w", pady=3)

        self._field(parent, 19, "悬浮条主题")
        self.overlay_theme_var = tk.StringVar()
        self.overlay_theme_var.trace_add("write", lambda *_: self._on_overlay_change())
        self.overlay_theme_combo = ttk.Combobox(
            parent, textvariable=self.overlay_theme_var, state="readonly", width=24,
            values=[tr(OVERLAY_THEME_LABELS[k]) for k in ("auto", "dark", "light")])
        self.overlay_theme_combo.grid(row=19, column=1, sticky="w", pady=3)

        self._field(parent, 20, "透明度 / 底部间距")
        tweak = ttk.Frame(parent)
        tweak.grid(row=20, column=1, sticky="w", pady=3)
        self._spin_in_row(tweak, 0, "overlay_opacity", 0.3, 1.0, 0.02, 6, column=0)
        ttk.Label(tweak, text="  距底 px").grid(row=0, column=1, sticky="w", padx=(8, 4))
        self._spin_in_row(tweak, 0, "overlay_gap", 0, 400, 8, 6, column=2)
        self.overlay_tweak = tweak

        # 页尾留白：向导卡片浮在窗口底部，最后一步要指「底部悬浮条」这一组，
        # 没有这段空白就滚不动 —— 内容已经到底，红框只能缩在卡片后面。
        ttk.Frame(parent, height=200).grid(row=21, column=0, columnspan=2)

    # ---------- 日志页 ----------
    def _log_file(self) -> Path:
        return logs_dir() / "lcsay.log"

    def _build_log(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        head = ttk.Frame(parent)
        head.grid(row=0, column=0, sticky="we", pady=(0, 8))
        self.log_hint = ttk.Label(head, text="", style="Dim.TLabel")
        self.log_hint.pack(side="left")
        # 刷新 / 打开文件夹改成图标按钮：这两个动作一天点不了几次，占着一整条
        # 文字按钮反而把日志正文挤窄了；含义靠 hover 提示补足。
        IconButton(head, "refresh", lambda: self._refresh_log(force=True),
                   self.palette, size=30, bg=self.palette.bg,
                   tooltip=tr("刷新")).pack(side="right")
        IconButton(head, "folder", self._open_logs_dir, self.palette, size=30,
                   bg=self.palette.bg,
                   tooltip=tr("所在文件夹")).pack(side="right", padx=6)
        RoundButton(head, "打开日志", lambda: self._open(self._log_file()), self.palette,
                    kind="secondary", width=104, height=30, font=(BASE_FONT, 10),
                    bg=self.palette.bg).pack(side="right", padx=6)

        box = tk.Frame(parent, bg=self.palette.surface, highlightthickness=1,
                       highlightbackground=self.palette.border)
        box.grid(row=1, column=0, sticky="nsew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.log_text = tk.Text(box, wrap="none", bd=0, highlightthickness=0,
                                padx=10, pady=8,
                                bg=self.palette.surface, fg=self.palette.text,
                                selectbackground=self.palette.border,
                                font=("Consolas", 10), state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        vbar = ttk.Scrollbar(box, orient="vertical", command=self.log_text.yview)
        vbar.grid(row=0, column=1, sticky="ns")
        hbar = ttk.Scrollbar(box, orient="horizontal", command=self.log_text.xview)
        hbar.grid(row=1, column=0, sticky="we")
        self.log_text.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)

        self._log_stamp = None
        self._log_last = 0.0
        self._refresh_log(force=True)

    def _open_logs_dir(self) -> None:
        self._open(logs_dir())

    def _refresh_log(self, force: bool = False) -> None:
        """把 lcsay.log 的尾巴倒进日志页。

        只在文件变了才重画（mtime+size 做戳），所以"自动刷新"开着也不吃 CPU；
        手动点刷新用 force=True 强制读一次。
        """
        path = self._log_file()
        stat = None
        try:
            stat = path.stat()
        except OSError:
            pass
        stamp = (stat.st_mtime_ns, stat.st_size) if stat is not None else None
        if not force and stamp is not None and stamp == getattr(self, "_log_stamp", None):
            self._log_last = time.time()
            return
        self._log_stamp = stamp
        self._log_last = time.time()

        if stat is None:
            body = (
                "还没有日志文件：" + str(path) + chr(10)
                + "（第一次写盘时创建；打包成窗口程序后日志也在这里）"
            )
            hint = f"日志文件：{path}（尚未创建）"
        else:
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raw = f"读取失败：{exc}"
            lines = raw.splitlines()
            tail = lines[-LOG_TAIL_LINES:]
            body = chr(10).join(tail)
            hint = f"{path} · 共 {len(lines)} 行 · 切到本页时自动刷新"
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", body)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")            # 永远跟随最新，不再给开关
        self.log_hint.configure(text=hint)

    def _build_stats(self, parent: ttk.Frame) -> None:
        head = ttk.Frame(parent)
        head.pack(fill="x", pady=(0, 10))
        ttk.Label(head, text="统计", style="H1.TLabel").pack(side="left")
        ttk.Label(head, text="统计只记数字，不记任何文本内容。",
                  style="Dim.TLabel").pack(side="left", padx=(12, 0))
        self.stats_head = head

        cards = ttk.Frame(parent)
        cards.pack(fill="x")
        self.stats_cards = cards
        self._stat_cards = {}
        specs = [("sentences", "总句数"), ("chars_target", "总字数"),
                 ("recording", "累计说话"), ("active_days", "使用天数"),
                 ("avg_stt", "平均识别"), ("avg_translate", "平均翻译"),
                 ("guard_rejected", "守卫拦截"), ("sessions", "会话数")]
        for i, (key, label) in enumerate(specs):
            card = ttk.Frame(cards, style="Card.TFrame", padding=(14, 10))
            card.grid(row=i // 4, column=i % 4, sticky="we", padx=(0, 8), pady=(0, 8))
            value = ttk.Label(card, text="—", style="CardTitle.TLabel")
            value.pack(anchor="w")
            ttk.Label(card, text=label, style="CardHint.TLabel").pack(anchor="w")
            self._stat_cards[key] = value
        for col in range(4):
            cards.columnconfigure(col, weight=1)

        charts = ttk.Frame(parent)
        charts.pack(fill="both", expand=True, pady=(6, 0))
        self.stats_charts = charts

        left = ttk.Frame(charts)
        left.pack(side="left", fill="both", expand=True)
        ttk.Label(left, text="最近 14 天", style="Dim.TLabel").pack(anchor="w")
        self.stats_days = tk.Canvas(left, height=180, highlightthickness=0, bd=0,
                                    bg=self.palette.surface)
        self.stats_days.pack(fill="both", expand=True, pady=(6, 0))
        self.stats_days.bind("<Configure>", lambda _e: self._refresh_stats_soon())

        right = ttk.Frame(charts, width=330)
        right.pack(side="left", fill="y", padx=(18, 0))
        right.pack_propagate(False)
        ttk.Label(right, text="目标语言分布", style="Dim.TLabel").pack(anchor="w")
        self.stats_langs = tk.Canvas(right, height=180, width=310, highlightthickness=0,
                                     bd=0, bg=self.palette.surface)
        self.stats_langs.pack(fill="both", expand=True, pady=(6, 0))

        self.stats_misc = ttk.Label(parent, text="", style="Dim.TLabel", justify="left",
                                    wraplength=1040)
        self.stats_misc.pack(anchor="w", fill="x", pady=(10, 0))
        def _sync_wrap(event) -> None:
            width = max(320, event.width - 40)
            if abs(getattr(self, "_misc_wrap", 0) - width) > 8:
                self._misc_wrap = width
                self.stats_misc.configure(wraplength=width)

        parent.bind("<Configure>", _sync_wrap, add="+")

    def _refresh_stats_soon(self, delay_ms: int = 140) -> None:
        """尺寸变化时不要立刻重画图表：等稳定下来再刷一次。"""
        job = getattr(self, "_stats_after", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:                   # noqa: BLE001
                pass
        self._stats_after = self.root.after(delay_ms, self._refresh_stats)

    def _refresh_stats(self) -> None:
        self._stats_after = None
        if not hasattr(self, "_stat_cards") or getattr(self, "_stats_busy", False):
            return
        self._stats_busy = True
        try:
            self._refresh_stats_inner()
        finally:
            self._stats_busy = False

    def _refresh_stats_inner(self) -> None:
        try:
            summary = self.engine.stats.summary()
        except Exception:  # noqa: BLE001
            return
        try:
            self._refresh_channel_stats(summary)
        except Exception as exc:            # noqa: BLE001 - 统计页崩了不该连累其他页
            log.info("刷新分通道统计失败：%s", exc)

        def fmt_int(value) -> str:
            return f"{int(value or 0):,}"

        def fmt_dur(seconds: float) -> str:
            total = int(float(seconds or 0))
            hours, rest = divmod(total, 3600)
            minutes, secs = divmod(rest, 60)
            if hours:
                return f"{hours} h {minutes:02d} m"
            if minutes:
                return f"{minutes} m {secs:02d} s"
            return f"{secs} s"

        def fmt_ms(value: float) -> str:
            return f"{round(value or 0)} ms"

        cards = self._stat_cards
        cards["sentences"].configure(text=fmt_int(summary["sentences"]))
        cards["chars_target"].configure(text=fmt_int(summary["chars_target"]))
        cards["recording"].configure(text=fmt_dur(summary["recording_seconds"]))
        cards["active_days"].configure(text=fmt_int(summary["active_days"]))
        cards["avg_stt"].configure(text=fmt_ms(summary["avg_stt_ms"]))
        cards["avg_translate"].configure(text=fmt_ms(summary["avg_translate_ms"]))
        cards["guard_rejected"].configure(text=fmt_int(summary["guard_rejected"]))
        cards["sessions"].configure(text=fmt_int(summary["sessions"]))

        self._draw_day_bars(summary["recent_days"])
        self._draw_lang_bars(summary["by_target"])

        parts = [
            f"{tr('最长一次')} {fmt_dur(summary['longest_session'])}",
            f"{tr('每分钟字数')} {summary['chars_per_minute']:.0f}",
            f"{tr('最佳单日')} {summary['best_day'] or '—'} ({summary['best_day_sentences']})",
            f"{tr('重试')} {summary['retries']}",
            f"{tr('失败')} {summary['failed']}",
            f"{tr('chatbox 发送')} {summary['osc_sent']}",
            f"{tr('剪贴板写入')} {summary['clipboard_writes']}",
            f"{tr('模型加载')} {summary['model_loads']} · {summary['asr_backend'] or '—'}",
            f"{tr('首次使用')} {summary['first_used'] or '—'}",
        ]
        self.stats_misc.configure(text="   ·   ".join(parts))

    def _draw_day_bars(self, data) -> None:
        canvas = self.stats_days
        canvas.delete("all")
        width = max(240, canvas.winfo_width())
        height = max(120, canvas.winfo_height())
        p = self.palette
        pad_l, pad_r, pad_t, pad_b = 8, 8, 10, 22
        plot_w = max(10, width - pad_l - pad_r)
        plot_h = max(10, height - pad_t - pad_b)
        if not data:
            canvas.create_text(width / 2, height / 2, text=tr("还没有数据：说几句话就有了。"),
                               fill=p.text_dim, font=("TkDefaultFont", 10))
            return
        peak = max([n for _, n in data] + [1])
        slot = plot_w / len(data)
        bar_w = max(6, slot * 0.55)
        base = pad_t + plot_h
        for i, (day, count) in enumerate(data):
            x = pad_l + slot * (i + 0.5)
            bar_h = plot_h * (count / peak) if count else 0
            canvas.create_rectangle(x - bar_w / 2, base - bar_h, x + bar_w / 2, base,
                                    fill=p.accent if count else p.surface_alt, outline="")
            if count:
                canvas.create_text(x, base - bar_h - 7, text=str(count),
                                   fill=p.text_dim, font=("TkDefaultFont", 8))
            if i % 2 == 0 or i == len(data) - 1:
                canvas.create_text(x, base + 10, text=day[5:], fill=p.text_dim,
                                   font=("TkDefaultFont", 8))
        canvas.create_line(pad_l, base, pad_l + plot_w, base, fill=p.border)

    def _draw_lang_bars(self, mapping: dict) -> None:
        canvas = self.stats_langs
        canvas.delete("all")
        width = max(200, canvas.winfo_width())
        p = self.palette
        if not mapping:
            canvas.create_text(width / 2, 60, text=tr("还没有数据：说几句话就有了。"),
                               fill=p.text_dim, font=("TkDefaultFont", 10))
            return
        rows = sorted(mapping.items(), key=lambda kv: kv[1], reverse=True)[:7]
        peak = max(n for _, n in rows) or 1
        label_w, row_h = 54, 22
        bar_max = max(40, width - label_w - 46)
        for i, (code, count) in enumerate(rows):
            y = 6 + i * row_h
            canvas.create_text(4, y + 7, anchor="w", text=str(code).upper(), fill=p.text,
                               font=("TkDefaultFont", 9, "bold"))
            bar_w = max(3, bar_max * (count / peak))
            canvas.create_rectangle(label_w, y, label_w + bar_w, y + 14,
                                    fill=p.accent, outline="")
            canvas.create_text(label_w + bar_w + 8, y + 7, anchor="w", text=str(count),
                               fill=p.text_dim, font=("TkDefaultFont", 9))

    # ---------- 模型与关于 ----------
    def _build_about(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        # 这一页不放识别模型区：下载与加载都在「语音识别」页，这里连指路都不留
        # （整块清空，不出现任何模型下载或跳转到别的页的字样）。
        self._check(parent, 0, "auto_load_model", "启动时自动加载模型（不用等第一次按热键）")

        # ---- 热键：三个都在这里，其它页不再出现热键输入框 ----
        ttk.Label(parent, text=tr("热键"), style="CardTitle.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(16, 2))
        ttk.Label(parent,
                  text=tr("三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。",
                          apply=tr("应用热键")),
                  style="CardHint.TLabel", wraplength=760, justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w")

        self._hotkey_entries: dict[str, ttk.Entry] = {}
        self._hotkey_record_buttons: dict[str, RoundButton] = {}
        self._hotkey_status: dict[str, tk.Label] = {}
        for index, (key, label_text) in enumerate(HOTKEY_ROWS):
            row = 3 + index
            self._field(parent, row, label_text)
            holder = ttk.Frame(parent)
            holder.grid(row=row, column=1, sticky="w", pady=3)
            entry = ttk.Entry(holder, textvariable=self._var(key), width=22,
                              font=(BASE_FONT, 10))
            entry.pack(side="left")
            # 失焦时把写法归一：Alt+Shift 和 shift+alt 是同一组键，只留一种顺序
            entry.bind("<FocusOut>", lambda _e, k=key: self._normalize_hotkey_entry(k))
            button = RoundButton(
                holder, tr("录制"), lambda k=key: self._toggle_hotkey_record(k),
                self.palette, kind="secondary", width=82, height=30, radius=8,
                font=(BASE_FONT, 10), bg=self.palette.bg)
            button.pack(side="left", padx=(8, 0))
            # 这一行的注册结果就写在这一行后面：已生效 / 被 X 占用 / 待应用。
            # 用 tk.Label 而不是 ttk：ttk 的 foreground 只能走 style，改不了单行颜色。
            status = tk.Label(holder, text="", bg=self.palette.bg,
                              fg=self.palette.text_dim, font=(BASE_FONT, 9),
                              anchor="w", justify="left")
            status.pack(side="left", padx=(10, 0))
            self._hotkey_entries[key] = entry
            self._hotkey_record_buttons[key] = button
            self._hotkey_status[key] = status
            # 输入框一改就重算「有没有未应用的改动」：应用按钮跟着灰/蓝
            var = self.vars.get(key)
            if var is not None:
                var.trace_add("write", lambda *_a, k=key: self._on_hotkey_edit(k))
        # 兼容旧引用（录制按钮、输入框）
        self.hotkey_entry = self._hotkey_entries["hotkey"]
        self.hotkey_record_btn = self._hotkey_record_buttons["hotkey"]
        self.hotkey_row = self._hotkey_entries["hotkey"].master

        buttons = ttk.Frame(parent)
        buttons.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.hotkey_apply_btn = RoundButton(
            buttons, tr("应用热键"), self._apply_hotkeys, self.palette,
            kind="primary", width=110, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.bg)
        self.hotkey_apply_btn.pack(side="left")
        # 恢复默认走 secondary：有底色有边，看得出来是个按钮，不是一行灰字
        self.hotkey_reset_btn = RoundButton(
            buttons, tr("恢复默认"), self._reset_hotkeys, self.palette,
            kind="secondary", width=104, height=30, radius=8,
            font=(BASE_FONT, 10), bg=self.palette.bg)
        self.hotkey_reset_btn.pack(side="left", padx=(8, 0))
        ttk.Frame(parent, height=2).grid(row=7, column=0, columnspan=2)
        self._refresh_hotkey_dirty()

        self._field(parent, 8, "外观主题")
        self.theme_var = tk.StringVar(value=tr(self.palette.label))
        self.theme_var.trace_add("write", lambda *_: self._on_theme_pick())
        ttk.Combobox(parent, textvariable=self.theme_var, state="readonly", width=18,
                     values=[tr(p.label) for p in (palette_for("dark"), palette_for("light"))]
                     ).grid(row=8, column=1, sticky="w", pady=3)

        self._field(parent, 9, "界面语言")
        self.lang_var = tk.StringVar()
        self.lang_var.trace_add("write", lambda *_: self._on_lang_change())
        self.lang_combo = ttk.Combobox(
            parent, textvariable=self.lang_var, state="readonly", width=18,
            values=[f"{code} {name}" for code, name in UI_LANGUAGES])
        self.lang_combo.grid(row=9, column=1, sticky="w", pady=3)

        self._field(parent, 10, "日志级别")
        self.log_level_var = tk.StringVar()
        self.log_level_var.trace_add("write", lambda *_: self._schedule_save())
        ttk.Combobox(parent, textvariable=self.log_level_var, state="readonly", width=20,
                     values=["DEBUG", "INFO", "WARNING", "ERROR"]
                     ).grid(row=10, column=1, sticky="w")
        row = ttk.Frame(parent)
        row.grid(row=11, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Button(row, text="打开数据目录", command=lambda: self._open(data_dir())
                   ).pack(side="left")
        ttk.Button(row, text="打开日志", command=lambda: self._open(logs_dir())
                   ).pack(side="left", padx=6)
        ttk.Button(row, text=tr("首次设置向导"),
                   command=self.start_wizard).pack(side="left", padx=6)
        ttk.Label(parent, text=f"LCSAY v{__version__} · MIT License · "
                              f"Qwen3-ASR + Index-Translate",
                  style="Dim.TLabel").grid(row=12, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(parent, text="检查更新", command=self._manual_update_check
                   ).grid(row=13, column=1, sticky="w", pady=6)
        # 项目主页：GitHub 的猫头。深色主题用白的、浅色主题用深灰的 ——
        # 同一张白图在浅色按钮上会糊成一片白（实测）。
        self._github_image = self._asset_image(
            "github.png" if self.palette.name != "light" else "github-dark.png")
        RoundButton(parent, "项目主页",
                    lambda: webbrowser.open("https://github.com/lco117/LCSAY"),
                    self.palette, kind="ghost", width=146, height=36, radius=9,
                    font=(BASE_FONT, 10), bg=self.palette.bg,
                    image=self._github_image).grid(row=13, column=0, sticky="w", pady=6)

        # 页尾留白：向导第 1 步要指「界面语言」那一行，卡片浮在窗口底部 ——
        # 没有这段空白，页面滚到底时下拉栏还压在卡片后面，只能把卡片翻到顶部。
        ttk.Frame(parent, height=200).grid(row=14, column=0, columnspan=2)

    # ---------- 值 <-> 控件 ----------
    def _load_into_widgets(self) -> None:
        s = self.settings
        for key, var in self.vars.items():
            value = getattr(s, key, None)
            try:
                if isinstance(var, tk.BooleanVar):
                    var.set(bool(value))
                elif isinstance(var, tk.IntVar):
                    var.set(int(value or 0))
                else:
                    var.set("" if value is None else str(value))
            except (tk.TclError, ValueError):
                pass
        # 热键：存进去的一律是规范写法（Ctrl → Shift → Alt → Win），老配置顺手升级
        for key, _label in HOTKEY_ROWS:
            spec = canonical(getattr(s, key, "") or "") or canonical(HOTKEY_DEFAULTS[key])
            setattr(s, key, spec)
            var = self.vars.get(key)
            if var is not None:
                try:
                    var.set(spec)
                except tk.TclError:
                    pass
        self.mode_var.set(tr(MODE_LABELS.get(s.mode, MODE_LABELS["ptt"])))
        self.backend_var.set(tr(BACKEND_LABELS.get(s.asr_backend, BACKEND_LABELS["cpu"])))
        self.engine_var.set(tr(ENGINE_PRESETS.get(s.engine, ENGINE_PRESETS["index"])["label"]))
        self.source_var.set(f"{s.source_lang} {tr(LANG_LABELS.get(s.source_lang, s.source_lang))}")
        self.target_var.set(f"{s.target_lang} {tr(LANG_LABELS.get(s.target_lang, s.target_lang))}")
        self.sep_var.set(tr(SEP_LABELS.get(s.separator, SEP_LABELS["nl"])))
        self.log_level_var.set(str(s.log_level or "INFO"))
        self.lang_var.set(f"{s.ui_lang} {language_label(s.ui_lang)}")
        self.overlay_size_var.set(tr(OVERLAY_SIZE_LABELS.get(s.overlay_size, "中")))
        self.overlay_theme_var.set(tr(OVERLAY_THEME_LABELS.get(s.overlay_theme, "跟随主界面")))
        self.clip_mode_var.set(tr(CLIP_MODE_LABELS.get(s.clipboard_mode, "译文")))
        self.paste_when_var.set(PASTE_WHEN_LABELS.get(
            s.clipboard_paste_when, "会话结束时粘一次"))
        self.prompt_text.delete("1.0", "end")
        self.prompt_text.insert("1.0", s.system_prompt or "")
        self.hotword_text.delete("1.0", "end")
        self.hotword_text.insert("1.0", s.hotwords or "")
        self._refresh_hotword_status()
        self._set_hotword_dirty(False)
        speaker_src = getattr(self, "speaker_source_var", None)
        if speaker_src is not None:
            speaker_src.set(f"{s.speaker_source_lang} " + (
                tr("自动") if s.speaker_source_lang == "auto"
                else tr(LANG_LABELS.get(s.speaker_source_lang, s.speaker_source_lang))))
        speaker_dst = getattr(self, "speaker_target_var", None)
        if speaker_dst is not None:
            speaker_dst.set(
                f"{s.speaker_target_lang} "
                f"{tr(LANG_LABELS.get(s.speaker_target_lang, s.speaker_target_lang))}")
        clip_var = getattr(self, "ocr_clip_var", None)
        if clip_var is not None:
            clip_var.set(tr(OCR_CLIP_LABELS.get(s.ocr_clipboard_mode, "识别原文")))
        ocr_var = getattr(self, "ocr_lang_var", None)
        if ocr_var is not None:
            ocr_var.set(
                f"{s.ocr_source_lang} "
                f"{tr(LANG_LABELS.get(s.ocr_source_lang, s.ocr_source_lang))}")
        if hasattr(self, "_refresh_mt_local_labels"):
            self._refresh_mt_local_labels()
        if hasattr(self, "_refresh_speaker_device"):
            self._refresh_speaker_device()
        if hasattr(self, "_refresh_ocr_labels"):
            self._refresh_ocr_labels()
        if hasattr(self, "_apply_local_visibility"):
            self._apply_local_visibility()
        if hasattr(self, "_apply_ocr_visibility"):
            self._apply_ocr_visibility()
        if hasattr(self, "_apply_hotword_visibility"):
            self._apply_hotword_visibility()
        self.mirror_var.set("")
        self._refresh_devices()
        self._refresh_model_status()

    def _refresh_devices(self) -> None:
        """刷新驱动列表与麦克风列表（麦克风按当前驱动过滤）。"""
        devices = list_devices()
        self._devices = devices
        self._loading_devices = True
        try:
            hosts = []
            for device in devices:
                if device["hostapi"] not in hosts:
                    hosts.append(device["hostapi"])
            # 常用顺序靠前：WASAPI 延迟最低，其次 DirectSound、MME，WDM-KS 兼容性最差
            order = ["Windows WASAPI", "Windows DirectSound", "MME", "Windows WDM-KS"]
            hosts.sort(key=lambda h: order.index(h) if h in order else len(order))
            self.host_combo["values"] = hosts

            want = (self.settings.mic_hostapi or "").strip()
            if want not in hosts:
                current = next((d for d in devices if d["index"] == self.settings.mic_device), None)
                want = current["hostapi"] if current else (hosts[0] if hosts else "")
            if want:
                self.host_var.set(want)
            self._refresh_device_list()
        finally:
            self._loading_devices = False

    def _refresh_device_list(self) -> None:
        """按当前驱动列出麦克风（不再带 [hostapi] 后缀，也不再有同名重复项）。"""
        host = self.host_var.get()
        devices = [d for d in getattr(self, "_devices", []) if d["hostapi"] == host]
        self._host_devices = devices
        self.device_combo["values"] = [tr("系统默认")] + [
            f"{d['index']}: {d['name']}" for d in devices]
        current = self.settings.mic_device
        if current is None or current < 0:
            self.device_combo.current(0)
            return
        for i, device in enumerate(devices):
            if device["index"] == current:
                self.device_combo.current(i + 1)
                return
        self.device_combo.current(0)

    def _on_host_change(self) -> None:
        if getattr(self, "_loading_devices", False):
            return
        self.settings.mic_hostapi = self.host_var.get()
        self._refresh_device_list()
        self._schedule_save()

    def _model_hint_text(self) -> str:
        """模型区那行提示现在写的是什么（换主题时要原样搬过去）。"""
        label = getattr(self, "model_hint", None)
        if label is None:
            return ""
        try:
            return str(label.cget("text") or "")
        except Exception:                       # noqa: BLE001
            return ""

    def _restore_model_progress(self, note: str = "") -> None:
        """重建之后把下载进度条与那行提示放回去。

        正在下载：直接按下载器当前快照重画一次（不重开线程，也不从 0 开始）；
        已经下好了：满格 —— 换一次浅色主题不该看起来像「又要重下一遍」。
        """
        try:
            running = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            running = False
        if running:
            self._bar_mode = ""                 # 让 _set_progress_bar 重新设一次模式
            self._refresh_download_status()
            self._refresh_download_cancel()
            return
        try:
            present = bool(model_status()["present"])
        except Exception:                       # noqa: BLE001
            present = False
        percent = 100.0 if present else float(getattr(self, "_dl_percent", 0.0) or 0.0)
        if percent:
            self._set_progress_bar("determinate", percent)
        if note:
            try:
                self.model_hint.configure(text=note)
            except Exception:                   # noqa: BLE001
                pass

    def _refresh_model_status(self) -> None:
        status = model_status()
        mirrors = status["mirrors"]
        self.mirror_combo["values"] = [tr(m["label"]) for m in mirrors]
        if not self.mirror_var.get():
            self.mirror_var.set(tr(mirrors[0]["label"]))
        downloading = False
        try:
            downloading = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            downloading = False
        if downloading:
            # 下载线程才是这条提示的主人：这里只把按钮状态摆对，别去改进度条
            self.model_label.configure(text=tr("正在下载 · {size}", size=status["size_label"]))
            self.download_btn.configure(state="disabled")
            self._refresh_download_cancel()
            self._refresh_hotword_status()
            return
        if self.engine.asr is not None:
            backend = str(self.engine.asr_info.get("backend") or "")
            self.model_label.configure(text=tr("已加载 · {backend} · {size}",
                                               backend=backend, size=status["size_label"]))
            # 加载完了就说「加载完了」：以前这里留的是模型路径，配上上一层
            # 那句「校验模型文件… · 已等 23s」，看起来像还卡在校验里没出来。
            self.model_hint.configure(
                text=tr("下载完成 · 模型已加载（{backend}）· {size}",
                        backend=backend or "—", size=status["size_label"]))
            self._set_progress_bar("determinate", 100)
            try:
                self.load_btn.configure_text("重新加载")
            except Exception:  # noqa: BLE001
                pass
        elif status["present"]:
            self.model_label.configure(text=tr("已下载 · {size}", size=status["size_label"]))
            self.model_hint.configure(
                text=tr("下载完成 · {size} · 点「加载模型」开始用 · {path}",
                        size=status["size_label"], path=status["path"]))
            self.download_btn.configure(state="disabled")
            self._set_progress_bar("determinate", 100)
        else:
            self.model_label.configure(text=tr("未下载 · 需要 {size}", size=status["size_label"]))
            self.model_hint.configure(text="点『下载模型』，支持断点续传（下载到 "
                                           f"{models_dir()}）")
            self.download_btn.configure(state="normal")
            self._set_progress_bar("determinate", 0)
        self._refresh_download_cancel()
        self._refresh_hotword_status()

    # ---------- 保存 ----------
    def _schedule_save(self) -> None:
        if self._closing:
            return
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except Exception:  # noqa: BLE001
                pass
        self._save_job = self.root.after(SAVE_DEBOUNCE_MS, self._save)

    def _collect(self) -> Settings:
        s = self.settings
        # 三个热键只在「应用热键」时写进设置：输入框里的半成品不许落盘，
        # 否则下次启动会直接按半成品注册（用户以为还没生效）。
        pending_hotkeys = {key for key, _label in HOTKEY_ROWS}
        for key, var in list(self.vars.items()):
            if key in pending_hotkeys:
                continue
            if not hasattr(s, key):
                continue
            current = getattr(s, key)
            try:
                raw = var.get()
            except tk.TclError:
                continue
            try:
                if isinstance(current, bool):
                    setattr(s, key, bool(raw))
                elif isinstance(current, int):
                    setattr(s, key, int(float(raw)))
                elif isinstance(current, float):
                    setattr(s, key, float(raw))
                else:
                    setattr(s, key, str(raw))
            except (TypeError, ValueError):
                continue
        s.mode = MODE_VALUES.get(untr(self.mode_var.get()), s.mode)
        s.asr_backend = BACKEND_VALUES.get(untr(self.backend_var.get()), s.asr_backend)
        s.engine = ENGINE_VALUES.get(untr(self.engine_var.get()), s.engine)
        if self.source_var.get():
            s.source_lang = self.source_var.get().split()[0]
        for attr, field_name, allow_auto in (
                ("speaker_source_var", "speaker_source_lang", True),
                ("speaker_target_var", "speaker_target_lang", False),
                ("ocr_lang_var", "ocr_source_lang", True)):
            var = getattr(self, attr, None)
            if var is None:
                continue
            token = (var.get() or "").split(" ")[0]
            if not token or (token == "auto" and not allow_auto):
                continue
            setattr(s, field_name, token)
        quant = getattr(self, "mt_quant_var", None)
        if quant is not None:
            raw = quant.get() or ""
            for key, info in LOCAL_QUANTS.items():
                if raw.startswith(tr(info["label"])):
                    s.mt_local_quant = key
                    break
        if self.target_var.get():
            s.target_lang = self.target_var.get().split()[0]
        s.separator = SEP_VALUES.get(untr(self.sep_var.get()), s.separator)
        s.log_level = self.log_level_var.get() or s.log_level
        s.system_prompt = self.prompt_text.get("1.0", "end").strip()
        s.hotwords = self.hotword_text.get("1.0", "end").strip()
        # 扬声器窗口的显示配置：只在控件存在时读（设置页没建起来就不动）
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
        pin_theme_var = getattr(self, "pin_theme_var", None)
        if pin_theme_var is not None:
            s.speaker_pin_theme = OVERLAY_THEME_VALUES.get(
                untr(pin_theme_var.get()), s.speaker_pin_theme)
        s.mic_hostapi = self.host_var.get() if hasattr(self, "host_var") else s.mic_hostapi
        idx = self.device_combo.current()
        devices = getattr(self, "_host_devices", [])
        if idx <= 0 or idx - 1 >= len(devices):
            s.mic_device, s.mic_device_name = -1, ""
        else:
            device = devices[idx - 1]
            s.mic_device, s.mic_device_name = device["index"], device["name"]
        s.normalize()
        return s

    def _save(self) -> None:
        self._save_job = None
        previous_backend = self.settings.asr_backend
        try:
            self.settings = self._collect()
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            log.warning("保存配置失败：%s", exc)
            return
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        # 热词表热更新：已加载的会话下一轮解码就用新表（没加载则等下次加载带上）
        try:
            self.engine.apply_hotwords()
        except Exception as exc:  # noqa: BLE001
            log.info("推送热词表失败：%s", exc)
        if self.settings.asr_backend != previous_backend and self.engine.asr is not None:
            if self._model_loading:
                # 正在加载时别插一脚，等它加载完再按新后端处理
                log.info("后端已改，等本次加载结束后再生效")
            else:
                log.info("识别后端变了，卸载旧会话")
                self.engine.unload()
                # 原来是加载着的，就按新后端重新加载一次；auto_load_model
                # 只管「启动那一次」，不该连这里也一起管。
                self._start_model_load(auto=True)

    def _on_combo(self, key: str) -> None:
        self._schedule_save()

    def _on_check(self, key: str) -> None:
        if key == "hotword_enabled":
            var = self.vars.get("hotword_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.hotword_enabled)
            self.settings.hotword_enabled = want
            self._apply_hotword_visibility()
            self._refresh_hotword_status()
        elif key == "speaker_pin":
            self._apply_pin_visibility()
        elif key == "speaker_enabled":
            var = self.vars.get("speaker_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.speaker_enabled)
            self.settings.speaker_enabled = want
            self._set_speaker_channel(want)     # 勾上就开始采集，取消就停，和热键一致
        elif key == "ocr_enabled":
            var = self.vars.get("ocr_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.ocr_enabled)
            self.settings.ocr_enabled = want
            self._apply_ocr_visibility()
            self._refresh_ocr_labels()
            if not want:
                self._ocr_last_result = ""
                if self.ocr_pin is not None:      # 关掉功能就把窗口收掉
                    self.ocr_pin.close()
        elif key == "mt_local_enabled":
            var = self.vars.get("mt_local_enabled")
            want = bool(var.get()) if var is not None else bool(self.settings.mt_local_enabled)
            self.settings.mt_local_enabled = want
            self._apply_local_visibility()
            self._switch_translate_profile(want)     # 开关一动，端点配置跟着换
        self._schedule_save()

    def _set_speaker_channel(self, on: bool) -> None:
        """扬声器通道采集的开关：开始或停止都在后台线程里做，界面不卡。"""
        def work() -> None:
            try:
                active = bool(self.engine.speaker_active())
            except Exception:                   # noqa: BLE001
                active = False
            if on == active:
                return
            try:
                result = self.engine.begin_speaker() if on else self.engine.end_speaker()
            except Exception as exc:            # noqa: BLE001 - 失败要回显，不能吞
                self.events.put(("error", {"message": f"扬声器切换失败：{exc}"}))
                return
            if not result.get("ok", True):
                self.events.put(("error", {"message": result.get("error") or "扬声器启动失败"}))
                self.events.put(("speaker_state", {"on": False}))
            else:
                self.events.put(("speaker_state", {"on": on}))

        threading.Thread(target=work, name="speaker-channel", daemon=True).start()

    def _on_clip_change(self) -> None:
        self.settings.clipboard_mode = CLIP_MODE_VALUES.get(
            untr(self.clip_mode_var.get()), self.settings.clipboard_mode)
        self.settings.clipboard_paste_when = PASTE_WHEN_VALUES.get(
            untr(self.paste_when_var.get()), self.settings.clipboard_paste_when)
        self._schedule_save()

    def _on_overlay_change(self) -> None:
        self.settings.overlay_size = OVERLAY_SIZE_VALUES.get(
            untr(self.overlay_size_var.get()), self.settings.overlay_size)
        self.settings.overlay_theme = OVERLAY_THEME_VALUES.get(
            untr(self.overlay_theme_var.get()), self.settings.overlay_theme)
        try:
            self._apply_overlay_style()
        except Exception:  # noqa: BLE001
            pass
        self._schedule_save()

    def _on_theme_pick(self) -> None:
        label = self.theme_var.get()
        for name in ("dark", "light"):
            if tr(palette_for(name).label) == label:
                self._apply_theme(name)
                return

    def _on_engine_change(self) -> None:
        label = self.engine_var.get()
        engine = ENGINE_VALUES.get(untr(label))
        if engine:
            preset = ENGINE_PRESETS[engine]
            self.vars["base_url"].set(preset["base_url"])
            self.vars["model"].set(preset["model"])
            self.vars["api_key"].set(preset["api_key"])
            is_local = engine == ENGINE_LOCAL
            var = self.vars.get("mt_local_enabled")
            if var is not None and bool(var.get()) != is_local:
                var.set(is_local)               # 选本地预设 = 打开本地开关，反之亦然
                self.settings.mt_local_enabled = is_local
                self._apply_local_visibility()
        self._schedule_save()

    # ---------- 更新提示（左下角卡片） ----------
    def _build_update_toast(self) -> None:
        """屏幕左下角的更新卡片：标题 + 版本胶囊 + 更新摘要 + 三个按钮，默认隐藏。"""
        p = self.palette
        self.toast = tk.Frame(self.root, bg=p.surface, bd=0, highlightthickness=1,
                              highlightbackground=p.border)
        inner = tk.Frame(self.toast, bg=p.surface)
        inner.pack(fill="both", expand=True, padx=16, pady=14)

        head = tk.Frame(inner, bg=p.surface)
        head.pack(fill="x")
        self.toast_title = tk.Label(head, text="", bg=p.surface, fg=p.text,
                                    font=(BASE_FONT, 11, "bold"), anchor="w")
        self.toast_title.pack(side="left")
        self.toast_pill = tk.Label(head, text="", bg=p.surface_alt, fg=p.accent,
                                   font=(BASE_FONT, 9, "bold"), padx=8, pady=1)
        self.toast_pill.pack(side="left", padx=(8, 0))
        self.toast_close = tk.Label(head, text="×", bg=p.surface, fg=p.text_dim,
                                    font=(BASE_FONT, 12), cursor="hand2")
        self.toast_close.pack(side="right")
        self.toast_close.bind("<Button-1>", lambda _e: self._hide_update_toast())

        # 摘要与「查看更新内容」：内容来自网络，用普通 Label（不过 tr）
        self._toast_notes = tk.Frame(inner, bg=p.surface)
        self._toast_notes.pack(fill="x", pady=(8, 0))
        self.toast_summary = tk.Label(self._toast_notes, text="", bg=p.surface, fg=p.text,
                                      font=(BASE_FONT, 10), anchor="w", justify="left",
                                      wraplength=330)
        self.toast_link = tk.Label(self._toast_notes, text="", bg=p.surface, fg=p.accent,
                                   font=(BASE_FONT, 10), anchor="w", cursor="hand2")
        self.toast_link.bind("<Button-1>", lambda _e: self._open_changelog())
        self.toast_link.bind("<Enter>", lambda _e: self.toast_link.configure(
            font=(BASE_FONT, 10, "underline")))
        self.toast_link.bind("<Leave>", lambda _e: self.toast_link.configure(
            font=(BASE_FONT, 10)))

        footer = tk.Frame(inner, bg=p.surface)
        footer.pack(fill="x", pady=(8, 10))
        self._toast_barwrap = tk.Frame(footer, bg=p.surface)
        self._toast_barwrap.pack(fill="x")
        self.toast_bar = ProgressBar(self._toast_barwrap, p, height=6, bg=p.surface)
        self.toast_detail = tk.Label(footer, text="", bg=p.surface, fg=p.text_dim,
                                     font=(BASE_FONT, 10), anchor="w", justify="left",
                                     wraplength=330)
        self.toast_detail.pack(fill="x")

        row = tk.Frame(inner, bg=p.surface)
        row.pack(fill="x")
        self.toast_primary = RoundButton(
            row, "下载并安装", self._start_update, p, kind="primary",
            width=132, height=34, radius=9, font=(BASE_FONT, 10, "bold"), bg=p.surface)
        self.toast_primary.pack(side="left")
        self.toast_later = RoundButton(
            row, "稍后", self._later_update, p, kind="secondary",
            width=76, height=34, radius=9, font=(BASE_FONT, 10), bg=p.surface)
        self.toast_later.pack(side="left", padx=8)
        self.toast_skip = RoundButton(
            row, "跳过此版本", self._skip_update, p, kind="ghost",
            width=104, height=34, radius=9, font=(BASE_FONT, 10), bg=p.surface)
        self.toast_skip.pack(side="left")

        self._toast_visible = False

    def _toast_show_bar(self, show: bool) -> None:
        if show:
            if not self.toast_bar.winfo_manager():
                self.toast_bar.pack(fill="x", pady=(0, 6))
        else:
            self.toast_bar.pack_forget()
            self.toast_bar.set(0)

    def _toast_set_summary(self, text: str) -> None:
        """摘要为空就整行收起；「查看更新内容」始终在（对话框自己会去取全文）。"""
        self.toast_summary.pack_forget()
        self.toast_link.pack_forget()
        if text:
            self.toast_summary.configure(text=text)
            self.toast_summary.pack(fill="x")
        self.toast_link.configure(text=tr("查看更新内容 ›"))
        self.toast_link.pack(fill="x", pady=(4 if text else 0, 0))

    def _show_update_toast(self, info) -> None:
        self.update_info = info
        size = info.zip_asset.size if info.zip_asset else 0
        self.toast_title.configure(text=tr("发现新版本"))
        self.toast_pill.configure(
            text=f"{self.updater.current_version} → {info.tag.lstrip('v')}")
        self.toast_detail.configure(text=tr(
            "{size} MB · 下载后自动替换并重启", size=f"{size / 1024 / 1024:.1f}"))
        notes = self.update_notes if self.update_notes_tag == info.tag else None
        self._toast_set_summary(plain_summary(notes[0].body if notes else info.notes))
        self._toast_show_bar(False)
        self.toast_primary.configure_text("下载并安装")
        self.toast_primary.set_enabled(True)
        self.toast_later.set_enabled(True)
        self.toast_skip.set_enabled(True)
        self._toast_visible = True
        self.toast.place(relx=0.014, rely=0.985, anchor="sw")
        self.toast.lift()
        self._ensure_update_notes(info)

    # ---------- 更新内容 ----------
    def _ensure_update_notes(self, info) -> None:
        """后台取「当前版本 → 新版本」之间每个版本的更新说明（取不到不影响更新）。"""
        if self.update_notes_tag == info.tag:
            return
        self.update_notes_tag = info.tag
        self.update_notes = None

        def work() -> None:
            try:
                notes = self.updater.fetch_changelog(info)
            except Exception as exc:  # noqa: BLE001
                log.info("取更新内容失败：%s", exc)
                notes = []
            self.events.put(("update_notes", {"tag": info.tag, "notes": notes}))

        threading.Thread(target=work, name="update-notes", daemon=True).start()

    def _on_update_notes(self, payload: dict) -> None:
        info = self.update_info
        if info is None or payload.get("tag") != info.tag:
            return
        notes = list(payload.get("notes") or [])
        self.update_notes = notes
        if notes and self._toast_visible and not self.update_busy:
            self._toast_set_summary(plain_summary(notes[0].body))
        if self._changelog is not None and self._changelog.alive():
            self._changelog.set_notes(notes)

    def _open_changelog(self) -> None:
        info = self.update_info
        if info is None:
            return
        if self._changelog is not None and self._changelog.alive():
            self._changelog.lift()
            return
        home = self.updater.home
        web = f"{home}/changelog#{info.tag}" if home else info.html_url
        self._changelog = ChangelogDialog(
            self.root, self.palette, self.updater.current_version, info.tag, web,
            on_install=None if self.update_busy else self._start_update)
        if self.update_notes is not None:
            self._changelog.set_notes(self.update_notes)
        elif (info.notes or "").strip():
            self._changelog.set_notes([ReleaseNote(info.tag, info.name, info.published_at,
                                                   info.notes)])
        self._changelog.lift()

    def _close_changelog(self) -> None:
        if self._changelog is not None:
            self._changelog.close()
            self._changelog = None

    def _hide_update_toast(self) -> None:
        self._toast_visible = False
        try:
            self.toast.place_forget()
        except Exception:  # noqa: BLE001
            pass

    def _later_update(self) -> None:
        self._hide_update_toast()
        save_state(last_check_ts=time.time())
        self.status_label.configure(text="稍后提醒（24 小时内不再检查）")

    def _skip_update(self) -> None:
        if self.update_info is not None:
            self.settings.skipped_version = self.update_info.tag.lstrip("v")
            try:
                self.settings.save()
            except Exception:  # noqa: BLE001
                pass
            save_state(skipped_version=self.settings.skipped_version, last_check_ts=time.time())
        self._hide_update_toast()
        self.status_label.configure(text="已跳过这个版本")

    def _schedule_update_check(self) -> None:
        """启动 6 秒后查一次（不阻塞界面、不打扰首次运行）。"""
        if not self.settings.check_updates or not is_due(24.0):
            return
        threading.Thread(target=self._check_update_worker, name="update-check",
                         daemon=True).start()

    def _check_update_worker(self, manual: bool = False) -> None:
        try:
            info = self.updater.check(manual=manual)
            save_state(last_check_ts=time.time())
            if info is None:
                if manual:
                    self.events.put(("info", {"message": "已经是最新版本"}))
                return
            if info.tag.lstrip("v") == (self.settings.skipped_version or ""):
                return
            self.events.put(("update", info))
        except UpdateError as exc:
            log.info("检查更新失败：%s", exc)
            if manual:
                self.events.put(("update_error", {"message": str(exc)}))
        except Exception as exc:                      # 更新坏了不能影响主功能
            # 这里以前只写一条 log.info，结果一个 NameError 被完全吞掉、
            # 界面上什么都不出现（踩过）。现在至少留 WARNING，手动点的时候还要回话。
            log.warning("检查更新异常：%s", exc, exc_info=True)
            if manual:
                self.events.put(("update_error", {"message": f"检查更新失败：{exc}"}))

    def _manual_update_check(self) -> None:
        self.status_label.configure(text="正在检查更新…")
        threading.Thread(target=self._check_update_worker, args=(True,),
                         name="update-check-manual", daemon=True).start()

    def _start_update(self) -> None:
        """下载 → 校验 → 起替换脚本 → 退出本进程（脚本负责覆盖并重启）。"""
        info = self.update_info
        if info is None or self.update_busy:
            return
        if not self.updater.can_auto_install(info):
            # JSON 过了代理：期望哈希也来自代理，校验是自证。不替换安装目录。
            self._hide_update_toast()
            self.status_label.configure(
                text=f"{info.tag} 没有 SHA256SUMS.txt.sig，已打开下载页手动安装")
            log.warning("拒绝自动安装：%s 无签名（Release 信息来自 %s）",
                        info.tag, info.route)
            try:
                webbrowser.open(info.html_url)
            except Exception:  # noqa: BLE001
                pass
            return
        self.update_busy = True
        self.update_cancel.clear()
        self.update_progress = DownloadProgress()
        self.toast_primary.configure_text("下载中…")
        self._toast_show_bar(True)
        self.toast_primary.set_enabled(False)
        self.toast_later.set_enabled(False)
        self.toast_skip.set_enabled(False)

        def work() -> None:
            try:
                path = self.updater.download(info, progress=self.update_progress,
                                             cancel=self.update_cancel)
                sums = self.updater.fetch_sums(info)
                sig = self.updater.fetch_signature(info)
                digest = info.zip_asset.sha256 if info.zip_asset else ""
                self.updater.verify(
                    path, sums, expected_sha256=digest, sig_text=sig,
                    require_signature=info.sig_asset is not None or not info.trusted)
                plan = self.updater.apply(path, restart=True)
                self.events.put(("update_done", plan))
            except UpdateError as exc:
                self.events.put(("update_error", {"message": str(exc)}))
            except Exception as exc:
                log.exception("更新失败")
                self.events.put(("update_error", {"message": f"更新失败：{exc}"}))

        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _on_update_progress(self) -> None:
        progress = self.update_progress
        if not self.update_busy:
            return
        total = progress.total or 0
        if progress.phase in ("downloading", "verifying", "staged"):
            self.toast_bar.set(1.0 if progress.phase != "downloading"
                               else progress.percent / 100.0)
        if progress.phase == "downloading":
            detail = tr("下载中 {pct}% · {done} / {total} MB",
                        pct=f"{progress.percent:.0f}",
                        done=f"{progress.done / 1024 / 1024:.1f}",
                        total=f"{total / 1024 / 1024:.1f}")
            if progress.route:
                detail = f"{detail} · {progress.route}"
            self.toast_detail.configure(text=detail)
        elif progress.phase == "verifying":
            self.toast_detail.configure(text="校验安装包…")
        elif progress.phase == "staged":
            self.toast_detail.configure(text="准备重启安装…")

    def _update_failed(self, message: str) -> None:
        self.update_busy = False
        self._model_loading = False
        self._toast_show_bar(False)
        self.toast_primary.configure_text("重试")
        self.toast_primary.set_enabled(True)
        self.toast_later.set_enabled(True)
        self.toast_skip.set_enabled(True)
        self.toast_detail.configure(text=message)
        self.status_label.configure(text=message)

    def _finish_update(self, plan: dict) -> None:
        self.toast_detail.configure(text="正在重启安装，界面马上会关…")
        self.update_progress.phase = "staged"
        log.info("替换脚本已启动（-EncodedCommand，不落盘）：工作目录 %s，日志 %s",
                 plan.get("work"), plan.get("log"))
        self.root.after(900, self._quit_for_update)

    def _quit_for_update(self) -> None:
        """先关引擎和窗口，进程退出后替换脚本才会动手。"""
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        self.quit()

    # ---------- 引擎事件 ----------
    def _on_engine_event(self, name: str, payload: dict) -> None:
        self.events.put((name, payload))

    def _drain_events(self) -> None:
        while True:
            try:
                name, payload = self.events.get_nowait()
            except queue.Empty:
                return
            if name == "mt_local_progress":
                self._on_mt_local_progress(payload or {})
                continue
            if name == "mt_local_done":
                self._on_mt_local_done(payload or {})
                continue
            if name == "mt_local_bytes":
                self._on_mt_local_bytes(payload or {})
                continue
            if name == "mt_local_load_done":
                self._on_mt_local_load_done(payload or {})
                continue
            if name == "refresh_ocr":
                self._refresh_ocr_labels()
                continue
            if name == "ocr_text":
                self._on_ocr_once_text(payload or {})
                continue
            if name == "ocr_error":
                self._on_ocr_once_error(payload or {})
                continue
            if name == "ocr_empty":
                self._on_ocr_once_empty(payload or {})
                continue
            if name == "ocr_pin_append":
                payload = payload or {}
                meta = payload.get("meta") or {}
                token = meta.get("token")
                if token is not None and token != getattr(self, "_ocr_token", 0):
                    continue                    # 上一次框选迟到的译文：不进新窗口
                if self.ocr_pin is not None:
                    try:
                        # 译文按原句挂到它那一行下面；翻译没出来时原文行已经在了，
                        # 什么都不用补
                        self.ocr_pin.set_translation(payload.get("text", ""), meta)
                        if not meta.get("untranslated"):
                            clip_on, clip_mode = self._ocr_clip_prefs()
                            if clip_on and clip_mode == "translation":
                                set_clipboard(payload.get("text", ""))
                    except Exception as exc:     # noqa: BLE001
                        log.info("图像识别窗口追加失败：%s", exc)
                continue
            if name == "pick_ocr_region":
                try:                            # 覆盖层是 Tk 窗口，只能在主线程建
                    self._ocr_pick_region()
                except Exception as exc:        # noqa: BLE001
                    log.info("唤起框选失败：%s", exc)
                    try:
                        self.status_label.configure(text=f"框选失败：{exc}")
                    except Exception:           # noqa: BLE001
                        pass
                continue
            if name == "ocr_progress":
                payload = payload or {}
                total = max(1, int(payload.get("total") or 1))
                have = int(payload.get("have") or 0)
                percent = min(100.0, have / total * 100.0)
                self._ocr_percent = percent       # 换主题时按这个值画回去
                bar = getattr(self, "ocr_progress", None)
                if bar is not None:
                    try:
                        bar.configure(value=percent)
                    except Exception:  # noqa: BLE001
                        pass
                self._set_ocr_progress_text(
                    f"{percent:.0f}% · {have / 1048576:.1f} / {total / 1048576:.1f} MB")
                continue
            if name == "ocr_download_done":
                self._on_ocr_download_done(payload or {})
                continue
            if name == "pin_append":
                if self.speaker_pin is not None:
                    try:
                        # 译文补在它那一句 ASR 下面（不是简单追加到末尾）
                        self.speaker_pin.set_translation(
                            payload.get("text", ""), dict(payload.get("meta") or {}))
                    except Exception as exc:     # noqa: BLE001 - 窗口可能已销毁
                        log.info("固定窗口追加失败：%s", exc)
                continue
            if name == "speaker_caption":
                payload = payload or {}
                pin = getattr(self, "speaker_pin", None)
                if pin is not None:
                    try:
                        if payload.get("final"):
                            # 定稿：那一行从「正在确定」变成正式字幕，留在历史里等译文；
                            # 译文回来时会补在它下面，所以这里**不**清空
                            pin.finish_caption(str(payload.get("stable") or ""))
                        else:
                            pin.update_caption(str(payload.get("stable") or ""),
                                               str(payload.get("tentative") or ""))
                    except Exception as exc:     # noqa: BLE001 - 窗口可能已销毁
                        log.info("实时字幕更新失败：%s", exc)
                continue
            if name == "toggle_speaker":
                threading.Thread(target=self._toggle_speaker, name="toggle-speaker",
                                 daemon=True).start()
                continue
            if name == "speaker_pin_open":
                try:                            # 窗口是 Tk 对象，只能在主线程建
                    self._open_speaker_pin()
                except Exception as exc:        # noqa: BLE001
                    log.info("打开扬声器窗口失败：%s", exc)
                continue
            if name == "speaker_state":
                self._set_speaker_listening_ui(bool((payload or {}).get("on")))
                continue
            if name == "toggle":
                self._do_toggle()
            elif name == "untranslated":
                self.pairs.append(payload)
                self._append_row(payload)
            elif name == "published":
                self.pairs.append(payload)
                self._append_row(payload)
                if (self.settings.clipboard_auto_paste
                        and self.settings.clipboard_paste_when == "session"):
                    self.status_label.configure(text="已自动粘贴到前台窗口")
            elif name == "paste":
                self.status_label.configure(
                    text=f"已粘贴 {payload.get('chars', 0)} 字到前台窗口")
            elif name == "error":
                self.status_label.configure(text=str(payload.get("message", "")))
            elif name == "model":
                self._on_model_progress(payload)
            elif name == "model_loaded":
                self._on_model_loaded(payload)
            elif name == "model_load_failed":
                self._on_model_load_failed(payload)
            elif name == "caption":
                self._apply_caption(payload)
            elif name == "update":
                self._show_update_toast(payload)
            elif name == "update_notes":
                self._on_update_notes(payload)
            elif name == "update_error":
                self._update_failed(str(payload.get("message", "")))
            elif name == "update_done":
                self._finish_update(payload)
            elif name == "info":
                self.status_label.configure(text=str(payload.get("message", "")))
            elif name == "tray":
                self._on_tray_event(str(payload.get("action") or ""))

    def _apply_caption(self, payload: dict) -> None:
        stable = str(payload.get("stable") or "")
        tentative = str(payload.get("tentative") or "")
        text = stable + (f"  {tentative}" if tentative else "")
        self.caption_label.configure(text=text)
        if self.settings.overlay_enabled:
            self.overlay.set_caption(stable, tentative)

    def _do_toggle(self) -> None:
        def work() -> None:
            try:
                result = self.engine.toggle()
                if result.get("reason"):
                    self.events.put(("error", {"message": result["reason"]}))
            except EngineError as exc:
                self.events.put(("error", {"message": str(exc)}))
                self.events.put(("need_model", {}))
            except Exception as exc:
                log.exception("toggle 失败")
                self.events.put(("error", {"message": f"启动失败：{exc}"}))

        threading.Thread(target=work, name="toggle", daemon=True).start()

    # ---------- 主循环 ----------
    def _tick(self) -> None:
        if self._closing:
            return
        self._drain_events()
        if self.downloader.running:
            self._refresh_download_status()
        state = self.engine.state()
        phase = state["phase"]
        labels = {"idle": ("就绪", "dim"), "ready": ("就绪", "ok"),
                  "loading": ("加载模型…", "warn"), "recording": ("录音中", "danger"),
                  "finalizing": ("翻译中…", "accent"), "error": ("出错了", "danger")}
        text, tone = labels.get(phase, (phase, "dim"))
        recording = phase == "recording"
        key = (self.settings.mode, recording, current_language())
        if key != getattr(self, "_tray_state_key", None):
            self._tray_state_key = key
            self._update_tray_snapshot()
        if recording:
            text = status_text(self.settings.mode, state["recording_s"])
        if self._model_loading and phase in ("idle", "ready"):
            text, tone = "加载模型…", "warn"
        self.status_pill.configure_pill(tr(text), tone)
        self.toggle_btn.configure_text(button_label(self.settings.mode, recording))
        self.level_bar.set_level(float(state["level"]))

        if not self.settings.overlay_enabled:
            self._overlay_idle_since = None
            if self.overlay.visible:
                self.overlay.hide()
        elif phase in ("recording", "finalizing"):
            self._overlay_idle_since = None
            self.overlay.show(text)
            self.overlay.set_level(float(state["level"]))
        elif self.overlay.visible:
            # 一句话结束会走 recording → finalizing → ready → 下一句 recording，
            # 每个来回都 withdraw/deiconify 一次，底部那条就每句闪两下。
            # 让它多留 _OVERLAY_HOLD_S 再收，短句连读时根本不闪。
            now = time.monotonic()
            if self._overlay_idle_since is None:
                self._overlay_idle_since = now
            elif now - self._overlay_idle_since >= _OVERLAY_HOLD_S:
                self.overlay.hide()
                self._overlay_idle_since = None

        if getattr(self, "_pending_close_dropdowns", False):
            self._pending_close_dropdowns = False
            try:
                self._close_dropdowns()
            except Exception:                   # noqa: BLE001
                pass

        if self.update_busy:
            self._on_update_progress()

        incr = state.get("incr") or {}
        if phase in ("ready", "idle") and incr.get("published"):
            self.status_label.configure(
                text=f"已发 {incr['published']} 句 · 平均 {incr.get('avg_ms', 0)} ms · "
                     f"重试 {incr.get('retries', 0)}"
            )
        # 日志页可见时每秒看一次文件戳（没变化就什么都不做）
        bar = getattr(self, "tabs_bar", None)
        if (bar is not None and hasattr(self, "log_text")
                and bar.index == self._tab_index("日志")
                and time.time() - getattr(self, "_log_last", 0.0) >= 1.0):
            self._refresh_log()
        self.root.after(POLL_MS, self._tick)

    def _append_text(self, line: str) -> None:
        """兼容旧调用：一行文字按「译文 (原文)」拆开塞进表格。"""
        dst, _, src = (line or "").partition("  (")
        self._append_row({"dst": dst.strip(), "src": src.rstrip(")").strip()})

    def _insert_row(self, item: dict, index: int) -> str:
        """把一条记录画进表格；index 只用来打隔行底色。"""
        stt = item.get("stt_ms")
        tr_ms = item.get("translate_ms")      # 别叫 tr：那个名字是 i18n 的翻译函数
        tag = "even" if index % 2 == 0 else "odd"
        channel = str(item.get("channel") or "mic")
        row_id = self.table.insert("", "end", values=(
            _clock(item.get("ts")),
            CHANNEL_LABELS.get(channel, tr("麦克风")),
            # 屏幕文字是整块进来的，Treeview 一行放不下换行符：显示时折成 /，
            # 双击展开的详情里仍是原文
            (item.get("src") or "").replace(chr(10), " / "),
            item.get("dst") or "—",
            f"{int(stt)} ms" if stt else "—",
            f"{int(tr_ms)} ms" if tr_ms else "—",
            # 屏幕文字不走 chatbox，这一列对它没有意义
            "—" if channel != "mic" else _chatbox_badge(item.get("chatbox")),
        ), tags=(tag,))
        self._rows[row_id] = item
        return row_id

    def _search_query(self) -> str:
        var = getattr(self, "search_var", None)
        try:
            return (var.get() if var is not None else "").strip().lower()
        except tk.TclError:
            return ""

    def _append_row(self, item: dict) -> None:
        """新的一行：先记进 _items，再看是不是被搜索框过滤掉了。"""
        self._items = getattr(self, "_items", None) or []
        self._items.append(item)
        self._row_index = len(self._items)
        query = self._search_query()
        if not query or _row_matches(item, query):
            self.table.see(self._insert_row(item, self._row_index))
        self._update_table_hint()

    def _filter_rows(self) -> None:
        """按搜索框重建表格。只改显示，「共 N 条」始终报真实总数。"""
        if not hasattr(self, "table"):
            return
        self._hide_detail()
        for row in self.table.get_children():
            self.table.delete(row)
        self._rows = {}
        query = self._search_query()
        shown = 0
        for index, item in enumerate(getattr(self, "_items", []), 1):
            if query and not _row_matches(item, query):
                continue
            self._insert_row(item, index)
            shown += 1
        self._update_table_hint(shown)
        hint = getattr(self, "search_hint", None)
        if hint is not None:
            try:
                hint.configure(text=tr("匹配 {n} 条", n=shown) if query else "")
            except tk.TclError:
                pass

    def _update_table_hint(self, shown: int | None = None) -> None:
        label = getattr(self, "table_hint", None)
        if label is None:
            return
        total = len(getattr(self, "_items", []) or [])
        query = self._search_query()
        try:
            if query and shown is not None:
                label.configure(text=tr("共 {n} 条 · 显示 {m} 条", n=total, m=shown))
            else:
                label.configure(text=tr("共 {n} 条", n=total))
        except tk.TclError:
            pass

    def _visible_items(self) -> list[dict]:
        """当前表格里真正显示着的记录（导出 / 复制都用它）。"""
        rows = getattr(self, "_rows", {})
        return [rows[row] for row in self.table.get_children() if row in rows]

    def _on_copy_shortcut(self, _event=None):
        self._copy_selected()
        return "break"

    def _copy_selected(self) -> None:
        """复制选中的行：一行一句「原文<Tab>译文」，粘进聊天框就能用。"""
        rows = getattr(self, "_rows", {})
        items = [rows[row] for row in self.table.selection() if row in rows]
        if not items:
            focus = self.table.focus()
            if focus and focus in rows:
                items = [rows[focus]]
        if not items:
            self.status_label.configure(text=tr("先选中一行（Ctrl+C 复制选中行）"))
            return
        content = NL.join(
            (item.get("src") or "") + TAB + (item.get("dst") or "") for item in items)
        if set_clipboard(content):
            self.status_label.configure(
                text=tr("已复制 {n} 行（原文 / 译文）", n=len(items)))

    def _export_csv(self) -> None:
        self._export_rows("csv", ".csv", (("CSV", "*.csv"),), _rows_to_csv)

    def _export_srt(self) -> None:
        self._export_rows("srt", ".srt", (("SubRip", "*.srt"),), _rows_to_srt)

    def _export_rows(self, kind: str, suffix: str, filetypes, render) -> None:
        """导出当前显示的行。CSV 走 UTF-8 BOM（Excel 双击不乱码），SRT 走纯 UTF-8。"""
        items = self._visible_items()
        if not items:
            self.status_label.configure(text=tr("表格是空的，没有可导出的内容"))
            return
        default = f"lcsay-{time.strftime('%Y%m%d-%H%M%S')}{suffix}"
        try:
            path = filedialog.asksaveasfilename(
                parent=self.root, title=tr("导出 {kind}", kind=kind.upper()),
                defaultextension=suffix, initialfile=default, filetypes=filetypes)
        except tk.TclError:
            return
        if not path:
            return
        encoding = "utf-8-sig" if kind == "csv" else "utf-8"
        try:
            with open(path, "w", encoding=encoding, newline="") as fh:
                fh.write(render(items))
        except OSError as exc:
            log.warning("导出 %s 失败：%s", kind, exc)
            self.status_label.configure(text=tr("导出失败：{err}", err=str(exc)))
            return
        self.status_label.configure(
            text=tr("已导出 {n} 行到 {name}", n=len(items), name=Path(path).name))

    # ---------- 行展开（表格行高固定、没有 wordwrap，所以展开到表格下方） ----------
    def _on_row_double_click(self, event) -> None:
        row_id = self.table.identify_row(event.y)
        if not row_id:
            return
        if getattr(self, "_detail_open", "") == row_id:
            self._hide_detail()
            return
        item = getattr(self, "_rows", {}).get(row_id)
        if item is not None:
            self._show_detail(row_id, item)

    def _show_detail(self, row_id: str, item: dict) -> None:
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", _row_detail(item))
        self.detail_text.configure(state="disabled")
        if not getattr(self, "_detail_open", ""):
            self.detail_box.pack(side="bottom", fill="x", pady=(8, 0),
                                 before=self.table_box)
        self.detail_box.update_idletasks()
        lines = 6
        try:
            got = self.detail_text.count("1.0", "end", "displaylines")
            lines = int(got[0] if isinstance(got, (tuple, list)) else got)
        except (tk.TclError, TypeError, ValueError):
            pass
        self.detail_text.configure(height=max(4, min(14, lines + 1)))
        self._detail_open = row_id
        self.table.selection_set(row_id)

    def _hide_detail(self) -> None:
        if getattr(self, "_detail_open", ""):
            self._detail_open = ""
            self.detail_box.pack_forget()

    def _clear_text(self) -> None:
        self.pairs = []
        self._row_index = 0
        self._items = []
        for row in self.table.get_children():
            self.table.delete(row)
        if hasattr(self, "_rows"):
            self._rows.clear()
        self._hide_detail()
        self.table_hint.configure(text="")
        if hasattr(self, "search_hint"):
            self.search_hint.configure(text="")

    def _copy_all(self) -> None:
        rows = [self.table.item(row, "values") for row in self.table.get_children()]
        if not rows:
            return
        content = NL.join(TAB.join(str(cell) for cell in row) for row in rows)
        if set_clipboard(content):
            self.status_label.configure(
                text=tr("已复制 {n} 行（TSV，可直接粘进表格）", n=len(rows)))

    # ---------- 加载 / 重新加载模型 ----------
    def _start_model_load(self, auto: bool = False) -> None:
        """后台加载 ASR 会话（vulkan 首次约 3 s，cpu 约 0.7 s）。"""
        if self._model_loading:
            return
        status = model_status()
        if not status["present"]:
            if auto:
                return
            messagebox.showinfo(tr("还没有模型"),
                                tr("先点『下载模型』把 Qwen3-ASR 拉下来（约 811 MiB），再加载。"))
            return
        self._model_loading = True
        self.status_label.configure(text="正在加载识别模型…")
        try:
            self.model_hint.configure(text=tr("下载完成，正在加载模型…"))
        except Exception:                       # noqa: BLE001
            pass
        try:
            self.load_btn.configure_text("加载中…")
            self.load_btn.set_enabled(False)
        except Exception:  # noqa: BLE001
            pass
        threading.Thread(target=self._model_load_worker, args=(auto,),
                         name="model-load", daemon=True).start()

    def _auto_load_model(self) -> None:
        """启动就加载：省掉第一次按热键时的等待。"""
        if not self.settings.auto_load_model or self.engine.asr is not None:
            return
        if not model_status()["present"]:
            return
        self._start_model_load(auto=True)

    def _model_load_worker(self, auto: bool) -> None:
        try:
            info = self.engine.load()
            self.events.put(("model_loaded", info))
        except EngineError as exc:
            self.events.put(("model_load_failed", {"message": str(exc), "auto": auto}))
        except Exception as exc:
            log.exception("加载模型失败")
            self.events.put(("model_load_failed",
                             {"message": f"加载模型失败：{exc}", "auto": auto}))

    def _on_model_loaded(self, info: dict) -> None:
        self._model_loading = False
        backend = str(info.get("backend") or "")
        load_s = info.get("load_s") or 0
        warm = info.get("warmup_s") or 0
        try:
            self.load_btn.configure_text("重新加载")
            self.load_btn.set_enabled(True)
            self.model_label.configure(text=f"已加载 · {backend}")
            self.model_hint.configure(
                text=tr("下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s",
                        backend=backend or "—", s=load_s, warm=warm))
        except Exception:  # noqa: BLE001
            pass
        self._set_progress_bar("determinate", 100)
        self.status_label.configure(
            text=f"模型就绪：{backend} · 加载 {load_s}s · 预热 {warm}s")

    def _on_model_load_failed(self, payload: dict) -> None:
        self._model_loading = False
        message = str(payload.get("message") or "加载模型失败")
        try:
            self.load_btn.configure_text("加载模型")
            self.load_btn.set_enabled(True)
        except Exception:  # noqa: BLE001
            pass
        self.status_label.configure(text=message)
        if not payload.get("auto"):
            messagebox.showerror(tr("加载模型失败"), tr(message))

    # ---------- 模型下载 ----------
    def _start_download(self) -> None:
        label = self.mirror_var.get()
        mirror = None
        for item in MODEL_MIRROR_NAMES:
            if item["label"] == label:
                mirror = item["name"]
                break
        self._dl_bytes = None
        self._dl_idle = 0.0
        self._dl_cancelled = False
        self._dl_percent = 0.0
        self.downloader.start(mirror)
        self.download_btn.configure(state="disabled")
        self.model_hint.configure(text="开始下载…")
        self._set_progress_bar("indeterminate")
        self._refresh_download_cancel()

    def _refresh_download_cancel(self) -> None:
        """「中断」只在下载线程真的在跑、而且还没按过的时候能点。"""
        button = getattr(self, "download_cancel_btn", None)
        if button is None:
            return
        try:
            running = bool(self.downloader.running)
        except Exception:                       # noqa: BLE001
            running = False
        try:
            button.set_enabled(running and not getattr(self, "_dl_cancelled", False))
        except Exception:                       # noqa: BLE001
            pass

    def _cancel_download(self) -> None:
        """中断模型下载：已下好的分片保留，下次点「下载模型」从断点续传。"""
        if not self.downloader.running:
            self._refresh_download_cancel()
            return
        self._dl_cancelled = True
        try:
            self.downloader.cancel()
        except Exception as exc:                # noqa: BLE001
            log.info("中断下载失败：%s", exc)
            return
        try:
            self.model_hint.configure(
                text=tr("正在中断…（已下好的分片会保留，下次续传）"))
        except Exception:                       # noqa: BLE001
            pass
        self._refresh_download_cancel()

    def _set_progress_bar(self, mode: str, value: float = 0.0) -> None:
        """连 CDN / 校验时用不确定态（来回跑），有字节进来再切回确定态。"""
        if getattr(self, "_bar_mode", "") == mode:
            if mode == "determinate":
                try:
                    self.progress.configure(value=value)
                except tk.TclError:
                    pass
            return
        self._bar_mode = mode
        try:
            if mode == "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(18)
            else:
                self.progress.stop()
                self.progress.configure(mode="determinate", value=value)
        except tk.TclError:
            pass

    def _refresh_download_status(self) -> None:
        """下载期间每 80 ms 刷一次界面（不靠进度事件）。

        连 CDN、建占位文件、校验这几段本来就可能几十秒没有一个字节进来；
        只靠「有数据才发事件」的写法，界面看上去就是卡在「开始下载…」。
        """
        try:
            data = self.downloader.snapshot()
        except Exception:                       # noqa: BLE001
            return
        phase = str(data.get("phase") or "idle")
        task = getattr(self.downloader, "task", None)
        started = float(getattr(task, "started_at", 0) or 0)
        elapsed = max(0.0, time.time() - started) if started else 0.0
        self._refresh_download_cancel()
        done_bytes = int(data.get("done_bytes") or 0)
        if done_bytes != getattr(self, "_dl_bytes", None):
            self._dl_bytes = done_bytes
            self._dl_idle = 0.0
        else:
            self._dl_idle = getattr(self, "_dl_idle", 0.0) + POLL_MS / 1000.0

        self._dl_percent = float(data.get("percent") or 0)
        if phase == "downloading":
            self._set_progress_bar("determinate", self._dl_percent)
            conns = int(data.get("connections") or 1)
            lanes = f" · {conns} 路并发" if conns > 1 else ""
            text = (f"{data.get('done_label', '')} / {data.get('total_label', '')}"
                    f" · {data.get('speed_label') or '—'}{lanes}"
                    f" · {data.get('mirror') or ''} · 已用 {int(elapsed)}s")
            total_bytes = int(data.get("total_bytes") or 0)
            if 0 < done_bytes < total_bytes and getattr(self, "_dl_idle", 0) >= 3:
                text += f"（已 {int(self._dl_idle)}s 没有新数据）"
        else:
            self._set_progress_bar("indeterminate")
            message = str(data.get("message") or tr("准备下载…"))
            # 这两段确实没有字节进来（连 CDN、算 811 MiB 的 sha256），
            # 但用户要的是「在下什么」，不是「干等了 23 秒」。
            if phase == "verifying":
                text = tr("{msg}（{s}s，不会重复下载）").format(
                    msg=message, s=int(elapsed))
            else:
                text = tr("{msg}（{s}s）").format(msg=message, s=int(elapsed))
        try:
            self.model_hint.configure(text=text)
        except tk.TclError:
            pass

    def _on_model_progress(self, payload: dict) -> None:
        phase = payload.get("phase")
        if phase == "downloading":
            self._set_progress_bar("determinate", float(payload.get("percent") or 0))
        if phase == "downloading":
            conns = int(payload.get("connections") or 1)
            lanes = f" · {conns} 路并发" if conns > 1 else ""
            self.model_hint.configure(
                text=f"{payload['done_label']} / {payload['total_label']} · "
                     f"{payload.get('speed_label', '')}{lanes} · {payload.get('mirror', '')}"
            )
        elif phase == "done":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 100)
            self._refresh_model_status()
            self.status_label.configure(text="模型已下载完成")
            # 刚点完下载就去加载：这是他明确表达过的「我现在要用」，
            # 和「启动时自动加载」那个开关无关。
            self._start_model_load(auto=True)
        elif phase == "error":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 0)
            self.model_hint.configure(text=f"下载失败：{payload.get('error', '')}")
            self.download_btn.configure(state="normal")
        elif phase == "canceled":
            self._dl_cancelled = False
            self._refresh_download_cancel()
            self._set_progress_bar("determinate", 0)
            self.model_hint.configure(
                text=str(payload.get("message") or tr("已中断（下次会从断点继续）")))
            self.download_btn.configure(state="normal")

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

    # ---------- 托盘 ----------
    def _start_tray(self) -> None:
        """挂托盘图标。失败就静默降级：没有托盘程序照样能用，别让这个挡住启动。"""
        try:
            from .tray import TrayIcon

            icon = asset_path("lcsay.ico")
            if not icon.is_file():        # 源码直跑：图标在仓库根的 assets/ 下
                icon = Path(__file__).resolve().parents[2] / "assets" / "lcsay.ico"
            self.tray = TrayIcon(
                tr(APP_TITLE),
                str(icon) if icon.is_file() else "",
                on_event=lambda action: self.events.put(("tray", {"action": action})),
                menu_provider=self._tray_menu_items,
            )
            if not self.tray.start():
                log.info("托盘没挂上（继续无托盘运行）")
                self.tray = None
        except Exception as exc:  # noqa: BLE001
            log.info("托盘不可用：%s", exc)
            self.tray = None

    def _tray_menu_items(self) -> list:
        """托盘右键菜单的内容。**在托盘线程里被调用**，所以只读快照、不碰 tkinter。"""
        snapshot = getattr(self, "_tray_snapshot", None) or {}
        return [
            ("show", snapshot.get("show") or "Show window"),
            ("toggle", snapshot.get("toggle") or "Start / Stop"),
            None,
            ("quit", snapshot.get("quit") or "Quit"),
        ]

    def _update_tray_snapshot(self) -> None:
        """每轮 _tick 刷一次菜单文案（换语言 / 开始停止后菜单跟着变）。"""
        recording = self.engine.phase == PHASE_RECORDING
        self._tray_snapshot = {
            "show": tr("显示窗口"),
            "toggle": button_label(self.settings.mode, recording),
            "quit": tr("退出"),
        }

    def _on_tray_event(self, action: str) -> None:
        if action == "show":
            self._show_window()
        elif action == "toggle":
            self._toggle()
        elif action == "quit":
            self.quit()

    def _mark_deactivated(self) -> None:
        """窗口过程里被调用：**只置一个标志位**，一个 tkinter 调用都不能有。

        从窗口过程里调 tkinter（哪怕只是 after_idle）会让 CPython 抛
        `Fatal Python error: PyEval_RestoreThread`，进程直接消失 —— 这就是
        「添加语言时切窗口闪退」的真身。真正的活儿交给 _tick（普通 Tk 上下文）。
        """
        self._pending_close_dropdowns = True

    def _close_dropdowns(self) -> None:
        """窗口失去激活时，把展开的下拉列表收起来。

        ttk 的弹出列表是独立的 Toplevel：切到别的窗口后 Tk 有时会把它留在那儿，
        再切回来整块要重绘一遍 —— 表现就是「点开下拉框、切窗口、回来闪一下」。
        主动 unpost 掉，留下的是一个干净状态。
        """
        stack = [self.root]
        while stack:
            node = stack.pop()
            try:
                stack.extend(node.winfo_children())
            except Exception:                   # noqa: BLE001
                continue
            if isinstance(node, ttk.Combobox):
                try:
                    self.root.tk.call("ttk::combobox::Unpost", str(node))
                except Exception:               # noqa: BLE001
                    pass

    def _show_window(self) -> None:
        """托盘左键 / 菜单「显示窗口」：从托盘、最小化、被挡住三种状态都叫得回来。

        只靠 Tk 的 deiconify 是不够的：它改的是 Tk 自己记的 state，窗口真被系统
        最小化（或者被 withdraw 收进托盘）时，这一步什么都不做 —— 这就是以前
        「最小化之后托盘点了没反应」。所以先让 Tk 记账，再让 Win32 把 HWND
        真的还原并提到最前面。
        """
        if self._closing:
            return
        try:
            self.root.deiconify()
        except tk.TclError:
            pass
        host = getattr(getattr(self, "chrome", None), "host", None)
        if host is not None:
            try:
                host.show()
            except Exception as exc:            # noqa: BLE001
                log.info("Win32 还原窗口失败：%s", exc)
        try:
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def _minimize_to_tray(self) -> None:
        """「仅关闭窗口」：收进托盘，程序继续在后台跑。

        没有托盘（被安全软件拦、资源管理器没起来）时退化成最小化到任务栏 ——
        否则窗口一藏，用户就再也找不到这个程序了。
        """
        if self.tray is not None:
            try:
                self.root.withdraw()
            except tk.TclError:
                pass
            self.status_label.configure(
                text=tr("已收进托盘，右键托盘图标可以退出"))
        else:
            try:
                self.chrome.minimize()
            except Exception as exc:            # noqa: BLE001
                log.info("最小化失败：%s", exc)
            self.status_label.configure(
                text=tr("已最小化到任务栏（托盘不可用）"))

    def _on_close_click(self) -> None:
        """窗口右上角 ✕ / 系统关闭：问一次要退出还是只收进托盘。"""
        if self._closing:
            return
        if getattr(self, "host", None) is not None and self.host.is_open():
            return          # 已经有一个浮层了（比如正在问别的），别叠第二个
        def done(choice) -> None:
            if choice == "quit":
                self.quit()
            elif choice == "background":
                self._minimize_to_tray()

        self._choice_dialog(
            "要退出 LCSAY 吗？",
            "「后台运行」会把窗口收进系统托盘，识别与翻译照常工作；"
            "「最小化」同样不会退出程序。",
            [("退出程序", "quit", "primary"),
             ("后台运行", "background", "secondary"),
             ("取消", "cancel", "ghost")],
            on_done=done,
        )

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

    def start_wizard(self) -> None:
        """八步向导：界面语言 → OSC → 麦克风 → 说话方式 → 目标语言 →
        统计 → 悬浮条 → 热键。

        每一步都是「切到那一页 + 把那一行圈出来 + 说清为什么」，因为新手最容易
        卡的地方就是「设置项太多，不知道先动哪个」。向导是浮在窗口底部的卡片，
        不是模态窗口 —— 模态会把要指的控件挡住。
        """
        if getattr(self, "wizard", None) is not None:
            try:
                self.wizard.render()
                return
            except Exception:                   # noqa: BLE001
                self.wizard = None
        try:
            from .wizard import FirstRunWizard

            self.wizard = FirstRunWizard(self, self._wizard_steps())
            self.wizard.show()
        except Exception as exc:                # noqa: BLE001
            log.info("向导打不开（跳过）：%s", exc)
            self.wizard = None
            self._on_wizard_done(skipped=True)

    def _wizard_steps(self) -> list[dict]:
        from .wizard import osc_step_body, osc_step_images

        return [
            {"title": "① 选择界面语言",
             "body": "在下拉框里选你的语言，整份界面会立刻跟着变。"
                     "之后在「关于」页随时能改。",
             "tab": "关于", "anchor": lambda: getattr(self, "lang_combo", None)},
            {"title": "② 打开 VRChat 的 OSC",
             "body": osc_step_body(),
             "tab": "输出", "anchor": lambda: getattr(self, "osc_guide_btn", None),
             "images": osc_step_images()},
            {"title": "③ 选择麦克风",
             "body": "对着麦克风说一句话，上面的电平条会跟着动 —— 动了就说明选对了。"
                     "列表里没有你要的麦克风，就先换上面的「驱动」，再点右边的刷新按钮。",
             "tab": "语音识别", "anchor": lambda: getattr(self, "device_combo", None)},
            {"title": "④ 选择说话方式",
             "body": "按一下热键说一句（默认），或者开「常开连续监听」让程序自己断句。"
                     "在 VR 里手都在控制器上、眼睛还被头显挡着，推荐常开连续监听；"
                     "识别后端推荐 vulkan（约 30 倍实时，字幕才跟得上，"
                     "代价是常驻约 800 MiB 显存）。",
             "tab": "语音识别", "anchor": lambda: getattr(self, "mode_combo", None)},
            {"title": "⑤ 选择目标语言",
             "body": "左边是你说的话的语言，右边是要翻成的语言。"
                     "选完点「完成」，之后在这一页随时能改。",
             "tab": "翻译", "anchor": lambda: getattr(self, "target_combo", None)},
            {"title": "⑥ 看看用了多少",
             "body": "统计页只记数字、不记文本：说了多少句、多少字、平均识别与翻译耗时、"
                     "最近 14 天的用量和目标语言分布。全部存在本地数据目录的 stats.json "
                     "里，随时能删掉重来。",
             "tab": "统计",
             # 整块：标题 + 八张卡片 + 两张图 + 底部那行汇总，一起框
             "anchor": lambda: (getattr(self, "stats_head", None),
                                getattr(self, "stats_cards", None),
                                getattr(self, "stats_charts", None),
                                getattr(self, "stats_misc", None))},
            {"title": "⑦ 调一调底部悬浮条",
             "body": "输出页最下面是底部悬浮条：关掉「显示底部悬浮条」就完全不占屏幕；"
                     "尺寸分小 / 中 / 大三档，主题可以跟随主界面也可以单独指定，"
                     "透明度和离底距离也在这一组里。改完立刻生效，不用重启。",
             "tab": "输出",
             # 整块：小标题 + 显示开关 + 尺寸 / 主题 / 透明度，一起框
             "anchor": lambda: (getattr(self, "overlay_heading", None),
                                getattr(self, "overlay_switch", None),
                                getattr(self, "overlay_size_combo", None),
                                getattr(self, "overlay_theme_combo", None),
                                getattr(self, "overlay_tweak", None))},
            {"title": "⑧ 换个顺手的键",
             "body": "热键就是那个开关：按一次开始说话，再按一次结束；常开监听时就是"
                     "开始 / 停止监听。点「录制」，按下想要的组合就改好了 —— 被别的程序占着时，"
                     "下面这一行会直接写清被谁占用。",
             "tab": "关于",
             # 整块：热键输入 + 录制 / 应用 + 下面那行提示
             "anchor": lambda: tuple(
                 entry.master for entry in
                 (getattr(self, "_hotkey_entries", None) or {}).values())},
            {"title": "⑨ 听懂扬声器里的声音（可选）",
             "body": "想让程序听懂电脑里正在放的声音——游戏对白、别人在语音里说的话——"
                     "就打开这一项。识别结果只显示在屏幕左上角那个固定窗口里，"
                     "不会贴进 VRChat 气泡；它跟随系统默认播放设备，不需要装虚拟声卡；"
                     "热键默认 shift+alt+r，和麦克风那个互不影响，可以同时开。"
                     "这条通道不做边说边改的实时字幕，只显示整句定稿。用不上就点跳过。",
             "tab": "语音识别",
             "anchor": lambda: getattr(self, "speaker_card", None)},
            {"title": "⑩ 读屏幕上的字（可选）",
             "body": "外语界面、菜单、说明看不清时，把这里打开（默认是关的），"
                     "然后按 shift+alt+g 框一块屏幕区域：拖出矩形松手，程序就把这一块读出来"
                     "再翻成你的语言。识别是一次性的——框一次识别一次，不会一直盯着屏幕，"
                     "也不记住上次框在哪里。首次使用要先下载检测与识别两个模型（约 30 MB）。"
                     "用不上就点跳过。",
             "tab": "图像识别",
             "anchor": lambda: self.widgets.get("ocr_enabled")},
        ]

    def _on_wizard_done(self, skipped: bool = False) -> None:
        self.wizard = None
        self.settings.wizard_done = True
        self._schedule_save()
        if skipped:
            self.status_label.configure(text=tr("向导已跳过（「模型与关于」页可以重看）"))
        self.root.after(400, self._first_run_check)

    def _wizard_reveal(self, target, bottom_margin: int = 0,
                       top_margin: int = 0) -> None:
        """把向导要指的控件（一个，或者一整块）滚到看得见的位置。

        设置页是 Canvas + 滚动条。`target` 给一组控件时按并集算 —— 这一步讲的是
        「这一整块」，滚动也得按整块让位，否则只有其中一行进了视野。

        卡片贴着窗口哪一头，就在那一头留出 margin（bottom_margin / top_margin）：
        落在卡片后面同样算「没看见」。
        """
        canvas = getattr(self, "_active_scroll", None)
        if canvas is None or target is None:
            return
        widgets = target if isinstance(target, (list, tuple, set)) else [target]
        try:
            canvas.update_idletasks()
            box = canvas.bbox("all")
            if not box:
                return
            tops, bottoms = [], []
            for widget in widgets:
                if widget is None or not widget.winfo_exists():
                    continue
                top = widget.winfo_rooty() - canvas.winfo_rooty()
                tops.append(top)
                bottoms.append(top + widget.winfo_height())
            if not tops:
                return
            top_px, bottom_px = min(tops), max(bottoms)
            height = max(1, canvas.winfo_height())
            room_top = int(top_margin or 0) + 8
            room_bottom = max(room_top + 1, height - int(bottom_margin or 0) - 8)
            if top_px >= room_top and bottom_px <= room_bottom:
                return                    # 已经完整在视野里，别为了它把上面那行切掉
            total = max(1, box[3] - box[1])
            block = bottom_px - top_px
            room = max(1, room_bottom - room_top)
            offset = canvas.canvasy(0)
            if block <= room * 0.9:
                # 放得下：贴着可用区的下沿放 —— 卡片就正好落在这一块下面
                # （第 1 步要的效果：「下拉栏在上、向导卡片紧跟着在下面」）
                want = bottom_px + offset - (room_bottom - 8)
            else:
                # 比可用区还高：贴上沿，尽量多露
                want = top_px + offset - room_top
            canvas.yview_moveto(max(0.0, min(want, total - height)) / total)
        except Exception as exc:                # noqa: BLE001
            log.info("向导滚动定位失败：%s", exc)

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


MODE_LABELS = {"ptt": "按住/按一下热键定界（ptt）", "vad": "常开连续监听，VAD 自动切句（vad）"}
MODE_VALUES = {v: k for k, v in MODE_LABELS.items()}
BACKEND_LABELS = {"cpu": "cpu（不占显存，约 4 倍实时）",
                  "vulkan": "vulkan（低延迟 ~30 倍实时，常驻约 800 MiB 显存）"}
BACKEND_VALUES = {v: k for k, v in BACKEND_LABELS.items()}
ENGINE_VALUES = {ENGINE_PRESETS[k]["label"]: k for k in ENGINE_PRESETS}
SEP_LABELS = {"nl": "一句一行（nl）", "space": "空格隔开（space）",
              "none": "不分行，直接接在后面（none）"}
SEP_VALUES = {v: k for k, v in SEP_LABELS.items()}
MODEL_MIRROR_NAMES = model_status()["mirrors"]
OVERLAY_SIZE_LABELS = {"small": "小", "medium": "中", "large": "大"}
OVERLAY_SIZE_VALUES = {v: k for k, v in OVERLAY_SIZE_LABELS.items()}
OVERLAY_THEME_LABELS = {"auto": "跟随主界面", "dark": "深色", "light": "浅色"}
OVERLAY_THEME_VALUES = {v: k for k, v in OVERLAY_THEME_LABELS.items()}
CLIP_MODE_LABELS = {"translation": "译文", "source": "原文（ASR）", "both": "译文 (原文)"}
#: 图像识别写剪贴板：识别原文 / 翻译后的译文
OCR_CLIP_LABELS = {"source": "识别原文", "translation": "翻译后译文"}
OCR_CLIP_VALUES = {v: k for k, v in OCR_CLIP_LABELS.items()}
CLIP_MODE_VALUES = {v: k for k, v in CLIP_MODE_LABELS.items()}
PASTE_WHEN_LABELS = {"session": "会话结束时粘一次", "each": "每发一条就粘"}
PASTE_WHEN_VALUES = {v: k for k, v in PASTE_WHEN_LABELS.items()}


#: 句间分隔的三个选项（顺序就是下拉框里的顺序）
SEP_ORDER = ("nl", "space", "none")

#: 导出的 CSV 表头（数据，不参与界面翻译）
CSV_COLUMNS = ("时间", "原文", "译文", "STT (ms)", "翻译 (ms)", "chatbox")

#: 换行与制表符写成常量：拼 CSV/SRT 时按块拼接，不靠字符串转义
NL = chr(10)
TAB = chr(9)


def _row_matches(item: dict, query: str) -> bool:
    """搜索命中：原文、译文、时间其中一处包含就算中。大小写不敏感。"""
    if not query:
        return True
    haystack = " ".join(str(item.get(key) or "") for key in ("src", "dst")).lower()
    if query in haystack:
        return True
    return query in _clock(item.get("ts")).lower()


def _rows_to_csv(items) -> str:
    """会话表 -> CSV 文本。csv.writer 默认就是 CRLF，Excel 双击打开列才对齐。"""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_COLUMNS)
    for item in items:
        stt = item.get("stt_ms")
        tr_ms = item.get("translate_ms")
        payloads = item.get("chatbox") or []
        writer.writerow([
            _clock(item.get("ts")),
            item.get("src") or "",
            item.get("dst") or "",
            int(stt) if stt else "",
            int(tr_ms) if tr_ms else "",
            len(payloads) or "",
        ])
    return buf.getvalue()


def _srt_stamp(seconds: float) -> str:
    """秒 -> SRT 的 HH:MM:SS,mmm。"""
    total = max(0, round(float(seconds or 0) * 1000))
    hours, rest = divmod(total, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _rows_to_srt(items, max_seconds: float = 8.0, min_seconds: float = 1.0) -> str:
    """会话表 -> SRT 字幕。时间戳整体平移到 00:00:00，播放器才从头上开始放。

    每条字幕的结束时间取「下一条的开始」，夹在 min/max 之间：一句译文的朗读
    时长本来就跟下一句的间隔差不多，比固定 3 秒贴合得多。
    """
    rows = [item for item in items if (item.get("dst") or item.get("src"))]
    if not rows:
        return ""
    starts = []
    for item in rows:
        try:
            starts.append(float(item.get("ts") or 0.0))
        except (TypeError, ValueError):
            starts.append(0.0)
    if all(not value for value in starts):      # 没有时间戳（旧数据）：按 4 秒一句排
        starts = [index * 4.0 for index in range(len(rows))]
    base = starts[0]
    blocks = []
    for index, item in enumerate(rows):
        begin = starts[index] - base
        span = (starts[index + 1] - starts[index]
                if index + 1 < len(rows) else max_seconds)
        span = min(max(span, min_seconds), max_seconds)
        text = item.get("dst") or ""
        source = item.get("src") or ""
        if source and source != text:
            text = (text + NL + source) if text else source
        blocks.append(f"{index + 1}{NL}{_srt_stamp(begin)} --> "
                      f"{_srt_stamp(begin + span)}{NL}{text}{NL}")
    return NL.join(blocks)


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
