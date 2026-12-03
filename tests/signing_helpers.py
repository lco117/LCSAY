"""测试用签名钥匙：复用 scripts/lcsay_signing.py（签名端代码不进发布包）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from lcsay_signing import sign_payload, trusted_entry

__all__ = ["SECRET", "SECRET_2", "sign_payload", "trusted_entry"]

SECRET = bytes(range(64)).hex()
SECRET_2 = bytes(range(64, 128)).hex()
