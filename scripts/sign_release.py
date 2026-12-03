r"""给发布产物签名：SHA256SUMS.txt → SHA256SUMS.txt.sig（Ed25519 + ML-DSA-87，离机私钥）。

    python scripts/sign_release.py
    python scripts/sign_release.py --sums dist/SHA256SUMS.txt
        --key ~/.lcsay-signing/v2/main/lcsay-update.key
    set LCSAY_SIGNING_KEY=<128 位 hex>        # CI：从 secret 注入，不落盘

签名文件是纯文本，四行：

    lcsay-sig-v2
    keyid:<8 位十六进制>
    ed25519:<base64>
    mldsa87:<base64>

客户端要求两个签名都验过。签名端需要开发依赖 `cryptography`。

SHA256SUMS.txt 必须带 `# lcsay-version: <版本>` 这一行（build_release.ps1 会写）：
它跟着校验和一起被签名，客户端据此确认「这个 zip 是这个版本的」，签名缺它就拒签。

被签的字节就是 SHA256SUMS.txt 的原始字节，不做换行归一化 —— 所以出包脚本拼这个
文件时不要中途再改写它（build_release.ps1 用 WriteAllText 一次写死，正好）。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lcsay_signing import DEFAULT_KEY, sign_payload, trusted_entry

from lcsay.update import REVOKED_KEYS, UpdateError, verify_sums_signature

VERSION_LINE = "# lcsay-version:"    # 与 lcsay.update.VERSION_LINE 保持一致
REVOKE_LINE = "# lcsay-revoke:"      # 与 lcsay.update.REVOKE_LINE 保持一致


def load_secret(path: str | None) -> str:
    raw = (os.environ.get("LCSAY_SIGNING_KEY") or "").strip()
    if raw:
        return raw
    if not path:
        raise SystemExit("没给私钥：用 --key 指定文件，或设 LCSAY_SIGNING_KEY")
    return Path(path).expanduser().read_text(encoding="ascii").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="签 SHA256SUMS.txt")
    parser.add_argument("--sums", default="dist/SHA256SUMS.txt")
    parser.add_argument("--key", default=str(DEFAULT_KEY))
    parser.add_argument("--out", default="", help="签名输出路径（默认 同目录 .sig）")
    parser.add_argument(
        "--revoke", action="append", default=[], metavar="KEYID",
        help="在校验和里写吊销行，让客户端以后不再信任这个 keyid（可重复；也可用环境变量 "
             "LCSAY_REVOKE_KEYIDS，逗号分隔）。主钥匙泄露时：用备用钥匙签 + --revoke 主钥匙。")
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
    secret = load_secret(args.key)
    try:
        keyid, _ = trusted_entry(secret)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    revoke = [k.strip().lower() for k in
              list(args.revoke) + (os.environ.get("LCSAY_REVOKE_KEYIDS") or "").split(",")
              if k.strip()]
    for item in revoke:
        if not re.fullmatch(r"[0-9a-f]{8}", item):
            raise SystemExit(f"--revoke 要 8 位十六进制 keyid，拿到的是 {item!r}")
        if item == keyid:
            raise SystemExit(f"不能用 {keyid} 签名的同时吊销它自己（客户端会忽略这种吊销行）")
    present = {line.strip().lower() for line in lines}
    extra = [f"{REVOKE_LINE} {item}" for item in dict.fromkeys(revoke)
             if f"{REVOKE_LINE} {item}" not in present]
    if extra:
        # 吊销行要在**签名之前**写进校验和：它必须被签名覆盖，客户端才肯信
        text = payload.decode("utf-8")
        payload = (text + ("" if text.endswith("\n") else "\n") + "\n".join(extra) + "\n"
                   ).encode("utf-8")
        sums.write_bytes(payload)
        print("已写入吊销行：" + "，".join(item.split(":", 1)[1].strip() for item in extra))
    out = Path(args.out) if args.out else sums.with_name(sums.name + ".sig")
    sig_text = sign_payload(payload, secret)
    # 用**客户端内置公钥表**再验一遍：私钥配错（CI secret 贴错、换过 key 没更新 TRUSTED_KEYS）
    # 时，签出来的包所有客户端都会拒装，必须在发布前就拦下，而不是发出去才发现。
    try:
        # revoked 只取代码里写死的名单：自检看的是「一个干净的新客户端」的视角，
        # 不能被这台开发机上的本地状态影响
        verify_sums_signature(payload, sig_text, revoked=REVOKED_KEYS)
    except UpdateError as exc:
        raise SystemExit(
            f"签名与客户端内置公钥对不上（keyid {keyid}）：{exc}\n"
            "这样发出去所有客户端都会拒装。检查私钥是不是对的那把，"
            "或把新公钥加进 src/lcsay/update_keys.py 的 TRUSTED_KEYS\n"
            "（已发布过的旧公钥别删）。") from None
    out.write_text(sig_text, encoding="ascii", newline="\n")
    print(f"已签：{out}（keyid {keyid}，{len(payload)} 字节）")
    return 0


if __name__ == "__main__":
    # 控制台编码不认中文（CI 的 cp1252）时别在签完之后因为打印一句提示而失败
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
