"""线条图标：设计稿里的 24×24 SVG path，按当前颜色渲染成 QIcon / QPixmap。

图标只是几条 path，不值得为它们放一堆 .svg 文件；颜色要跟主题和选中态变，
所以每次按颜色现画（有缓存，画过的直接拿）。
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

#: 侧边栏页签 + 若干通用图标
PATHS: dict[str, str] = {
    "move": "M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3",
    "rotate": "M20 12a8 8 0 1 1-2.6-5.9M20 3.5V8h-4.5",
    "scale": "M4 14v6h6M4 20l7-7M14 4h6v6M20 4l-7 7",
    "eye": "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
    "eye_off": "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM4 4l16 16",
    "eraser": ("M7 20h13M4.5 15.5l9-9a2 2 0 0 1 3 0l3 3a2 2 0 0 1 0 3L13 20H9l-4.5-4.5z"
               "M9 11l6 6"),
    "board": "M4 4h16v13h-6l-2 3.5L10 17H4zM8 8.5h8M8 12.5h5",
    "plus": "M12 5v14M5 12h14",
    "filter": "M3 5h18l-7 8v6l-4-2v-4z",
    "pencil": "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
    "import": "M12 4v11M7 10.5l5 5 5-5M5 20h14",
    "export": "M12 15V4M7 8.5l5-5 5 5M5 20h14",
    "braces": ("M9 4H8a2 2 0 0 0-2 2v4l-2 2 2 2v4a2 2 0 0 0 2 2h1"
               "M15 4h1a2 2 0 0 1 2 2v4l2 2-2 2v4a2 2 0 0 1-2 2h-1"),
    "left": "M15 5l-7 7 7 7",
    "right": "M9 5l7 7-7 7",
    "home": "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
    "history": "M3.5 12a8.5 8.5 0 1 0 2.6-6.1M3 4v4h4M12 7.5V12l3.5 2",
    "stats": "M4 20V11M10 20V4M16 20v-6M22 20H2",
    "asr": "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
    "hotwords": "M4 6h16M4 12h16M4 18h10",
    "ocr": ("M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3"
            "M8 20H5a1 1 0 0 1-1-1v-3M8 12h8"),
    "translate": ("M4 5h9M8.5 3v2M6 5c.5 3 2.5 6 6 8M11 5c-.5 3-3 6-7 8M13 21l4-10 4 10"
                  "M14.5 17h5"),
    "translate_off": ("M4 5h9M8.5 3v2M6 5c.5 3 2.5 6 6 8M11 5c-.5 3-3 6-7 8M13 21l4-10 4 10"
                      "M14.5 17h5M3 21 21 3"),
    "output": "M4 12 20 4l-6 16-3-7z",
    "annotate": "M4 20l5-11 5 11M6 16h6M15 4h6M18 4v5M16 9h5",
    "vr": ("M4 7h16a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-4.5l-2-3h-3l-2 3H4a1 1 0 0 1-1-1V8"
           "a1 1 0 0 1 1-1zM7.5 11h.01M16.5 11h.01"),
    "pet": ("M12 3v3M12 6c5 0 8 3 8 7.5S17 20 12 20H9l-4 2 .8-3.5C4.5 17 4 15.3 4 13.5"
            "C4 9 7 6 12 6z"
            "M8.5 13h.01M15.5 13h.01"),
    "sounds": ("M9 18V6l11-2v12M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0z"
               "M20 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0z"),
    "plugins": ("M9 4a2 2 0 0 1 4 0v2h4a1 1 0 0 1 1 1v4h1a2 2 0 0 1 0 4h-1v4a1 1 0 0 1-1 1h-4v-1"
                "a2 2 0 0 0-4 0v1H5a1 1 0 0 1-1-1v-4h1a2 2 0 0 0 0-4H4V7a1 1 0 0 1 1-1h4z"),
    "log": "M6 3h9l4 4v14H6zM9 12h7M9 16h7M9 8h3",
    "about": "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01",
    "trash": "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6",
    "follow": "M8 9h8v6H8zM5 8l-4 4 4 4M19 8l4 4-4 4",
    "mic": "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
    "speaker": "M11 5 6 9H3v6h3l5 4zM15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13",
    "interpret": "M4 5h10v9H9l-4 3.5V14H4zM17.5 8.5a5 5 0 0 1 0 7M20 6a8.5 8.5 0 0 1 0 12",
    "search": "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
    "moon": "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z",
    "sun": ("M12 17a5 5 0 1 0 0-10 5 5 0 0 0 0 10zM12 1v2M12 21v2M4.2 4.2l1.4 1.4"
            "M18.4 18.4l1.4 1.4M1 12h2M21 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4"),
    "collapse": "M4 4h16v16H4zM9 4v16M15 10l-2 2 2 2",
    "expand": "M4 4h16v16H4zM9 4v16M13 10l2 2-2 2",
    "close": "M6 6l12 12M18 6 6 18",
    "lock": "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3",
    "refresh": "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
    "folder": "M3 7a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z",
    "copy": "M9 9h11v11H9zM5 15H4V4h11v1",
    "grip": "M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01",
    "play": "M8 5v14l11-7z",
    "star": "M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1.1 5.8L12 16.8l-5.3 2.8 1.1-5.8-4.3-4.1 5.9-.8z",
    "pause": "M9 5v14M15 5v14",
}

#: 标题栏三个窗口按钮：12×12 视框、细线
WINDOW_PATHS: dict[str, str] = {
    "min": "M1 6h10",
    "max": "M1.5 1.5h9v9h-9z",
    "restore": "M3.5 1.5h7v7M1.5 3.5h7v7h-7z",
    "win_close": "M1.5 1.5l9 9M10.5 1.5l-9 9",
}


def _svg(path: str, color: str, width: float, box: int) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box} {box}" fill="none" '
        f'stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
        f'stroke-linejoin="round"><path d="{path}"/></svg>'
    ).encode()


@lru_cache(maxsize=256)
def pixmap(name: str, color: str, size: int = 18, stroke: float = 1.8,
           ratio: float = 1.0) -> QPixmap:
    """按颜色画一张图标。`ratio` 是设备像素比：高缩放屏上要按物理像素画才不糊。"""
    if name == "star_on":
        data, box = _svg(PATHS["star"], color, stroke, 24).replace(
            b'fill="none"', f'fill="{color}"'.encode()), 24
    elif name in PATHS:
        data, box = _svg(PATHS[name], color, stroke, 24), 24
    else:
        data, box = _svg(WINDOW_PATHS.get(name, ""), color, 1.2, 12), 12
    del box
    renderer = QSvgRenderer(QByteArray(data))
    px = max(1, round(size * ratio))
    image = QPixmap(QSize(px, px))
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, px, px))
    painter.end()
    image.setDevicePixelRatio(ratio)
    return image


def icon(name: str, color: str, size: int = 18, stroke: float = 1.8,
         ratio: float = 1.0) -> QIcon:
    return QIcon(pixmap(name, color, size, stroke, ratio))
