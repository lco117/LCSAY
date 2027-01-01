"""PyInstaller 运行时钩子（Linux），最先执行。

启动器靠 LD_LIBRARY_PATH 让程序先找包里的库。这个变量会传给子进程，pactl、xdg-open、浏览器
也去用包里的库就会崩，所以还原它；程序自己不受影响，系统在进程启动时就读过了。
"""


def _setup() -> None:
    import ctypes.util
    import os
    import sys

    before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if before:
        os.environ["LD_LIBRARY_PATH"] = before
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)

    # sounddevice 用 find_library 找 PortAudio，它只看系统目录，看不到包里带的
    bundled = os.path.join(sys._MEIPASS, "libportaudio.so.2")
    find = ctypes.util.find_library
    ctypes.util.find_library = lambda name: bundled if name == "portaudio" else find(name)


_setup()
del _setup
