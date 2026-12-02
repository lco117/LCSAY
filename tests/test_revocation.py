"""公钥吊销：主钥匙出事时，用备用钥匙签一个版本，把主钥匙从客户端的信任里划掉。"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import zipfile
from pathlib import Path

import pytest

from lcsay import ed25519
from lcsay import update as update_mod
from lcsay.settings import Settings
from lcsay.update import (
    REVOKE_LINE,
    UpdateError,
    Updater,
    apply_revocations,
    load_state,
    parse_revocations,
    revoked_keyids,
    verify_sums_signature,
)

SEED_MAIN = bytes(range(32))
SEED_BACKUP = bytes(range(1, 33))
PUB_MAIN, PUB_BACKUP = ed25519.public_key(SEED_MAIN), ed25519.public_key(SEED_BACKUP)
ID_MAIN = hashlib.sha256(PUB_MAIN).hexdigest()[:8]
ID_BACKUP = hashlib.sha256(PUB_BACKUP).hexdigest()[:8]
TRUSTED = {ID_MAIN: base64.b64encode(PUB_MAIN).decode(),
           ID_BACKUP: base64.b64encode(PUB_BACKUP).decode()}
ZIP_NAME = "LCSAY-1.2.0-win64.zip"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", TRUSTED)
    monkeypatch.setattr(update_mod, "REVOKED_KEYS", frozenset())


def _sig(sums: str, seed: bytes) -> str:
    keyid = hashlib.sha256(ed25519.public_key(seed)).hexdigest()[:8]
    signature = ed25519.sign(sums.encode(), seed)
    return f"lcsay-ed25519-v1\nkeyid:{keyid}\nsig:{base64.b64encode(signature).decode()}\n"


def _package(tmp_path: Path):
    zip_path = tmp_path / ZIP_NAME
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LCSAY.exe", b"x")
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    return zip_path, f"# lcsay-version: 1.2.0\n{digest}  {ZIP_NAME}\n"


def test_parse_revocations_only_accepts_8_hex_ids_and_dedups():
    text = (f"# lcsay-version: 1.2.0\n{REVOKE_LINE} 0F805C0F\n{REVOKE_LINE} 0f805c0f\n"
            f"{REVOKE_LINE} not-hex\n{REVOKE_LINE} 12345\n{REVOKE_LINE} aabbccdd extra\n")
    assert parse_revocations(text) == ["0f805c0f"]


def test_revoked_key_signature_is_rejected_even_though_math_is_valid():
    sums = "# lcsay-version: 1.2.0\n" + "ab" * 32 + f"  {ZIP_NAME}\n"
    sig = _sig(sums, SEED_MAIN)
    assert verify_sums_signature(sums.encode(), sig) == ID_MAIN            # 原本能过
    with pytest.raises(UpdateError, match="已被吊销"):
        verify_sums_signature(sums.encode(), sig, revoked={ID_MAIN})


def test_backup_signed_release_revokes_main_key_and_it_sticks(tmp_path):
    zip_path, sums = _package(tmp_path)
    updater = Updater(Settings())
    # 备用钥匙发的新版本，里面吊销主钥匙
    revoking = sums + f"{REVOKE_LINE} {ID_MAIN}\n"
    assert updater.verify(zip_path, revoking, sig_text=_sig(revoking, SEED_BACKUP),
                          expected_tag="v1.2.0")
    assert ID_MAIN in revoked_keyids() and ID_MAIN in load_state()["revoked_keys"]

    # 此后：主钥匙（比如私钥被偷）签的任何「新版」都被拒
    attacker = sums
    with pytest.raises(UpdateError, match="已被吊销"):
        updater.verify(zip_path, attacker, sig_text=_sig(attacker, SEED_MAIN),
                       expected_tag="v1.2.0")
    # 备用钥匙仍然可信
    assert updater.verify(zip_path, sums, sig_text=_sig(sums, SEED_BACKUP), expected_tag="v1.2.0")


def test_replaying_old_sums_without_revoke_line_does_not_resurrect_a_key(tmp_path):
    zip_path, sums = _package(tmp_path)
    updater = Updater(Settings())
    revoking = sums + f"{REVOKE_LINE} {ID_MAIN}\n"
    updater.verify(zip_path, revoking, sig_text=_sig(revoking, SEED_BACKUP))
    # 备用钥匙签的、不带吊销行的合法旧校验和被回放：吊销记录不能被冲掉
    updater.verify(zip_path, sums, sig_text=_sig(sums, SEED_BACKUP))
    assert ID_MAIN in revoked_keyids()


def test_a_key_cannot_revoke_itself_and_unknown_sig_still_fails(tmp_path):
    zip_path, sums = _package(tmp_path)
    updater = Updater(Settings())
    selfish = sums + f"{REVOKE_LINE} {ID_BACKUP}\n"                         # 备用钥匙吊销自己
    updater.verify(zip_path, selfish, sig_text=_sig(selfish, SEED_BACKUP))
    assert ID_BACKUP not in revoked_keyids()                                 # 被忽略


def test_revoke_line_is_only_trusted_when_inside_a_valid_signature(tmp_path):
    """没签名的校验和、或签名对不上的校验和里的吊销行，一律不生效。"""
    zip_path, sums = _package(tmp_path)
    updater = Updater(Settings())
    forged = sums + f"{REVOKE_LINE} {ID_BACKUP}\n"
    good_sig_for_other_text = _sig(sums, SEED_MAIN)                          # 签的不是这段文本
    with pytest.raises(UpdateError):
        updater.verify(zip_path, forged, sig_text=good_sig_for_other_text)
    assert revoked_keyids() == frozenset()


def test_hardcoded_revoked_keys_apply_without_any_state(monkeypatch):
    monkeypatch.setattr(update_mod, "REVOKED_KEYS", frozenset({ID_MAIN}))
    sums = "# lcsay-version: 1.2.0\n" + "ab" * 32 + f"  {ZIP_NAME}\n"
    with pytest.raises(UpdateError, match="已被吊销"):
        verify_sums_signature(sums.encode(), _sig(sums, SEED_MAIN))
    assert verify_sums_signature(sums.encode(), _sig(sums, SEED_BACKUP)) == ID_BACKUP


def test_revoking_every_trusted_key_leaves_nothing_to_trust():
    sums = "# lcsay-version: 1.2.0\n"
    with pytest.raises(UpdateError, match=r"已被吊销|全部被吊销"):
        verify_sums_signature(sums.encode(), _sig(sums, SEED_BACKUP),
                              revoked={ID_MAIN, ID_BACKUP})


def test_apply_revocations_returns_only_newly_added():
    sums = f"# lcsay-version: 1.2.0\n{REVOKE_LINE} {ID_MAIN}\n".encode()
    assert apply_revocations(sums, ID_BACKUP) == [ID_MAIN]
    assert apply_revocations(sums, ID_BACKUP) == []                          # 幂等


# ---------------------------------------------------------------- 签名脚本
def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "sign_release.py"
    spec = importlib.util.spec_from_file_location("sign_release_revoke_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sign_release_writes_signed_revoke_line_and_clients_honour_it(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_SIGNING_KEY", SEED_BACKUP.hex())
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text("# lcsay-version: 1.2.0\n" + "ab" * 32 + f"  {ZIP_NAME}\n", encoding="utf-8")
    assert _script().main(["--sums", str(sums), "--revoke", ID_MAIN]) == 0
    text = sums.read_text(encoding="utf-8")
    assert f"{REVOKE_LINE} {ID_MAIN}" in text
    sig = sums.with_name(sums.name + ".sig").read_text()
    # 吊销行被签名覆盖：客户端按这对文件验过后记下吊销
    assert verify_sums_signature(sums.read_bytes(), sig) == ID_BACKUP
    assert apply_revocations(sums.read_bytes(), ID_BACKUP) == [ID_MAIN]


def test_sign_release_refuses_self_revoke_and_bad_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_SIGNING_KEY", SEED_BACKUP.hex())
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text("# lcsay-version: 1.2.0\n" + "ab" * 32 + f"  {ZIP_NAME}\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="自己"):
        _script().main(["--sums", str(sums), "--revoke", ID_BACKUP])
    with pytest.raises(SystemExit, match="十六进制"):
        _script().main(["--sums", str(sums), "--revoke", "nope"])
    assert REVOKE_LINE not in sums.read_text(encoding="utf-8")                # 失败时不改文件
