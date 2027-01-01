"""用户设置：一个 dataclass，一份 JSON。

设计取舍：
- 全部扁平字段，界面控件一一对应，不做嵌套 —— 设置页只有一屏，嵌套只会让
  「保存/恢复默认」多出几层无用代码。
- 读的时候对未知键静默忽略、对类型做宽松强转：老版本的配置文件永远能打开，
  坏值退回默认而不是让程序起不来。
- 写用「临时文件 + 原子替换」，程序被杀也不会留下半截 JSON。
"""

from __future__ import annotations

import copy
import itertools
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import (
    board,
    bubble_layout,
    chunking,
    fish_favorites,
    providers,
    scenes,
    screen_scale,
    soundpad,
)
from .palette import ACCENTS
from .paths import config_path
from .secrets import harden, protect, replace_keeping_acl, unprotect
from .styles import (
    NO_STYLE,
    format_custom,
    format_tones,
    is_known,
    parse_custom,
    parse_tones,
    style_line,
)
from .vr import shortcuts as vr_shortcut_table

log = logging.getLogger("settings")

# 落盘时要加密的字段：API key 与 GitHub 只读 token
UI_SCALE_MIN, UI_SCALE_MAX, UI_SCALE_STEP = 0.8, 1.5, 0.1

SECRET_FIELDS = ("api_key", "update_token", "remote_api_key", "deepl_api_key",
                 "google_api_key", "microsoft_api_key", "fish_api_key", "api_token",
                 "deepseek_tts_key", "ali_tts_key",
                 "openai_profiles", "asr_api_key", "asr_api_profiles", "ali_asr_key")

#: 声音要发出去的识别后端（设置里的 `asr_backend`）；后三个要自备密钥，见 cloud_asr.py
CLOUD_ASR = ("api", "aliqwen", "alifun")
ONLINE_ASR = ("edge", *CLOUD_ASR)
TTS_ENGINES = ("windows", "edge", "fish", "deepseek", "ali", "local")

#: ISO 639-1 全表（183 个现行代码）。每行 code|英文名|中文名，冷门语种没有通行中文名就留空。
#: 英文名会原样进翻译提示词，所以必须是模型认识的写法；中文名只用于界面显示。
#: 「添加语言」的下拉框直接列这张表，用户不用自己敲代码。
_ISO_RAW = """

aa|Afar|阿法尔语
ab|Abkhazian|阿布哈兹语
ae|Avestan|
af|Afrikaans|南非荷兰语
ak|Akan|阿肯语
am|Amharic|阿姆哈拉语
an|Aragonese|阿拉贡语
ar|Arabic|阿拉伯语
as|Assamese|阿萨姆语
av|Avaric|阿瓦尔语
ay|Aymara|艾马拉语
az|Azerbaijani|阿塞拜疆语
ba|Bashkir|巴什基尔语
be|Belarusian|白俄罗斯语
bg|Bulgarian|保加利亚语
bi|Bislama|比斯拉马语
bm|Bambara|班巴拉语
bn|Bengali|孟加拉语
bo|Tibetan|藏语
br|Breton|布列塔尼语
bs|Bosnian|波斯尼亚语
ca|Catalan|加泰罗尼亚语
ce|Chechen|车臣语
ch|Chamorro|查莫罗语
co|Corsican|科西嘉语
cr|Cree|克里语
cs|Czech|捷克语
cu|Church Slavonic|教会斯拉夫语
cv|Chuvash|楚瓦什语
cy|Welsh|威尔士语
da|Danish|丹麦语
de|German|德语
dv|Divehi|迪维希语
dz|Dzongkha|宗喀语
ee|Ewe|埃维语
el|Greek|希腊语
en|English|英语
eo|Esperanto|世界语
es|Spanish|西班牙语
et|Estonian|爱沙尼亚语
eu|Basque|巴斯克语
fa|Persian|波斯语
ff|Fulah|富拉语
fi|Finnish|芬兰语
fj|Fijian|斐济语
fo|Faroese|法罗语
fr|French|法语
fy|Western Frisian|西弗里西亚语
ga|Irish|爱尔兰语
gd|Scottish Gaelic|苏格兰盖尔语
gl|Galician|加利西亚语
gn|Guarani|瓜拉尼语
gu|Gujarati|古吉拉特语
gv|Manx|马恩语
ha|Hausa|豪萨语
he|Hebrew|希伯来语
hi|Hindi|印地语
ho|Hiri Motu|
hr|Croatian|克罗地亚语
ht|Haitian|海地克里奥尔语
hu|Hungarian|匈牙利语
hy|Armenian|亚美尼亚语
hz|Herero|赫雷罗语
ia|Interlingua|国际语
id|Indonesian|印尼语
ie|Interlingue|
ig|Igbo|伊博语
ii|Sichuan Yi|彝语
ik|Inupiaq|因纽皮雅特语
io|Ido|伊多语
is|Icelandic|冰岛语
it|Italian|意大利语
iu|Inuktitut|因纽特语
ja|Japanese|日语
jv|Javanese|爪哇语
ka|Georgian|格鲁吉亚语
kg|Kongo|刚果语
ki|Kikuyu|基库尤语
kj|Kuanyama|宽亚玛语
kk|Kazakh|哈萨克语
kl|Kalaallisut|格陵兰语
km|Khmer|高棉语
kn|Kannada|卡纳达语
ko|Korean|韩语
kr|Kanuri|卡努里语
ks|Kashmiri|克什米尔语
ku|Kurdish|库尔德语
kv|Komi|科米语
kw|Cornish|康沃尔语
ky|Kyrgyz|吉尔吉斯语
la|Latin|拉丁语
lb|Luxembourgish|卢森堡语
lg|Ganda|卢干达语
li|Limburgish|林堡语
ln|Lingala|林加拉语
lo|Lao|老挝语
lt|Lithuanian|立陶宛语
lu|Luba-Katanga|卢巴语
lv|Latvian|拉脱维亚语
mg|Malagasy|马达加斯加语
mh|Marshallese|马绍尔语
mi|Maori|毛利语
mk|Macedonian|马其顿语
ml|Malayalam|马拉雅拉姆语
mn|Mongolian|蒙古语
mr|Marathi|马拉地语
ms|Malay|马来语
mt|Maltese|马耳他语
my|Burmese|缅甸语
na|Nauru|瑙鲁语
nb|Norwegian Bokmal|书面挪威语
nd|North Ndebele|北恩德贝莱语
ne|Nepali|尼泊尔语
ng|Ndonga|恩敦加语
nl|Dutch|荷兰语
nn|Norwegian Nynorsk|新挪威语
no|Norwegian|挪威语
nr|South Ndebele|南恩德贝莱语
nv|Navajo|纳瓦霍语
ny|Chichewa|齐切瓦语
oc|Occitan|奥克语
oj|Ojibwa|奥吉布瓦语
om|Oromo|奥罗莫语
or|Oriya|奥里亚语
os|Ossetian|奥塞梯语
pa|Punjabi|旁遮普语
pi|Pali|巴利语
pl|Polish|波兰语
ps|Pashto|普什图语
pt|Portuguese|葡萄牙语
qu|Quechua|克丘亚语
rm|Romansh|罗曼什语
rn|Kirundi|基隆迪语
ro|Romanian|罗马尼亚语
ru|Russian|俄语
rw|Kinyarwanda|卢旺达语
sa|Sanskrit|梵语
sc|Sardinian|撒丁语
sd|Sindhi|信德语
se|Northern Sami|北萨米语
sg|Sango|桑戈语
si|Sinhala|僧伽罗语
sk|Slovak|斯洛伐克语
sl|Slovenian|斯洛文尼亚语
sm|Samoan|萨摩亚语
sn|Shona|绍纳语
so|Somali|索马里语
sq|Albanian|阿尔巴尼亚语
sr|Serbian|塞尔维亚语
ss|Swati|斯威士语
st|Southern Sotho|南索托语
su|Sundanese|巽他语
sv|Swedish|瑞典语
sw|Swahili|斯瓦希里语
ta|Tamil|泰米尔语
te|Telugu|泰卢固语
tg|Tajik|塔吉克语
th|Thai|泰语
ti|Tigrinya|提格里尼亚语
tk|Turkmen|土库曼语
tl|Tagalog|他加禄语
tn|Tswana|茨瓦纳语
to|Tonga|汤加语
tr|Turkish|土耳其语
ts|Tsonga|聪加语
tt|Tatar|鞑靼语
tw|Twi|契维语
ty|Tahitian|塔希提语
ug|Uyghur|维吾尔语
uk|Ukrainian|乌克兰语
ur|Urdu|乌尔都语
uz|Uzbek|乌兹别克语
ve|Venda|文达语
vi|Vietnamese|越南语
vo|Volapuk|沃拉普克语
wa|Walloon|瓦隆语
wo|Wolof|沃洛夫语
xh|Xhosa|科萨语
yi|Yiddish|意第绪语
yo|Yoruba|约鲁巴语
za|Zhuang|壮语
zh|Chinese|中文
zu|Zulu|祖鲁语
"""


def _parse_iso(raw: str) -> list[tuple[str, str, str]]:
    table: list[tuple[str, str, str]] = []
    for line in raw.strip().splitlines():
        parts = [item.strip() for item in line.split("|")]
        if len(parts) != 3 or not parts[0]:
            continue
        table.append((parts[0], parts[1], parts[2]))
    return table


ISO_LANGS: list[tuple[str, str, str]] = _parse_iso(_ISO_RAW)
ISO_BY_CODE: dict[str, tuple[str, str]] = {code: (en, cn) for code, en, cn in ISO_LANGS}


# 内置语言：code -> 英文名（英文名会原样进翻译提示词，所以必须是模型认识的写法）
BUILTIN_LANG_NAMES = {
    "zh": "Chinese",
    "zh-Hant": "Traditional Chinese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "ru": "Russian",
    "pt": "Portuguese",
    "it": "Italian",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "ar": "Arabic",
    "tr": "Turkish",
    "pl": "Polish",
    "nl": "Dutch",
    "uk": "Ukrainian",
    "hi": "Hindi",
}

BUILTIN_LANG_LABELS = {
    "zh": "中文",
    "zh-Hant": "繁体中文",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "es": "西班牙语",
    "fr": "法语",
    "de": "德语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "th": "泰语",
    "vi": "越南语",
    "id": "印尼语",
    "ar": "阿拉伯语",
    "tr": "土耳其语",
    "pl": "波兰语",
    "nl": "荷兰语",
    "uk": "乌克兰语",
    "hi": "印地语",
}

#: 运行期生效的语言表 = 内置 + 用户自己加的。**就地改**这两个 dict：
#: translator / cli 都是 `from .settings import LANG_NAMES` 拿的同一个对象，
#: 换成新对象那些模块就还指着旧的。
LANG_NAMES: dict[str, str] = dict(BUILTIN_LANG_NAMES)
LANG_LABELS: dict[str, str] = dict(BUILTIN_LANG_LABELS)

#: 自定义语言的分隔符：一行一个，也认逗号/分号
_CUSTOM_LANG_SPLIT = re.compile("[" + chr(13) + chr(10) + ",，、;；]+")


def parse_custom_langs(raw: str | None) -> dict[str, str]:
    """把「code=名称」的自定义语言表解析成 dict。

    认这几种写法：`pt=葡萄牙语`、`pt 葡萄牙语`、`pt:葡萄牙语`。
    code 统一小写（`zh-TW` 这种带地区的保留大小写）。
    """
    result: dict[str, str] = {}
    for piece in _CUSTOM_LANG_SPLIT.split(raw or ""):
        item = piece.strip()
        if not item:
            continue
        for sep in ("=", ":", " ", "	"):
            if sep in item:
                code, _, name = item.partition(sep)
                break
        else:
            continue
        code, name = code.strip(), name.strip()
        if not code or not name or len(code) > 12:
            continue
        if code.lower() in (c.lower() for c in BUILTIN_LANG_NAMES):
            continue                     # 内置的不让覆盖
        result[code] = name
    return result


def refresh_languages(raw_custom: str | None = None) -> dict[str, str]:
    """按「内置 + 自定义」重建语言表（就地改，import 过的模块同步看到）。"""
    custom = parse_custom_langs(raw_custom)
    LANG_NAMES.clear()
    LANG_NAMES.update(BUILTIN_LANG_NAMES)
    LANG_LABELS.clear()
    LANG_LABELS.update(BUILTIN_LANG_LABELS)
    for code, name in custom.items():
        # 自定义语言同时充当「提示词里的英文名」和「界面里的显示名」
        LANG_NAMES[code] = name
        LANG_LABELS[code] = name
    return custom

# ---- 热词表 ----
# 词条交给 transcribe.cpp 的 vocabulary（Qwen3-ASR 的 capabilities 里
# vocabulary=True），识别阶段就把同音字定成这里写下的写法：小玲 → 小绫。
#
# 实测（CPU 后端，4.3 s 中文音频，Q8_0）：热词按优先级逐条进入解码上下文，
# 每多 1 条约 +45 ms prefill —— 4 条 1.35 s、10 条 1.56 s、20 条 1.97 s、
# 40 条 2.89 s、150 条 8.87 s（裸跑 1.43 s）。vulkan 后端几乎不涨
# （40 条 0.22 s vs 裸跑 0.21 s）。实时字幕每 400~900 ms 就要重解码一次，
# 所以条数必须有个说法：WARN 之上界面提示，MAX 之上直接截断。
HOTWORD_WARN = 60
HOTWORD_MAX = 120
HOTWORD_MAX_CHARS = 40          # 单条上限：再长是句子，不是名词
HOTWORD_EXAMPLE = (
    "小绫\n"
    "绫波\n"
    "桐谷和人\n"
    "VRChat\n"
    "VRCDN\n"
    "OBS Studio\n"
    "Discord\n"
)

_SPLIT_HOTWORDS = re.compile(r"[\r\n,，、;；|]+")



def split_hotwords(raw: str | None) -> list[str]:
    """按分隔符切开、收拾空白，一条不丢（界面增删时照这个写回，不动用户原有内容）。"""
    text = (raw or "").replace("\ufeff", "")
    pieces = (" ".join(piece.split()) for piece in _SPLIT_HOTWORDS.split(text))
    return [piece for piece in pieces if piece]


def parse_hotwords(raw: str | None) -> list[str]:
    """把「一行一个 / 逗号 / 顿号 / 分号」分隔的热词表解析成优先级列表。

    transcribe.cpp 的 vocabulary 是**按优先级排序的 list**：传字符串或 set 会
    直接抛 InvalidArgument，所以这里统一出 list，并且保序去重（先写的更优先）。
    """
    seen: set[str] = set()
    terms: list[str] = []
    for term in split_hotwords(raw):        # 空白已压掉，但保留 VR Chat 里的空格
        if len(term) > HOTWORD_MAX_CHARS:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= HOTWORD_MAX:
            break
    return terms


# 预置端点。Index-Translate 是 B 站公开的免费翻译端点（无需密钥，只认自家 UA），
# 模型 Index-Nailong-9B；另一条是标准 OpenAI 兼容端点，用于本机网关/DeepSeek/Ollama。
# 首次运行（只走一次）时，两条通道的语言对跟随界面语言：源语言 = 界面语言，
# 目标语言取一个"对方可能在用的语言"。之后用户怎么改都不再被覆盖。
# 键是界面语言代码（i18n.LANGUAGES 里那七个），值是 (我这边说什么, 对方说什么)。
LANG_FOLLOW: dict[str, tuple[str, str]] = {
    "zh": ("zh", "en"),
    "en": ("en", "zh"),
    "ja": ("ja", "en"),
    "ko": ("ko", "en"),
    "de": ("de", "en"),
    "es": ("es", "en"),
    "ru": ("ru", "en"),
}

# 本地翻译模型的三个量化档。键落盘（稳定），值给界面与下载器用。
LOCAL_QUANTS: dict[str, dict] = {
    "small": {
        "label": "小",
        "file": "Index-Translate-2B.Q3_K_M.gguf",
        "bytes": 1_127_802_368,
        "size_text": "1.13 GB",
        "vram_text": "1.4 GiB",
    },
    "standard": {
        "label": "标准",
        "file": "Index-Translate-2B.Q4_K_M.gguf",
        "bytes": 1_312_164_352,
        "size_text": "1.31 GB",
        "vram_text": "1.7 GiB",
    },
    "high": {
        "label": "高",
        "file": "Index-Translate-2B.Q5_K_M.gguf",
        "bytes": 1_454_787_072,
        "size_text": "1.45 GB",
        "vram_text": "1.9 GiB",
    },
}

ENGINE_INDEX = "index"
ENGINE_OPENAI = "openai"
ENGINE_LOCAL = "local"
ENGINE_DEEPL = "deepl"
ENGINE_GOOGLE = "google"
ENGINE_MICROSOFT = "microsoft"
#: 机器翻译服务（不是大模型端点）：各用各的密钥字段，源语言 auto 会原样交给服务
#: 免密钥的公开接口（非官方，没有保证）。这个顺序也是下拉框和自动切换的顺序
ENGINE_EDGE = "edge"
ENGINE_VOLC = "volc"
ENGINE_GTX = "gtx"
ENGINE_BING = "bing"
FREE_ENGINES = (ENGINE_EDGE, ENGINE_VOLC, ENGINE_GTX, ENGINE_BING)
SERVICE_ENGINES = (ENGINE_DEEPL, ENGINE_GOOGLE, ENGINE_MICROSOFT, *FREE_ENGINES)

ENGINE_PRESETS = {
    ENGINE_LOCAL: {
        "label": "本地翻译模型（本机运行，不联网）",
        "base_url": "http://127.0.0.1:8123/v1",
        "model": "index-translate-2b",
        "api_key": "local",
        "user_agent": "",
    },
    ENGINE_INDEX: {
        "label": "Index-Translate（B 站公开端点，免密钥）",
        "base_url": "https://index-translate.bilibili.com/v1",
        "model": "Index-Nailong-9B",
        "api_key": "sk-index-translate",
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "bili_mode": True,
    },
    ENGINE_OPENAI: {
        "label": "OpenAI 兼容端点（DeepSeek / 通义千问 / Gemini / OpenAI / 硅基流动 / Ollama / 自己填）",  # noqa: E501
        "base_url": "http://127.0.0.1:8787/v1",
        "model": "deepseek-v4.1-flash",
        "api_key": "sk-local",
        "user_agent": "",
        "bili_mode": False,
    },
    ENGINE_DEEPL: {
        "label": "DeepL（官方接口，需填 API Key）",
        "base_url": "https://api.deepl.com",
        "model": "deepl",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_GOOGLE: {
        "label": "Google 翻译（Cloud Translation，需填 API Key）",
        "base_url": "https://translation.googleapis.com/language/translate/v2",
        "model": "nmt",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_MICROSOFT: {
        "label": "微软翻译（官方接口，需填 API Key）",
        "base_url": "https://api.cognitive.microsofttranslator.com",
        "model": "microsoft",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_EDGE: {
        "label": "微软翻译 Edge（免密钥，非官方接口）",
        "base_url": "https://edge.microsoft.com/translate/translatetext",
        "model": "edge",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_VOLC: {
        "label": "火山翻译（免密钥，非官方接口）",
        "base_url": "https://translate.volcengine.com/crx/translate/v1/",
        "model": "volc",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_GTX: {
        "label": "Google 网页翻译（免密钥，非官方接口）",
        "base_url": "https://translate.googleapis.com/translate_a/single",
        "model": "gtx",
        "api_key": "",
        "user_agent": "",
    },
    ENGINE_BING: {
        "label": "Bing 网页翻译（免密钥，非官方接口）",
        "base_url": "https://www.bing.com/translator",
        "model": "bing",
        "api_key": "",
        "user_agent": "",
    },
}


@dataclass
class Settings:
    # ---- 采集 ----
    mic_device: int = -1                 # -1 = 系统默认输入
    mic_device_name: str = ""
    mic_hostapi: str = "MME"             # 驱动（MME / DirectSound / WASAPI / WDM-KS）
    # 默认 MME：兼容性最好（同一支麦克风在 WASAPI / WDM-KS 下有一半机器列不出来），
    # 延迟高一点，但语音翻译不是打音游，先保证「插上就能用」。
    mode: str = "mute"                   # mute = VRChat 静音联动；ptt = 按键开关；hold = 按住说话
    hotkey: str = "shift+alt+t"
    edit_hotkey: str = "shift+alt+y"      # 呼出首页气泡做手动修正
    quit_hotkey: str = "ctrl+alt+q"

    # ---- 朗读（TTS）----
    tts_enabled: bool = False
    tts_engine: str = "windows"          # 见 TTS_ENGINES；windows、local 之外都会把译文发出去
    tts_edge_voice: str = ""             # 空 = 按目标语言挑
    fish_api_key: str = ""
    tts_fish_ref: str = ""               # 声线 ID 或链接，空 = 默认声线
    tts_fish_favorites: list = field(default_factory=list)   # 见 fish_favorites
    tts_fish_model: str = "s2.1-pro-free"
    deepseek_tts_key: str = ""           # 空 = 用翻译那边填的（见 deepseek_key）
    tts_deepseek_voice: str = "stella"
    ali_tts_key: str = ""                # 空 = 用语音识别那边填的（见 ali_voice_account）
    ali_tts_region: str = "cn"           # cn 北京 | intl 新加坡
    tts_ali_model: str = "qwen-audio-3.1-tts-flash"
    tts_ali_voice: str = "longanhuan_v3.1"       # 见 tts_ali.VOICES
    tts_ja_voice: str = "mio"            # 本机小模型的声音，见 tts_local.VOICES
    tts_zh_voice: str = "suqing"
    tts_output: str = ""                 # 朗读送到哪个播放设备（WASAPI 名），空 = 找 VB-CABLE
    tts_passthrough: bool = True         # 把真麦克风一起送进去；用调音软件混音的人关掉
    mic_passthrough_always: bool = False  # 不开同声传译时也把麦克风送进虚拟声卡
    tts_monitor: bool = True             # 自己也听得到（走 playback_device）
    tts_to_others: bool = True           # 让对方听到朗读；关掉只在自己这边放
    tts_echo_suppress: bool = False      # 回声抑制：朗读时麦克风不直通（识别照常）
    tts_voice: str = ""                  # 系统语音 id，空 = 按目标语言挑
    tts_rate: float = 1.0
    tts_volume: float = 1.0
    tts_stop_hotkey: str = "shift+alt+x"  # 只在朗读开着时注册
    tts_toggle_hotkey: str = "shift+alt+v"  # 开 / 关同声传译
    type_hotkey: str = "shift+alt+c"      # 呼出悬浮输入条打字说话
    asr_idle_unload_min: int = 0          # 识别模型闲置这么多分钟就卸掉省内存；0 = 不卸
    phrases: list = field(default_factory=list)   # 常用语，见 phrases.py
    tts_proxy_enabled: bool = False      # 在线朗读走本机代理端口（端口同翻译）
    asr_proxy_enabled: bool = False      # 在线识别走本机代理端口（端口同翻译）
    tts_target_lang: str = ""            # 朗读用的语言，空 = 和气泡一样（target_lang）
    tts_learning_mode: bool = False      # 学习模式：我说的已经是朗读语言就不再朗读（跟读练口语）

    # ---- 识别 ----
    # 默认 vulkan = 本地 Qwen3-ASR：音频不出本机；实测 RTF 0.033（约 30 倍实时）对 cpu 的 0.248，
    # 但常驻约 805 MiB 显存，没有可用显卡会退回 cpu。
    # sensevoice = 换成 SenseVoice 模型，只用 CPU、不占显卡（不支持热词，只认中英日韩粤）。
    # edge = 微软在线识别（借 Edge 浏览器的接口）：不用下模型、不占本机，
    # 但音频发给微软，接口随时可能失效。
    # 老配置都存了自己的 asr_backend（落盘是完整字典），改这里的默认值不会动到老用户。
    # api / aliqwen / alifun = 自备密钥的云端识别（cloud_asr.py），声音发给所选的服务商。
    asr_backend: str = "vulkan"          # vulkan（默认）| cpu（不占显存）| sensevoice | ONLINE_ASR
    #: 云端识别 `api`：OpenAI 兼容的 audio/transcriptions，选的是哪家见 providers.SPEECH
    asr_api_provider: str = "siliconflow"
    asr_api_url: str = "https://api.siliconflow.cn/v1"
    asr_api_model: str = "FunAudioLLM/SenseVoiceSmall"
    asr_api_key: str = ""
    asr_api_profiles: str = ""
    #: 阿里云百炼：两种实时识别共用密钥和区域（密钥和区域是绑定的）
    ali_asr_key: str = ""
    ali_asr_region: str = "cn"           # cn 北京 | intl 新加坡
    ali_fun_model: str = "fun-asr-realtime"
    #: 本地识别用哪个模型：0.6b（默认）| 1.7b（更大，吃显存，不适合 CPU）|
    #: cohere-nano（更快，不支持热词，只认 14 种语言）
    asr_model: str = "0.6b"
    asr_backend_picked: bool = False     # 手动选过识别后端：测速只标推荐，不替他改
    asr_recommended: str = ""            # 测速结果 cpu | vulkan；"" 没测过，pending 没测完
    # 默认**不**在启动时加载：vulkan 后端一加载就常驻约 800 MiB 显存，
    # 开机顺手点开看一眼设置的人不该为此付掉显存（而且和游戏抢显卡）。
    # 第一次按热键时会自动加载，只是那一下要等 1~3 秒。
    auto_load_model: bool = False        # 启动就加载 ASR（不用等第一次按热键）
    live_caption: bool = True            # 边说边出字（滚动窗口重解码）
    caption_step_ms: int = 0             # 0 = 按后端自动（cpu 900 / vulkan 400）
    # 高级：字幕预览不按占用限频（回到每个间隔都整句重识别）。更跟手，但更吃显卡 / CPU；
    # 只影响预览，定稿那次本来就不限。
    caption_unthrottled: bool = False
    # SenseVoice 用几个 CPU 线程：默认 2（少抢游戏的 CPU），最多 4（更快、更占 CPU）
    sensevoice_threads: int = 2
    # 单句音频上限：滚动窗口一句话最长攒到这么多秒，超了强制定稿（切一刀）。
    # 调大 = 长句不再被从中间切断，但每轮重解码的音频变长（耗时随长度线性涨：
    # 5 s ≈ 0.25 s、10 s ≈ 0.5 s、20 s ≈ 1 s，按实测比值推算），字幕刷新变钝、
    # 句末也要多等这一次补解码。10 s 是"够说完一整句"和"别太钝"的折中。
    caption_window_s: float = 10.0
    # 字幕定稿阈值：滚动窗口连续静音达到这么久，就把当前窗口封成一句投给翻译。
    # 调小 = 出译文更快，但换气会被切断、残句变多；调大 = 更稳，句末延迟变长。
    caption_min_silence_ms: int = 500
    # 静音达标后再听语气判断说完了没有（见 turn_end；仅本机识别 + 实时字幕）
    caption_turn_end: bool = True
    caption_turn_wait_s: float = 1.5     # 判为没说完时，最多等到静音这么久
    # 空段丢弃（**不是**静音自动收尾）：录音开着却一直没人说话时，把那段静音从
    # 缓冲里删掉 —— 录音继续、热键状态不变、不投递、也不跑 ASR。热键是「按一下
    # 开始、再按一下结束」，忘了按第二下时不会攒出一段垃圾音频。
    # 0 = 关掉。
    ptt_silence_trim_s: float = 5.0
    # 「有人在说话」的判定阈值（16 kHz float32 的 RMS）：正常说话 0.01~0.05，
    # 安静房间底噪通常 < 0.003。太小会把底噪当说话（永远不裁），
    # 太大则一直裁（说话开头被切）。
    ptt_speech_rms: float = 0.008
    # 麦克风音量阈值（类似 VRChat）：低于阈值的声音当静音，不送识别。外放时挡掉喇叭声。
    # -100 dB（条的最左端）= 不过滤；可调范围 -100 ~ 0 dB，所以没有单独的开关
    mic_gate_db: int = -99
    # chatbox 的「正在输入」指示：ASR 一出字就点亮，不等翻译。
    typing_indicator: bool = True
    max_speech_s: float = 12.0           # 单段硬上限
    # 热词表：只作用于**识别**阶段，不改变翻译层怎么译。
    # 开关关掉等于整张表不生效，不用清空内容。
    hotword_enabled: bool = False
    hotwords: str = ""                   # 一行一个，也认逗号/顿号/分号

    # 自己定的规则（见 rules.py），只管麦克风这一路
    rules_enabled: bool = True
    rules: list = field(default_factory=list)

    # ---- 气泡看板（见 board.py）：聊天框空着时常驻显示的自定义内容 ----
    board_enabled: bool = False
    boards: list = field(default_factory=list)
    board_current: str = ""
    board_keep: bool = False              # 说话、打字时看板也留着，译文排在它下面
    board_resume_s: float = 15.0          # 说话翻译结束后多久换回看板
    board_refresh_s: float = 3.0          # 内容在变（时间、进度条）时最快多久换一次
    board_keepalive_s: float = 5.0        # 内容没变也重发的间隔，不然气泡会自己消失
    board_player: str = "music"           # 歌名从哪读：music 只认音乐软件 | any 什么都认
    # 把这些软件（程序名，如 cloudmusic.exe）的声音复制一份送进 VB-CABLE，见 app_relay.py
    relay_apps: list = field(default_factory=list)
    relay_gain: float = 100.0             # 送进去的音量（百分数）
    relay_output: str = ""                # 送到哪个播放设备（WASAPI 名），空 = 找 VB-CABLE
    plugins_view: str = "rows"            # 插件页：rows 横条 / cards 网格
    nav_shut: str = "all"                 # 左侧栏折起的分组（序号逗号分隔）；all = 全收

    # ---- 场景（见 scenes.py）：存下来的几套设置，和现在用着哪一套 ----
    scenes: list = field(default_factory=list)
    scene_current: str = ""
    scene_hotkey: str = "shift+alt+s"     # 切到下一个场景，只在存了场景时注册

    # ---- 翻译 ----
    engine: str = ENGINE_INDEX
    #: 默认引擎连续失败时，临时改用免密钥备用引擎（mt_fallback.py）
    mt_fallback_enabled: bool = True
    translate_context: bool = False      # 翻译时把同一声道刚说过的几句一起给大模型（mt_context.py）
    base_url: str = ENGINE_PRESETS[ENGINE_INDEX]["base_url"]
    model: str = ENGINE_PRESETS[ENGINE_INDEX]["model"]
    api_key: str = ENGINE_PRESETS[ENGINE_INDEX]["api_key"]
    user_agent: str = ENGINE_PRESETS[ENGINE_INDEX]["user_agent"]
    source_lang: str = "zh"
    target_lang: str = "ja"
    follow_lang: bool = False            # 气泡语言跟着对方换：听扬声器通道里对方说什么语言
    #: 气泡双语：同一句再翻一种语言，排在第一种下面（首页开关）
    second_lang_enabled: bool = False
    second_target_lang: str = "en"
    # 自定义语言：一行一个 `code=名称`（例如 `yue=粤语`）。内置表里没有的语言
    # 从这里加，识别/翻译/界面三处一起生效，不用改代码也不用等新版本。
    custom_langs: str = ""
    # 译文输出风格（见 styles.py）；只有大模型端点生效，见 active_style
    output_style: str = NO_STYLE
    custom_styles: str = ""              # 自定义风格：一行一个 `名称=一句话说明`
    custom_style_tones: str = ""         # 自定义风格的朗读语气（Fish）：一行一个 `名称=生气,叹气`
    timeout_s: float = 12.0
    # DeepL / Google 的密钥分开存：切引擎时上面那个 api_key 会被预设覆盖，这两个不动
    deepl_api_key: str = ""
    google_api_key: str = ""
    microsoft_api_key: str = ""
    microsoft_region: str = ""           # Azure 资源所在区域；全局资源留空
    # OpenAI 兼容接口选的是哪家（providers.CHAT）；各家填过的地址、模型、密钥存成一段 JSON
    openai_provider: str = "custom"
    openai_profiles: str = ""
    # 翻译请求走本机代理（Clash 之类的 HTTP 端口）。默认关：没开代理软件的人
    # 打开它等于所有翻译都连不上。本机与局域网端点永远直连。
    translate_proxy_enabled: bool = False
    translate_proxy_port: int = 7897
    # 译文缓存：OCR 与扬声器通道会反复看到同一句（菜单、"确定"、加载提示），
    # 命中就把 300~400 毫秒压到微秒级。只在进程内有效，退出即清。
    cache_enabled: bool = True
    cache_size: int = 512
    concurrency: int = 2                 # 翻译并发 worker 数
    batch_sentences: int = 2             # 一条 chatbox 里最多几句
    merge_below_chars: int = 70          # 上一条短于这个字数就接着往上长
    min_interval_s: float = 1.5          # chatbox 单条最短停留（长句往 page_hold_s 靠）
    partial_translate: bool = False       # 边说边翻：半句先翻出来，说完用整句覆盖
    live_chatbox: bool = True             # 实时上屏：没说完的话先刷进 VRChat 气泡，说完用整句覆盖
    live_chatbox_gap_s: float = 1.0       # 实时上屏最短间隔（越小越跟手，太小 VRChat 会吞包）

    # ---- 第二路：扬声器通道（扬声器回环）----
    # 采集默认播放设备的输出。只做"整段识别"，不做边说边改的滚动字幕。
    speaker_enabled: bool = False
    speaker_resume: bool = False        # 上次是开着的：启动后自动接上
    # 设备用**名字**记：WASAPI 回环的设备索引在拔插耳机、切默认设备后会变，
    # 名字相对稳定；重连时先按名字找，找不到再退回默认输出的回环。
    speaker_device_name: str = ""
    speaker_device_index: int = -1
    # 非空 = 只听这个程序（可执行文件名，如 VRChat.exe），不采整个系统；见 audio_process.py
    # 听几个程序时用 | 隔开（VRChat.exe|Discord.exe）
    speaker_process: str = ""
    # 源语言 auto = 由识别模型自己判断（对方说日语、英语都可能）。
    speaker_source_lang: str = "auto"
    speaker_target_lang: str = "zh"
    speaker_partial_translate: bool = True    # 边听边翻：和麦克风的「边说边翻」各管各的
    #: 对方说的（或屏幕上的字）本来就是目标语言：不送去翻译，原话直接当译文显示。
    #: 目标语言就是「扬声器通道」页「源语言 → 目标语言」右边那个；屏幕翻译用它自己的
    skip_same_lang: bool = False
    speaker_hotkey: str = "shift+alt+r"
    recall_hotkey: str = "shift+alt+b"    # 把刚才的字幕叫回来再看一眼，只在屏幕字幕样式时注册
    # 游戏语音比人说话更碎（一句对白后面常跟着音效），句界比麦克风短一点。
    # 实时字幕开着时（默认）这个值就是定稿静音；以前误用了麦克风那份 500 ms，
    # 嘈杂环境里话说到一半停顿就被切开。
    speaker_vad_silence_ms: int = 200
    # 扬声器通道的音量阈值：低于它的声音当静音（挡背景音乐、底噪）。-100 = 不过滤，同麦克风。
    speaker_gate_db: int = -100
    # 空间音频：VRChat 的混音带左右声像和距离衰减。桌面字幕可以摆到说话的人那边，VR 字幕可以画箭头，
    # 远处的声音可以直接不识别；读名字是对着画面认说话人的名牌（见 vision_name.py）。各开各的
    spatial_mark: bool = False             # 桌面字幕出现在声音那一边（出现后不再挪）
    spatial_arrow: bool = False            # VR 字幕前面画 ◀ ▶
    spatial_far_skip: bool = False         # 声音太远（电平低于「远」线）就不识别
    spatial_far_db: int = -46              # 「远」线（dBFS）：低于它算远
    spatial_near_db: int = -32             # 「近」线：高于它算近
    spatial_read_name: bool = False        # 试验：说话时看 VRChat 画面里的名牌，标出是谁
    spatial_name_every_s: float = 0.4      # 对方说话时隔多久看一次名牌
    # 名牌至少占画面高度的百分之几才看（0 = 都看）。拿录像量过：不到 5.5% 的 76 块亮着的
    # 牌子，59 块读不出字，15 块是别人，只有 2 块真是说话的人
    spatial_name_min_pct: float = 5.5
    # 句界用 Silero VAD 的人声概率判定（回环里有背景音乐 / 多人抢话时，能量阈值永远等不到静音）
    speaker_use_vad: bool = True
    # 静音达标后再听语气判断说完了没有（见 turn_end；仅本机识别 + 实时字幕）
    speaker_turn_end: bool = True
    speaker_turn_wait_s: float = 1.5      # 判为没说完时，最多等到静音这么久
    # 一句里混了几个人的声音（插话、抢话）就标「多人」，见 overlap
    speaker_overlap_mark: bool = True
    # 试验：几个人叠着说时按声音方向分开、各识别成一句，见 voice_split
    speaker_split_voices: bool = True
    # 左上角固定窗口：显示扬声器通道的定稿文本。
    speaker_pin: bool = True
    speaker_pin_x: int = 16
    speaker_pin_y: int = 16
    # 窗口的显示配置（齿轮菜单与设置页共用同一份）。
    # 尺寸存像素而不是「几行」：用户拖过之后，字体变大也不该把窗口弹回默认。
    speaker_pin_width: int = 520
    speaker_pin_height: int = 0            # 0 = 按十行字算
    speaker_pin_font_size: int = 13
    speaker_pin_line_height: int = 26
    speaker_pin_opacity: float = 0.92
    speaker_pin_show_time: bool = True
    speaker_pin_show_scrollbar: bool = True
    speaker_pin_history_limit: int = 0     # 0 = 无限历史
    speaker_pin_theme: str = "auto"        # auto（跟随主界面）| dark | light
    # 扬声器通道的另一种样式：屏幕字幕（ui/subtitle.py），桌面和 VR 共用
    speaker_view: str = "subtitle"         # subtitle 屏幕字幕 | window 聊天窗口
    subtitle_background: str = "box"       # box 纯色底 | clear 不要底 | image 图片底
    subtitle_bg_color: str = "#000000"
    subtitle_bg_opacity: float = 0.67      # 只管底色 / 底图，字不跟着变淡
    subtitle_radius: int = 10
    subtitle_image: str = ""               # 图片底用的那张图
    subtitle_text_color: str = "#ffffff"
    subtitle_source_color: str = "#d0d0d0"  # 原文和时间
    subtitle_font_family: str = ""         # 空 = 跟界面一样
    subtitle_outline_color: str = "#000000"
    subtitle_outline: int = 5              # 描边像素，0 = 不描
    subtitle_align: str = "center"         # center | left
    subtitle_width: int = 55               # 最宽占屏幕的百分之几
    subtitle_show_time: bool = False
    speaker_show_name: bool = True         # 字幕 / 聊天窗口里标不标说话人
    speaker_show_mic: bool = False         # 麦克风识别出的话也显示进字幕 / 聊天窗口
    speaker_pin_color_text: bool = True    # 扬声器窗口里文字用说话人的颜色
    speaker_show_lang: bool = True         # 说话人前面标这句是什么语言（EN / CN / JP …）
    speaker_embed: str = "zhen"           # 声纹模型：zh 中文 | zhen 中英通用 | en 英文专用
    speaker_embed_prompt: bool = False    # 老用户升级后提示一次「换成中英通用」
    speaker_caution: str = "safe"        # safe = 宁可漏标 | more = 多标一点
    speaker_named_only: bool = False      # 看到名牌、有名字的才建新声纹；没名字的声音也不拿来比
    speaker_new_after: int = 3            # 新声音至少攒够几句清楚的话才编号
    speaker_live_id: bool = True           # 句子没说完就先猜是谁（暂定标签）；要先开说话人识别
    speaker_live_split: bool = False       # 说着说着换了人，就在换人处把字幕切成两句
    subtitle_color_by_speaker: bool = True  # 字幕文字用说话人的颜色（声音3绿，它说的话也绿）
    subtitle_show_source: bool = True      # 原文 + 译文
    subtitle_show_translation: bool = True  # 关掉就只显示原文（照样翻译，历史里有）
    subtitle_lines: int = 3                # 同时显示几句
    subtitle_hold_s: float = 6.0           # 译文出来后停几秒（长句自动加长）
    subtitle_font_size: int = 18
    subtitle_locked: bool = True           # 锁定后鼠标点不到
    subtitle_dodge: bool = True            # 锁定时鼠标指到字幕上就变淡，露出后面的东西
    subtitle_placed: bool = False          # 拖过位置；没拖过在屏幕中间偏下
    subtitle_x: int = 0                    # 底边中点
    subtitle_y: int = 0
    # 扬声器通道**不加**音量门限：它的信号本来就有内容，多一道阈值只会漏句。

    # ---- 会话历史与说话人识别 ----
    # 每次启动一个会话：文字默认记；每句的录音与认人默认关。
    history_enabled: bool = True
    history_audio: bool = False
    history_audio_self: bool = True      # 保存录音时，也存我自己（麦克风）的声音
    record_consent: bool = False           # 点过「我已了解」才真的录，见 ui/consent.py
    voiceprint_consent: bool = False       # 认人同理：它会存别人的声音样本
    history_keep_days: int = 30            # 录音保留天数，0 = 永久
    history_max_gb: float = 2.0            # 录音总量上限
    history_audio_format: str = "opus-24"  # 新录音存成什么格式，见 recordings.FORMATS
    unnamed_voices_keep_days: int = 0      # 没起名的声音（声纹）保留天数，0 = 不自动清
    playback_device: str = ""              # 回放录音用的播放设备名，空 = 跟随系统默认
    history_photos_steam: bool = False   # 也放进按 F12 用 Steam 截的 VRChat 图
    history_photos: bool = False         # 聊天记录里插入那时候拍的 VRChat 照片（只读本机文件）
    history_view: str = "cards"          # 会话历史：cards 卡片 / rows 列表
    history_group_rooms: bool = False    # 卡片视图按房间（世界）归类，而不是按日期
    history_col_widths: list = field(default_factory=list)   # 列表视图各列宽；0 / 缺 = 默认
    playback_volume: float = 1.0
    speaker_id_enabled: bool = False       # 只认扬声器通道，麦克风从不提声纹
    speaker_id_all: bool = True            # 太短的、多人混在一起的句子也切开、也标
    vrchat_roster_enabled: bool = True     # 只读本机 VRChat 日志拿房间名单和世界名（默认开）
    vrchat_events_enabled: bool = True     # 开着房间名单就一并把别人进出记进会话历史（导出时不带）

    # ---- 桌宠 ----
    pet_enabled: bool = False
    plugins_enabled: str = ""            # 启用的插件 id，逗号分隔（插件放在 数据目录/plugins/）
    pet_size: str = "medium"              # small / medium / large
    pet_walk: bool = True                 # 闲着时走两步
    pet_gravity: bool = True              # 松手掉到任务栏上；关掉停在原地
    pet_bubble: bool = True               # 头顶气泡显示译文
    pet_bubble_speaker: bool = False      # 话泡里也显示扬声器通道（别人说的话）的译文
    pet_bubble_errors: bool = False       # 话泡里也显示报错和警告
    pet_hide_fullscreen: bool = True      # 有程序全屏时躲起来
    pet_bounce: float = 0.55              # 撞完还剩几成速度（0 不弹）
    pet_inertia: float = 0.6              # 甩出去滑多久：0 很快停，1 很久
    pet_weight: float = 1.0               # 重力倍数
    pet_hit_windows: bool = False         # 别的窗口当实体：能站、能撞
    pet_wraps: int = 0                    # 掉出屏幕底、从顶上出来几次才落地
    pet_x: int = -1                       # 上次站的位置，-1 = 主屏右下角
    pet_y: int = -1

    # ---- 本机实时接口（local_api.py）----
    api_enabled: bool = False
    api_port: int = 38420
    api_token: str = ""                   # 第一次打开时生成
    api_history: bool = False             # 另外允许经接口读会话历史
    api_control: bool = False             # 另外允许经接口发话、开关通道

    # 切到本地翻译前的云端端点：存盘，重启后切回来还是原来那套
    remote_engine: str = ""
    remote_base_url: str = ""
    remote_model: str = ""
    remote_api_key: str = ""

    # ---- 本地翻译模型（Index-Translate-2B）----
    # 默认不加载、不下载：用户点了按钮才占显存。
    mt_local_enabled: bool = False
    mt_local_quant: str = "standard"
    mt_local_port: int = 8123
    mt_local_ctx: int = 2048
    mt_local_ngl: int = 99
    # 推理运行时的版本号（下载后写进来；为空表示还没装）。
    mt_local_runtime: str = ""

    # ---- 图像文字识别（PP-OCRv6 small）----
    ocr_enabled: bool = False
    # "l,t,r,b"；按你的要求不记忆，程序退出与启动都清空，每次重新框。
    ocr_region: str = ""
    ocr_interval_ms: int = 250
    ocr_change_ratio: float = 0.012
    ocr_stable_frames: int = 2
    ocr_translate: bool = True
    ocr_source_lang: str = "auto"
    ocr_target_lang: str = "zh"
    ocr_route: str = "overlay"
    ocr_hotkey: str = "shift+alt+g"
    # 识别结果小窗固定在同一个位置（默认关：跟着每次框选的位置走）。-1 = 还没记录过
    ocr_pin_fixed: bool = False
    ocr_pin_x: int = -1
    ocr_pin_y: int = -1
    # 识别完要不要顺手写剪贴板；写原文还是写译文
    ocr_clipboard: bool = False
    ocr_clipboard_mode: str = "source"      # source（识别原文）| translation（译文）
    #: 结果窗口看完自己关：译文出齐后过这么多秒；VR 里走开了也关
    ocr_auto_close: bool = True
    ocr_auto_close_s: int = 15

    # ---- 首次运行标记 ----
    # 语言对只在第一次进向导时跟随界面语言一次，之后永远不再自动改。
    langs_init: bool = False

    # ---- 输出 ----
    osc_enabled: bool = True
    osc_translation: bool = True         # 我说的话（原文 / 译文）进气泡
    osc_board: bool = True               # 气泡看板的内容进气泡
    osc_host: str = "127.0.0.1"
    osc_port: int = 9000
    # 静音联动（mode = mute）时在这个端口听 VRChat 发出的 MuteSelf
    osc_listen_port: int = 9001
    # 开着：端口自动挑，用 OSCQuery 告诉 VRChat（和面捕等程序共存）；关掉才用上面的固定端口
    osc_query: bool = True
    # 把「在听 / 翻译中 / 发出去了」这些状态发给模型（参数 LCSAY_State），默认关
    osc_avatar_state: bool = False
    play_sound: bool = False             # 旧版开关，只留给迁移用（VRChat 没有气泡提示音）
    send_sound: bool = False             # 气泡发出去时本机放一声提示音
    send_sound_file: str = ""            # 导入的提示音文件，空 = 内置的小「啵」
    send_sound_volume: float = 0.5
    send_sound_cable: bool = False       # 同时送进 VB-CABLE，让别人在 VRChat 里也听得到
    clipboard_enabled: bool = False
    clipboard_mode: str = "translation"      # translation | source | both
    clipboard_auto_paste: bool = False        # 写完后自动 Ctrl+V 到前台窗口
    clipboard_paste_delay_ms: int = 250
    clipboard_paste_when: str = "session"     # session（整段一次）| each（每发一条）
    #: 边说边把原文粘到前台窗口（当语音输入法用）；开着时上面的自动粘贴停用
    dictation_paste: bool = False
    #: 说到一半切了窗口：剩下的字等切回来再贴；关着就贴进当时正在用的窗口
    dictation_same_window: bool = False
    dictation_hotkey: str = "shift+alt+n"  # 开 / 关边说边粘贴
    dictation_autostop: bool = False    # 语音输入：按一下开始的录音，这么久没出新字就自动停
    dictation_autostop_s: int = 30
    #: 边说边粘贴时悬浮条能拖：上次的位置，-1 = 和平时一样在主屏底部中间
    dictation_x: int = -1
    dictation_y: int = -1
    overlay_enabled: bool = True
    overlay_size: str = "medium"        # small | medium | large
    overlay_theme: str = "auto"         # auto（跟随主界面）| dark | light
    overlay_opacity: float = 0.92
    overlay_gap: int = 64               # 距屏幕底部的像素
    overlay_autohide: bool = False      # 这么久没出新字就收起悬浮条（录音中也收）
    overlay_autohide_s: int = 60
    # ---- 音效包（用户自己导入的音频；不带任何内置）----
    soundpad_items: list = field(default_factory=list)     # 见 soundpad.clean
    soundpad_output: str = ""            # 播放到哪个设备，空 = 优先 VB-CABLE，没有则系统默认
    soundpad_monitor: bool = True        # 同时放给自己听，设备用「发送与悬浮条」页的播放设备
    soundpad_volume: float = 1.0
    soundpad_normalize: bool = False  # 响度对齐：播放时按各条的响度自动补偿，不改文件
    sound_stop_hotkey: str = "shift+alt+z"   # 停掉所有正在放的音效（在「通用与关于」页设）
    overlay_history: bool = False       # 胶囊上方浮出我最近说的几句（原文 + 译文）
    overlay_history_count: int = 2      # 最多几句
    overlay_history_s: float = 4.0      # 每句停留多少秒
    # ---- SteamVR（默认关；尺寸 / 主题 / 透明度跟随上面的悬浮条）----
    vr_enabled: bool = False
    vr_bar_enabled: bool = True
    vr_bar_width: float = 0.5           # 米
    vr_bar_distance: float = 1.2        # 米，头显前方
    vr_bar_drop: float = 0.35           # 米，低于视线中心
    vr_gesture_enabled: bool = True     # 手柄抬到耳边 + 扳机 = 主热键
    vr_ear_radius: float = 0.22         # 米
    vr_ocr_enabled: bool = False        # 手柄举到额头前扣住扳机 = VR 里框选翻译（默认关）
    vr_ocr_radius: float = 0.15         # 米
    #: 框选翻译的译文怎么显示："overlay" 贴在原文上；"panel" 另开浮窗列出来，不挡原文
    vr_ocr_view: str = "overlay"
    vr_ocr_panel_follow: bool = False  # 浮窗跟着头走（否则停在空间里）
    #: 手柄射线微调（度）：和游戏里的激光对不齐时用。往外 = 右手偏右、左手偏左
    vr_aim_up: float = 0.0
    vr_aim_out: float = 0.0
    # 扬声器窗口：off | wrist（左手腕）| head（跟头）| world（固定在空间）
    vr_speaker_mode: str = "head"       # 默认开：视野右下，跟着头
    vr_speaker_spot: str = "br"         # 跟着头时摆在视野的哪个角：tl t tr l r bl b br
    vr_speaker_width: float = 0.35      # 米
    vr_speaker_pose: dict = field(default_factory=dict)  # 拖过的位置：{显示位置: 12 个数}
    vr_window_pull: bool = True         # 双手扣扳机拉开 = 游戏里叫出软件窗口（合拢收起）
    vr_window_overhead: bool = False    # 另一种叫法：手举过头顶 + 扳机
    vr_window_width: float = 1.2        # 米，游戏里那块窗口上次拉到多宽
    #: VR 快捷键（`vr.shortcuts`）；None = 没在卡片里动过，按上面几个旧开关算
    vr_shortcuts: list | None = None
    vr_pet_enabled: bool = False        # VR 视野里常驻吉祥物译译
    vr_pet_size: float = 0.25           # 米（它本身的宽度，气泡不算）
    vr_pet_x: float = 0.45              # 米，往右为正
    vr_pet_drop: float = 0.2            # 米，低于视线中心
    chunk_limit: int = 144               # chatbox 单条字符上限（VRChat 硬限 144）
    osc_prefix: str = ""                 # 旧版的前缀：迁移时并进 bubble_template 后清空
    osc_suffix: str = ""                 # 旧版的后缀：同上
    bubble_template: str = ""            # 自定义气泡模板（{translation} 等）；空 = 按上面的按钮
    bubble_custom: str = ""              # 上次手写的模板，点「自定义」时拿回来
    bubble_separator: str = ""           # 译文和原文中间隔什么（换行写 \\n）
    bubble_two_separator: str = "\\n"    # 两种译文时的同一项，单独记
    bubble_custom_sep: str = " | "       # 分隔选「自定义」时用的符号
    bubble_reading_separator: str = "\\n"  # 读音和前面的内容、读音之间隔什么
    bubble_custom_reading_sep: str = " | "
    page_max: int = 10                   # 一句最多翻几页（超出并进最后一页截断）
    page_hold_s: float = 3.5             # 长条气泡停几秒；短的按长度缩到最短停留（默认 1.5 秒）
    #: 关掉 = 我说的话不翻译，识别到什么发什么（扬声器通道、屏幕翻译不受影响）
    translate_enabled: bool = True
    show_source: bool = True             # 显示「译文 (原文)」
    source_first: bool = False           # 反过来：原文在前，「原文 (译文)」
    # 注音开关沿用拼音时代的字段名，老配置不用迁移
    pinyin_enabled: bool = False         # 气泡里的中文译文带拼音
    speaker_pinyin_enabled: bool = False  # 扬声器窗口里的中文译文带拼音
    ja_bubble_enabled: bool = False      # 气泡里的日语译文带读音
    ja_speaker_enabled: bool = False     # 扬声器窗口里的日语译文带读音
    ja_source_enabled: bool = False      # 扬声器窗口里对方说的日语原文带读音
    ja_bubble_source_enabled: bool = False   # 气泡里自己说的日语原话带读音
    pinyin_source_enabled: bool = False      # 气泡里自己说的中文原话带拼音
    speaker_pinyin_source_enabled: bool = False  # 扬声器窗口里对方的中文原话带拼音
    annotate_inline: bool = False        # 注音和正文排同一行；默认另起一行
    pinyin_overrides: str = ""           # 用户词典，一行一个「词=pīn yīn」
    ja_reading: str = "romaji"           # 日语注法：romaji 罗马字 / kana 平假名
    ja_overrides: str = ""               # 日语读音纠正，一行一个「词=かな」
    separator: str = "nl"                # nl = 一句一行；space = 空格隔开；none = 直接接在后面

    # ---- 更新 ----
    check_updates: bool = True
    auto_update: bool = True            # 查到新版就后台下载验签，关软件时装
    usage_stats: bool = True            # 匿名使用统计（字段见 docs/TELEMETRY.md）
    update_repo: str = "lco117/LCSAY"   # GitHub owner/repo
    # 私有仓库必须给只读 token（fine-grained PAT，权限只要 Contents: read）；
    # 也可以放在环境变量 LCSAY_GITHUB_TOKEN 里，优先环境变量。
    update_token: str = ""
    # 测试通道：关于页的版本号连点 7 次解锁；开着时检查更新会把草稿版本也算进去
    # （草稿只有仓库有写权限的账号 + token 才看得到，别人的软件连不上；
    #   所以这里的 token 要 Contents: read and write，只读的列不出草稿）
    dev_unlocked: bool = False
    update_drafts: bool = False
    # 前缀式更新镜像，代理优先：默认 "" 用内置表（v4.gh-proxy.org → gh-proxy.com → 直连）；
    # "none"/"direct" 只用直连；也可以填自己的代理，如 "https://v4.gh-proxy.org/"。
    update_mirror: str = ""
    # 自家入口（Cloudflare Worker）：查版本与取校验文件先问它。"" = 内置
    # https://lcsay.lamacoco.live；"none"/"off" 关掉，回到只走镜像与直连。
    update_home: str = ""
    # 代理返回的 release JSON 默认只算「发现新版本」，不能当校验锚（包和期望哈希
    # 都出自同一台代理 = 自证）。明确信任代理才打开这个开关。
    update_trust_proxy: bool = False
    # 允许自动安装**没有签名**的发布（只为 1.1.0 及更早的老包）。默认关：没有签名就只打开
    # 下载页。环境变量 LCSAY_UPDATE_ALLOW_UNSIGNED=1 优先。打开后仍要求 JSON 来自官方直连
    # 或同时打开 update_trust_proxy。
    update_allow_unsigned: bool = False
    skipped_version: str = ""             # 用户点过「跳过此版本」的版本号

    # ---- 外观 ----
    theme: str = "dark"              # dark | light（跟随系统时存的是当前解析出的那个）
    bg_image: str = ""                # 主窗口背景图片路径，空 = 纯色
    bg_side_opacity: int = 60          # 铺满窗口时，侧边栏 / 标题栏 / 状态条底色的不透明度（%）
    bg_card_opacity: int = 100         # 有背景图时，卡片底色的不透明度（%），100 = 不透出图
    bg_cover_all: bool = True          # 背景图也铺到侧边栏、标题栏和状态条；关了只铺内容区
    bg_dim: int = 85                   # 背景图上盖的主题底色浓度（%），越大越看不清图
    theme_follow_system: bool = False   # 外观主题跟随 Windows 的深色/浅色
    accent: str = ""                 # 强调色 #rrggbb（palette.ACCENTS 里的）；"" = 默认蓝
    ui_scale: float = 1.0            # 整个界面缩放，重启生效
    # 界面语言默认英文：第一次打开的人多半还没选语言，英文是通用兜底；
    # 向导第一步就是选语言，选完立刻切过去。
    ui_lang: str = "en"

    # ---- 杂项 ----
    log_level: str = "INFO"
    # 首次运行向导走过的标记：走过就不再自动弹（「通用与关于」页可以重看）。
    wizard_done: bool = False
    highlights_seen: str = ""            # 看过哪一批「这次更新多了什么」（highlights.EDITION）
    # 配置文件格式版本。
    #   1 = 1.1.0 起：auto_load_model 默认改成 False（老配置存着 True，跟一次新默认）。
    #   2 = 扬声器窗口的行高改按实测字体走：旧的 speaker_pin_height 是按 22 px/行算的，
    #       升级时清成 0，让窗口按当前字体重新量十行。
    #   3 = 字幕窗默认字号 11 → 13、行高 22 → 26：没改过的跟一次新默认。
    #   4 = 热词表默认关闭：旧默认是开，表里没写过词的跟一次新默认。
    #   7 = 扬声器通道默认改成屏幕字幕（所有人切一次）、默认三句；边听边翻有了自己的开关。
    #   8 = 字幕默认样式换成小字号、带原文、不标说话人、锁定：这几项一个都没动过的跟一次。
    #   10 = 默认值换新：扬声器句界静音 700→200 ms、气泡停留 3.5~8→3~5 秒、短句并条 50→70 字、
    #        单条上限 140→144 字。还停在旧默认的跟一次，自己改过的不动。
    #   16 = 气泡停留 3~5→1.5~3.5 秒、一条最多 3→2 句，同样只跟还停在旧默认的。
    config_version: int = 16

    # ---------- 序列化 ----------
    def to_dict(self) -> dict:
        """运行期用的明文视图（给翻译器、更新器读）。"""
        return asdict(self)

    def to_storage_dict(self) -> dict:
        """落盘用的视图：敏感字段走 DPAPI 加密。"""
        data = asdict(self)
        for key in SECRET_FIELDS:
            data[key] = protect(data.get(key) or "")
        return data

    @classmethod
    def from_dict(cls, data: dict | None) -> Settings:
        obj = cls()
        if not isinstance(data, dict):
            return obj
        try:
            version = int(data.get("config_version") or 0)
        except (TypeError, ValueError, OverflowError):
            version = cls.config_version       # 写坏了就当是当前版本，别拿旧版迁移去改它
        legacy = version < 1
        if version < 8:
            obj.subtitle_font_size, obj.subtitle_show_source = 28, False
            obj.speaker_show_name, obj.subtitle_locked = True, False
        kinds = {f.name: f.type for f in fields(cls)}
        for key, value in data.items():
            if key not in kinds:
                continue
            if key in SECRET_FIELDS and isinstance(value, str):
                value = unprotect(value)
            try:
                setattr(obj, key, _coerce(obj, key, value))
            except (TypeError, ValueError, OverflowError):   # 1e999 之类读进来是 inf
                # 密钥字段一律打码：SECRET_FIELDS 现在都是 str，走不到这条分支，
                # 但只要有人手工把 config.json 改坏、或者以后把某个密钥字段换成
                # 非 str 类型，明文就会顺着这行进滚动日志（而滚动日志是要给用户
                # 发过来的）。所以这里按字段名判定，不按「值看起来像不像密钥」。
                log.info("配置项 %s=%r 无法解析，保留默认值", key,
                         "***" if key in SECRET_FIELDS else value)
        if legacy:
            # 1.1.0 之前没有 config_version：那时候 auto_load_model 的默认值是 True，
            # 所以老配置里几乎都是 True。这里跟一次新默认。
            obj.auto_load_model = False
        if version < 2:
            # 版本 1 时窗口高度是按「一行 22 px」写死算出来的（十行 = 260 px）。
            # 现在行高按实测字体算，那个数字在高 DPI 或改过字号的机器上会偏小/偏大，
            # 所以清成 0（= 按当前字体重新算十行），让窗口自己量一次。
            obj.speaker_pin_height = 0
            obj.config_version = 2
        if version < 3:
            # 版本 3 起字幕窗默认字号 11 → 13、行高 22 → 26：还停在旧默认值的
            # （= 用户没动过）跟一次新默认，改过的保持原样。高度清零按新字号重算十行。
            if obj.speaker_pin_font_size == 11 and obj.speaker_pin_line_height == 22:
                obj.speaker_pin_font_size = 13
                obj.speaker_pin_line_height = 26
                obj.speaker_pin_height = 0
            obj.config_version = 3
        if version < 4:
            # 版本 4 起热词表默认关闭。写过词的人是在用它，保持原样；
            # 空表开着本来就不起作用，跟一次新默认。
            if not parse_hotwords(str(obj.hotwords or "")):
                obj.hotword_enabled = False
            obj.config_version = 4
        if version < 5:
            # 版本 5 起静音联动是一种触发方式，常开监听去掉了；气泡热键换成 F
            if data.get("mode") == "vad" or data.get("mute_sync_enabled") is True:
                obj.mode = "mute"
            if obj.edit_hotkey == "shift+alt+e":
                obj.edit_hotkey = "shift+alt+f"
            obj.config_version = 5
        if version < 6:
            # F 在不少机器上被别的程序占着：还停在旧默认值的换成 Y
            if obj.edit_hotkey == "shift+alt+f":
                obj.edit_hotkey = "shift+alt+y"
            obj.config_version = 6
        if version < 7:
            obj.speaker_view = "subtitle"
            if obj.subtitle_lines == 2:          # 还是旧默认
                obj.subtitle_lines = 3
            obj.subtitle_locked = False          # 现在靠悬浮工具条操作
            obj.config_version = 7
        if version < 8:
            # 改过其中任何一项，就说明在按自己的习惯用，整组不动
            old = (28, False, True, False)
            if (obj.subtitle_font_size, obj.subtitle_show_source,
                    obj.speaker_show_name, obj.subtitle_locked) == old:
                obj.subtitle_font_size, obj.subtitle_show_source = 18, True
                obj.subtitle_locked = True
            obj.config_version = 8
        if version < 9:
            # 句界静音以前在实时字幕模式下不生效；还停在旧默认 450 的跟一次新默认
            if obj.speaker_vad_silence_ms == 450:
                obj.speaker_vad_silence_ms = 700
            obj.config_version = 9
        if version < 10:
            for name, was, now in (
                    ("speaker_vad_silence_ms", 700, 200), ("merge_below_chars", 50, 70),
                    ("chunk_limit", 140, 144), ("min_interval_s", 3.5, 3.0),
                    ("page_hold_s", 8.0, 5.0)):
                if getattr(obj, name) == was:
                    setattr(obj, name, now)
            obj.config_version = 10
        if version < 11:
            # 前缀 / 后缀并进模板；VRChat 自带提示音其实不存在，改成本机放的
            if obj.osc_prefix or obj.osc_suffix:
                preset = bubble_layout.preset(obj)
                obj.bubble_template = chunking.clean_template(
                    f"{obj.osc_prefix}{preset}{obj.osc_suffix}")
                obj.osc_prefix = obj.osc_suffix = ""
            if obj.play_sound:
                obj.send_sound = True
            if obj.vrchat_roster_enabled:         # 开着房间名单的人，进出记录默认也记
                obj.vrchat_events_enabled = True
            obj.config_version = 11
        if version < 12:
            # 声纹模型可选：开着识别的老用户保持原来的中文版，另外提示一次可以换
            if obj.speaker_id_enabled:
                obj.speaker_embed = "zh"
                obj.speaker_embed_prompt = True
            obj.config_version = 12
        if version < 13:
            # 房间名单与进出记录改成默认开，以前没打开的人也一起打开
            obj.vrchat_roster_enabled = obj.vrchat_events_enabled = True
            obj.config_version = 13
        if version < 14:
            # 中途换人切句还没调好：改成默认关，原来默认开着的一起关掉
            obj.speaker_live_split = False
            obj.config_version = 14
        if version < 15:
            # 边听边翻、显示说话人改成默认开，以前关着的也一起打开
            obj.speaker_partial_translate = obj.speaker_show_name = True
            obj.config_version = 15
        if version < 16:
            for name, old_default, new_default in (
                    ("batch_sentences", 3, 2), ("min_interval_s", 3.0, 1.5),
                    ("page_hold_s", 5.0, 3.5)):
                if getattr(obj, name) == old_default:
                    setattr(obj, name, new_default)
            obj.config_version = 16
        # 走过向导的人语言已经定好了；这个标记比向导晚加，老配置里没有
        if obj.wizard_done:
            obj.langs_init = True
        if data and "nav_shut" not in data:       # 老配置里没存过：当时分组都是展开的
            obj.nav_shut = ""
        # 这个标记比后端选项晚加：老用户一律按「自己选过」处理
        if data and "asr_backend_picked" not in data:
            obj.asr_backend_picked = True
        # 加确认弹窗之前就开着的录音 / 认人：照常工作，不补问。弹窗只在新打开时出现
        if obj.history_audio:
            obj.record_consent = True
        if obj.speaker_id_enabled:
            obj.voiceprint_consent = True
        obj._leave_readback(data.get("tts_readback_restore"))
        obj.normalize()
        return obj

    def _leave_readback(self, saved: object) -> None:
        """「只朗读原话」按钮去掉了（场景能做同样的事）：升级时还开着的，恢复成按下之前的设置。"""
        if not isinstance(saved, dict) or self.translate_enabled or not self.tts_enabled \
                or self.tts_target_lang or self.tts_learning_mode:
            return
        self.assign({key: saved[key] for key in ("translate_enabled", "tts_enabled",
                                                 "tts_target_lang", "tts_learning_mode")
                     if key in saved})

    def assign(self, values: dict) -> None:
        """一次写进一批字段，按字段类型转换；转换不了的跳过。"""
        for key, value in values.items():
            try:
                setattr(self, key, _coerce(self, key, copy.deepcopy(value)))
            except (TypeError, ValueError, OverflowError):
                log.info("配置项 %s 的值不对，保留原来的", key)

    def normalize(self) -> None:
        """把越界值拉回可用范围；非法枚举退回默认。"""
        self.boards = board.clean(self.boards)
        if board.find(self.boards, str(self.board_current)) is None:
            self.board_current = self.boards[0]["id"] if self.boards else ""
        self.relay_apps = [str(x).strip() for x in self.relay_apps
                           if isinstance(x, str) and x.strip()] if isinstance(
                               self.relay_apps, list) else []
        if self.plugins_view not in ("rows", "cards"):
            self.plugins_view = "rows"
        self.relay_gain = _clampf(self.relay_gain, 0.0, 200.0)
        if self.board_player not in ("music", "any"):
            self.board_player = "music"
        self.board_resume_s = _clampf(self.board_resume_s, 3.0, 600.0)
        self.board_refresh_s = _clampf(self.board_refresh_s, 1.0, 30.0)
        self.board_keepalive_s = _clampf(self.board_keepalive_s, 1.0, 30.0)
        self.scenes = scenes.clean(self.scenes)
        if scenes.find(self.scenes, str(self.scene_current)) is None:
            self.scene_current = ""
        if self.accent not in {value for value, _name in ACCENTS}:
            self.accent = ""
        self.ui_scale = _clamp_scale(self.ui_scale)
        if self.mode not in ("mute", "ptt", "hold"):
            self.mode = "mute"
        if self.asr_backend not in ("cpu", "vulkan", "sensevoice", *ONLINE_ASR):
            self.asr_backend = "vulkan"
        self.asr_api_provider = providers.find(providers.SPEECH, self.asr_api_provider).id
        self.openai_provider = providers.find(providers.CHAT, self.openai_provider).id
        if self.openai_provider == providers.CUSTOM and self.engine == ENGINE_OPENAI:
            # 以前手填的地址正好是某一家：下拉框直接显示那家
            self.openai_provider = (providers.by_url(providers.CHAT, self.base_url)
                                    or providers.CUSTOM)
        if self.ali_asr_region not in ("cn", "intl"):
            self.ali_asr_region = "cn"
        if self.ali_fun_model not in ("fun-asr-realtime", "qwen-audio-3.1-asr-flash-streaming"):
            self.ali_fun_model = "fun-asr-realtime"
        if self.asr_model not in ("0.6b", "1.7b", "cohere-nano"):
            self.asr_model = "0.6b"
        if self.asr_recommended not in ("", "cpu", "vulkan", "pending"):
            self.asr_recommended = ""
        if self.theme not in ("dark", "light"):
            self.theme = "dark"
        if self.history_audio_format not in ("opus-16", "opus-24", "opus-32", "mp3-16", "mp3-24",
                                             "mp3-32", "mp3-48", "flac", "wav"):
            self.history_audio_format = "opus-24"
        if self.history_view not in ("cards", "rows"):
            self.history_view = "cards"
        widths = self.history_col_widths if isinstance(self.history_col_widths, list) else []
        self.history_col_widths = [
            max(0, min(600, int(w))) if isinstance(w, int | float) and math.isfinite(w) else 0
            for w in widths[:12]]
        from .i18n import LANGUAGES

        if self.ui_lang not in dict(LANGUAGES):
            self.ui_lang = "en"
        if self.overlay_size not in ("small", "medium", "large"):
            self.overlay_size = "medium"
        if self.overlay_theme not in ("auto", "dark", "light"):
            self.overlay_theme = "auto"
        if self.clipboard_mode not in ("translation", "source", "both"):
            self.clipboard_mode = "translation"
        if self.clipboard_paste_when not in ("session", "each"):
            self.clipboard_paste_when = "session"
        if self.engine not in ENGINE_PRESETS:
            if self.engine == "transmart":       # 删掉的引擎：连地址一起换回默认
                self.apply_engine_preset(ENGINE_INDEX)
            self.engine = ENGINE_INDEX
        if self.engine == ENGINE_LOCAL:
            # 端口可以改，base_url 跟着它走：本地服务永远是回环地址。
            self.base_url = f"http://127.0.0.1:{int(self.mt_local_port)}/v1"
            self.model = "index-translate-2b"
        if not isinstance(self.custom_styles, str):
            self.custom_styles = ""
        self.custom_styles = format_custom(parse_custom(self.custom_styles))
        if not is_known(self.output_style, self.custom_styles):
            self.output_style = NO_STYLE
        if not isinstance(self.custom_style_tones, str):
            self.custom_style_tones = ""
        known = parse_custom(self.custom_styles)        # 风格删了，它的语气跟着丢
        self.custom_style_tones = format_tones(
            {k: v for k, v in parse_tones(self.custom_style_tones).items() if k in known})
        if not isinstance(self.custom_langs, str):
            self.custom_langs = ""
        refresh_languages(self.custom_langs)
        if self.source_lang not in ("auto", *LANG_NAMES):
            self.source_lang = "zh"
        if self.target_lang not in LANG_NAMES:
            self.target_lang = "ja"
        if self.second_target_lang not in LANG_NAMES:
            self.second_target_lang = "en"
        if self.tts_target_lang not in LANG_NAMES:
            self.tts_target_lang = ""
        self.concurrency = _clamp(self.concurrency, 1, 4)
        self.cache_size = _clamp(self.cache_size, 0, 4096)
        self.batch_sentences = _clamp(self.batch_sentences, 1, 5)
        self.merge_below_chars = _clamp(self.merge_below_chars, 0, 200)
        self.chunk_limit = _clamp(self.chunk_limit, 20, 144)
        self.osc_prefix = str(self.osc_prefix or "").replace("\n", " ")[:12]
        self.osc_suffix = str(self.osc_suffix or "").replace("\n", " ")[:12]
        self.bubble_template = chunking.clean_template(self.bubble_template)
        self.bubble_custom = chunking.clean_template(self.bubble_custom)
        self.bubble_separator = str(self.bubble_separator).replace("\n", "\\n")[:10]
        self.bubble_two_separator = str(self.bubble_two_separator).replace("\n", "\\n")[:10]
        self.bubble_custom_sep = str(self.bubble_custom_sep).replace("\n", "\\n")[:10]
        self.bubble_reading_separator = (
            str(self.bubble_reading_separator).replace("\n", "\\n")[:10])
        self.bubble_custom_reading_sep = (
            str(self.bubble_custom_reading_sep).replace("\n", "\\n")[:10])
        self.send_sound_file = str(self.send_sound_file or "")
        self.send_sound_volume = _clampf(self.send_sound_volume, 0.0, 1.0)
        self.page_max = _clamp(self.page_max, 1, 40)
        self.page_hold_s = _clampf(self.page_hold_s, 3.0, 30.0)
        self.min_interval_s = _clampf(self.min_interval_s, 0.5, 30.0)
        self.timeout_s = _clampf(self.timeout_s, 2.0, 60.0)
        self.caption_window_s = _clampf(self.caption_window_s, 2.0, 30.0)
        self.caption_min_silence_ms = _clamp(self.caption_min_silence_ms, 200, 2000)
        self.caption_turn_wait_s = _clampf(self.caption_turn_wait_s, 0.5, 5.0)
        self.sensevoice_threads = _clamp(self.sensevoice_threads, 1, 4)
        self.max_speech_s = _clampf(self.max_speech_s, 3.0, 60.0)
        self.ptt_silence_trim_s = _clampf(self.ptt_silence_trim_s, 0.0, 60.0)
        self.ptt_speech_rms = _clampf(self.ptt_speech_rms, 0.0005, 0.2)
        self.osc_port = _clamp(self.osc_port, 1, 65535)
        self.osc_listen_port = _clamp(self.osc_listen_port, 1, 65535)
        self.translate_proxy_port = _clamp(self.translate_proxy_port, 1, 65535)
        self.caption_step_ms = _clamp(self.caption_step_ms, 0, 3000)
        self.overlay_opacity = _clampf(self.overlay_opacity, 0.3, 1.0)
        self.overlay_gap = _clamp(self.overlay_gap, 0, 400)
        self.overlay_autohide_s = _clamp(self.overlay_autohide_s, 5, 3600)
        # 下限：有的识别整句说完才出字，默认一句最长 10 秒，再短会在说话时停掉
        self.dictation_autostop_s = _clamp(self.dictation_autostop_s, 1, 1000)
        self.dictation_x = _clamp(self.dictation_x, -20000, 20000)
        self.dictation_y = _clamp(self.dictation_y, -20000, 20000)
        self.overlay_history_count = _clamp(self.overlay_history_count, 1, 5)
        self.overlay_history_s = _clampf(self.overlay_history_s, 3.0, 60.0)
        self.vr_bar_width = _clampf(self.vr_bar_width, 0.2, 1.5)
        self.vr_bar_distance = _clampf(self.vr_bar_distance, 0.5, 3.0)
        self.vr_ocr_radius = _clampf(self.vr_ocr_radius, 0.08, 0.3)
        self.vr_aim_up = _clampf(self.vr_aim_up, -20.0, 20.0)
        self.vr_aim_out = _clampf(self.vr_aim_out, -20.0, 20.0)
        if self.vr_ocr_view not in ("overlay", "panel"):
            self.vr_ocr_view = "overlay"
        self.vr_speaker_width = _clampf(self.vr_speaker_width, 0.15, 1.2)
        if (self.vr_pet_size, self.vr_pet_x, self.vr_pet_drop) == (0.12, -0.3, 0.22):
            # 最早那套默认值（头显里几乎看不见）：没动过的跟着换成新默认
            self.vr_pet_size, self.vr_pet_x, self.vr_pet_drop = 0.25, 0.45, 0.2
        self.vr_pet_size = _clampf(self.vr_pet_size, 0.05, 0.45)
        self.vr_window_width = _clampf(self.vr_window_width, 0.5, 2.4)
        self.vr_pet_x = _clampf(self.vr_pet_x, -0.7, 1.6)
        self.vr_pet_drop = _clampf(self.vr_pet_drop, -0.4, 0.8)
        if self.ja_reading not in ("romaji", "kana"):
            self.ja_reading = "romaji"
        self.ja_overrides = str(self.ja_overrides or "")
        if self.vr_speaker_spot not in ("tl", "t", "tr", "l", "r", "bl", "b", "br"):
            self.vr_speaker_spot = "br"
        if self.vr_speaker_mode not in ("off", "wrist", "head", "body", "world"):
            self.vr_speaker_mode = "off"
        if self.vr_shortcuts is not None:
            self.vr_shortcuts = [item.to_dict() for item in
                                 vr_shortcut_table.clean_list(self.vr_shortcuts)]
        poses = self.vr_speaker_pose if isinstance(self.vr_speaker_pose, dict) else {}
        self.vr_speaker_pose = {
            key: [float(v) for v in value] for key, value in poses.items()
            if key in ("wrist", "head", "body", "world") and isinstance(value, list)
            and len(value) == 12
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in value)}
        if self.pet_size not in ("small", "medium", "large"):
            self.pet_size = "medium"
        self.pet_bounce = _clampf(self.pet_bounce, 0.0, 0.95)
        self.pet_inertia = _clampf(self.pet_inertia, 0.0, 1.0)
        self.pet_weight = _clampf(self.pet_weight, 0.2, 2.5)
        self.pet_wraps = _clamp(self.pet_wraps, 0, 20)
        self.api_port = _clamp(self.api_port, 1024, 65535)
        self.api_token = str(self.api_token or "")
        self.vr_bar_drop = _clampf(self.vr_bar_drop, -0.8, 0.8)
        self.vr_ear_radius = _clampf(self.vr_ear_radius, 0.12, 0.4)
        self.clipboard_paste_delay_ms = _clamp(self.clipboard_paste_delay_ms, 0, 5000)
        if not isinstance(self.hotwords, str):
            self.hotwords = ""
        if not isinstance(self.speaker_device_name, str):
            self.speaker_device_name = ""
        if not isinstance(self.speaker_process, str):
            self.speaker_process = ""
        # 热键都有默认值：清空（或存档里写了空串）也要有一组能用的组合，
        # 否则对应那条通道的快捷键就静默失效。
        for _attr, _default in (("hotkey", "shift+alt+t"),
                                ("speaker_hotkey", "shift+alt+r"),
                                ("ocr_hotkey", "shift+alt+g"),
                                ("edit_hotkey", "shift+alt+y"),
                                ("tts_stop_hotkey", "shift+alt+x"),
                                ("tts_toggle_hotkey", "shift+alt+v"),
                                ("type_hotkey", "shift+alt+c"),
                                ("sound_stop_hotkey", "shift+alt+z"),
                                ("scene_hotkey", "shift+alt+s"),
                                ("recall_hotkey", "shift+alt+b"),
                                ("dictation_hotkey", "shift+alt+n")):
            if not isinstance(getattr(self, _attr, ""), str) or not getattr(self, _attr).strip():
                setattr(self, _attr, _default)
        if self.speaker_source_lang not in ("auto", *LANG_NAMES):
            self.speaker_source_lang = "auto"
        if self.speaker_target_lang not in LANG_NAMES:
            self.speaker_target_lang = "zh"
        self.ocr_source_lang = "auto"       # 识别只认中日英，界面上不再让选
        if self.ocr_target_lang not in LANG_NAMES:
            self.ocr_target_lang = "zh"
        if self.ocr_route not in ("overlay", "chatbox", "both"):
            self.ocr_route = "overlay"
        if self.ocr_clipboard_mode not in ("source", "translation"):
            self.ocr_clipboard_mode = "source"
        self.ocr_auto_close_s = _clamp(self.ocr_auto_close_s, 3, 120)
        if self.mt_local_quant not in LOCAL_QUANTS:
            self.mt_local_quant = "standard"
        if not isinstance(self.mt_local_runtime, str):
            self.mt_local_runtime = ""
        if not isinstance(self.ocr_region, str):
            self.ocr_region = ""
        self.speaker_vad_silence_ms = _clamp(self.speaker_vad_silence_ms, 200, 2000)
        self.speaker_turn_wait_s = _clampf(self.speaker_turn_wait_s, 0.5, 5.0)
        if self.speaker_embed not in ("zh", "zhen", "en"):
            self.speaker_embed = "zhen"
        if self.speaker_caution not in ("safe", "more"):
            self.speaker_caution = "safe"
        self.speaker_new_after = _clamp(self.speaker_new_after, 1, 10)
        self.speaker_gate_db = _clamp(self.speaker_gate_db, -100, 0)
        self.spatial_far_db = _clamp(self.spatial_far_db, -90, -10)
        self.spatial_near_db = _clamp(self.spatial_near_db, -80, 0)
        if self.spatial_near_db <= self.spatial_far_db:          # 近线必须比远线高
            self.spatial_near_db = min(0, self.spatial_far_db + 10)
        self.spatial_name_every_s = _clampf(self.spatial_name_every_s, 0.2, 3.0)
        self.spatial_name_min_pct = _clampf(self.spatial_name_min_pct, 0.0, 20.0)
        self.mic_gate_db = _clamp(self.mic_gate_db, -100, 0)
        self.ocr_pin_x = _clamp(self.ocr_pin_x, -10000, 10000)
        self.ocr_pin_y = _clamp(self.ocr_pin_y, -10000, 10000)
        # 窗口显示配置：手工改配置文件改坏了也不能让窗口开不出来
        self.speaker_pin_width = _clamp(self.speaker_pin_width, 280, 4000)
        self.speaker_pin_height = _clamp(self.speaker_pin_height, 0, 4000)
        self.speaker_pin_font_size = _clamp(self.speaker_pin_font_size, 8, 32)
        self.speaker_pin_line_height = _clamp(
            self.speaker_pin_line_height, self.speaker_pin_font_size + 4, 64)
        self.speaker_pin_opacity = _clampf(self.speaker_pin_opacity, 0.0, 1.0)
        self.speaker_pin_history_limit = _clamp(self.speaker_pin_history_limit, 0, 9999)
        if self.speaker_view not in ("window", "subtitle"):
            self.speaker_view = "subtitle"
        if self.subtitle_background not in ("box", "clear", "image"):
            self.subtitle_background = "box"
        for name, default in (("subtitle_bg_color", "#000000"),
                              ("subtitle_text_color", "#ffffff"),
                              ("subtitle_source_color", "#d0d0d0"),
                              ("subtitle_outline_color", "#000000")):
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(getattr(self, name))):
                setattr(self, name, default)
        for name in ("subtitle_image", "subtitle_font_family"):
            if not isinstance(getattr(self, name), str):
                setattr(self, name, "")
        self.subtitle_bg_opacity = _clampf(self.subtitle_bg_opacity, 0.0, 1.0)
        self.subtitle_radius = _clamp(self.subtitle_radius, 0, 40)
        self.subtitle_outline = _clamp(self.subtitle_outline, 0, 12)
        if self.subtitle_align not in ("center", "left"):
            self.subtitle_align = "center"
        self.subtitle_width = _clamp(self.subtitle_width, 25, 95)
        self.subtitle_lines = _clamp(self.subtitle_lines, 1, 15)
        self.subtitle_hold_s = _clampf(self.subtitle_hold_s, 2.0, 60.0)
        self.subtitle_font_size = _clamp(self.subtitle_font_size, 14, 72)
        self.subtitle_x = _clamp(self.subtitle_x, -20000, 20000)
        self.subtitle_y = _clamp(self.subtitle_y, -20000, 20000)
        if self.speaker_pin_theme not in ("auto", "dark", "light"):
            self.speaker_pin_theme = "auto"
        for _attr in ("speaker_pin_show_time", "speaker_pin_show_scrollbar"):
            setattr(self, _attr, bool(getattr(self, _attr)))
        self.mt_local_port = _clamp(self.mt_local_port, 1024, 65535)
        self.mt_local_ctx = _clamp(self.mt_local_ctx, 256, 32768)
        self.mt_local_ngl = _clamp(self.mt_local_ngl, 0, 999)
        self.ocr_interval_ms = _clamp(self.ocr_interval_ms, 50, 5000)
        self.ocr_change_ratio = _clampf(self.ocr_change_ratio, 0.0, 1.0)
        self.ocr_stable_frames = _clamp(self.ocr_stable_frames, 1, 10)
        self.speaker_pin_x = _clamp(self.speaker_pin_x, -10000, 10000)
        self.speaker_pin_y = _clamp(self.speaker_pin_y, -10000, 10000)
        self.history_keep_days = _clamp(self.history_keep_days, 0, 3650)
        self.unnamed_voices_keep_days = _clamp(self.unnamed_voices_keep_days, 0, 3650)
        self.bg_dim = _clamp(self.bg_dim, 40, 100)
        self.bg_side_opacity = _clamp(self.bg_side_opacity, 0, 100)
        self.bg_card_opacity = _clamp(self.bg_card_opacity, 0, 100)
        self.history_max_gb = _clampf(self.history_max_gb, 0.1, 200.0)
        self.playback_device = str(self.playback_device or "")
        self.playback_volume = _clampf(self.playback_volume, 0.0, 1.0)
        self.tts_output = str(self.tts_output or "")
        self.tts_voice = str(self.tts_voice or "")
        if self.tts_engine not in TTS_ENGINES:
            self.tts_engine = "windows"
        self.tts_edge_voice = str(self.tts_edge_voice or "")
        self.fish_api_key = str(self.fish_api_key or "")
        self.deepseek_tts_key = str(self.deepseek_tts_key or "")
        if self.tts_deepseek_voice not in ("stella", "tide"):
            self.tts_deepseek_voice = "stella"
        self.ali_tts_key = str(self.ali_tts_key or "")
        if self.ali_tts_region not in ("cn", "intl"):
            self.ali_tts_region = "cn"
        if self.tts_ali_model not in ("qwen-audio-3.1-tts-flash", "qwen-audio-3.1-tts-plus"):
            self.tts_ali_model = "qwen-audio-3.1-tts-flash"
        self.tts_ali_voice = str(self.tts_ali_voice or "")
        if self.tts_ja_voice not in ("mio", "yamato"):
            self.tts_ja_voice = "mio"
        if self.tts_zh_voice not in ("suqing", "linxi", "luchuan"):
            self.tts_zh_voice = "suqing"
        self.tts_fish_ref = str(self.tts_fish_ref or "")
        self.tts_fish_favorites = fish_favorites.clean(self.tts_fish_favorites)
        self.soundpad_items = soundpad.clean(self.soundpad_items)
        self.soundpad_output = str(self.soundpad_output or "")
        if not isinstance(self.soundpad_monitor, bool):     # 旧版这里存的是设备名
            self.soundpad_monitor = True
        self.soundpad_volume = _clampf(self.soundpad_volume, 0.05, 1.0)
        if self.tts_fish_model not in ("s2.1-pro-free", "s3-pro-free", "s3-pro"):
            self.tts_fish_model = "s2.1-pro-free"
        self.tts_rate = _clampf(self.tts_rate, 0.5, 2.0)
        self.tts_volume = _clampf(self.tts_volume, 0.05, 1.0)
        if not self.dev_unlocked:
            self.update_drafts = False
        if not self.vrchat_roster_enabled:          # 进出记录依附于房间名单
            self.vrchat_events_enabled = False

    def apply_first_run_languages(self, ui_lang: str) -> bool:
        """第一次进向导时，把三条通道的语言对按界面语言定下来。

        返回 True 表示这次真的改了（此后 langs_init 置真，永远不再自动改）。
        为什么只在第一次：用户后来把目标语言改成日语，下次打开向导又被改回英语，
        那是很难查的"配置自己变了"故障。
        """
        if self.langs_init:
            return False
        src, dst = LANG_FOLLOW.get(ui_lang or "", LANG_FOLLOW["en"])
        if src in LANG_NAMES:
            self.source_lang = src
        if dst in LANG_NAMES:
            self.target_lang = dst
        # 第二路与 OCR 都是"听别人的话"：对方说什么由模型判断，翻成自己的语言。
        self.speaker_source_lang = "auto"
        self.ocr_source_lang = "auto"
        if ui_lang in LANG_NAMES:
            self.speaker_target_lang = ui_lang      # 屏幕翻译的目标语言单独设，不跟界面语言
        self.langs_init = True
        return True

    @property
    def speaker_device(self) -> int | None:
        return None if self.speaker_device_index < 0 else int(self.speaker_device_index)

    @property
    def ocr_box(self) -> tuple[int, int, int, int] | None:
        """"l,t,r,b" → 四元组；空或坏值返回 None（= 未框选）。"""
        raw = (self.ocr_region or "").strip()
        if not raw:
            return None
        parts = [p.strip() for p in raw.replace("，", ",").split(",")]
        if len(parts) != 4:
            return None
        try:
            left, top, right, bottom = (int(float(x)) for x in parts)
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    @property
    def mt_local_quant_info(self) -> dict:
        return LOCAL_QUANTS.get(self.mt_local_quant, LOCAL_QUANTS["standard"])

    def apply_engine_preset(self, engine: str) -> None:
        """切到某个预置端点：只覆盖端点相关字段，语言/输出配置不动。"""
        preset = ENGINE_PRESETS.get(engine)
        if not preset:
            return
        if engine == ENGINE_LOCAL:
            self.remember_remote_endpoint()
        self.engine = engine
        self.base_url = preset["base_url"]
        self.model = preset["model"]
        self.api_key = preset["api_key"]
        self.user_agent = preset["user_agent"]

    def remember_remote_endpoint(self, engine: str | None = None) -> None:
        """记下当前这套云端端点（`engine` 用于下拉框已经先改掉 engine 的场合）。"""
        engine = engine or self.engine
        if engine == ENGINE_LOCAL:
            return
        if engine == ENGINE_OPENAI:
            providers.remember(self, "chat")
        self.remote_engine, self.remote_base_url = engine, self.base_url
        self.remote_model, self.remote_api_key = self.model, self.api_key

    def restore_remote_endpoint(self) -> None:
        """切回云端：先套预置，再盖上记下来的地址 / 模型名 / 密钥。"""
        engine = self.remote_engine
        if engine not in ENGINE_PRESETS or engine == ENGINE_LOCAL:
            engine = ENGINE_INDEX
        self.apply_engine_preset(engine)
        for name, value in (("base_url", self.remote_base_url), ("model", self.remote_model),
                             ("api_key", self.remote_api_key)):
            if value:
                setattr(self, name, value)

    @property
    def translate_proxy(self) -> str:
        """翻译请求用的代理地址；没开时是空串（= 跟随系统代理）。"""
        if not self.translate_proxy_enabled:
            return ""
        return f"http://127.0.0.1:{int(self.translate_proxy_port)}"

    @property
    def second_target(self) -> str:
        """气泡里实际要加的第二种语言；没开、或和第一种相同时是空串。"""
        if (not self.translate_enabled or not self.second_lang_enabled
                or self.second_target_lang == self.target_lang):
            return ""
        return self.second_target_lang

    @property
    def saves_self_audio(self) -> bool:
        """我自己（麦克风）说的话也存录音：总开关开着，并且单独的这一项没关。"""
        return self.saves_audio and self.history_audio_self

    @property
    def saves_audio(self) -> bool:
        """真的在存每句录音：开关开着，而且用户确认过。"""
        return self.history_audio and self.record_consent

    @property
    def saves_voices(self) -> bool:
        """真的在认人（会存别人的声纹和样本）。"""
        return self.speaker_id_enabled and self.voiceprint_consent

    @property
    def named_voices_only(self) -> bool:
        """只要有名字的声音。名牌看不成、或者不让记别人名字时不算：那样谁都建不了。"""
        return (self.speaker_named_only and self.spatial_read_name and self.vrchat_roster_enabled
                and self.vrchat_events_enabled)

    @property
    def speech_lang(self) -> str:
        """朗读读的是哪种语言。"""
        if self.tts_target_lang:
            return self.tts_target_lang
        if not self.translate_enabled and self.source_lang != "auto":
            return self.source_lang             # 念的是原话
        return self.target_lang

    @property
    def deepseek_key(self) -> str:
        """朗读用的 DeepSeek 密钥。没单独填、翻译又直连 DeepSeek 官方时，用翻译那个。"""
        own = self.deepseek_tts_key.strip()
        if own or providers.host_of(self.base_url) != "api.deepseek.com":
            return own
        return str(self.api_key or "").strip()

    @property
    def ali_voice_account(self) -> tuple[str, str]:
        """朗读用的阿里云百炼 (密钥, 区域)。没单独填就用语音识别那边的，区域跟着密钥走。"""
        own = self.ali_tts_key.strip()
        asr = str(self.ali_asr_key or "").strip()
        if asr and not own:
            return asr, str(self.ali_asr_region)
        return own, str(self.ali_tts_region)

    @property
    def asr_proxy(self) -> str:
        """在线识别用的代理地址；没开时是空串（= 跟随系统代理）。"""
        if not self.asr_proxy_enabled:
            return ""
        return f"http://127.0.0.1:{int(self.translate_proxy_port)}"

    @property
    def tts_proxy(self) -> str:
        """在线朗读用的代理地址；没开时是空串（= 跟随系统代理）。"""
        if not self.tts_proxy_enabled:
            return ""
        return f"http://127.0.0.1:{int(self.translate_proxy_port)}"

    @property
    def bili_mode(self) -> bool:
        return self.engine == ENGINE_INDEX

    @property
    def active_style(self) -> str:
        """实际生效的那行风格提示词（原样为空串）。

        机器翻译服务不吃提示词；换过去时选择照样留着，换回来继续用。
        """
        if self.engine in SERVICE_ENGINES:
            return ""
        return style_line(self.output_style, self.custom_styles)

    @property
    def device(self) -> int | None:
        return None if self.mic_device is None or self.mic_device < 0 else int(self.mic_device)

    # ---------- 读写 ----------
    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        target = path or config_path()
        if not target.is_file():
            fresh = cls()
            if path is None:
                from .i18n import system_language

                fresh.ui_lang = system_language()      # 全新安装：照 Windows 的显示语言来
                fresh.ui_scale = screen_scale.suggested()    # 和 read_ui_scale 选的一样
                _apply_installer_choice(fresh, target.parent)
            return fresh
        try:
            return cls.from_dict(json.loads(target.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            # 下一次存盘会覆盖它：先留一份，用户还能把密钥和词表找回来
            bad = target.with_name(target.name + ".bad")
            try:
                shutil.copyfile(target, bad)
                harden(bad, force=True)
            except OSError:
                pass
            log.warning("读取配置失败（%s），使用默认配置；原文件另存为 %s", exc, bad.name)
            return cls()

    def save(self, path: Path | None = None) -> Path:
        return self.snapshot(path)()

    def snapshot(self, path: Path | None = None) -> Callable[[], Path]:
        """当场把设置定格成文本，返回「写进硬盘」那一步，可以交给别的线程做。

        落盘（fsync）在硬盘忙的时候能卡好几秒，不能都压在界面线程上。
        """
        target = path or config_path()
        payload = json.dumps(self.to_storage_dict(), ensure_ascii=False, indent=2)
        order = next(_SNAPSHOTS)
        return lambda: _write_config(target, payload, order)


_SNAPSHOTS = itertools.count(1)
_WRITE_LOCK = threading.Lock()
_WRITTEN: dict[Path, int] = {}      # 每个文件已经写到第几份


def _write_config(target: Path, payload: str, order: int) -> Path:
    with _WRITE_LOCK:
        if order < _WRITTEN.get(target, 0):         # 更新的一份已经写过了：别拿旧的盖回去
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            if replace_keeping_acl(tmp, target):
                harden(target)
            else:
                os.replace(tmp, target)
                harden(target, force=True)         # 换上来的是新文件，权限要重新收
            # 只收紧这个文件。**别碰目录**：icacls 对目录 /inheritance:r 会让
            # 子目录（logs/、models/）失去全部继承项变成空 DACL，第二次启动就报
            # PermissionError（1.0.1 的回归）。目录交由 paths 里的 ensure_writable 兜底。
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        _WRITTEN[target] = order
        return target


INSTALLER_NO_STATS = "install-no-stats"   # 安装向导里取消勾选「匿名使用统计」时写下的标记


def _apply_installer_choice(settings: Settings, data_folder: Path) -> None:
    """全新安装、还没有 config.json 时，照安装向导里的勾选来：

    向导（installer/LCSAY.iss）只在**没有** config.json 时才写这个标记，所以升级安装、
    已有配置的人不受影响。标记用过即删，之后一切以设置页为准。
    """
    marker = data_folder / INSTALLER_NO_STATS
    if not marker.is_file():
        return
    settings.usage_stats = False
    try:
        marker.unlink()
    except OSError:
        pass


def _clamp_scale(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 1.0
    if math.isnan(number):
        return 1.0
    return round(min(UI_SCALE_MAX, max(UI_SCALE_MIN, number)), 2)


def read_ui_scale(path: Path | None = None) -> float:
    """只读缩放这一项：建 QApplication 之前就要用，那时还不能走完整加载。"""
    if path is None and not config_path().is_file():
        return screen_scale.suggested()         # 全新安装：按屏幕选；存过设置的照旧
    try:
        data = json.loads((path or config_path()).read_text(encoding="utf-8-sig"))
        return _clamp_scale(data.get("ui_scale", 1.0))
    except (OSError, ValueError, AttributeError):
        return 1.0


def _clamp(value, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError, OverflowError):
        return low


def _clampf(value, low: float, high: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


def _coerce(obj: Settings, key: str, value):
    """按当前字段类型强转；bool 必须先判（bool 是 int 的子类）。"""
    current = getattr(obj, key)
    if isinstance(current, bool):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on", "是")
        return bool(value)
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, str):
        return "" if value is None else str(value)
    return value
