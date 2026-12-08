"""`OcrEngine.recognize` 本身：用假的 onnx 会话，不需要模型文件。"""

from __future__ import annotations

import math
import threading

import numpy as np

from lcsay.ocr import OcrEngine, tilted_boxes


class _Session:
    def __init__(self, output):
        self.output = output

    def get_inputs(self):
        return [type("I", (), {"name": "x"})()]

    def run(self, _names, _feed):
        return [self.output]


def fake_engine(prob: np.ndarray) -> OcrEngine:
    """检测固定返回 `prob`，识别固定读出 "A"。"""
    engine = OcrEngine.__new__(OcrEngine)
    engine._det = _Session(prob[None, None])
    logits = np.zeros((1, 1, 3), dtype=np.float32)
    logits[0, 0, 1] = 10.0
    engine._rec = _Session(logits)
    engine.charset = ["A"]
    engine.det_limit = 960
    engine._lock = threading.Lock()
    return engine


def test_recognize_reports_block_positions():
    prob = np.zeros((128, 256), dtype=np.float32)
    prob[40:56, 30:200] = 0.9
    result = fake_engine(prob).recognize(np.zeros((128, 256, 3), dtype=np.uint8))

    assert result.text == "A"
    (box, text), = result.blocks
    assert text == "A"
    assert (box.left, box.top, box.right, box.bottom) == (30, 40, 200, 56)


def bar(angle: float, cx: float = 128.0, cy: float = 64.0,
        length: float = 160.0, thickness: float = 14.0) -> np.ndarray:
    """概率图上一条转了 `angle` 度的文字行。"""
    y, x = np.mgrid[0:128, 0:256] + 0.5
    rad = math.radians(angle)
    along = (x - cx) * math.cos(rad) + (y - cy) * math.sin(rad)
    across = (y - cy) * math.cos(rad) - (x - cx) * math.sin(rad)
    inside = (np.abs(along) <= length / 2) & (np.abs(across) <= thickness / 2)
    return np.where(inside, 0.9, 0.0).astype(np.float32)


def test_level_text_is_left_to_projection():
    prob = bar(0.0)
    found, rest = tilted_boxes(prob)
    assert found == []
    assert rest is prob


def test_tilted_line_is_measured_and_removed():
    for angle in (3.0, 15.0, -20.0):
        found, rest = tilted_boxes(bar(angle))
        line, = found
        assert abs(math.degrees(line.angle) - angle) < 0.5
        assert abs(line.length - 160) < 4
        assert abs(line.thickness - 14) < 3
        assert not rest.any()


def test_recognize_reads_a_tilted_line():
    result = fake_engine(bar(15.0)).recognize(np.zeros((128, 256, 3), dtype=np.uint8))

    assert result.text == "A"
    (box, _text), = result.blocks
    # 给 VR 的是原图上的外框（高），不是转正后的框（扁）
    assert box.height > 40
    assert box.left < 60 < 196 < box.right
