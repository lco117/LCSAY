"""日语注音：罗马字、拼词规则、纠正表、按通道开关；分词器用假的。"""

from __future__ import annotations

from dataclasses import dataclass

from lcsay import furigana, ja_dict, romanize
from lcsay.settings import Settings


@dataclass
class Token:
    surface: str
    reading: str
    part_of_speech: str = "名詞,一般"
    phonetic: str = ""


class Fake:
    def __init__(self, *tokens: Token) -> None:
        self.table = {t.surface: t for t in tokens}

    def tokenize(self, text: str):
        at = 0
        while at < len(text):
            surface = next((s for s in sorted(self.table, key=len, reverse=True)
                            if text.startswith(s, at)), text[at])
            yield self.table.get(surface, Token(surface, "*", "記号,一般"))
            at += len(surface)


TOKENS = Fake(
    Token("今日", "キョウ"), Token("は", "ハ", "助詞,係助詞"), Token("いい", "イイ", "形容詞,自立"),
    Token("天気", "テンキ"), Token("です", "デス", "助動詞,*"), Token("待っ", "マッ", "動詞,自立"),
    Token("て", "テ", "助詞,接続助詞"), Token("行き", "イキ", "動詞,自立"),
    Token("ます", "マス", "助動詞,*"), Token("私", "ワタシ"))


def test_romaji_syllables():
    assert furigana.romaji("きょう") == "kyou"
    assert furigana.romaji("しゃしん") == "shashin"
    assert furigana.romaji("ちょっと") == "chotto"
    assert furigana.romaji("マッチャ") == "matcha"
    assert furigana.romaji("コーヒー") == "koohii"
    assert furigana.romaji("てんいん") == "ten'in"
    assert furigana.romaji("ファイル") == "fairu"


def test_words_particles_and_punctuation():
    line = furigana.annotate("今日はいい天気です。", tokenizer=TOKENS)
    assert line == "kyou wa ii tenki desu."
    assert furigana.annotate("待って、行きます！", tokenizer=TOKENS) == "matte, ikimasu!"


def test_quotes_keep_their_side():
    assert furigana.annotate("「天気」です", tokenizer=TOKENS) == "“tenki” desu"


def test_kana_style_only_replaces_kanji():
    line = furigana.annotate("今日はいい天気です", "kana", tokenizer=TOKENS)
    assert line == "きょうはいいてんきです"
    assert furigana.annotate("いいです", "kana", tokenizer=TOKENS) == ""      # 和原文一样不重复


def test_overrides_and_builtin_words():
    assert furigana.annotate("私は", overrides="私=あたし", tokenizer=TOKENS) == "atashi wa"
    assert furigana.annotate("一人です", tokenizer=TOKENS) == "hitori desu"
    assert furigana.parse_overrides("a=b\n私＝わたくし") == {"私": "わたくし"}


def test_channels_and_source_annotation(monkeypatch):
    monkeypatch.setattr(ja_dict, "installed", lambda: True)
    monkeypatch.setattr(ja_dict, "tokenizer", lambda: TOKENS)
    s = Settings(target_lang="ja", ja_bubble_enabled=True, ja_source_enabled=True,
                 speaker_target_lang="zh")
    assert romanize.for_channel(s, "mic")("私は") == "watashi wa"
    assert romanize.for_source(s, "speaker", "私は") == "watashi wa"
    assert romanize.for_source(s, "speaker", "你好") == ""
    assert romanize.for_source(s, "mic", "私は") == ""
    s.speaker_target_lang = "ja"
    assert romanize.for_source(s, "speaker", "私は") == ""


def test_nothing_without_the_dictionary(monkeypatch):
    monkeypatch.setattr(ja_dict, "installed", lambda: False)
    s = Settings(target_lang="ja", ja_bubble_enabled=True)
    assert romanize.for_channel(s, "mic") is None
