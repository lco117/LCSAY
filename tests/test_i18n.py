from __future__ import annotations

import sys

import pytest

from lcsay import i18n


@pytest.fixture(autouse=True)
def _restore_language():
    yield
    i18n.set_language("zh")


def test_missing_translation_falls_back_to_msgid():
    i18n.set_language("en")
    assert i18n.tr("译文") == "Translation"
    assert i18n.tr("这句没人翻过") == "这句没人翻过"
    assert i18n.tr("") == ""


def test_placeholder_substitution():
    i18n.set_language("de")
    assert i18n.tr("共 {n} 条", n=3) == "3 Zeilen"


def test_chinese_language_is_identity():
    i18n.set_language("zh")
    assert i18n.tr("译文") == "译文"


def test_invalid_language_normalises_to_default():
    # 兜底语言是英文：第一次打开的人还没选过界面语言
    assert i18n.set_language("klingon") == "en"
    assert i18n.current_language() == "en"


def test_catalogues_cover_the_same_msgids():
    """漏翻一条不致命（回退中文），但六个语种的覆盖率应该一致。"""
    keys = {code: set(i18n.CATALOG[code]) for code, _ in i18n.LANGUAGES if code != "zh"}
    reference = max(keys.values(), key=len)
    for code, entries in keys.items():
        assert entries == reference, f"{code} 少了 {reference - entries}"


def test_engine_error_prefix_is_translated():
    """引擎层「前缀：动态尾巴」的错误文案只翻前缀。"""
    i18n.set_language("de")
    out = i18n.tr("打开麦克风失败：WinError 1234")
    assert out.startswith("Mikrofon konnte nicht geöffnet werden")
    assert out.endswith("WinError 1234")


def test_app_source_msgids_are_all_in_catalog():
    """源码里 tr("…") 用到的字面量都应在目录里，避免悄悄退回中文。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "lcsay"
    known = set()
    for code, _ in i18n.LANGUAGES:
        known.update(i18n.CATALOG[code])
    missing = set()
    # 顶层模块 + Qt 界面（ui/ 下各页）
    for path in [*root.glob("*.py"), *(root / "ui").rglob("*.py")]:
        if path.name == "i18n.py":     # 它自己的文档里就写着 tr("…") 示例
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'tr\(\s*"([^"]+)"', text):
            msgid = match.group(1).replace(chr(92) + "n", chr(10))
            if any("\u4e00" <= ch <= "\u9fff" for ch in msgid) and msgid not in known:
                missing.add(msgid)
    assert not missing, f"这些 msgid 没有译文：{sorted(missing)[:10]}"


def test_stats_msgids_present():
    """统计页文案必须六语种齐全（漏了会在界面上退回中文）。"""
    keys = ("统计", "总句数", "总字数", "累计说话", "使用天数",
            "平均识别", "平均翻译", "守卫拦截", "最近 14 天", "目标语言分布")
    for code, _name in i18n.LANGUAGES:
        if code == "zh":
            continue
        table = i18n.CATALOG[code]
        missing = [k for k in keys if k not in table]
        assert not missing, f"{code} 缺 {missing}"


@pytest.mark.parametrize(("langid", "code"), [
    (0x0804, "zh"), (0x0404, "zh"), (0x0409, "en"), (0x0411, "ja"), (0x0407, "de"),
    (0x0412, "ko"), (0x0C0A, "es"), (0x0419, "ru"), (0x040C, "en")])
@pytest.mark.skipif(sys.platform != "win32", reason="Windows 显示语言")
def test_system_language_follows_windows_display_language(monkeypatch, langid, code):
    import ctypes
    from types import SimpleNamespace

    kernel32 = SimpleNamespace(GetUserDefaultUILanguage=lambda: langid)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)
    assert i18n.system_language() == code


def test_language_packs_load_on_first_use(monkeypatch):
    """启动时不读语言包；中文界面一份都不用读，换到哪种语言才读哪一份。"""
    monkeypatch.setattr(i18n, "CATALOG", i18n._Catalog())
    i18n.set_language("zh")
    assert i18n.tr("译文") == "译文"
    assert not any(i18n.CATALOG.values())
    i18n.set_language("ja")
    assert i18n.tr("译文") != "译文"
    assert [code for code, table in i18n.CATALOG.items() if table] == ["ja"]
    assert i18n.tr_in("译文", "en") == "Translation"      # 临时指定别的语言也读得到


def test_broken_language_pack_falls_back_to_source(monkeypatch):
    monkeypatch.setattr(i18n, "CATALOG", i18n._Catalog())
    monkeypatch.setattr(i18n.json, "loads", lambda _text: (_ for _ in ()).throw(ValueError("坏")))
    i18n.set_language("de")
    assert i18n.tr("译文") == "译文"
