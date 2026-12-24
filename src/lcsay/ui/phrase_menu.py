"""常用语：发出去、存下来，和首页打字框旁边那个按钮弹出的菜单。

戴着头显打不了字，所以菜单放在主窗口里（VR 里叫出来的软件窗口点得到），手柄快捷键也能直接发前几条。
"""

from __future__ import annotations

import logging
from functools import partial

from PySide6.QtWidgets import QMenu, QWidget

from .. import phrases
from ..i18n import tr
from .context import AppContext

log = logging.getLogger("ui.type")

#: 一条都还没存时，给几句 VRChat 里常用的挑
SUGGESTED = ("不好意思，我没听清，能再说一遍吗？", "我在用翻译软件聊天，请说慢一点。",
             "很高兴认识你！", "我先离开一会儿，马上回来。", "我要下线了，今天很开心，下次见！")
SHOWN = 24                      # 菜单上一条最多几个字


def short(text: str, most: int = SHOWN) -> str:
    """放进菜单、按钮的样子：太长省略，`&` 不当快捷键。"""
    return (text if len(text) <= most else text[:most - 1] + "…").replace("&", "&&")


def say(ctx: AppContext, text: str) -> bool:
    """和打字说话走同一条路：翻译、进气泡、朗读、记进历史。发不出去只提示，界面照常。"""
    engine = ctx.engine
    if engine is None:
        ctx.flash(tr("还没准备好，稍等一下"))
        return False
    try:
        engine.say_text(text)
    except Exception as exc:                    # noqa: BLE001
        log.warning("发送一句失败：%s", exc)
        ctx.flash(tr("发送失败：{err}", err=str(exc)[:60]))
        return False
    return True


def say_number(ctx: AppContext, number: int) -> bool:
    """发第几条（从 1 数）。"""
    saved = phrases.clean(ctx.settings.phrases)
    if not 1 <= number <= len(saved):
        ctx.flash(tr("还没有第 {n} 条常用语", n=number))
        return False
    return say(ctx, saved[number - 1])


def _store(ctx: AppContext, items: list[str]) -> None:
    ctx.settings.phrases = items
    ctx.schedule_save()


def keep(ctx: AppContext, text: str) -> bool:
    items, added = phrases.add(ctx.settings.phrases, text)
    if added:
        _store(ctx, items)
    ctx.flash(tr("已存为常用语") if added
              else tr("已经存过了，或者满 {n} 条了", n=phrases.LIMIT))
    return added


def forget(ctx: AppContext, text: str) -> None:
    _store(ctx, phrases.remove(ctx.settings.phrases, text))


def build(ctx: AppContext, parent: QWidget, draft: str = "") -> QMenu:
    """`draft` 是打字框里正打着的字：可以直接存下来。"""
    menu = QMenu(parent)
    saved = phrases.clean(ctx.settings.phrases)
    for number, text in enumerate(saved, 1):
        action = menu.addAction(f"{number}  {short(text)}")
        action.triggered.connect(partial(_said, ctx, text))
    if saved:
        menu.addSeparator()
    draft = draft.strip()
    if draft and draft not in saved:
        menu.addAction(tr("把框里的字存为常用语")).triggered.connect(partial(_kept, ctx, draft))
    fresh = [text for text in map(tr, SUGGESTED) if text not in saved]
    if fresh and len(saved) < phrases.LIMIT:
        # 一条都没存时直接摊开，省得点两层
        target = menu.addMenu(tr("从现成的里挑")) if saved else menu
        if not saved:
            target.addAction(tr("点一句存为常用语")).setEnabled(False)       # 当标题用
        for text in fresh:
            target.addAction(short(text, 40)).triggered.connect(partial(_kept, ctx, text))
    if saved:
        gone = menu.addMenu(tr("删除"))
        for text in saved:
            gone.addAction(short(text)).triggered.connect(partial(_forgot, ctx, text))
    menu.aboutToHide.connect(menu.deleteLater)          # 不用 exec()：VR 里会停住画面
    return menu


def _said(ctx: AppContext, text: str, _checked: bool = False) -> None:
    say(ctx, text)


def _kept(ctx: AppContext, text: str, _checked: bool = False) -> None:
    keep(ctx, text)


def _forgot(ctx: AppContext, text: str, _checked: bool = False) -> None:
    forget(ctx, text)
