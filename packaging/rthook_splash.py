"""PyInstaller 运行时钩子：最先执行，赶在 PySide6 的钩子装载 Qt 之前挂上启动画面。

自定义钩子排在 PyInstaller 自带的钩子前面跑。自带的 PySide6 钩子会导入 QtCore，
冷启动时光装 Qt 的几个 DLL 就要好几秒，原来这段时间屏幕上什么都没有。
命令行用法（带别的参数）和多进程子进程不挂。
"""


def _show_splash() -> None:
    import sys

    from lcsay.__main__ import GUI_FLAGS

    if set(sys.argv[1:]) <= GUI_FLAGS:
        from lcsay import winsplash

        winsplash.show()


_show_splash()
del _show_splash
