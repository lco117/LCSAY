"""界面多语言（i18n）。

约定：
- **msgid 就是中文原文**。代码里所有界面文案都写成 `tr("中文原文")`，
  目录里查不到就原样返回 —— 漏翻的地方退化成中文，不会出现空字符串或 key。
- 带变量的文案用 `{}` 占位，调用处 `tr("已加载 · {backend}", backend=...)`。
- 切换语言不需要重启：`set_language()` 之后 App 重建一次界面（`_apply_theme` 的
  同一条路径），所有文案重新取一遍。
- 反向表 `untr()` 给下拉框用：控件里显示的是译文，读回来要还原成 msgid。

当前支持 7 种界面语言：中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский。
"""

from __future__ import annotations

import json
import logging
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
_reverse: dict[str, str] = {}


def _load_catalog() -> dict[str, dict[str, str]]:
    """读 `locales/<code>.json`：每个语言一个文件，键是中文 msgid，值是译文。

    缺文件 / 坏 JSON 只记日志并退化成空表（界面回落到中文原文），不让启动失败。
    """
    out: dict[str, dict[str, str]] = {}
    base = resources.files(__package__ or "lcsay").joinpath("locales")
    for code, _label in LANGUAGES:
        if code == "zh":
            continue
        try:
            data = json.loads(base.joinpath(f"{code}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("界面语言包 %s 读取失败：%s", code, e)
            continue
        out[code] = {str(k): str(v) for k, v in data.items()}
    return out


CATALOG: dict[str, dict[str, str]] = _load_catalog()



def available_languages() -> list[tuple[str, str]]:
    """界面语言清单：[(code, 该语言自己的写法), ...]。"""
    return list(LANGUAGES)


def normalize(code: str | None) -> str:
    code = (code or "").strip().lower()
    return code if code in dict(LANGUAGES) else DEFAULT


def set_language(code: str | None) -> str:
    """切界面语言；返回实际生效的 code（非法值退回中文）。"""
    global _current, _reverse
    _current = normalize(code)
    _reverse = {v: k for k, v in (CATALOG.get(_current) or {}).items()}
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
    table = CATALOG.get(_current) or {}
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
    table = CATALOG.get(code) or {}
    out = table.get(text)
    if out is None:
        out = _split_translate(text, table) or text
    if kw:
        try:
            out = out.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
    return out


def untr(text: str) -> str:
    """反向查表：控件里存的是译文，读回来要还给 msgid（中文）。"""
    if not text:
        return text or ""
    return _reverse.get(text, text)


set_language(DEFAULT)

# ---------------------------------------------------------------- 控件树翻译
def _translate_widget(widget) -> int:
    """翻一个控件；返回改了几处。

    覆盖四类：自绘控件的 _text（RoundButton / StatusPill）、ttk 的 text、
    下拉框的 values、Treeview 的表头。翻不动的静默跳过。
    """
    changed = 0

    if hasattr(widget, "_labels") and hasattr(widget, "_layout"):
        labels = list(widget._labels)
        translated = [tr(x) for x in labels]
        if translated != labels:
            widget._labels = translated
            try:
                widget._layout()
                widget._draw()
            except Exception:  # noqa: BLE001
                pass
            changed += 1
        return changed

    if hasattr(widget, "_text") and hasattr(widget, "_draw"):
        old = widget._text
        if isinstance(old, str) and old:
            new = tr(old)
            if new != old:
                setter = getattr(widget, "set_text", None)
                if callable(setter):
                    # 有 set_text 的控件（ToggleSwitch）会顺手重新量一次宽度，
                    # 否则译文一变长就被画布裁掉
                    try:
                        setter(new)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    widget._text = new
                    try:
                        widget._draw()
                    except Exception:  # noqa: BLE001
                        pass
                changed += 1
        return changed

    try:
        text = widget.cget("text")
    except Exception:  # noqa: BLE001
        text = None
    if isinstance(text, str) and text:
        # 有些标签靠前置空格做对齐（"  前文句数"），查表要用去空白的 msgid
        stripped = text.strip()
        new = tr(stripped)
        if new != stripped:
            pad = text[: len(text) - len(text.lstrip())]
            new = pad + new
        else:
            new = text
        if new != text:
            try:
                widget.configure(text=new)
                changed += 1
            except Exception:  # noqa: BLE001
                pass

    try:
        values = widget.cget("values")
    except Exception:  # noqa: BLE001
        values = None
    if values:
        values = list(values)
        translated = [tr(v) for v in values]
        if translated != values:
            try:
                widget.configure(values=translated)
                changed += 1
            except Exception:  # noqa: BLE001
                pass

    if hasattr(widget, "heading") and hasattr(widget, "cget"):
        try:
            columns = widget.cget("columns") or ()
        except Exception:  # noqa: BLE001
            columns = ()
        for column in columns:
            try:
                head = widget.heading(column) or {}
                old = head.get("text")
                if isinstance(old, str) and old:
                    new = tr(old)
                    if new != old:
                        widget.heading(column, text=new)
                        changed += 1
            except Exception:  # noqa: BLE001
                pass
    return changed


def apply_to_tree(root) -> int:
    """把已建好的控件树按当前语言就地翻一遍，返回改动处数。

    App 每次重建界面（`_build_layout`）后调一次，所以切语言不需要重启。
    动态文案（状态、按钮显隐）在各自的 set 点用 tr() 单独处理。
    """
    total = 0
    stack = [root]
    while stack:
        node = stack.pop()
        try:
            stack.extend(node.winfo_children())
        except Exception:  # noqa: BLE001
            pass
        try:
            total += _translate_widget(node)
        except Exception:  # noqa: BLE001
            pass
    return total
