"""扬声器字幕窗的纯逻辑：数据行、显示配置、尺寸与文本规整。

与界面库无关；窗口本体在 `ui/pin_window.py`。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import fonts

#: 卡片底色与描边。不跟主界面同色：主界面是近黑的深灰，字幕窗用略亮的石板蓝，
#: 叠在游戏 / 视频上一眼能分清「这是字幕」；浅色同理。
SURFACE = {"dark": "#1c2530", "light": "#f8fafc"}
OUTLINE = {"dark": "#34414f", "light": "#d3dce6"}

DEFAULT_WIDTH = 520
DEFAULT_LINE_HEIGHT = 26
DEFAULT_LINES = 10            # 默认十行字：一屏能同时看见提问和回答
FONT_FAMILY = fonts.primary()  # 与主界面同一套系统字体

PAD = 14                      # 卡片内边距
HEADER_H = 40                 # 标题栏高度
GAP = 6                       # 标题栏与文字区之间
GROUP_GAP = 7                 # 两组（原文 + 译文）之间多留的空隙
MIN_WIDTH = 280
MIN_HEIGHT = 120
HARD_HISTORY_CAP = 2000       # 「无限历史」的实际上限


def _height_for_lines(lines: int, line_height: int = DEFAULT_LINE_HEIGHT) -> int:
    """「几行字」→ 估算的窗口高度（没有字体上下文时的兜底）。"""
    rows = max(1, int(lines))
    return HEADER_H + GAP + rows * int(line_height) + PAD


def default_size() -> tuple[int, int]:
    """默认窗口尺寸的估算值（真实尺寸由 `PinBox.default_geometry()` 按字体算）。"""
    return DEFAULT_WIDTH, _height_for_lines(DEFAULT_LINES)


def stamp(ts: float | int | None) -> str:
    """时间戳 → HH:MM:SS。拿不到就返回空串（宁可不显示，也不要写个 — 进去）。"""
    if ts is None:
        return ""
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return ""


def cap_text(text: str, limit: int = 220) -> str:
    """单条字幕的字符上限：再长就不是一句话了，窗口也装不下。"""
    item = (text or "").strip()
    if limit > 0 and len(item) > limit:
        return item[: limit - 1] + "…"
    return item


def split_lines(text: str) -> list[str]:
    """一条消息里可能带着换行（外部粘贴、OCR 多行）：拆成多行，各占一条。"""
    return [part.strip() for part in (text or "").splitlines() if part.strip()]


def resize_rect(edge: str, rect: tuple[int, int, int, int], dx: int, dy: int,
                min_w: int = MIN_WIDTH, min_h: int = MIN_HEIGHT,
                ) -> tuple[int, int, int, int]:
    """拖边框缩放：起始矩形 (x, y, w, h) + 指针位移 → 新矩形。

    规则只有一条：**被拖的那条边跟着鼠标走，对边不动**。所以拖左边 / 上边时，
    宽高变了，窗口的 x / y 也要一起挪；触到最小尺寸就停在那里，对边仍然不动。
    """
    x, y, w, h = rect
    nx, ny, nw, nh = x, y, w, h
    if "e" in edge:
        nw = max(min_w, w + dx)
    if "w" in edge:
        nw = max(min_w, w - dx)
        nx = x + w - nw
    if "s" in edge:
        nh = max(min_h, h + dy)
    if "n" in edge:
        nh = max(min_h, h - dy)
        ny = y + h - nh
    return nx, ny, nw, nh


@dataclass
class Row:
    """窗口里的一「条」：一行原文 +（可选）跟在它下面的那行译文。"""

    uid: int
    ts: float
    src: str = ""
    dst: str = ""
    roman: str = ""             # 译文的拼音行（开了拼音且译文是中文时）
    src_roman: str = ""         # 原文的注音（扬声器窗口里的日语原文）
    inline: bool = False        # 注音和正文排同一行
    kind: str = "normal"        # normal / note / error / live（确定）/ live-dim（还在猜）
    #: 这条是不是在等译文 —— 只有它会被后来的译文配对。错误提示这种普通行
    #: 不该抢别人的译文。
    pairable: bool = False
    #: 现在挂着的译文只是半句的（边说边翻）：整句的译文来了要能顶掉它
    draft: bool = False
    #: 配对用的原句（未截断）。译文按它找自己的那一行，找不到才按先后顺序兜底。
    key: str = ""
    #: 说话人标记（认出来才有）与它的颜色
    speaker: str = ""
    speaker_color: str = ""
    #: 声纹认出来的、有名字的人（「声音 1」这种编号不算）
    named: bool = False
    #: 现在挂的名字是看名牌认出来的
    tagged: bool = False
    #: 对应的会话历史句号（没记历史就是 0）。认人结果按它找行
    line: int = 0
    #: 实时字幕里还在猜的那一段（接在 src 后面，画成淡色）；定稿后清空
    guess: str = ""
    #: 我自己说的（麦克风那一路）：关了「显示说话人」也标出来，免得和对方的混在一起
    mine: bool = False
    #: 这一句里混了几个人的声音：标「多人」
    crowd: bool = False
    #: 插件写进来的一行提示，不是谁说的话
    note: bool = False
    #: 这一句里叫到我了：圈出来，多停一会儿
    called: bool = False
    #: 空间音频：这句话的声像（-1 左 … +1 右，None = 没量到）与远近档（near / mid / far）
    pan: float | None = None
    dist: str = ""
    #: 界面量过的高度：(量的时候是什么样, 高度)，见 `PinDelegate.tall`
    measured: tuple = field(default=(), repr=False, compare=False)

    def shown(self) -> tuple[str, str, str, str]:
        """(原文, 原文注音行, 译文, 译文注音行)；同行排版时注音并进正文。"""
        src, src_roman, dst, roman = self.src, self.src_roman, self.dst, self.roman
        if self.inline:
            if src_roman:
                src, src_roman = f"{src} [{src_roman}]", ""
            if roman and dst:
                dst, roman = f"{dst} [{roman}]", ""
            elif roman:
                src, roman = f"{src} [{roman}]", ""
        return src, src_roman, dst, roman


@dataclass
class PinStyle:
    """窗口的显示配置（齿轮面板 + 设置页共用同一份）。

    落盘的是这一整个 dataclass：字体、行高、透明度、时间戳、配色、历史条数，
    以及用户拖出来的窗口尺寸。
    """

    font_family: str = FONT_FAMILY
    font_size: int = 13
    line_height: int = DEFAULT_LINE_HEIGHT
    opacity: float = 0.92
    show_time: bool = True
    show_scrollbar: bool = True
    show_speaker: bool = True    # 行首要不要标说话人
    show_lang: bool = True       # 说话人前要不要标语言（EN / CN / JP …）
    color_text: bool = True      # 文字用说话人的颜色
    theme: str = "auto"          # auto（跟随主界面）| dark | light
    history_limit: int = 0       # 0 = 无限历史
    width: int = DEFAULT_WIDTH
    height: int = 0              # 0 = 按 lines 算（首次创建时填上）

    def normalized(self) -> PinStyle:
        """把越界值拉回可用范围。手工改配置文件改坏了也不至于开不出窗口。"""
        family = str(self.font_family or "").strip() or FONT_FAMILY
        if family in fonts.RETIRED_FAMILIES:
            family = FONT_FAMILY
        size = max(8, min(32, int(self.font_size or 13)))
        line = int(self.line_height or 0) or (size + 9)
        line = max(size + 4, min(64, line))
        height = max(MIN_HEIGHT, int(self.height or 0)) if self.height else 0
        return PinStyle(
            font_family=family,
            font_size=size,
            line_height=line,
            opacity=max(0.0, min(1.0, float(self.opacity))),
            show_time=bool(self.show_time),
            show_scrollbar=bool(self.show_scrollbar),
            show_speaker=bool(self.show_speaker),
            show_lang=bool(self.show_lang),
            color_text=bool(self.color_text),
            theme=(self.theme if self.theme in ("auto", "dark", "light") else "auto"),
            history_limit=max(0, int(self.history_limit or 0)),
            width=max(MIN_WIDTH, int(self.width or DEFAULT_WIDTH)),
            height=height,
        )

    def to_dict(self) -> dict:
        return {
            "font_family": self.font_family,
            "font_size": self.font_size,
            "line_height": self.line_height,
            "opacity": self.opacity,
            "show_time": self.show_time,
            "show_scrollbar": self.show_scrollbar,
            "show_speaker": self.show_speaker,
            "show_lang": self.show_lang,
            "color_text": self.color_text,
            "theme": self.theme,
            "history_limit": self.history_limit,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> PinStyle:
        """从设置里读回来。缺字段/坏值都退回默认，绝不因为样式把窗口挡住。"""
        base = cls()
        if not isinstance(data, dict):
            return base
        for key in base.to_dict():
            if key in data:
                try:
                    setattr(base, key, data[key])
                except (TypeError, ValueError):
                    pass
        try:
            return base.normalized()
        except (TypeError, ValueError):
            return cls()
