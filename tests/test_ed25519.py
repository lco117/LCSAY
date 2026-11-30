"""Ed25519 正确性：RFC 8032 §7.1 官方向量 + 篡改/畸形输入。

手写实现最怕「看起来能跑」。这两组向量是 RFC 原文里的 seed/pub/msg/sig 全等检查，
过不了就说明 scalarmult / 编码 / 夹紧任何一处错了。
"""

from __future__ import annotations

import pytest

from lcsay import ed25519

# RFC 8032 §7.1 TEST 1（空消息）与 TEST 3（单字节 0xaf82）
VECTORS = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8"
        "821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18"
        "ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


@pytest.mark.parametrize("seed_hex,pub_hex,msg_hex,sig_hex", VECTORS)
def test_rfc8032_vectors(seed_hex, pub_hex, msg_hex, sig_hex):
    seed, public = bytes.fromhex(seed_hex), bytes.fromhex(pub_hex)
    message, signature = bytes.fromhex(msg_hex), bytes.fromhex(sig_hex)
    assert ed25519.public_key(seed) == public
    assert ed25519.sign(message, seed) == signature
    assert ed25519.verify(message, signature, public) is True
    assert ed25519.verify(message + b"x", signature, public) is False


def test_verify_rejects_garbage():
    seed = bytes(range(32))
    public = ed25519.public_key(seed)
    signature = ed25519.sign(b"payload", seed)
    assert ed25519.verify(b"payload", signature, public) is True
    assert ed25519.verify(b"payload", b"", public) is False               # 长度不对
    assert ed25519.verify(b"payload", signature, b"") is False
    assert ed25519.verify(b"payload", b"\xff" * 64, public) is False      # 点解不出来
    assert ed25519.verify(b"payload", signature[:32] + b"\xff" * 32, public) is False
    flipped = bytearray(signature)
    flipped[0] ^= 0x01
    assert ed25519.verify(b"payload", bytes(flipped), public) is False


def test_sign_is_deterministic_and_seed_sensitive():
    message = b"LCSAY update"
    a = ed25519.sign(message, bytes(range(32)))
    assert a == ed25519.sign(message, bytes(range(32)))
    assert a != ed25519.sign(message, bytes(range(1, 33)))
    with pytest.raises(ValueError):
        ed25519.sign(message, b"short")
    with pytest.raises(ValueError):
        ed25519.public_key(b"short")
