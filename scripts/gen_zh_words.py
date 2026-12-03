"""从 jieba 的 dict.txt 裁出拼音分词用的小词表（只要词和词频）。

用法：python scripts/gen_zh_words.py <jieba-0.42.1/jieba/dict.txt 的路径>
词表是 MIT 许可的数据（见 licenses/jieba-MIT.txt）；不依赖、也不运行 jieba 本身。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

MIN_FREQ = 50
MAX_LEN = 4
OUT = Path(__file__).resolve().parents[1] / "src" / "lcsay" / "assets" / "zh_words.txt"
_HAN = re.compile(r"^[㐀-鿿]+$")


def main(source: str) -> None:
    rows = []
    for line in Path(source).read_text("utf-8").splitlines():
        word, freq, *_ = line.split()
        if len(word) == 2 and word[0] == "很":      # 「很大」「很好」按正词法分写
            continue
        if len(word) <= MAX_LEN and int(freq) >= MIN_FREQ and _HAN.match(word):
            rows.append(f"{word} {freq}")
    OUT.write_text("\n".join(rows) + "\n", "utf-8", newline="\n")
    print(f"{len(rows)} words -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
