"""scripts/sign_release.py：签出来的 .sig 必须能被客户端内置公钥验过，否则拒绝产出。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from signing_helpers import SECRET, trusted_entry

from lcsay import update as update_mod

SUMS = "# lcsay-version: 1.2.0\n" + "ab" * 32 + "  LCSAY-1.2.0-win64.zip\n"


def _load_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "sign_release.py"
    spec = importlib.util.spec_from_file_location("sign_release_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sums_file(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_SIGNING_KEY", SECRET)
    path = tmp_path / "SHA256SUMS.txt"
    path.write_bytes(SUMS.encode())
    return path


def test_signs_when_key_is_in_clients_trusted_keys(sums_file, monkeypatch):
    keyid, value = trusted_entry(SECRET)
    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {keyid: value})
    assert _load_script().main(["--sums", str(sums_file)]) == 0
    sig = sums_file.with_name("SHA256SUMS.txt.sig")
    assert update_mod.verify_sums_signature(SUMS.encode(), sig.read_text())


def test_refuses_and_leaves_no_sig_when_key_unknown_to_clients(sums_file):
    """私钥配错（比如 CI secret 贴错）：现场失败，不留下会被误传的 .sig。"""
    with pytest.raises(SystemExit, match="内置公钥对不上"):
        _load_script().main(["--sums", str(sums_file)])
    assert not sums_file.with_name("SHA256SUMS.txt.sig").exists()


def test_refuses_sums_without_version_line(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_SIGNING_KEY", SECRET)
    path = tmp_path / "SHA256SUMS.txt"
    path.write_text("ab" * 32 + "  LCSAY-1.2.0-win64.zip\n")
    with pytest.raises(SystemExit, match="版本"):
        _load_script().main(["--sums", str(path)])


def test_refuses_old_ed25519_only_key(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_SIGNING_KEY", "ab" * 32)
    path = tmp_path / "SHA256SUMS.txt"
    path.write_text("# lcsay-version: 1.2.0\n" + "ab" * 32 + "  LCSAY-1.2.0-win64.zip\n")
    with pytest.raises(SystemExit, match="重新生成"):
        _load_script().main(["--sums", str(path)])
