"""生成 README 首屏的演示动图：悬浮字幕条「边说边出字」。

不是合成的示意图，而是**真跑一遍界面再抓屏**：临时 LCSAY_HOME -> 建真的
`OverlayBar`（尺寸放大两倍，抓下来才够清晰）-> 逐帧调 `set_caption` / `set_level`
-> GDI 抓屏 -> 自己编码成 GIF。

为什么自己写 GIF 编码：项目里没有 Pillow（`lcsay.spec` 明确 exclude 了它），
为一张动图把它拖进构建依赖不值。调色板 + LZW + 帧差分大约一百行。

用法：python scripts/make_demo_gif.py [--scale 2] [--out docs/assets/demo.gif]
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import struct
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("LCSAY_HOME", str(ROOT / "_tmp" / "demo-home"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


capture_window = _load("capture_window")
make_icon = _load("make_icon")

FRAME_MS = 150
LINE_A = "今天想先去打一局排位"
LINE_B = "你要不要一起来？"


def script() -> list[tuple[str, str, float]]:
    """每一帧的 (已定稿文本, 还在猜的文本, 电平 0..1)。

    递进关系照实模拟滚动窗口：前缀确认了就挪进 stable，剩下的留在 tentative。
    """
    frames: list[tuple[str, str, float]] = []

    def hold(stable: str, tentative: str, level: float, count: int) -> None:
        frames.extend([(stable, tentative, level)] * max(1, count))

    hold("", "", 0.04, 3)
    for i in range(1, 7):
        frames.append(("", LINE_A[:i], 0.15 + i * 0.11))
    for i in range(6, len(LINE_A) + 1):
        frames.append((LINE_A[:i - 4], LINE_A[i - 4:i], 0.72))
    hold(LINE_A, "", 0.55, 4)
    for i in range(1, len(LINE_B) + 1):
        frames.append((LINE_A, LINE_B[:i], 0.30 + i * 0.06))
    hold(LINE_A + "，" + LINE_B, "", 0.48, 5)
    for i in range(4):
        frames.append((LINE_A + "，" + LINE_B, "", 0.30 - i * 0.07))
    hold("", "", 0.04, 4)
    return frames


# ---------------------------------------------------------------- GIF 编码
class _Bits:
    """按位写字节（GIF 的 LZW 码流是小端位流）。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.cur = 0
        self.nbits = 0

    def write(self, code: int, size: int) -> None:
        self.cur |= code << self.nbits
        self.nbits += size
        while self.nbits >= 8:
            self.buf.append(self.cur & 0xFF)
            self.cur >>= 8
            self.nbits -= 8

    def flush(self) -> bytes:
        if self.nbits:
            self.buf.append(self.cur & 0xFF)
            self.cur = 0
            self.nbits = 0
        return bytes(self.buf)


def lzw(indices: bytes) -> bytes:
    """GIF 的 LZW，**固定 9 位码**，码表满 511 条就主动发 CLEAR 重置。

    为什么不去做标准的码长增长：解码器是拿自己的表大小决定下一次读几位的
    （giflib 在表超过 ``1 << bits`` 时升位），编码器一旦和它的计数错开一位，
    从那一条往后全是垃圾——表现出来就是动图「闪一下就不见了」。固定 9 位 +
    提前 CLEAR，两边永远不会因为升位时机打架；代价是每 250 来个新序列重来
    一遍表，对大面积纯色的界面截图几乎没有影响（实测 24 KB）。

    CLEAR 之后**必须立刻重新开始**（下一轮直接以当前符号当前缀），不能顺手
    把当前组合塞进新表——解码器收到 CLEAR 时表已经清空，多塞一条就是错位。
    """
    clear, end = 256, 257
    bits = _Bits()
    bits.write(clear, 9)
    table: dict[int, int] = {}
    next_code = 258
    prefix = indices[0]
    for value in indices[1:]:
        key = (prefix << 8) | value
        found = table.get(key)
        if found is not None:
            prefix = found
            continue
        bits.write(prefix, 9)
        if next_code >= 511:                      # 9 位装不下了：重置码表
            bits.write(clear, 9)
            table.clear()
            next_code = 258
            prefix = value
            continue
        table[key] = next_code
        next_code += 1
        prefix = value
    bits.write(prefix, 9)
    bits.write(end, 9)
    return bits.flush()


def _sub_blocks(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 255):
        block = data[i:i + 255]
        out.append(len(block))
        out += block
    out.append(0)
    return bytes(out)


def build_palette(shots) -> tuple[list[tuple[int, int, int]], dict[int, int]]:
    """从所有帧里收集颜色，最多 255 个条目（索引 0 留给透明）。

    界面截图的颜色本来就少（纯色底 + 抗锯齿文字），按 6 位/通道分桶统计，
    取出现最多的 255 桶，用桶内平均色当代表色。
    """
    counts: dict[int, int] = defaultdict(int)
    sums: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0])
    for rgb, alpha in shots:
        for pos in range(len(alpha)):
            if not alpha[pos]:
                continue
            i = pos * 3
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            key = (r >> 2) << 12 | (g >> 2) << 6 | (b >> 2)
            counts[key] += 1
            bucket = sums[key]
            bucket[0] += r
            bucket[1] += g
            bucket[2] += b
    ordered = sorted(counts.items(), key=lambda item: -item[1])[:255]
    palette = [(0, 0, 0)]
    mapping: dict[int, int] = {}
    for index, (key, count) in enumerate(ordered, start=1):
        r, g, b = sums[key]
        palette.append((r // count, g // count, b // count))
        mapping[key] = index
    palette += [(0, 0, 0)] * (256 - len(palette))
    return palette, mapping


def to_indices(rgb: bytes, alpha: bytearray, mapping: dict[int, int],
               palette: list[tuple[int, int, int]]) -> bytearray:
    """RGB 帧 -> 调色板索引；没进映射的（极少）找最近的调色板色。"""
    out = bytearray(len(alpha))
    for pos in range(len(alpha)):
        if not alpha[pos]:
            out[pos] = 0
            continue
        i = pos * 3
        r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
        key = (r >> 2) << 12 | (g >> 2) << 6 | (b >> 2)
        index = mapping.get(key)
        if index is None:
            best, best_dist = 1, 1 << 30
            for cand in range(1, 256):
                pr, pg, pb = palette[cand]
                dist = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
                if dist < best_dist:
                    best, best_dist = cand, dist
            mapping[key] = index = best
        out[pos] = index
    return out


def diff_rect(prev: bytearray | None, cur: bytearray, width: int,
              height: int) -> tuple[int, int, int, int] | None:
    """两帧之间真正变了的矩形；完全没变返回 None（这帧就不写进 GIF）。"""
    if prev is None:
        return 0, 0, width, height
    top, bottom, left, right = height, -1, width, -1
    for row in range(height):
        start = row * width
        if prev[start:start + width] == cur[start:start + width]:
            continue
        if top == height:
            top = row
        bottom = row
        for col in range(width):
            if prev[start + col] != cur[start + col]:
                if col < left:
                    left = col
                if col > right:
                    right = col
    if bottom < 0:
        return None
    return left, top, right - left + 1, bottom - top + 1


def merge_frames(frames: list[bytearray], delay_cs: int
                 ) -> list[tuple[bytearray, int]]:
    """把连续相同的帧合并，延时累加。

    不合并的话，重复帧会被 diff_rect 判成「没变」直接丢掉，那一段停顿就凭空
    消失了——动画会显得赶。合并之后延时按重复次数给。
    """
    out: list[tuple[bytearray, int]] = []
    for indices in frames:
        if out and out[-1][0] == indices:
            out[-1] = (out[-1][0], out[-1][1] + delay_cs)
        else:
            out.append((indices, delay_cs))
    return out


def write_gif(path: Path, width: int, height: int,
              frames: list[tuple[bytearray, int]],
              palette: list[tuple[int, int, int]]) -> Path:
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", width, height, 0xF7, 0, 0)
    for r, g, b in palette:
        out += bytes((r, g, b))
    out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"
    prev: bytearray | None = None
    for indices, delay in frames:
        box = diff_rect(prev, indices, width, height)
        prev = indices
        if box is None:
            continue
        left, top, box_w, box_h = box
        chunk = bytearray()
        for row in range(top, top + box_h):
            start = row * width + left
            chunk += indices[start:start + box_w]
        # 处置方式 1（不还原）+ 透明索引 0：后续帧只覆盖变化区域，圆角外不绘制
        out += b"\x21\xF9\x04" + bytes((0b0000_0101,))
        out += struct.pack("<H", min(65535, delay)) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHH", left, top, box_w, box_h) + b"\x00"
        out += b"\x08" + _sub_blocks(lzw(bytes(chunk)))
    out += b"\x3B"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


# ---------------------------------------------------------------- 抓帧
def capture(scale: int) -> tuple[int, int, list[tuple[bytes, bytearray]]]:
    import tkinter as tk

    from lcsay import overlay as ov
    from lcsay.theme import DARK

    # 放大**渲染**（不是把位图拉大）：抓下来就是原生 2x 像素
    ov.SIZES = {name: {key: value * scale for key, value in spec.items()}
                for name, spec in ov.SIZES.items()}

    root = tk.Tk()
    root.geometry("260x110+24+24")
    root.update()
    time.sleep(0.2)

    bar = ov.OverlayBar(root, DARK, "medium")
    # 这两下都是为了「能被 GDI 抓到」，不改产品行为：
    # 1) 整条胶囊是 WS_EX_TRANSPARENT（鼠标穿透、不挡游戏），分层窗口 GDI 抓出来是空的；
    # 2) -alpha 0.92 同理。关掉透明后四个角露出 backdrop，由下面的圆角遮罩剔掉。
    bar._make_clickthrough = lambda *a, **k: None       # type: ignore[method-assign]
    bar.show()
    bar.set_transparent(False, backdrop="#101418")
    root.update()
    time.sleep(0.3)

    width, height = int(bar.width), int(bar.height)
    origin = (bar.win.winfo_rootx(), bar.win.winfo_rooty())
    radius = height / 2.0
    shots: list[tuple[bytes, bytearray]] = []
    for stable, tentative, level in script():
        bar.set_level(level)
        bar.set_caption(stable, tentative)
        root.update()
        time.sleep(0.02)
        bgra = capture_window.grab_screen(origin[0], origin[1], width, height)
        rgb = bytearray(width * height * 3)
        alpha = bytearray(width * height)
        for pos in range(width * height):
            d = make_icon._sd_round_rect(pos % width + 0.5, pos // width + 0.5,
                                         width / 2.0, height / 2.0,
                                         width / 2.0, height / 2.0, radius)
            if d > 0.0:                      # 圆角之外属于桌面，不要
                continue
            i = pos * 4
            j = pos * 3
            rgb[j] = bgra[i + 2]
            rgb[j + 1] = bgra[i + 1]
            rgb[j + 2] = bgra[i]
            alpha[pos] = 1
        shots.append((bytes(rgb), alpha))
    bar.destroy()
    root.destroy()
    return width, height, shots


def main() -> int:
    try:                                  # 打包控制台可能是 cp1252，中文 print 会炸
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                     # noqa: BLE001
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", type=int, default=2, help="渲染倍数（默认 2）")
    parser.add_argument("--out", default=str(ROOT / "docs" / "assets" / "demo.gif"))
    args = parser.parse_args()

    if os.name != "nt":
        print("只支持 Windows（抓屏走 GDI）", file=sys.stderr)
        return 2
    width, height, shots = capture(max(1, args.scale))
    print(f"抓到 {len(shots)} 帧，{width}x{height}")
    palette, mapping = build_palette(shots)
    frames = [to_indices(rgb, alpha, mapping, palette) for rgb, alpha in shots]
    merged = merge_frames(frames, max(2, FRAME_MS // 10))
    target = Path(args.out)
    write_gif(target, width, height, merged, palette)
    print(f"{len(frames)} 帧 -> {len(merged)} 个画面，"
          f"{sum(d for _f, d in merged) * 10 / 1000:.1f} 秒")
    print(f"wrote {target} ({target.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
