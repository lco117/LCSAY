"""新增通道/门限/本地模型/OCR 设置项的默认值与边界。"""
from __future__ import annotations

from lcsay.settings import LANG_FOLLOW, LOCAL_QUANTS, Settings


def test_channel_defaults():
    s = Settings()
    assert s.speaker_enabled is False
    assert s.speaker_hotkey == "shift+alt+r"
    assert s.speaker_source_lang == "auto"
    assert s.speaker_target_lang == "zh"
    assert s.speaker_pin is True
    assert s.speaker_device is None
    # 系统声音通道不加门限，门限字段只服务麦克风
    assert s.mic_gate_enabled is False
    assert s.mic_gate_dbfs == -38.0
    assert s.mic_gate_hyst_db == 6.0
    assert s.mic_gate_min_ms == 200
    assert s.mic_gate_ratio == 0.3


def test_local_model_defaults_are_off():
    s = Settings()
    assert s.mt_local_enabled is False          # 默认不加载、不下载
    assert s.mt_local_quant == "standard"
    assert s.mt_local_quant_info["bytes"] == 1_312_164_352
    assert s.mt_local_runtime == ""
    assert set(LOCAL_QUANTS) == {"small", "standard", "high"}


def test_ocr_region_not_remembered_by_default():
    s = Settings()
    assert s.ocr_region == ""                   # 不记忆：每次启动重新框
    assert s.ocr_box is None
    s.ocr_region = "10,20,300,80"
    assert s.ocr_box == (10, 20, 300, 80)
    s.ocr_region = "10，20，300，80"              # 全角逗号也认
    assert s.ocr_box == (10, 20, 300, 80)
    s.ocr_region = "300,80,10,20"               # 反向框选视为无效
    assert s.ocr_box is None
    s.ocr_region = "1,2,3"
    assert s.ocr_box is None
    s.ocr_region = "a,b,c,d"
    assert s.ocr_box is None


def test_first_run_languages_follow_ui_once():
    s = Settings()
    assert s.apply_first_run_languages("zh") is True
    assert (s.source_lang, s.target_lang) == LANG_FOLLOW["zh"]
    assert s.speaker_source_lang == "auto"
    assert s.speaker_target_lang == "zh"
    assert s.ocr_target_lang == "zh"
    assert s.langs_init is True

    # 第二次（包括进向导、改界面语言）不再覆盖
    s.source_lang, s.target_lang = "ko", "ja"
    assert s.apply_first_run_languages("en") is False
    assert (s.source_lang, s.target_lang) == ("ko", "ja")


def test_first_run_languages_unknown_code_falls_back():
    s = Settings()
    s.apply_first_run_languages("xx")
    assert (s.source_lang, s.target_lang) == LANG_FOLLOW["en"]
    assert s.speaker_target_lang == "zh"        # 未知界面语言不动目标语言


def test_new_fields_survive_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    s = Settings()
    s.speaker_enabled = True
    s.speaker_device_name = "CABLE Output"
    s.speaker_device_index = 52
    s.speaker_pin_x = 320
    s.mt_local_quant = "high"
    s.ocr_enabled = True
    s.ocr_region = "100,100,900,500"
    s.langs_init = True
    s.save(path)

    back = Settings.load(path)
    assert back.speaker_enabled is True
    assert back.speaker_device_name == "CABLE Output"
    assert back.speaker_device == 52
    assert back.speaker_pin_x == 320
    assert back.mt_local_quant == "high"
    assert back.ocr_enabled is True
    assert back.ocr_box == (100, 100, 900, 500)
    assert back.langs_init is True


def test_normalize_clamps_new_numbers():
    s = Settings()
    s.mic_gate_dbfs = -120
    s.mic_gate_hyst_db = 99
    s.mic_gate_min_ms = -5
    s.mic_gate_ratio = 2.5
    s.mt_local_port = 1
    s.mt_local_ctx = 1
    s.ocr_interval_ms = 0
    s.ocr_change_ratio = -1
    s.ocr_stable_frames = 0
    s.mt_local_quant = "ultra"
    s.speaker_target_lang = "klingon"
    s.normalize()
    assert s.mic_gate_dbfs == -60.0
    assert s.mic_gate_hyst_db == 20.0
    assert s.mic_gate_min_ms == 0
    assert s.mic_gate_ratio == 1.0
    assert s.mt_local_port == 1024
    assert s.mt_local_ctx == 256
    assert s.ocr_interval_ms == 50
    assert s.ocr_change_ratio == 0.0
    assert s.ocr_stable_frames == 1
    assert s.mt_local_quant == "standard"
    assert s.speaker_target_lang == "zh"
