r"""签名端的公共部分（只在签名机 / CI 上用，不进发布包）。

私钥文件是一行 128 个十六进制字符：前 32 字节是 Ed25519 种子，后 32 字节是
ML-DSA-87 种子（FIPS 204 的 ξ）。客户端只带验签代码；ML-DSA 的签名用
`cryptography`（开发依赖），因为带密钥的运算不能用纯 Python 做。
"""

from __future__ import annotations

import base64
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA87PrivateKey

from lcsay import ed25519
from lcsay.update import SIG_CONTEXT, SIG_FORMAT, keyid_of

SEED_BYTES = 32
#: 默认的主私钥位置（gen_update_key.py 默认写到它的目录）
DEFAULT_KEY = Path.home() / ".lcsay-signing" / "v2" / "main" / "lcsay-update.key"


def new_secret() -> str:
    """新的一组私钥（文件内容，不含换行）。"""
    return secrets.token_bytes(SEED_BYTES * 2).hex()


def _seeds(secret: str) -> tuple[bytes, bytes]:
    try:
        raw = bytes.fromhex((secret or "").strip())
    except ValueError:
        raise ValueError("私钥不是十六进制") from None
    if len(raw) != SEED_BYTES * 2:
        raise ValueError(
            f"私钥应该是 {SEED_BYTES * 4} 个十六进制字符（Ed25519 + ML-DSA-87 两个种子）；"
            "旧版只有 Ed25519 的私钥不能再用，请用 scripts/gen_update_key.py 重新生成")
    return raw[:SEED_BYTES], raw[SEED_BYTES:]


def public_keys(secret: str) -> tuple[bytes, bytes]:
    ed_seed, mldsa_seed = _seeds(secret)
    mldsa_public = MLDSA87PrivateKey.from_seed_bytes(mldsa_seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return ed25519.public_key(ed_seed), mldsa_public


def trusted_entry(secret: str) -> tuple[str, tuple[str, str]]:
    """(keyid, (Ed25519 公钥 b64, ML-DSA-87 公钥 b64))：TRUSTED_KEYS 里的一项。"""
    ed_public, mldsa_public = public_keys(secret)
    return keyid_of(ed_public, mldsa_public), (
        base64.b64encode(ed_public).decode(), base64.b64encode(mldsa_public).decode())


def entry_source(keyid: str, value: tuple[str, str], width: int = 76) -> str:
    """可以直接贴进 `src/lcsay/update_keys.py` 的源码片段（只含公钥）。"""
    lines = [f'    "{keyid}": (', f'        "{value[0]}",', "        ("]
    lines += [f'            "{value[1][i:i + width]}"' for i in range(0, len(value[1]), width)]
    lines += ["        ),", "    ),"]
    return "\n".join(lines) + "\n"


def sign_payload(payload: bytes, secret: str) -> str:
    """对 SHA256SUMS.txt 的原始字节做双签名，返回 `.sig` 文件内容。"""
    ed_seed, mldsa_seed = _seeds(secret)
    keyid, _ = trusted_entry(secret)
    ed_signature = ed25519.sign(payload, ed_seed)
    mldsa_signature = MLDSA87PrivateKey.from_seed_bytes(mldsa_seed).sign(payload, SIG_CONTEXT)
    return (f"{SIG_FORMAT}\n"
            f"keyid:{keyid}\n"
            f"ed25519:{base64.b64encode(ed_signature).decode()}\n"
            f"mldsa87:{base64.b64encode(mldsa_signature).decode()}\n")
