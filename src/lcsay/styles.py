"""译文输出风格：在翻译提示词里多加一行，只改译文的语气，原文照旧是识别结果。

只有听得懂提示词的大模型端点用得上（见 `Settings.active_style`）。
除内置几种外，用户可以自己加：一个名称加一句话说明，配置里一行一个 `名称=说明`。
"""

from __future__ import annotations

NO_STYLE = ""

#: id → 界面名称（中文 msgid，显示时过 tr）
STYLE_LABELS: dict[str, str] = {
    NO_STYLE: "原样",
    "tactful": "高情商",
    "catgirl": "猫娘",
    "tsundere": "傲娇",
}

#: id → 发给模型的那一行（不是界面文案，不翻译）
_STYLE_LINES: dict[str, str] = {
    "tactful": ("译文风格：高情商。可以在保留本意的前提下略改措辞，"
                "让语句通顺、得体、让人听着舒服。"),
    "catgirl": "译文风格：猫娘。用可爱的猫娘语气翻译，句尾加上目标语言里对应的“喵”。",
    "tsundere": "译文风格：傲娇。用嘴硬心软的傲娇语气翻译，但不改变要表达的事情。",
}

CUSTOM_PREFIX = "custom:"
#: 名称要放得进首页按钮，说明只是提示词里的一行
NAME_MAX = 8
DESC_MAX = 60


def _one_line(text: str, limit: int) -> str:
    return " ".join((text or "").split())[:limit].strip()


def clean_name(name: str) -> str:
    return _one_line((name or "").replace("=", " "), NAME_MAX)


def clean_desc(desc: str) -> str:
    return _one_line(desc, DESC_MAX)


def parse_custom(text: str) -> dict[str, str]:
    """配置里那段文字 → {名称: 说明}（按书写顺序；缺名称或说明的行跳过）。"""
    found: dict[str, str] = {}
    for line in (text or "").splitlines():
        raw_name, _, raw_desc = line.partition("=")
        name, desc = clean_name(raw_name), clean_desc(raw_desc)
        if name and desc:
            found[name] = desc
    return found


def format_custom(styles: dict[str, str]) -> str:
    return "\n".join(f"{name}={desc}" for name, desc in styles.items())


def is_known(style: str, custom: str = "") -> bool:
    if style in STYLE_LABELS:
        return True
    return (style.startswith(CUSTOM_PREFIX)
            and style[len(CUSTOM_PREFIX):] in parse_custom(custom))


def style_line(style: str, custom: str = "") -> str:
    """发给模型的那一行；原样或不认识的 id 返回空串。"""
    if style.startswith(CUSTOM_PREFIX):
        desc = parse_custom(custom).get(style[len(CUSTOM_PREFIX):], "")
        return f"译文风格：{desc}" if desc else ""
    return _STYLE_LINES.get(style, "")


# ---------- 朗读语气（Fish Audio 支持在句首用 [生气] 这样的标记） ----------
#: 常用语气，界面上点选；也可以自己写
TONE_PRESETS = ("生气", "叹气", "开心", "悄悄话", "大笑", "哭腔")
TONE_MAX = 6                        # 一个风格最多挂几个语气
TONE_LEN = 8                        # 单个语气最长几个字


def clean_tone(tone: str) -> str:
    """去掉括号、逗号和空白：用户写 [生气] 或「生气，」都当成「生气」。"""
    text = "".join(ch for ch in (tone or "") if ch not in "[]【】,，、;；=\n\r")
    return " ".join(text.split())[:TONE_LEN].strip()


def clean_tones(tones) -> list[str]:
    found: list[str] = []
    for item in tones or ():
        tone = clean_tone(str(item))
        if tone and tone not in found:
            found.append(tone)
    return found[:TONE_MAX]


def parse_tones(text: str) -> dict[str, list[str]]:
    """配置里那段文字 → {风格名: [语气…]}。一行一个：`名称=生气,叹气`。"""
    found: dict[str, list[str]] = {}
    for line in (text or "").splitlines():
        raw_name, _, raw_tones = line.partition("=")
        name = clean_name(raw_name)
        tones = clean_tones(raw_tones.replace("，", ",").split(","))
        if name and tones:
            found[name] = tones
    return found


def format_tones(tones: dict[str, list[str]]) -> str:
    return "\n".join(f"{name}={','.join(items)}" for name, items in tones.items() if items)


def tone_prefix(style: str, tones: str = "") -> str:
    """当前风格挂的语气 → 朗读文本前面加的 `[生气][叹气] `；没有就是空串。"""
    if not style.startswith(CUSTOM_PREFIX):
        return ""
    items = parse_tones(tones).get(style[len(CUSTOM_PREFIX):], [])
    return "".join(f"[{item}]" for item in items) + " " if items else ""
