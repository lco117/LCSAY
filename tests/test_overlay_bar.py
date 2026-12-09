

def test_history_keeps_recent_lines_and_expires(qtbot):
    from lcsay.ui.overlay_bar import OverlayBar
    from lcsay.ui.theme import tokens_for

    bar = OverlayBar(tokens_for("dark"))
    try:
        bar.add_history("你好", "Hello", now=1.0)                  # 没开：不记
        assert bar.history_rows(now=1.0) == []
        bar.configure_history(True, 2, 10.0)
        for i, (src, dst) in enumerate([("一", "one"), ("二", "two"), ("三", "three")]):
            bar.add_history(src, dst, now=100.0 + i)
        rows = bar.history_rows(now=103.0)
        assert [r[1] for r in rows] == ["two", "three"]            # 只留最近两句
        assert rows[0][2] < rows[1][2]                             # 旧的更淡
        assert [r[1] for r in bar.history_rows(now=111.0)] == ["three"]   # two 到期
        assert bar.history_rows(now=200.0) == []
        bar.configure_history(False, 2, 10.0)
        assert bar._history == []
    finally:
        bar.close()
