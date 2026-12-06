from __future__ import annotations

from lcsay.audio import MicGate


def db(x: float) -> float:
    return 10 ** (x / 20.0)


def test_below_threshold_is_blocked():
    g = MicGate()
    assert not g.passes(db(-60), -45, 32)


def test_above_threshold_passes_and_hold_keeps_it_open():
    g = MicGate(hold_ms=100)
    assert g.passes(db(-30), -45, 32)
    # 掉到阈值下面，挂起期内仍放行（250 ms 的默认值这里缩成 100 ms）
    assert g.passes(db(-60), -45, 32)
    assert g.passes(db(-60), -45, 32)
    assert g.passes(db(-60), -45, 32)
    assert g.passes(db(-60), -45, 32)
    assert not g.passes(db(-60), -45, 32)


def test_exact_threshold_and_silence():
    g = MicGate()
    assert g.passes(db(-45) * 1.0001, -45, 32)
    g.reset()
    assert not g.passes(0.0, -45, 32)


def test_reset_closes_the_gate():
    g = MicGate()
    g.passes(db(-20), -45, 32)
    g.reset()
    assert not g.passes(db(-70), -45, 32)
