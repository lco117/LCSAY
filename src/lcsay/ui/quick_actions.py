"""设置搜索（Ctrl+K）里能直接执行的操作：开始说话、切场景、清空气泡……

和热键、托盘菜单发的是同一批事件，行为不会两样。设了热键的把键位写在右边，顺便记住它。
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtWidgets import QWidget

from .. import phrases
from ..engine import PHASE_RECORDING
from ..explain import can_ask
from ..hotkey import format_hotkey
from ..i18n import current_language, tr
from ..langguess import matches
from ..ui_common import button_label
from . import phrase_menu
from .context import AppContext
from .widgets.finder import Entry


def _recording(ctx: AppContext) -> bool:
    try:
        return ctx.engine is not None and ctx.engine.phase == PHASE_RECORDING
    except Exception:                           # noqa: BLE001
        return False


def _recap(ctx: AppContext) -> None:
    from .dialogs.recap import show_recap  # 点了才用到，别拖慢启动

    show_recap(ctx)


def _news(ctx: AppContext) -> None:
    from .dialogs.news import show_news

    show_news(ctx)


def _subtitle_video(ctx: AppContext) -> None:
    from .history.video_card import ask_video

    if isinstance(ctx.host, QWidget):
        ask_video(ctx, ctx.host.window())


def _last_said(ctx: AppContext) -> tuple[str, str] | None:
    """最近一句我说的话和它的译文。"""
    for item in reversed(getattr(ctx.engine, "recent", None) or []):
        if item.get("channel", "mic") == "mic" and item.get("dst"):
            return str(item.get("src") or ""), str(item["dst"])
    return None


def _last_heard(ctx: AppContext) -> tuple[str, str] | None:
    """对方最近说的一句外语和它的译文。"""
    for item in reversed(getattr(ctx.engine, "recent", None) or []):
        src, dst = str(item.get("src") or ""), str(item.get("dst") or "")
        if item.get("channel") == "speaker" and dst and not matches(src, current_language()):
            return src, dst
    return None


def _explain_last(ctx: AppContext, src: str, dst: str) -> None:
    from .dialogs.ask_card import show_explain

    show_explain(ctx, src, dst)


def _check_last(ctx: AppContext, src: str, dst: str) -> None:
    from .dialogs.ask_card import show_back

    show_back(ctx, src, dst)


def quick_actions(ctx: AppContext) -> list[Entry]:
    """现在能做的操作。文案跟着状态走（在录音就是「结束」），所以每次打开都重新列。"""
    s = ctx.settings
    found: list[Entry] = []

    def add(title: str, icon: str, run: Callable[[], object], extra: str = "",
            hotkey: str = "") -> None:
        spec = (getattr(s, hotkey, "") or "") if hotkey else ""
        listening = ctx.hotkeys is not None and hotkey in ctx.hotkeys.listeners
        path = tr("操作") + (f" · {format_hotkey(spec)}" if spec and listening else "")
        found.append(Entry(title, "", icon, path, extra, run=run))

    def post(event: str) -> Callable[[], object]:
        return partial(ctx.bridge.post, event, {})

    add(button_label(_recording(ctx)), "mic", post("toggle"), tr("开始 / 结束说话"), "hotkey")
    add(tr("打字说话"), "pencil", post("quick_input"), "", "type_hotkey")
    for text in phrases.clean(s.phrases):
        add(tr("发常用语：{phrase}", phrase=text[:40]), "star",
            partial(phrase_menu.say, ctx, text), tr("常用语"))
    add(tr("重发上一句气泡"), "refresh", post("repeat_bubble"))
    add(tr("修正气泡内容"), "pencil", post("edit_bubble"), "", "edit_hotkey")
    said = _last_said(ctx)
    if said:
        add(tr("看看刚才那句翻得对不对"), "refresh", partial(_check_last, ctx, *said),
            tr("把译文再翻回来"))
    heard = _last_heard(ctx) if can_ask(s) else None
    if heard:
        add(tr("讲解对方刚说的那句"), "translate", partial(_explain_last, ctx, *heard),
            tr("讲解这句"))
    add(tr("清空聊天气泡"), "eraser", post("clear_chatbox"))
    listening = ctx.speaker is not None and ctx.speaker.active()
    add(tr("停止扬声器通道") if listening else tr("打开扬声器通道"), "speaker",
        post("toggle_speaker"), tr("开关扬声器通道"), "speaker_hotkey")
    add(tr("关闭同声传译") if s.tts_enabled else tr("打开同声传译"), "interpret",
        post("tts_toggle"), tr("开关同声传译"), "tts_toggle_hotkey")
    if s.tts_enabled:
        add(tr("停止朗读"), "pause", post("tts_stop"), "", "tts_stop_hotkey")
    if s.speaker_view == "subtitle" and s.speaker_pin:
        add(tr("再看一眼刚才的字幕"), "history", post("subtitle_recall"), "", "recall_hotkey")
    add(tr("框选翻译画面文字"), "ocr", post("pick_ocr_region"), "", "ocr_hotkey")
    if s.soundpad_items:
        add(tr("停止所有音效"), "pause", post("sound_stop"), "", "sound_stop_hotkey")
    if ctx.scenes is not None:
        for scene in ctx.scenes.items:
            if scene["id"] != s.scene_current or ctx.scenes.modified:
                add(tr("切到场景「{name}」", name=scene["name"]), "play",
                    partial(ctx.scenes.switch, scene["id"]), tr("场景"))
    add(tr("这次更新多了什么"), "star", partial(_news, ctx), tr("更新内容"))
    add(tr("给录像配字幕"), "history", partial(_subtitle_video, ctx), f"srt {tr('录像')}")
    dark = ctx.tokens.is_dark
    add(tr("换成浅色界面") if dark else tr("换成深色界面"), "sun" if dark else "moon",
        ctx.cycle_theme, f"{tr('深色')} {tr('浅色')}")
    add(tr("把聊天统计做成一张图"), "stats", partial(_recap, ctx), tr("做成图片"))
    return found
