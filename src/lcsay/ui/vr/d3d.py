"""把 QImage 变成 SteamVR 能用的 Direct3D 11 纹理。

另外两条路在 SteamVR 2.19 上实测都不行：`SetOverlayRaw` 连续换图一两百次后一直报错；
OpenGL 纹理只有第一帧生效，之后的提交不报错、画面也不更新。
直接用 ctypes 调系统自带的 d3d11 / dxgi，不加依赖。
"""

from __future__ import annotations

import ctypes
import logging
import uuid
from ctypes import wintypes
from typing import Any

import numpy as np
from PySide6.QtGui import QImage

log = logging.getLogger("ui.vr.d3d")

_IID_DXGI_FACTORY1 = "770aae78-f26f-4dba-a829-253c83d1b387"
_DRIVER_UNKNOWN, _DRIVER_HARDWARE = 0, 1
_BGRA_SUPPORT = 0x20
_SDK_VERSION = 7
_FORMAT_R8G8B8A8_UNORM = 28
_BIND_SHADER_RESOURCE, _BIND_RENDER_TARGET = 0x8, 0x20
_MISC_SHARED = 0x2
_USAGE_STAGING = 3
_CPU_ACCESS_READ = 0x20000
_MAP_READ = 1
#: 镜像纹理可能的格式 → 读法
# 每组都带 _TYPELESS：镜像纹理常是无类型的（实机上拿到过 27），字节排法和有类型的一样
_RGBA8 = {27, 28, 29}               # R8G8B8A8_TYPELESS / _UNORM(_SRGB)
_BGRA8 = {87, 90, 91}               # B8G8R8A8_UNORM / _TYPELESS / _UNORM_SRGB
_RGB10A2 = {23, 24}                 # R10G10B10A2_TYPELESS / _UNORM
_RGBA16F = {9, 10}                  # R16G16B16A16_TYPELESS / _FLOAT（线性）

# 虚函数表里的位置（按 d3d11.h / dxgi.h 的声明顺序）
_RELEASE = 2
_FACTORY_ENUM_ADAPTERS = 7
_ADAPTER_GET_DESC = 8
_DEVICE_CREATE_TEXTURE2D = 5
_CONTEXT_UPDATE_SUBRESOURCE = 48
_CONTEXT_MAP = 14
_CONTEXT_UNMAP = 15
_CONTEXT_COPY_RESOURCE = 47
_VIEW_GET_RESOURCE = 7
_TEXTURE_GET_DESC = 10
_CONTEXT_FLUSH = 111


class D3dError(Exception):
    """建不出 Direct3D 设备或纹理。"""


class _TextureDesc(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint) for name in (
        "Width", "Height", "MipLevels", "ArraySize", "Format", "SampleCount",
        "SampleQuality", "Usage", "BindFlags", "CPUAccessFlags", "MiscFlags")]


class _Mapped(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint),
                ("DepthPitch", ctypes.c_uint)]


class _AdapterDesc(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128),
                ("VendorId", ctypes.c_uint), ("DeviceId", ctypes.c_uint),
                ("SubSysId", ctypes.c_uint), ("Revision", ctypes.c_uint),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("LuidLow", wintypes.DWORD), ("LuidHigh", wintypes.LONG)]


def _call(obj: ctypes.c_void_p, index: int, restype: Any, argtypes: tuple, *args: Any) -> Any:
    """调 COM 对象的第 `index` 个虚函数。"""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(table[index])(obj, *args)


def _release(obj: ctypes.c_void_p | None) -> None:
    if obj:
        _call(obj, _RELEASE, ctypes.c_ulong, ())


def _check(result: int, what: str) -> None:
    if result < 0:
        raise D3dError(f"{what}失败（0x{result & 0xFFFFFFFF:08X}）")


def _adapter(index: int) -> ctypes.c_void_p | None:
    """SteamVR 合成器用的那块显卡；拿不到就返回 None（用系统默认的）。"""
    if index < 0:
        return None
    create = ctypes.WinDLL("dxgi").CreateDXGIFactory1
    create.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    factory = ctypes.c_void_p()
    _check(create(uuid.UUID(_IID_DXGI_FACTORY1).bytes_le, ctypes.byref(factory)),
           "创建 DXGI 工厂")
    try:
        found = ctypes.c_void_p()
        result = _call(factory, _FACTORY_ENUM_ADAPTERS, ctypes.c_long,
                       (ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)),
                       index, ctypes.byref(found))
        return found if result >= 0 else None
    finally:
        _release(factory)


class TextureUploader:
    """每个叠加层一张纹理（按 `key` 区分）。只在主线程用。

    用法：`texture = upload(key, image)`，交给 SteamVR，然后 `flush()` ——
    SteamVR 的拷贝命令排在我们的设备上下文里，不冲刷就一直不执行。
    """

    def __init__(self, adapter_index: int = -1) -> None:
        self.device = ctypes.c_void_p()
        self.context = ctypes.c_void_p()
        #: key → (纹理, 宽, 高)
        self.textures: dict[str, tuple[ctypes.c_void_p, int, int]] = {}
        #: 换尺寸时淘汰下来的旧纹理：提交完新的才能释放
        self._retired: list[ctypes.c_void_p] = []
        create = ctypes.WinDLL("d3d11").D3D11CreateDevice
        create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint,
                           ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                           ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_long
        adapter = _adapter(adapter_index)
        try:
            _check(create(adapter, _DRIVER_UNKNOWN if adapter else _DRIVER_HARDWARE, None,
                          _BGRA_SUPPORT, None, 0, _SDK_VERSION, ctypes.byref(self.device),
                          None, ctypes.byref(self.context)), "创建 Direct3D 设备")
            self.renderer = self._describe(adapter)
        finally:
            _release(adapter)
        log.info("VR 纹理使用的显卡：%s", self.renderer)

    @staticmethod
    def _describe(adapter: ctypes.c_void_p | None) -> str:
        if not adapter:
            return "系统默认"
        desc = _AdapterDesc()
        result = _call(adapter, _ADAPTER_GET_DESC, ctypes.c_long,
                       (ctypes.POINTER(_AdapterDesc),), ctypes.byref(desc))
        return str(desc.Description) if result >= 0 else "未知"

    def _create(self, width: int, height: int) -> ctypes.c_void_p:
        desc = _TextureDesc(width, height, 1, 1, _FORMAT_R8G8B8A8_UNORM, 1, 0, 0,
                            _BIND_SHADER_RESOURCE | _BIND_RENDER_TARGET, 0, _MISC_SHARED)
        texture = ctypes.c_void_p()
        _check(_call(self.device, _DEVICE_CREATE_TEXTURE2D, ctypes.c_long,
                     (ctypes.POINTER(_TextureDesc), ctypes.c_void_p,
                      ctypes.POINTER(ctypes.c_void_p)),
                     ctypes.byref(desc), None, ctypes.byref(texture)), "创建纹理")
        return texture

    def upload(self, key: str, image: QImage) -> int:
        """写进 `key` 的纹理，返回 `ID3D11Texture2D*` 的地址。"""
        # 按 RGBA 传、透明度不预乘。别图省事用 BGRA：SteamVR 回读出来红蓝是反的
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        width, height = image.width(), image.height()
        entry = self.textures.get(key)
        if entry is None or entry[1:] != (width, height):
            if entry is not None:
                self._retired.append(entry[0])
            entry = self.textures[key] = (self._create(width, height), width, height)
        texture = entry[0]
        pixels = (ctypes.c_char * image.sizeInBytes()).from_buffer(image.bits())
        _call(self.context, _CONTEXT_UPDATE_SUBRESOURCE, None,
              (ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
               ctypes.c_uint, ctypes.c_uint),
              texture, 0, None, ctypes.addressof(pixels), image.bytesPerLine(), 0)
        return int(texture.value or 0)

    def read_view(self, view: int) -> np.ndarray:
        """把一个 `ID3D11ShaderResourceView*` 背后的纹理读回内存，返回 BGR（高, 宽, 3）。

        给 VR 框选用：SteamVR 的镜像纹理只能在显卡上看，要先拷进一张 CPU 可读的纹理。
        """
        resource = ctypes.c_void_p()
        _call(ctypes.c_void_p(view), _VIEW_GET_RESOURCE, None,
              (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(resource))
        if not resource:
            raise D3dError("镜像纹理是空的")
        staging = ctypes.c_void_p()
        try:
            desc = _TextureDesc()
            _call(resource, _TEXTURE_GET_DESC, None, (ctypes.POINTER(_TextureDesc),),
                  ctypes.byref(desc))
            copy = _TextureDesc(desc.Width, desc.Height, 1, 1, desc.Format, 1, 0,
                                _USAGE_STAGING, 0, _CPU_ACCESS_READ, 0)
            _check(_call(self.device, _DEVICE_CREATE_TEXTURE2D, ctypes.c_long,
                         (ctypes.POINTER(_TextureDesc), ctypes.c_void_p,
                          ctypes.POINTER(ctypes.c_void_p)),
                         ctypes.byref(copy), None, ctypes.byref(staging)), "创建读回纹理")
            _call(self.context, _CONTEXT_COPY_RESOURCE, None,
                  (ctypes.c_void_p, ctypes.c_void_p), staging, resource)
            mapped = _Mapped()
            _check(_call(self.context, _CONTEXT_MAP, ctypes.c_long,
                         (ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                          ctypes.POINTER(_Mapped)),
                         staging, 0, _MAP_READ, 0, ctypes.byref(mapped)), "读取纹理")
            try:
                pitch, height = int(mapped.RowPitch), int(desc.Height)
                raw = ctypes.string_at(mapped.pData, pitch * height)
            finally:
                _call(self.context, _CONTEXT_UNMAP, None, (ctypes.c_void_p, ctypes.c_uint),
                      staging, 0)
            return to_bgr(raw, int(desc.Width), height, pitch, int(desc.Format))
        finally:
            _release(staging)
            _release(resource)              # GetResource 加过引用

    def flush(self) -> None:
        _call(self.context, _CONTEXT_FLUSH, None, ())
        while self._retired:
            _release(self._retired.pop())

    def close(self) -> None:
        for texture, _width, _height in self.textures.values():
            _release(texture)
        self.textures.clear()
        while self._retired:
            _release(self._retired.pop())
        _release(self.context)
        _release(self.device)
        self.context = ctypes.c_void_p()
        self.device = ctypes.c_void_p()


def to_bgr(raw: bytes, width: int, height: int, pitch: int, fmt: int) -> np.ndarray:
    """按纹理格式把一块显存转成 BGR 字节图。"""
    if fmt in _RGBA16F:
        rows = np.frombuffer(raw, np.uint8).reshape(height, pitch)[:, :width * 8]
        linear = rows.copy().view(np.float16).reshape(height, width, 4)[..., :3]
        linear = np.clip(linear.astype(np.float32), 0.0, 1.0)
        srgb = np.where(linear <= 0.0031308, linear * 12.92,
                        1.055 * np.power(linear, 1 / 2.4) - 0.055)
        rgb = (srgb * 255.0 + 0.5).astype(np.uint8)
        return np.ascontiguousarray(rgb[..., ::-1])
    rows = np.frombuffer(raw, np.uint8).reshape(height, pitch)[:, :width * 4]
    pixels = rows.reshape(height, width, 4)
    if fmt in _RGBA8:
        return np.ascontiguousarray(pixels[..., 2::-1])
    if fmt in _BGRA8:
        return np.ascontiguousarray(pixels[..., :3])
    if fmt in _RGB10A2:
        words = pixels.copy().view(np.uint32).reshape(height, width)
        channels = [((words >> shift) & 0x3FF) >> 2 for shift in (20, 10, 0)]   # B G R
        return np.stack(channels, axis=-1).astype(np.uint8)
    raise D3dError(f"不认识的画面格式（DXGI {fmt}）")
