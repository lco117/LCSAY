"""Ed25519（RFC 8032）最小实现：只做「签一个文件、验一个文件」。

为什么不用 cryptography / PyNaCl：为了一个几百字节的校验和文件加一个二进制依赖，
PyInstaller 里要多吃十几 MB，而算法本身写全也就百来行。正确性由 tests 里的
RFC 8032 §7.1 官方测试向量兜住（seed → pub/msg/sig 全等，验签通过/篡改不通过）。

私钥（seed）永远不进仓库、不进发布包：`scripts/gen_update_key.py` 生成，
`scripts/sign_release.py` 在出包时用它签 `SHA256SUMS.txt`；程序里只有公钥。
"""

from __future__ import annotations

import hashlib

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, P - 2, P) % P
_SQRT_M1 = pow(2, (P - 1) // 4, P)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _inv(x: int) -> int:
    return pow(x, P - 2, P)


def _x_recover(y: int) -> int:
    xx = (y * y - 1) * _inv(_D * y * y + 1)
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P != 0:
        x = x * _SQRT_M1 % P
    if x % 2 != 0:
        x = P - x
    return x


_BY = 4 * _inv(5) % P
_BX = _x_recover(_BY)
BASE = (_BX % P, _BY % P, 1, (_BX * _BY) % P)


def _add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = t1 * 2 * _D * t2 % P
    d = z1 * 2 * z2 % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(point, scalar: int):
    result = (0, 1, 1, 0)
    addend = point
    while scalar > 0:
        if scalar & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        scalar >>= 1
    return result


def _neg(point):
    x, y, z, t = point
    return (P - x, y, z, (-t) % P)


def _encode(point) -> bytes:
    x, y, z, _t = point
    zi = _inv(z)
    x, y = x * zi % P, y * zi % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decode(data: bytes):
    if len(data) != 32:
        raise ValueError("点必须是 32 字节")
    value = int.from_bytes(data, "little")
    y = value & ((1 << 255) - 1)
    sign = value >> 255
    if y >= P:
        raise ValueError("y 越界")
    x = _x_recover(y)
    if (x & 1) != sign:
        x = P - x
    point = (x, y, 1, x * y % P)
    if not _on_curve(point):
        raise ValueError("点不在曲线上")
    return point


def _on_curve(point) -> bool:
    x, y, z, t = point
    return ((-x * x + y * y - z * z - _D * t * t) % P == 0
            and (x * y - z * t) % P == 0)


def _clamp(digest: bytes) -> int:
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8       # 清低 3 位
    scalar |= 1 << 254             # 置次高位
    return scalar


def public_key(seed: bytes) -> bytes:
    """32 字节私钥种子 → 32 字节公钥。"""
    if len(seed) != 32:
        raise ValueError("私钥种子必须是 32 字节")
    return _encode(_mul(BASE, _clamp(_sha512(seed))))


def sign(message: bytes, seed: bytes) -> bytes:
    """返回 64 字节签名（R ‖ S）。"""
    if len(seed) != 32:
        raise ValueError("私钥种子必须是 32 字节")
    digest = _sha512(seed)
    scalar = _clamp(digest)
    public = _encode(_mul(BASE, scalar))
    r = int.from_bytes(_sha512(digest[32:] + message), "little") % L
    big_r = _encode(_mul(BASE, r))
    k = int.from_bytes(_sha512(big_r + public + message), "little") % L
    s = (r + k * scalar) % L
    return big_r + int.to_bytes(s, 32, "little")


def verify(message: bytes, signature: bytes, public: bytes) -> bool:
    """验签。任何畸形输入都返回 False，不抛。"""
    if len(signature) != 64 or len(public) != 32:
        return False
    try:
        # R 的解码只为确认签名前缀是合法点（解不出来就验不了），值本身后面用不到。
        _decode(signature[:32])
        point = _decode(public)
    except (ValueError, ZeroDivisionError):
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False
    k = int.from_bytes(_sha512(signature[:32] + public + message), "little") % L
    check = _add(_mul(BASE, s), _mul(_neg(point), k))
    return _encode(check) == signature[:32]
