"""屏幕字幕：挑哪几句、停多久、接手聊天窗口、VR 画面。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QToolButton

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.subtitle import APPEND_EVENT, SubtitleController, SubtitleStore, hold_for
from lcsay.ui.subtitle_motion import SubtitleMotion
from lcsay.ui.subtitle_paint import Entry, SubtitleStyle, _blocks, _unfinished, height_for
from lcsay.ui.vr.speaker import VrSpeakerPanel


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class Speaker:
    """扬声器控制器里用到的那几样。"""

    class Signal:
        def connect(self, _slot):
            pass

        disconnect = connect

    pin_requested = listening_changed = Signal()
    on = True

    def active(self):
        return self.on


class Router:
    def __init__(self):
        self.sinks: list = []

    def register(self, _channel, sink):
        self.sinks.append(sink)

    def unregister(self, _channel, sink):
        self.sinks.remove(sink)


class Engine:
    def __init__(self):
        self.router = Router()


@pytest.fixture()
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    made = AppContext(Settings(ui_lang="zh", speaker_view="subtitle", speaker_pin=True))
    made.engine, made.speaker = Engine(), Speaker()
    yield made
    set_language(previous)


def say(store, src, dst=""):
    store.feed.add_source(src)
    if dst:
        store.feed.set_translation(dst, {"src": src})


def test_store_shows_latest_lines_and_lets_them_expire():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one", "一")
    say(store, "two", "二")
    say(store, "three", "三")
    assert [e.text for e in store.entries(False, 2, 6)] == ["二", "三"]
    assert store.entries(True, 1, 6) == [Entry("三", "three")]
    clock.now += 7
    assert store.entries(False, 2, 6) == []


def test_recalled_lines_come_back_for_a_while():
    clock = Clock()
    store = SubtitleStore(clock)
    assert not store.recall()                                 # 还没有人说过话
    for number in range(8):
        say(store, f"line {number}", f"第 {number} 句")
    clock.now += 60
    assert store.entries(True, 2, 6) == []

    assert store.recall()
    back = store.entries(True, 2, 6)
    assert [e.text for e in back] == [f"第 {n} 句" for n in range(3, 8)]
    assert all(e.time for e in back)                          # 带时间，和新说的分得开
    say(store, "new", "新的")
    shown = store.entries(True, 2, 6)
    assert [e.text for e in shown][-2:] == ["第 7 句", "新的"] and shown[-1].time == ""

    clock.now += 21
    assert store.entries(True, 2, 6) == [] and not store.recalling


def test_recall_again_puts_them_away_and_keeps_what_is_current():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "old", "旧的")
    clock.now += 60
    store.entries(True, 3, 6)
    say(store, "now", "现在")
    assert store.recall() and len(store.entries(True, 3, 6)) == 2
    assert store.recall()
    assert [e.text for e in store.entries(True, 3, 6)] == ["现在"]


def test_recall_works_after_listening_stopped():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "hello", "你好")
    clock.now += 60
    assert store.recall()
    assert [e.text for e in store.entries(True, 3, 6, notes_only=True)] == ["你好"]
    store.clear()
    assert not store.recalling


def test_translation_only_waits_before_falling_back_to_the_source():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "hello")
    assert store.entries(False, 2, 30) == []                  # 先等译文
    clock.now += 5
    assert [e.text for e in store.entries(False, 2, 30)] == ["hello"]
    store.feed.set_translation("你好", {"src": "hello"})
    assert [e.text for e in store.entries(False, 2, 30)] == ["你好"]


def test_source_only_never_shows_the_translation_nor_waits_for_it():
    clock = Clock()
    store = SubtitleStore(clock)

    def shown():
        return [(e.text, e.extra) for e in store.entries(True, 3, 6, show_translation=False)]

    say(store, "hello")
    assert shown() == [("hello", "")]
    clock.now += 4
    store.feed.set_translation("你好", {"src": "hello"})
    assert shown() == [("hello", "")]
    clock.now += 3                                  # 从说完开始算，译文来了不重新计时
    assert shown() == []


def lines_of(store):
    """双语显示时每一句的 (大字, 小字, 大字那一行是不是空着等译文)。"""
    return [(e.text, e.extra, e.waiting) for e in store.entries(True, 3, 6)]


def test_source_stays_small_until_the_translation_arrives():
    """刚说完、译文还没回来时原文不能画成大字：会被当成译文，译文一到又从一行跳成两行。"""
    store = SubtitleStore(Clock())
    store.feed.update_caption("好像是", "十三岁")
    assert lines_of(store) == [("", "好像是", True)]
    store.feed.finish_caption("好像是十三岁的小孩。")
    assert lines_of(store) == [("", "好像是十三岁的小孩。", True)]
    store.feed.set_translation("It was a 13-year-old.", {"src": "好像是十三岁的小孩。"})
    assert lines_of(store) == [("It was a 13-year-old.", "好像是十三岁的小孩。", False)]


def test_a_translation_that_repeats_the_source_is_still_shown():
    """对方说的本来就是目标语言，译文和原文一样：也得写出来，否则看着像一直没翻好。"""
    store = SubtitleStore(Clock())
    say(store, "什么瓜？说来听听。", "什么瓜？说来听听。")
    assert lines_of(store) == [("什么瓜？说来听听。", "什么瓜？说来听听。", False)]


def test_a_failed_translation_stops_waiting_and_leaves_the_small_source():
    store = SubtitleStore(Clock())
    say(store, "hello")
    assert lines_of(store) == [("", "hello", True)]
    store.feed.set_translation("hello", {"src": "hello", "untranslated": True})
    assert lines_of(store) == [("", "hello", False)]


def test_the_clock_starts_with_the_whole_translation_not_the_draft():
    """停留时间从整句的译文出来才开始算：半句译文、说完都不算。"""
    clock = Clock()
    store = SubtitleStore(clock)
    store.feed.update_caption("什么瓜", "")
    store.feed.draft_translation("What gossip")
    clock.now += 5
    store.feed.finish_caption("什么瓜？说来听听。")
    clock.now += 5                                  # 译文回来得慢，这一句也得等着
    assert lines_of(store) == [("What gossip", "什么瓜？说来听听。", True)]
    store.feed.set_translation("什么瓜？说来听听。", {"src": "什么瓜？说来听听。"})
    clock.now += 5.9
    assert lines_of(store) == [("什么瓜？说来听听。", "什么瓜？说来听听。", False)]
    clock.now += 0.2
    assert lines_of(store) == []


def big_line(store):
    """第一句画出来的最后一行：(文字, 其中画成淡色的部分)。"""
    text, _font, _color, split = _blocks(store.entries(True, 3, 6), 600,
                                         SubtitleStyle())[0].rows[-1]
    return text, text[split:]


def test_the_dots_stay_after_a_draft_until_the_whole_translation(qtbot):
    """边听边翻：半句译文后面一直挂着点，整句的译文到了、或者确定翻不出来才去掉。"""
    store = SubtitleStore(Clock())
    store.feed.update_caption("什么瓜", "说来")
    assert lines_of(store) == [("", "什么瓜", True)]
    for draft in ("What", "What gossip."):
        store.feed.draft_translation(draft)
        assert lines_of(store) == [(draft, "什么瓜", True)]
    assert big_line(store) == ("What gossip…", "…")             # 半句末尾的句号换成淡色的点
    store.feed.finish_caption("什么瓜？说来听听。")
    assert lines_of(store) == [("What gossip.", "什么瓜？说来听听。", True)]
    store.feed.set_translation("What gossip? Do tell.", {"src": "什么瓜？说来听听。"})
    assert lines_of(store) == [("What gossip? Do tell.", "什么瓜？说来听听。", False)]
    assert big_line(store) == ("What gossip? Do tell.", "")
    store.feed.update_caption("然后呢", "")
    store.feed.draft_translation("And then")
    store.feed.finish_caption("然后呢？")
    store.feed.set_translation("然后呢？", {"src": "然后呢？", "untranslated": True})
    assert lines_of(store)[1:] == [("", "然后呢？", False)]


def test_translation_without_a_source_line_is_still_large():
    store = SubtitleStore(Clock())
    store.feed.set_translation("你好", {"src": "hello"})
    assert lines_of(store) == [("你好", "", False)]


def test_the_block_does_not_grow_when_the_translation_arrives(qtbot):
    before = [Entry("", "谁呀？谁呀？", key=1, waiting=True)]
    after = [Entry("谁呀？谁呀？", "谁呀？谁呀？", key=1)]
    assert height_for(before, 600, SubtitleStyle()) == height_for(after, 600, SubtitleStyle())
    alone = [Entry("", "谁呀？谁呀？", key=1)]
    assert height_for(alone, 600, SubtitleStyle()) < height_for(before, 600, SubtitleStyle())


def test_long_text_wraps_taller(qtbot):
    short = height_for([Entry("短")], 600, SubtitleStyle())
    assert height_for([Entry("很长的一句话" * 20)], 600, SubtitleStyle()) > short


def texts(store, lines=3, hold=6):
    return [e.text for e in store.entries(False, lines, hold)]


def test_hold_starts_when_the_translation_arrives_and_lines_leave_in_order():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one")
    say(store, "two", "二")
    clock.now += 10
    assert texts(store) == ["one", "二"]          # 第一句还在等译文，第二句不能先走
    store.feed.set_translation("一", {"src": "one"})
    clock.now += 5
    assert texts(store) == ["一", "二"]           # 从译文出来才开始算
    clock.now += 2
    assert texts(store) == []


def test_a_translation_that_never_comes_does_not_block_forever():
    clock = Clock()
    store = SubtitleStore(clock)
    say(store, "one")
    say(store, "two", "二")
    clock.now += 27
    assert texts(store) == []


def test_longer_sentences_stay_longer():
    assert hold_for("好的", 6) == 6
    assert 6 < hold_for("很长的一句话" * 5, 6) <= 18
    assert hold_for("很长的一句话" * 50, 6) == 18


def test_full_screen_pushes_out_the_oldest():
    store = SubtitleStore(Clock())
    for n in range(17):
        say(store, f"s{n}", f"d{n}")
    assert texts(store, 3) == ["d14", "d15", "d16"]
    assert len(texts(store, 15)) == 15


def test_preview_shows_sample_lines_even_when_not_listening(ctx):
    ctx.speaker.on = False
    ctx.settings.speaker_pin = False
    control = SubtitleController(ctx)
    assert control.window is None
    ctx.settings.subtitle_lines = 5
    ctx.set_speaker_preview(True)
    assert control.window.isVisible() and len(control.window.entries) == 5
    ctx.set_speaker_preview(False)
    assert control.window is None
    control.close()


def test_upgrade_switches_everyone_to_subtitles_once():
    old = Settings.from_dict({"config_version": 6, "speaker_view": "window", "subtitle_lines": 2,
                              "subtitle_locked": True, "partial_translate": True})
    assert (old.speaker_view, old.subtitle_lines, old.subtitle_locked) == ("subtitle", 3, True)
    assert old.speaker_partial_translate
    chosen = Settings.from_dict({"config_version": 7, "speaker_view": "window"})
    assert chosen.speaker_view == "window"


def test_new_subtitle_style_only_replaces_untouched_defaults():
    def look(s):
        return (s.subtitle_font_size, s.subtitle_show_source, s.speaker_show_name,
                s.subtitle_locked)

    old = {"config_version": 7, "subtitle_font_size": 28, "subtitle_show_source": False,
           "speaker_show_name": True, "subtitle_locked": False}
    assert look(Settings.from_dict(old)) == (18, True, True, True) == look(Settings())
    mine = Settings.from_dict({**old, "subtitle_font_size": 32})
    assert look(mine) == (32, False, True, False)
    quiet = Settings.from_dict({**old, "speaker_show_name": False})
    assert look(quiet) == (28, False, True, False)      # 样式不动，只有「显示说话人」给所有人打开


def test_controller_draws_click_through_window_only_while_there_is_something(ctx):
    clock = Clock()
    ctx.settings.subtitle_locked = True
    control = SubtitleController(ctx, clock=clock)
    assert len(ctx.engine.router.sinks) == 1
    assert control.window.isVisible()                          # 刚开始听：先亮一下占位
    clock.now += 10
    control.refresh()
    assert not control.window.isVisible()
    ctx.bridge.engine_event.emit("speaker_source", {"text": "hello"})
    ctx.bridge.engine_event.emit(APPEND_EVENT, {"text": "你好", "meta": {"src": "hello"}})
    assert control.window.isVisible() and control.window.entries[0].text == "你好"
    assert control.window.windowFlags() & Qt.WindowType.WindowTransparentForInput
    clock.now += 100
    control.refresh()
    assert not control.window.isVisible()
    ctx.settings.speaker_view = "window"
    control.sync()
    assert control.window is None and not ctx.engine.router.sinks
    control.close()


def test_window_is_wiped_before_it_hides(qtbot):
    """系统留着窗口最后一帧：不擦干净就藏，再显示时会先闪一下旧的几行（样式预览那三行）。"""
    from PySide6.QtCore import QPoint

    from lcsay.ui.subtitle import SubtitleWindow, preview_entries

    window = SubtitleWindow(QPoint(400, 400), True)
    qtbot.addWidget(window)
    window.render_entries(preview_entries(3, True, False), SubtitleStyle(), 70)
    assert len(window.motion.shown()) == 3
    drawn: list[int] = []
    window.repaint = lambda *_a: drawn.append(len(window.motion.shown()))
    window.vanish()
    assert drawn == [0] and not window.isVisible()     # 先画成空的，再藏


def test_unlocked_window_takes_the_mouse_and_remembers_where_it_was_put(ctx):
    ctx.settings.subtitle_locked = False
    control = SubtitleController(ctx)
    window = control.window
    assert window is not None and window.isVisible()
    assert not window.windowFlags() & Qt.WindowType.WindowTransparentForInput
    control._moved(control.default_anchor())
    assert ctx.settings.subtitle_placed and control.anchor() == control.default_anchor()
    control.reset_position()
    assert not ctx.settings.subtitle_placed
    control.close()


def test_the_follow_button_keeps_subtitles_in_place(ctx, monkeypatch):
    """工具条上的按钮：关掉后字幕回到原位，不再按声音摆；再点一下又跟着走。"""
    s = ctx.settings
    s.speaker_view, s.speaker_pin, s.subtitle_locked, s.spatial_mark = "subtitle", True, False, True
    monkeypatch.setattr(SubtitleController, "listening", property(lambda _self: True))
    changed = []
    ctx.settings_changed.connect(changed.append)
    control = SubtitleController(ctx)
    try:
        control.store.feed.update_caption("你好", "")
        control.store.feed.set_spatial(-0.5, "near")
        control.refresh()
        assert control.window.spread and control.window.entries[-1].place < -0.8
        assert control.window.toolbar.findChild(QToolButton, "follow") is not None
        control._do("follow")
        assert not s.spatial_mark and changed == ["spatial_mark"]
        assert not control.window.spread and control.window.entries[-1].place is None
        control._do("follow")
        assert s.spatial_mark and control.window.spread
    finally:
        control.close()


def test_vr_panel_uses_the_subtitle_style(ctx):
    ctx.settings.vr_speaker_mode = "head"
    clock = Clock()
    panel = VrSpeakerPanel(ctx, lambda *_a: None, clock=clock)
    panel.apply()
    assert panel.board is not None and panel.window is None
    assert panel.width > ctx.settings.vr_speaker_width
    ctx.bridge.engine_event.emit("speaker_source", {"text": "hello"})
    panel.board.feed.set_translation("你好", {"src": "hello"})
    panel._update_entries(False)
    image = panel.image()
    assert any(image.pixelColor(x, image.height() - 30).alpha() for x in range(image.width()))
    # 只传有字幕的那一块（激光按整张图判定）：短短一句远小于整张画布，且位置跟着挪到底部
    assert panel.shown_width < panel.width / 2
    assert image.height() < panel._canvas_height()          # 画布逻辑高 × 2 倍图，一句远不到一半
    right, up, _ = panel._crop
    assert right == pytest.approx(0, abs=0.01) and up < 0
    ctx.settings.speaker_view = "window"
    panel.apply()
    assert panel.board is None and panel.window is not None
    panel.close()


def test_live_caption_keeps_the_guess_apart_from_the_confirmed_text():
    """和悬浮栏一样：确定的部分和还在猜的部分分开存，猜的接在后面画淡色，定稿后清掉。"""
    store = SubtitleStore(Clock())
    store.feed.update_caption("今天天气不错，", "我们走")
    row = store.feed.rows[0]
    assert (row.src, row.guess, row.kind) == ("今天天气不错，", "我们走", "live")
    store.feed.update_caption("今天天气不错，", "我们走吧")        # 猜的在变：要刷新
    assert row.guess == "我们走吧"
    entry = store.entries(show_source=True, lines=3, hold_s=6.0)[-1]
    # 还没有译文时原文按「原文」的样子画（extra：小、淡色），译文来了再出大字
    assert (entry.text, entry.extra, entry.guess, entry.guess_of) == (
        "", "今天天气不错，", "我们走吧", "extra")
    store.feed.update_caption("", "还没定的")                       # 一个字都没定：整行是猜的
    entry = store.entries(show_source=True, lines=3, hold_s=6.0)[-1]
    assert (entry.text, entry.extra, entry.guess) == ("", "", "还没定的")
    store.feed.update_caption("今天天气不错，", "")
    store.feed.finish_caption("今天天气不错，我们走吧")
    assert store.feed.rows[0].guess == "" and store.feed.rows[0].kind == "normal"


def test_guess_is_painted_faded_after_the_confirmed_text(qtbot):
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui.subtitle_paint import _blocks, paint

    style = SubtitleStyle(size=24, background="clear", outline=0)
    plain = [Entry("hello world", guess="")]
    guessed = [Entry("hello ", guess="world", guess_of="text")]
    a, b = _blocks(plain, 600, style)[0], _blocks(guessed, 600, style)[0]
    assert [r[0] for r in a.rows] == [r[0] for r in b.rows] == ["hello world"]
    assert a.rows[0][3] >= len("hello world") and b.rows[0][3] == len("hello ")
    image = QImage(600, 120, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    assert paint(painter, guessed, 600, 110, style)           # 画得出来、有位置
    painter.end()


def _window(qtbot):
    from PySide6.QtCore import QPoint

    from lcsay.ui.subtitle import SubtitleWindow

    win = SubtitleWindow(QPoint(800, 900), locked=True)
    qtbot.addWidget(win)
    return win


def test_top_line_leaving_does_not_move_the_lines_below(qtbot):
    """最上面一句走了：下面的句子一像素都不许动，窗口尺寸也不变（改窗口尺寸会让画面跳）。"""
    win = _window(qtbot)
    style = SubtitleStyle(size=24)
    a, b, c = (Entry(t, key=i, live=False) for i, t in enumerate(("第一句", "第二句", "第三句"), 1))
    win.render_entries([a, b, c], style, 70)
    before = {blk.key: (rect.top() + win.y()) for blk, rect in zip(
        [t[0] for t in win.motion.targets], win.shown_rects(), strict=True)}
    geometry = win.geometry()
    win.render_entries([b, c], style, 70)
    qtbot.wait(150)
    after = {blk.key: (rect.top() + win.y()) for blk, rect in zip(
        [t[0] for t in win.motion.targets], win.shown_rects(), strict=True)}
    assert win.geometry() == geometry
    assert after[2] == before[2] and after[3] == before[3]


def test_a_new_line_waits_for_the_old_one_to_move_away(qtbot):
    """新的一句直接画在上一句还没让开的地方，两句字会叠成一团。"""
    motion, style = SubtitleMotion(), SubtitleStyle(size=24)
    first, second = Entry("第一句", key=1), Entry("第二句", key=2, live=True)
    motion.retarget([first], 600, 300, style)
    assert [alpha for _b, _r, alpha in motion.drawn()] == [1.0]      # 前面没有别的句子：直接显示
    motion.retarget([first, second], 600, 300, style)
    seen = []
    for _ in range(80):
        (_a, old, _x), (_b, new, alpha) = motion.drawn()
        assert alpha < 0.3 or old.intersected(new).height() < new.height() / 2
        seen.append(alpha)
        motion.step(0.016)
    assert seen == sorted(seen) and seen[0] == 0 and seen[-1] == 1.0
    assert not motion.moving()


def test_a_line_that_leaves_fades_instead_of_vanishing(qtbot):
    motion, style = SubtitleMotion(), SubtitleStyle(size=24)
    lines = [Entry(f"第{n}句", key=n) for n in range(1, 5)]
    motion.retarget(lines[:3], 600, 300, style)
    motion.retarget(lines[1:], 600, 300, style)
    assert [b.key for b, _r in motion.shown()] == [2, 3, 4]          # 位置计算里已经没有它了
    ghost = [(r.bottom(), a) for b, r, a in motion.drawn() if b.key == 1]
    assert ghost and ghost[0][1] == 1.0 and motion.moving()
    motion.step(0.03)
    block, rect, alpha = motion.drawn()[0]
    assert block.key == 1 and 0 < alpha < 1
    assert rect.bottom() <= motion.drawn()[1][1].top()               # 被顶上去，不和下面的字叠
    for _ in range(80):
        motion.step(0.016)
    assert [b.key for b, _r, _a in motion.drawn()] == [2, 3, 4] and not motion.moving()
    motion.retarget([], 600, 300, style)                             # 整块收起来：什么都不留
    assert motion.drawn() == [] and not motion.moving()


def test_a_slow_first_frame_does_not_turn_the_slide_into_a_jump(qtbot):
    """换了内容的第一帧要重画描边的字，常要几十毫秒；全算进下一步，一步就跨过去大半。"""
    motion, style = SubtitleMotion(), SubtitleStyle(size=24)
    a, b = Entry("第一句", key=1), Entry("第二句", key=2)
    motion.retarget([a], 600, 300, style)
    start = motion.shown()[0][1].top()
    motion.retarget([a, b], 600, 300, style)
    motion.step(0.5)
    moved = start - motion.shown()[0][1].top()
    assert 0 < moved < 0.4 * (start - motion.targets[0][1].top())


def test_half_translation_loses_its_made_up_ending():
    for raw, clean in (("你好。”", "你好"), ("他说：“好”", "他说：“好”"), ("就是……", "就是"),
                       ('so."', "so"), ("“啊”。", "“啊”"), ("。", "")):
        assert _unfinished(raw) == clean


def test_a_line_that_grows_pushes_the_others_up_smoothly(qtbot):
    win = _window(qtbot)
    style = SubtitleStyle(size=24)
    old = Entry("上一句", key=1)
    short, long = Entry("短", key=2, live=True), Entry("很长的一句话" * 30, key=2, live=True)
    win.render_entries([old, short], style, 40)
    start = win.shown_rects()[0].top() + win.y()
    win.render_entries([old, long], style, 40)
    now = win.shown_rects()[0].top() + win.y()
    assert now == start                                 # 这一帧还没动：不是一下子跳过去
    qtbot.waitUntil(lambda: not win._anim.isActive(), timeout=3000)
    end = win.shown_rects()[0].top() + win.y()
    assert end < start - 5                              # 最后确实被推上去了


def test_live_line_never_gets_shorter_while_still_live(qtbot):
    win = _window(qtbot)
    style = SubtitleStyle(size=24)
    win.render_entries([Entry("很长的一句话" * 30, key=7, live=True)], style, 40)
    tall = win.motion.targets[0][0].tall
    win.render_entries([Entry("短", key=7, live=True)], style, 40)
    assert win.motion.targets[0][0].tall == tall              # 猜的字缩短了，高度不缩
    win.render_entries([Entry("短", key=7, live=False)], style, 40)
    assert win.motion.targets[0][0].tall < tall               # 定稿后才放开


def test_window_size_never_changes_as_lines_come_and_go(qtbot):
    """下一条字幕出现时窗口不能改尺寸：改尺寸那一帧系统会拿旧画面顶上，整块字幕就上下跳一下。"""
    win = _window(qtbot)
    style = SubtitleStyle(size=24)
    a, b, c = Entry("第一句", key=1), Entry("第二句" * 20, key=2), Entry("第三句", key=3)
    win.render_entries([a], style, 70)
    geometry = win.geometry()
    for entries in ([a, b], [a, b, c], [b, c], [c], [a, b, c]):
        win.render_entries(entries, style, 70)
        qtbot.wait(50)
        assert win.geometry() == geometry


def test_vr_subtitle_slides_and_keeps_its_crop_when_the_top_line_leaves(ctx):
    """VR 里和桌面字幕一样：上面那句走了，下面的字不动；画面范围也不立刻缩（一缩整块要重摆）。"""
    ctx.settings.vr_speaker_mode = "head"
    clock = Clock()
    panel = VrSpeakerPanel(ctx, lambda *_a: None, clock=clock)
    panel.apply()
    a, b = Entry("第一句", key=1), Entry("第二句", key=2)
    panel._entries = [a, b]
    panel._retarget()
    panel.image()
    crop, tops = panel._crop, {blk.key: r.top() for blk, r in panel.motion.shown()}
    panel._entries = [b]
    panel._retarget()
    panel.image()
    assert panel._crop == crop                                   # 范围没缩
    assert {blk.key: r.top() for blk, r in panel.motion.shown()}[2] == tops[2]   # 下面那句没动
    clock.now += 2.0                                              # 过了一会儿，该缩了
    panel.image()
    assert panel._crop != crop
    panel.close()


def test_vr_live_line_slides_instead_of_jumping(ctx):
    ctx.settings.vr_speaker_mode = "head"
    clock = Clock()
    panel = VrSpeakerPanel(ctx, lambda *_a: None, clock=clock)
    panel.apply()
    old = Entry("上一句", key=1)
    panel._entries = [old, Entry("短", key=2, live=True)]
    panel._retarget()
    start = panel.motion.shown()[0][1].top()
    panel._entries = [old, Entry("很长的一句话" * 40, key=2, live=True)]
    panel._retarget()
    assert panel.motion.shown()[0][1].top() == start             # 这一刻还在原处
    assert panel.motion.moving()
    for _ in range(60):
        panel.motion.step(0.033)
    assert not panel.motion.moving()
    assert panel.motion.shown()[0][1].top() < start - 5
    panel.close()


def test_cached_block_looks_the_same_as_drawing_it_directly(qtbot):
    """字幕动起来时每帧只贴缓存好的图；贴出来的样子要和直接画一样。"""
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui.subtitle_paint import BlockCache, TokenCache, layout, paint_block

    entries = [Entry("你好，这是一句测试用的字幕。", "Hello, a line for the test.", "甲", "#ffaa00",
                     "12:00:00", key=1)]
    style = SubtitleStyle(outline=5)
    (block, rect), = layout(entries, 800, 100, style)
    # 整数位置，两种画法才能逐像素比
    rect = rect.translated(-rect.left() + 20, round(rect.top()) - rect.top())
    direct, cached = (QImage(800, 120, QImage.Format.Format_ARGB32_Premultiplied) for _ in "ab")
    for image in (direct, cached):
        image.fill(0)
    painter = QPainter(direct)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_block(painter, block, rect, style, TokenCache())
    painter.end()
    cache = BlockCache()
    painter = QPainter(cached)
    cache.draw(painter, block, rect, style)
    painter.end()
    cache.end_frame()
    assert direct == cached
    assert len(cache._items) == 1
    painter = QPainter(cached)
    cache.draw(painter, block, rect, style)              # 同一块再画一次不重新渲染
    painter.end()
    cache.end_frame()
    assert len(cache._items) == 1
    cache.end_frame()                                    # 一帧没用到的会被丢掉
    assert not cache._items


def test_words_already_drawn_are_not_outlined_again(qtbot, monkeypatch):
    """描边一行要好几毫秒；实时字幕每来几个字就重画，只有新出现的字才该重新描。"""
    from lcsay.ui import subtitle_paint as paint

    drawn: list[str] = []
    real = paint._draw_path
    monkeypatch.setattr(paint, "_draw_path", lambda painter, path, color, pen: (
        drawn.append("描边" if pen else "填色"), real(painter, path, color, pen))[1])
    cache, style = paint.BlockCache(), SubtitleStyle(outline=5, align="left")

    def frame(text: str, guess: str = "") -> int:
        drawn.clear()
        entry = Entry("", text, guess=guess, guess_of="extra", key=1, live=True)
        (block, _rect), = paint.layout([entry], 900, 100, style)
        cache._render(block, style, 1.0)
        return drawn.count("描边")

    assert frame("we are") == 2
    assert frame("we are") == 0
    assert frame("we are going home") == 2
    assert frame("我们回家") == 4


def test_a_word_looks_the_same_from_the_cache(qtbot):
    from PySide6.QtGui import QFont, QImage, QPainter

    from lcsay.ui import subtitle_paint as paint

    font, style = QFont(), SubtitleStyle(outline=4)
    font.setPixelSize(24)
    images = []
    for tokens in (None, paint.TokenCache()):
        image = QImage(200, 60, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint._paint_text(painter, 20, 40, "Hello", font, "#ffaa00", style, tokens)
        painter.end()
        images.append(image)
    assert images[0] == images[1]


def test_word_pictures_never_take_more_than_their_share(qtbot, monkeypatch):
    from PySide6.QtGui import QFont, QImage, QPainter

    from lcsay.ui import subtitle_paint as paint

    monkeypatch.setattr(paint.TokenCache, "MAX_BYTES", 200_000)
    font, style, tokens = QFont(), SubtitleStyle(outline=4), paint.TokenCache()
    font.setPixelSize(72)
    image = QImage(400, 100, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    for number in range(20):
        paint._paint_text(painter, 5, 80, f"word{number}", font, "#ffaa00", style, tokens)
        held = sum(item[0].width() * item[0].height() * 4 for item in tokens._items.values())
        assert tokens._bytes == held <= 200_000 + held / max(1, len(tokens._items))
    painter.end()


def test_how_a_line_is_cut_into_words():
    from lcsay.ui.subtitle_paint import _tokens

    assert _tokens("用 VRChat 玩。") == [(0, "用"), (2, "VRChat"), (9, "玩"), (10, "。")]
    assert _tokens("don't stop") == [(0, "don't"), (6, "stop")]
    assert _tokens("안녕 여러분") == [(0, "안"), (1, "녕"), (3, "여"), (4, "러"), (5, "분")]
    assert _tokens("か\u3099") == [(0, "か\u3099")]          # 浊点跟着前一个字
    assert _tokens("שלום") is None                             # 从右往左写的整行画
    assert _tokens("  ") == []


def test_cached_block_matches_direct_drawing_on_the_vr_double_scale_canvas(qtbot):
    """VR 里画布是 2 倍：缓存的图要按 2 倍像素存，贴上去和直接画逐像素一致。"""
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui.subtitle_paint import BlockCache, TokenCache, layout, paint_block
    from lcsay.ui.vr.speaker import RENDER_SCALE

    entries = [Entry("你好，这是一句测试用的字幕。", "Hello, a line for the test.", "甲", "#ffaa00",
                     "12:00:00", key=1)]
    style = SubtitleStyle(outline=5)
    (block, rect), = layout(entries, 800, 100, style)
    rect = rect.translated(-rect.left() + 20, round(rect.top()) - rect.top())
    size = (800 * RENDER_SCALE, 120 * RENDER_SCALE)
    direct, cached = (QImage(*size, QImage.Format.Format_RGBA8888_Premultiplied) for _ in "ab")
    for image in (direct, cached):
        image.fill(0)
    for image, draw in ((direct, lambda p: paint_block(p, block, rect, style, TokenCache(),
                                                         RENDER_SCALE)),
                        (cached, lambda p: BlockCache().draw(p, block, rect, style, RENDER_SCALE))):
        painter = QPainter(image)
        painter.scale(RENDER_SCALE, RENDER_SCALE)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw(painter)
        painter.end()
    # 逐像素严格相等在不同机器的字体渲染下会有抗锯齿的细微出入：明显不同的像素占比要极小
    bad = total = 0
    for y in range(direct.height()):
        for x in range(direct.width()):
            one, two = direct.pixelColor(x, y), cached.pixelColor(x, y)
            if one.alpha() or two.alpha():
                total += 1
                if max(abs(one.red() - two.red()), abs(one.green() - two.green()),
                       abs(one.blue() - two.blue()), abs(one.alpha() - two.alpha())) > 40:
                    bad += 1
    assert total > 500 and bad / total < 0.01


def test_locked_subtitles_fade_while_the_mouse_points_at_them(qtbot):
    """挡住打字框时把鼠标移过去就看得见；游戏锁住鼠标、鼠标停着不动时不淡。"""
    from PySide6.QtCore import QPoint

    from lcsay.ui.subtitle_dodge import FAINT, IDLE_S, Dodge

    win = _window(qtbot)
    win.render_entries([Entry("挡住了打字框", key=1)], SubtitleStyle(size=24), 70)
    qtbot.wait(300)
    on = win.geometry().topLeft() + win.shown_rects()[0].center().toPoint()
    away = QPoint(on.x(), on.y() - 400)
    mouse, clock = {"at": away, "free": True}, Clock()
    dodge = Dodge(win, lambda: mouse["at"], lambda: mouse["free"], clock)
    dodge.set_active(True)
    dodge._timer.stop()

    def look(**now):
        mouse.update(now)
        dodge.look()
        return dodge.faint

    assert not look()
    assert look(at=on)
    qtbot.waitUntil(lambda: win.windowOpacity() < FAINT + 0.05, timeout=2000)
    assert not look(at=away)
    qtbot.waitUntil(lambda: win.windowOpacity() > 0.95, timeout=2000)
    assert not look(at=on, free=False)              # 游戏里转视角时鼠标是锁住的
    assert look(at=on + QPoint(1, 0), free=True)
    clock.now += IDLE_S + 1
    assert not look()                               # 放着没动：恢复，免得一直看不清
    assert look(at=on)
    dodge.set_active(False)
    assert win.windowOpacity() == 1.0


def test_a_hidden_mouse_counts_unless_the_game_keeps_it_in_the_middle():
    from lcsay.screen import _off_center

    assert not _off_center((965, 545), (0, 0, 1920, 1080))      # 转视角：锁在窗口正中
    assert _off_center((960, 900), (0, 0, 1920, 1080))          # 菜单里自己画箭头，但鼠标在动


def test_fading_is_only_watched_while_locked_and_wanted(ctx):
    s = ctx.settings
    assert s.subtitle_dodge                         # 默认开
    s.speaker_view, s.speaker_pin, s.subtitle_locked = "subtitle", True, True
    show = SubtitleController(ctx)
    show.store.feed.add_source("hello", 1)
    show.store.feed.set_translation("你好", {"src": "hello", "line": 1})
    show.refresh()
    assert show.window.dodge._timer.isActive()
    s.subtitle_dodge = False
    show.sync()
    assert not show.window.dodge._timer.isActive()
    s.subtitle_dodge, s.subtitle_locked = True, False
    show.sync()
    assert not show.window.dodge._timer.isActive()
    show.close()


def test_a_plugin_note_shows_even_when_not_listening(ctx):
    """插件给我看的一行：没在听也显示，带插件名，不抢对方那句的译文。"""
    s = ctx.settings
    s.speaker_view, s.speaker_pin, s.speaker_show_name = "subtitle", True, False
    s.speaker_show_lang = False
    show = SubtitleController(ctx)
    show.store.feed.add_source("hello", 1)
    show._on_event("plugin_note", {"who": "记一下", "text": "记下了：hello"})
    show.store.feed.set_translation("你好", {"src": "hello", "line": 1})
    both = [(e.speaker, e.text) for e in show._entries()]
    assert both == [("", "你好"), ("记一下", "记下了：hello")]
    ctx.speaker.on = False
    assert [(e.speaker, e.text) for e in show._entries()] == [("记一下", "记下了：hello")]
    show.close()


def test_fancy_letters_do_not_shift_or_eat_the_words_after_them(qtbot, monkeypatch):
    """花体名字、表情在 Qt 里占两格：折行时吞过后面的字，按词画的小图会挤到前面去。"""
    from PySide6.QtGui import QImage, QPainter

    from lcsay.ui import subtitle_paint as paint

    style = SubtitleStyle()
    font = paint._font(40, style.family)
    text = "🎤🎤 𝓛𝓾𝓷𝓪 says hello to everyone in the world 你好你好你好"
    monkeypatch.setattr(paint, "MAX_WRAP", 99)           # 字体宽的机器上不止三行
    lines = paint._break_lines(text, font, 400)
    assert len(lines) > 1 and "".join(line for line, _at in lines).replace(" ", "") == (
        text.replace(" ", ""))
    assert all(text[at:at + len(line)] == line for line, at in lines)

    fancy = "𝓛𝓾𝓷𝓪 hello 你好"

    def right_edge():
        image = QImage(1400, 80, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint._paint_text(painter, 20, 55, fancy, font, "#ffffff", style, paint.TokenCache())
        painter.end()
        return max(x for x in range(1400)
                   if any(image.pixelColor(x, y).alpha() > 128 for y in range(80)))

    # 和量出来的宽度对得上（留出描边和字两边的空）；少换算四格，最后的字会往前挤掉几十像素
    assert abs(right_edge() - 20 - paint._width(font, fancy)) <= 12


def test_positions_between_python_and_qt():
    from lcsay.ui.text_units import to_index, to_units

    text = "a𝓛b🎤c你"
    assert [to_units(text, i) for i in range(len(text) + 1)] == [0, 1, 3, 4, 6, 7, 8]
    assert all(to_index(text, to_units(text, i)) == i for i in range(len(text) + 1))
