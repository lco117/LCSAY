"""PyInstaller 入口（等价于 `python -m lcsay`）。

打包成窗口程序后 sys.stdout / sys.stderr 是 None，cli.py 里会尝试
AttachConsole(ATTACH_PARENT_PROCESS) 抢回父控制台；这里只做入口转发。
"""

from __future__ import annotations

import multiprocessing
import sys


def main() -> int:
    from lcsay.__main__ import main as entry

    return entry()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
