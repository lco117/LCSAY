"""通道出口分发：注册、多出口、无出口时静默丢弃。"""
from __future__ import annotations

from lcsay.router import ChannelRouter


def test_deliver_to_registered_sink():
    router = ChannelRouter()
    got: list[tuple[str, dict]] = []
    router.register("speaker", lambda text, meta: got.append((text, meta)))
    assert router.deliver("speaker", "  你好  ", {"channel": "speaker"}) is True
    assert got == [("你好", {"channel": "speaker"})]
    assert router.snapshot()["delivered"] == 1


def test_no_sink_drops_without_raising():
    router = ChannelRouter()
    assert router.deliver("speaker", "没人接") is False
    assert router.snapshot()["dropped"] == 1


def test_empty_text_is_ignored():
    router = ChannelRouter()
    calls: list[str] = []
    router.register("speaker", lambda text, meta: calls.append(text))
    assert router.deliver("speaker", "   ") is False
    assert calls == []


def test_multiple_sinks_all_receive():
    router = ChannelRouter()
    first: list[str] = []
    second: list[str] = []
    router.register("ocr", lambda text, meta: first.append(text))
    router.register("ocr", lambda text, meta: second.append(text))
    assert router.deliver("ocr", "屏幕上的字") is True
    assert first == ["屏幕上的字"] and second == ["屏幕上的字"]


def test_broken_sink_does_not_block_others():
    router = ChannelRouter()
    ok: list[str] = []

    def boom(text, meta):
        raise RuntimeError("窗口已经销毁")

    router.register("speaker", boom)
    router.register("speaker", lambda text, meta: ok.append(text))
    assert router.deliver("speaker", "还能出") is True
    assert ok == ["还能出"]


def test_register_is_idempotent_and_unregister_works():
    router = ChannelRouter()
    calls: list[str] = []

    def sink(text, meta):
        calls.append(text)

    router.register("speaker", sink)
    router.register("speaker", sink)
    router.deliver("speaker", "一条")
    assert calls == ["一条"]            # 同一个出口重复注册只送一次
    router.unregister("speaker", sink)
    assert router.has("speaker") is False
