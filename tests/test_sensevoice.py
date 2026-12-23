"""SenseVoice 前端与解码：不需要模型文件也能跑的部分。

前端（fbank → LFR → CMVN）整体对不对，是用真模型在 WenetSpeech test_meeting
300 句上和 sherpa-onnx 核对的（字错率 7.05% 对 7.11%），这里只钉住形状、
拼帧顺序、解码规则这些一改就会悄悄变坏的细节。
"""

from __future__ import annotations

import threading

import numpy as np
import pytest

from lcsay import sensevoice as sv


def test_fbank_shape_and_finite():
    feats = sv.fbank(np.zeros(16000, dtype=np.float32))
    assert feats.shape == (98, 80)            # 1 + (16000 - 400) // 160
    assert np.isfinite(feats).all()           # 全静音也不能出 -inf


def test_fbank_too_short_is_empty():
    assert sv.fbank(np.zeros(100, dtype=np.float32)).shape == (0, 80)


def test_fbank_tone_peaks_in_right_band():
    t = np.arange(16000) / 16000
    low = sv.fbank((0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)).mean(0)
    high = sv.fbank((0.3 * np.sin(2 * np.pi * 4000 * t)).astype(np.float32)).mean(0)
    assert low.argmax() < 20 < high.argmax()


def test_lfr_stacks_seven_frames_with_left_padding():
    feats = np.arange(100, dtype=np.float32)[:, None].repeat(80, axis=1)
    out = sv.lfr(feats)
    assert out.shape == (17, 560)                     # ceil(100 / 6)
    first = out[0].reshape(7, 80)[:, 0]
    assert first.tolist() == [0, 0, 0, 0, 1, 2, 3]   # 左边补 3 个首帧
    second = out[1].reshape(7, 80)[:, 0]
    assert second.tolist() == [3, 4, 5, 6, 7, 8, 9]   # 每次跳 6 帧
    last = out[-1].reshape(7, 80)[:, 0]
    assert last.tolist() == [93, 94, 95, 96, 97, 98, 99]


def test_lfr_pads_tail_with_last_frame():
    feats = np.arange(8, dtype=np.float32)[:, None].repeat(80, axis=1)
    last = sv.lfr(feats)[-1].reshape(7, 80)[:, 0]
    assert last.tolist() == [3, 4, 5, 6, 7, 7, 7]


def test_load_cmvn(tmp_path):
    shift = " ".join(["-1.5"] * 560)
    scale = " ".join(["0.25"] * 560)
    path = tmp_path / "am.mvn"
    path.write_text(
        "<Nnet>\n<Splice> 560 560\n[ 0 ]\n"
        f"<AddShift> 560 560\n<LearnRateCoef> 0 [ {shift} ]\n"
        f"<Rescale> 560 560\n<LearnRateCoef> 0 [ {scale} ]\n</Nnet>\n", encoding="utf-8")
    a, b = sv.load_cmvn(path)
    assert a.shape == b.shape == (560,)
    assert a[0] == pytest.approx(-1.5) and b[-1] == pytest.approx(0.25)


def test_load_cmvn_rejects_wrong_dims(tmp_path):
    path = tmp_path / "am.mvn"
    path.write_text("<LearnRateCoef> 0 [ 1 2 ]\n<LearnRateCoef> 0 [ 3 4 ]\n", encoding="utf-8")
    with pytest.raises(ValueError):
        sv.load_cmvn(path)


def test_decode_tokens_ctc_rules():
    vocab = ["<unk>", "<|zh|>", "<|NEUTRAL|>", "你", "好", "▁hello", "▁world", "。"]
    ids = [1, 2, 0, 3, 3, 0, 3, 4, 4, 7, 0, 5, 5, 6]
    # 相邻重复合并，空白（0）隔开的重复保留；标签去掉；▁ 变空格
    assert sv.decode_tokens(ids, vocab) == "你你好。 hello world"


def test_decode_tokens_with_only_punctuation_is_no_words():
    assert sv.decode_tokens([1, 7, 0, 7], ["<unk>", "<|zh|>", "", "", "", "", "", "。"]) == ""


def test_decode_tokens_ignores_out_of_range():
    assert sv.decode_tokens([0, 99, -1], ["<unk>"]) == ""


@pytest.mark.parametrize("code, ok", [
    ("auto", True), ("zh", True), ("zh-CN", True), ("en", True), ("ja", True),
    ("ko", True), ("yue", True), ("fr", False), ("ru", False), ("", True),
])
def test_supported_language(code, ok):
    assert sv.supported_language(code) is ok


class _FakeSession:
    def __init__(self, vocab_size: int, ids: list[int]):
        self.vocab_size, self.ids = vocab_size, ids
        self.calls: list[dict] = []

    def run(self, _outputs, feed):
        self.calls.append(feed)
        logits = np.full((1, len(self.ids), self.vocab_size), -5.0, dtype=np.float32)
        for t, i in enumerate(self.ids):
            logits[0, t, i] = 5.0
        return logits, np.array([len(self.ids)], dtype=np.int32)


def _fake_asr(ids, language="auto"):
    asr = object.__new__(sv.SenseVoiceASR)
    asr._session = _FakeSession(5, ids)
    asr._shift = np.zeros(560, dtype=np.float32)
    asr._scale = np.ones(560, dtype=np.float32)
    asr._vocab = ["<unk>", "<|ja|>", "こん", "にち", "は"]
    asr.language = language
    asr.load_seconds = 0.0
    asr._lock = threading.Lock()
    return asr


def test_transcribe_end_to_end_with_fake_model():
    asr = _fake_asr([1, 2, 0, 3, 4])
    result = asr.transcribe(np.zeros(16000, dtype=np.float32))
    assert result.text == "こんにちは"
    feed = asr._session.calls[0]
    assert feed["speech"].shape[2] == 560
    assert int(feed["textnorm"][0]) == sv.WITH_ITN
    assert int(feed["language"][0]) == 0


def test_language_hint_maps_to_model_id():
    asr = _fake_asr([2], language="ja")
    asr.transcribe(np.zeros(16000, dtype=np.float32))
    assert int(asr._session.calls[0]["language"][0]) == sv.LANGUAGES["ja"]
    asr.set_language("fr")                     # 不认识的语言退回 auto
    asr.transcribe(np.zeros(16000, dtype=np.float32))
    assert int(asr._session.calls[1]["language"][0]) == 0


def test_no_hotword_support():
    asr = _fake_asr([2])
    assert asr.supports_vocabulary is False
    assert asr.set_hotwords(["小绫"]) == 0
    assert asr.hotwords == ()


def test_try_transcribe_skips_when_busy():
    asr = _fake_asr([2])
    asr._lock.acquire()
    try:
        assert asr.try_transcribe(np.zeros(16000, dtype=np.float32)) is None
    finally:
        asr._lock.release()
    assert asr.try_transcribe(np.zeros(16000, dtype=np.float32)).text == "こん"


def test_rejects_stereo():
    with pytest.raises(ValueError):
        _fake_asr([2]).transcribe(np.zeros((2, 100), dtype=np.float32))
