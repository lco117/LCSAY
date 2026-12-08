"""注音开关与同行排版、模型删除、内置端点不显示接口栏。"""

from __future__ import annotations

from lcsay import ja_dict, model_cleanup, romanize
from lcsay.chunking import build_messages
from lcsay.pin_model import Row
from lcsay.settings import Settings


def test_every_annotation_switch_is_off_by_default():
    s = Settings(target_lang="zh", speaker_target_lang="zh")
    assert romanize.for_channel(s, "mic") is None
    assert romanize.for_channel(s, "speaker") is None
    assert romanize.for_source(s, "speaker", "こんにちは") == ""


def test_chinese_and_japanese_switch_separately(monkeypatch):
    monkeypatch.setattr(ja_dict, "installed", lambda: True)
    s = Settings(target_lang="ja", pinyin_enabled=True)
    assert romanize.for_channel(s, "mic") is None          # 只开了中文
    s.target_lang = "zh"
    assert romanize.for_channel(s, "mic") is not None


def test_inline_layout_keeps_one_line():
    s = Settings(target_lang="zh", pinyin_enabled=True)
    pairs = [("你好。", "こんにちは")]
    split = build_messages(pairs, romanize=romanize.for_channel(s, "mic"))
    assert split[0].text.count("\n") == 2
    s.annotate_inline = True
    joined = build_messages(pairs, romanize=romanize.for_channel(s, "mic"))
    assert joined[0].text == "你好 [nǐhǎo] (こんにちは)"


def test_inline_rows_in_the_speaker_window():
    row = Row(uid=1, ts=0.0, src="こんにちは", src_roman="konnichiwa", dst="你好",
              roman="nǐhǎo", inline=True)
    assert row.shown() == ("こんにちは [konnichiwa]", "", "你好 [nǐhǎo]", "")


def test_delete_removes_files_and_partials(tmp_path, monkeypatch):
    from lcsay import models

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    target = models.qwen3_target()
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    other = target.with_name("other.gguf")
    for path in (target, part, other):
        path.write_bytes(b"x")
    assert model_cleanup.asr_deletable("cpu")
    model_cleanup.delete_asr("cpu")
    assert not target.exists() and not part.exists() and other.exists()

    for delete, deletable in ((model_cleanup.delete_ocr, model_cleanup.ocr_deletable),
                              (model_cleanup.delete_speaker, model_cleanup.speaker_deletable)):
        assert not deletable()
        delete()                                            # 没下载过也不报错


def test_remove_dictionary(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    ja_dict.folder().mkdir(parents=True)
    (ja_dict.folder() / ".complete").write_text("x", encoding="ascii")
    assert ja_dict.installed()
    ja_dict.remove()
    assert not ja_dict.installed()
