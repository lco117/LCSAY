"""流式识别上屏：气泡内容与节流，默认关闭。"""

from __future__ import annotations

from lcsay import outputs
from lcsay.settings import Settings


def test_the_old_raw_recognition_switch_is_gone():
    assert not hasattr(Settings(), "chatbox_live_asr")
    assert Settings().partial_translate is False                # 实时上屏只跟「边说边翻」走


def test_live_text_without_ellipsis_for_pairs():
    assert outputs.live_text("Hello (你好)", ellipsis=False) == "Hello (你好)"


def test_live_text_keeps_the_translation_when_it_fits():
    assert outputs.live_text("今天天气") == "今天天气…"
    assert outputs.live_text("然后呢", "こんにちは (你好)") == "こんにちは (你好)\n然后呢…"
    long = outputs.live_text("啊" * 200, "译文")
    assert len(long) == outputs.MAX_CHARS and long.startswith("…") and long.endswith("啊…")


def test_live_updates_are_throttled_and_do_not_delay_messages(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(outputs.time, "monotonic", lambda: clock[0])
    sent: list[list] = []
    sender = outputs.ChatboxSender()
    sender._client = type("C", (), {"send_message": lambda _s, _a, args: sent.append(args)})()
    assert sender.live("一…")
    clock[0] += 0.5
    assert not sender.live("一二…")
    clock[0] += 2.0
    assert sender.live("一二三…") and sent[-1] == ["一二三…", True, False]
    assert sender._last_send == 0.0                      # 正式消息的计时没被动过


def test_live_gap_is_configurable_and_repeats_are_skipped(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(outputs.time, "monotonic", lambda: clock[0])
    sent: list[list] = []
    sender = outputs.ChatboxSender()
    sender._client = type("C", (), {"send_message": lambda _s, _a, args: sent.append(args)})()
    sender.live_gap = 0.5
    assert sender.live("一")
    clock[0] += 0.6
    assert not sender.live("一")                         # 一样的字不重复发
    assert sender.live("一二") and len(sent) == 2
    clock[0] += 0.1
    sender.live_gap = 0.0                                # 再小也有下限
    assert not sender.live("一二三")


def test_live_chatbox_defaults_on():
    assert Settings().live_chatbox is True
