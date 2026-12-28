from __future__ import annotations

import threading
import time

import numpy as np

from lcsay.stream_asr import (
    RollingConfig,
    RollingStreamASR,
    ends_sentence,
    inner_stops,
    likeness,
    longest_common_prefix,
    opening_gone,
    quiet_points,
    shared_tail,
)


class ScriptedAsr:
    """按调用次数返回递增前缀，模拟「越说越长」的识别结果。"""

    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.n = 0

    def try_transcribe(self, pcm):
        text = self.texts[min(self.n, len(self.texts) - 1)]
        self.n += 1

        class R:
            pass

        r = R()
        r.text = text
        return r


def test_longest_common_prefix():
    assert longest_common_prefix("今天天气", "今天天气不错") == "今天天气"
    assert longest_common_prefix("abc", "xyz") == ""
    assert longest_common_prefix("", "abc") == ""


def test_partial_splits_stable_and_tentative():
    asr = ScriptedAsr(["今天", "今天天气", "今天天气不错"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    parts: list[tuple[str, str]] = []
    rolling.on_partial = lambda s, t: parts.append((s, t))
    # 18 × 32 ms ≈ 576 ms 人声：既要越过 MIN_VOICED_MS(250 ms) 的闸，
    # 也要够跑满三次解码（前 250 ms 不解码）。
    for _ in range(18):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert parts
    stable, tentative = parts[-1]
    assert stable + tentative == "今天天气不错"
    assert stable.startswith("今天天气")


def test_silence_finalizes_sentence():
    asr = ScriptedAsr(["你好世界"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(8):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    rolling.poll(np.zeros(512 * 20, dtype=np.float32))
    assert finals == ["你好世界"]
    assert rolling.hypothesis == ""


def test_silence_threshold_is_honoured():
    """阈值是硬指标：不到 500 ms 静音不许定稿，到了才封句。"""
    asr = ScriptedAsr(["你好世界"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=500))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(10):                                     # 320 ms 人声，越过 250 ms 闸
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    for _ in range(12):                                     # 累计 384 ms 静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == []
    for _ in range(4):                                      # 累计 512 ms，越线
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == ["你好世界"]


def test_pure_silence_never_finalizes():
    """一直没人说话：不许解码、不许定稿。

    这是「什么都没说却一直冒『嗯。』」的回归测试 —— 模型对纯静音会幻觉出
    单个字的词，以前它在静音达标时照样解码并投递。
    """
    asr = ScriptedAsr(["嗯。"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=300))
    finals: list[str] = []
    partials: list[tuple[str, str]] = []
    rolling.on_final = finals.append
    rolling.on_partial = lambda s, t: partials.append((s, t))
    for _ in range(60):                     # 60 × 32 ms ≈ 1.9 s 纯静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == []
    assert partials == []
    assert asr.n == 0                       # 一次都没送进模型
    assert rolling.hypothesis == ""


def test_short_blip_is_not_a_sentence():
    """一声咳嗽（< 250 ms）之后安静下来：不算一句，不投递。"""
    asr = ScriptedAsr(["嗯。"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50,
                                                  min_decode_ms=50,
                                                  min_silence_ms=300))
    finals: list[str] = []
    dropped: list[int] = []
    rolling.on_final = finals.append
    rolling.on_empty = lambda: dropped.append(1)
    for _ in range(3):                      # 96 ms 杂音
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    for _ in range(20):                     # 640 ms 静音
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == [] and dropped         # 说一声：这段没有字


def test_voice_without_words_is_reported_as_empty():
    """笑了一阵，够响够长，但什么字都没认出来。"""
    rolling = RollingStreamASR(ScriptedAsr([""]), RollingConfig(
        live=False, step_ms=50, min_decode_ms=50, min_silence_ms=300))
    finals: list[str] = []
    dropped: list[int] = []
    rolling.on_final = finals.append
    rolling.on_empty = lambda: dropped.append(1)
    for _ in range(30):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert dropped == []
    for _ in range(12):
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert finals == [] and dropped == [1]


def test_window_overflow_forces_final():
    asr = ScriptedAsr(["很长的一句话"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=50, max_window_s=0.5,
                                                 min_decode_ms=50, min_silence_ms=10_000))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(40):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert rolling.forced_final >= 1
    assert finals


class FakeVad:
    """按块序号给出人声概率：voiced(i) 为真则 0.9，否则 0.05。"""

    def __init__(self, voiced) -> None:
        self.voiced = voiced
        self.i = 0

    def probability(self, block):
        p = 0.9 if self.voiced(self.i) else 0.05
        self.i += 1
        return p


def _vad_rolling(voiced, **cfg):
    asr = ScriptedAsr(["甲乙丙丁"])
    conf = RollingConfig(live=False, step_ms=100, min_decode_ms=100, **cfg)
    return RollingStreamASR(asr, conf, vad=FakeVad(voiced))


def test_vad_background_noise_does_not_block_finalize():
    # 背景音乐一直很响（RMS 远高于阈值），但 VAD 说中间 30 块（~1 s）没人说话
    rolling = _vad_rolling(lambda i: i < 20)
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(50):
        rolling.poll(np.full(512, 0.2, dtype=np.float32))
    assert finals == ["甲乙丙丁"]


def test_vad_valley_cut_keeps_all_audio():
    # 说 0~99 块，第 60~69 块是缝，之后继续说；窗口上限 ~2.5 s 强切
    rolling = _vad_rolling(lambda i: not (60 <= i < 70), max_window_s=2.5, min_silence_ms=2000)
    finals: list[str] = []
    audios: list[int] = []
    rolling.on_final = lambda t: (finals.append(t), audios.append(rolling.final_audio.size))
    total = 0
    for _ in range(90):
        rolling.poll(np.full(512, 0.2, dtype=np.float32))
        total += 512
    assert rolling.valley_cuts >= 1
    assert finals
    # 切点落在缝里（60~69 块之间），前半句不会把后面的话也吞进去
    assert 60 * 512 <= audios[0] <= 70 * 512
    assert audios[0] + rolling._ring_samples == total


def test_without_vad_forced_cut_is_unchanged():
    asr = ScriptedAsr(["甲乙丙丁"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100,
                                                  max_window_s=1.0))
    for _ in range(60):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert rolling.forced_final >= 1
    assert rolling.valley_cuts == 0


# ---------------------------------------------------------------- 省资源（不动定稿）
class TimedAsr(ScriptedAsr):
    """解码「耗时」可控：把 time.time 往前拨，不真的睡。"""

    def __init__(self, texts, cost_s, clock):
        super().__init__(texts)
        self.cost_s, self.clock = cost_s, clock

    def try_transcribe(self, pcm):
        self.clock[0] += self.cost_s
        return super().try_transcribe(pcm)

    def transcribe(self, pcm):
        return self.try_transcribe(pcm)


def test_pause_mid_sentence_skips_preview_but_final_still_decodes():
    asr = ScriptedAsr(["你好", "你好世界", "你好世界啊"])
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100,
                                                  min_silence_ms=800, max_duty=1.0))
    finals: list[str] = []
    rolling.on_final = finals.append
    for _ in range(12):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    calls = asr.n
    for _ in range(15):                                  # 480 ms 停顿，不到定稿阈值
        rolling.poll(np.zeros(512, dtype=np.float32))
    assert asr.n == calls and rolling.idle_skips > 0     # 停顿里没重解
    for _ in range(4):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    rolling.poll(np.zeros(512 * 30, dtype=np.float32))
    assert asr.n > calls                                 # 又开口就接着解，定稿照样整句解
    assert len(finals) == 1 and finals[0]


def test_duty_cap_stretches_gap_with_decode_time(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("lcsay.stream_asr.time.time", lambda: clock[0])
    asr = TimedAsr(["一"], cost_s=0.3, clock=clock)
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100,
                                                  max_duty=0.25))
    assert rolling.gap_ms() == 100                       # 还没解过：按 step
    for _ in range(12):
        rolling.poll(np.full(512, 0.05, dtype=np.float32))
    assert round(rolling.last_infer_ms) == 300
    first = rolling.gap_ms()
    assert first > 100                       # 解一次 300 ms，占空比 25%：要等 900 ms 往上
    rolling.feed_sync(np.full(rolling._ring_samples, 0.05, dtype=np.float32))
    assert round(rolling.gap_ms()) == round(first * 2)   # 窗口翻倍，预计耗时也翻倍
    rolling.cfg.max_duty = 1.0
    assert rolling.gap_ms() == 100                       # 1 = 不限
    rolling.cfg.max_duty = 0.25
    rolling._clear()
    assert rolling.gap_ms() == 100                       # 新一句开头窗口空：按 step 快刷


def test_duty_cap_cuts_preview_passes_not_finals(monkeypatch):
    def run(duty):
        clock = [0.0]
        monkeypatch.setattr("lcsay.stream_asr.time.time", lambda: clock[0])
        asr = TimedAsr(["好"], cost_s=0.2, clock=clock)
        rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100,
                                                      min_decode_ms=100, max_duty=duty))
        finals: list[str] = []
        rolling.on_final = finals.append
        for _ in range(60):
            rolling.poll(np.full(512, 0.05, dtype=np.float32))
        rolling.poll(np.zeros(512 * 30, dtype=np.float32))
        return rolling.passes, finals

    loose, loose_finals = run(1.0)
    tight, tight_finals = run(0.25)
    assert tight < loose
    assert tight_finals == loose_finals == ["好"]


def test_worker_survives_an_error_and_keeps_recognizing():
    """一轮里抛了 MemoryError：识别线程不能就此死掉，后面的音频照常处理。"""
    rolling = RollingStreamASR(ScriptedAsr(["你好"]),
                               RollingConfig(live=True, step_ms=50, min_decode_ms=100))
    real = rolling._push
    state = {"boom": True, "seen": 0}

    def flaky(chunk):
        if state["boom"]:
            state["boom"] = False
            raise MemoryError("没内存了")
        state["seen"] += 1
        real(chunk)

    rolling._push = flaky                                 # type: ignore[method-assign]
    rolling.start()
    try:
        for _ in range(5):
            rolling.feed(np.full(512, 0.05, dtype=np.float32))
        deadline = __import__("time").monotonic() + 5.0
        while state["seen"] < 4 and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.02)
    finally:
        rolling.stop()
    assert rolling.worker_errors == 1
    assert state["seen"] >= 4


def test_feed_drops_the_oldest_audio_beyond_one_minute():
    rolling = RollingStreamASR(ScriptedAsr(["x"]), RollingConfig(live=False))
    second = 16000
    for value in range(75):                               # 没有 worker 在消费：队只会越攒越多
        rolling.feed(np.full(second, value, dtype=np.float32))
    assert rolling.dropped_samples == 15 * second
    assert rolling._q.qsize() == 60
    assert rolling._q.get_nowait()[0] == 15               # 丢的是最早那 15 秒


class HeardAsr:
    """识别结果由音频本身决定：`hear(pcm)`。"""

    def __init__(self, hear) -> None:
        self.hear = hear
        self.sizes: list[int] = []

    def transcribe(self, pcm):
        self.sizes.append(pcm.size)
        text = self.hear(pcm)

        class R:
            pass

        r = R()
        r.text = text
        return r


BLOCK = 512


def _talk(rolling, *spans):
    """按 (块数, 音量) 一块一块喂。"""
    for count, loud in spans:
        for _ in range(count):
            rolling.poll(np.full(BLOCK, loud, dtype=np.float32))


def test_a_cut_whose_first_half_is_empty_does_not_send_the_text_twice():
    """换人处切开，前半段认不出字：手里的字是后半段的，不能先发一遍、下一句再重复一遍。"""
    asr = HeardAsr(lambda pcm: "" if pcm.size <= 25 * BLOCK else "我装日本人")
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    finals: list[str] = []
    rolling.on_final = finals.append
    _talk(rolling, (50, 0.05))
    assert rolling.hypothesis == "我装日本人"
    assert rolling.cut_at(20 * BLOCK)
    _talk(rolling, (12, 0.05))
    assert rolling.turn_cuts == 1 and finals == []
    _talk(rolling, (20, 0.0))
    assert finals == ["我装日本人"]


def _two_people(pcm):
    """音量 0.05 的是前一个人，0.08 的是后一个人；谁的声音在里面就认出谁的话。"""
    words = ("我装日本人，" if (abs(pcm - 0.05) < 0.001).any() else "",
             "还是个换手怕撸" if (abs(pcm - 0.08) < 0.001).any() else "")
    return "".join(words)


def _cut_events(hear, *spans, at):
    """说完 `spans` 后在第 `at` 块切开。返回 (切开那一刻发出的事件, 识别器)。"""
    asr = HeardAsr(hear)
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100))
    events: list[tuple[str, ...]] = []
    rolling.on_partial = lambda stable, tentative: events.append(("预览", stable, tentative))
    rolling.on_final = lambda text: events.append(("定稿", text))
    _talk(rolling, *spans)
    assert rolling.cut_at(at * BLOCK)
    events.clear()
    asr.sizes.clear()
    rolling._pass()
    assert rolling.turn_cuts == 1
    return events, rolling


def test_the_next_line_appears_the_moment_a_change_of_speaker_cuts_the_sentence():
    """换人切开：后半句的字跟着前半句定稿一起挪到下一行，中间不能先消失。"""
    events, rolling = _cut_events(_two_people, (30, 0.05), (20, 0.08), at=30)
    assert events[-2:] == [("定稿", "我装日本人，"), ("预览", "还是个换手怕撸", "")]
    asr = rolling._asr
    passes = len(asr.sizes)
    _talk(rolling, (6, 0.0))                    # 没有新的人声：不用再认一遍
    assert len(asr.sizes) == passes


def test_words_first_heard_after_the_cut_are_still_a_guess():
    """切开前的预览里没有的字，挪过去照样算「还在猜」。"""
    def hear(pcm):
        return "我装日本人，" if (abs(pcm - 0.05) < 0.001).any() else "反正我现在不干直播了"

    events, _rolling = _cut_events(hear, (30, 0.05), (20, 0.08), at=30)
    assert events[-1] == ("预览", "", "反正我现在不干直播了")


def test_a_second_half_without_any_voice_is_not_recognized():
    events, rolling = _cut_events(_two_people, (30, 0.05), (9, 0.0), at=30)
    assert events[-1] == ("定稿", "我装日本人，")
    assert rolling._asr.sizes == [30 * BLOCK]   # 只认了前半段


def test_shared_tail_needs_more_than_a_stray_character():
    assert shared_tail("想念想到蝴蝶飞低。六六六，还是", "六六六，还是个换手") == "六六六，还是"
    assert shared_tail("嗯，我不知道", "嗯，所以就这样玩") == ""
    assert shared_tail("", "六六六") == shared_tail("六六六", "") == ""


def test_a_requested_cut_does_not_wait_for_the_next_preview():
    """预览间隔很长时，换人一样马上切开。"""
    rolling = RollingStreamASR(HeardAsr(_two_people),
                               RollingConfig(live=True, step_ms=60_000, min_decode_ms=100))
    finals: list[str] = []
    done = threading.Event()
    rolling.on_final = lambda text: (finals.append(text), done.set())
    rolling.start()
    try:
        for count, loud in ((30, 0.05), (20, 0.08)):
            for _ in range(count):
                rolling.feed(np.full(BLOCK, loud, dtype=np.float32))
        deadline = time.monotonic() + 5.0
        while rolling.total_in < 50 * BLOCK and time.monotonic() < deadline:
            time.sleep(0.01)
        assert rolling.cut_at(30 * BLOCK)
        assert done.wait(5.0)
    finally:
        rolling.on_final = None
        rolling.stop()
    assert finals == ["我装日本人，"]


def _overwritten(pcm):
    """前 45 块说第一句，后面的人插进来；整段一起认时第一句被盖掉。"""
    if pcm[0] < 0.02:
        return "我点快餐，那老板跟我说"
    return "一句话都翻译不出来" if pcm.size <= 90 * BLOCK else "我点快餐，那老板跟"


def test_a_sentence_lost_in_the_final_pass_is_brought_back():
    asr = HeardAsr(_overwritten)
    rolling = RollingStreamASR(asr, RollingConfig(live=False, step_ms=100, min_decode_ms=100,
                                                  max_window_s=30, rescue_lost=True))
    finals: list[tuple[str, int]] = []
    lines: list[str] = []
    rolling.on_final = lambda text: finals.append((text, rolling.final_audio.size))
    rolling.on_partial = lambda stable, tentative: lines.append(stable + tentative)
    _talk(rolling, (45, 0.05), (6, 0.008), (80, 0.05), (20, 0.0))
    assert [text for text, _size in finals] == ["一句话都翻译不出来", "我点快餐，那老板跟我说"]
    assert 40 * BLOCK <= finals[0][1] <= 51 * BLOCK           # 切在两句之间安静的地方
    assert lines[-1] == "我点快餐，那老板跟我说"                 # 第二句先有自己的一行
    assert rolling.rescued == 1


def test_nothing_is_cut_unless_a_sentence_was_really_lost():
    """改几个字、换标点都不算丢；没打开这个开关的通道（麦克风）完全照旧。"""
    def reworded(pcm):
        return "今天天气真不错" if pcm.size <= 60 * BLOCK else "今天天气真不赖，我们出去玩"

    for hear, rescue in ((reworded, True), (_overwritten, False)):
        asr = HeardAsr(hear)
        rolling = RollingStreamASR(asr, RollingConfig(
            live=False, step_ms=100, min_decode_ms=100, max_window_s=30, rescue_lost=rescue))
        finals: list[str] = []
        rolling.on_final = finals.append
        _talk(rolling, (45, 0.05), (6, 0.008), (80, 0.05), (20, 0.0))
        assert len(finals) == 1 and rolling.rescued == 0


def test_the_same_words_heard_differently_are_not_a_lost_sentence():
    """整句改认成了别的，字数差不多：不是丢字，照整段识别的结果来。"""
    def changed(pcm):
        if pcm[0] < 0.02:
            return "哔哔哔"
        return "把看不见穿到心里面了" if pcm.size <= 90 * BLOCK else "我客厅放四点半哔哔哔嘟嘟"

    rolling = RollingStreamASR(HeardAsr(changed), RollingConfig(
        live=False, step_ms=100, min_decode_ms=100, max_window_s=30, rescue_lost=True))
    finals: list[str] = []
    rolling.on_final = finals.append
    _talk(rolling, (45, 0.05), (6, 0.008), (80, 0.05), (20, 0.0))
    assert finals == ["我客厅放四点半哔哔哔嘟嘟"] and rolling.rescued == 0


def test_a_lost_sentence_that_cannot_be_found_again_leaves_the_final_alone():
    def gone(pcm):
        # 只有整窗预览时认出来过；回头单独认前半段，怎么也认不出那句
        if pcm.size == rolling._ring_samples and pcm.size <= 60 * BLOCK:
            return "一句话都翻译不出来"
        return "我点快餐，那老板跟"

    rolling = RollingStreamASR(HeardAsr(gone), RollingConfig(
        live=False, step_ms=100, min_decode_ms=100, max_window_s=30, rescue_lost=True))
    finals: list[str] = []
    rolling.on_final = finals.append
    _talk(rolling, (45, 0.05), (6, 0.008), (80, 0.05), (20, 0.0))
    assert finals == ["我点快餐，那老板跟"] and rolling.rescued == 0


def _wiped_by(second):
    """前一个人 0.05、后一个人 0.08：两个声音混在一窗里时，只认得出后一个人的话 `second`。"""
    def hear(pcm):
        first = (abs(pcm - 0.05) < 0.001).any()
        return second if (abs(pcm - 0.08) < 0.001).any() else "想你想得昏天黑地" if first else ""
    return hear


def _heard(hear, *spans, rescue=True, step_ms=100, max_window_s=30):
    asr = HeardAsr(hear)
    rolling = RollingStreamASR(asr, RollingConfig(
        live=False, step_ms=step_ms, min_decode_ms=100, max_window_s=max_window_s,
        rescue_lost=rescue))
    events: list[tuple[str, str]] = []
    rolling.on_partial = lambda stable, tentative: events.append(("预览", stable + tentative))
    rolling.on_final = lambda text: events.append(("定稿", text))
    _talk(rolling, *spans)
    return events, rolling


def _finals(events):
    return [text for kind, text in events if kind == "定稿"]


def test_a_sentence_wiped_by_the_next_speaker_is_kept_and_the_next_line_starts_at_once():
    """后一个人刚开口，前一句就从预览里整段没了：当场留住它，后一个人的话直接在下一行。"""
    events, rolling = _heard(_wiped_by("六六六"), (45, 0.05), (6, 0.008), (20, 0.08))
    first = events.index(("定稿", "想你想得昏天黑地"))
    assert all(text == "想你想得昏天黑地" for _kind, text in events[:first])    # 中间没有消失过
    assert events[first + 1] == ("预览", "六六六")
    assert rolling.rescued == 1
    _talk(rolling, (20, 0.0))
    assert _finals(events) == ["想你想得昏天黑地", "六六六"]


def test_a_wiped_sentence_is_kept_however_long_the_next_one_is():
    """机器忙、预览隔得久：下一次再看时，后一个人已经说了和前一句差不多长的话。"""
    events, rolling = _heard(_wiped_by("六六六还是个换手怕撸啊哈哈"),
                             (45, 0.05), (6, 0.008), (30, 0.08), (20, 0.0), step_ms=1400)
    assert _finals(events) == ["想你想得昏天黑地", "六六六还是个换手怕撸啊哈哈"]
    assert rolling.rescued == 1


def test_a_sentence_wiped_when_the_time_limit_cuts_the_window_is_kept_too():
    """一口气说到时长上限会强制切开，走的是另一条路：盖掉的那句一样要留住。"""
    asr = HeardAsr(_wiped_by("六六六还是个换手怕撸啊哈哈"))
    rolling = RollingStreamASR(asr, RollingConfig(live=False, min_decode_ms=100, rescue_lost=True))
    events: list[tuple[str, str]] = []
    rolling.on_partial = lambda stable, tentative: events.append(("预览", stable + tentative))
    rolling.on_final = lambda text: events.append(("定稿", text))
    for count, loud in ((45, 0.05), (6, 0.008), (30, 0.08), (6, 0.008), (20, 0.08)):
        rolling._push(np.full(BLOCK * count, loud, dtype=np.float32))
        if len(events) == 0:
            rolling._decode_now()               # 只有第一句说完时看过一眼
    rolling._split_at(84 * BLOCK)
    assert _finals(events) == ["想你想得昏天黑地", "六六六还是个换手怕撸啊哈哈"]
    assert rolling.rescued == 1
    assert rolling._ring_samples == 23 * BLOCK  # 切点后面的声音一点没少，留给下一句


def test_a_sentence_heard_differently_is_not_taken_for_a_wiped_one():
    """同一句话越听越改：整窗的开头在两半里都找不到，说明不是丢了一句，不切。"""
    def hear(pcm):
        if not (abs(pcm - 0.05) < 0.001).any():
            return "可以放生吗"
        return "就你手机上的蝴蝶" if pcm.size <= 52 * BLOCK else "嗯嗯嗯这个灯笼可以放生吗"

    events, rolling = _heard(hear, (45, 0.05), (6, 0.008), (8, 0.08))
    assert _finals(events) == [] and rolling.rescued == 0
    assert events[-1] == ("预览", "嗯嗯嗯这个灯笼可以放生吗")


def test_the_microphone_never_spends_time_looking_for_a_wiped_sentence():
    events, rolling = _heard(_wiped_by("六六六"), (45, 0.05), (6, 0.008), (20, 0.08), (20, 0.0),
                             rescue=False)
    assert _finals(events) == ["六六六"] and rolling.rescued == 0
    sizes = rolling._asr.sizes
    assert sizes == sorted(sizes)               # 每次都是整窗，没有回头去认前半段


def test_opening_gone_only_when_a_whole_opening_disappears():
    song = "想你想得昏天黑地"
    assert opening_gone(song + "六六六", "六六六还是个换手")
    assert opening_gone(song, "六六六")
    assert not opening_gone(song, song + "我就")
    assert not opening_gone(song, "想你想得红天黑地我就")      # 改了几个字
    assert not opening_gone("嗯我靠", "你要小心")               # 太短，说不准是不是丢了


def test_likeness_ignores_a_stray_character():
    assert likeness("想你想得昏天黑地，我就", "想你想得昏天黑地") == 1.0
    assert likeness("六六六，还是你", "想你想得昏天黑地") == 0.0
    assert likeness("", "想你") == 0.0


def test_quiet_points_are_found_even_when_much_of_the_window_is_silent():
    """纯静音占了一大半时，说话中间的停顿照样算安静处；一样响的声音里没有安静处。"""
    talk, hush = np.full(BLOCK * 30, 0.05, np.float32), np.zeros(BLOCK * 12, np.float32)
    window = np.concatenate([talk, hush, talk, hush, hush, hush])
    points = [point // BLOCK for point in quiet_points(window, 1600, window.size)]
    assert points and 30 <= points[0] < 42
    even = np.full(BLOCK * 60, 0.05, np.float32)
    assert quiet_points(even, 1600, even.size) == []


def test_latin_words_need_more_letters_to_count_as_recognized():
    from lcsay.stream_asr import contains_most, letters_of, weight_of

    assert weight_of("翻译不出来") == 5.0
    assert weight_of("hello") < 5.0 <= weight_of("hellomyfriend")
    assert letters_of("Hello, 世界！2") == "hello世界2"
    assert contains_most("我点快餐那老板", "我点个快餐") and not contains_most("", "你好")


def test_each_line_says_where_in_the_audio_it_ended():
    rolling = RollingStreamASR(ScriptedAsr(["甲说的话", "乙说的话"]), RollingConfig(
        live=False, step_ms=50, min_decode_ms=50, min_silence_ms=10_000))
    ends: list[int] = []
    rolling.on_final = lambda _t: ends.append(rolling.final_end)
    for _ in range(60):
        rolling._push(np.full(512, 0.05, dtype=np.float32))
    rolling._split_at(40 * 512)
    assert ends == [40 * 512]                           # 到切点为止，不是到现在
    rolling._finalize()
    assert ends == [40 * 512, 60 * 512]


def test_a_stop_in_the_middle_is_not_a_decimal_point_or_an_abbreviation():
    def heads(text):
        return [text[:at] for at in inner_stops(text)]

    assert heads("我去了。然后呢？好") == ["我去了。然后呢？", "我去了。"]
    assert heads("Mr. Smith paid 3.5 dollars. Then he left") == ["Mr. Smith paid 3.5 dollars."]
    assert heads("Well... I am not sure") == [] and heads("只有一句。") == []
    assert ends_sentence("好的。") and ends_sentence("Really? ") and not ends_sentence("and then")
    assert not ends_sentence("Hmm...")


FIRST, SECOND = "我们先去吃晚饭然后再回来看电影。", "他说那家店特别好吃一定要去"


def _speech(first, second):
    """0.05 是第一句、0.08 是第二句，每 5 块认出一个字；停顿是 0.008。"""
    def hear(pcm):
        def said(text, loud):
            count = int((abs(pcm - loud) < 0.001).sum()) // (5 * BLOCK)
            return text if count >= len(text) - 1 else text[:count]
        return said(first, 0.05) + said(second, 0.08)
    return hear


def _long(hear, *spans, long_s=3.0, max_window_s=30.0, judge=None, trust_stop=True):
    rolling = RollingStreamASR(HeardAsr(hear), RollingConfig(
        live=False, step_ms=100, min_decode_ms=100, max_window_s=max_window_s, long_s=long_s,
        trust_stop=trust_stop))
    rolling.turn_end = judge
    finals: list[tuple[str, int]] = []
    rolling.on_final = lambda text: finals.append((text, rolling.final_audio.size // BLOCK))
    _talk(rolling, *spans)
    return finals, rolling


def test_a_long_run_is_cut_where_a_sentence_ended():
    finals, rolling = _long(_speech(FIRST, SECOND), (75, 0.05), (6, 0.008), (40, 0.08))
    assert [text for text, _blocks in finals] == [FIRST]
    assert 75 <= finals[0][1] <= 81                     # 切在两句之间的停顿里
    # 后一句留在窗口里接着认
    assert rolling.stop_cuts == 1
    assert SECOND.startswith(rolling.hypothesis) and len(rolling.hypothesis) >= 6


def test_a_run_that_is_not_long_or_whose_stop_is_unsure_is_left_alone():
    spans = (75, 0.05), (6, 0.008), (40, 0.08)
    assert _long(_speech(FIRST, SECOND), *spans, long_s=0.0)[0] == []       # 关着：不管
    assert _long(_speech(FIRST, SECOND), *spans, long_s=20.0)[0] == []

    def unsure(pcm):                                    # 单独认前半段时是另外的话：切不准
        whole = _speech(FIRST, SECOND)(pcm)
        return whole if (abs(pcm - 0.08) < 0.001).any() else "完全是别的意思听不明白"

    finals, rolling = _long(unsure, *spans)
    assert finals == [] and rolling.stop_cuts == 0
    assert len(rolling._stops_tried) == 1               # 同一个句号不反复试


def test_a_window_that_fills_up_without_a_stop_is_cut_at_a_comma():
    comma = FIRST[:-1] + "，"
    finals, _rolling = _long(_speech(comma, SECOND), (75, 0.05), (6, 0.008), (60, 0.08),
                             max_window_s=4.0)
    assert finals[0][0] == comma and 75 <= finals[0][1] <= 81


def test_a_long_run_that_pauses_at_a_full_stop_does_not_wait_for_the_tone():
    asked = []

    def unfinished(pcm):
        asked.append(pcm.size)
        return 0.1

    long = _speech(FIRST, "")
    finals, rolling = _long(long, (110, 0.05), (12, 0.0), judge=unfinished)
    assert [text for text, _blocks in finals] == [FIRST]
    assert asked == [] and rolling.stop_ends == 1
    # 还没说到句号、或者说得不久：照旧听语气
    for hear, spans in ((_speech(FIRST[:-1], ""), (110, 0.05)), (long, (80, 0.05))):
        finals, rolling = _long(hear, spans, (12, 0.0), judge=unfinished)
        assert finals == [] and rolling.holds == 1


def test_the_microphone_still_listens_to_the_tone_at_a_full_stop():
    """停下来想词时识别也会补一个句号：只有我一个人在说，照旧听语气。"""
    asked = []

    def unfinished(pcm):
        asked.append(pcm.size)
        return 0.1

    finals, rolling = _long(_speech(FIRST, ""), (110, 0.05), (12, 0.0), judge=unfinished,
                            trust_stop=False)
    assert finals == [] and len(asked) == 1 and rolling.holds == 1


def test_only_the_first_half_of_a_cut_sentence_is_marked():
    rolling = RollingStreamASR(HeardAsr(_speech(FIRST, SECOND)), RollingConfig(
        live=False, step_ms=100, min_decode_ms=100, max_window_s=30.0, long_s=3.0))
    seen: list[tuple[str, bool]] = []
    rolling.on_final = lambda text: seen.append((text, rolling.final_cut))
    _talk(rolling, (75, 0.05), (6, 0.008), (75, 0.08), (12, 0.0))
    assert seen == [(FIRST, True), (SECOND, False)]


def test_without_a_vad_a_full_window_is_cut_at_the_quietest_spot():
    """没有句号也没有逗号：切在后半段声音最轻的地方，后半截留着接着认，不劈开一个词。"""
    first, second = FIRST[:-1], SECOND
    finals, rolling = _long(_speech(first, second), (75, 0.05), (6, 0.008), (60, 0.08),
                            max_window_s=4.0)
    assert finals[0][0] == first and 75 <= finals[0][1] <= 81
    assert rolling.valley_cuts == 1 and second.startswith(rolling.hypothesis)


def test_a_backlog_is_still_split_at_the_time_limit():
    """识别卡住几十秒后声音一口气进来：不能全攒成一句。"""
    rolling = RollingStreamASR(ScriptedAsr(["你好世界"]), RollingConfig(
        step_ms=300, min_decode_ms=100, max_window_s=1.0))
    sizes: list[int] = []
    rolling.on_final = lambda _text: sizes.append(rolling.final_audio.size)
    for _ in range(200):                                # 6.4 秒，一下子全放进去
        rolling.feed(np.full(BLOCK, 0.05, dtype=np.float32))
    rolling.start()
    deadline = time.monotonic() + 5.0
    while rolling._queued and time.monotonic() < deadline:
        time.sleep(0.01)
    rolling.stop()
    assert len(sizes) >= 6 and max(sizes) <= 1.2 * 16000
