"""把 QImage 变成 SteamVR 能用的 OpenGL 纹理。

不用 `SetOverlayRaw`：连续换图一两百次之后它会一直报错。
上下文用 QtGui 自带的，纹理函数直接调 opengl32（都是 GL 1.1 的导出），不加依赖。
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QOffscreenSurface, QOpenGLContext

log = logging.getLogger("ui.vr.gl")

_TEXTURE_2D = 0x0DE1
_MIN_FILTER, _MAG_FILTER, _LINEAR = 0x2801, 0x2800, 0x2601
_WRAP_S, _WRAP_T, _CLAMP_TO_EDGE = 0x2802, 0x2803, 0x812F
_RGBA8, _BGRA, _UNSIGNED_BYTE = 0x8058, 0x80E1, 0x1401
_RENDERER = 0x1F01


class GlError(Exception):
    """建不出 OpenGL 上下文。"""


class TextureUploader:
    """每个叠加层一张纹理（按 `key` 区分）。只在主线程用。"""

    def __init__(self) -> None:
        self.context = QOpenGLContext()
        if not self.context.create():
            raise GlError("创建 OpenGL 上下文失败")
        self.surface = QOffscreenSurface()
        self.surface.setFormat(self.context.format())
        self.surface.create()
        self._current()
        gl = ctypes.WinDLL("opengl32")
        uint_p = ctypes.POINTER(ctypes.c_uint)
        gl.glGenTextures.argtypes = [ctypes.c_int, uint_p]
        gl.glDeleteTextures.argtypes = [ctypes.c_int, uint_p]
        gl.glBindTexture.argtypes = [ctypes.c_uint, ctypes.c_uint]
        gl.glTexParameteri.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
        gl.glTexImage2D.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_void_p]
        gl.glGetString.argtypes = [ctypes.c_uint]
        gl.glGetString.restype = wintypes.LPCSTR
        self.gl = gl
        self.textures: dict[str, int] = {}
        name = gl.glGetString(_RENDERER) or b""
        self.renderer = name.decode("ascii", errors="replace")
        log.info("VR 纹理使用的显卡：%s", self.renderer)

    def _current(self) -> None:
        if not self.context.makeCurrent(self.surface):
            raise GlError("切换 OpenGL 上下文失败")

    def upload(self, key: str, image: QImage) -> int:
        self._current()
        gl = self.gl
        texture = self.textures.get(key)
        if texture is None:
            name = ctypes.c_uint()
            gl.glGenTextures(1, ctypes.byref(name))
            texture = self.textures[key] = int(name.value)
            gl.glBindTexture(_TEXTURE_2D, texture)
            for parameter, value in ((_MIN_FILTER, _LINEAR), (_MAG_FILTER, _LINEAR),
                                     (_WRAP_S, _CLAMP_TO_EDGE), (_WRAP_T, _CLAMP_TO_EDGE)):
                gl.glTexParameteri(_TEXTURE_2D, parameter, value)
        # QImage 的 32 位格式在内存里就是 BGRA，直接传，不做通道换序（整窗换序要几十毫秒）。
        # 带透明的图要先解掉预乘；不透明的整窗图（RGB32）原样用
        if image.format() != QImage.Format.Format_RGB32:
            image = image.convertToFormat(QImage.Format.Format_ARGB32)
        flipped = image.flipped(Qt.Orientation.Vertical)     # GL 的第一行在底下
        pixels = (ctypes.c_char * flipped.sizeInBytes()).from_buffer(flipped.bits())
        gl.glBindTexture(_TEXTURE_2D, texture)
        gl.glTexImage2D(_TEXTURE_2D, 0, _RGBA8, flipped.width(), flipped.height(), 0, _BGRA,
                        _UNSIGNED_BYTE, ctypes.addressof(pixels))
        gl.glFlush()
        return texture

    def close(self) -> None:
        try:
            self._current()
            for texture in self.textures.values():
                self.gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(texture)))
            self.context.doneCurrent()
        except Exception as exc:                # noqa: BLE001 - 退出时清理，失败无所谓
            log.debug("清理 VR 纹理失败：%s", exc)
        self.textures.clear()
