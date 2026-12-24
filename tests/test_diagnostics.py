"""诊断包：脱敏要到位，打包不能因为某段信息读不出来就整体失败。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from lcsay import diagnostics
from lcsay.settings import Settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path / "data"))
    return tmp_path


def test_scrub_text_removes_keys_and_paths():
    user_dir = str(Path.home())
    text = (
        "Authorization: Bearer abcdef123456\n"
        "key sk-ABCDEF123456789 used\n"
        'cfg {"api_key": "hunter2hunter2"} token=ghp_' + "a" * 24 + "\n"
        f"model at {user_dir}\\AppData\\LCSAY\\models\n"
        "proxy https://bob:pw@example.com/v1\n"
        "other D:\\Users\\Alice\\x\n"
    )
    out = diagnostics.scrub_text(text)
    for leak in ("abcdef123456", "sk-ABCDEF", "hunter2", "ghp_aaaa", "bob:pw", "Alice", user_dir):
        assert leak not in out, leak
    assert "~\\AppData" in out
    assert "<user>" in out


def test_redact_settings_hides_secrets_and_word_lists():
    s = Settings()
    s.api_key = "sk-real-secret"
    s.update_token = "ghp_realtoken"
    s.hotwords = "小明\n小红, 大壮"
    s.base_url = "https://u:p@api.example.com/v1?token=zzz"
    s.speaker_hotkey = "shift+alt+r"
    out = diagnostics.redact_settings(s.to_dict())
    assert out["api_key"] == "<已填>"
    assert out["update_token"] == "<已填>"
    assert out["deepl_api_key"] == "<空>"
    assert out["hotwords"] == "<3 条>"
    assert out["base_url"] == "https://api.example.com/v1"
    assert out["speaker_hotkey"] == "shift+alt+r"      # 热键不是密钥
    blob = json.dumps(out, ensure_ascii=False)
    for leak in ("sk-real", "ghp_real", "zzz", "小明"):
        assert leak not in blob, leak


def test_build_bundle_contents(home):
    logs = home / "data" / "logs"
    logs.mkdir(parents=True)
    (logs / "lcsay.log").write_text("ok\nBearer topsecret123\n", encoding="utf-8")
    (logs / "lcsay.log.1").write_text("old line\n", encoding="utf-8")
    s = Settings()
    s.api_key = "sk-leakleakleak"
    dest = home / "out.zip"

    saved = diagnostics.build_bundle(dest, s)

    assert saved == dest and dest.is_file()
    assert not (home / "out.zip.part").exists()
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
        assert {"report.txt", "config.json", "logs/lcsay.log", "logs/lcsay.log.1"} <= names
        everything = "\n".join(zf.read(n).decode("utf-8") for n in names)
        assert json.loads(zf.read("config.json"))["api_key"] == "<已填>"
    assert "topsecret123" not in everything and "leakleakleak" not in everything
    assert "LCSAY" in everything and "## 系统" in everything


def test_build_bundle_survives_broken_sections(home, monkeypatch):
    def boom():
        raise RuntimeError("设备枚举炸了")

    monkeypatch.setattr("lcsay.audio.list_devices", boom)
    dest = home / "out.zip"
    diagnostics.build_bundle(dest, Settings())
    with zipfile.ZipFile(dest) as zf:
        report = zf.read("report.txt").decode("utf-8")
    assert "读取失败" in report and "设备枚举炸了" in report
    assert "## 系统" in report          # 其它段不受影响


def test_failed_write_leaves_no_partial_file(home, monkeypatch):
    monkeypatch.setattr(diagnostics, "build_report",
                        lambda _s: (_ for _ in ()).throw(OSError("磁盘满了")))
    dest = home / "out.zip"
    with pytest.raises(OSError):
        diagnostics.build_bundle(dest, Settings())
    assert not dest.exists() and not (home / "out.zip.part").exists()
