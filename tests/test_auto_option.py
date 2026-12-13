"""「自动」这一项跟着识别后端走；注音跟着选定的语言走。"""

from lcsay import romanize
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.forms import AutoOption
from lcsay.ui.widgets.controls import Combo


def test_auto_is_only_offered_when_the_backend_can_detect(qtbot):
    ctx = AppContext(Settings(source_lang="auto", asr_backend="vulkan"))
    combo = Combo()
    qtbot.addWidget(combo)
    combo.addItem("中文", "zh")
    combo.addItem("日语", "ja")
    AutoOption(ctx, combo, "source_lang", "自动")
    assert combo.currentData() == "auto"
    ctx.settings.asr_backend = "edge"
    ctx.settings_changed.emit("asr_backend")
    assert combo.findData("auto") < 0 and combo.currentData() == "zh"
    assert ctx.settings.source_lang == "auto"               # 设置不动
    ctx.settings.asr_backend = "sensevoice"
    ctx.settings_changed.emit("asr_backend")
    assert combo.currentData() == "auto"


def test_annotation_follows_the_chosen_language(monkeypatch):
    monkeypatch.setattr(romanize, "_japanese", lambda _cfg: lambda text: "かな")
    cfg = Settings(source_lang="zh", pinyin_source_enabled=True, ja_bubble_source_enabled=True)
    assert romanize.for_source(cfg, "mic", "こんにちは") == ""     # 选着中文：不按日语注
    cfg.source_lang = "auto"
    assert romanize.for_source(cfg, "mic", "こんにちは")
    assert romanize.for_source(cfg, "mic", "你好")
    cfg.pinyin_source_enabled = False
    assert romanize.for_source(cfg, "mic", "你好") == ""
