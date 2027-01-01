from __future__ import annotations

import json
import sys

import pytest

from lcsay import secrets
from lcsay.settings import Settings


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI")
def test_protect_roundtrip():
    cipher = secrets.protect("sk-super-secret")
    assert cipher.startswith(secrets.PREFIX)
    assert "sk-super-secret" not in cipher
    assert secrets.unprotect(cipher) == "sk-super-secret"


def test_protect_is_idempotent():
    once = secrets.protect("token")
    assert secrets.protect(once) == once


def test_empty_and_legacy_values_pass_through():
    assert secrets.protect("") == ""
    assert secrets.unprotect("") == ""
    # 老配置里的明文没有前缀，原样返回（升级后第一次存盘会转成密文）
    assert secrets.unprotect("sk-plain-legacy") == "sk-plain-legacy"


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI")
def test_config_written_without_plaintext(tmp_path):
    path = tmp_path / "config.json"
    settings = Settings()
    settings.api_key = "sk-should-not-leak"
    settings.update_token = "ghp_should_not_leak"
    settings.save(path)

    raw = path.read_text(encoding="utf-8")
    assert "sk-should-not-leak" not in raw
    assert "ghp_should_not_leak" not in raw
    stored = json.loads(raw)
    assert stored["api_key"].startswith(secrets.PREFIX)


def test_config_roundtrip_restores_secrets(tmp_path):
    path = tmp_path / "config.json"
    settings = Settings()
    settings.api_key = "sk-round-trip"
    settings.update_token = "ghp_round_trip"
    settings.save(path)

    back = Settings.load(path)
    assert back.api_key == "sk-round-trip"
    assert back.update_token == "ghp_round_trip"


def test_undecryptable_secret_falls_back_to_empty(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"api_key": "dpapi:bm90LWEtcmVhbC1ibG9i"}), encoding="utf-8")
    # 解不开就当没填：程序还得能起来
    assert Settings.load(path).api_key == ""


def test_harden_never_touches_directories(tmp_path):
    """目录必须原样不动。

    1.0.1 的回归：对目录跑 `icacls /inheritance:r /grant:r` 会让子目录失去全部
    继承项、变成空 DACL，程序第二次启动时日志都写不了（PermissionError）。
    """
    folder = tmp_path / "data"
    folder.mkdir()
    secrets.harden(folder)                      # 应该直接跳过
    child = folder / "logs"
    child.mkdir()
    probe = child / "lcsay.log"
    probe.write_text("ok", encoding="utf-8")
    assert probe.read_text(encoding="utf-8") == "ok"


def test_ensure_writable_cleans_up_probe(tmp_path):
    assert secrets.ensure_writable(tmp_path) is True
    assert not list(tmp_path.glob(".lcsay-write-probe"))


def test_save_leaves_data_dir_usable(tmp_path):
    """存配置只收紧 config.json，目录与子目录保持可写。"""
    path = tmp_path / "config.json"
    Settings().save(path)

    (tmp_path / "logs").mkdir()
    log = tmp_path / "logs" / "x.log"
    log.write_text("line", encoding="utf-8")
    assert log.read_text(encoding="utf-8") == "line"
    # 界面语言默认是英文（第一次打开的人还没选过）；这里只验证配置能原样读回
    assert Settings.load(path).ui_lang == Settings().ui_lang


def test_current_user_sid_looks_like_a_sid():
    import os

    sid = secrets.current_user_sid()
    if os.name == "nt":
        assert sid.startswith("S-1-5-"), sid
    else:
        assert sid == ""


def test_encrypt_failure_never_writes_plaintext_and_notifies(monkeypatch):
    seen = []
    secrets.set_failure_handler(seen.append)
    monkeypatch.setattr(secrets, "encrypt_available", lambda: True)

    def boom(_data, _encrypt):
        raise OSError("dpapi down")

    monkeypatch.setattr(secrets, "_crypt", boom)
    try:
        out = secrets.protect("sk-must-not-hit-disk")
    finally:
        secrets.set_failure_handler(None)
    assert out == "" and "sk-must-not-hit-disk" not in out
    assert seen and "dpapi down" in seen[0]
