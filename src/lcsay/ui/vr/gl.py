"""把 QImage 变成 SteamVR 能用的 OpenGL 纹理：Linux 上没有 Direct3D。

和 `d3d.TextureUploader` 的用法一样。GL 函数直接调系统的 libGL，不经过 Qt 的包装：
只用到几个最老的函数，每个 libGL 都有。SteamVR 只认 GLX 的上下文，所以界面要走 X11（默认就是）。
"""

from __future__ import annotations

import ctypes
import logging
from typing import Any

import numpy as np
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext

log = logging.getLogger("ui.vr.gl")

_TEXTURE_2D = 0x0DE1
_MAG_FILTER, _MIN_FILTER, _WRAP_S, _WRAP_T = 0x2800, 0x2801, 0x2802, 0x2803
_LINEAR, _CLAMP_TO_EDGE = 0x2601, 0x812F
_RGBA, _RGBA8, _BGR, _UNSIGNED_BYTE = 0x1908, 0x8058, 0x80E0, 0x1401
_WIDTH, _HEIGHT = 0x1000, 0x1001
_RENDERER, _PACK_ALIGNMENT = 0x1F01, 0x0D05

_INT, _UINT, _PTR = ctypes.c_int, ctypes.c_uint, ctypes.c_void_p
_FUNCTIONS: dict[str, tuple[Any, tuple]] = {
    "glXGetCurrentContext": (_PTR, ()),
    "glGetString": (ctypes.c_char_p, (_UINT,)),
    "glGetError": (_UINT, ()),
    "glGenTextures": (None, (_INT, ctypes.POINTER(_UINT))),
    "glDeleteTextures": (None, (_INT, ctypes.POINTER(_UINT))),
    "glBindTexture": (None, (_UINT, _UINT)),
    "glTexParameteri": (None, (_UINT, _UINT, _INT)),
    "glTexImage2D": (None, (_UINT, _INT, _INT, _INT, _INT, _INT, _UINT, _UINT, _PTR)),
    "glTexSubImage2D": (None, (_UINT, _INT, _INT, _INT, _INT, _INT, _UINT, _UINT, _PTR)),
    "glGetTexLevelParameteriv": (None, (_UINT, _INT, _UINT, ctypes.POINTER(_INT))),
    "glGetTexImage": (None, (_UINT, _INT, _UINT, _UINT, _PTR)),
    "glPixelStorei": (None, (_UINT, _INT)),
    "glFlush": (None, ()),
}


class GlError(Exception):
    """建不出 OpenGL 上下文或纹理。"""


def _load() -> Any:
    try:
        library = ctypes.CDLL("libGL.so.1")
        for name, (result, args) in _FUNCTIONS.items():
            func = getattr(library, name)
            func.restype, func.argtypes = result, list(args)
    except (OSError, AttributeError) as exc:
        raise GlError(f"libGL.so.1：{exc}") from exc
    return library


class TextureUploader:
    """每个叠加层一张纹理（按 `key` 区分）。只在主线程用。"""

    #: 和 Direct3D 那份对齐：取 VR 画面时不需要设备
    device = 0

    def __init__(self, _adapter_index: int = -1) -> None:
        self._gl = _load()
        self._context = QOpenGLContext()
        self._surface = QOffscreenSurface()
        #: key → (纹理, 宽, 高)
        self.textures: dict[str, tuple[int, int, int]] = {}
        self._retired: list[int] = []
        if not self._context.create():
            raise GlError("建不出 OpenGL 上下文")
        self._surface.setFormat(self._context.format())
        self._surface.create()
        self.make_current()
        if not self._gl.glXGetCurrentContext():
            raise GlError("OpenGL 不是走 GLX 的；别把 QT_QPA_PLATFORM 设成 wayland")
        self.renderer = (self._gl.glGetString(_RENDERER) or b"").decode("utf-8", "replace")
        log.info("VR 纹理使用的显卡：%s", self.renderer)

    def make_current(self) -> None:
        """SteamVR 的 OpenGL 调用都要在我们的上下文里做。"""
        if not self._context.makeCurrent(self._surface):
            raise GlError("切不到 OpenGL 上下文")
        while self._gl.glGetError():            # 清掉别处留下的，后面查到的才是自己的
            pass

    def _check(self, what: str) -> None:
        error = self._gl.glGetError()
        if error:
            raise GlError(f"{what}失败（0x{error:04X}）")

    def _create(self, width: int, height: int) -> int:
        name = _UINT()
        self._gl.glGenTextures(1, ctypes.byref(name))
        self._gl.glBindTexture(_TEXTURE_2D, name)
        for option, value in ((_MIN_FILTER, _LINEAR), (_MAG_FILTER, _LINEAR),
                              (_WRAP_S, _CLAMP_TO_EDGE), (_WRAP_T, _CLAMP_TO_EDGE)):
            self._gl.glTexParameteri(_TEXTURE_2D, option, value)
        self._gl.glTexImage2D(_TEXTURE_2D, 0, _RGBA8, width, height, 0, _RGBA, _UNSIGNED_BYTE,
                              None)
        self._check("创建纹理")
        return int(name.value)

    def upload(self, key: str, image: QImage) -> int:
        """写进 `key` 的纹理，返回纹理号。写完上下文还是当前的，紧接着就能交给 SteamVR。"""
        self.make_current()
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        width, height = image.width(), image.height()
        entry = self.textures.get(key)
        if entry is None or entry[1:] != (width, height):
            if entry is not None:
                self._retired.append(entry[0])
            entry = self.textures[key] = (self._create(width, height), width, height)
        # OpenGL 的纹理从最下面一行排起，和 QImage 是反的
        rows = np.frombuffer(image.constBits(), np.uint8).reshape(height, width * 4)
        pixels = np.ascontiguousarray(rows[::-1])
        self._gl.glBindTexture(_TEXTURE_2D, entry[0])
        self._gl.glTexSubImage2D(_TEXTURE_2D, 0, 0, 0, width, height, _RGBA, _UNSIGNED_BYTE,
                                 pixels.ctypes.data)
        self._check("写纹理")
        return entry[0]

    def read_view(self, view: int) -> np.ndarray:
        """把一张纹理读回内存，返回 BGR（高, 宽, 3），从上到下。给 VR 框选用。"""
        self.make_current()
        self._gl.glBindTexture(_TEXTURE_2D, view)
        width, height = _INT(), _INT()
        self._gl.glGetTexLevelParameteriv(_TEXTURE_2D, 0, _WIDTH, ctypes.byref(width))
        self._gl.glGetTexLevelParameteriv(_TEXTURE_2D, 0, _HEIGHT, ctypes.byref(height))
        self._check("查 VR 画面的大小")
        if width.value <= 0 or height.value <= 0:
            raise GlError("VR 画面是空的")
        pixels = np.empty((height.value, width.value, 3), np.uint8)
        self._gl.glPixelStorei(_PACK_ALIGNMENT, 1)
        self._gl.glGetTexImage(_TEXTURE_2D, 0, _BGR, _UNSIGNED_BYTE, pixels.ctypes.data)
        self._check("读 VR 画面")
        return np.ascontiguousarray(pixels[::-1])

    def _delete(self, texture: int) -> None:
        self._gl.glDeleteTextures(1, ctypes.byref(_UINT(texture)))

    def flush(self) -> None:
        self._gl.glFlush()
        while self._retired:
            self._delete(self._retired.pop())

    def close(self) -> None:
        self.make_current()
        for texture, _width, _height in self.textures.values():
            self._delete(texture)
        self.textures.clear()
        while self._retired:
            self._delete(self._retired.pop())
        self._context.doneCurrent()
        self._surface.destroy()
