"""检查 GIF 是不是真的画出了东西（不是「结构合法但内容全空」）。

起因：`make_demo_gif.py` 的 LZW 码长写错了，编码器固定 9 位、解码器按自己的
表大小升位，两边错开之后后面的码全是垃圾。文件、帧数、延时都正常，
System.Drawing 也能打开——只是画面闪一下就没有了。光看「文件能不能读」
是发现不了的，必须**解码出像素**来数。

用法：python scripts/check_gif.py docs/assets/demo.gif
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path


def decode_lzw(data: bytes, min_code_size: int, count: int) -> bytes:
    clear = 1 << min_code_size
    end = clear + 1
    table = [bytes([i]) for i in range(clear)] + [b"", b""]
    size = min_code_size + 1
    prev = None
    out = bytearray()
    bitpos = 0
    total = len(data) * 8
    while bitpos + size <= total:
        code = 0
        for k in range(size):
            code |= ((data[(bitpos + k) >> 3] >> ((bitpos + k) & 7)) & 1) << k
        bitpos += size
        if code == clear:
            table = [bytes([i]) for i in range(clear)] + [b"", b""]
            size = min_code_size + 1
            prev = None
            continue
        if code == end:
            break
        if code < len(table):
            entry = table[code]
        elif prev is not None:
            entry = prev + prev[:1]          # KwKwK
        else:
            break
        out.extend(entry)
        if prev is not None:
            table.append(prev + entry[:1])
            # 解码器按自己的表大小升位（giflib 用 >，不是 >=）
            if len(table) > (1 << size) and size < 12:
                size += 1
        prev = entry
        if len(out) >= count:
            break
    return bytes(out[:count]) + b"\x00" * (count - len(out))


def read_gif(path: Path) -> dict:
    data = path.read_bytes()
    if data[:6] not in (b"GIF89a", b"GIF87a"):
        raise ValueError(f"不是 GIF：{path}")
    width, height, packed, _bg, _aspect = struct.unpack("<HHBBB", data[6:13])
    pos = 13
    palette: list[tuple[int, int, int]] = []
    if packed & 0x80:
        entries = 2 ** ((packed & 7) + 1)
        palette = [tuple(data[pos + i * 3: pos + i * 3 + 3]) for i in range(entries)]
        pos += entries * 3

    canvas: list[tuple[int, int, int] | None] = [None] * (width * height)
    frames, delays = [], []
    transparent = None
    while pos < len(data):
        tag = data[pos]
        if tag == 0x21:                                # 扩展块
            label = data[pos + 1]
            pos += 2
            size = data[pos]
            if label == 0xF9:                          # 图形控制
                block = data[pos + 1: pos + 1 + size]
                flag = block[0]
                delays.append(struct.unpack("<H", block[1:3])[0])
                transparent = block[3] if flag & 1 else None
                pos += 1 + size + 1
            else:
                pos += 1 + size
                while pos < len(data) and data[pos]:
                    pos += 1 + data[pos]
                pos += 1
        elif tag == 0x2C:                              # 图像
            left, top, fw, fh, _p = struct.unpack("<HHHHB", data[pos + 1: pos + 10])
            pos += 10
            mcs = data[pos]
            pos += 1
            chunk = bytearray()
            while pos < len(data) and data[pos]:
                size = data[pos]
                chunk += data[pos + 1: pos + 1 + size]
                pos += 1 + size
            pos += 1
            idx = decode_lzw(bytes(chunk), mcs, fw * fh)
            for y in range(fh):
                for x in range(fw):
                    value = idx[y * fw + x]
                    if transparent is not None and value == transparent:
                        continue
                    px, py = left + x, top + y
                    if px < width and py < height:
                        color = palette[value] if value < len(palette) else (0, 0, 0)
                        canvas[py * width + px] = color
            frames.append(sum(1 for p in canvas if p is not None))
        elif tag == 0x3B:                              # 结束
            break
        else:
            pos += 1
    return {"width": width, "height": height, "frames": frames,
            "delays": delays, "total_cs": sum(delays)}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                  # noqa: BLE001
        pass
    if len(sys.argv) < 2:
        print("用法：python scripts/check_gif.py <file.gif>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    info = read_gif(path)
    total = info["width"] * info["height"]
    print(f"{path}: {info['width']}x{info['height']}, {len(info['frames'])} 帧, "
          f"{info['total_cs'] / 100:.1f} 秒, {path.stat().st_size / 1024:.0f} KB")
    bad = []
    for i, painted in enumerate(info["frames"]):
        ratio = painted / total
        print(f"  帧 {i:<2} 画了 {painted}/{total} 像素（{ratio * 100:.0f}%）")
        if ratio < 0.5:
            bad.append((i, ratio))
    if bad:
        print("有问题：以下帧几乎没画出东西，多半是 LZW 码长和解码器不同步：")
        for i, ratio in bad:
            print(f"  帧 {i} 只有 {ratio * 100:.0f}%")
        return 1
    print("每帧都画满了，OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
