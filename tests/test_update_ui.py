from __future__ import annotations

from lcsay.update_ui import inline_segments, parse_blocks, plain_summary, strip_inline


def test_summary_takes_first_paragraph_and_strips_markup():
    body = "**从 1.0.6 到 1.1.0 的全部变动：八步向导、热键录制。**\n\n> 注记\n\n## 下载\n"
    assert plain_summary(body) == "从 1.0.6 到 1.1.0 的全部变动：八步向导、热键录制。"


def test_summary_skips_headings_tables_and_code():
    body = ("# 标题\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n\n"
            "真正的第一段，含 `code` 与 [链接](https://x.y)。\n")
    assert plain_summary(body) == "真正的第一段，含 code 与 链接。"


def test_summary_starting_with_list_takes_first_item():
    assert plain_summary("- 修复崩溃\n- 新增托盘\n") == "修复崩溃"


def test_summary_truncates_and_handles_empty():
    assert plain_summary("") == ""
    assert plain_summary(None) == ""        # type: ignore[arg-type]
    long = "字" * 300
    out = plain_summary(long, limit=50)
    assert out.endswith("…") and len(out) <= 51


def test_summary_never_contains_html_execution_only_text():
    # 摘要只是 Label 文本：<script> 之类原样显示，不会被解释
    assert plain_summary("<script>alert(1)</script> hi") == "<script>alert(1)</script> hi"


def test_inline_segments():
    assert inline_segments("a **b** `c` [d](https://e.f) g") == [
        ("", "a "), ("bold", "b"), ("", " "), ("code", "c"), ("", " "), ("", "d"), ("", " g")]
    assert inline_segments("plain") == [("", "plain")]
    assert inline_segments("") == []


def test_strip_inline():
    assert strip_inline("**a**  `b`\n[c](https://d)") == "a b c"


def test_parse_blocks_kinds():
    md = ("## 新增\n\n- 一\n- 二\n\n> 引用\n\n| 文件 | 说明 |\n|---|---|\n| a.zip | 便携 |\n\n"
          "```\nx = 1\n```\n\n正文 **粗**\n")
    kinds = [k for k, _ in parse_blocks(md) if k != "blank"]
    assert kinds == ["h2", "bullet", "bullet", "quote", "table", "table", "code", "para"]
    table = [t for k, t in parse_blocks(md) if k == "table"]
    assert table[0] == "文件  │  说明" and table[1] == "a.zip  │  便携"


def test_parse_blocks_trailing_blanks_trimmed_and_empty():
    assert parse_blocks("") == []
    assert parse_blocks("\n\n正文\n\n\n") == [("para", "正文")]


def test_parse_blocks_heading_levels_capped():
    assert parse_blocks("###### 深层")[0] == ("h3", "深层")


def test_readonly_text_blocks_paste_cut_undo_but_allows_copy_and_navigation():
    from lcsay.update_ui import readonly_key_blocked

    ctrl = 0x4
    for key in ("v", "x", "z", "y", "V", "X"):          # 以前按着 Ctrl 全放行，能改内容
        assert readonly_key_blocked(ctrl, key) is True
    for key in ("c", "a", "Insert"):                      # 复制 / 全选 / Ctrl+Insert
        assert readonly_key_blocked(ctrl, key) is False
    for key in ("Up", "Down", "Prior", "Next", "Home", "End"):
        assert readonly_key_blocked(0, key) is False      # 键盘也能滚动
    assert readonly_key_blocked(0, "a") is True           # 普通字符照旧吞掉
    assert readonly_key_blocked(0, "BackSpace") is True and readonly_key_blocked(0, "Delete")


def test_version_arrow_is_consistent_with_or_without_v_prefix():
    from lcsay.update_ui import version_arrow

    assert version_arrow("1.1.0", "v1.2.0") == "1.1.0 → 1.2.0"
    assert version_arrow("v1.1.0", "1.2.0") == "1.1.0 → 1.2.0"
