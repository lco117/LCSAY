"""表格/展开面板的纯文本渲染（不建窗口，只测格式化）。"""

from __future__ import annotations

import pytest

from lcsay.i18n import current_language, set_language
from lcsay.ui_common import _chatbox_badge, _clock, _row_detail


@pytest.fixture(autouse=True)
def _chinese():
    previous = current_language()
    set_language("zh")
    yield
    set_language(previous)


def test_clock_formats_and_survives_garbage():
    assert len(_clock(0)) == 8 and _clock(0).count(":") == 2
    assert _clock(None) == "—"
    assert _clock("not-a-time") == "—"


def test_chatbox_badge():
    assert _chatbox_badge([]) == "—"
    assert _chatbox_badge([{"args": ["x"]}]) == "1 条"
    assert _chatbox_badge([{}, {}]) == "2 条（翻页）"


def test_row_detail_lists_every_payload():
    item = {"ts": 0, "stt_ms": 249, "translate_ms": 1120,
            "src": "原文一句", "dst": "una frase",
            "chatbox": [{"ts": 0, "address": "/chatbox/input",
                         "args": ["una frase", True, False]}]}
    text = _row_detail(item)
    assert "原文：原文一句" in text
    assert "译文：una frase" in text
    assert "STT 249 ms" in text and "1120 ms" in text
    assert "/chatbox/input" in text
    assert '"una frase"' in text


def test_row_detail_without_payloads_says_so():
    text = _row_detail({"ts": 0, "src": "a", "dst": "b"})
    assert "chatbox 报文：无" in text
    assert "STT — ms" in text
