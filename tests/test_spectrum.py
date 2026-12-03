"""界面频谱：分频段是否落在对的柱子上、静音是否为零。"""

from __future__ import annotations

import numpy as np

from lcsay.audio import SPECTRUM_BANDS, TARGET_SR, spectrum


def _tone(hz: float, amplitude: float = 0.1, size: int = 1024) -> np.ndarray:
    t = np.arange(size) / TARGET_SR
    return (amplitude * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_silence_and_tiny_blocks_are_flat():
    for chunk in (np.zeros(1024, np.float32), _tone(440)[:100], np.zeros(0, np.float32)):
        assert spectrum(chunk) == [0.0] * SPECTRUM_BANDS


def test_higher_tones_light_bars_further_right():
    peaks = [int(np.argmax(spectrum(_tone(hz)))) for hz in (120, 440, 1500, 5000)]
    assert peaks == sorted(peaks) and len(set(peaks)) == 4
    assert peaks[0] <= 2 and peaks[-1] >= SPECTRUM_BANDS - 3


def test_louder_is_taller_and_stays_in_range():
    quiet, loud = spectrum(_tone(440, 0.005)), spectrum(_tone(440, 0.5))
    assert 0.0 < max(quiet) < max(loud) <= 1.0
    assert len(spectrum(_tone(440, size=1536))) == SPECTRUM_BANDS     # 别的块长也行
