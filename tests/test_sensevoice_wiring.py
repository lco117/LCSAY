"""SenseVoice 接进设置 / 模型状态 / 下载器 / 引擎加载：选了它就用它，不碰 Qwen3-ASR。"""

from __future__ import annotations

import time

import pytest

from lcsay import models
from lcsay import sensevoice_models as svm
from lcsay.engine import AUTO_STEP_MS, Engine, EngineError, rolling_config
from lcsay.settings import Settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return tmp_path


def _settings(**kw) -> Settings:
    s = Settings(**kw)
    s.osc_enabled = False
    return s


def test_settings_keep_sensevoice():
    s = Settings(asr_backend="sensevoice")
    s.normalize()
    assert s.asr_backend == "sensevoice"
    bad = Settings(asr_backend="whisper")
    bad.normalize()
    assert bad.asr_backend == "vulkan"



def test_new_install_defaults_to_local_qwen3_and_keeps_an_explicit_choice():
    assert Settings().asr_backend == "vulkan"
    assert Settings.from_dict({}).asr_backend == "vulkan"         # 没有配置 = 新装
    assert Settings.from_dict({"theme": "dark"}).asr_backend == "vulkan"
    assert Settings.from_dict({"asr_backend": "cpu"}).asr_backend == "cpu"
    assert Settings.from_dict({"asr_backend": "edge"}).asr_backend == "edge"

def test_caption_step_for_sensevoice_is_relaxed():
    assert AUTO_STEP_MS["sensevoice"] >= AUTO_STEP_MS["cpu"]
    assert rolling_config(Settings(), backend="sensevoice").step_ms == AUTO_STEP_MS["sensevoice"]


def test_model_status_for_sensevoice(home):
    st = models.model_status("sensevoice")
    assert st["present"] is False
    assert st["path"] == str(svm.model_dir())
    for key in ("filename", "size_label", "partial_bytes", "mirrors", "connections"):
        assert key in st
    svm.model_dir().mkdir(parents=True)
    for name, size, _sha in svm.FILES:
        (svm.model_dir() / name).write_bytes(b"x" * size)
    assert models.model_status("sensevoice")["present"] is True
    assert models.model_status()["filename"] == models.QWEN3_FILE    # 不给后端仍然是 Qwen


def test_downloader_runs_sensevoice_branch(home, monkeypatch):
    seen = {}

    def fake(progress=None, cancel=None):
        seen["called"] = True
        progress(svm.TOTAL_BYTES // 2, svm.TOTAL_BYTES)
        progress(svm.TOTAL_BYTES, svm.TOTAL_BYTES)
        return {"ok": True}

    monkeypatch.setattr(svm, "download", fake)
    events = []
    dl = models.ModelDownloader(on_progress=events.append)
    dl.start(None, backend="sensevoice")
    deadline = time.time() + 5
    while dl.running and time.time() < deadline:
        time.sleep(0.02)
    assert seen.get("called")
    assert events[-1]["phase"] == "done"
    assert events[-1]["total_bytes"] == svm.TOTAL_BYTES
    assert events[-1]["percent"] == 100.0


def test_downloader_sensevoice_error_is_reported(home, monkeypatch):
    def fake(progress=None, cancel=None):
        raise OSError("sha256 不符")

    monkeypatch.setattr(svm, "download", fake)
    events = []
    dl = models.ModelDownloader(on_progress=events.append)
    dl.start(None, backend="sensevoice")
    deadline = time.time() + 5
    while dl.running and time.time() < deadline:
        time.sleep(0.02)
    assert events[-1]["phase"] == "error" and "sha256" in events[-1]["error"]


def test_engine_loads_sensevoice_not_qwen(home, monkeypatch):
    built = {}

    class FakeSV:
        backend = "sensevoice"
        supports_vocabulary = False
        load_seconds = 0.01
        hotwords = ()

        def __init__(self, path, **_kw):
            built["path"] = path

        def warmup(self):
            return 0.0

        def close(self):
            pass

    def no_qwen(*_a, **_kw):
        raise AssertionError("选了 SenseVoice 不该构建 Qwen3-ASR")

    monkeypatch.setattr("lcsay.sensevoice.SenseVoiceASR", FakeSV)
    monkeypatch.setattr("lcsay.engine.models.build_asr", no_qwen)
    monkeypatch.setattr("lcsay.sensevoice_models.model_path", lambda: home / "sv")
    engine = Engine(lambda: _settings(asr_backend="sensevoice", hotword_enabled=True,
                                      hotwords="小绫"))
    try:
        info = engine.load(warmup=False)
        assert built["path"] == home / "sv"
        assert info["backend"] == "sensevoice"
        assert info["hotword_support"] is False
    finally:
        engine.unload()


def test_engine_reports_missing_sensevoice_model(home, monkeypatch):
    monkeypatch.setattr("lcsay.sensevoice_models.model_path", lambda: None)
    engine = Engine(lambda: _settings(asr_backend="sensevoice"))
    with pytest.raises(EngineError, match="SenseVoice"):
        engine.load()


def test_duty_cap_follows_backend():
    from lcsay.engine import AUTO_DUTY, rolling_config

    assert rolling_config(Settings(), backend="vulkan").max_duty == AUTO_DUTY["vulkan"] == 0.2
    assert rolling_config(Settings(), backend="cpu").max_duty == 0.35
    assert rolling_config(Settings(), backend="sensevoice").max_duty == 0.35


def test_unthrottled_option_restores_plain_step():
    s = Settings(caption_unthrottled=True)
    assert rolling_config(s, backend="vulkan").max_duty == 1.0
    assert rolling_config(s, backend="cpu").max_duty == 1.0
    back = Settings.from_dict(s.to_dict())
    assert back.caption_unthrottled is True
    assert Settings().caption_unthrottled is False
