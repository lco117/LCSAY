"""入口：无参数启动 GUI，带参数走命令行。"""

from __future__ import annotations

import sys


def main() -> int:
    argv = sys.argv[1:]
    if argv:
        from .cli import main as cli_main

        return cli_main(argv)
    from .ui.app import main as gui_main

    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())
