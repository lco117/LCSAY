"""生成 VRChat 页面用的图：

- `docs/assets/vrc-icon.png`   —— 1024×1024，只放图形，圆形裁切安全
- `docs/assets/vrc-banner.png` —— 1800×600（3:1）
- `docs/assets/vrc-nameplate-centered.png` —— 2048×472，名牌横幅「居中」模式
- `docs/assets/vrc-nameplate-anchored.png` —— 2048×385，名牌横幅「左下角锚定」模式

名牌的两个尺寸来自第三方工具，官方没公布；以上传页面给的模板为准。

图形和字标直接取自 `assets/brand/` 下的 SVG，改了 logo 重跑一遍即可。
文字用系统字体（Segoe UI / 微软雅黑 / Yu Gothic UI），请在 Windows 上运行。

    python scripts/make_vrc_art.py
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPainterPath
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "assets" / "brand"
OUT = ROOT / "docs" / "assets"

BG = QColor("#0e1318")
CARD = QColor("#17212b")
TEXT = QColor("#f3f7fb")
MUTED = QColor("#9aa9b8")
ACCENT = QColor("#4da3ff")

SVG_NS = "http://www.w3.org/2000/svg"


def _figure_svg() -> QByteArray:
    """图标里的图形部分（去掉圆角底板），画布仍是原来的 512 坐标系。"""
    ElementTree.register_namespace("", SVG_NS)
    root = ElementTree.parse(BRAND / "lcsay-icon.svg").getroot()
    root.remove(root.find(f"{{{SVG_NS}}}rect"))
    group = root.find(f"{{{SVG_NS}}}g")
    del group.attrib["transform"]          # 原有缩放是配合底板的，这里自己定大小
    root.set("viewBox", "0 0 512 512")
    return QByteArray(ElementTree.tostring(root))


def _canvas(width: int, height: int) -> tuple[QImage, QPainter]:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(BG)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    return image, painter


def _save(image: QImage, painter: QPainter, name: str) -> None:
    painter.end()
    path = OUT / name
    if not image.save(str(path)):
        raise OSError(f"写不出：{path}")
    print(f"wrote {path} ({image.width()}×{image.height()})")


def make_icon(size: int = 1024) -> None:
    image, painter = _canvas(size, size)
    # 图形在 512 坐标系里高约 392（y 60–452），中心就是 (256, 256)；
    # 缩到画布高度的 70%，上下各留 15%
    side = 512 * (size * 0.70 / 392)
    offset = (size - side) / 2
    QSvgRenderer(_figure_svg()).render(painter, QRectF(offset, offset, side, side))
    _save(image, painter, "vrc-icon.png")


def _text_path(text: str, families: list[str], px: int,
               weight: QFont.Weight) -> QPainterPath:
    font = QFont()
    font.setFamilies(families)
    font.setPixelSize(px)
    font.setWeight(weight)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    path = QPainterPath()
    path.addText(QPointF(0, 0), font, text)
    return path


def _bubble(painter: QPainter, rect: QRectF) -> None:
    """聊天气泡：左下角的尾巴呼应图标托架的那一笔。"""
    body = QPainterPath()
    body.addRoundedRect(rect, 56, 56)
    tail = QPainterPath()
    tail.moveTo(rect.left() + 62, rect.bottom() - 40)
    tail.lineTo(rect.left() + 48, rect.bottom() + 46)
    tail.quadTo(rect.left() + 48, rect.bottom() + 64, rect.left() + 66, rect.bottom() + 54)
    tail.lineTo(rect.left() + 180, rect.bottom() - 2)
    tail.closeSubpath()
    painter.fillPath(body.united(tail), CARD)

    lines = (
        ("你好", ["Microsoft YaHei UI"], TEXT),
        ("Hello", ["Segoe UI"], ACCENT),
        ("こんにちは", ["Yu Gothic UI"], TEXT),
    )
    row = rect.height() / 3
    for index, (text, families, color) in enumerate(lines):
        path = _text_path(text, families, 66, QFont.Weight.DemiBold)
        center_y = rect.top() + row * (index + 0.5) * 0.9 + rect.height() * 0.05
        box = path.boundingRect()
        path.translate(rect.left() + 68 - box.left(), center_y - box.center().y())
        painter.fillPath(path, color)
        if index:
            y = rect.top() + rect.height() * 0.05 + row * 0.9 * index
            painter.fillRect(QRectF(rect.left() + 68, y - 1, rect.width() - 136, 2),
                             QColor(255, 255, 255, 20))


def make_banner(width: int = 1800, height: int = 600) -> None:
    image, painter = _canvas(width, height)

    mark_w, bubble_w, gap = 800.0, 500.0, 128.0
    left = (width - mark_w - gap - bubble_w) / 2
    middle = 238.0

    # 字标的 viewBox 是 -8 -60 754.5 220，图形与字母都以 y=50 为中线
    wordmark = QSvgRenderer(str(BRAND / "lcsay-logo-dark.svg"))
    if not wordmark.isValid():
        raise ValueError("字标 SVG 读不了")
    mark_h = mark_w * 220 / 754.5
    wordmark.render(painter, QRectF(left, middle - mark_h / 2, mark_w, mark_h))

    _bubble(painter, QRectF(left + mark_w + gap, middle - 158, bubble_w, 316))

    tagline = _text_path("Real-time Voice Translation for VRChat", ["Segoe UI"], 40,
                         QFont.Weight.Normal)
    box = tagline.boundingRect()
    tagline.translate(width / 2 - box.center().x(), 500 - box.center().y())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillPath(tagline, MUTED)
    painter.fillRect(QRectF(width / 2 - 32, 448, 64, 5), ACCENT)

    _save(image, painter, "vrc-banner.png")


def _nameplate(name: str, width: int, height: int, figure_x: float) -> None:
    """名牌横幅上面会压名字：图形调暗当底纹，不放文字。"""
    image, painter = _canvas(width, height)
    # 暗色气泡横条，向两侧铺开：名牌变长、露出更多画面时不至于是一片空白
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(CARD)
    for x, y, w in ((0.04, 0.24, 0.16), (0.09, 0.62, 0.20),
                    (0.73, 0.24, 0.19), (0.68, 0.62, 0.14)):
        painter.drawRoundedRect(QRectF(width * x, height * y, width * w, height * 0.14),
                                height * 0.07, height * 0.07)
    side = 512 * (height * 0.76 / 392)
    painter.setOpacity(0.38)
    QSvgRenderer(_figure_svg()).render(
        painter, QRectF(figure_x - side / 2, (height - side) / 2, side, side))
    painter.setOpacity(1.0)
    painter.fillRect(QRectF(0, height - 10, width, 10), ACCENT)
    _save(image, painter, name)


def make_nameplates() -> None:
    # 居中模式：图形落在中线方块里（任何长度都看得见）
    _nameplate("vrc-nameplate-centered.png", 2048, 472, 1024)
    # 锚定模式：左下角固定，图形靠左
    _nameplate("vrc-nameplate-anchored.png", 2048, 385, 2048 * 0.40)


if __name__ == "__main__":
    app = QGuiApplication.instance() or QGuiApplication([])
    OUT.mkdir(parents=True, exist_ok=True)
    make_icon()
    make_banner()
    make_nameplates()
