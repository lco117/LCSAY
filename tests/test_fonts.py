"""界面字体全部走系统字体：按界面语言排序，旧配置里的内置字体名要换掉。"""

from __future__ import annotations

import sys

import pytest

from lcsay import fonts
from lcsay.pin_model import FONT_FAMILY, PinStyle


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 字体")
def test_stack_follows_ui_language():
    assert fonts.primary("zh") == "Microsoft YaHei UI"
    assert fonts.primary("ja") == "Yu Gothic UI"
    assert fonts.primary("ko") == "Malgun Gothic"
    assert fonts.primary("de") == "Segoe UI"
    for lang in ("zh", "en", "ja", "ko", "de", "es", "ru"):
        stack = fonts.families(lang)
        assert "Microsoft YaHei UI" in stack and stack[-1] == fonts.SYMBOLS


def test_retired_bundled_font_in_old_config_is_replaced():
    assert PinStyle(font_family="Noto Sans SC").normalized().font_family == FONT_FAMILY
    assert PinStyle(font_family="Consolas").normalized().font_family == "Consolas"
