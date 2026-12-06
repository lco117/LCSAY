"""入口：无参数启动 GUI，带参数走命令行。"""

from __future__ import annotations

import sys

#: 只带这些参数时还是开界面（见 cli.py）
GUI_FLAGS = frozenset({"-v", "--verbose", "--smoke-ui"})


def main() -> int:
    argv = sys.argv[1:]
    gui = set(argv) <= GUI_FLAGS
    if gui:                                     # 先挂启动画面，再去导入 Qt 和界面
        from . import winsplash

        winsplash.show()
    try:
        if argv:
            from .cli import main as cli_main

            return cli_main(argv)
        from .ui.app import main as gui_main

        return gui_main()
    finally:
        if gui:                                 # 起不来、出错弹框之前也要收掉
            winsplash.close()


if __name__ == "__main__":
    raise SystemExit(main())
