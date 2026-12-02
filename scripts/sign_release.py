r"""给发布产物签名：SHA256SUMS.txt → SHA256SUMS.txt.sig（Ed25519，离机私钥）。

    python scripts/sign_release.py
    python scripts/sign_release.py --sums dist/SHA256SUMS.txt
        --key ~/.lcsay-signing/lcsay-update.key
    set LCSAY_SIGNING_KEY=<hex seed>          # CI：从 secret 注入，不落盘

签名文件是纯文本，三行：

    lcsay-ed25519-v1
    keyid:0f805c0f
    sig:<base64(64 字节)>

SHA256SUMS.txt 必须带 `# lcsay-version: <版本>` 这一行（build_release.ps1 会写）：
它跟着校验和一起被签名，客户端据此确认「这个 zip 是这个版本的」，签名缺它就拒签。

被签的字节就是 SHA256SUMS.txt 的原始字节，不做换行归一化 —— 所以出包脚本拼这个
文件时不要中途再改写它（build_release.ps1 用 WriteAllText 一次写死，正好）。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lcsay.ed25519 import public_key, sign, verify
from lcsay.update import UpdateError, verify_sums_signature

FORMAT = "lcsay-ed25519-v1"
VERSION_LINE = "# lcsay-version:"    # 与 lcsay.update.VERSION_LINE 保持一致


def load_seed(path: str | None) -> bytes:
    raw = (os.environ.get("LCSAY_SIGNING_KEY") or "").strip()
    if raw:
        return bytes.fromhex(raw)
    if not path:
        raise SystemExit("没给私钥：用 --key 指定文件，或设 LCSAY_SIGNING_KEY")
    text = Path(path).expanduser().read_text(encoding="ascii").strip()
    return bytes.fromhex(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="签 SHA256SUMS.txt")
    parser.add_argument("--sums", default="dist/SHA256SUMS.txt")
    parser.add_argument("--key", default=str(Path.home() / ".lcsay-signing" / "lcsay-update.key"))
    parser.add_argument("--out", default="", help="签名输出路径（默认 同目录 .sig）")
    args = parser.parse_args(argv)

    sums = Path(args.sums)
    if not sums.is_file():
        raise SystemExit(f"找不到 {sums}")
    payload = sums.read_bytes()
    lines = payload.decode("utf-8", "replace").splitlines()
    if not any(line.strip().lower().startswith(VERSION_LINE) for line in lines):
        raise SystemExit(
            f"{sums} 里没有 `{VERSION_LINE} <版本>` 行：客户端会拒绝这个签名。"
            "用 scripts/build_release.ps1 重新生成校验和。")
    seed = load_seed(args.key)
    public = public_key(seed)
    keyid = hashlib.sha256(public).hexdigest()[:8]
    signature = sign(payload, seed)
    if not verify(payload, signature, public):
        raise SystemExit("自校验失败：签名实现有问题")

    out = Path(args.out) if args.out else sums.with_name(sums.name + ".sig")
    sig_text = f"{FORMAT}\nkeyid:{keyid}\nsig:{base64.b64encode(signature).decode()}\n"
    # 用**客户端内置公钥表**再验一遍：私钥配错（CI secret 贴错、换过 key 没更新 TRUSTED_KEYS）
    # 时，签出来的包所有客户端都会拒装，必须在发布前就拦下，而不是发出去才发现。
    try:
        verify_sums_signature(payload, sig_text)
    except UpdateError as exc:
        raise SystemExit(
            f"签名与客户端内置公钥对不上（keyid {keyid}）：{exc}\n"
            "这样发出去所有客户端都会拒装。检查私钥是不是对的那把，"
            "或把新公钥加进 src/lcsay/update.py 的 TRUSTED_KEYS（旧的别删）。") from None
    out.write_text(sig_text, encoding="ascii", newline="\n")
    print(f"已签：{out}（keyid {keyid}，{len(payload)} 字节）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
