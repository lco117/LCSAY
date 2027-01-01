"""依赖锁文件的守门测试：requirements*.txt 与 requirements-lock.txt 不许漂移。

CI 只装 lock（`pip install --require-hashes`），所以「改了 requirements-dev.txt 但
忘了重新生成 lock」的后果是：本地跑得好好的，CI 装的还是旧版本 —— 看起来像「改了
没生效」。这里把这件事变成一条测试失败。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements-lock.txt"
REQUIREMENT_FILES = (ROOT / "requirements.txt", ROOT / "requirements-dev.txt")

#: lock 里每行以 ` \` 续行，名字与版本之间是 `==`。不用正则：Windows 上的
#: 反斜杠在源码里写起来太容易踩坑。
_BACKSLASH = chr(92)


def _norm(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def _pin(line: str) -> tuple[str, str] | None:
    """解析一行 `name==version`；不是约束行就返回 None。"""
    line = line.split("#", 1)[0].split(";", 1)[0].strip()      # 分号后面是「只在某系统上装」
    if not line or line.startswith("-") or line.startswith('"'):
        return None
    name, sep, rest = line.partition("==")
    if not sep or not name or " " in name or "=" in rest:
        return None
    fields = rest.split()
    if not fields:
        return None
    version = fields[0].rstrip(_BACKSLASH).strip()
    if not version:
        return None
    return name, version


def _parse(text: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in text.splitlines():
        pin = _pin(line)
        if pin:
            pins[_norm(pin[0])] = pin[1]
    return pins


def test_lock_has_every_requirement():
    lock = _parse(LOCK.read_text(encoding="utf-8"))
    assert lock, "requirements-lock.txt 里没有解析到任何固定版本"
    for path in REQUIREMENT_FILES:
        for name, version in _parse(path.read_text(encoding="utf-8")).items():
            assert name in lock, f"{name} 不在 lock 里：重跑 scripts/gen_requirements_lock.ps1"
            assert lock[name] == version, (
                f"{name} 版本漂移：{path.name} 是 {version}，lock 是 {lock[name]}")


def test_lock_is_fully_hashed_and_fully_pinned():
    """--require-hashes 的硬要求：每个包都写 `==`，且每个包都带至少一个 sha256。"""
    lines = [line.strip() for line in LOCK.read_text(encoding="utf-8").splitlines()]
    pins = [line for line in lines if _pin(line)]
    hashes = [line for line in lines if line.startswith("--hash=sha256:")]
    assert pins, "lock 里没有任何 == 约束"
    assert len(hashes) >= len(pins), f"{len(hashes)} 个 hash 少于 {len(pins)} 个包"
    for line in lines:
        if not line or line.startswith("#") or line.startswith("--hash"):
            continue
        assert _pin(line), f"lock 里有非 == 约束（--require-hashes 会拒绝）：{line}"
