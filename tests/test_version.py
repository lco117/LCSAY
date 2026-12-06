"""版本号只有一个来源：src/lcsay/__init__.py。"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import lcsay

ROOT = Path(__file__).resolve().parents[1]


def test_pyproject_reads_version_dynamically():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in cfg["project"], "pyproject 不要再写死 version"
    assert "version" in cfg["project"]["dynamic"]
    assert cfg["tool"]["hatch"]["version"]["path"] == "src/lcsay/__init__.py"


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", lcsay.__version__)


def test_changelog_top_section_matches_version():
    """最上面一节要么是「未发布」草稿，要么就是当前版本——防止发版忘了写日志。"""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    top = re.search(r"(?m)^## (.+)$", text)
    assert top is not None
    title = top.group(1).strip()
    assert title.startswith("未发布") or title.split()[0] == lcsay.__version__, title


def test_build_scripts_read_init_py():
    for name in ("build_release.ps1", "build_portable.ps1"):
        body = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "__init__.py" in body and "pyproject.toml" not in body, name
