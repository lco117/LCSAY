"""界面共用的常量与纯函数：文案表、选项映射、表格行详情、状态栏分档。

不依赖任何界面库，可以直接单测。
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from .export import (  # noqa: F401  (界面与测试从这里取)
    CSV_COLUMNS,
    NL,
    TAB,
)
from .export import clock as _clock
from .export import rows_to_csv as _rows_to_csv  # noqa: F401
from .export import rows_to_srt as _rows_to_srt  # noqa: F401
from .export import srt_stamp as _srt_stamp  # noqa: F401
from .i18n import tr
from .models import model_status
from .settings import (
    ENGINE_PRESETS,
)

#: 悬浮条在一句话结束后多留多久（秒）：短句连读时避免反复 withdraw/deiconify
_OVERLAY_HOLD_S = 0.3
#: 不在说话时，悬浮条冒出来说一句话停多久
OVERLAY_NOTE_S = 2.5


SAVE_DEBOUNCE_MS = 600


#: 「?」气泡自己消失的时间：够读完一段说明，又不至于一直挡着
TIP_LINGER_MS = 20000


#: 日志页只渲染最后这么多行：lcsay.log 上限 2 MB × 4 个归档，全塞进 Text 会卡
LOG_TAIL_LINES = 2000


#: 全局热键：配置统一在「通用与关于」页，顺序就是这里的顺序
HOTKEY_ROWS = (
    ("hotkey", "说话热键（麦克风）"),
    ("speaker_hotkey", "扬声器热键"),
    ("ocr_hotkey", "屏幕翻译框选热键"),
    ("edit_hotkey", "修正气泡热键"),
    ("tts_stop_hotkey", "停止朗读热键"),
    ("tts_toggle_hotkey", "同声传译开关热键"),
    ("type_hotkey", "打字说话热键"),
    ("sound_stop_hotkey", "停止所有音效热键"),
    ("scene_hotkey", "切换场景热键"),
    ("recall_hotkey", "再看刚才的字幕热键"),
    ("dictation_hotkey", "边说边粘贴开关热键"),
)


#: 清空或填错时的兜底值
HOTKEY_DEFAULTS = {
    "tts_stop_hotkey": "shift+alt+x",
    "tts_toggle_hotkey": "shift+alt+v",
    "hotkey": "shift+alt+t",
    "speaker_hotkey": "shift+alt+r",
    "ocr_hotkey": "shift+alt+g",
    "edit_hotkey": "shift+alt+y",
    "type_hotkey": "shift+alt+c",
    "sound_stop_hotkey": "shift+alt+z",
    "scene_hotkey": "shift+alt+s",
    "recall_hotkey": "shift+alt+b",
    "dictation_hotkey": "shift+alt+n",
}


#: 首页表格「来源」列的显示名。通道是内部键，界面要说人话。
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
    return tr("1 条") if n == 1 else tr("{n} 条（翻页）", n=n)


#: 展开详情最后那句操作提示
COLLAPSE_HINT = "（双击同一行、点右上角 ✕ 或按 Esc 收起）"


def _row_detail(item: dict, collapse_hint: str = COLLAPSE_HINT) -> str:
    """一行数据的完整视图（展开面板用）：时间、耗时、原文、译文、chatbox 报文。"""
    stt = item.get("stt_ms")
    tr_ms = item.get("translate_ms")
    channel = str(item.get("channel") or "mic")
    source = tr(CHANNEL_LABELS.get(channel, channel))
    out = [tr("{time}    来源 {source}    STT {stt} ms    翻译 {mt} ms",
              time=_clock(item.get("ts")), source=source,
              stt=int(stt) if stt else "—", mt=int(tr_ms) if tr_ms else "—"), ""]
    out.append(tr("原文：{body}", body=item.get("src") or ""))
    out.append(tr("译文：{body}", body=item.get("dst") or ""))
    if item.get("roman"):
        out.append(tr("注音：{body}", body=item["roman"]))
    out.append("")
    payloads = item.get("chatbox") or []
    if not payloads:
        out.append(tr("chatbox 报文：无（OSC 关闭，或这一句没发出去）"))
    else:
        out.append(tr("chatbox 报文（{n} 条，一次发送一个 JSON 元素）：", n=len(payloads)))
        for index, payload in enumerate(payloads, 1):
            args = payload.get("args") or []
            text = args[0] if args else ""
            out.append(f"  [{index}] {_clock(payload.get('ts'))}  " + tr("{n} 字", n=len(text)))
            pretty = json.dumps({k: payload.get(k) for k in ("address", "args")},
                                ensure_ascii=False, indent=2)
            out.extend("  " + part for part in pretty.splitlines())
    out.append("")
    out.append(tr(collapse_hint))
    return chr(10).join(out)


#: 「?」气泡的正文。key 就是界面上那一行的中文原文（tr() 之前），
#: 所以查表在翻译之前发生，换界面语言不影响命中。
HELP_TIPS: dict[str, str] = {
    "认人松紧": "宁可漏标：要很像、并且明显比第二像的人更像才标，拿不准的句子不标人、也不上色（显示成默认白色），错标最少，推荐。多标一点：差不多像就标，标出来的人更多，但容易把不同的人认成一个。",  # noqa: E501
    "新声音攒够几句才编号": "遇到谁都不像的声音，不会马上当成新的人：要先攒够这么多句互相很像、又清楚的话（单人、不太短），才给他编号，并回头把前面那几句补上标记。设成 1 就是听到一句就编号。候选的声音只放在内存里，关掉软件就忘。",  # noqa: E501
    "自动分配端口（OSCQuery）": "开着时 VRChat 自己找到本软件，能和面捕等其他 OSC 程序同时用。用 OSC 路由工具转发静音状态时才需要关掉、填固定端口。",  # noqa: E501
    "朗读语言": "选了别的语言时，每句翻两份：一份朗读，一份发气泡。",
    "我的麦克风原声": "由本软件送：软件把你的真麦克风原样转送到虚拟声卡，朗读也进同一路，VRChat 麦克风选 CABLE Output 就行；打开「同声传译关着时也送」就不用来回换麦克风。本软件不送：麦克风只用来识别，原声由你的调音软件直接送，不增加延迟，本软件只送朗读。",  # noqa: E501
    "朗读时，对方听不到我的原声（消除回音）": "对方能听到回音时打开：朗读的这几秒先不把你的真麦克风送过去。你说的话照常识别和翻译。",  # noqa: E501
    "学习模式": "识别出的话已经是朗读语言时不再念（翻译和气泡照常），适合跟读练口语。判断只看文字：中、日、韩、俄能分清；英、法、德、西等都用拉丁字母，彼此分不开（朗读语言是英语时，带重音符号的字母稍多就不算英语）。打字发的话照常朗读。",  # noqa: E501
    "响度对齐": "每条音效录得有大有小。打开后播放时自动拉到差不多响，不改原文件；本来很小又带尖锐声的，可能仍略小。",  # noqa: E501
    "启用气泡看板": "打开后，不说话翻译时聊天框里一直显示下面写的内容，周围的人都看得到。行尾的 {} 按钮插入时间、歌名、电脑状态这些会自己变的值；拿不到的显示「—」。可以做几套看板，每套几页轮流显示。",  # noqa: E501
    "内容变化最快几秒刷新一次": "时间、进度条这类内容在变时，看板最快隔这么久换一次气泡。调小更跟手，但换得太勤，气泡会一直闪。",  # noqa: E501
    "内容不变时几秒重发一次": "内容没变也要隔这么久重发一次，不然 VRChat 里的气泡过一会儿就自己消失了。比上面的刷新间隔还小时，按刷新间隔算。",  # noqa: E501
    "音乐变量只认": "歌名、歌手、进度这些变量默认读系统当前在放的任何软件（浏览器里放的视频也算）。选了某个播放器，别的软件放的就不再读。点歌插件的暂停 / 下一曲等语音控制也只作用于它。",  # noqa: E501
    "这一页停留": "每页可以单独设停留时长，填 0 或最小值表示跟上面的翻页间隔一样；想让哪页显示久一点就调大它。",  # noqa: E501
    "翻页间隔": "多页看板每隔这么久翻到下一页，每个看板各设各的，内容多的页可以留长一点。翻页也算内容变化，所以不会比下面的「内容变化最快几秒刷新一次」更快。",  # noqa: E501
    "说完话后自动恢复": "说话翻译时看板让开。翻译完过了这么多秒没有新内容，看板自动回到聊天框。",
    # 只给「名字看不出含义」的项挂问号，一看就懂的（麦克风、主题、日志级别……）不挂。
    # key 是界面上那行的中文原文（tr() 之前），换界面语言不影响命中。
    "驱动": "麦克风走哪套音频接口。默认 MME 兼容性最好；换驱动后麦克风列表会跟着换。",
    "触发方式": "静音联动：游戏里解除静音就开始、静音就结束（热键照样能用）。"
               "按键开关：按一下开始，再按一下结束。按住说话：长按热键，松开结束。"
               "热键在「通用与关于」页改，可以绑鼠标侧键。",
    "识别后端": "用 CPU 还是显卡来识别。显卡通常更快，但占约 800 MB 显存、会和游戏抢显卡；"
               "有的机器 CPU 反而更快，点「测试哪个快」就知道。",
    "实时字幕": "边说边出下面那行字幕，只是预览；译文按整段识别结果翻，所以更准。用 CPU 识别时字幕会慢一些。扬声器通道也用这里的字幕设置。",  # noqa: E501
    "实时上屏：话没说完先刷进 VRChat 气泡": "正在说的话边说边出现在气泡里，说完用整句（和译文）覆盖。开着「边说边翻」时排成「译文 (正在说的原文)」。需要在「发送与悬浮条」页打开 OSC 和翻译气泡。",  # noqa: E501
    "实时上屏最短间隔": "越小越跟手；VRChat 发得太密会吞掉一部分，一般 0.8～1.2 秒合适。",
    "边说边翻：话没说完先出译文": "已经成句的部分先翻出来，说完用整句覆盖。气泡里实时刷新成「译文 (正在说的原文)」，排法和「发送与悬浮条」页的翻译气泡一致；悬浮条只显示原文。翻译请求会多好几倍，按量计费的服务要留意。",  # noqa: E501
    "翻译气泡发进 VRChat": "关掉后，你说的话（原文和译文）不再发进 VRChat 气泡；识别、翻译、朗读和首页预览照常。",  # noqa: E501
    "气泡看板发进 VRChat": "关掉后，气泡看板只在看板页预览，不发进 VRChat。",
    "字幕窗口长度": "字幕每轮最多往回看多长的音频。调大长句不易切断，但字幕更慢。",
    "字幕重识别间隔（0=自动）": "字幕多久刷新一次，0 = 自动。调小更跟手，但更吃性能。",
    "字幕不限频（高级）": "默认会按识别耗时自动放慢字幕刷新：显卡识别最多占约 20% 的时间（CPU 约 35%），减少游戏掉帧。打开后回到不限频：按上面的间隔一直刷，字幕更跟手，但更吃显卡 / CPU。只影响字幕预览，不影响每句定稿的准确率；Edge 在线识别不受影响。",  # noqa: E501
    "单段上限": "一直不停地说时，到这么长就强制切一句送去翻译。",
    "气泡停留（短条 → 满页）": "一条气泡发出去后至少停多久，才会换下一条。左边是短条的最短停留，右边是装满一页（约 140 字）的停留，中间的按字数估。发得比这更快时，新译文会排队，或并进上一条往上加。嫌翻得太慢就调小，嫌刷得太快看不清就调大。",  # noqa: E501
    "翻页上限": "一句译文太长时会拆成几条气泡轮流显示，这里是最多分几条；再多的并进最后一条，并截断。",  # noqa: E501
    "句间分隔": "一次发出去好几句时，句子之间怎么接：一句一行、空格隔开，"
               "或者干脆不分行直接接在后面（最省字符，但读起来最挤）。",
    "字幕定稿静音": "一句话之后安静多久，才算这句说完了、可以送去翻译和显示。"
                      "调小出译文更快，但换气时容易把一句话切成两半；"
                      "调大不容易切碎，但每句译文会晚一点出来。",
    "翻译引擎": "用哪个翻译服务。Index-Translate 是 B 站公开的免费接口，不用填密钥；"
               "另一个用来接自己的网关、DeepSeek 或者本地跑的 Ollama。"
               "切换会顺带换掉下面的接口地址和模型名。",
    "同时翻译几句（并发）": "最多同时发几个翻译请求。说话快、字多时调大，译文出得更快，但容易被对方限速；设成 1 是一句翻完再翻下一句。只管翻译这一步，和气泡怎么拼无关。",  # noqa: E501
    "一条气泡最多放几句（并条）": "翻好的句子往同一条气泡里最多塞几句，只管气泡怎么拼，和翻译同时翻几句互不限制。塞得越多越容易超过单条字符上限而翻页，译文带原文时一条气泡会长一倍。",  # noqa: E501
    "短句并条上限": "上一条译文太短时，把下一句接着往上加，省一次气泡刷新。"
                      "填 0 就不合并。",
    "单条字符上限": "一条游戏气泡最多放多少字符。VRChat 硬限 144，"
                   "默认留 4 个字符给 1/3 这种翻页标记。",
    "源语言 → 目标语言": "左边是你说的话的语言，右边是要翻成的语言。"
                       "内置表只列了翻译端点见过的语种；没有你要的，点右边的"
                       "「添加语言」自己加一行（代码 + 名称），加完立刻能选。",
    "启用热词表": "关掉就让整张表不起作用，写的内容还留着，勾上就恢复。"
                 "热词只影响识别时把它听成哪个写法，不会改变翻译结果。",
}


#: 状态栏三档颜色（都是页面上别处没用过的柔和色；错误用主题的 danger）
STATUS_ERROR_WORDS = ("失败", "错误", "占用", "无法", "异常", "超时", "拒绝", "缺少", "没启用",
                      "failed", "error", "occupied", "unable", "denied", "missing")


STATUS_WARN_WORDS = ("注意", "警告", "建议", "还没", "请先", "稍等",
                     "note", "warning", "please")


def status_level(text: str) -> str:
    """状态栏一行文字该用哪一档颜色：error / warn / info。"""
    if any(word in text for word in STATUS_ERROR_WORDS):
        return "error"
    if any(word in text for word in STATUS_WARN_WORDS):
        return "warn"
    return "info"


def button_label(recording: bool) -> str:
    """主按钮文案。"""
    return tr("结束") if recording else tr("开始说话")


def status_text(seconds: float) -> str:
    return tr("录音中 {s}s", s=f"{seconds:.0f}")


#: 引擎阶段 -> (状态文案, 色调)
PHASE_LABELS = {"idle": ("就绪", "dim"), "ready": ("就绪", "ok"),
                "loading": ("加载模型…", "warn"), "recording": ("录音中", "danger"),
                "finalizing": ("翻译中…", "accent"), "error": ("出错了", "danger")}


def phase_status(state: dict, model_loading: bool = False) -> tuple[str, str]:
    """状态胶囊 / 悬浮条的那句话与色调（已翻译）。"""
    phase = str(state.get("phase") or "idle")
    text, tone = PHASE_LABELS.get(phase, (phase, "dim"))
    text = tr(text)
    if phase == "recording":
        text = status_text(float(state.get("recording_s") or 0.0))
    if model_loading and phase in ("idle", "ready"):
        text, tone = tr(PHASE_LABELS["loading"][0]), "warn"
    return text, tone


MODE_LABELS = {"mute": "VRChat 静音联动（默认）", "ptt": "按键开关：按一下开始，再按一下结束",
               "hold": "按住说话：长按热键，松开结束"}


BACKEND_LABELS = {"cpu": "Qwen3-ASR · CPU（不占显存）",
                  "vulkan": "Qwen3-ASR · 显卡 vulkan",
                  "cohere-cpu": "Cohere 2 Nano · CPU（不占显存，不支持热词）",
                  "cohere-vulkan": "Cohere 2 Nano · 显卡 vulkan（不支持热词）",
                  "sensevoice": "SenseVoice · CPU（不占显卡）",
                  "edge": "Edge 在线识别（几乎不占本机，随时可能失效）",
                  "api": "云端识别 · OpenAI 兼容接口（说完一句才出字）",
                  "aliqwen": "云端识别 · 阿里 Qwen3-ASR（边说边出字）",
                  "alifun": "云端识别 · 阿里 Fun-ASR（边说边出字）"}


#: Qwen3-ASR 能选的大小（设置里的 `asr_model`）。Cohere 也存在 `asr_model` 里，
#: 但界面上它是单独的识别后端（上面的 cohere-cpu / cohere-vulkan）
ASR_MODEL_LABELS = {"0.6b": "0.6B（默认，下载 811 MB）",
                    "1.7b": "1.7B（更大更准，下载 1447 MB）"}


class _EngineValues(Mapping):
    """界面下拉框的「标签 → 引擎名」映射。

    每次访问都现读 `ENGINE_PRESETS`：`register_backend()` 在界面建好之后才登记的
    后端也能立刻被认出来（以前是 import 时算死的 dict）。
    """

    def _table(self) -> dict[str, str]:
        table: dict[str, str] = {}
        for name, preset in ENGINE_PRESETS.items():
            label = preset.get("label") if isinstance(preset, dict) else None
            if label:
                table[str(label)] = name
        return table

    def __getitem__(self, label):
        return self._table()[label]

    def __iter__(self):
        return iter(self._table())

    def __len__(self) -> int:
        return len(ENGINE_PRESETS)


ENGINE_VALUES = _EngineValues()


SEP_LABELS = {"nl": "一句一行（nl）", "space": "空格隔开（space）",
              "none": "不分行，直接接在后面（none）"}


MODEL_MIRROR_NAMES = model_status()["mirrors"]


OVERLAY_SIZE_LABELS = {"small": "小", "medium": "中", "large": "大"}


OVERLAY_THEME_LABELS = {"auto": "跟随主界面", "dark": "深色", "light": "浅色"}


CLIP_MODE_LABELS = {"translation": "译文", "source": "原文（ASR）", "both": "译文 (原文)"}


#: 图像识别写剪贴板：识别原文 / 翻译后的译文
OCR_CLIP_LABELS = {"source": "识别原文", "translation": "翻译后译文"}


PASTE_WHEN_LABELS = {"session": "会话结束时粘一次", "each": "每发一条就粘"}


#: 句间分隔的三个选项（顺序就是下拉框里的顺序）
SEP_ORDER = ("nl", "space", "none")


def _row_matches(item: dict, query: str) -> bool:
    """搜索命中：原文、译文、时间其中一处包含就算中。大小写不敏感。"""
    if not query:
        return True
    haystack = " ".join(str(item.get(key) or "") for key in ("src", "dst")).lower()
    if query in haystack:
        return True
    return query in _clock(item.get("ts")).lower()
