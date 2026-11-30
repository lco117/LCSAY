"""麦克风音量门限：阈值、迟滞、最短持续、段内占比。"""
from __future__ import annotations

import numpy as np

from lcsay.gate import EnergyGate, build_gate, db_to_rms, rms_db


def tone(seconds: float, dbfs: float, sr: int = 16000) -> np.ndarray:
    """一段均方根正好等于 `dbfs` 的正弦（正弦的均方根是振幅的 1/√2）。"""
    amp = db_to_rms(dbfs) * np.sqrt(2.0)
    t = np.arange(int(seconds * sr), dtype=np.float32) / sr
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float, sr: int = 16000) -> np.ndarray:
    return np.zeros(int(seconds * sr), dtype=np.float32)


def test_db_conversion():
    # 项目的默认"算有人声"的均方根 0.008 约等于 -42 dB（历史值）
    assert -43.0 < rms_db(np.full(1024, 0.008, dtype=np.float32)) < -41.0
    assert rms_db(silence(0.1)) <= -120.0
    assert db_to_rms(0.0) == 1.0
    assert abs(db_to_rms(-20.0) - 0.1) < 1e-6


def test_quiet_segment_is_rejected():
    gate = EnergyGate(dbfs=-38.0)
    assert gate.accept(silence(1.0)) is False
    # 底噪级别的噪声（-60 dB）同样不算
    assert gate.accept(tone(1.0, -60.0)) is False


def test_clear_speech_passes():
    gate = EnergyGate(dbfs=-38.0)
    assert gate.accept(tone(1.0, -20.0)) is True
    assert gate.speech_seen is True


def test_single_short_click_is_rejected():
    # 一个 64 毫秒的脉冲不够 min_ms（200 毫秒）
    gate = EnergyGate(dbfs=-38.0, min_ms=200)
    pcm = np.concatenate([silence(0.5), tone(0.064, -20.0), silence(1.0)])
    assert gate.accept(pcm) is False


def test_two_hundred_ms_speech_is_accepted():
    gate = EnergyGate(dbfs=-38.0, min_ms=200)
    pcm = np.concatenate([silence(0.3), tone(0.25, -20.0), silence(0.3)])
    assert gate.accept(pcm) is True


def test_low_duty_cycle_segment_is_rejected():
    # 一段两秒里只有 0.3 秒有声：占比 15% < 30%，按音乐/噪声处理
    gate = EnergyGate(dbfs=-38.0, min_ms=200, ratio=0.3)
    pcm = np.concatenate([tone(0.3, -20.0), silence(1.7)])
    assert gate.accept(pcm) is False


def test_hysteresis_holds_through_dips():
    # 能量在进入阈值 -38 与退出阈值 -44 之间抖动：必须保持"有声"，
    # 否则状态会每块翻转一次
    gate = EnergyGate(dbfs=-38.0, hyst_db=6.0, min_ms=0)
    gate.feed(tone(0.064, -30.0))     # 越过进入阈值
    assert gate.active is True
    gate.feed(tone(0.064, -42.0))     # 低于进入、高于退出
    assert gate.active is True
    gate.feed(tone(0.064, -50.0))     # 低于退出
    assert gate.active is False


def test_gate_disabled_by_settings():
    class S:
        mic_gate_enabled = False
    assert build_gate(S()) is None

    class T:
        mic_gate_enabled = True
        mic_gate_dbfs = -30.0
        mic_gate_hyst_db = 4.0
        mic_gate_min_ms = 100
        mic_gate_ratio = 0.5
    gate = build_gate(T())
    assert isinstance(gate, EnergyGate)
    assert gate.enter_db == -30.0 and gate.exit_db == -34.0
    assert gate.ratio == 0.5


def test_accept_resets_state_each_call():
    gate = EnergyGate(dbfs=-38.0)
    assert gate.accept(tone(0.5, -20.0)) is True
    assert gate.accept(silence(0.5)) is False      # 上一段的有声状态不能带过来
