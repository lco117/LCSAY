from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

import pytest

from lcsay.settings import Settings
from lcsay.update import (DownloadProgress, ReleaseInfo, UpdateError, Updater,
                            is_due, is_newer, load_state, parse_version, save_state)


def _settings(**kw) -> Settings:
    s = Settings()
    for key, value in kw.items():
        setattr(s, key, value)
    return s


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return tmp_path


def test_parse_version_variants():
    assert parse_version("v1.2.3") == (1, 2, 3)
    assert parse_version("1.10.0") == (1, 10, 0)
    assert parse_version("LCSAY 2.0") == (2, 0)
    assert parse_version("") == ()
    assert parse_version("no digits") == ()


def test_is_newer_compares_numerically():
    assert is_newer("v1.1.0", "1.0.0")
    assert is_newer("1.10.0", "1.9.9")
    assert not is_newer("1.0.0", "1.0.0")
    assert not is_newer("1.0.0", "1.1.0")
    assert not is_newer("", "1.0.0")


def test_parse_release_picks_zip_and_sums():
    payload = {
        "tag_name": "v1.1.0",
        "name": "LCSAY 1.1.0",
        "body": "notes",
        "published_at": "2026-01-02T03:04:05Z",
        "html_url": "https://github.com/lco117/LCSAY/releases/tag/v1.1.0",
        "assets": [
            {"name": "README.md", "size": 10, "url": "u1", "browser_download_url": "b1"},
            {"name": "LCSAY-1.1.0-win64.zip", "size": 123, "url": "u2",
             "browser_download_url": "b2"},
            {"name": "SHA256SUMS.txt", "size": 90, "url": "u3", "browser_download_url": "b3"},
        ],
    }
    info = Updater(_settings())._parse_release(payload)
    assert info.version == "v1.1.0"
    assert info.zip_asset.name == "LCSAY-1.1.0-win64.zip"
    assert info.zip_asset.size == 123
    assert info.sums_asset.name == "SHA256SUMS.txt"


def test_parse_release_without_zip_raises():
    with pytest.raises(UpdateError):
        Updater(_settings())._parse_release({"tag_name": "v9", "assets": []})


def test_check_returns_none_when_not_newer(monkeypatch):
    updater = Updater(_settings(), current_version="1.1.0")
    payload = {"tag_name": "v1.1.0", "assets": [
        {"name": "LCSAY-1.1.0-win64.zip", "size": 1, "url": "https://api.github.com/x"}]}
    monkeypatch.setattr(updater, "_get_json", lambda url, timeout=10: payload)
    assert updater.check() is None


def test_check_returns_info_when_newer(monkeypatch):
    updater = Updater(_settings(), current_version="1.0.0")
    payload = {"tag_name": "v1.1.0", "assets": [
        {"name": "LCSAY-1.1.0-win64.zip", "size": 1, "url": "https://api.github.com/x"}]}
    monkeypatch.setattr(updater, "_get_json", lambda url, timeout=10: payload)
    info = updater.check()
    assert info is not None and info.version == "v1.1.0"


def test_check_disabled_returns_none():
    updater = Updater(_settings(check_updates=False))
    assert updater.check() is None


def test_verify_detects_checksum_mismatch(tmp_path):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    updater = Updater(_settings())
    good = updater.sha256_of(zip_path)
    assert updater.verify(zip_path, f"{good}  {zip_path.name}\n")
    with pytest.raises(UpdateError):
        updater.verify(zip_path, "deadbeef  LCSAY-1.0.0-win64.zip\n")


def test_verify_requires_entry_for_this_zip(tmp_path):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    with pytest.raises(UpdateError):
        Updater(_settings()).verify(zip_path, "abc  other-file.zip\n")


def test_verify_rejects_non_zip(tmp_path):
    bogus = tmp_path / "LCSAY-1.0.0-win64.zip"
    bogus.write_bytes(b"not a zip")
    with pytest.raises(UpdateError):
        Updater(_settings()).verify(bogus, None)


def test_safe_extract_blocks_path_traversal(tmp_path):
    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("../escape.txt", b"x")
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(UpdateError):
        Updater._safe_extract(zip_path, dest)
    assert not (tmp_path / "escape.txt").exists()


def test_safe_extract_accepts_normal_zip(tmp_path):
    zip_path = tmp_path / "ok.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
        archive.writestr("_internal/a.dll", b"y")
    dest = tmp_path / "out"
    Updater._safe_extract(zip_path, dest)
    assert (dest / "LCSAY.exe").is_file()
    assert (dest / "_internal" / "a.dll").is_file()


def test_apply_refuses_source_checkout(tmp_path):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
    updater = Updater(_settings())
    updater.install_root = lambda: None
    with pytest.raises(UpdateError):
        updater.apply(zip_path, restart=False)


def test_rejects_non_github_url():
    with pytest.raises(UpdateError):
        Updater._assert_allowed("https://evil.example.com/file.zip")
    with pytest.raises(UpdateError):
        Updater._assert_allowed("http://api.github.com/x")   # 非 https
    Updater._assert_allowed("https://api.github.com/repos/a/b/releases/assets/1")


def test_token_prefers_env(monkeypatch):
    updater = Updater(_settings(update_token="from-settings"))
    assert updater.token == "from-settings"
    monkeypatch.setenv("LCSAY_GITHUB_TOKEN", "from-env")
    assert updater.token == "from-env"


def test_repo_falls_back_to_default():
    updater = Updater(_settings(update_repo=""))
    assert updater.repo == "lco117/LCSAY"


def test_state_throttle(home):
    assert is_due(24.0)
    save_state(last_check_ts=time.time())
    assert not is_due(24.0)
    assert is_due(0.0)
    assert load_state()["last_check_ts"] > 0


def test_download_progress_percent():
    progress = DownloadProgress(done=50, total=200)
    assert progress.percent == 25.0
    assert progress.to_dict()["percent"] == 25.0
    assert DownloadProgress().percent == 0.0


def test_verify_refuses_missing_sums(tmp_path):
    """没有 SHA256SUMS.txt 就不装（哪怕 zip 本身是好的）。"""
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    with pytest.raises(UpdateError):
        Updater(_settings()).verify(zip_path, None)


def test_verify_can_opt_out_of_sums_for_tests(tmp_path):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    assert Updater(_settings()).verify(zip_path, None, require_sums=False) is True
