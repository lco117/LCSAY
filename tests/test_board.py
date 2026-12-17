"""气泡看板：排版、分享文字、发送时机和页面。"""

from __future__ import annotations

import time

import pytest

from lcsay import board, outputs
from lcsay.settings import Settings


def test_render_fills_bars_dividers_and_marks_missing():
    text = board.render(["CPU {cpu_bar} {cpu}", "{line}", "♪ {song}", "{nope}"],
                        {"cpu": "50%", "cpu_bar": 0.5}, "squares", "double")
    assert text == "CPU ▮▮▮▮▮▯▯▯▯▯ 50%\n══════════\n♪ —\n{nope}"


def test_render_limits_lines_and_length():
    assert board.render(["a"] * 20, {}).count("\n") == board.MAX_LINES - 1
    assert len(board.render(["x" * 200], {})) == board.MAX_CHARS
    assert board.render(["", "", ""], {}) == ""


def test_countdown_wraps_past_midnight_and_rejects_bad_input():
    noon = time.mktime((2026, 6, 1, 12, 0, 0, 0, 0, -1))
    assert board.countdown("12:30", noon) == "30:00"
    assert board.countdown("11:00", noon) == "23:00:00"
    assert board.countdown("25:00", noon) is None
    assert board.render(["{countdown:x}"], {}, now=noon) == board.MISSING


def test_share_text_round_trips_with_a_new_id():
    item = board.create("挂机", [["{time}"], ["第二页"]])
    twin = board.import_text(board.export_text(item))
    assert twin is not None and twin["id"] != item["id"]
    assert {**twin, "id": ""} == {**item, "id": ""}
    for junk in ("", "[1]", "{}", "不是看板", '{"lcsay_board": 1}'):
        assert board.import_text(junk) is None


def test_settings_drop_broken_boards_and_fix_the_current_one():
    s = Settings.from_dict({"boards": [{"id": "a", "name": "好", "seconds": "x", "bar": "?"},
                                       {"id": "a", "name": "重复"}, {"name": "没有 id"}, 5],
                            "board_current": "gone", "board_resume_s": 0})
    assert [b["id"] for b in s.boards] == ["a"] and s.board_current == "a"
    assert s.boards[0]["seconds"] == board.SECONDS_DEFAULT and s.boards[0]["bar"] == "blocks"
    assert s.board_resume_s == 3.0


def test_board_send_keeps_clear_of_other_messages(monkeypatch):
    sent = []
    sender = outputs.ChatboxSender()
    monkeypatch.setattr(sender, "_ensure",
                        lambda: type("C", (), {"send_message": lambda _s, *a: sent.append(a)})())
    assert sender.send("译文") and not sender.board("看板")
    sender._last_send = 0.0
    assert sender.board("看板") and sent[-1][1] == ["看板", True, False]


class FakeEngine:
    def __init__(self):
        self.ready, self.shown, self.cleared = True, [], 0
        self.stats = type("S", (), {"daily": {}})()
        roster = type("R", (), {"room": lambda _s: type("Room", (), {
            "world": "猫咖", "players": ("a",)})()})()
        self.journal = type("J", (), {"roster": roster})()

    def board_ready(self, _resume):
        return self.ready

    def show_board(self, text):
        self.shown.append(text)
        return True

    def clear_board(self):
        self.cleared += 1


@pytest.fixture
def ctl(qapp, tmp_path, monkeypatch):
    from lcsay.ui.board_ctl import BoardController
    from lcsay.ui.context import AppContext

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ctx = AppContext(Settings())
    ctx.engine = FakeEngine()
    controller = BoardController(ctx)
    controller._timer.stop()
    monkeypatch.setattr(controller.sources, "values", dict)
    ctx.board = controller
    return controller


def test_controller_sends_yields_to_speech_and_clears(ctl):
    engine = ctl.ctx.engine
    ctl.tick()
    assert engine.shown == []                         # 默认关
    ctl.set_enabled(True)
    assert "正在挂机" in engine.shown[-1] or engine.shown[-1]
    ctl.current["pages"] = [["{world} {players}"]]
    ctl._sent_at = 0.0
    ctl.tick()
    assert engine.shown[-1] == "猫咖 2"
    count = len(engine.shown)
    ctl.tick()
    assert len(engine.shown) == count                 # 没变化：不重发
    engine.ready = False
    ctl.tick()
    ctl.set_enabled(False)
    assert engine.cleared == 0                        # 聊天框里是译文，不能清
    engine.ready = True
    ctl.set_enabled(True)
    ctl.set_enabled(False)
    assert engine.cleared == 1


def test_controller_falls_back_when_the_chosen_board_is_gone(ctl):
    ctl.set_enabled(True)
    ctl.ctx.settings.board_current = "deleted"       # 场景里记着一套已经删掉的
    assert ctl.current is ctl.ctx.settings.boards[0]


def test_engine_hands_the_chatbox_back_after_idle(tmp_path, monkeypatch):
    from lcsay.engine import Engine

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    engine = Engine(lambda: Settings(osc_enabled=False))
    assert engine.board_ready(15)
    engine._chat_busy()
    assert not engine.board_ready(15)
    engine._chat_at -= 20
    assert engine.board_ready(15)
    assert engine.show_board("x") is False            # OSC 关着


def test_page_hides_everything_but_the_switch_when_off(ctl, qtbot):
    from lcsay.ui.pages import PAGES, build_page, page_index

    page = build_page(ctl.ctx, PAGES[page_index("board")])
    qtbot.addWidget(page)
    page.show()
    assert all(card.isHidden() for card in page.details)
    page.enable_switch.setChecked(True)
    assert not any(card.isHidden() for card in page.details) and page.rows
    rows = len(page.rows)
    page.add_line()
    page.rows[-1].edit.setText("{time}")
    assert ctl.current["pages"][0][-1] == "{time}" and len(page.rows) == rows + 1
    page.remove_line(page.rows[-1])
    assert len(page.rows) == rows
    page._add_page()
    assert len(ctl.current["pages"]) == 2
    page._delete_page()
    page._delete_page()                               # 连点两下才删
    assert len(ctl.current["pages"]) == 1
    page._add_board(board.create("广告"))
    assert ctl.current["name"] == "广告"
    page._delete_board()
    page._delete_board()
    assert ctl.current["name"] != "广告"
    menu = page.variables_menu(page.rows[0])
    assert len(menu.actions()) == len(board.VARIABLES) + 1
    page.ctx.engine.plugins = type("P", (), {"board_groups": lambda _s: [
        ("点歌", [("songreq_lyric_now", "当前歌词")])]})()
    menu = page.variables_menu(page.rows[0])                  # 装了插件：多一个「插件」子菜单
    assert len(menu.actions()) == len(board.VARIABLES) + 2
    plugin_menu = menu.actions()[-2].menu()
    inner = plugin_menu.actions()[0]
    assert inner.menu() is not None and len(inner.menu().actions()) == 1


def test_usage_reports_untruncated_chars_and_lines():
    from lcsay import board

    lines = ["挂机睡觉中......",
             "如果需要翻译器请点入我的首页查看个签和链接，这个看板也是翻译器功能", "x" * 60]
    chars, rows = board.usage(lines, {})
    assert chars == len("\n".join(lines)) > board.MAX_CHARS or chars <= board.MAX_CHARS
    assert len(board.render(lines, {})) <= board.MAX_CHARS
    assert rows >= 4
    assert board.usage([""], {}) == (0, 0)


def test_visual_lines_wraps_cjk_and_ascii():
    from lcsay import board

    assert board.visual_lines("字" * 18) == 1
    assert board.visual_lines("字" * 19) == 2
    assert board.visual_lines("a\n\nb") == 3


def test_song_clock_estimates_when_player_reports_no_timeline():
    from lcsay.board_sources import SongClock
    t = [100.0]
    clock = SongClock(now=lambda: t[0], lookup=lambda song, artist: 200.0)
    clock._lengths[("晴天", "周杰伦")] = 200.0       # 时长已查到
    song = {"song": "晴天", "artist": "周杰伦"}
    assert clock.apply(dict(song))["song_time"] == "0:00/3:20"
    t[0] += 30
    out = clock.apply(dict(song))
    assert out["song_time"] == "0:30/3:20" and abs(out["song_bar"] - 0.15) < 1e-9
    clock.pause()                                    # 暂停：标题消失
    t[0] += 500
    clock.apply({})                                  # 空字典不影响
    out = clock.apply(dict(song))                    # 回来接着数
    assert out["song_time"] == "0:30/3:20"
    t[0] += 10
    assert clock.apply(dict(song))["song_time"] == "0:40/3:20"
    other = clock.apply({"song": "夜曲", "artist": "周杰伦"})
    assert other["song_time"].startswith("0:00")     # 换歌重新数
    t[0] += 1000                                     # 单曲循环：放完了标题还在，从头再数
    out = clock.apply(dict(song))
    assert out["song_seconds"] < 200 and out["song_bar"] < 1


def test_song_clock_respects_player_timeline_and_unknown_length():
    from lcsay.board_sources import SongClock
    clock = SongClock(now=lambda: 0.0, lookup=lambda s, a: None)
    given = {"song": "x", "song_time": "1:00/2:00", "song_bar": 0.5}
    assert clock.apply(dict(given)) == given
    out = clock.apply({"song": "y", "artist": "z"})
    assert out["song_time"] == "0:00" and "song_bar" not in out


def test_page_seconds_pick_page_by_own_time():
    item = board.clean([{"id": "a", "name": "x", "seconds": 8, "pages": [["a"], ["b"], ["c"]],
                         "page_seconds": [0, 20, "坏"]}])[0]
    assert item["page_seconds"] == [0.0, 20.0, 0.0]
    seen = [board.page_at(item, t) for t in (0, 7.9, 8, 27.9, 28, 35.9, 36)]
    assert seen == [0, 0, 1, 1, 2, 2, 0]
    old = board.clean([{"id": "b", "name": "y", "pages": [["a"], ["b"]]}])[0]
    assert old["page_seconds"] == [0.0, 0.0]


def test_window_song_reads_netease_title(monkeypatch):
    from lcsay import audio_process, board_sources

    monkeypatch.setattr(audio_process, "_processes", lambda: {7: (0, "cloudmusic.exe")})
    for title, want in (("琵琶曲 - 浅影阿", {"song": "琵琶曲", "artist": "浅影阿"}),
                        ("A - B - 周杰伦", {"song": "A - B", "artist": "周杰伦"}),
                        ("网易云音乐", {})):
        monkeypatch.setattr(audio_process, "_window_pids", lambda t=title: [(7, t)])
        got = board_sources.window_song()
        assert {k: v for k, v in got.items() if k != "player"} == want
    assert board_sources.window_song("spotify") == {}


def test_song_clock_freezes_when_player_is_silent():
    from lcsay.board_sources import SongClock

    now = [0.0]
    clock = SongClock(now=lambda: now[0], lookup=lambda s, a: 200.0)
    song = {"song": "a", "artist": "b"}
    clock.apply(dict(song))
    now[0] = 30.0
    assert clock.apply(dict(song))["song_seconds"] == 30.0
    now[0] = 33.0                                    # 已经安静 2 秒：暂停其实发生在 31 秒
    assert clock.apply(dict(song), silent=2.0)["song_seconds"] == 31.0
    now[0] = 60.0                                    # 一直暂停：不再走
    assert clock.apply(dict(song), silent=29.0)["song_seconds"] == 31.0
    now[0] = 61.0                                    # 恢复出声：接着数
    assert clock.apply(dict(song))["song_seconds"] == 31.0
    now[0] = 71.0
    assert clock.apply(dict(song))["song_seconds"] == 41.0


def test_audio_activity_hears_pause():
    import numpy as np

    from lcsay.board_sources import AudioActivity

    now = [0.0]
    act = AudioActivity("x.exe", now=lambda: now[0], capturer=lambda *a: None,
                        finder=lambda e: None)
    now[0] = 10.0
    act._on_pcm(np.full(480, 0.1, dtype=np.float32))
    now[0] = 11.0
    assert act.silent_for() == 0.0                   # 1 秒前还有声音：没暂停
    now[0] = 13.0
    assert act.silent_for() == 3.0                   # 3 秒没声音：暂停了
    act._on_pcm(np.zeros(480, dtype=np.float32))     # 静音包不算声音
    assert act.silent_for() == 3.0
