import pytest

pytest.importorskip("PySide6")

from lcsay.settings import Settings
from lcsay.ui.widgets.wallpaper import cover_rect


def test_cover_rect_fills_without_distortion():
    r = cover_rect(1600, 900, 800, 800)          # 窗口更方：左右裁
    assert r.height() == 900 and abs(r.width() - 900) < 1e-6
    assert abs(r.center().x() - 800) < 1e-6
    r = cover_rect(1000, 1000, 1000, 500)        # 窗口更扁：上下裁
    assert r.width() == 1000 and abs(r.height() - 500) < 1e-6


def test_bg_dim_is_clamped():
    s = Settings(bg_dim=5)
    s.normalize()
    assert s.bg_dim == 40
