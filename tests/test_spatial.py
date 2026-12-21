import numpy as np

from lcsay.spatial import FAR, MID, NEAR, SpatialTracker, arrow, classify, pan_of, stereo_split
from lcsay.vision_name import Tag, match_name, pan_to_x, similarity


def test_stereo_split_and_pan():
    frames = np.zeros((100, 2), dtype=np.float32)
    frames[:, 1] = 0.3                      # 只有右声道
    left, right = stereo_split(frames.reshape(-1), 2)
    assert left == 0 and right > 0.29
    assert pan_of(left, right) == 1.0
    assert abs(pan_of(0.2, 0.2)) < 1e-9


def test_mono_is_center():
    left, right = stereo_split(np.full(64, 0.1, dtype=np.float32), 1)
    assert left == right and pan_of(left, right) == 0.0


def test_classify_and_arrow():
    assert classify(-20) == NEAR and classify(-40) == MID and classify(-60) == FAR
    assert arrow(0.0) == "◆"
    assert arrow(-0.9) == "◀◀◀" and arrow(0.3) == "▶"
    assert arrow(0.6, FAR) == "(▶▶)"
    assert arrow(None) == ""


def test_tracker_weights_loud_side_and_resets():
    t = SpatialTracker()
    for _ in range(5):
        t.feed(0.01, 0.0)                   # 左边很轻
    for _ in range(5):
        t.feed(0.0, 0.2)                    # 右边很响
    t.commit(True)
    info = t.take()
    assert info is not None and info.pan > 0.9 and info.dist == NEAR
    assert t.take() is None                 # 取过就清零


def test_tracker_ignores_silence():
    t = SpatialTracker()
    t.feed(1e-5, 1e-5)
    t.commit(True)
    assert t.take() is None and t.live() is None


def test_tracker_counts_only_voice():
    t = SpatialTracker()
    t.feed(0.3, 0.0)                        # 左边一声响动，判为不是人声
    t.commit(False)
    t.feed(0.0, 0.1)                        # 右边有人说话
    t.commit(True)
    info = t.take()
    assert info is not None and info.pan == 1.0


def test_pan_to_x():
    assert abs(pan_to_x(0.0) - 0.5) < 1e-9
    assert pan_to_x(0.3) > 0.5 > pan_to_x(-0.3)
    assert pan_to_x(0.9) is None            # 偏出视野


def test_match_name_prefers_roster_and_position():
    roster = ["Alice", "Bob"]
    tags = [Tag(0.2, "Alice"), Tag(0.8, "Bob"), Tag(0.82, "EXIT")]
    assert match_name(tags, roster, 0.8) == "Bob"
    assert match_name(tags, roster, 0.2) == "Alice"
    assert match_name(tags, roster, 0.5) == ""          # 两边都太远
    assert match_name([Tag(0.5, "EXIT")], roster, 0.5) == ""
    assert similarity("Alic", "Alice") >= 0.8           # 被截断的名牌


def test_match_name_empty_roster():
    assert match_name([Tag(0.5, "Alice")], [], 0.5) == ""
