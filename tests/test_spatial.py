import threading

import numpy as np

from lcsay.spatial import (
    FAR,
    MID,
    NEAR,
    SpatialTracker,
    SteadyPan,
    arrow,
    classify,
    pan_of,
    stereo_split,
)


def test_stereo_split_and_pan():
    frames = np.zeros((100, 2), dtype=np.float32)
    frames[:, 1] = 0.3                      # 只有右声道
    left, right = stereo_split(frames.reshape(-1), 2)
    assert left == 0 and right > 0.29
    assert pan_of(left, right) == 1.0
    assert abs(pan_of(0.2, 0.2)) < 1e-9


def test_mono_is_center():
    left, right = stereo_split(np.full(64, 0.1, dtype=np.float32), 1)
    assert left == right and pan_of(left, right) == 0.0


def test_classify_and_arrow():
    assert classify(-20) == NEAR and classify(-40) == MID and classify(-60) == FAR
    assert arrow(0.0) == "◆"
    assert arrow(-0.9) == "◀◀◀" and arrow(0.3) == "▶"
    assert arrow(0.6, FAR) == "(▶▶)"
    assert arrow(None) == ""


def test_tracker_weights_loud_side_and_resets():
    t = SpatialTracker()
    for _ in range(5):
        t.feed(0.01, 0.0)                   # 左边很轻
    for _ in range(5):
        t.feed(0.0, 0.2)                    # 右边很响
    t.commit(True)
    info = t.take()
    assert info is not None and info.pan > 0.9 and info.dist == NEAR
    assert t.take() is None                 # 取过就清零


def test_tracker_ignores_silence():
    t = SpatialTracker()
    t.feed(1e-5, 1e-5)
    t.commit(True)
    assert t.take() is None and t.live() is None


def test_tracker_counts_only_voice():
    t = SpatialTracker()
    t.feed(0.3, 0.0)                        # 左边一声响动，判为不是人声
    t.commit(False)
    t.feed(0.0, 0.1)                        # 右边有人说话
    t.commit(True)
    info = t.take()
    assert info is not None and info.pan == 1.0


def test_a_voice_that_is_the_same_on_both_sides_has_no_place():
    t = SpatialTracker()
    t.feed(0.1, 0.1, 0.1, side=0.0)         # 单声道设备：从来没有左右之分，不能据此说没位置
    t.commit(True)
    assert t.live().placed
    t.feed(0.1, 0.1, 0.5, side=0.04)        # 有人在正前方：两路一样响，但不相同
    t.commit(True)
    assert t.live().placed and abs(t.live().pan) < 1e-9
    t.feed(0.1, 0.1, 0.5, side=0.0001)      # 自己的麦克风混在里面：两路几乎一样
    t.commit(True)
    assert not t.live().placed


def test_steady_pan_ignores_wobble_but_follows_a_turn():
    pan = SteadyPan()
    assert pan.update(0.1, 0.064) == (True, 0.1)
    moves = [pan.update(0.1 + (0.05 if i % 2 else -0.05), 0.064)[0] for i in range(40)]
    assert not any(moves) and pan.shown == 0.1      # 站着不动：字幕不晃
    for _ in range(4):                              # 转头：四分之一秒内走完大半
        pan.update(-0.5, 0.064)
    assert pan.shown < -0.3
    assert pan.take() < -0.3 and pan.take() is None
    assert pan.update(0.4, 0.064) == (True, 0.4)    # 新的一句直接出现在那边


def test_a_line_finishing_while_the_next_person_talks_never_breaks_the_capture():
    pan, failed, stop = SteadyPan(), [], threading.Event()

    def finishing():
        while not stop.is_set():
            pan.take()

    thread = threading.Thread(target=finishing)
    thread.start()
    try:
        for i in range(3000):
            _moved, shown = pan.update(-0.5 if i % 9 < 5 else -0.2, 0.064)
            if not -0.51 < shown < -0.19:          # 撞上时不能跳到正中间
                failed.append(shown)
    finally:
        stop.set()
        thread.join(5)
    assert not failed


def _talk(tracker, pan, seconds, level=0.1):
    for _ in range(round(seconds / 0.01)):
        tracker.feed(level * (1 - pan) / 2, level * (1 + pan) / 2, 0.01)
        tracker.commit(True)


def test_turning_the_head_mid_sentence_keeps_the_latest_side():
    t = SpatialTracker()
    _talk(t, -0.6, 3)
    _talk(t, 0.6, 0.3)
    live = t.live()
    assert live is not None and live.pan > 0.55         # 实时箭头马上跟过来
    _talk(t, 0.6, 1.2)
    info = t.take()
    assert info is not None and info.pan > 0.55         # 不是左右抵消成正前方


def test_live_does_not_call_a_soft_start_far():
    t = SpatialTracker()
    _talk(t, 0.0, 0.1, level=0.002)                     # 刚开口，声音还没起来
    assert t.live().dist == MID
    _talk(t, 0.0, 0.2, level=0.2)
    _talk(t, 0.0, 0.3, level=0.002)                     # 字与字之间轻一下也不算远
    assert t.live().dist != FAR
    t.commit(False)
    assert t.live() is None                             # 没人说话：不动箭头
    far = SpatialTracker()
    _talk(far, 0.0, 0.8, level=0.002)
    assert far.live().dist == FAR


def test_single_program_capture_is_measured_in_stereo(monkeypatch):
    from lcsay import audio_process

    monkeypatch.setattr(audio_process, "supported", lambda: True)
    done = threading.Event()

    def capturer(_pid, on_packet, stop, _alive):
        raw = np.zeros(2 * 3072, dtype=np.float32)
        raw[1::2] = 0.3                                 # 只有右声道
        on_packet(raw)
        done.set()
        stop.wait(3)

    stream = audio_process.ProcessStream("a.exe", lambda _c: None, finder=lambda _n: 1,
                                         capturer=capturer)
    stream.spatial = SpatialTracker()
    stream.start()
    try:
        assert done.wait(3)
    finally:
        stream.stop()
    stream.spatial.commit(True)
    info = stream.spatial.take()
    assert info is not None and info.pan == 1.0


def test_arrow_changes_do_not_move_the_text(qtbot):
    from lcsay.ui.subtitle_paint import Entry, SubtitleStyle, _blocks

    blocks = _blocks([Entry("你好", spatial=mark) for mark in ("◆", "▶", "(◀◀◀)")],
                     800, SubtitleStyle())
    assert len({block.head_w for block in blocks}) == 1


def test_subtitle_arrow_follows_the_live_line():
    from lcsay.ui.subtitle import SubtitleStore

    store = SubtitleStore()
    store.feed.update_caption("你好", "")
    marks = []
    for pan in (-0.6, 0.6):
        store.feed.set_spatial(pan, NEAR)
        marks.append(store.entries(True, 3, 6.0, show_spatial=True)[-1].spatial)
    assert marks == ["◀◀", "▶▶"]
    assert store.entries(True, 3, 6.0)[-1].spatial == ""


def test_subtitles_sit_where_the_voice_is(qtbot):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QGuiApplication

    from lcsay.ui.subtitle import SubtitleStore, SubtitleWindow
    from lcsay.ui.subtitle_paint import SubtitleStyle

    area = QGuiApplication.primaryScreen().availableGeometry()
    window = SubtitleWindow(QPoint(area.center().x(), area.bottom() - 50), locked=True)
    qtbot.addWidget(window)

    def center(pan):
        store = SubtitleStore()
        store.feed.update_caption("你好", "")
        store.feed.set_spatial(pan, NEAR)
        entries = store.entries(True, 3, 6.0, by_place=True)
        assert entries[-1].spatial == ""                # 摆了位置就不再画箭头
        window.render_entries(entries, SubtitleStyle(), 55, spread=True)
        while window.motion.step(0.05):                 # 滑到位
            pass
        rect = window.shown_rects()[-1]
        assert rect.left() >= 0 and rect.right() <= window.width()      # 不出屏幕
        return rect.center().x() / window.width()

    assert window.width() != 0 and center(-0.5) < 0.2
    assert abs(center(0.0) - 0.5) < 0.02
    assert center(0.5) > 0.8 and center(0.9) > 0.85
    assert window.geometry().left() == area.left() and window.width() == area.width()


def _side_store():
    """按方位摆的字幕：给一个 `say(原文, 声像…)`，一句话里声音先后在这些方向，返回字幕每次在哪。"""
    from lcsay.ui.subtitle import SubtitleStore

    now = [100.0]
    store = SubtitleStore(lambda: now[0])

    def say(text, *pans):
        places = []
        for i, pan in enumerate(pans):
            store.feed.set_spatial(pan, NEAR)
            store.feed.update_caption(text[:i + 1], "")
            places.append(store.entries(True, 3, 6.0, by_place=True)[-1].place)
        store.feed.finish_caption(text)
        store.feed.set_spatial(pans[-1], NEAR, src=text, final=True)
        places.append(store.entries(True, 3, 6.0, by_place=True)[-1].place)
        return places

    return store, say, now


def test_a_subtitle_never_moves_once_it_is_on_screen():
    """边说边挪看着累：一句话出现在哪，说完之前、说完之后都在哪。"""
    _store, say, _now = _side_store()
    places = say("一直在走动", -0.4, -0.1, 0.3, 0.5)
    assert len(set(places)) == 1 and places[0] < -0.6


def test_the_next_line_from_about_the_same_direction_reuses_the_spot():
    """人站着不动、只是头晃一晃时，每句都换个地方也累；真的换了方向才换位置。"""
    _store, say, _now = _side_store()
    left = say("甲一", -0.40)[0]
    assert say("甲二", -0.30)[0] == say("甲三", -0.48)[0] == left
    right = say("乙一", 0.35)[0]
    assert right > 0.5
    assert say("甲四", -0.36)[0] == left            # 两个人轮着说，各回各的位置
    assert say("乙二", 0.42)[0] == right
    assert abs(say("甲走到中间", 0.0)[0]) < 0.05
    # 每次只偏一点、一直往一边走：和原来的位置比，不会一句句蹭过去就永远不换
    walked = [say(f"丙{i}", pan)[0] for i, pan in enumerate((0.0, 0.1, 0.2, 0.3))]
    assert walked[0] == walked[1] and walked[3] > 0.3


def test_a_finished_line_waits_a_moment_for_its_direction():
    """没开实时字幕时，先来字、再来方位：等一下再显示，不先亮在中间再滑到旁边。"""
    store, _say, now = _side_store()

    def places():
        return [entry.place for entry in store.entries(True, 3, 6.0, by_place=True)]

    store.feed.add_source("你好")
    assert places() == []
    store.feed.set_spatial(-0.5, NEAR, src="你好", final=True)
    assert len(places()) == 1 and places()[0] < -0.8
    store.feed.add_source("量不到方位的一句")
    now[0] += 0.5                                   # 等不到就照常显示在中间，之后也不再挪
    assert places()[1] is None
    store.feed.set_spatial(0.5, NEAR, src="量不到方位的一句", final=True)
    assert places()[1] is None


def test_a_line_stays_where_its_own_speaker_was_when_someone_else_cuts_in():
    pan, step = SteadyPan(), 1024
    for i in range(1, 101):                         # 左边的人说到第 50 块，右边的人接上
        pan.update(-0.4 if i <= 50 else 0.4, 0.064, i * step)
    assert pan.shown > 0.3                          # 定稿时字幕已经挪到右边了
    assert pan.take(51 * step) < -0.35              # 切点晚了一点也还是左边
    pan.update(0.4, 0.064, 101 * step)
    assert pan.take(101 * step) > 0.3
    assert pan.take(120 * step) is None             # 这一句没量到，不拿上一句的凑


def test_without_history_each_line_still_keeps_its_own_side():
    from lcsay.ui.pin_window import PinFeed
    from lcsay.ui.pins import feed_pin

    feed = PinFeed()

    def say(text, live, final):
        feed_pin(feed, "speaker_caption", {"stable": text})
        assert feed.rows[-1].pan is None            # 上一句的位置没有漏到这一句
        feed_pin(feed, "speaker_spatial", {"pan": live, "dist": MID, "line": 0})
        feed_pin(feed, "speaker_caption", {"stable": text, "final": True, "line": 0})
        feed_pin(feed, "speaker_spatial", {"pan": final, "dist": MID, "line": 0, "src": text,
                                           "final": True})

    say("甲说的", 0.4, -0.4)                        # 乙抢话，说话中途字幕已经挪到右边
    say("乙说的", 0.4, 0.4)
    assert [row.pan for row in feed.rows] == [-0.4, 0.4]
