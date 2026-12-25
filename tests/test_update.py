from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import pytest
from signing_helpers import SECRET, SECRET_2, sign_payload, trusted_entry

from lcsay.settings import Settings
from lcsay.update import (
    ASIDE_MARK,
    WORK_PREFIX,
    DownloadProgress,
    ReleaseInfo,
    UpdateError,
    Updater,
    _is_our_download,
    _ps_quote,
    _system_dll_search,
    encode_command,
    is_due,
    is_newer,
    load_state,
    parse_version,
    private_work_dir,
    render_apply_script,
    save_state,
    sweep_replaced_files,
    sweep_stale_work_dirs,
    verify_sums_signature,
)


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


def test_verify_detects_checksum_mismatch(tmp_path, trust_test_key):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    updater = Updater(_settings())
    good = updater.sha256_of(zip_path)
    sums = f"{good}  {zip_path.name}\n"
    assert updater.verify(zip_path, sums, sig_text=_sig_for(sums.encode())) is True
    bad = f"{'de' * 32}  {zip_path.name}\n"
    with pytest.raises(UpdateError):
        updater.verify(zip_path, bad, sig_text=_sig_for(bad.encode()))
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


def test_validate_package_blocks_path_traversal(tmp_path):
    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
        archive.writestr("../escape.txt", b"x")
    with pytest.raises(UpdateError, match="不安全"):
        Updater._validate_package(zip_path)


def test_validate_package_requires_exe_at_root(tmp_path):
    zip_path = tmp_path / "noexe.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("sub/LCSAY.exe", b"x")
    with pytest.raises(UpdateError, match=r"LCSAY.exe"):
        Updater._validate_package(zip_path)


def test_validate_package_accepts_normal_zip(tmp_path):
    zip_path = tmp_path / "ok.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
        archive.writestr("_internal/a.dll", b"y")
    Updater._validate_package(zip_path)


def test_apply_rejects_unsafe_zip_before_launching_anything(tmp_path, monkeypatch):
    import lcsay.update as update_mod

    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
        archive.writestr("../../evil.dll", b"x")
    launched = []
    monkeypatch.setattr(update_mod.subprocess, "Popen", lambda *a, **k: launched.append(a))
    dest = tmp_path / "app"
    dest.mkdir()
    with pytest.raises(UpdateError):
        Updater(_settings()).apply(zip_path, restart=False, dest=dest)
    assert launched == []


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
    assert Updater(_settings()).verify(zip_path, None, require_sums=False,
                                       require_signature=False) is True
def test_mirror_order_is_proxy_first(monkeypatch):
    """默认线路：v4 → gh-proxy.com → 直连。"""
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    updater = Updater(_settings())
    assert updater.mirrors == ["https://v4.gh-proxy.org/", "https://gh-proxy.com/"]
    url = "https://github.com/a/b/releases/download/v1/x.zip"
    routes = updater._routes(url)
    assert routes[0] == "https://v4.gh-proxy.org/" + url
    assert routes[1] == "https://gh-proxy.com/" + url
    assert routes[-1] == url


def test_mirror_env_can_be_disabled(monkeypatch):
    monkeypatch.setenv("LCSAY_UPDATE_MIRROR", "direct")
    updater = Updater(_settings())
    assert updater.mirrors == []
    assert updater._routes("https://github.com/x") == ["https://github.com/x"]


def test_mirror_env_custom_prefix(monkeypatch):
    monkeypatch.setenv("LCSAY_UPDATE_MIRROR", "https://my.mirror.example")
    assert Updater(_settings()).mirrors == ["https://my.mirror.example/"]


def test_assert_allowed_accepts_registered_mirror_only():
    updater = Updater(_settings(update_mirror="https://v4.gh-proxy.org/"))
    url = "https://v4.gh-proxy.org/https://github.com/a/b/releases/download/v1/x.zip"
    updater._assert_allowed(url, tuple(updater.mirrors))       # 已登记 → 放行
    with pytest.raises(UpdateError):
        updater._assert_allowed(url)                           # 未登记 → 仍然拒绝


def test_token_never_sent_to_mirror():
    updater = Updater(_settings(update_token="secret"))
    mirror = "https://v4.gh-proxy.org/https://github.com/a/b/releases/download/v1/x.zip"
    assert "Authorization" not in updater._headers("application/octet-stream",
                                                   route_url=mirror)
    headers = updater._headers("application/octet-stream",
                               route_url="https://api.github.com/x")
    assert headers["Authorization"] == "Bearer secret"


def test_parse_release_captures_digest():
    payload = {"tag_name": "v1.1.0", "assets": [
        {"name": "LCSAY-1.1.0-win64.zip", "size": 1, "url": "https://api.github.com/x",
         "browser_download_url": "https://github.com/x", "digest": "sha256:AB12"}]}
    asset = Updater(_settings())._parse_release(payload).zip_asset
    assert asset.sha256 == "ab12"


def test_verify_prefers_release_digest(tmp_path):
    """没有签名也没有 SHA256SUMS 时，只有显式放宽才认 digest（老包降级路径）。"""
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    updater = Updater(_settings())
    good = updater.sha256_of(zip_path)
    assert updater.verify(zip_path, None, expected_sha256="sha256:" + good,
                          require_signature=False) is True
    with pytest.raises(UpdateError):
        updater.verify(zip_path, None, expected_sha256="sha256:" + "de" * 32,
                       require_signature=False)
def test_verify_cross_checks_digest_and_sums(tmp_path, trust_test_key):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    updater = Updater(_settings())
    good = updater.sha256_of(zip_path)
    sums = f"{good}  {zip_path.name}\n"
    assert updater.verify(zip_path, sums, expected_sha256=good,
                          sig_text=_sig_for(sums.encode())) is True
    wrong = f"{'ab' * 32}  {zip_path.name}\n"
    with pytest.raises(UpdateError):
        updater.verify(zip_path, wrong, expected_sha256=good,
                       sig_text=_sig_for(wrong.encode()))
class _FakeResp:
    def __init__(self, data: bytes):
        self._data, self._pos = data, 0
        self.headers = {"Content-Length": str(len(data))}
        self.status = 200

    def read(self, size: int = -1) -> bytes:
        chunk = self._data[self._pos:] if size < 0 else self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_download_falls_back_past_broken_mirror(monkeypatch, tmp_path):
    """镜像线路挂掉 → 自动下一条线路，最终包完整、.part 清掉。"""
    import urllib.error

    import lcsay.update as update_mod
    from lcsay.update import Asset

    src = tmp_path / "ok.zip"
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    data = src.read_bytes()
    browser = "https://github.com/a/b/releases/download/v9.9.9/LCSAY-9.9.9-win64.zip"
    asset = Asset(name="LCSAY-9.9.9-win64.zip", size=len(data),
                  api_url="https://api.github.com/repos/a/b/releases/assets/1",
                  browser_url=browser)
    info = ReleaseInfo(tag="v9.9.9", version="v9.9.9", name="v9.9.9", notes="",
                       published_at="", html_url="", assets=[asset])
    info.zip_asset = asset

    tried: list[str] = []

    class _Opener:
        def open(self, request, timeout=None):
            tried.append(request.full_url)
            if "gh-proxy" in request.full_url:
                raise urllib.error.URLError("mirror down")
            return _FakeResp(data)

    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: _Opener())
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    progress = DownloadProgress()
    out = Updater(_settings()).download(info, target_dir=tmp_path / "dl", progress=progress)

    assert out.read_bytes() == data
    assert not out.with_suffix(out.suffix + ".part").exists()
    assert "gh-proxy" in tried[0]                    # 代理优先，先试镜像
    assert progress.route.startswith("直连")          # 最后落在直连上


# ---------------------------------------------------------------- 信任锚（官方域名）
# ---------------------------------------------------------------- 签名用的测试密钥
TEST_KEYID, TEST_PUBLIC = trusted_entry(SECRET)


def _sig_for(payload: bytes) -> str:
    return sign_payload(payload, SECRET)


@pytest.fixture
def trust_test_key(monkeypatch):
    import lcsay.update as update_mod

    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {TEST_KEYID: TEST_PUBLIC})
    return TEST_KEYID


_JSON_BYTES = json.dumps({
    "tag_name": "v9.9.9", "name": "v9.9.9", "body": "", "published_at": "2026-12-01",
    "html_url": "https://github.com/a/b/releases/tag/v9.9.9",
    "assets": [
        {"name": "LCSAY-9.9.9-win64.zip", "size": 1,
         "url": "https://api.github.com/repos/a/b/releases/assets/1",
         "browser_download_url":
             "https://github.com/a/b/releases/download/v9.9.9/LCSAY-9.9.9-win64.zip",
         "digest": "sha256:" + "ab" * 32},
        {"name": "SHA256SUMS.txt", "size": 90,
         "url": "https://api.github.com/repos/a/b/releases/assets/2",
         "browser_download_url":
             "https://github.com/a/b/releases/download/v9.9.9/SHA256SUMS.txt"},
        {"name": "SHA256SUMS.txt.sig", "size": 130,
         "url": "https://api.github.com/repos/a/b/releases/assets/3",
         "browser_download_url":
             "https://github.com/a/b/releases/download/v9.9.9/SHA256SUMS.txt.sig"},
    ],
}).encode("utf-8")


class _JsonOpener:
    """记录线路顺序；fail_mirror=True 时模拟镜像全挂。"""

    def __init__(self, fail_mirror: bool = False):
        self.fail_mirror = fail_mirror
        self.tried: list[str] = []

    def open(self, request, timeout=None):
        import urllib.error

        url = request.full_url
        self.tried.append(url)
        if self.fail_mirror and "gh-proxy" in url:
            raise urllib.error.URLError("mirror down")
        return _FakeResp(_JSON_BYTES)


def test_check_prefers_proxy_route(monkeypatch):
    """查版本也代理优先（国内 github.com 不通）：JSON 不再是信任锚，签名才是。"""
    import lcsay.update as update_mod

    monkeypatch.setenv("LCSAY_UPDATE_HOME", "none")      # 旧语义：不经自家入口
    opener = _JsonOpener()
    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: opener)
    info = Updater(_settings(), current_version="1.0.0").check()
    assert opener.tried[0].startswith("https://v4.gh-proxy.org/")
    assert info.trusted is False
    assert info.sig_asset is not None
    assert Updater(_settings()).can_auto_install(info) is True


def test_check_falls_back_to_direct_when_mirrors_die(monkeypatch):
    import lcsay.update as update_mod

    monkeypatch.setenv("LCSAY_UPDATE_HOME", "none")
    opener = _JsonOpener(fail_mirror=True)
    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: opener)
    info = Updater(_settings(), current_version="1.0.0").check()
    assert info.trusted is True
    assert opener.tried[-1].startswith("https://api.github.com/")


def test_parse_release_captures_sig_asset():
    info = Updater(_settings())._parse_release(json.loads(_JSON_BYTES))
    assert info.sig_asset is not None and info.sig_asset.name == "SHA256SUMS.txt.sig"


def test_signature_roundtrip(trust_test_key):
    payload = b"abc  x.zip\n"
    assert verify_sums_signature(payload, _sig_for(payload)) == TEST_KEYID


def test_signature_rejects_tampered_sums(trust_test_key):
    sig = _sig_for(b"abc  x.zip\n")
    with pytest.raises(UpdateError):
        verify_sums_signature(b"abc  x.zip\n# evil\n", sig)


def test_signature_rejects_wrong_key(monkeypatch):
    other_id, other_public = trusted_entry(SECRET_2)
    import lcsay.update as update_mod

    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {other_id: other_public})
    with pytest.raises(UpdateError):
        verify_sums_signature(b"abc\n", _sig_for(b"abc\n"))


@pytest.mark.parametrize("name", ["ed25519", "mldsa87"])
def test_signature_needs_both_algorithms(trust_test_key, name):
    """任一算法的签名缺失、或换成别的钥匙签的，都不能装。"""
    payload = b"abc  x.zip\n"
    good = _sig_for(payload)
    missing = "".join(line + "\n" for line in good.splitlines() if not line.startswith(name))
    with pytest.raises(UpdateError, match=name):
        verify_sums_signature(payload, missing)
    foreign = next(line for line in sign_payload(payload, SECRET_2).splitlines()
                   if line.startswith(name))
    swapped = "".join((foreign if line.startswith(name) else line) + "\n"
                      for line in good.splitlines())
    with pytest.raises(UpdateError, match="验不过"):
        verify_sums_signature(payload, swapped)


def test_signature_rejects_old_single_algorithm_format(trust_test_key):
    with pytest.raises(UpdateError, match="格式"):
        verify_sums_signature(b"abc\n", "lcsay-ed25519-v1\nkeyid:00000000\nsig:AAAA\n")


def test_shipped_keys_are_well_formed():
    import lcsay.update as update_mod

    keys = update_mod.load_trusted_keys()
    assert len(keys) == len(update_mod.TRUSTED_KEYS) >= 2          # 主 + 备用
    for keyid, (ed_public, mldsa_public) in keys.items():
        assert (len(ed_public), len(mldsa_public)) == (32, 2592)
        assert update_mod.keyid_of(ed_public, mldsa_public) == keyid


def test_signature_rejects_unknown_keyid(trust_test_key):
    sig = _sig_for(b"abc\n").replace(f"keyid:{TEST_KEYID}", "keyid:deadbeef")
    with pytest.raises(UpdateError, match="keyid"):
        verify_sums_signature(b"abc\n", sig)


def test_verify_requires_signature_by_default(tmp_path, trust_test_key):
    zip_path = tmp_path / "LCSAY-1.0.0-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"binary")
    sums = f"{Updater(_settings()).sha256_of(zip_path)}  {zip_path.name}\n"
    with pytest.raises(UpdateError, match="未签名"):
        Updater(_settings()).verify(zip_path, sums)


def test_version_binding_rejects_replayed_tag():
    """签名只覆盖 SHA256SUMS：包名版本必须等于 tag，否则「旧包 + 谎报新 tag」能回滚。"""
    payload = {"tag_name": "v9.9.9", "assets": [
        {"name": "LCSAY-1.0.1-win64.zip", "size": 1, "url": "https://api.github.com/x"}]}
    with pytest.raises(UpdateError, match="版本"):
        Updater(_settings())._parse_release(payload)


# --------------------------------------------------- 更新脚本不落盘（S2）
def test_private_work_dir_is_random_per_call():
    """工作目录每次都是新的随机名：预埋固定路径没有效果。"""
    first, second = private_work_dir(), private_work_dir()
    try:
        assert first != second
        assert first.name.startswith(WORK_PREFIX)
        assert first.is_dir()
    finally:
        shutil.rmtree(first, ignore_errors=True)
        shutil.rmtree(second, ignore_errors=True)


def test_private_work_dir_wraps_oserror(monkeypatch):
    """%TEMP% 不可写时给 UpdateError（CLI 只认这个），而不是裸 OSError。"""
    import lcsay.update as update_mod

    def boom(prefix=""):
        raise OSError("no temp for you")

    monkeypatch.setattr(update_mod.tempfile, "mkdtemp", boom)
    with pytest.raises(UpdateError, match="临时目录"):
        update_mod.private_work_dir()


def test_sweep_removes_only_old_own_dirs(tmp_path):
    stale = tmp_path / (WORK_PREFIX + "stale")
    fresh = tmp_path / (WORK_PREFIX + "fresh")
    foreign = tmp_path / "someone-else"
    for path in (stale, fresh, foreign):
        path.mkdir()
    old = time.time() - 7200
    os.utime(stale, (old, old))
    assert sweep_stale_work_dirs(keep_seconds=3600, base=tmp_path) == 1
    assert not stale.exists() and fresh.exists() and foreign.exists()


def test_ps_quote_doubles_single_quotes():
    assert _ps_quote("C:/O'Brien/x") == "'C:/O''Brien/x'"
    assert _ps_quote(Path(r"C:\plain\x.zip")) == r"'C:\plain\x.zip'"


def test_render_apply_script_inlines_parameters():
    text = render_apply_script(
        4321, Path(r"C:\Temp\a b\LCSAY-1.2.3-win64.zip"),
        Path(r"C:\Program Files\LCSAY"),
        Path(r"C:\Program Files\LCSAY\LCSAY.exe"),
        Path(r"C:\Temp\a b\apply.log"),
        restart=True, cleanup_zip=True)
    for token in ("__WAIT_PID__", "__ZIP__", "__DEST__", "__EXE__", "__LOG__",
                  "__NO_RESTART__", "__CLEANUP__"):
        assert token not in text
    assert "$WaitPid = 4321" in text
    assert r"$Zip = 'C:\Temp\a b\LCSAY-1.2.3-win64.zip'" in text
    assert "$NoRestart = $false" in text        # restart=True → 不跳过重启
    assert "$CleanupZip = $true" in text
    assert render_apply_script(1, "z", "d", "e", "l", restart=False).count(
        "$NoRestart = $true") == 1


def test_apply_script_fits_in_command_line_with_long_paths():
    """`-EncodedCommand` 受 CreateProcess 命令行 32767 字符限制；脚本一长就整个更新坏掉。
    路径各取 200 个字符（含中文）模拟最坏情况，其余留给 powershell 的路径和参数。"""
    long = "C:\\" + "中" * 200
    text = render_apply_script(
        4321, long, long, long, long, restart=True, cleanup_zip=True,
        result_path=long, new_version="1.6.2", data_dir=long, probe=True, watch_seconds=90)
    assert len(encode_command(text)) < 31000


def test_encode_command_is_utf16le_base64():
    script = 'Write-Output "中文 1"\nexit 0'
    raw = base64.b64decode(encode_command(script))
    assert raw.decode("utf-16-le") == script


@pytest.mark.skipif(os.name != "nt", reason="自动更新只在 Windows 上跑")
def test_apply_never_writes_a_script_file(tmp_path, monkeypatch):
    """渲染好的脚本只走 -EncodedCommand：磁盘上没有 .ps1 可以被人替换。"""
    import lcsay.update as update_mod

    zip_path = tmp_path / "LCSAY-1.2.3-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
    dest = tmp_path / "app"
    dest.mkdir()

    captured = {}

    class _FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"], captured["kwargs"] = args, kwargs

    monkeypatch.setattr(update_mod.subprocess, "Popen", _FakePopen)
    plan = Updater(_settings()).apply(zip_path, restart=False, dest=dest)
    args, kwargs = captured["args"], captured["kwargs"]
    work = Path(kwargs["cwd"])
    try:
        assert "-File" not in args
        assert "-EncodedCommand" in args
        assert "Bypass" not in args                 # 不再要「绕过执行策略」
        assert Path(plan["work"]) == work and work.name.startswith(WORK_PREFIX)
        assert Path(plan["log"]).parent == work
        assert not list(work.glob("*.ps1"))         # 脚本没落盘
        assert "script" not in plan
        decoded = base64.b64decode(args[args.index("-EncodedCommand") + 1])
        script = decoded.decode("utf-16-le")
        assert str(zip_path.resolve()) in script and str(dest.resolve()) in script
        assert "$NoRestart = $true" in script
        assert "$CleanupZip = $false" in script     # 别人给的 zip，不删
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="自动更新只在 Windows 上跑")
def test_apply_marks_own_download_for_cleanup(tmp_path, monkeypatch):
    """我们自己下到私有目录的包，装完由脚本负责删掉。"""
    import lcsay.update as update_mod

    work = update_mod.private_work_dir()
    zip_path = work / "LCSAY-1.2.3-win64.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
    dest = tmp_path / "app"
    dest.mkdir()
    captured = {}

    class _FakePopen:
        def __init__(self, args, **kwargs):
            captured["args"] = args

    monkeypatch.setattr(update_mod.subprocess, "Popen", _FakePopen)
    try:
        assert _is_our_download(zip_path)
        Updater(_settings()).apply(zip_path, restart=False, dest=dest)
        script = base64.b64decode(captured["args"][-1]).decode("utf-16-le")
        assert "$CleanupZip = $true" in script
    finally:
        shutil.rmtree(zip_path.parent, ignore_errors=True)


# ---------------------------------------------------------------- 自家入口 + 体积上限
HOME = "https://lcsay.lamacoco.live"


class _RecordingOpener:
    """按 URL 子串返回预置响应；记录每次请求的 URL 与头。"""

    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.seen: list[tuple[str, dict]] = []

    def open(self, request, timeout=None):
        import urllib.error

        self.seen.append((request.full_url, dict(request.header_items())))
        for needle, value in self.routes.items():
            if needle in request.full_url:
                if isinstance(value, Exception):
                    raise value
                return _FakeResp(value)
        raise urllib.error.URLError("no route")


def _install_opener(monkeypatch, opener):
    import lcsay.update as update_mod

    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: opener)


@pytest.fixture
def default_home(monkeypatch):
    monkeypatch.delenv("LCSAY_UPDATE_HOME", raising=False)
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)


def test_check_goes_through_home_first(monkeypatch, default_home):
    opener = _RecordingOpener({"/api/v1/release/latest": _JSON_BYTES})
    _install_opener(monkeypatch, opener)
    info = Updater(_settings(), current_version="1.0.0").check()
    assert opener.seen[0][0] == f"{HOME}/api/v1/release/latest"
    assert info is not None
    assert info.trusted is False                      # 自家入口也是代理：锚是签名
    assert info.route == "lcsay.lamacoco.live"
    assert Updater(_settings()).can_auto_install(info) is True    # 有 .sig


def test_check_falls_back_when_home_down_in_documented_order(monkeypatch, default_home):
    import urllib.error

    opener = _RecordingOpener({
        "lcsay.lamacoco.live": urllib.error.URLError("down"),
        "v4.gh-proxy.org": urllib.error.URLError("down"),
        "gh-proxy.com": urllib.error.URLError("down"),
        "api.github.com": _JSON_BYTES,
    })
    _install_opener(monkeypatch, opener)
    info = Updater(_settings(), current_version="1.0.0").check()
    hosts = [url.split("/")[2] for url, _ in opener.seen]
    assert hosts == ["lcsay.lamacoco.live", "v4.gh-proxy.org", "gh-proxy.com", "api.github.com"]
    assert info.trusted is True


def test_check_kind_header_only_goes_to_home(monkeypatch, default_home):
    import urllib.error

    opener = _RecordingOpener({
        "lcsay.lamacoco.live": urllib.error.URLError("down"),
        "v4.gh-proxy.org": _JSON_BYTES,
    })
    _install_opener(monkeypatch, opener)
    Updater(_settings(update_token="secret"), current_version="1.0.0").check(manual=True)
    by_host = {url.split("/")[2]: {k.lower(): v for k, v in h.items()} for url, h in opener.seen}
    assert by_host["lcsay.lamacoco.live"]["x-lcsay-check"] == "manual"
    assert "x-lcsay-check" not in by_host["v4.gh-proxy.org"]
    assert "authorization" not in by_host["lcsay.lamacoco.live"]     # token 不给自家入口
    assert "authorization" not in by_host["v4.gh-proxy.org"]


def test_check_auto_header(monkeypatch, default_home):
    opener = _RecordingOpener({"/api/v1/release/latest": _JSON_BYTES})
    _install_opener(monkeypatch, opener)
    Updater(_settings(), current_version="1.0.0").check()
    headers = {k.lower(): v for k, v in opener.seen[0][1].items()}
    assert headers["x-lcsay-check"] == "auto"


@pytest.mark.parametrize("value", ["none", "off", "direct", "0"])
def test_home_can_be_disabled(monkeypatch, value):
    monkeypatch.setenv("LCSAY_UPDATE_HOME", value)
    assert Updater(_settings()).home == ""


def test_home_not_used_for_other_repos(default_home):
    assert Updater(_settings(update_repo="someone/else")).home == ""


def test_home_rejects_non_https(monkeypatch):
    monkeypatch.setenv("LCSAY_UPDATE_HOME", "http://evil.example")
    assert Updater(_settings()).home == ""


def test_sums_try_home_first(monkeypatch, default_home):
    opener = _RecordingOpener({"/dl/v9.9.9/SHA256SUMS.txt": b"abc  x.zip\n"})
    _install_opener(monkeypatch, opener)
    updater = Updater(_settings(), current_version="1.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    assert updater.fetch_sums(info) == "abc  x.zip\n"
    assert opener.seen[0][0] == f"{HOME}/dl/v9.9.9/SHA256SUMS.txt"


def test_parse_release_rejects_absurd_package_size():
    payload = json.loads(_JSON_BYTES)
    for bad in (600 * 1024 * 1024, 0, "garbage"):
        payload["assets"][0]["size"] = bad
        with pytest.raises(UpdateError):
            Updater(_settings())._parse_release(payload)


def test_parse_release_drops_oversized_sums_and_sig():
    payload = json.loads(_JSON_BYTES)
    payload["assets"][1]["size"] = 10 * 1024 * 1024
    payload["assets"][2]["size"] = 10 * 1024 * 1024
    info = Updater(_settings())._parse_release(payload)
    assert info.sums_asset is None and info.sig_asset is None


def test_oversized_json_is_a_failed_route(monkeypatch, default_home):
    import lcsay.update as update_mod

    huge = b"{" + b" " * (update_mod.MAX_JSON_BYTES + 10) + b"}"
    opener = _RecordingOpener({"lcsay.lamacoco.live": huge, "v4.gh-proxy.org": _JSON_BYTES})
    _install_opener(monkeypatch, opener)
    info = Updater(_settings(), current_version="1.0.0").check()
    assert info is not None
    assert opener.seen[-1][0].startswith("https://v4.gh-proxy.org/")


def test_oversized_sums_is_treated_as_missing(monkeypatch, default_home):
    import lcsay.update as update_mod

    opener = _RecordingOpener({"SHA256SUMS": b"x" * (update_mod.MAX_SMALL_ASSET_BYTES + 1)})
    _install_opener(monkeypatch, opener)
    updater = Updater(_settings(), current_version="1.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    assert updater.fetch_sums(info) is None


def _zip_info(size: int):
    from lcsay.update import Asset

    asset = Asset(name="LCSAY-9.9.9-win64.zip", size=size,
                  api_url="https://api.github.com/repos/a/b/releases/assets/1",
                  browser_url="https://github.com/a/b/releases/download/v9.9.9/"
                              "LCSAY-9.9.9-win64.zip")
    info = ReleaseInfo(tag="v9.9.9", version="v9.9.9", name="v9.9.9", notes="",
                       published_at="", html_url="", assets=[asset])
    info.zip_asset = asset
    return info


def test_download_aborts_stream_that_exceeds_declared_size(monkeypatch, tmp_path):
    """没有 Content-Length、实际流得比声明多：超过声明就中止、删 .part、换线路。"""
    import lcsay.update as update_mod

    declared = 1000
    good = b"z" * declared

    class _Liar(_FakeResp):
        def __init__(self):
            super().__init__(b"x" * (declared * 50))
            self.headers = {}

    class _Opener:
        def __init__(self):
            self.tried = []

        def open(self, request, timeout=None):
            self.tried.append(request.full_url)
            return _Liar() if len(self.tried) == 1 else _FakeResp(good)

    opener = _Opener()
    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: opener)
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    out = Updater(_settings()).download(_zip_info(declared), target_dir=tmp_path / "dl")
    assert out.read_bytes() == good                 # 第二条线路才是对的
    assert len(opener.tried) == 2


def test_download_skips_route_whose_content_length_exceeds_declared(monkeypatch, tmp_path):
    import lcsay.update as update_mod

    declared = 1000

    class _Big(_FakeResp):
        def __init__(self):
            super().__init__(b"")
            self.headers = {"Content-Length": str(declared * 1000)}

    class _Opener:
        def open(self, request, timeout=None):
            return _Big()

    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: _Opener())
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    target = tmp_path / "dl"
    with pytest.raises(UpdateError):
        Updater(_settings()).download(_zip_info(declared), target_dir=target)
    assert not list(target.glob("*.part"))          # 没留下半截包


# ---------------------------------------------------------------- 更新说明
def _release_list(*tags: str) -> bytes:
    return json.dumps([
        {"tag": t, "name": f"LCSAY {t[1:]}", "published_at": "2026-12-01T00:00:00Z",
         "body": f"## {t}\n- change", "html_url": "", "assets": []} for t in tags
    ]).encode()


def test_fetch_changelog_filters_version_range(monkeypatch, default_home):
    opener = _RecordingOpener({"/api/v1/releases": _release_list(
        "v9.9.9", "v9.9.0", "v9.0.1", "v9.0.0", "v1.0.0")})
    _install_opener(monkeypatch, opener)
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))      # tag v9.9.9
    notes = updater.fetch_changelog(info)
    assert [n.tag for n in notes] == ["v9.9.9", "v9.9.0", "v9.0.1"]   # 新到旧，不含 9.0.0
    assert notes[0].date == "2026-12-01"


def test_fetch_changelog_excludes_versions_newer_than_target(monkeypatch, default_home):
    opener = _RecordingOpener({"/api/v1/releases": _release_list("v10.0.0", "v9.9.9", "v9.1.0")})
    _install_opener(monkeypatch, opener)
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    assert [n.tag for n in updater.fetch_changelog(info)] == ["v9.9.9", "v9.1.0"]


def test_fetch_changelog_falls_back_to_release_body(monkeypatch, default_home):
    import urllib.error

    _install_opener(monkeypatch,
                    _RecordingOpener({"lcsay.lamacoco.live": urllib.error.URLError("x")}))
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    info.notes = "only this"
    notes = updater.fetch_changelog(info)
    assert len(notes) == 1 and notes[0].body == "only this"


def test_fetch_changelog_empty_when_nothing_available(monkeypatch, default_home):
    import urllib.error

    _install_opener(monkeypatch,
                    _RecordingOpener({"lcsay.lamacoco.live": urllib.error.URLError("x")}))
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    assert updater.fetch_changelog(info) == []


def test_fetch_changelog_survives_garbage(monkeypatch, default_home):
    _install_opener(monkeypatch, _RecordingOpener({"/api/v1/releases": b"not json"}))
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    assert updater.fetch_changelog(info) == []


def test_fetch_changelog_disabled_home_uses_body(monkeypatch):
    monkeypatch.setenv("LCSAY_UPDATE_HOME", "none")
    updater = Updater(_settings(), current_version="9.0.0")
    info = updater._parse_release(json.loads(_JSON_BYTES))
    info.notes = "body"
    assert [n.body for n in updater.fetch_changelog(info)] == ["body"]


# ------------------------------------------------ 签名绑定 zip 与版本（防回放/回滚）
def _make_zip(path, payload=b"binary"):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("LCSAY.exe", payload)
    return path


def test_signed_sums_must_list_this_zip_even_if_json_digest_matches(tmp_path, trust_test_key):
    """回放：旧版本的合法 sums+sig 配上伪造的 JSON digest，不能顶替对这个 zip 的签名。"""
    evil = _make_zip(tmp_path / "LCSAY-9.9.9-win64.zip", b"evil")
    updater = Updater(_settings())
    old_sums = f"{'ab' * 32}  LCSAY-1.0.0-win64.zip\n"          # 真的签过，但不含 9.9.9
    with pytest.raises(UpdateError, match="签名没有覆盖"):
        updater.verify(evil, old_sums, expected_sha256=updater.sha256_of(evil),
                       sig_text=_sig_for(old_sums.encode()), require_signature=True)


def test_signed_version_must_match_release_tag(tmp_path, trust_test_key):
    zip_path = _make_zip(tmp_path / "LCSAY-1.2.0-win64.zip")
    updater = Updater(_settings())
    digest = updater.sha256_of(zip_path)

    def sums_for(version: str) -> str:
        head = f"# lcsay-version: {version}\n" if version else ""
        return f"{head}{digest}  {zip_path.name}\n"

    ok = sums_for("1.2.0")
    assert updater.verify(zip_path, ok, sig_text=_sig_for(ok.encode()),
                          expected_tag="v1.2.0") is True            # v 前缀无所谓
    older = sums_for("1.0.0")                                       # 旧版本的签名冒充新 tag
    with pytest.raises(UpdateError, match="对不上"):
        updater.verify(zip_path, older, sig_text=_sig_for(older.encode()),
                       expected_tag="v1.2.0")
    missing = sums_for("")
    with pytest.raises(UpdateError, match="没有版本行"):
        updater.verify(zip_path, missing, sig_text=_sig_for(missing.encode()),
                       expected_tag="v1.2.0")


def test_same_version_and_signed_version_helpers():
    from lcsay.update import same_version, signed_version

    assert same_version("v1.2", "1.2.0") and not same_version("1.2.1", "1.2.0")
    assert not same_version("", "") and not same_version("abc", "1.0")
    assert signed_version("# LCSAY-Version:  1.4.0 \nabc  x.zip\n") == "1.4.0"
    assert signed_version(b"abc  x.zip\n") == ""


# ------------------------------------------------ 无签名发布：默认拒绝，显式开启才放行
def _info(*, signed: bool, trusted: bool, zip_path=None, tag="v1.2.0"):
    from lcsay.update import Asset, ReleaseInfo

    name = zip_path.name if zip_path else f"LCSAY-{tag.lstrip('v')}-win64.zip"
    zip_asset = Asset(name, 10, "https://api.github.com/z", digest="")
    info = ReleaseInfo(tag=tag, version=tag, name=tag, notes="", published_at="",
                       html_url="https://github.com/x", assets=[zip_asset],
                       zip_asset=zip_asset, trusted=trusted)
    if signed:
        info.sig_asset = Asset("SHA256SUMS.txt.sig", 5, "https://api.github.com/s")
    return info


def test_unsigned_release_is_refused_by_default_even_from_official_route(monkeypatch):
    monkeypatch.delenv("LCSAY_UPDATE_ALLOW_UNSIGNED", raising=False)
    updater = Updater(_settings())
    info = _info(signed=False, trusted=True)
    assert updater.can_auto_install(info) is False
    assert updater.signature_required(info) is True


def test_unsigned_release_needs_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("LCSAY_UPDATE_ALLOW_UNSIGNED", raising=False)
    monkeypatch.delenv("LCSAY_UPDATE_TRUST_PROXY", raising=False)
    official = _info(signed=False, trusted=True)
    via_proxy = _info(signed=False, trusted=False)
    opted = Updater(_settings(update_allow_unsigned=True))
    assert opted.can_auto_install(official) is True
    assert opted.signature_required(official) is False
    assert opted.can_auto_install(via_proxy) is False           # 代理给的 JSON 还要另外信任
    both = Updater(_settings(update_allow_unsigned=True, update_trust_proxy=True))
    assert both.can_auto_install(via_proxy) is True
    monkeypatch.setenv("LCSAY_UPDATE_ALLOW_UNSIGNED", "1")      # 环境变量同样能开
    assert Updater(_settings()).can_auto_install(official) is True
    monkeypatch.setenv("LCSAY_UPDATE_ALLOW_UNSIGNED", "0")      # 且优先于设置（0 = 不开）
    assert Updater(_settings(update_allow_unsigned=True)).can_auto_install(official) is False


def test_signed_release_always_requires_signature_even_when_opted_in(monkeypatch):
    updater = Updater(_settings(update_allow_unsigned=True))
    assert updater.signature_required(_info(signed=True, trusted=True)) is True


def test_verify_package_rejects_stripped_signature_on_signed_release(tmp_path, monkeypatch):
    """Release 声明有 .sig，但线路上取不到（被剥掉）：不能退化成「只比 digest」。"""
    zip_path = _make_zip(tmp_path / "LCSAY-1.2.0-win64.zip")
    updater = Updater(_settings(update_allow_unsigned=True))
    monkeypatch.setattr(updater, "fetch_sums", lambda info: None)
    monkeypatch.setattr(updater, "fetch_signature", lambda info: None)
    with pytest.raises(UpdateError, match="拒绝安装未签名"):
        updater.verify_package(_info(signed=True, trusted=True, zip_path=zip_path), zip_path)


def test_verify_package_blocks_replay_and_accepts_genuine(tmp_path, monkeypatch, trust_test_key):
    zip_path = _make_zip(tmp_path / "LCSAY-1.2.0-win64.zip")
    updater = Updater(_settings())
    digest = updater.sha256_of(zip_path)
    info = _info(signed=True, trusted=False, zip_path=zip_path)
    info.zip_asset.digest = f"sha256:{digest}"                  # JSON 里的 digest 是对的……

    def serve(sums: str):
        monkeypatch.setattr(updater, "fetch_sums", lambda i: sums)
        monkeypatch.setattr(updater, "fetch_signature", lambda i: _sig_for(sums.encode()))

    serve(f"{'ab' * 32}  LCSAY-1.0.0-win64.zip\n# lcsay-version: 1.0.0\n")   # ……但签的是旧包
    with pytest.raises(UpdateError, match="签名没有覆盖"):
        updater.verify_package(info, zip_path)
    serve(f"# lcsay-version: 1.2.0\n{digest}  {zip_path.name}\n")
    assert updater.verify_package(info, zip_path) is True


# ------------------------------------------------ 重定向：每一跳都过白名单，凭据不出原主机
def _redirect(handler, source: str, target: str, **headers):
    import urllib.request

    request = urllib.request.Request(source, headers=headers)
    return handler.redirect_request(request, None, 302, "Found", {}, target)


def test_redirect_to_unlisted_host_or_http_is_refused():
    from lcsay.update import _GuardedRedirect

    handler = _GuardedRedirect(("https://v4.gh-proxy.org/",))
    src = "https://api.github.com/repos/o/r/releases/assets/1"
    with pytest.raises(UpdateError):
        _redirect(handler, src, "https://evil.example.com/pkg.zip")
    with pytest.raises(UpdateError):                       # 降级到明文
        _redirect(handler, src, "http://release-assets.githubusercontent.com/pkg.zip")
    with pytest.raises(UpdateError):                       # 关键字像 GitHub 但不是
        _redirect(handler, src, "https://github.com.evil.example/pkg.zip")


def test_redirect_to_github_cdn_drops_credentials_but_keeps_other_headers():
    from lcsay.update import _GuardedRedirect

    handler = _GuardedRedirect(())
    new = _redirect(handler, "https://api.github.com/repos/o/r/releases/assets/1",
                    "https://release-assets.githubusercontent.com/x?sig=1",
                    Authorization="Bearer secret", Accept="application/octet-stream")
    assert new is not None
    assert not new.has_header("Authorization")
    assert new.get_header("Accept") == "application/octet-stream"


def test_redirect_on_same_host_keeps_credentials_and_registered_mirror_is_allowed():
    from lcsay.update import _GuardedRedirect

    handler = _GuardedRedirect(("https://v4.gh-proxy.org/",))
    same = _redirect(handler, "https://api.github.com/a", "https://api.github.com/b",
                     Authorization="Bearer secret")
    assert same is not None and same.get_header("Authorization") == "Bearer secret"
    mirror = _redirect(handler, "https://v4.gh-proxy.org/https://github.com/a.zip",
                       "https://v4.gh-proxy.org/https://github.com/b.zip")
    assert mirror is not None


def test_updater_opener_installs_guarded_redirect_with_registered_prefixes(monkeypatch):
    from lcsay.update import _GuardedRedirect

    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    monkeypatch.delenv("LCSAY_UPDATE_HOME", raising=False)
    opener = Updater(_settings())._opener()
    guards = [h for h in opener.handlers if isinstance(h, _GuardedRedirect)]
    assert len(guards) == 1
    assert any(p.startswith("https://v4.gh-proxy.org") for p in guards[0]._prefixes)


# ------------------------------------------------ 状态文件：串行 + 原子写
def test_save_state_keeps_every_concurrent_update(home):
    import threading

    keys = [f"k{i}" for i in range(24)]
    threads = [threading.Thread(target=save_state, kwargs={key: i})
               for i, key in enumerate(keys)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    state = load_state()
    assert all(state.get(key) == i for i, key in enumerate(keys))      # 没有丢更新
    assert not list(home.glob("update-state.json.*.tmp"))              # 临时文件不残留


def test_save_state_failure_keeps_old_file_intact(home, monkeypatch):
    import lcsay.update as update_mod

    save_state(keep="old")

    def boom(*_a, **_k):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(update_mod.os, "replace", boom)
        save_state(keep="new")                                         # 失败只记日志，不抛
    assert load_state()["keep"] == "old"                               # 旧文件没被写坏
    assert not list(home.glob("update-state.json.*.tmp"))


# ---------------------------------------------------------------- 真实替换演练（PowerShell）
def _drill_zip(tmp_path, files: dict[str, bytes]) -> Path:
    zip_path = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return zip_path


def _run_apply_script(tmp_path, zip_path, dest, *, wait_pid=999_999, wait_seconds=5,
                      work_spelling="", restart=False, **extra):
    """用真实 powershell 跑一遍渲染好的脚本，返回 (退出码, 工作目录, 结果文件内容)。"""
    import json
    import subprocess

    work = private_work_dir()
    result = tmp_path / "update-result.json"
    spelled = f"{work}{work_spelling}"             # 同一个目录的另一种写法
    script = render_apply_script(
        wait_pid, zip_path, dest, Path(dest) / "LCSAY.exe", os.path.join(spelled, "apply.log"),
        restart=restart, cleanup_zip=False, result_path=result, wait_seconds=wait_seconds, **extra)
    shell = shutil.which("powershell") or "powershell"
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive",
                           "-EncodedCommand", encode_command(script)],
                          cwd=str(tmp_path), capture_output=True, timeout=120)
    data = json.loads(result.read_text(encoding="utf-8-sig")) if result.exists() else None
    return done.returncode, work, data


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_success_replaces_files_and_cleans_everything(tmp_path):
    dest = tmp_path / "app"
    (dest / "data").mkdir(parents=True)
    (dest / "LCSAY.exe").write_bytes(b"old")
    (dest / "data" / "user.json").write_bytes(b"keep")
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"new", "_internal/x.dll": b"dll"})
    code, work, result = _run_apply_script(tmp_path, zip_path, dest)
    assert code == 0 and result and result["ok"] is True, result
    assert (dest / "LCSAY.exe").read_bytes() == b"new"
    assert (dest / "_internal" / "x.dll").read_bytes() == b"dll"
    assert (dest / "data" / "user.json").read_bytes() == b"keep"   # 用户数据不动
    assert not work.exists()                                       # stage/备份/日志都清了


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_works_when_temp_path_is_not_in_canonical_form(tmp_path):
    """%TEMP% 是 8.3 短路径（RUNNER~1 这种）时，PowerShell 列出来的文件是长路径，
    两种写法长度不同。短名不是每个卷都有，这里在路径里多写一段当前目录来造同样的差异。"""
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"new", "_internal/x.dll": b"dll"})
    code, work, result = _run_apply_script(tmp_path, zip_path, dest,
                                           work_spelling=os.sep + ".")
    try:
        assert code == 0 and result and result["ok"] is True, result
        assert (dest / "LCSAY.exe").read_bytes() == b"new"
        assert (dest / "_internal" / "x.dll").read_bytes() == b"dll"
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_copy_failure_restores_old_version(tmp_path):
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    (dest / "b.dll").mkdir()                       # 同名目录：第二个文件一定覆盖失败
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"new", "b.dll": b"dll"})
    code, work, result = _run_apply_script(tmp_path, zip_path, dest)
    try:
        assert code == 1 and result and result["ok"] is False
        assert "已还原" in result["message"]
        assert (dest / "LCSAY.exe").read_bytes() == b"old"         # 先被覆盖的也还原了
        assert not (work / "stage").exists() and not (work / "backup").exists()
        assert (work / "apply.log").is_file()                      # 失败只留日志
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_old_process_not_exiting_aborts_without_touching_install(tmp_path):
    import subprocess
    import sys

    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"new"})
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        code, work, result = _run_apply_script(
            tmp_path, zip_path, dest, wait_pid=sleeper.pid, wait_seconds=2)
    finally:
        sleeper.kill()
    try:
        assert code == 1 and result and result["ok"] is False
        assert "没有退出" in result["message"]
        assert (dest / "LCSAY.exe").read_bytes() == b"old"         # 一个字节都没动
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _hold(code: str, *args: str):
    """起一个占着文件的子进程，等它说准备好了再返回。"""
    import subprocess
    import sys

    proc = subprocess.Popen([sys.executable, "-c", code + "\nprint('ready', flush=True)\n"
                             "import time; time.sleep(120)", *args],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None and proc.stdout.readline().strip() == "ready"
    return proc


def _real_dll() -> bytes:
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return (root / "System32" / "version.dll").read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_replaces_a_dll_loaded_by_another_program(tmp_path):
    """别的程序加载着安装目录里的 DLL（1.6.2 更新到 1.7.0 时有人遇到）：改名让位，照样更新成功。"""
    dest = tmp_path / "app"
    (dest / "_internal").mkdir(parents=True)
    (dest / "LCSAY.exe").write_bytes(b"old")
    dll = dest / "_internal" / "held.dll"
    dll.write_bytes(_real_dll())
    holder = _hold("import ctypes, sys; ctypes.WinDLL(sys.argv[1])", str(dll))
    try:
        with pytest.raises(OSError):
            dll.write_bytes(b"x")                              # 确实被占着
        zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"new", "_internal/held.dll": b"new dll"})
        code, _work, result = _run_apply_script(tmp_path, zip_path, dest)
        assert code == 0 and result and result["ok"] is True, result
        assert (dest / "LCSAY.exe").read_bytes() == b"new"
        assert dll.read_bytes() == b"new dll"
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    for _ in range(50):                                        # 占用的程序退了，剩下的旧文件能清掉
        sweep_replaced_files(dest)
        if not list(dest.rglob(f"*{ASIDE_MARK}*")):
            break
        time.sleep(0.1)
    assert sorted(p.name for p in dest.rglob("*") if p.is_file()) == ["LCSAY.exe", "held.dll"]


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_untouchable_file_still_restores_everything_else(tmp_path):
    """有个文件连改名都不让：更新失败，但其余文件都还原，也不谎报「还原失败」。"""
    dest = tmp_path / "app"
    dest.mkdir()
    for name in ("LCSAY.exe", "m.dll", "z.dll"):
        (dest / name).write_bytes(b"old " + name.encode())
    # 只共享读（FILE_SHARE_READ = 1）：能备份，但不能写、也不能改名
    holder = _hold(
        "import ctypes, sys\n"
        "k = ctypes.WinDLL('kernel32'); k.CreateFileW.restype = ctypes.c_void_p\n"
        "h = k.CreateFileW(ctypes.c_wchar_p(sys.argv[1]), 0x80000000, 1, None, 3, 0, None)\n"
        "assert h != ctypes.c_void_p(-1).value", str(dest / "m.dll"))
    zip_path = _drill_zip(tmp_path, {n: b"new" for n in ("LCSAY.exe", "a.dll", "m.dll", "z.dll")})
    try:
        code, work, result = _run_apply_script(tmp_path, zip_path, dest)
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    try:
        assert code == 1 and result and result["ok"] is False
        assert "已还原" in result["message"] and "还原时也失败" not in result["message"], result
        for name in ("LCSAY.exe", "m.dll", "z.dll"):
            assert (dest / name).read_bytes() == b"old " + name.encode()
        assert not (dest / "a.dll").exists()
        assert not list(dest.glob(f"*{ASIDE_MARK}*"))
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="自动更新只在 Windows 上跑")
def test_update_script_does_not_look_for_dlls_in_the_install_dir(tmp_path, monkeypatch):
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")

    def current() -> str:
        buffer = ctypes.create_unicode_buffer(32768)
        kernel32.GetDllDirectoryW(len(buffer), buffer)
        return buffer.value

    root = tmp_path / "app"
    internal = root / "_internal"
    internal.mkdir(parents=True)
    other = str(tmp_path / "app2")
    monkeypatch.setenv("PATH", os.pathsep.join([str(internal), other, str(root)]))
    before = current()
    kernel32.SetDllDirectoryW(ctypes.c_wchar_p(str(internal)))
    try:
        with _system_dll_search(root) as env:
            assert current() == ""
            assert env["PATH"] == other
        assert current() == str(internal)                      # 本进程自己的设置原样放回
    finally:
        kernel32.SetDllDirectoryW(ctypes.c_wchar_p(before or None))


def _attrib_exe() -> bytes:
    """一个「带任何参数都退出码 0」的真 exe：拿系统自带的 attrib 当作新版本的 LCSAY.exe。"""
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    return (root / "System32" / "attrib.exe").read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_probe_failure_rolls_back_before_user_ever_runs_it(tmp_path):
    """新版本连启动都不行（这里是个假 exe，等同 1.6.1 缺模块的情形）：当场还原。"""
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": b"not an exe", "_internal/x.dll": b"dll"})
    code, work, result = _run_apply_script(
        tmp_path, zip_path, dest, probe=True, new_version="9.9.9", data_dir=tmp_path)
    try:
        assert code == 1 and result and result["ok"] is False, result
        assert result["rolledBack"] is True and result["badVersion"] == "9.9.9"
        assert result["stage"] == "probe" and "已还原" in result["message"]
        assert (dest / "LCSAY.exe").read_bytes() == b"old"
        assert not (dest / "_internal" / "x.dll").exists()         # 新增的文件也清掉了
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_probe_that_hangs_without_reaching_the_ui_is_a_failure(tmp_path):
    """1.6.1 的真实表现：缺模块后弹出错误对话框，进程挂着不退。拿 cmd.exe 当会一直挂着的新版本，
    试跑超时又没有「界面已就绪」，必须当场还原。"""
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    cmd = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "cmd.exe"
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": cmd.read_bytes()})
    code, work, result = _run_apply_script(
        tmp_path, zip_path, dest, probe=True, new_version="9.9.9", data_dir=tmp_path,
        probe_seconds=3)
    try:
        assert code == 1 and result and result["ok"] is False, result
        assert result["rolledBack"] is True and result["stage"] == "probe"
        assert (dest / "LCSAY.exe").read_bytes() == b"old"
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_probe_pass_keeps_the_new_version(tmp_path):
    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    new_exe = _attrib_exe()
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": new_exe})
    code, work, result = _run_apply_script(
        tmp_path, zip_path, dest, probe=True, new_version="9.9.9", data_dir=tmp_path)
    assert code == 0 and result and result["ok"] is True, result
    assert (dest / "LCSAY.exe").read_bytes() == new_exe
    assert not work.exists()


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_watch_rolls_back_when_main_window_never_shows(tmp_path):
    """重启后新版本很快退出、没写「已启动」：还原并重新拉起旧版本。"""
    dest = tmp_path / "app"
    dest.mkdir()
    old_exe = _attrib_exe() + b"\0"                  # 旧版本也要能被拉起来
    (dest / "LCSAY.exe").write_bytes(old_exe)
    new_exe = _attrib_exe()
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": new_exe})
    code, work, result = _run_apply_script(
        tmp_path, zip_path, dest, restart=True, new_version="9.9.9", data_dir=tmp_path,
        watch_seconds=20)
    try:
        assert code == 1 and result and result["ok"] is False, result
        assert result["rolledBack"] is True and result["stage"] == "watch"
        assert (dest / "LCSAY.exe").read_bytes() == old_exe
    finally:
        shutil.rmtree(work, ignore_errors=True)


@pytest.mark.skipif(os.name != "nt", reason="替换脚本是 PowerShell")
def test_drill_watch_passes_when_started_marker_is_written(tmp_path):
    import json as _json

    dest = tmp_path / "app"
    dest.mkdir()
    (dest / "LCSAY.exe").write_bytes(b"old")
    new_exe = _attrib_exe()
    zip_path = _drill_zip(tmp_path, {"LCSAY.exe": new_exe})
    (tmp_path / "startup.json").write_text(
        _json.dumps({"state": "ok", "version": "9.9.9", "ts": 1}), encoding="utf-8")
    code, _work, result = _run_apply_script(
        tmp_path, zip_path, dest, restart=True, new_version="9.9.9", data_dir=tmp_path,
        watch_seconds=20)
    assert code == 0 and result and result["ok"] is True, result
    assert (dest / "LCSAY.exe").read_bytes() == new_exe


def test_consume_update_result_reads_once_and_deletes(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    from lcsay.update import consume_update_result, update_result_path

    assert consume_update_result() is None
    update_result_path().write_text('{"ok": false, "message": "x"}', encoding="utf-8")
    assert consume_update_result() == {"ok": False, "message": "x"}
    assert consume_update_result() is None
    update_result_path().write_text("not json", encoding="utf-8")
    assert consume_update_result() is None


# ---------------------------------------------------------------- 测速、换慢线路、续传
_MIRROR = "https://v4.gh-proxy.org/"


class _RangeResp(_FakeResp):
    """认 Range 的线路；`delay` 是每读一块要等多久，一块 `step` 字节。"""

    def __init__(self, data: bytes, request, delay: float = 0.0, step: int = 1024 * 64):
        ranged = request.get_header("Range")
        first, last = 0, len(data) - 1
        if ranged:
            a, b = ranged.removeprefix("bytes=").split("-")
            first, last = int(a), int(b or last)
        super().__init__(data[first:last + 1])
        if ranged:
            self.status = 206
            self.headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
        self.delay, self.step = delay, step

    def read(self, size: int = -1) -> bytes:
        time.sleep(self.delay)
        return super().read(min(size, self.step) if size > 0 else self.step)


def _routes_opener(monkeypatch, serve):
    import lcsay.update as update_mod

    seen: list[tuple[str, str | None]] = []

    class _Opener:
        def open(self, request, timeout=None):
            seen.append((request.full_url, request.get_header("Range")))
            return serve(request)

    monkeypatch.setattr(update_mod.urllib.request, "build_opener", lambda *a, **k: _Opener())
    monkeypatch.delenv("LCSAY_UPDATE_MIRROR", raising=False)
    return seen


def _digest_info(data: bytes):
    info = _zip_info(len(data))
    info.zip_asset.digest = "sha256:" + hashlib.sha256(data).hexdigest()
    return info


def test_download_starts_with_the_fastest_route(monkeypatch, tmp_path):
    data = bytes(range(256)) * 9000                      # 大过两份试下量才测速
    def serve(request):
        slow = request.full_url.startswith(_MIRROR)
        return _RangeResp(data, request, delay=0.02 if slow else 0.0)

    seen = _routes_opener(monkeypatch, serve)
    out = Updater(_settings()).download(_digest_info(data), target_dir=tmp_path / "dl")
    assert out.read_bytes() == data
    assert not seen[-1][0].startswith(_MIRROR)


def _stall_first_route(monkeypatch):
    import lcsay.update as update_mod

    monkeypatch.setattr(update_mod, "SLOW_SECONDS", 0.05)
    monkeypatch.setattr(update_mod, "SLOW_BYTES_PER_SECOND", 50_000)


def test_slow_route_is_left_and_resumed_elsewhere(monkeypatch, tmp_path):
    _stall_first_route(monkeypatch)
    data = bytes(range(256)) * 40

    def serve(request):
        if request.full_url.startswith(_MIRROR):
            return _RangeResp(data, request, delay=0.03, step=100)
        return _RangeResp(data, request)

    seen = _routes_opener(monkeypatch, serve)
    out = Updater(_settings()).download(_digest_info(data), target_dir=tmp_path / "dl")
    assert out.read_bytes() == data
    assert len(seen) == 2 and seen[1][1] not in (None, "bytes=0-")     # 接着下的


def test_bad_spliced_package_is_redownloaded_from_scratch(monkeypatch, tmp_path):
    _stall_first_route(monkeypatch)
    data = bytes(range(256)) * 40

    def serve(request):
        if request.full_url.startswith(_MIRROR):
            return _RangeResp(b"?" * len(data), request, delay=0.03, step=100)
        return _RangeResp(data, request)

    seen = _routes_opener(monkeypatch, serve)
    out = Updater(_settings()).download(_digest_info(data), target_dir=tmp_path / "dl")
    assert out.read_bytes() == data
    assert seen[-1][1] is None                            # 重来那次不带 Range


def test_slow_is_not_a_failure_when_every_route_is_slow(monkeypatch, tmp_path):
    _stall_first_route(monkeypatch)
    data = b"z" * 2000
    _routes_opener(monkeypatch, lambda r: _RangeResp(data, r, delay=0.03, step=100))
    out = Updater(_settings()).download(_digest_info(data), target_dir=tmp_path / "dl")
    assert out.read_bytes() == data


# ---------------------------------------------------------------- 回退后跳过坏版本 / 更新前备份
def test_version_from_package_name():
    from lcsay.update import version_from_package_name

    assert version_from_package_name("LCSAY-1.6.2-win64.zip") == "1.6.2"
    assert version_from_package_name("whatever.zip") == ""


def test_bad_versions_round_trip(home):
    from lcsay.update import bad_versions, mark_bad_version

    assert bad_versions() == set()
    mark_bad_version("v1.6.3")
    mark_bad_version("1.6.4")
    mark_bad_version("")                                              # 空的不记
    assert bad_versions() == {"1.6.3", "1.6.4"}


def test_backup_user_data_copies_config_and_history_db(home):
    import sqlite3

    from lcsay.history_store import history_dir
    from lcsay.paths import config_path
    from lcsay.update import backup_user_data

    config_path().write_text('{"a": 1}', encoding="utf-8")
    history_dir().mkdir(parents=True, exist_ok=True)
    db = history_dir() / "history.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t (x)")
        conn.execute("INSERT INTO t VALUES (42)")
    target = backup_user_data()
    assert target is not None
    assert (target / "config.json").read_text(encoding="utf-8") == '{"a": 1}'
    with sqlite3.connect(target / "history.db") as conn:
        assert conn.execute("SELECT x FROM t").fetchone() == (42,)
    again = backup_user_data()                                        # 只留最近一份
    assert again == target and [p.name for p in target.iterdir()].count("history.db") == 1
