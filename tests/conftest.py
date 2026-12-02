"""测试夹具：把 src 加进 sys.path（未安装包时也能跑），并提供假翻译器。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# Qt 测试不弹真窗口（CI 也没有显示器）
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


class FakeTranslator:
    """可控翻译器：按 dict 查表返回，命中失败模式时返回 None。"""

    def __init__(self, table: dict[str, str] | None = None, delay: float = 0.0) -> None:
        self.table = table or {}
        self.delay = delay
        self.calls: list[tuple[list[str], str]] = []
        self.last_window_reason = ""
        self.reconnects = 0
        self.last_latency = 0.0

    def warmup(self, timeout: float = 5.0) -> float:
        return 0.0

    def close(self) -> None:
        return None

    def translate_window(self, ctx: list[str], sentence: str):
        self.calls.append((list(ctx), sentence))
        if self.delay:
            import time

            time.sleep(self.delay)
        mapped = self.table.get(sentence)
        if mapped is None:
            self.last_window_reason = ""
            return (sentence, f"JA:{sentence}")
        if mapped == "":
            self.last_window_reason = "bad"
            return None
        if mapped == "__echo__":
            self.last_window_reason = "echo"
            return None
        self.last_window_reason = ""
        return (sentence, mapped)

    def translate_batch(self, sentences):
        self.calls.append(([], list(sentences)))
        return [(s, self.table.get(s, f"JA:{s}")) for s in sentences]


@pytest.fixture
def fake_translator():
    return FakeTranslator()


@pytest.fixture
def settings():
    from lcsay.settings import Settings

    return Settings()


@pytest.fixture
def incr_settings():
    """逐句同传需要的最小配置集合。"""
    return SimpleNamespace(
        concurrency=2,
        context_sentences=1,
        batch_sentences=3,
        merge_below_chars=90,
        chunk_limit=140,
        page_max=10,
        page_dwell_s=5.0,
        show_source=True,
        separator="nl",
        min_interval_s=0.05,
    )


@pytest.fixture
def wav_path():
    path = ROOT / "tests" / "assets" / "zh_test.wav"
    return path if path.is_file() else None


@pytest.fixture(scope="session")
def tk_root():
    """整个测试会话只建一个 Tk 根。

    反复 `Tk()` / `destroy()` 在 Windows 上会失败（第二个解释器起不来，
    表现为"没有可用的 Tk 显示"），所以所有用到 Tk 的测试共用这一个。
    不限制最小尺寸，各用例自己按需要设。
    """
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("没有可用的 Tk 显示")
    try:
        root.minsize(1, 1)
        root.geometry("1000x760+120+100")
        root.update()
    except Exception:  # noqa: BLE001
        pass
    yield root
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
