"""生成 assets/lcsay.ico：深色圆角底 + 三根语音条。

不依赖 Pillow：直接拼 32 位 BMP DIB，再包一层 ICO 头（Vista 起支持 256×256）。
源文件是脚本而不是二进制，方便改配色后重生成。
"""

from __future__ import annotations

import struct
from pathlib import Path

BG = (15, 20, 24)
EDGE = (36, 46, 56)
BAR = (77, 163, 255)
BAR_DIM = (58, 116, 180)
SIZES = (16, 24, 32, 48, 64, 128, 256)


def _rounded_mask(size: int, radius_ratio: float = 0.22) -> list[bool]:
    radius = max(1.0, size * radius_ratio)
    inside = []
    for y in range(size):
        for x in range(size):
            cx = min(max(x + 0.5, radius), size - radius)
            cy = min(max(y + 0.5, radius), size - radius)
            dx, dy = (x + 0.5) - cx, (y + 0.5) - cy
            inside.append(dx * dx + dy * dy <= radius * radius)
    return inside


def _pixels(size: int) -> list[tuple[int, int, int, int]]:
    mask = _rounded_mask(size)
    bars = [
        (0.28, 0.42, 0.20, 0.58, BAR),
        (0.50, 0.64, 0.26, 0.74, BAR),
        (0.72, 0.86, 0.36, 0.64, BAR_DIM),
    ]
    out: list[tuple[int, int, int, int]] = []
    for y in range(size):
        for x in range(size):
            idx = y * size + x
            if not mask[idx]:
                out.append((0, 0, 0, 0))
                continue
            fx, fy = (x + 0.5) / size, (y + 0.5) / size
            colour = BG
            if fx < 0.06 or fx > 0.94 or fy < 0.06 or fy > 0.94:
                colour = EDGE
            for x0, x1, y0, y1, bar in bars:
                if x0 <= fx <= x1 and y0 <= fy <= y1:
                    colour = bar
                    break
            out.append((colour[0], colour[1], colour[2], 255))
    return out


def _bmp_entry(size: int) -> bytes:
    pixels = _pixels(size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    rows = []
    for row in range(size - 1, -1, -1):      # BMP 是自下而上
        line = bytearray()
        for col in range(size):
            r, g, b, a = pixels[row * size + col]
            line += bytes((b, g, r, a))
        rows.append(bytes(line))
    return header + b"".join(rows)


def build_ico(path: Path) -> Path:
    images = [(size, _bmp_entry(size)) for size in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    directory = b""
    for size, data in images:
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32,
                                 len(data), offset)
        offset += len(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + directory + b"".join(data for _s, data in images))
    return path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    target = build_ico(root / "assets" / "lcsay.ico")
    print(f"wrote {target} ({target.stat().st_size} bytes)")
