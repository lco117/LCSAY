"""扬声器窗口里「我」那一行：注音跟窗口自己的开关走。"""

from lcsay import romanize
from lcsay.settings import Settings


def test_my_lines_follow_the_speaker_window_switches():
    cfg = Settings(source_lang="zh", target_lang="en", pinyin_enabled=True)
    assert romanize.for_window_mine(cfg, "你好", "hello")[:2] == ("", "")   # 气泡开关不算数
    cfg.speaker_pinyin_source_enabled = True
    spoken, translated, inline = romanize.for_window_mine(cfg, "你好", "hello")
    assert spoken and not translated and not inline

    cfg = Settings(source_lang="en", target_lang="zh", speaker_pinyin_enabled=True)
    assert romanize.for_window_mine(cfg, "hello", "你好")[1]
