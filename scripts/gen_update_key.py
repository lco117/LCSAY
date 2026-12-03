r"""生成更新签名用的双密钥对（Ed25519 + ML-DSA-87；私钥离机，不进仓库）。

    python scripts/gen_update_key.py                  # 默认写到 ~/.lcsay-signing/v2/main/
    python scripts/gen_update_key.py --out E:\keys    # 写 U 盘/离线介质

私钥文件 `lcsay-update.key` 是一行 128 个十六进制字符（两个 32 字节种子）：不要进
仓库、不进发布包、不放 CI 明文。丢了就只能换新 key，而换 key 意味着老版本程序验不了
新签名 —— 所以 `update_keys.py` 的 TRUSTED_KEYS 是张表，可以同时挂新旧公钥。

本脚本**从不打印私钥**。`lcsay-update.pub` 里是可以直接贴进
`src/lcsay/update_keys.py` 的公钥片段。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lcsay_signing import DEFAULT_KEY, entry_source, new_secret, trusted_entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成更新签名密钥对（Ed25519 + ML-DSA-87）")
    parser.add_argument("--out", default=str(DEFAULT_KEY.parent),
                        help="输出目录（默认 ~/.lcsay-signing/v2/main）")
    parser.add_argument("--force", action="store_true", help="覆盖已有私钥（危险）")
    args = parser.parse_args(argv)

    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    key_path = out / "lcsay-update.key"
    pub_path = out / "lcsay-update.pub"
    if key_path.exists() and not args.force:
        print(f"私钥已存在：{key_path}（要覆盖加 --force）")
        return 1

    secret = new_secret()
    keyid, value = trusted_entry(secret)
    key_path.write_text(secret + "\n", encoding="ascii")
    pub_path.write_text(entry_source(keyid, value), encoding="ascii", newline="\n")
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass

    print(f"私钥：{key_path}   ← 移到离线介质，别留在构建机")
    print(f"公钥：{pub_path}")
    print(f"keyid：{keyid}")
    print("\n把 .pub 文件里的片段贴进 src/lcsay/update_keys.py 的 TRUSTED_KEYS。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
