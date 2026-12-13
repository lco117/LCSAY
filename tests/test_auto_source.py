"""自己说的话选「自动」、说的正好是目标语言时的行为。"""

import pytest

from lcsay.settings import Settings
from lcsay.translator import looks_untranslated


def test_auto_source_survives_a_reload():
    assert Settings.from_dict({"source_lang": "auto"}).source_lang == "auto"


@pytest.mark.parametrize(("said", "target"), [
    ("今天晚上一起玩吗", "zh"), ("今夜一緒に遊びませんか", "ja"), ("Kommst du heute Abend", "de")])
def test_speaking_the_target_language_is_not_a_failed_translation(said, target):
    assert not looks_untranslated(said, said, target, "auto")


def test_echo_in_another_language_is_still_caught():
    assert looks_untranslated("今天晚上一起玩吗", "今天晚上一起玩吗", "en", "auto")
