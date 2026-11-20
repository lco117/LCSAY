from __future__ import annotations

import json

from lcsay import secrets
from lcsay.settings import Settings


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
