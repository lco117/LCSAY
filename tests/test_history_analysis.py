"""会话分析：说话占比、时间线、认人把握、声纹二维位置与样本质量。"""
from __future__ import annotations

import numpy as np
import pytest

from lcsay import history_analysis as ha
from lcsay.history_store import RATE, pack_vec

SHOWN = {1: {"id": 1, "number": 1}, 2: {"id": 2, "number": 2}}


def line(i, channel="speaker", person=None, ts=0.0, seconds=2.0, parts=None, **extra):
    return {"id": i, "channel": channel, "person": person, "ts": ts, "seconds": seconds,
            "parts": parts or [], **extra}


def test_talk_shares_count_seconds_per_person_and_split_mixed_lines():
    lines = [line(1, "mic", seconds=3.0), line(2, person=1, seconds=1.0),
             line(3, person=2, ts=5, seconds=4.0),
             line(4, ts=10, seconds=4.0, parts=[
                 {"kind": "voice", "s": 0, "e": 2 * RATE, "person": 1},
                 {"kind": "voice", "s": 2 * RATE, "e": 4 * RATE, "person": None},
                 {"kind": "overlap", "s": 0, "e": RATE, "person": None}])]
    shares = {s.key: s for s in ha.talk_shares(lines, SHOWN)}
    assert shares[ha.ME].seconds == 3.0
    assert shares[("person", 1)].seconds == pytest.approx(3.0)      # 1 秒 + 混合句里的 2 秒
    assert shares[("person", 1)].lines == 2
    assert shares[("person", 2)].seconds == 4.0
    assert shares[ha.UNKNOWN].seconds == pytest.approx(2.0)
    assert sum(s.fraction for s in shares.values()) == pytest.approx(1.0)
    assert ha.talk_shares([], SHOWN) == []


def test_timeline_offsets_and_overlap():
    lines = [line(1, person=1, ts=100.0, seconds=4.0), line(2, person=2, ts=102.0, seconds=4.0),
             line(3, "mic", ts=110.0, seconds=1.0)]
    blocks, total = ha.timeline(lines, SHOWN)
    assert [(b.key, b.start, b.line) for b in blocks] == [
        (("person", 1), 0.0, 1), (("person", 2), 2.0, 2), (ha.ME, 10.0, 3)]
    assert total == pytest.approx(11.0)
    assert ha.overlaps(blocks) == pytest.approx(2.0)                # 两人同时说了 2 秒
    assert ha.timeline([], SHOWN) == ([], 0.0)


def test_confidence_levels():
    assert ha.confidence(line(1, "mic")) == ""
    assert ha.confidence(line(1, person=1, how="manual", score=0.1)) == "manual"
    assert ha.confidence(line(1, person=1, how="auto", score=0.9)) == "sure"
    assert ha.confidence(line(1, person=1, how="auto", score=0.52)) == "shaky"
    assert ha.confidence(line(1, status="unsure", score=0.7)) == "shaky"
    assert ha.confidence(line(1, person=None, how="", score=None)) == ""


def test_project_2d_keeps_close_points_close():
    rng = np.random.default_rng(1)
    a = rng.normal(0, 0.02, (5, 8)) + np.eye(8)[0]
    b = rng.normal(0, 0.02, (5, 8)) + np.eye(8)[1]
    out = ha.project_2d(np.vstack([a, b]))
    assert out.shape == (10, 2)
    within = np.linalg.norm(out[:5] - out[:5].mean(axis=0), axis=1).max()
    between = np.linalg.norm(out[:5].mean(axis=0) - out[5:].mean(axis=0))
    assert between > within * 3
    assert ha.project_2d(np.zeros((0, 4))).shape == (0, 2)
    assert ha.project_2d(np.ones((2, 4))).shape == (2, 2)           # 点太少也不炸


def test_voice_quality_flags_short_and_outlier_samples():
    base = np.eye(6, dtype=np.float32)[0]
    rows = [{"id": i, "person": 1, "vec": pack_vec(base + 0.01 * i), "seconds": 3.0,
             "source": "auto", "audio": ""} for i in range(1, 5)]
    rows.append({"id": 5, "person": 1, "vec": pack_vec(np.eye(6, dtype=np.float32)[3]),
                 "seconds": 3.0, "source": "auto", "audio": ""})      # 混进了别人
    rows.append({"id": 6, "person": 1, "vec": pack_vec(base), "seconds": 0.4,
                 "source": "auto", "audio": ""})                       # 太短
    rows.append({"id": 7, "person": 2, "vec": pack_vec(np.eye(6, dtype=np.float32)[1]),
                 "seconds": 3.0, "source": "manual", "audio": ""})
    voices = ha.voices(rows)
    flags = {i.id: i.flags for i in voices[1].prints}
    assert flags[5] == ["outlier"] and flags[6] == ["short"] and flags[1] == []
    assert voices[2].prints[0].similarity == 1.0                        # 只有一条
    near = ha.nearest(voices, 1)
    assert near is not None and near[0] == 2
    assert ha.nearest({1: voices[1]}, 1) is None
