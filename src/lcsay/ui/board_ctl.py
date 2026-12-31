"""气泡看板的运行：定时排出当前这一页，聊天框空闲时发出去。"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer

from .. import board, chunking
from ..board_sources import BoardSources, players_for
from ..i18n import tr
from ..settings import LANG_LABELS
from .context import AppContext

TICK_MS = 1000
WEEKDAYS = ("周日", "周一", "周二", "周三", "周四", "周五", "周六")


class BoardController(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.sources = BoardSources()
        self._started = time.monotonic()
        self._since = self._started
        self._active = ""               # 正在显示的看板 id
        self._shown = ""                # 聊天框里现在是看板的哪串字；空 = 不是看板
        self._sent_at = 0.0
        self._timers: dict[tuple[str, str], float] = {}     # (哪套看板, "20m") -> 从什么时候开始数
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self.tick)
        self._timer.start()

    @property
    def current(self) -> dict | None:
        """选中的那套；场景里记着的那套已经删了就用第一套。"""
        s = self.ctx.settings
        return board.find(s.boards, s.board_current) or (s.boards[0] if s.boards else None)

    def ensure_board(self) -> None:
        """打开看板而一套都没有：建一套带示例内容的。"""
        s = self.ctx.settings
        if not s.boards:
            item = board.create(tr("挂机"), [[tr("正在挂机，有事请留言~"),
                                              "{time} · " + tr("已挂 {t}", t="{afk}")]])
            s.boards = [item]
            s.board_current = item["id"]
            self.ctx.save_now()

    def set_enabled(self, on: bool) -> None:
        """首页按钮：开关看板。"""
        self.ctx.settings.board_enabled = on
        if on:
            self.ensure_board()
        self.ctx.settings_changed.emit("board_enabled")
        self.ctx.save_now()
        self.tick()

    # ---------- 值 ----------
    def _countdowns(self, now: float) -> dict[str, object]:
        """倒数一段时间的那些还剩多久：第一次出现时开始数，看板关掉、换一套或改了时间就重数。"""
        s = self.ctx.settings
        wanted = {("", key) for key in board.timers([s.bubble_template])}
        item = self.current if s.board_enabled else None
        if item is not None:
            wanted |= {(item["id"], key)
                       for key in board.timers(line for page in item["pages"] for line in page)}
        self._timers = {key: self._timers.get(key, now) for key in wanted}
        # 看板的排在后面：气泡模板和看板写了同样的时间时，以看板为准
        return {"countdown:" + key: board.countdown(key, 0.0, now - start)
                for (_owner, key), start in sorted(self._timers.items())}

    def _follow_player(self) -> None:
        plugins = getattr(self.ctx.engine, "plugins", None)
        self.sources.players = (plugins.players() if plugins is not None
                                else players_for(self.ctx.settings.board_player))

    def values(self) -> dict[str, object]:
        s = self.ctx.settings
        now = time.monotonic()
        self._follow_player()
        found = self.sources.values()
        found.update(time=time.strftime("%H:%M"), date=time.strftime("%m-%d"),
                     date_full=time.strftime("%Y-%m-%d"), year=time.strftime("%Y"),
                     month=str(int(time.strftime("%m"))), day=str(int(time.strftime("%d"))),
                     weekday=tr(WEEKDAYS[int(time.strftime("%w"))]),
                     hour=time.strftime("%H"), minute=time.strftime("%M"),
                     second=time.strftime("%S"), time12=time.strftime("%I:%M %p"),
                     afk=board.duration(now - self._since) if self._active else board.duration(0),
                     uptime=board.duration(now - self._started),
                     my_lang=tr(LANG_LABELS.get(s.source_lang, "")),
                     to_lang=tr(LANG_LABELS.get(s.target_lang, "")))
        found.update(self._countdowns(now))
        engine = self.ctx.engine
        if engine is not None:
            plugins = getattr(engine, "plugins", None)
            if plugins is not None:
                found.update(plugins.board_values({
                    "song": found.get("song", ""), "artist": found.get("artist", ""),
                    "seconds": found.get("song_seconds")}))
            room = engine.journal.roster.room()
            if room.world:
                found.update(world=room.world, players=str(len(room.players) + 1))
            today = engine.stats.daily.get(time.strftime("%Y-%m-%d")) or {}
            found["said_today"] = str(today.get("sentences", 0))
        return found

    def preview(self, item: dict, page: int) -> str:
        pages = item["pages"]
        return board.render(pages[min(page, len(pages) - 1)], self.values(),
                            item["bar"], item["divider"])

    def usage(self, item: dict, page: int) -> tuple[int, int]:
        pages = item["pages"]
        return board.usage(pages[min(page, len(pages) - 1)], self.values(),
                           item["bar"], item["divider"])

    # ---------- 发送 ----------
    def feed_bubble(self) -> None:
        """气泡模板里用了看板变量（{time} {song} …）：把当下的值交给排版那边。"""
        tokens = chunking.extra_tokens(self.ctx.settings.bubble_template)
        chunking.set_extras(self.bubble_values(tokens) if tokens else {})

    def bubble_values(self, tokens: list[str]) -> dict[str, str]:
        """这些占位符现在各是什么；取不到的是空串，不认识的不给。"""
        values = self.values()
        found: dict[str, str] = {}
        for token in tokens:
            text = board.render([token], values)
            if text != token:                       # 不认识的占位符原样留着
                found[token[1:-1]] = "" if text == board.MISSING else text
        return found

    def tick(self) -> None:
        self.feed_bubble()
        if self._timers and not self.ctx.settings.board_enabled:
            self._countdowns(time.monotonic())      # 看板关了：它的倒计时作废，再打开从头数
        engine = self.ctx.engine
        s = self.ctx.settings
        item = self.current if s.board_enabled and s.osc_enabled and s.osc_board else None
        if engine is None or item is None or self.ctx.closing:
            self.stop()
            return
        now = time.monotonic()
        if item["id"] != self._active:
            self._active, self._since = item["id"], now
        self.sources.values()                       # 翻译占着聊天框时也要一直看着歌，进度才对得上
        page = board.page_at(item, now - self._since)
        text = self.preview(item, page)
        engine.board_above = text if s.board_keep else ""
        if not engine.board_ready(float(s.board_resume_s)):
            self._shown = ""                        # 翻译占着聊天框
            if (s.board_keep and now - self._sent_at >= float(s.board_refresh_s)
                    and engine.refresh_above()):
                self._sent_at = now
            return
        if not text:
            self._clear()
            return
        waited = now - self._sent_at
        refresh = float(s.board_refresh_s)
        keepalive = max(refresh, float(s.board_keepalive_s))   # 重发不会比换内容还勤
        changed = text != self._shown and (not self._shown or waited >= refresh)
        if (changed or waited >= keepalive) and engine.show_board(text):
            self._shown, self._sent_at = text, now

    def stop(self) -> None:
        """看板关了（或要退出）：聊天框里还是看板就清掉，是翻译就别动。"""
        self._active = ""
        if self.ctx.engine is not None:
            self.ctx.engine.board_above = ""
        self._clear()

    def _clear(self) -> None:
        if self._shown and self.ctx.engine is not None:
            self.ctx.engine.clear_board()
        self._shown = ""
