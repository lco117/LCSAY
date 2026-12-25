"""把一场会话存成网页（`history_page.py`）。"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest

from lcsay.history_page import Cancelled, Place, Said, Shot, Words, write_page

T0 = 1_780_000_000.0


def said(at: float, src: str, dst: str = "", who: str = "小艾", mine: bool = False) -> Said:
    return Said(T0 + at, who, who[:1] or "?", "#4da3ff", mine, src, dst)


def page(tmp_path: Path, items, **kw) -> str:
    path = tmp_path / "a.html"
    write_page(path, lang="zh", title=kw.pop("title", "会话"), sub="", items=items, words=Words(),
               load=kw.pop("load", lambda _p: b"\xff\xd8jpeg"), **kw)
    return path.read_text(encoding="utf-8")


def test_everything_spoken_is_escaped(tmp_path):
    nasty = '<img src=x onerror="alert(1)"></script>'
    html = page(tmp_path, [said(0, nasty, nasty + "!", who=nasty), Place(T0, nasty)], title=nasty)
    body = html.split("<body>")[1]
    assert "<img src=x" not in html and body.count("</script>") == 1
    assert html.count("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;") >= 5


def test_page_loads_nothing_from_outside_and_its_script_matches_the_policy(tmp_path):
    html = page(tmp_path, [said(0, "你好")])
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert "default-src 'none'" in policy and f"'sha256-{digest}'" in policy
    assert not re.search(r"https?://", html)


def test_order_runs_and_translation(tmp_path):
    items = [said(5, "第二句", "second"), said(0, "第一句", "第一句"), Shot(T0 + 6, Path("p.png")),
             said(7, "第三句"), said(400, "很久以后"), Place(T0, "某世界"),
             said(401, "我说", mine=True)]
    html = page(tmp_path, items)
    order = [html.index(text) for text in ("某世界", "第一句", "第二句", "data:image/jpeg",
                                           "第三句", "很久以后", "我说")]
    assert order == sorted(order)
    kinds = re.findall(r'<div class="(m[^"]*)"', html)
    # 接着说的不重复写名字；隔了我的照片、隔得久、换了人都重新写。译文和原文一样只写一遍
    assert kinds == ["m top", "m two", "m top me pic", "m top", "m top", "m top me"]


def test_unreadable_photo_is_skipped(tmp_path):
    path = tmp_path / "a.html"
    items = [Shot(T0, Path("good.png")), Shot(T0 + 1, Path("bad.png"))]
    count = write_page(path, lang="zh", title="", sub="", items=items, words=Words(),
                       load=lambda p: b"x" if p.name == "good.png" else None)
    assert count == 1 and path.read_text(encoding="utf-8").count('class="shot"') == 1


def test_cancel_or_failure_keeps_the_old_file(tmp_path):
    path = tmp_path / "a.html"
    path.write_text("old", encoding="utf-8")
    with pytest.raises(Cancelled):
        page(tmp_path, [said(0, "你好")], cancel=lambda: True)

    def boom(_path):
        raise OSError("disk")

    with pytest.raises(OSError):
        page(tmp_path, [Shot(T0, Path("p.png"))], load=boom)
    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["a.html"]
