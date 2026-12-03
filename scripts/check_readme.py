"""README 的一致性检查（CI 里跑，非零退出 = 有漂移）。

三个 README 最容易烂掉的地方，这里全覆盖：

1. **相对链接失效**：改了图名、搬了文档、删了章节，链接还留在原处；
2. **中英漂移**：README.md 加了 5 节，README_CN.md 只跟了 3 节；
3. **图片不在**：`docs/assets/xxx.png` 被改名，README 还在指旧名字。

章节标题本身是翻译过的（`## Usage` vs `## 使用`），所以不逐字比对，
只比对**章节数量和顺序稳定的关键标记**：数量一致 + 图片文件名集合一致（`-en` 后缀不计）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
HEADING = re.compile(r"^## .+$", re.MULTILINE)
#: 忽略这些前缀：外链、站内锚点、mailto
SKIP = ("http://", "https://", "mailto:", "#")


def headings(path: Path) -> list[str]:
    return [line.strip() for line in HEADING.findall(path.read_text(encoding="utf-8"))]


def images(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return {target.split("#")[0] for target in LINK.findall(text)
            if re.search(r"\.(png|gif|jpg|jpeg|svg)$", target, re.I)}


def same_picture(targets: set[str]) -> set[str]:
    """英文版截图叫 `xxx-en.png`：中英 README 各引各的语言版本，算同一张图。"""
    return {re.sub(r"-en(?=\.\w+$)", "", target) for target in targets}


def links(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return {target.split("#")[0] for target in LINK.findall(text)
            if not target.startswith(SKIP) and target.split("#")[0]}


def check() -> list[str]:
    problems: list[str] = []
    pairs = [("README.md", "README_CN.md"), ("docs/USAGE.md", "docs/USAGE_CN.md")]

    for english, chinese in pairs:
        en, cn = ROOT / english, ROOT / chinese
        if not en.is_file() or not cn.is_file():
            problems.append(f"缺文件：{english} 或 {chinese}")
            continue
        en_heads, cn_heads = headings(en), headings(cn)
        if len(en_heads) != len(cn_heads):
            problems.append(
                f"{english} 有 {len(en_heads)} 个二级标题，{chinese} 有 {len(cn_heads)} 个："
                f"两边章节对不上\n  {english}: {en_heads}\n  {chinese}: {cn_heads}")
        en_images, cn_images = same_picture(images(en)), same_picture(images(cn))
        if en_images != cn_images:
            only_en = sorted(en_images - cn_images)
            only_cn = sorted(cn_images - en_images)
            problems.append(f"{english} / {chinese} 引用的图片不一致"
                            f"（只在前者：{only_en}；只在后者：{only_cn}）")

    for name in ("README.md", "README_CN.md", "docs/USAGE.md", "docs/USAGE_CN.md",
                 "SECURITY.md", "docs/FAQ.md", "docs/ARCHITECTURE.md"):
        path = ROOT / name
        if not path.is_file():
            continue
        for target in sorted(links(path)):
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                problems.append(f"{name} 里的链接指向不存在的文件：{target}")
    return problems


def main() -> int:
    try:                                  # Windows 控制台可能是 cp1252
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                     # noqa: BLE001
        pass
    problems = check()
    if problems:
        print("README 检查发现问题：")
        for item in problems:
            print(f"  - {item}")
        return 1
    print("README 检查通过（链接有效、中英章节数一致、图片引用一致）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
