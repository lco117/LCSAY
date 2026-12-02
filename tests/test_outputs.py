

def test_history_file_is_hardened_once(tmp_path, monkeypatch):
    import lcsay.outputs as outputs_mod

    calls = []
    monkeypatch.setattr(outputs_mod, "harden", lambda path: calls.append(str(path)))
    history = outputs_mod.HistoryLog(path=tmp_path / "h.jsonl")
    history.append("你好", "hi")
    history.append("再见", "bye")
    assert calls == [str(tmp_path / "h.jsonl")]        # 文件建出来后收紧一次，不是每句一次
