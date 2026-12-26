"""更新之后告诉老用户多了什么。每条说清楚是什么，并指到对应的设置。

发新版时改 `EDITION` 和 `HIGHLIGHTS`；只挑用户自己不容易发现的，小改动看更新日志就行。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: 换一批新功能就改它；和设置里记着的不一样，就说明还没看过
EDITION = "2026-12-26"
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
    Highlight("eye", "字幕没看清，再看一遍",
              "按 {key}，最近五句会再出来一会儿。", "about", "再看刚才的字幕热键"),
    Highlight("speaker", "字幕不跟着人跑了",
              "开了「字幕出现在说话的人那一边」的话，一句话出来后就不动了。", "speaker",
              "声音方位与远近"),
    Highlight("output", "翻页后剩几个字，不再单独占一条",
              "一长句分几页发时，最后一页还有空位，下一句就接在后面。", "output",
              "一条气泡最多放几句（并条）"),
    Highlight("mic", "当输入法用更方便",
              "打开「边说边粘贴」，底下那条可以点、可以拖。", "output", "边说边粘贴到当前窗口"),
    Highlight("search", "Ctrl+K 能直接用功能",
              "比如打「清空气泡」，按回车就清空。", FINDER),
)


def unseen(settings: Any) -> bool:
    """老用户更新后还没看过这一批。第一次装的人什么都是新的，不提。"""
    return bool(settings.wizard_done) and settings.highlights_seen != EDITION


def mark_seen(settings: Any) -> None:
    settings.highlights_seen = EDITION
