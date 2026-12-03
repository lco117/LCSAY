"""表格导出：CSV / SRT 文本生成，以及搜索命中规则（纯函数，不建窗口）。"""

from __future__ import annotations

from lcsay.ui_common import (
    CSV_COLUMNS,
    _clock,
    _row_matches,
    _rows_to_csv,
    _rows_to_srt,
    _srt_stamp,
)

NL = chr(10)
CRLF = chr(13) + chr(10)

ROWS = [
    {"ts": 1000.0, "src": "你好", "dst": "Hello", "stt_ms": 240,
     "translate_ms": 900, "chatbox": [{"args": ["Hello"]}]},
    {"ts": 1004.0, "src": "再见", "dst": "Bye"},
]


def test_srt_stamp_pads_and_survives_garbage():
    assert _srt_stamp(0) == "00:00:00,000"
    assert _srt_stamp(3661.5) == "01:01:01,500"
    assert _srt_stamp(None) == "00:00:00,000"
    assert _srt_stamp(-3) == "00:00:00,000"


def test_csv_has_header_rows_and_excel_friendly_newlines():
    text = _rows_to_csv(ROWS)
    lines = text.split(CRLF)
    assert lines[0] == ",".join(CSV_COLUMNS)
    assert lines[1].startswith(f"{_clock(1000.0)},你好,Hello,240,900,1")
    # 没有 chatbox 报文时那一格留空，Excel 里比 0 好读
    assert lines[2].endswith("再见,Bye,,,")
    assert text.endswith(CRLF)


def test_csv_quotes_text_with_commas():
    text = _rows_to_csv([{"ts": 0.0, "src": "a,b", "dst": "c"}])
    assert '"a,b"' in text


def test_srt_blocks_are_numbered_and_start_at_zero():
    text = _rows_to_srt(ROWS)
    blocks = text.split(NL + NL)
    assert blocks[0].split(NL)[0] == "1"
    assert "00:00:00,000 --> 00:00:04,000" in blocks[0]
    # 第二条从第一条的时长处接上，末条按最长 8 秒收尾
    assert "00:00:04,000 --> 00:00:12,000" in blocks[1]
    assert blocks[1].split(NL)[0] == "2"


def test_srt_carries_translation_then_source():
    text = _rows_to_srt(ROWS[:1])
    assert "Hello" + NL + "你好" in text


def test_srt_is_empty_without_rows():
    assert _rows_to_srt([]) == ""
    assert _rows_to_srt([{"ts": 0, "src": "", "dst": ""}]) == ""


def test_row_matches_source_translation_and_clock():
    row = {"ts": 0.0, "src": "原文一句", "dst": "una frase"}
    assert _row_matches(row, "frase")
    assert _row_matches(row, "原文")
    assert not _row_matches(row, "nada")
    # 空搜索等于不过滤
    assert _row_matches(row, "")


def test_exporter_registry_has_builtins_and_accepts_new_formats():
    from lcsay import export

    names = [item.name for item in export.exporters()]
    assert names[:2] == ["csv", "srt"]
    assert export.get_exporter("csv").encoding == "utf-8-sig"

    def to_txt(items):
        return "\n".join(f"{i.get('src')}\t{i.get('dst')}" for i in items)

    export.register_exporter(
        export.Exporter("txt", "导出 TXT", ".txt", (("Text", "*.txt"),), to_txt))
    try:
        assert export.get_exporter("txt").render([{"src": "a", "dst": "b"}]) == "a\tb"
        assert "txt" in [item.name for item in export.exporters()]
    finally:
        export.unregister_exporter("txt")
        export.unregister_exporter("csv")                 # 内置的撤不掉
    assert [item.name for item in export.exporters()] == ["csv", "srt"]


def test_export_module_is_the_single_implementation():
    """界面层的旧名字只是 export 的别名，不是第二份实现。"""
    from lcsay import export, ui_common

    assert ui_common._rows_to_csv is export.rows_to_csv
    assert ui_common._rows_to_srt is export.rows_to_srt
    assert ui_common._srt_stamp is export.srt_stamp
