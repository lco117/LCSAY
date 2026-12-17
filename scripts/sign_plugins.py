r"""打包并签名官方插件：lcsay-plugins 仓库 → dist（zip、plugins.json、plugins.json.sig）。

    python scripts/sign_plugins.py D:\_kaifa2\lcsay-plugins
    python scripts/sign_plugins.py D:\_kaifa2\lcsay-plugins --out D:\plugins-dist
        --key ~/.lcsay-signing/v2/main/lcsay-update.key
    set LCSAY_SIGNING_KEY=<128 位 hex>        # CI：从 secret 注入，不落盘

产物要一起传到 lcsay-plugins 仓库的**最新 Release**（`releases/latest/download/` 取的就是它）：
每次发布都把所有插件的 zip 全部带上，哪怕只有一个变了。

每个插件目录要有 plugin.json；tests、__pycache__、config.json 不进包。
zip 里的时间戳固定，同样的源码打出来字节相同（散列才对得上）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lcsay_signing import DEFAULT_KEY, sign_payload, trusted_entry
from sign_release import load_secret

from lcsay.plugin_store import CATALOG_FORMAT, CATALOG_NAME, SIG_NAME, StoreError, parse_catalog
from lcsay.plugins import API_VERSION, read_manifest
from lcsay.update import REVOKED_KEYS, UpdateError, verify_sums_signature

SKIP_DIRS = {"tests", "__pycache__"}
SKIP_FILES = {"config.json"}
FIXED_TIME = (2026, 1, 1, 0, 0, 0)


def pack(folder: Path, out: Path) -> bytes:
    """把一个插件目录打成 zip（plugin.json 在 zip 根），返回字节。"""
    files = sorted(p for p in folder.rglob("*")
                   if p.is_file() and not (set(p.relative_to(folder).parts[:-1]) & SKIP_DIRS)
                   and p.name not in SKIP_FILES and p.suffix != ".pyc")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(folder).as_posix(), FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    return out.read_bytes()


def build(source: Path, out: Path) -> bytes:
    out.mkdir(parents=True, exist_ok=True)
    plugins = []
    for folder in sorted(p for p in source.iterdir() if (p / "plugin.json").is_file()):
        manifest = read_manifest(folder)
        if manifest.error:
            raise SystemExit(f"{folder.name} 的 plugin.json 不合格：{manifest.error}")
        if not manifest.version:
            raise SystemExit(f"{folder.name} 没写 version")
        name = f"{manifest.id}-{manifest.version}.zip"
        data = pack(folder, out / name)
        plugins.append({"id": manifest.id, "name": manifest.name, "version": manifest.version,
                        "description": manifest.description, "api": API_VERSION,
                        **({"min_app": manifest.min_app} if manifest.min_app else {}),
                        "file": name, "sha256": hashlib.sha256(data).hexdigest(),
                        "size": len(data)})
        print(f"已打包：{name}（{len(data)} 字节）")
    if not plugins:
        raise SystemExit(f"{source} 里没有任何插件（目录里要有 plugin.json）")
    return (json.dumps({"format": CATALOG_FORMAT, "plugins": plugins}, ensure_ascii=False,
                       indent=2) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包并签名官方插件")
    parser.add_argument("source", help="官方插件仓库目录（里面一个插件一个文件夹）")
    parser.add_argument("--out", default="dist-plugins")
    parser.add_argument("--key", default=str(DEFAULT_KEY))
    args = parser.parse_args(argv)

    source, out = Path(args.source), Path(args.out)
    payload = build(source, out)
    secret = load_secret(args.key)
    try:
        keyid, _ = trusted_entry(secret)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    sig_text = sign_payload(payload, secret)
    try:                                   # 按「干净的新客户端」自检，发出去前就拦住配错的钥匙
        verify_sums_signature(payload, sig_text, revoked=REVOKED_KEYS)
        listed = parse_catalog(payload, sig_text)
    except (UpdateError, StoreError) as exc:
        raise SystemExit(f"签名与客户端内置公钥对不上（keyid {keyid}）：{exc}") from None
    (out / CATALOG_NAME).write_bytes(payload)
    (out / SIG_NAME).write_text(sig_text, encoding="ascii", newline="\n")
    print(f"已签：{out / SIG_NAME}（keyid {keyid}，{len(listed)} 个插件）")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
