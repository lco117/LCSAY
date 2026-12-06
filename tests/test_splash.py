"""原生启动画面：图标一块块拼出来，再让横条一闪一闪。"""

from __future__ import annotations

import ctypes
import os

import pytest

from lcsay import winsplash as ws

windows_only = pytest.mark.skipif(os.name != "nt", reason="Win32 / GDI+")


def test_parts_appear_in_order_and_settle():
    assert ws.pose(-1) == {}
    for name, (start, end) in ws.SPANS.items():
        assert name not in ws.pose(start - 1)
        assert name in ws.pose(start)
        assert ws.pose(end)[name] == ws.FINAL_POSE[name]
        assert ws.pose(end + 500)[name] == ws.FINAL_POSE[name]          # 拼好就不再动
    starts = [start for start, _end in ws.SPANS.values()]
    assert starts == sorted(starts)                                     # 从下往上一层层来


def test_final_pose_is_the_real_icon():
    final = ws.FINAL_POSE
    assert final["base"] == pytest.approx((1.0, 1.0))
    assert final["mic"] == pytest.approx((236.0,))
    assert final["visor"] == pytest.approx((0.0, 1.0))
    assert final["holder"] == pytest.approx((1.0,))
    assert final["tail"] == pytest.approx((1.0, 0.0))


def test_tail_grows_out_of_holder():
    start, end = ws.SPANS["tail"]
    assert ws.SPANS["holder"][0] < start < ws.SPANS["holder"][1]      # 托架还在画时就长出来
    reaches = [ws.pose(t)["tail"][0] for t in range(start, end + 1, 10)]
    assert reaches[0] == 0 and max(reaches) > 1                       # 甩过头一点再弹回
    assert ws.pose(start)["tail"][1] == ws.TAIL_SWING


def test_assembly_finishes_before_main_window_stalls():
    # 打包版画面约 0.25 s 出现，建主窗口时约 0.9 s 起会卡住它：拼图标得在这之前播完
    assert ws.ASSEMBLED_MS - ws.FIRST_FRAME_MS <= 600


def test_pulse_beats_after_assembly():
    assert ws.pulse(ws.PULSE_FROM - 1) == 0
    samples = [ws.pulse(ws.PULSE_FROM + t) for t in range(0, ws.PULSE_PERIOD, 10)]
    assert max(samples) == pytest.approx(1.0, abs=0.01)
    assert min(samples) == 0 and all(0 <= s <= 1 for s in samples)
    assert ws.pulse(ws.PULSE_FROM + 123) == ws.pulse(ws.PULSE_FROM + 123 + ws.PULSE_PERIOD)


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def test_matrix_chain_applies_right_to_left():
    m = ws._chain(ws._move(10, 0), ws._scale(2))
    assert _apply(m, 1, 1) == (12, 2)                                   # 先放大再平移
    assert _apply(ws._about(5, 5, 3), 5, 5) == (5, 5)                   # 绕点缩放，那点不动
    assert _apply(ws.GROUP, 256, 255) == pytest.approx((256, 256))


def test_colors():
    assert ws._alpha(ws.WHITE, 0.5) == (128 << 24) | 0xF3F7FB
    assert ws._mix(ws.BLUE, ws.BLUE_LIT, 0) == ws.BLUE
    assert ws._mix(ws.BLUE, ws.BLUE_LIT, 1) == ws.BLUE_LIT


@windows_only
def test_final_frame_draws_icon():
    api = ws._Win32()
    token = ctypes.c_size_t(0)
    assert api.GdiplusStartup(ctypes.byref(token), ctypes.byref(ws._GdiplusStartupInput(1)),
                              None) == 0
    size = ws.ICON + 2 * ws.MARGIN
    canvas = ws._Canvas(api, size, dib=True)
    device = ws._chain(ws._move(ws.MARGIN, ws.MARGIN), ws._scale(ws.ICON / 448),
                       ws._move(-32, -32))
    painter = ws._IconPainter(api, device)
    try:
        for name in ws.PARTS:
            painter.part(canvas.graphics, name, ws.FINAL_POSE[name])
        api.GdipFlush(canvas.graphics, 1)

        def pixel(*outer):
            x, y = (round(v) for v in _apply(device, *outer))
            raw = ctypes.string_at(canvas.address + (y * size + x) * 4, 4)
            return (raw[3] << 24) | (raw[2] << 16) | (raw[1] << 8) | raw[0]

        def inner(x, y):
            return _apply(ws.GROUP, x, y)

        assert pixel(4, 4) >> 24 == 0                                   # 圆角外面透明
        assert pixel(60, 256) == ws.DARK                                # 底座
        assert pixel(*inner(256, 90)) == ws.BLUE                        # 麦克风顶上
        assert pixel(*inner(256, 167)) == ws.BLUE                       # 头显横条
        assert pixel(*inner(200, 172)) == ws.WHITE                      # 头显外壳
        assert pixel(*inner(128, 228)) == ws.WHITE                      # 托架左端
        assert pixel(*inner(256, 364)) == ws.WHITE                      # 托架底
        assert pixel(*inner(190, 400)) == ws.WHITE                      # 气泡尾巴
    finally:
        painter.free()
        canvas.free()
        api.GdiplusShutdown(token)
