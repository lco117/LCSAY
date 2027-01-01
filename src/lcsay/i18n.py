"""界面多语言（i18n）。

约定：
- **msgid 就是中文原文**。代码里所有界面文案都写成 `tr("中文原文")`，
  目录里查不到就原样返回 —— 漏翻的地方退化成中文，不会出现空字符串或 key。
- 带变量的文案用 `{}` 占位，调用处 `tr("已加载 · {backend}", backend=...)`。
- 切换语言不需要重启：`set_language()` 之后 App 重建一次界面（`_apply_theme` 的
  同一条路径），所有文案重新取一遍。
- 语言包用到才读：平时只装着当前界面语言那一份。

当前支持 7 种界面语言：中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Mapping
from importlib import resources

log = logging.getLogger("i18n")

#: 兜底语言：非法/缺失的 ui_lang 一律退回英文（第一次打开的人多半还没选过语言）
DEFAULT = "en"

# 界面语言清单（code, 该语言自己的写法）
LANGUAGES: list[tuple[str, str]] = [
    ("zh", "中文"),
    ("en", "English"),
    ("ja", "日本語"),
    ("de", "Deutsch"),
    ("ko", "한국어"),
    ("es", "Español"),
    ("ru", "Русский"),
]

_current = DEFAULT


def _load(code: str) -> dict[str, str]:
    """读 `locales/<code>.json`：每个语言一个文件，键是中文 msgid，值是译文。

    缺文件 / 坏 JSON 只记日志并退化成空表（界面回落到中文原文），不让启动失败。
    """
    if code == "zh" or code not in dict(LANGUAGES):      # 中文就是原文，没有语言包
        return {}
    base = resources.files(__package__ or "lcsay").joinpath("locales")
    try:
        data = json.loads(base.joinpath(f"{code}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("界面语言包 %s 读取失败：%s", code, e)
        return {}
    return {str(k): str(v) for k, v in data.items()}


class _Catalog(dict[str, dict[str, str]]):
    """语言代码 → 译文表，用到哪种语言才读哪一份（六份全读要几十毫秒，还一直占着内存）。"""

    def __missing__(self, code: str) -> dict[str, str]:
        table = self[code] = _load(code)
        return table


CATALOG = _Catalog()



#: Windows 语言号的主语言部分（LANGID & 0x3FF）-> 界面语言
_PRIMARY_LANG = {0x04: "zh", 0x09: "en", 0x11: "ja", 0x07: "de", 0x12: "ko", 0x0A: "es", 0x19: "ru"}


def _language_from_env(env: Mapping[str, str]) -> str:
    """Linux 的显示语言，按 gettext 的先后顺序看这几个环境变量。"""
    locale = next((env[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if env.get(k)), "")
    if locale.split(".")[0] in ("", "C", "POSIX"):
        return DEFAULT
    for item in [*env.get("LANGUAGE", "").split(":"), locale]:
        code = re.split(r"[_.@]", item)[0].lower()
        if code in _PRIMARY_LANG.values():
            return code
    return DEFAULT


def system_language() -> str:
    """系统的显示语言对应哪种界面语言；不在清单里、或拿不到就是英文。

    只看显示语言，不看时区和区域格式：同一个时区里语言差得远。
    """
    if sys.platform == "linux":
        return _language_from_env(os.environ)
    try:
        import ctypes

        langid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    except (AttributeError, OSError, ValueError):
        return DEFAULT
    return _PRIMARY_LANG.get(langid & 0x3FF, DEFAULT)


def available_languages() -> list[tuple[str, str]]:
    """界面语言清单：[(code, 该语言自己的写法), ...]。"""
    return list(LANGUAGES)


def normalize(code: str | None) -> str:
    code = (code or "").strip().lower()
    return code if code in dict(LANGUAGES) else DEFAULT


def set_language(code: str | None) -> str:
    """切界面语言；返回实际生效的 code（非法值退回中文）。"""
    global _current
    _current = normalize(code)
    log.info("界面语言：%s", _current)
    return _current


def current_language() -> str:
    return _current


def language_label(code: str | None) -> str:
    """界面上显示的语言名（用它自己的写法，不翻译）。"""
    return dict(LANGUAGES).get(normalize(code), LANGUAGES[0][1])


def _split_translate(text: str, table: dict[str, str]) -> str | None:
    """`打开麦克风失败：WinError 1234` 这种「前缀 + 动态尾巴」只翻前缀。

    引擎层抛的异常文案大多是这个形状，逐个拼 msgid 不现实，
    所以按冒号拆一次：前半段查表命中就翻译，后半段原样保留。
    """
    for sep in ("：", ": ", ":  "):
        if sep in text:
            head, _, tail = text.partition(sep)
            translated = table.get(head.strip())
            if translated:
                return f"{translated}{sep}{tail}"
    return None


def tr(text: str, **kw) -> str:
    """取当前语言的译文；没有译文就返回原文（中文）。支持 {name} 占位。"""
    if not text:
        return text or ""
    table = CATALOG[_current]
    out = table.get(text)
    if out is None:
        out = _split_translate(text, table) or text
    if kw:
        try:
            out = out.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
    return out


def tr_in(text: str, lang: str | None, **kw) -> str:
    """按**指定**语言取译文，不动当前语言。

    向导第一步固定显示英文（那时用户还没选语言），但它后面的步骤要跟着刚选的语言走，
    所以需要一个「临时指定语言」的翻译入口，而不是 set_language 来回切。
    """
    if not text:
        return text or ""
    code = normalize(lang)
    if code == _current:
        return tr(text, **kw)
    table = CATALOG[code]
    out = table.get(text)
    if out is None:
        out = _split_translate(text, table) or text
    if kw:
        try:
            out = out.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
    return out


set_language(DEFAULT)
