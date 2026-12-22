"""启动耗时记录。"""

from lcsay.boot import BootTimer


def test_summary_lists_stages_in_order():
    timer = BootTimer()
    timer.before_ms = 100.0
    timer.mark("甲")
    timer.mark("乙")
    text = timer.summary()
    assert text.index("进程启动到入口 100") < text.index("甲") < text.index("乙")


def test_summary_without_process_age():
    timer = BootTimer()
    timer.before_ms = None
    assert "进程启动到入口" not in timer.summary()


def test_summary_mentions_native_splash():
    timer = BootTimer()
    timer.before_ms = 300.0
    assert "启动画面" not in timer.summary()
    timer.splash_ms = 180.4
    assert timer.summary().startswith("启动耗时 300 ms（启动画面在 180 ms 时出现）：")


def test_details_are_listed_but_not_added_to_the_total():
    from lcsay.boot import BootTimer

    timer = BootTimer()
    timer.before_ms = None
    timer.stages = [("主窗口", 600.0)]
    timer.detail("建系统窗口", 550.0)
    timer.detail("后台字体库", None)
    text = timer.summary()
    assert "启动耗时 600 ms" in text
    assert text.endswith("；其中 建系统窗口 550，后台字体库 没做完")
