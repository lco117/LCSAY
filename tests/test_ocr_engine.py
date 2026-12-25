"""`OcrEngine.recognize` 本身：用假的 onnx 会话，不需要模型文件。"""

from __future__ import annotations

import math
import threading

import numpy as np

from lcsay.ocr import (
    MAIN,
    OcrEngine,
    RecModel,
    adjusted_score,
    ctc_decode,
    tilted_boxes,
    visual_to_logical,
)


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
    engine.charset = ["A"]
    engine._recs = {MAIN: stub_model(MAIN, logits, ["A"])}
    engine._sticky, engine.winners = "", {}
    engine._options = engine._providers = None
    engine.det_limit = 960
    engine._lock = threading.Lock()
    return engine


def stub_model(name: str, output: np.ndarray, charset: list[str]) -> RecModel:
    """不读文件的识别模型：固定返回 `output`。"""
    model = RecModel(name, "", charset, None, None)
    model.charset_list = list(charset)
    model._session = _Session(output)
    model._input = "x"
    return model


def spelling(prob: float, steps: int = 6) -> np.ndarray:
    """前 3 步读出字符表第 1 个字（概率 `prob`），其余是 blank。

    已经是 softmax 之后的概率，重复读出的会被合并成一个字。
    """
    out = np.zeros((1, steps, 3), dtype=np.float32)
    out[..., 0] = 1.0
    out[0, :3, 0] = 1.0 - prob
    out[0, :3, 1] = prob
    out[0, :3, 2] = 0.0
    return out


def test_recognize_reports_block_positions():
    prob = np.zeros((128, 256), dtype=np.float32)
    prob[40:56, 30:200] = 0.9
    result = fake_engine(prob).recognize(np.zeros((128, 256, 3), dtype=np.uint8))

    assert result.text == "A"
    (box, text), = result.blocks
    assert text == "A"
    assert (box.left, box.top, box.right, box.bottom) == (30, 40, 200, 56)


def test_unwanted_lines_are_not_read():
    prob = np.zeros((128, 256), dtype=np.float32)
    prob[20:36, 30:200] = prob[80:96, 30:200] = 0.9
    frame = np.zeros((128, 256, 3), dtype=np.uint8)
    assert len(fake_engine(prob).recognize(frame).pieces) == 2
    (box, _text), = fake_engine(prob).recognize(frame, want=lambda line: line.top > 60).pieces
    assert box.top == 80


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


def test_slanted_block_reports_its_corners():
    (box, _text), = fake_engine(bar(15.0)).recognize(
        np.zeros((128, 256, 3), dtype=np.uint8)).blocks
    a, b, _c, d = box.quad
    assert abs(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) - 15) < 0.5
    assert abs(math.dist(a, b) - 160) < 4 and abs(math.dist(a, d) - 14) < 3


def test_corners_of_joined_lines():
    from lcsay.ocr import Box, TiltedBox, _union

    def line(cy, angle):
        return TiltedBox(200, cy, 200, 20, math.radians(angle), 1.0).layout(400, 400)

    a, b, _c, d = _union([line(180, 10), line(220, 10)]).outline.quad
    assert abs(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) - 10) < 0.1
    assert abs(math.dist(a, d) - (20 + 40 * math.cos(math.radians(10)))) < 0.1
    assert _union([line(180, 10), line(220, 30)]).outline.quad is None     # 歪得不一样
    assert _union([Box(0, 0, 9, 9), Box(0, 9, 9, 18)]).outline.quad is None


def test_ctc_confidence_is_not_softmaxed_twice():
    """模型输出本来就是概率：0.97 就该是 0.97，不是被再压扁一次的 0.01。"""
    text, score = ctc_decode(spelling(0.97), ["A"])
    assert text == "A"
    assert score > 0.95
    logits = np.array([[[0.0, 10.0, 0.0]]], dtype=np.float32)       # 没归一化的才做 softmax
    assert ctc_decode(logits, ["A"])[1] > 0.99


def test_thin_result_on_wide_line_is_discounted():
    """主模型读俄文只吐出一个逗号时把握有 0.93，但那条宽条里本该有三十几个字。"""
    assert adjusted_score(",", 0.93, 15.0) < 0.2
    assert adjusted_score("按任意键开始游戏", 0.99, 9.0) > 0.9      # 汉字密度低也不误伤
    assert adjusted_score("Press any button", 0.99, 8.0) > 0.9
    assert adjusted_score("", 0.9, 5.0) == 0.0


def test_arabic_visual_order_is_flipped_back():
    assert visual_to_logical("ةبعللا ءدبل") == "لبدء اللعبة"
    assert visual_to_logical("2024 ةنس") == "سنة 2024"                # 数字不倒
    assert visual_to_logical("Hello world") == "Hello world"


def packed_engine(main: np.ndarray, **packs: np.ndarray) -> OcrEngine:
    engine = fake_engine(np.zeros((8, 8), dtype=np.float32))
    engine._recs = {MAIN: stub_model(MAIN, main, ["A"])}
    for name, out in packs.items():
        engine._recs[name] = stub_model(name, out, ["B"])
    return engine


def test_confident_main_never_calls_language_packs():
    class Boom(_Session):
        def run(self, *_args):
            raise AssertionError("main 够自信，不该去试语言包")

    engine = packed_engine(spelling(0.98), korean=spelling(0.5))
    engine._recs["korean"]._session = Boom(None)
    text, score, name = engine.read_line(np.zeros((48, 48, 3), dtype=np.uint8))
    assert (text, name) == ("A", MAIN)
    assert score >= 0.9


def test_unsure_main_hands_the_line_to_the_best_pack():
    engine = packed_engine(spelling(0.4), korean=spelling(0.99), thai=spelling(0.6))
    text, _score, name = engine.read_line(np.zeros((48, 48, 3), dtype=np.uint8))
    assert (text, name) == ("B", "korean")


class _Spy(_Session):
    def __init__(self, output, log, label):
        super().__init__(output)
        self.log, self.label = log, label

    def run(self, _names, _feed):
        self.log.append(self.label)
        return [self.output]


def spied(engine: OcrEngine) -> list[str]:
    log: list[str] = []
    for name, model in engine._recs.items():
        model._session = _Spy(model._session.output, log, name)
    return log


def test_packs_are_tried_in_order_until_one_is_sure(monkeypatch):
    monkeypatch.setattr("lcsay.ocr.MIN_DENSITY", 0.0)             # 桩模型只吐一个字，别按密度打折
    engine = packed_engine(spelling(0.4), korean=spelling(0.5), thai=spelling(0.99),
                           arabic=spelling(0.6))
    log = spied(engine)
    text, _score, name = engine.read_line(np.zeros((48, 960, 3), dtype=np.uint8))
    assert (text, name) == ("B", "thai")
    assert log == [MAIN, "korean", "thai"]                         # thai 够把握了，arabic 没再试


def test_pack_that_won_last_is_tried_first_next_line(monkeypatch):
    monkeypatch.setattr("lcsay.ocr.MIN_DENSITY", 0.0)
    engine = packed_engine(spelling(0.4), korean=spelling(0.5), thai=spelling(0.99))
    log = spied(engine)
    crop = np.zeros((48, 960, 3), dtype=np.uint8)
    engine.read_line(crop)
    log.clear()
    _text, _score, name = engine.read_line(crop)                   # 第二行：thai 直接排第一
    assert name == "thai"
    assert log == [MAIN, "thai"]
    assert engine.winners["thai"] == 2


def test_set_packs_adds_and_drops_models():
    engine = packed_engine(spelling(0.98), korean=spelling(0.5))
    engine.set_packs({"thai": (__import__("pathlib").Path("x.onnx"), ["T"])})
    assert engine.pack_names == ["thai"]
