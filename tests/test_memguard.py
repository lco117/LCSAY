"""内存吃紧的判定、迟滞，和界面卡住时留证。"""

from __future__ import annotations

from lcsay import memguard


def test_tight_has_hysteresis():
    assert not memguard.is_tight(0.80, 4.0, False)
    assert memguard.is_tight(0.93, 4.0, False)
    assert memguard.is_tight(0.70, 0.5, False)           # 内存小的机器按空闲量算
    assert memguard.is_tight(0.90, 3.0, True)            # 还没降到 LOW 以下：继续算吃紧
    assert not memguard.is_tight(0.80, 3.0, True)
    assert memguard.is_tight(0.80, 1.2, True)            # 比例降下来了但空闲还不够


def test_guard_reports_only_changes(monkeypatch):
    monkeypatch.setattr(memguard, "give_back_memory", lambda: None)
    readings = iter([(0.5, 8.0), (0.95, 0.8), (0.96, 0.7), (0.80, 4.0), (0.80, 4.0)])
    seen: list[bool] = []
    guard = memguard.MemoryGuard(lambda tight, _r, _f: seen.append(tight),
                                 read=lambda: next(readings))
    for _ in range(5):
        guard.check()
    assert seen == [True, False]


def test_stall_watch_dumps_once_per_stall(tmp_path):
    watch = memguard.StallWatch(lambda: tmp_path, threshold=0.0)
    assert watch.check() is not None
    assert watch.check() is None                         # 同一次卡住不重复写
    watch.beat()
    assert watch.check() is not None
    dumps = sorted(tmp_path.glob("stall-*.txt"))
    assert dumps and "调用栈" in dumps[0].read_text(encoding="utf-8")
