"""更新之后告诉老用户多了什么。每条说清楚是什么，并指到对应的设置。

发新版时改 `EDITION` 和 `HIGHLIGHTS`；只挑用户自己不容易发现的，小改动看更新日志就行。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: 换一批新功能就改它；和设置里记着的不一样，就说明还没看过
EDITION = "2026-12-31"
#: 不去哪个设置，而是打开搜索框
FINDER = "finder"


@dataclass(frozen=True)
class Highlight:
    art: str                        # 上面那张小图（见 `ui/dialogs/news_art.py`）
    title: str
    text: str
    page: str                       # 去哪一页；`FINDER` = 打开搜索框
    setting: str = ""               # 那一页上的卡片标题或开关名字；空 = 只翻到那一页


HIGHLIGHTS = (
    Highlight("smaller", "录音占的地方小了九成",
              "开了「保存每句录音」的话，新录音自动用 Opus 24k，"
              "说话满一小时约 10.6 MB，以前是 115 MB。旧录音也能一键压缩。", "history", "录音格式"),
    Highlight("faster", "识别可以更快",
              "「识别模型」里多了 Cohere 2 Nano，比默认的快约一倍，显存少一半；"
              "中文不如默认的准，也不支持热词。", "asr", "识别模型"),
    Highlight("voices", "朗读有了新声音",
              "「语音引擎」里多了不联网的本机小模型，还有要自己填 Key 的阿里云百炼和 DeepSeek。",
              "interpret", "语音引擎"),
    Highlight("recall", "字幕没看清，再看一遍",
              "按 {key}，最近五句会再出来一会儿。", "about", "再看刚才的字幕热键"),
    Highlight("still", "字幕不跟着人跑了",
              "开了「字幕出现在说话的人那一边」的话，一句话出来后就不动了。", "speaker",
              "声音方位与远近"),
    Highlight("pages", "长句在句号处翻页",
              "一次说了好几句，会在一句说完的地方分成几页，每页都是完整的话；下一句放得下就接在后面。",
              "output", "单条字符上限"),
    Highlight("dictation", "当输入法用更方便",
              "打开「边说边粘贴」，底下那条可以点、可以拖，设置都在齿轮里。",
              "output", "语音输入法"),
    Highlight("picture", "把聊天做成图片",
              "在会话历史里右键一句话，选「多选…」，挑好几句做成一张图。", "history"),
    Highlight("search", "Ctrl+K 能直接用功能",
              "搜索框在窗口顶上正中间。比如打「清空气泡」，按回车就清空。", FINDER),
)


def unseen(settings: Any) -> bool:
    """老用户更新后还没看过这一批。第一次装的人什么都是新的，不提。"""
    return bool(settings.wizard_done) and settings.highlights_seen != EDITION


def mark_seen(settings: Any) -> None:
    settings.highlights_seen = EDITION
