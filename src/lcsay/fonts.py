"""界面字体：全部用 Windows 自带字体，按界面语言排优先级。

不随包带字体（两个字重的中日韩字体占安装包约 17 MB）。同一套字形排在最前面，
其余作为后备补齐别的文字：界面是日语时汉字用游黑的日式字形，中文界面用雅黑。
繁体字由雅黑覆盖，缺字时落到正黑。
"""

from __future__ import annotations

import sys

from .i18n import current_language

_ZH = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Microsoft JhengHei UI",
       "Yu Gothic UI", "Malgun Gothic")
_STACKS: dict[str, tuple[str, ...]] = {
    "zh": _ZH,
    "ja": ("Yu Gothic UI", "Meiryo UI", "Segoe UI", "Microsoft YaHei UI",
           "Microsoft JhengHei UI", "Malgun Gothic"),
    "ko": ("Malgun Gothic", "Segoe UI", "Microsoft YaHei UI", "Microsoft JhengHei UI",
           "Yu Gothic UI"),
}
#: 拉丁 / 西里尔文字的界面
_LATIN = ("Segoe UI", "Microsoft YaHei UI", "Microsoft JhengHei UI", "Yu Gothic UI",
          "Malgun Gothic")
#: 补 ✕ ↻ 这类正文字体没有的符号
SYMBOLS = "Segoe UI Symbol"

#: Linux 上各发行版常见的中日韩字体；一个都没有时由系统自己挑
_LINUX = {"zh": "SC", "ja": "JP", "ko": "KR"}
LINUX_SYMBOLS = "Noto Sans Symbols 2"

#: 1.1.x 之前随包带的字体：旧配置里记着它，换成当前的系统字体
RETIRED_FAMILIES = ("Noto Sans SC",)


def families(language: str | None = None) -> tuple[str, ...]:
    """某个界面语言的字体回退链（缺省取当前界面语言）。"""
    code = (language or current_language() or "zh").split("-")[0].lower()
    if sys.platform == "linux":
        return linux_families(code)
    return (*_STACKS.get(code, _LATIN), SYMBOLS)


def linux_families(code: str) -> tuple[str, ...]:
    region = _LINUX.get(code, "SC")
    cjk = (f"Noto Sans CJK {region}", f"Source Han Sans {region}", "WenQuanYi Micro Hei")
    order = (*cjk, "Noto Sans") if code in _LINUX else ("Noto Sans", *cjk)
    return (*order, "DejaVu Sans", LINUX_SYMBOLS)      # DejaVu 特别宽，放最后


def primary(language: str | None = None) -> str:
    return families(language)[0]
