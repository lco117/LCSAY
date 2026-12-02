"""app 各块共用的常量与纯函数（不依赖 LCSAYApp 实例）。"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from tkinter import ttk

from ..i18n import tr
from ..models import model_status
from ..settings import (
    ENGINE_PRESETS,
)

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


MODE_LABELS = {"ptt": "按住/按一下热键定界（ptt）", "vad": "常开连续监听，VAD 自动切句（vad）"}


MODE_VALUES = {v: k for k, v in MODE_LABELS.items()}


BACKEND_LABELS = {"cpu": "cpu（不占显存，约 4 倍实时）",
                  "vulkan": "vulkan（低延迟 ~30 倍实时，常驻约 800 MiB 显存）"}


BACKEND_VALUES = {v: k for k, v in BACKEND_LABELS.items()}


class _EngineValues(Mapping):
    """界面下拉框的「标签 → 引擎名」映射。

    每次访问都现读 `ENGINE_PRESETS`：`register_backend()` 在界面建好之后才登记的
    后端也能立刻被认出来（以前是 import 时算死的 dict）。
    """

    def _table(self) -> dict[str, str]:
        return {preset["label"]: name for name, preset in ENGINE_PRESETS.items()}

    def __getitem__(self, label):
        return self._table()[label]

    def __iter__(self):
        return iter(self._table())

    def __len__(self) -> int:
        return len(ENGINE_PRESETS)


ENGINE_VALUES = _EngineValues()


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
