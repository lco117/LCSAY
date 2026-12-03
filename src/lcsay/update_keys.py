"""内置的更新签名公钥（只有公钥；私钥在离机介质上）。

keyid → (Ed25519 公钥, ML-DSA-87 公钥)，均为 base64。keyid = sha256(两把公钥)[:4].hex()。
更新包要两个签名都验过才会安装。用 `scripts/gen_update_key.py` 生成，
`scripts/sign_release.py` 出包时签。

换钥匙时，**已经随正式版发布过的旧公钥别删**：老版本程序只认它编进去的那批。
"""

from __future__ import annotations

TRUSTED_KEYS: dict[str, tuple[str, str]] = {
    # 主钥匙：日常发版签名
    "7d4fbbed": (
        "11L4MKkXdCshalYYoUi5KAtO538sr9AXqBjGmxF/1bo=",
        (
            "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"
            "8lvBAjugXaBZhkvJ+FE9rQj+QBYce0HIOoUX"
        ),
    ),
    # 备用钥匙：私钥离线保管，只在主钥匙出事时用来签发并吊销主钥匙（docs/RELEASE.md）
    "9c1e56d3": (
        "kYjCxsmRZ+vh2+jqx0TWS9Z66a80OcTMltIs4dXApPE=",
        (
            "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"
            "jhW1Gqh2VqaHTydFNCiQWRoagZy0+mmoIN2x"
        ),
    ),
}
