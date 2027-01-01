"""图标 + 蓝白字标，画在图片上当水印用。

图形和比例照搬 `assets/brand/lcsay-logo-*.svg`（README 顶上那张）。
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QPainter
from PySide6.QtSvg import QSvgRenderer

_VIEW = (-8.0, -60.0, 754.5, 220.0)
LOGO_RATIO = _VIEW[2] / _VIEW[3]

#: 图标：不带深色圆角底，比字母高一些
_ICON = """
<g transform="translate(71.2 50) scale(.4718) translate(-256 -255)">
<rect x="192" y="60" width="128" height="236" rx="64" fill="{blue}"/>
<path d="M160 136 H352 A84 84 0 0 1 436 220 V272 A84 84 0 0 1 352 356 H326 C290 356 288 306 256 306
C224 306 222 356 186 356 H160 A84 84 0 0 1 76 272 V220 A84 84 0 0 1 160 136 Z" fill="{plain}"
transform="translate(256 172) scale(.58 .42) translate(-256 -246)"/>
<rect x="209.6" y="160.8" width="92.8" height="12.8" rx="6.4" fill="{blue}"/>
<path d="M128 222 V236 A128 128 0 0 0 384 236 V222" fill="none" stroke="{plain}" stroke-width="46"
stroke-linecap="round"/>
<path d="M170 340 L160 440 Q160 456 174 446 L296 374 Z" fill="{plain}"/>
</g>"""
#: 字标：LC 用文字的颜色，SAY 用蓝色
_WORDS = """
<g transform="translate(194.5 0)" fill="none" stroke-width="22" stroke-linecap="round"
stroke-linejoin="round">
<path d="M0 0 V100 H54" stroke="{plain}"/>
<path d="M186 19 A50 50 0 1 0 186 81" stroke="{plain}"/>
<path d="M292 14.6 A27 27 0 0 0 268 0 H261 A25 25 0 0 0 261 50 H269 A25 25 0 0 1 269 100 H262
A27 27 0 0 1 238 85.4" stroke="{blue}"/>
<path d="M340 100 L382 0 L424 100 M355 66 H409" stroke="{blue}"/>
<path d="M450 0 L488 54 L526 0 M488 54 V100" stroke="{blue}"/>
</g>"""


def draw_logo(painter: QPainter, box: QRectF, dark: bool) -> None:
    """`dark`：画在深色底上（LC 用白字）。`box` 的宽高比要是 `LOGO_RATIO`。"""
    body = (_ICON + _WORDS).format(plain="#f3f7fb" if dark else "#0e1318",
                                   blue="#4da3ff" if dark else "#2f7fe0")
    view = " ".join(f"{v:g}" for v in _VIEW)
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view}">{body}</svg>'
    QSvgRenderer(QByteArray(svg.encode())).render(painter, box)
