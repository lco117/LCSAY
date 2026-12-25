"""更新之后告诉老用户多了什么。每条说清楚是什么，并指到对应的设置。

发新版时改 `EDITION` 和 `HIGHLIGHTS`；只挑用户自己不容易发现的，小改动看更新日志就行。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: 换一批新功能就改它；和设置里记着的不一样，就说明还没看过
EDITION = "2026-12-25"
#: 不去哪个设置，而是打开搜索框
FINDER = "finder"


@dataclass(frozen=True)
class Highlight:
    icon: str
    title: str
    text: str
    page: str                       # 去哪一页；`FINDER` = 打开搜索框
    setting: str = ""               # 那一页上的卡片标题或开关名字；空 = 只翻到那一页


HIGHLIGHTS = (
    Highlight("translate", "给录像配字幕",
              "选一个 VRChat 录像，自动按时间从会话历史里做出同名的双语字幕文件。在「会话历史」页右上角的「···」里。",  # noqa: E501
              "history"),
    Highlight("eye", "会话历史里有照片了",
              "那时候拍的 VRChat 照片会插在当时的对话中间，点开看原图；上面的「照片」可以只看照片。",  # noqa: E501
              "history"),
    Highlight("speaker", "有人叫我时提醒",
              "填上你的名字，对方说到时那句字幕圈上金边，再响一声。", "speaker", "有人叫我时提醒"),
    Highlight("mic", "气泡语言跟着对方换",
              "对方换了一种语言说话，你的气泡也自动换成那种。", "translate", "气泡语言跟着对方换"),
    Highlight("ocr", "刚才的字幕再看一眼",
              "没看清就按 {key}，最近几句会回来停几秒。", "about", "再看刚才的字幕热键"),
    Highlight("refresh", "翻得对不对，自己看得出来",
              "右键自己说过的话，选「看看翻得对不对」，软件把译文再翻回来给你对照；右键对方的话能「讲解这句」。",
              "translate", "每句都把译文翻回来给我看"),
    Highlight("search", "在搜索框里直接做事",
              "按 Ctrl+K，输入「开始说话」「切到场景」「清空气泡」，回车就执行。", FINDER),
)
#: 默认就变了的地方，得说一声
CHANGED = ("另外有两处默认变了：对方说的本来就是你的语言时，不再翻译一遍，直接显示原话；"
           "鼠标指到锁定的字幕上，字幕会变淡。不习惯可以在「扬声器通道」页关掉。")


def unseen(settings: Any) -> bool:
    """老用户更新后还没看过这一批。第一次装的人什么都是新的，不提。"""
    return bool(settings.wizard_done) and settings.highlights_seen != EDITION


def mark_seen(settings: Any) -> None:
    settings.highlights_seen = EDITION
