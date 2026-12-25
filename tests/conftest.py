"""测试夹具：把 src 加进 sys.path（未安装包时也能跑），并提供假翻译器。"""

from __future__ import annotations

import gc
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

# 整个测试进程的数据目录一律换成临时目录（无条件覆盖外面带进来的值）：
# 单个用例的 monkeypatch 撤销后，它排队的延迟存盘仍可能触发，不能落到用户的真实配置上
os.environ["LCSAY_HOME"] = tempfile.mkdtemp(prefix="lcsay-test-home-")
# Qt 测试不弹真窗口（CI 也没有显示器）
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 离屏平台默认一个字体都看不到，版面宽度就量不准；程序用的是系统字体，指过去
if os.name == "nt":
    os.environ.setdefault("QT_QPA_FONTDIR",
                          os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"))

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture(autouse=True)
def _plain_bubble_rules():
    """气泡排版的开关是全局的：引擎用例设过的，别带进下一个用例。"""
    _reset_bubble_rules()          # 用例开始前也复位：上一个引擎收尾时还可能设过一次
    yield
    _reset_bubble_rules()


def _reset_bubble_rules() -> None:
    chunking = sys.modules.get("lcsay.chunking")
    if chunking is not None:
        chunking.set_keep_same(False)
        chunking.set_template("")
        chunking.set_extras({})


class FakeTranslator:
    """可控翻译器：按 dict 查表返回，命中失败模式时返回 None。"""

    def __init__(self, table: dict[str, str] | None = None, delay: float = 0.0) -> None:
        self.table = table or {}
        self.delay = delay
        self.calls: list = []
        self.last_window_reason = ""
        self.reconnects = 0
        self.last_latency = 0.0

    def warmup(self, timeout: float = 5.0) -> float:
        return 0.0

    def close(self) -> None:
        return None

    def translate_window(self, sentence: str):
        self.calls.append(sentence)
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
        self.calls.append(list(sentences))
        return [(s, self.table.get(s, f"JA:{s}")) for s in sentences]


@pytest.fixture(autouse=True)
def _no_real_vrchat_log(monkeypatch, tmp_path_factory):
    """界面会盯着 VRChat 的日志：别让用例的结果取决于这台机器开没开 VRChat。"""
    from lcsay import vrchat_log

    folder = tmp_path_factory.mktemp("vrchat")
    monkeypatch.setattr(vrchat_log, "log_dir", lambda: folder)


@pytest.fixture(autouse=True)
def _no_backup_engines(monkeypatch):
    """默认引擎在用例里「失败」时别真去连备用接口；要测切换的用例自己换回来。"""
    from lcsay import mt_fallback

    monkeypatch.setattr(mt_fallback, "ORDER", ())
    mt_fallback.BREAKER.reset()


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
        batch_sentences=3,
        merge_below_chars=90,
        chunk_limit=140,
        page_max=10,
        page_hold_s=5.0,
        show_source=True,
        separator="nl",
        min_interval_s=0.05,
    )


@pytest.fixture
def wav_path():
    path = ROOT / "tests" / "assets" / "zh_test.wav"
    return path if path.is_file() else None


@pytest.fixture(autouse=True)
def _isolated_history(monkeypatch, tmp_path_factory):
    """会话记录默认是开的：测试里跑到引擎时绝不能写进用户真实的数据目录。"""
    from lcsay import history_store, journal

    def sandbox():
        return tmp_path_factory.getbasetemp() / "history-sandbox"

    monkeypatch.setattr(history_store, "history_dir", sandbox)
    monkeypatch.setattr(journal, "history_dir", sandbox)
    monkeypatch.setattr(journal, "WRITE_WAIT_S", 10.0)      # CI 的硬盘慢：写完再往下断言


@pytest.fixture(autouse=True)
def _no_model_download(monkeypatch):
    """开着说话人识别会自己下模型：测试里一律不许联网。"""
    from lcsay import speaker_models, turn_end

    def refuse(*_args, **_kwargs):
        raise OSError("测试里不联网")

    monkeypatch.setattr(speaker_models, "download_file", refuse)
    monkeypatch.setattr(turn_end, "download_file", refuse)


@pytest.fixture(autouse=True)
def _no_device_scan(request, monkeypatch):
    """界面测试不扫真声卡：结果随机器变，后台线程也会拖到用例之外。"""
    if "qtbot" in request.fixturenames:
        monkeypatch.setattr("lcsay.ui.widgets.speaker_device._probe", lambda: ("", []))


@pytest.fixture(autouse=True)
def _collect_qt_garbage(request):
    """界面测试留下的引用环要在主线程回收。

    不然下一次 gc 可能发生在某个测试的工作线程上，Qt 对象在那里被析构会直接段错误。
    """
    yield
    if "qtbot" in request.fixturenames:
        gc.collect()
