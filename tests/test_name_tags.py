"""看名牌认人：位置 + 名单打分、一句里几张图投票、挂到字幕上。"""

import logging
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import vision_name
from lcsay.ocr import Box, OcrResult
from lcsay.pin_model import Row
from lcsay.settings import Settings
from lcsay.ui.pin_window import PinFeed
from lcsay.vision_name import (
    LitReader,
    NameWatch,
    Tag,
    cut_name,
    glow_mask,
    lit_boxes,
    pan_to_x,
    score_names,
    similarity,
    tags_from_pieces,
)


def test_pan_to_x():
    assert abs(pan_to_x(0.0) - 0.5) < 1e-9
    assert pan_to_x(0.3) > 0.5 > pan_to_x(-0.3)
    assert pan_to_x(0.47) > 0.9             # 录像里站在画面右边缘的人量到 0.47
    assert pan_to_x(0.9) is None            # 偏出视野
    assert pan_to_x(0.52, 21 / 9) is not None       # 宽屏看得更宽


def test_similarity_is_strict_about_short_and_partial_names():
    assert similarity("Alicc", "Alice") >= 0.7
    assert similarity("the", "TheFoxKing") < 0.7
    assert similarity("小明", "小红") == 0.0
    assert similarity("小明", "小明") == 1.0
    assert similarity("★", "★") == 1.0


def test_a_half_hidden_name_counts_only_when_it_fits_one_person():
    roster = ["Homora Chan", "donking", "Bobby Fox"]
    assert cut_name("a Chan", roster) == "Homora Chan" and cut_name("donk", roster) == "donking"
    assert cut_name("donk", ["d0nking"]) == "d0nking"
    assert cut_name("don", roster) == "" and cut_name("orac", roster) == ""      # 太短；不在头尾
    assert cut_name("a Chan", [*roster, "Sakura Chan"]) == ""                    # 两个人都对得上
    assert score_names([Tag(0.5, "a Chan")], roster, 0.5)["Homora Chan"] > 0.4
    both = [Tag(0.5, "Bobby Fox"), Tag(0.5, "a Chan")]              # 名字下面的状态文字
    assert set(score_names(both, roster, 0.5)) == {"Bobby Fox"}


def test_a_blue_sky_does_not_push_the_real_tag_out():
    frame = _frame((1300, 0, CYAN))
    rng = np.random.default_rng(1)
    for x in (100, 400, 700, 1000):                     # 声音方向附近全是白云围出来的块
        frame[500:600, x:x + 280] = CYAN
        cloud = rng.random((12, 35)) < 0.62
        frame[504:600, x:x + 280][np.kron(cloud, np.ones((8, 8), bool))] = 250
    lit = LitReader(lambda: 0.0)
    assert [tag.text for tag in lit.read(_Reader("Alice"), frame, 0.4)] == ["Alice"]


def test_position_picks_between_people():
    roster = ["Alice", "Bobby"]
    tags = [Tag(0.4, "Alice"), Tag(0.6, "Bobby"), Tag(0.62, "EXIT")]
    left, right = score_names(tags, roster, 0.3), score_names(tags, roster, 0.7)
    assert left["Alice"] > 2 * left.get("Bobby", 0) and right["Bobby"] > 2 * right.get("Alice", 0)
    assert score_names([Tag(0.5, "EXIT")], roster, 0.5) == {}
    assert score_names([Tag(0.9, "Alice")], roster, 0.2) == {}


def test_the_only_lit_tag_may_be_further_off():
    """只有一块亮着时方向放宽；旁边还有别人亮着就要更准。"""
    alone = score_names([Tag(0.7, "Alice")], ["Alice", "Bobby"], 0.5)
    crowd = score_names([Tag(0.7, "Alice"), Tag(0.9, "Bobby")], ["Alice", "Bobby"], 0.5)
    assert alone["Alice"] > 0.4 > crowd["Alice"]
    assert score_names([Tag(0.7, "Alice")], ["Alice"], 0.5, {"Alice"})["Alice"] < 0.05


def test_neighbouring_tags_stay_apart_and_split_names_join():
    tags = tags_from_pieces([(Box(100, 0, 200, 20), "Alice"), (Box(400, 0, 500, 20), "Bobby"),
                             (Box(505, 0, 560, 20), "Fox")], 0, 1000)
    assert {(tag.text, round(tag.x, 2)) for tag in tags} == {
        ("Alice", 0.15), ("Bobby", 0.45), ("Fox", 0.53), ("Bobby Fox", 0.48)}


class _Reader:
    """假识别：牌子底色的数值就是第几个人；字在正中间。"""

    def __init__(self, *names):
        self.names, self.reads = names, 0

    def recognize(self, crop, want):
        self.reads += 1
        high, wide = crop.shape[:2]
        who = int(crop[high // 2, wide // 2, 0])
        box = Box(wide // 4, high * 2 // 5, wide * 3 // 4, high * 3 // 5)
        lit = who < len(self.names) and want(box)
        return OcrResult(text="", pieces=[(box, self.names[who])] if lit else [])


CYAN, YELLOW = (240, 235, 120), (40, 190, 240)          # BGR


def _frame(*plates):
    """`plates`：(中心横坐标, 第几个人, 边框颜色或 None)。"""
    frame = np.full((900, 1600, 3), 90, dtype=np.uint8)
    for x, who, color in plates:
        frame[200:300, x - 140:x + 140] = color or (30, 30, 30)
        frame[204:296, x - 136:x + 136] = who
    return frame


def test_only_lit_tags_are_read_and_a_known_tag_is_not_read_twice():
    reader, now = _Reader("Alice", "Bobby"), [0.0]
    lit = LitReader(lambda: now[0])
    assert lit.read(reader, _frame((500, 0, None), (1100, 1, None))) == [] and reader.reads == 0
    tags = lit.read(reader, _frame((500, 0, None), (1100, 1, YELLOW)))
    assert [tag.text for tag in tags] == ["Bobby"] and abs(tags[0].x - 1100 / 1600) < 0.01
    tags = lit.read(reader, _frame((500, 0, None), (1110, 1, CYAN)))     # 挪了一点：用刚才的字
    assert [tag.text for tag in tags] == ["Bobby"] and reader.reads == 1
    assert lit.read(reader, _frame((1110, 1, None))) == []               # 灭了就不算
    now[0] += 60
    lit.read(reader, _frame((1110, 1, CYAN)))
    assert reader.reads == 2


def test_a_tag_too_small_to_read_is_not_looked_at():
    """`_frame` 里的牌子高 100，画面高 900：占 11%。"""
    reader, least = _Reader("Alice"), [0.12]
    lit = LitReader(lambda: 0.0, lambda: least[0])
    frame = _frame((500, 0, CYAN))
    assert lit.read(reader, frame) == [] and reader.reads == 0
    assert (lit.rings, lit.small) == (0, 1)
    least[0] = 0.10                                     # 设置改了马上算数
    assert [tag.text for tag in lit.read(reader, frame)] == ["Alice"]
    assert (lit.rings, lit.small) == (1, 0)


def test_a_line_whose_lit_tags_are_all_far_away_says_so(caplog):
    caplog.set_level(logging.INFO)
    now = [0.0]
    watch = NameWatch(lambda: _Reader("Alice"), lambda: ["Alice"], lambda _name, _data: None,
                      lambda: _frame((800, 0, CYAN)), lambda: now[0], smallest=lambda: 0.2)
    while now[0] < 1.0:
        watch.hear(0.0)
        for thread in threading.enumerate():
            if thread.name == "name-tags":
                thread.join(5)
        now[0] += 0.064
    watch.finish(7, "你好")
    assert "没标：亮着的名牌都太小" in caplog.text
    assert Settings().spatial_name_min_pct == 5.5
    assert Settings.from_dict({"spatial_name_min_pct": 99}).spatial_name_min_pct == 20.0


def test_another_tag_in_the_same_place_is_read_again():
    """转头去看下一个人：他的牌子正好落在上一个人那里，大小也一样。"""
    def plate(who):
        frame = _frame((800, who, CYAN))
        for x in ((700, 760, 850) if who == 0 else (690, 735, 770, 905)):      # 字的笔画
            frame[225:275, x:x + 18] = 255
        return frame

    reader = _Reader("Alice", "Bobby")
    lit = LitReader(lambda: 0.0)
    assert [tag.text for tag in lit.read(reader, plate(0))] == ["Alice"]
    assert [tag.text for tag in lit.read(reader, plate(1))] == ["Bobby"] and reader.reads == 2
    assert [tag.text for tag in lit.read(reader, plate(0))] == ["Alice"]
    assert reader.reads == 2                            # 两块都读过了，认得出是哪一块


def test_a_solid_patch_of_the_same_color_is_not_a_tag():
    frame = np.full((900, 1600, 3), 90, dtype=np.uint8)
    frame[100:400, 200:900] = CYAN
    assert lit_boxes(glow_mask(frame)) == []


def test_the_alpha_channel_makes_no_difference():
    frame = _frame((500, 0, CYAN), (1100, 1, YELLOW))
    alpha = np.dstack([frame, np.full(frame.shape[:2], 255, dtype=np.uint8)])
    assert np.array_equal(glow_mask(frame), glow_mask(alpha))
    assert len(lit_boxes(glow_mask(alpha))) == 2


def test_closing_never_waits_for_a_stuck_look_and_memory_goes_after_it():
    """游戏卡住时抓画面回不来：停止要马上返回，画面等那一眼看完再放。"""
    looking, gate, order = threading.Event(), threading.Event(), []

    def grab():
        looking.set()
        gate.wait(5)
        order.append("看完")
        return _frame((800, 0, CYAN))

    now = [0.0]
    watch = NameWatch(lambda: _Reader("Alice"), lambda: ("Alice",), lambda *_a: None, grab,
                      lambda: now[0], release=lambda: order.append("放掉"))
    watch.hear(0.0)
    now[0] = 0.5
    watch.hear(0.0)
    assert looking.wait(5)
    look = next(thread for thread in threading.enumerate() if thread.name == "name-tags")
    watch.close()                                   # 不等
    assert order == []
    gate.set()
    look.join(5)
    assert order == ["看完", "放掉"]
    watch.close()                                   # 没人在看：当场放
    assert order == ["看完", "放掉", "放掉"]


def _watch(reader, grab, roster=("Alice", "Bobby")):
    now, out, done = [0.0], [], threading.Event()

    def emit(name, data):
        assert name == "speaker_name_guess"
        out.append(data)
        done.set()

    watch = NameWatch(lambda: reader, lambda: roster, emit, grab, lambda: now[0])

    def say(pan, seconds):
        end = now[0] + seconds
        while now[0] < end:
            if pan is None:
                watch.quiet()
            else:
                watch.hear(pan)
            for thread in threading.enumerate():
                if thread.name == "name-tags":
                    thread.join(5)
            now[0] += 0.064

    return watch, say, out


def test_a_sentence_gets_the_person_the_voice_comes_from():
    watch, say, out = _watch(_Reader("Alice", "Bobby"),
                             lambda: _frame((800, 0, CYAN), (1300, 1, CYAN)))
    say(0.0, 2)
    assert out[0] == {"name": "Alice", "line": 0, "src": "", "final": False}
    watch.finish(7, "你好")
    assert out[-1] == {"name": "Alice", "line": 7, "src": "你好", "final": True}
    say(0.35, 2)                                    # 下一句重新算，不带上一句的票
    watch.finish(8, "嗯")
    assert out[-1]["name"] == "Bobby"


def test_a_laugh_without_words_does_not_vote_for_the_next_line():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    say(0.0, 2)                                     # Alice 笑了两秒，没认出字
    assert out[-1]["name"] == "Alice"
    watch.drop()
    assert out[-1] == {"name": "", "line": 0, "src": "", "final": False}     # 挂着的猜测撤回
    count = len(out)
    watch.drop()
    assert len(out) == count                        # 一直没人说话时不反复发
    plates[0] = (1100, 1, CYAN)
    say(0.2, 1)
    watch.finish(4, "你好")
    assert out[-1] == {"name": "Bobby", "line": 4, "src": "你好", "final": True}


def test_a_line_put_aside_is_named_after_the_next_person_started():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    say(0.0, 1)
    first = watch.cut()                             # Alice 说完了，字还在认
    plates[0] = (1100, 1, CYAN)
    say(0.2, 2.5)
    watch.finish(1, "甲", sentence=first)
    assert out[-1] == {"name": "Alice", "line": 1, "src": "甲", "final": True}
    watch.finish(2, "乙", sentence=watch.cut())
    assert out[-1] == {"name": "Bobby", "line": 2, "src": "乙", "final": True}


def test_between_two_people_nobody_is_named():
    watch, say, out = _watch(_Reader("Alice", "Bobby"),
                             lambda: _frame((640, 0, CYAN), (960, 1, CYAN)))
    say(0.0, 3)
    watch.finish(1, "谁")
    assert [d["name"] for d in out] == [""]


def test_an_open_mic_that_glows_in_silence_counts_less():
    plates = [(640, 0, CYAN), (960, 1, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    say(0.0, 1)
    watch.finish(1, "甲")
    assert out[-1]["name"] == ""
    plates[1] = (960, 1, None)                      # 安静下来：只有 Alice 还亮着
    say(None, 2)
    plates[1] = (960, 1, CYAN)
    say(0.0, 1)
    watch.finish(2, "乙")
    assert out[-1]["name"] == "Bobby"


def test_a_short_pause_does_not_count_as_an_open_mic():
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame((640, 0, CYAN)))
    say(0.0, 1)
    say(None, 1.2)                                  # 停一下，牌子还没灭
    say(0.0, 1)
    watch.finish(1, "甲")
    assert out[-1]["name"] == "Alice"


def test_someone_with_an_open_mic_is_still_named_when_the_voice_comes_from_him():
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame((640, 0, CYAN)))
    say(0.0, 1)
    watch.finish(1, "甲")
    say(None, 2)                                    # 没人说话也亮着：记成开着麦
    his = -0.129                                  # 声音就在他那块牌子的方向
    assert abs(pan_to_x(his, 1600 / 900) - 0.4) < 0.01
    say(his, 1)
    watch.finish(2, "乙")
    assert out[-1]["name"] == "Alice"
    say(None, 2)
    say(0.2, 1)                                     # 别处传来的话不能算他说的
    watch.finish(3, "丙")
    assert out[-1]["name"] == ""


def test_an_open_mic_is_noticed_even_after_someone_off_screen_spoke():
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame((1000, 0, CYAN)))
    say(-0.9, 1)                                    # 画面外的人在说，Alice 开着麦一直亮
    watch.finish(1, "甲")
    say(None, 2)
    say(0.0, 1)                                     # 别人接着说：不能标成 Alice
    watch.finish(2, "乙")
    assert out[-1]["name"] == ""


def test_a_known_voice_needs_no_look_until_the_next_check():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    for line in (1, 2):                             # 两句都对上了：以后信这个声音
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
        plates[0] = (800, 0, None)                  # 不说话时牌子就灭了
        say(None, 1)
        plates[0] = (800, 0, CYAN)
    say(0.0, 1.2)                                   # 声音还没认出来：先看几眼
    watch.voice(5)
    assert out[-1] == {"name": "Alice", "line": 0, "src": "", "final": False}
    looked = watch.looks
    say(0.0, 5)
    watch.finish(3, "三")
    assert out[-1]["name"] == "Alice" and out[-1]["final"]
    assert watch.looks == looked                    # 认出来以后一眼都没看


def test_a_name_guessed_by_voice_is_taken_back_when_the_voice_changes():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    for line in (1, 2):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
    plates[0] = (800, 0, None)
    say(0.0, 0.1)
    watch.voice(5)
    assert out[-1] == {"name": "Alice", "line": 0, "src": "", "final": False}
    watch.voice(0)                                  # 中途换了人，还不知道是谁
    assert out[-1] == {"name": "", "line": 0, "src": "", "final": False}
    count = len(out)
    watch.voice(0)
    assert len(out) == count


def test_short_lines_are_looked_at_even_after_a_voice_is_trusted():
    """以前认准过一个声音后，每句都先等声纹 1.6 秒：短句说完了还没看。"""
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    for line in (1, 2):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
    watch.voice(0)
    plates[0] = (1100, 1, CYAN)
    say(0.2, 0.7)
    watch.finish(3, "短")
    assert out[-1] == {"name": "Bobby", "line": 3, "src": "短", "final": True}


def test_a_long_line_does_not_make_the_next_one_wait_and_the_interval_is_adjustable():
    def looks(every):
        watch, say, _out = _watch(_Reader("Alice"), lambda: _frame((800, 0, CYAN)))
        watch._every = lambda: every
        say(0.0, 1.5)                               # 看过三张以上，这一句里看得稀了
        watch.finish(1, "长")
        before = watch.looks
        say(0.0, 1.0)
        return before, watch.looks - before

    assert looks(0.4)[1] >= 1
    assert looks(0.2)[0] >= looks(0.4)[0] > looks(1.5)[0]


def test_the_history_hears_the_name_and_how_it_was_found():
    told = []
    watch, say, _out = _watch(_Reader("Alice"), lambda: _frame((800, 0, CYAN)))
    watch._named = lambda *got: told.append(got)
    for line in (1, 2):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
    watch.voice(5)
    watch.finish(3, "没看画面")
    assert [got[:2] for got in told] == [(1, "Alice"), (2, "Alice"), (3, "Alice")]
    assert [got[2] for got in told] == [True, True, False]                      # 是不是看到的
    assert [set(got[3]) for got in told] == [{"Alice"}, {"Alice"}, set()]        # 谁的牌子亮着


def test_the_history_hears_who_was_lit_even_when_nobody_is_named():
    told = []
    watch, say, _out = _watch(_Reader("Alice", "Bobby"),
                              lambda: _frame((640, 0, CYAN), (960, 1, CYAN)))
    watch._named = lambda *got: told.append(got)
    say(0.0, 2)
    watch.finish(1, "谁")                           # 声纹那边合着看，也许就认得出
    assert [(got[1], got[2], set(got[3])) for got in told] == [("", False, {"Alice", "Bobby"})]


def test_the_only_other_person_in_the_room_is_named_at_once():
    told = []
    watch, say, out = _watch(_Reader("Alice"), lambda: _frame(), roster=("Alice",))   # 看不到牌子亮
    watch._named = lambda *got: told.append(got)
    watch.only("Alice")
    watch.only("Alice")
    assert out == [{"name": "Alice", "line": 0, "src": "", "final": False}]  # 一开口就标，只报一次
    watch.voice(9)                                  # 声音还不认得：不撤回
    say(0.0, 1)
    watch.finish(1, "嗯", only="Alice")
    assert out[-1] == {"name": "Alice", "line": 1, "src": "嗯", "final": True}
    line, name, seen, _lit, _alone, only = told[-1]
    assert (line, name, seen, only) == (1, "Alice", False, True)     # 不算看到的

    watch.only("Alice")
    watch.finish(2, "我来了")                       # 说到一半进来了第三个人：撤回
    assert out[-1] == {"name": "", "line": 2, "src": "我来了", "final": True} and len(told) == 1

    watch.only("Alice")
    for _ in range(3):
        watch.flat(0.1)                             # 没有位置的声音：世界里的视频、旁白
    watch.finish(3, "欢迎光临", only="Alice")
    assert out[-1]["name"] == "" and len(told) == 1

    watch.only("Alice")
    watch.drop()                                    # 没认出字：挂着的名字撤回，下一句重新标
    assert out[-1]["name"] == ""
    watch.only("Alice")
    assert out[-1]["name"] == "Alice"


def test_a_guess_always_gets_a_final_answer():
    watch, _say, out = _watch(_Reader("Alice"), lambda: None)
    watch.hear(0.0)
    watch._now.guessed = True                       # 途中报过名字，后来一眼也没看成
    watch.finish(3, "嗯")
    assert out == [{"name": "", "line": 3, "src": "嗯", "final": True}]


def test_a_known_voice_keeps_its_name_until_the_tags_disagree_again_and_again():
    """说话的人离得近，自己的名牌在画面外，亮着的是身后的人：一两句不算数。"""
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    for line in (1, 2, -1):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
        plates[0] = (800, 0, None)
        say(None, 25)
        plates[0] = (800, 0, CYAN)
    names = []
    for line in (3, 4, 5):
        plates[0] = (800, 1, None)
        say(None, 25)
        plates[0] = (800, 1, CYAN)                  # 听着还是 Alice，亮着的却是 Bobby
        watch.voice(5)
        say(0.0, 1)
        watch.finish(line, "句")
        names.append(out[-1]["name"])
    assert names == ["Alice", "Alice", "Bobby"]


def test_someone_lit_behind_now_and_then_does_not_take_over_a_voice():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame(*plates))
    for line in range(1, 15):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
        assert out[-1]["name"] == "Alice"
        plates[0] = (800, 1, None)
        say(None, 25)
        if line >= 3:                               # 之后她走近了，自己的牌子在画面外
            plates[0] = (800, 1, CYAN if line % 2 else None)
        else:
            plates[0] = (800, 0, CYAN)


def test_a_voice_the_history_knows_stands_while_several_tags_are_lit():
    watch, say, out = _watch(_Reader("Bobby", "Carol"),
                             lambda: _frame((800, 0, CYAN), (1400, 1, CYAN)),
                             ("Alice", "Bobby", "Carol"))
    for line in range(1, 6):
        say(0.0, 1)
        watch.voice(5, "Alice")                     # 会话历史里记着：这个声音是 Alice
        watch.finish(line, "句")
        assert out[-1] == {"name": "Alice", "line": line, "src": "句", "final": True}


def test_the_only_lit_tag_beats_a_voice_that_was_never_checked():
    """声纹认错的时候：当面只有一个人亮着，就是他。"""
    told = []
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame((800, 1, CYAN)))
    watch._named = lambda *got: told.append(got)
    say(0.0, 0.3)
    watch.voice(5, "Alice")
    say(0.0, 1)                                     # 会话历史认得的声音也要看一眼
    watch.finish(1, "句")
    assert out[-1] == {"name": "Bobby", "line": 1, "src": "句", "final": True}
    assert (told[-1][1], told[-1][2], told[-1][4]) == ("Bobby", True, "Bobby")


def test_two_lit_tags_are_not_a_lone_one():
    told = []
    watch, say, _out = _watch(_Reader("Alice", "Bobby"),
                              lambda: _frame((800, 0, CYAN), (1400, 1, CYAN)))
    watch._named = lambda *got: told.append(got)
    say(0.0, 1)
    watch.finish(1, "句")
    assert (told[-1][1], told[-1][4]) == ("Alice", "")


def test_two_separate_pauses_also_give_away_an_open_mic():
    watch, say, out = _watch(_Reader("Alice", "Bobby"), lambda: _frame((640, 0, CYAN)))
    for line in (1, 2):
        say(0.0, 1)
        watch.finish(line, "句")
        assert out[-1]["name"] == "Alice"
        say(None, 1.2)                              # 每次安静都只够看一眼
    say(0.0, 1)
    watch.finish(3, "句")
    assert out[-1]["name"] == ""


def test_a_short_line_is_named_once_the_voice_is_known():
    plates = [(800, 0, CYAN)]
    watch, say, out = _watch(_Reader("Alice"), lambda: _frame(*plates))
    for line in (1, 2):
        say(0.0, 1)
        watch.voice(5)
        watch.finish(line, "句")
    plates[0] = (800, 0, None)                      # 太短：牌子没看到亮，声纹也还没认出
    say(0.0, 0.5)
    watch.finish(3, "嗯")
    before = len(out)
    watch.label(3, "嗯", 9)                         # 不认识的声音不补
    assert len(out) == before
    watch.label(3, "嗯", 5)
    assert out[-1] == {"name": "Alice", "line": 3, "src": "嗯", "final": True}
    assert "后来按声音补上 1 句" in watch.summary()


def test_no_roster_or_no_window_never_looks():
    for roster, grab in (((), lambda: _frame((800, 0, CYAN))), (("Alice",), lambda: None)):
        watch, say, out = _watch(_Reader("Alice"), grab, roster)
        say(0.0, 2)
        watch.finish(1, "x")
        assert out == []


def test_result_waits_for_the_shot_in_progress():
    gate = threading.Event()

    def slow():
        gate.wait(5)
        return _frame((800, 0, CYAN))

    now, out, done = [0.0], [], threading.Event()
    watch = NameWatch(lambda: _Reader("Alice"), lambda: ("Alice",),
                      lambda _n, d: (out.append(d), done.set()), slow, lambda: now[0])
    watch.hear(0.0)
    now[0] = 0.5
    watch.hear(0.0)
    watch.finish(3, "你好")
    assert out == []
    gate.set()
    assert done.wait(5) and out == [{"name": "Alice", "line": 3, "src": "你好", "final": True}]


def _said(feed, text="你好", line=5) -> Row:
    feed.update_caption(text, "")
    uid = feed.finish_caption(text, line)
    return feed.by_uid(uid)


def test_live_guess_then_final_name():
    feed = PinFeed()
    feed.set_name_guess("Alice")                    # 字还没出来就先猜到了
    feed.update_caption("你", "")
    assert feed.rows[-1].speaker == "Alice?"
    feed.finish_caption("你好", 5)
    feed.set_name_guess("Alice", 5, "你好", True)
    assert feed.rows[-1].speaker == "Alice"


def test_a_withdrawn_guess_is_not_put_on_the_next_line():
    feed = PinFeed()
    feed.set_name_guess("Alice")                    # 字还没出来，先记着
    feed.set_name_guess("")
    feed.update_caption("你好", "")
    assert feed.rows[-1].speaker == ""
    feed.set_name_guess("Alice")
    assert feed.rows[-1].speaker == "Alice?"
    feed.set_name_guess("")
    assert feed.rows[-1].speaker == ""


def test_unsure_result_takes_the_guess_back():
    feed = PinFeed()
    feed.update_caption("你", "")
    feed.set_name_guess("Alice")
    feed.finish_caption("你好", 0)                  # 没开会话历史：没有句号，按原文找
    feed.set_name_guess("", 0, "你好", True)
    assert feed.rows[-1].speaker == ""


def test_real_names_beat_voice_numbers_but_not_known_voices():
    feed = PinFeed()
    row = _said(feed)
    feed.set_speaker("你好", "声音 1", "#fff", 5)
    feed.set_name_guess("Alice", 5, "你好", True)
    assert row.speaker == "Alice"
    feed.set_speaker("你好", "声音 1", "#fff", 5)   # 编号后到也不盖掉名字
    assert row.speaker == "Alice"
    feed.set_speaker("你好", "小艾", "#fff", 5, named=True)
    feed.set_name_guess("Alice", 5, "你好", True)
    assert row.speaker == "小艾"


def test_a_name_keeps_one_color_from_the_first_time_it_is_seen():
    """以前名牌先标上名字时没有颜色，等声音认出来才上色：每说完一句，字就白一下再变回来。"""
    feed = PinFeed()
    feed.update_caption("你", "")
    feed.set_provisional("Alice", "#c466a8", named=True)
    row = feed.rows[-1]
    assert (row.speaker, row.speaker_color) == ("Alice?", "#c466a8")
    feed.finish_caption("你好", 5)
    feed.set_name_guess("Alice", 5, "你好", True)
    assert (row.speaker, row.speaker_color) == ("Alice", "#c466a8")
    feed.set_speaker("你好", "Alice", "#c466a8", 5, named=True)
    assert row.speaker_color == "#c466a8"

    feed.set_name_guess("Bob")                      # 声音还不认识的人，名牌一标上就有颜色
    feed.update_caption("哦", "")
    first = feed.rows[-1].speaker_color
    assert first and first != "#c466a8"
    feed.finish_caption("哦哦", 6)
    feed.set_speaker("哦哦", "Bob", "#2fb67f", 6, named=True)
    assert feed.rows[-1].speaker_color == first     # 后来声音也认识了，颜色不换


def test_name_tag_uses_the_name_i_gave_that_person():
    feed = PinFeed()
    feed.know_person("小艾", "Alice", "#c466a8")
    row = _said(feed)
    feed.set_name_guess("Alice", 5, "你好", True)
    assert (row.speaker, row.speaker_color) == ("小艾", "#c466a8")
    assert feed.clear() is None and not feed._alias


def test_lines_said_at_the_same_time_each_take_the_tag_on_their_side():
    watch, say, out = _watch(_Reader("Alice", "Bobby"),
                             lambda: _frame((400, 0, CYAN), (1200, 1, CYAN)))
    say(0.0, 2)
    out.clear()
    watch.finish(1, "左边说的", -0.35, more=True)
    assert out == []
    watch.finish(2, "右边说的", 0.35)
    assert [(d["line"], d["name"]) for d in out] == [(1, "Alice"), (2, "Bobby")]


def test_two_people_talking_at_once_never_get_the_same_name():
    watch, say, out = _watch(_Reader("Alice"), lambda: _frame((800, 0, CYAN)))
    say(0.0, 2)
    out.clear()
    watch.finish(1, "偏一点", 0.06, more=True)
    watch.finish(2, "正对着", 0.0)
    assert [(d["line"], d["name"]) for d in out] == [(1, ""), (2, "Alice")]


@pytest.mark.parametrize("roster, plates, pan, reason", [
    ((), ((800, 0, CYAN),), 0.0, "房间名单是空的"),
    (("Alice",), None, 0.0, "拿不到画面"),
    (("Alice",), ((800, 0, None),), 0.0, "没有亮着的名牌"),
    (("Bobby",), ((800, 0, CYAN),), 0.0, "和名单对不上"),
    (("Alice",), ((200, 0, CYAN),), 0.4, "名单里有但方向不对"),
    (("Alice",), ((800, 1, CYAN),), 0.0, "名牌上读不出字"),
    (("Alice",), ((800, 0, CYAN),), 0.9, "声音在画面外"),
    (("Alice",), ((800, 0, CYAN),), 0.0, "对上名单"),
])
def test_the_log_says_where_each_line_got_stuck_and_has_no_names(caplog, roster, plates, pan,
                                                                  reason):
    caplog.set_level(logging.INFO)
    watch, say, _out = _watch(_Reader("Alice"), lambda: _frame(*plates) if plates else None,
                              roster)
    say(pan, 2)
    watch.finish(7, "你好")
    line = next(record.getMessage() for record in caplog.records
                if "第 7 句" in record.getMessage())
    named = reason == "对上名单"
    assert reason in line and ("标出来了" in line) == named, line
    assert reason in watch.summary() and f"标出名字 {int(named)} 句" in watch.summary()
    assert "Alice" not in caplog.text + watch.summary() and "你好" not in caplog.text


def test_a_line_too_short_to_look_at_is_logged_too(caplog):
    caplog.set_level(logging.INFO)
    watch, _say, _out = _watch(_Reader("Alice"), lambda: _frame((800, 0, CYAN)))
    watch.finish(3, "嗯")
    assert "第 3 句没标：没看画面" in caplog.text


def test_how_the_picture_was_taken_is_logged_when_it_changes(caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    view, how = vision_name.GameView(), ["抄屏幕"]
    monkeypatch.setattr(vision_name, "window_of", lambda _pids: 5 if how[0] else None)
    monkeypatch.setattr("lcsay.audio_process.pids_of", lambda _exe: {1})
    view._grabber = SimpleNamespace(grab=lambda _hwnd: _frame(), close=lambda: None)
    for one in ("抄屏幕", "抄屏幕", "向窗口要", ""):
        how[0] = view._grabber.how = one
        assert (view.grab() is None) == (not one)
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 3 and "抄屏幕，1600×900" in lines[0] and "没有窗口" in lines[2]
    assert view.how == {"抄屏幕": 2, "向窗口要": 1, "没有窗口或最小化了": 1}


def test_sound_without_a_direction_is_only_counted():
    watch, _say, out = _watch(_Reader("Alice"), lambda: _frame((800, 0, CYAN)))
    for _ in range(100):
        watch.flat(0.1)
    assert watch.looks == 0 and out == [] and "没有位置的声音 10 秒" in watch.summary()
    watch.reset()
    assert "没有位置的声音 0 秒" in watch.summary()


def test_a_broken_look_is_logged_once(caplog):
    def boom():
        raise OSError("画面坏了")

    watch, say, _out = _watch(_Reader("Alice"), boom)
    say(0.0, 3)
    failures = [record for record in caplog.records if "认名牌失败" in record.message]
    assert len(failures) == 1 and watch.looks > 1 and f"出错 {watch.looks}" in watch.summary()
