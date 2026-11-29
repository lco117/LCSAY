"""生成图标类资源，全部不依赖 Pillow：

- `assets/lcsay.ico`   —— 窗口/可执行文件/托盘（32 位 BMP DIB 包一层 ICO 头）
- `assets/lcsay.png`   —— Tk 用的同一图案（PhotoImage 只认 GIF/PNG，不认 ICO）
- `docs/assets/lcsay-icon.png` —— README 顶部的项目图标（256×256）
- `assets/github.png`  —— 「项目主页」按钮上的 GitHub 猫（白描边 + 透明底）

PNG 这条线是自己写的编解码（zlib 是标准库）：项目里没有 Pillow，打包配置里
也明确 exclude 了它，为了几张几十像素的图把它拖进来不值。
源文件是脚本而不是二进制，方便改配色后重生成。
"""

from __future__ import annotations

import struct
import sys
import zlib
from collections import deque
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




# ---------------------------------------------------------------- PNG 编解码
def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + kind + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))


PNG_SIG = bytes((0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))


def write_png(path: Path, width: int, height: int,
              pixels: list[tuple[int, int, int, int]]) -> Path:
    """写一张 8 位 RGBA PNG（pixels 按行优先，长度 = width*height）。"""
    raw = bytearray()
    for row in range(height):
        raw.append(0)                                   # 过滤器：None
        for col in range(width):
            r, g, b, a = pixels[row * width + col]
            raw += bytes((r, g, b, a))
    data = PNG_SIG
    data += _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    data += _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    data += _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _unfilter(raw: bytes, width: int, height: int, stride: int, bpp: int) -> list[bytes]:
    """按 PNG 规范的 5 种过滤器还原每一行（含 Sub/Up/Average/Paeth）。"""
    out: list[bytes] = []
    prev = bytearray(stride)
    pos = 0
    for _row in range(height):
        kind = raw[pos]
        pos += 1
        line = bytearray(raw[pos:pos + stride])
        pos += stride
        if kind == 1:                                   # Sub
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif kind == 2:                                 # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif kind == 3:                                 # Average
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif kind == 4:                                 # Paeth
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        out.append(bytes(line))
        prev = line
    return out


def read_png(path: Path) -> tuple[int, int, list[tuple[int, int, int, int]]]:
    """读 8 位 PNG（调色板 / RGB / RGBA 三种都认），返回 RGBA 像素。"""
    data = path.read_bytes()
    if data[:8] != PNG_SIG:
        raise ValueError(f"不是 PNG：{path}")
    pos, width, height, depth, color = 8, 0, 0, 8, 6
    palette: list[tuple[int, int, int]] = []
    alpha_table: list[int] = []
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", payload[:10])
            if depth != 8:
                raise ValueError(f"只支持 8 位色深：{path}")
        elif kind == b"PLTE":
            palette = [tuple(payload[i:i + 3]) for i in range(0, len(payload), 3)]
        elif kind == b"tRNS":
            alpha_table = list(payload)
        elif kind == b"IDAT":
            idat += payload
        elif kind == b"IEND":
            break
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    stride = width * channels
    rows = _unfilter(zlib.decompress(bytes(idat)), width, height, stride, channels)
    pixels: list[tuple[int, int, int, int]] = []
    for row in rows:
        for col in range(width):
            chunk = row[col * channels:(col + 1) * channels]
            if color == 3:
                idx = chunk[0]
                r, g, b = palette[idx] if idx < len(palette) else (0, 0, 0)
                a = alpha_table[idx] if idx < len(alpha_table) else 255
            elif color == 2:
                r, g, b = chunk[0], chunk[1], chunk[2]
                a = 255
            elif color == 6:
                r, g, b, a = chunk
            elif color == 0:
                r = g = b = chunk[0]
                a = 255
            else:                                       # 灰度 + alpha
                r = g = b = chunk[0]
                a = chunk[1]
            pixels.append((r, g, b, a))
    return width, height, pixels


def make_lcsay_png(path: Path, size: int) -> Path:
    return write_png(path, size, size, _pixels(size))


def _largest_blob(mask: bytearray, width: int, height: int) -> bytearray:
    """只保留最大的连通块（去掉抗锯齿留下的碎点）。"""
    seen = bytearray(width * height)
    best: list[int] = []
    for start in range(width * height):
        if not mask[start] or seen[start]:
            continue
        seen[start] = 1
        blob = [start]
        queue: deque[int] = deque([start])
        while queue:
            i = queue.popleft()
            neighbours = []
            if i % width:
                neighbours.append(i - 1)
            if (i + 1) % width:
                neighbours.append(i + 1)
            if i >= width:
                neighbours.append(i - width)
            if i + width < len(mask):
                neighbours.append(i + width)
            for j in neighbours:
                if mask[j] and not seen[j]:
                    seen[j] = 1
                    blob.append(j)
                    queue.append(j)
        if len(blob) > len(best):
            best = blob
    out = bytearray(width * height)
    for i in best:
        out[i] = 1
    return out


def make_white_mark(src: Path, path: Path, size: int,
                    color: tuple[int, int, int] = (255, 255, 255)) -> Path:
    """把 GitHub 的官方标记转成「白色猫 + 透明底」，供界面按钮使用。

    源图（assets/github-mark.png，取自 github.com/apple-touch-icon.png）是
    官方的应用图标：**黑色圆角方块 + 中间一只黑猫 + 猫外面一圈白描边**。
    背景和猫都是暗的，亮度阈值分不出谁是谁；而且那圈白描边没有完全闭合，
    黑猫和黑边框在连通性上是同一块 —— 连通域这条路也走不通（试过了）。

    所以按**几何**来：边框只占最外面那一圈，用 margin 把它裁掉，剩下的暗像素
    就是猫。再把猫的包围盒按比例缩放到目标尺寸（居中、留一点内边距），
    这样 18 px 的小按钮上猫也是满格清晰的。
    """
    width, height, pixels = read_png(src)
    dark = bytearray(width * height)
    for i, (r, g, b, _a) in enumerate(pixels):
        dark[i] = 1 if (r * 299 + g * 587 + b * 114) // 1000 < 110 else 0

    margin = int(min(width, height) * 0.14)      # 边框厚度留够余量
    for y in range(height):
        for x in range(width):
            if x < margin or y < margin or x >= width - margin or y >= height - margin:
                dark[y * width + x] = 0
    body = _largest_blob(dark, width, height)
    if not any(body):
        raise ValueError(f"没从 {src} 里抠出标记形状")

    xs = [i % width for i, v in enumerate(body) if v]
    ys = [i // width for i, v in enumerate(body) if v]
    x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
    span = max(x1 - x0, y1 - y0)
    # 留 8% 内边距，长宽比不变（猫是竖长的，等比缩放进正方形画布）
    render = size * 4                                # 先大后小，边缘不至于锯齿
    inner = render * 0.92
    scale = inner / span
    off_x = (render - (x1 - x0) * scale) / 2
    off_y = (render - (y1 - y0) * scale) / 2

    out: list[tuple[int, int, int, int]] = []
    for row in range(render):
        for col in range(render):
            sx = int((col - off_x) / scale) + x0
            sy = int((row - off_y) / scale) + y0
            hit = 0
            if 0 <= sx < width and 0 <= sy < height:
                hit = body[sy * width + sx]
            out.append((color[0], color[1], color[2], 255 if hit else 0))
    return write_png(path, size, size, _box_down(out, size * 4, size, color))


def _box_down(pixels: list[tuple[int, int, int, int]], src: int, dst: int,
              color: tuple[int, int, int] = (255, 255, 255)
              ) -> list[tuple[int, int, int, int]]:
    """把 src×src 的 RGBA 按 4 倍盒式平均成 dst×dst（只用来把标记边缘磨平）。"""
    step = max(1, src // dst)
    out: list[tuple[int, int, int, int]] = []
    for row in range(dst):
        for col in range(dst):
            total = 0
            count = 0
            for sy in range(row * step, (row + 1) * step):
                for sx in range(col * step, (col + 1) * step):
                    if sy < src and sx < src:
                        total += pixels[sy * src + sx][3]
                        count += 1
            alpha = 0 if not count else min(255, round(total / count))
            out.append((color[0], color[1], color[2], alpha))
    return out


def build_all(root: Path) -> None:
    targets = [
        build_ico(root / "assets" / "lcsay.ico"),
        make_lcsay_png(root / "assets" / "lcsay.png", 32),
        make_lcsay_png(root / "docs" / "assets" / "lcsay-icon.png", 256),
    ]
    source = root / "assets" / "github-mark.png"       # 官方 Mark（黑猫，560²）
    if source.is_file():
        targets.append(make_white_mark(source, root / "assets" / "github.png", 24))
        # 浅色主题下白猫会糊成一片：再出一版深灰的，按钮按主题选
        targets.append(make_white_mark(source, root / "assets" / "github-dark.png", 24,
                                       color=(36, 41, 47)))
    else:
        print("跳过 GitHub 标记：缺少 assets/github-mark.png", file=sys.stderr)
    for path in targets:
        print(f"wrote {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    build_all(root)
