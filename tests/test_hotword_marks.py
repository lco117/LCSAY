"""热词标记：打标记、统计、导出（不含 / 含录音）。"""

from __future__ import annotations

import json
import zipfile

import numpy as np

from lcsay.history_store import HistoryStore
from lcsay.hotword_marks import (
    ECHO,
    SPOKEN,
    count_marks,
    export_marks,
    hotwords_in,
    set_mark,
)

VOCAB = ["见朕为何不跪", "浇地"]


def make(tmp_path):
    store = HistoryStore(tmp_path)
    sid = store.new_session()
    spoken = store.add_line(sid, "mic", "今天记得浇地。", seconds=1.5)
    echo = store.add_line(sid, "mic", "见朕为何不跪？", seconds=0.5)
    store.add_translation(echo, "Why aren't you kneeling?")
    store.save_audio(echo, np.zeros(8000, dtype=np.float32))
    return store, spoken, echo


def test_hotwords_in_ignores_case_and_punctuation():
    assert hotwords_in("见朕，为何不跪？", VOCAB) == ["见朕为何不跪"]
    assert hotwords_in("今天天气好", VOCAB) == []


def test_set_mark_records_hotwords_and_clears(tmp_path):
    store, spoken, echo = make(tmp_path)
    set_mark(store, spoken, SPOKEN, VOCAB)
    set_mark(store, echo, ECHO, VOCAB)
    assert count_marks(store) == (1, 1)
    assert store.line(echo)["hotword"] == "见朕为何不跪"
    set_mark(store, echo, 0, VOCAB)
    assert count_marks(store) == (1, 0)
    assert store.line(echo)["hotword"] == ""


def test_export_without_audio_has_no_recordings(tmp_path):
    store, _spoken, echo = make(tmp_path)
    set_mark(store, echo, ECHO, VOCAB)
    out = tmp_path / "marks.zip"
    assert export_marks(store, out, with_audio=False) == 1
    with zipfile.ZipFile(out) as pack:
        assert not [n for n in pack.namelist() if n.endswith(".wav")]
        item = json.loads(pack.read("samples.jsonl").decode("utf-8").splitlines()[0])
    assert item["mark"] == "echo"
    assert item["hotwords"] == ["见朕为何不跪"]
    assert "audio" not in item


def test_export_with_audio_adds_wav(tmp_path):
    store, _spoken, echo = make(tmp_path)
    set_mark(store, echo, ECHO, VOCAB)
    out = tmp_path / "marks.zip"
    assert export_marks(store, out, with_audio=True) == 1
    with zipfile.ZipFile(out) as pack:
        assert f"audio/{echo}.wav" in pack.namelist()
    assert not (tmp_path / "marks.zip.part").exists()


def test_spans_come_from_confirmed_single_hotword_lines(tmp_path):
    from lcsay.hotword_marks import hotword_spans

    store = HistoryStore(tmp_path)
    sid = store.new_session()
    for seconds in (1.0, 1.4, 2.0):
        line = store.add_line(sid, "mic", "见朕为何不跪。", seconds=seconds)
        set_mark(store, line, SPOKEN, VOCAB)
    mixed = store.add_line(sid, "mic", "今天记得浇地。", seconds=9.0)   # 不是整句热词，不算
    set_mark(store, mixed, SPOKEN, VOCAB)
    spans = hotword_spans(store, VOCAB)
    low, high = spans["见朕为何不跪"]
    assert (round(low, 2), round(high, 2)) == (0.6, 3.2)
    assert "浇地" not in spans


def test_few_samples_get_wider_span(tmp_path):
    from lcsay.hotword_marks import hotword_spans

    store = HistoryStore(tmp_path)
    line = store.add_line(store.new_session(), "mic", "浇地", seconds=1.0)
    set_mark(store, line, SPOKEN, VOCAB)
    assert hotword_spans(store, VOCAB)["浇地"] == (0.4, 2.5)


def test_duration_off_uses_span_then_falls_back():
    from lcsay.asr import Qwen3ASR

    asr = Qwen3ASR.__new__(Qwen3ASR)
    asr._spans = {"见朕为何不跪": (0.6, 3.2)}
    assert asr._duration_off("见朕为何不跪", 0.53)
    assert not asr._duration_off("见朕为何不跪", 1.5)
    assert asr._duration_off("见朕为何不跪", 5.0)
    assert asr._duration_off("浇地茶茶公主好尼", 0.5)       # 没有范围：按每秒字数上限
    assert not asr._duration_off("好", 0.5)


def test_remedy_replaces_text_and_undo_restores(tmp_path):
    from lcsay.hotword_marks import remedy, undo_remedy

    store, _spoken, echo = make(tmp_path)
    set_mark(store, echo, ECHO, VOCAB)
    assert remedy(store, echo, "")
    row = store.line(echo)
    assert row["src"] == "" and row["dst"] == ""
    export = tmp_path / "m.zip"
    export_marks(store, export, with_audio=False)
    with zipfile.ZipFile(export) as pack:
        item = json.loads(pack.read("samples.jsonl").decode("utf-8").splitlines()[0])
    assert item["src"] == "见朕为何不跪？" and item["bare_src"] == ""
    assert undo_remedy(store, echo)
    assert store.line(echo)["src"] == "见朕为何不跪？"


def test_changing_mark_restores_remedied_line(tmp_path):
    from lcsay.hotword_marks import remedy

    store, _spoken, echo = make(tmp_path)
    set_mark(store, echo, ECHO, VOCAB)
    remedy(store, echo, "哈")
    set_mark(store, echo, SPOKEN, VOCAB)
    assert store.line(echo)["src"] == "见朕为何不跪？"
    assert store.line(echo)["hotword"] == "见朕为何不跪"
