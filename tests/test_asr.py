"""热词回吐守卫：结果可疑时，用一次裸解码判断这段音频里到底说了什么。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay.asr import Qwen3ASR, only_hotwords, recites_vocab, spoken

VOCAB = ["浇地", "茶茶", "公主", "好尼", "乙女"]


@pytest.mark.parametrize("text", [
    "浇地 茶茶 公主 好尼 乙女",
    "浇地、茶茶公主，好尼，乙女。",
    "浇地.",
    "乙女",
    "茶茶茶茶",
])
def test_only_hotwords_true(text):
    assert only_hotwords(text, VOCAB)


@pytest.mark.parametrize("text", ["今天记得浇地", "浇", "嗯。", "。", ""])
def test_only_hotwords_false(text):
    assert not only_hotwords(text, VOCAB)


def test_only_hotwords_normalises_and_backtracks():
    assert only_hotwords("vr chat。", ["VRChat"])
    # 贪心取最长的 "abc" 会剩下 "d"，正确切法是 "ab" + "cd"
    assert only_hotwords("abcd", ["abc", "ab", "cd"])
    assert not only_hotwords("浇地", [])
    assert not only_hotwords("浇地", ["、"])


class FakeSession:
    def __init__(self, with_vocab: str, bare: str) -> None:
        self.with_vocab = with_vocab
        self.bare = bare
        self.calls: list[bool] = []

    def run(self, pcm, vocabulary=None):
        self.calls.append(vocabulary is not None)
        text = self.with_vocab if vocabulary is not None else self.bare
        return SimpleNamespace(text=text, language=None)


def make_asr(session: FakeSession, vocab=VOCAB) -> Qwen3ASR:
    asr = Qwen3ASR.__new__(Qwen3ASR)       # 不加载模型，只接上解码要用的字段
    asr._session = session
    asr._vocabulary = tuple(vocab)
    asr._spans = {}
    asr._vocab_lock = threading.Lock()
    asr._lock = threading.Lock()
    return asr


PCM = np.zeros(8000, dtype=np.float32)


@pytest.mark.parametrize("method", ["transcribe", "try_transcribe"])
def test_echo_is_dropped(method):
    session = FakeSession("浇地 茶茶 公主 好尼 乙女", "")
    assert getattr(make_asr(session), method)(PCM).text == ""
    assert session.calls == [True, False]


@pytest.mark.parametrize("method", ["transcribe", "try_transcribe"])
@pytest.mark.parametrize("text, expected", [
    ("。", ""), (" …？ ", ""), ("♪", ""), (None, ""), (" 嗯。", "嗯。"), ("1。", "1。"),
])
def test_punctuation_alone_is_no_words(method, text, expected):
    """短促的杂音常被认成一个「。」：不算一句话，不显示也不送翻。"""
    assert getattr(make_asr(FakeSession("", text), vocab=()), method)(PCM).text == expected


def test_spoken_hotword_keeps_biased_text():
    session = FakeSession("浇地。", "教弟。")
    assert make_asr(session).transcribe(PCM).text == "浇地。"
    assert session.calls == [True, False]


@pytest.mark.parametrize("text, expected", [
    ("浇地茶茶", True),
    ("我说的是公主、好尼。", True),
    ("茶茶浇地", False),                   # 顺序反了
    ("浇地公主", False),                   # 词表里不相邻
    ("浇地以后喝茶茶", False),             # 中间隔着别的话
])
def test_recites_vocab(text, expected):
    assert recites_vocab(text, VOCAB) is expected


@pytest.mark.parametrize("biased, bare", [
    ("浇地 茶茶", "嗯。"),                                  # 整句连背
    ("浇地 �茶茶 公主", "嗯嗯嗯嗯嗯嗯。"),
    ("我后面哦，我说的是公主 好尼 乙女。", "我后面哦，我说的是。"),   # 话后面接着背
    ("今天�记得浇地。", "今天记得教弟。"),               # 只有乱码
    ("浇地。", "嗯。"),                                     # 单个热词，字数差一倍
    ("乙女", "那我们明天再说吧"),
])
def test_suspicious_result_uses_bare_text(biased, bare):
    session = FakeSession(biased, bare)
    assert make_asr(session).transcribe(PCM).text == bare
    assert session.calls == [True, False]


def test_ordinary_sentence_decodes_once():
    session = FakeSession("今天记得浇地。", "")
    assert make_asr(session).transcribe(PCM).text == "今天记得浇地。"
    assert session.calls == [True]


def test_without_vocabulary_decodes_once():
    session = FakeSession("", "浇地")
    assert make_asr(session, vocab=[]).transcribe(PCM).text == "浇地"
    assert session.calls == [False]


def test_hotword_too_long_for_a_cough_uses_bare_text():
    # 0.5 秒的声音出了 6 个字的热词，裸解码听成字数相近的怪字也不信带热词的结果
    session = FakeSession("见朕为何不跪", "哈哈哈哈哈哈")
    assert make_asr(session, vocab=["见朕为何不跪"]).transcribe(PCM).text == "哈哈哈哈哈哈"
    assert session.calls == [True, False]


def test_short_reply_hotword_keeps_biased_text():
    session = FakeSession("好。", "号。", )
    assert make_asr(session, vocab=["好"]).transcribe(PCM).text == "好。"


class LoopingSession:
    """说话人一直在笑：库发现输出开始复读，报错停下，前面的字放在异常里。"""

    class Repeated(RuntimeError):
        partial_result: object = None

    def __init__(self, partial) -> None:
        self.partial = partial

    def run(self, pcm, vocabulary=None):
        error = self.Repeated("repeating")
        error.partial_result = self.partial
        raise error


@pytest.mark.parametrize("method", ["transcribe", "try_transcribe"])
def test_words_before_the_repeating_part_are_kept(method):
    session = LoopingSession(SimpleNamespace(text="笑死我了，哈哈哈", language="zh"))
    got = getattr(make_asr(session, vocab=()), method)(PCM)
    assert (got.text, got.language) == ("笑死我了，哈哈哈", "zh")


@pytest.mark.parametrize("partial", [None, SimpleNamespace(text=" ", language=None)])
def test_a_failure_with_nothing_recognized_is_still_an_error(partial):
    asr = make_asr(LoopingSession(partial), vocab=())
    with pytest.raises(RuntimeError):
        asr.transcribe(PCM)
    assert not asr._lock.locked()


@pytest.mark.parametrize("raw, text", [
    ("ex<|endoftext|>Humanize", "ex"), ("<|im_end|>", ""), ("<|zh|>你好<|im_end|>\n吗", "你好"),
    ("a <| b", "a <| b"), (" 。", ""), (None, "")])
def test_model_markers_never_reach_the_subtitle(raw, text):
    assert spoken(raw) == text
