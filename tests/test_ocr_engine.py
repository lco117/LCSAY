"""`OcrEngine.recognize` 本身：用假的 onnx 会话，不需要模型文件。"""

from __future__ import annotations

import threading

import numpy as np

from lcsay.ocr import OcrEngine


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
