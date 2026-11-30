r"""生成更新签名用的 Ed25519 密钥对（私钥离机，不进仓库）。

    python scripts/gen_update_key.py                  # 默认写到 ~/.lcsay-signing/
    python scripts/gen_update_key.py --out E:\keys   # 写 U 盘/离线介质

私钥文件 `lcsay-update.key` 只有 32 字节种子（hex 文本）：不要进仓库、不进发布包、
不放 CI 明文。丢了就只能换新 key，而换 key 意味着老版本程序验不了新签名 ——
所以 `update.py` 的 TRUSTED_KEYS 是张表，可以同时挂新旧公钥，老 key 继续能验老包。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lcsay.ed25519 import public_key  # noqa: E402


def keyid_of(public: bytes) -> str:
    return hashlib.sha256(public).hexdigest()[:8]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 Ed25519 更新签名密钥对")
    parser.add_argument("--out", default=str(Path.home() / ".lcsay-signing"),
                        help="输出目录（默认 ~/.lcsay-signing）")
    parser.add_argument("--force", action="store_true", help="覆盖已有私钥（危险）")
    args = parser.parse_args(argv)

    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    key_path = out / "lcsay-update.key"
    pub_path = out / "lcsay-update.pub"
    if key_path.exists() and not args.force:
        print(f"私钥已存在：{key_path}（要覆盖加 --force）")
        return 1

    seed = secrets.token_bytes(32)
    public = public_key(seed)
    keyid = keyid_of(public)
    key_path.write_text(seed.hex() + "\n", encoding="ascii")
    pub_path.write_text(f"{keyid}:{base64.b64encode(public).decode()}\n", encoding="ascii")
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass

    print(f"私钥：{key_path}   ← 移到离线介质，别留在构建机")
    print(f"公钥：{pub_path}")
    print(f"keyid：{keyid}")
    print("\n把这一行加进 src/lcsay/update.py 的 TRUSTED_KEYS：")
    print(f'    "{keyid}": "{base64.b64encode(public).decode()}",')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
