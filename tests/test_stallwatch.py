"""界面卡住时留证。"""

from __future__ import annotations

from lcsay import stallwatch


def test_stall_watch_dumps_once_per_stall(tmp_path):
    watch = stallwatch.StallWatch(lambda: tmp_path, threshold=0.0)
    assert watch.check() is not None
    assert watch.check() is None                         # 同一次卡住不重复写
    watch.beat()
    assert watch.check() is not None
    dumps = sorted(tmp_path.glob("stall-*.txt"))
    assert dumps and "调用栈" in dumps[0].read_text(encoding="utf-8")
