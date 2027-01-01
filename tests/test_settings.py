from __future__ import annotations

import json

from lcsay.settings import ENGINE_PRESETS, HOTWORD_MAX, Settings, parse_hotwords


def test_defaults_are_usable():
    s = Settings()
    assert s.engine in ENGINE_PRESETS
    assert s.bili_mode is True
    assert s.target_lang == "ja"
    assert s.device is None


def test_roundtrip_save_load(tmp_path):
    path = tmp_path / "config.json"
    s = Settings()
    s.target_lang = "en"
    s.mic_device = 3
    s.live_caption = False
    s.concurrency = 3
    s.save(path)
    back = Settings.load(path)
    assert back.target_lang == "en"
    assert back.mic_device == 3
    assert back.live_caption is False
    assert back.concurrency == 3


def test_caption_silence_default_and_clamp():
    assert Settings().caption_min_silence_ms == 500
    s = Settings()
    s.caption_min_silence_ms = 50
    s.normalize()
    assert s.caption_min_silence_ms == 200
    s.caption_min_silence_ms = 99999
    s.normalize()
    assert s.caption_min_silence_ms == 2000


def test_caption_window_default_and_clamp():
    assert Settings().caption_window_s == 10.0
    s = Settings()
    s.caption_window_s = 1
    s.normalize()
    assert s.caption_window_s == 2.0
    s.caption_window_s = 999
    s.normalize()
    assert s.caption_window_s == 30.0


def test_caption_silence_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    s = Settings()
    s.caption_min_silence_ms = 750
    s.save(path)
    assert Settings.load(path).caption_min_silence_ms == 750


def test_unknown_and_bad_values_fall_back(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "unknown_key": 1,
        "target_lang": "klingon",
        "concurrency": 99,
        "live_caption": "true",
        "min_interval_s": "abc",
    }), encoding="utf-8")
    s = Settings.load(path)
    assert s.target_lang == "ja"
    assert s.concurrency == 4
    assert s.live_caption is True
    assert s.min_interval_s == 1.0 or s.min_interval_s >= 0.5


def test_apply_engine_preset_switches_endpoint():
    s = Settings()
    s.apply_engine_preset("openai")
    assert s.engine == "openai"
    assert s.bili_mode is False
    assert "127.0.0.1" in s.base_url
    s.apply_engine_preset("index")
    assert s.bili_mode is True
    assert "bilibili" in s.base_url


def test_broken_json_uses_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ not json", encoding="utf-8")
    assert Settings.load(path).target_lang == "ja"


def test_parse_hotwords_splits_and_dedupes():
    raw = "小绫\n绫波、桐谷和人,  , VR Chat;VRChat；小绫"
    assert parse_hotwords(raw) == ["小绫", "绫波", "桐谷和人", "VR Chat", "VRChat"]


def test_parse_hotwords_caps_count_and_length():
    many = "\n".join(f"t{i}" for i in range(HOTWORD_MAX + 80))
    assert len(parse_hotwords(many)) == HOTWORD_MAX
    # 单条太长的是句子不是名词，丢掉
    assert parse_hotwords("x" * 60 + "\n小绫") == ["小绫"]
    assert parse_hotwords("") == []
    assert parse_hotwords(None) == []


def test_hotword_fields_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    s = Settings()
    s.hotword_enabled = False
    s.hotwords = "小绫\n绫波"
    s.save(path)
    back = Settings.load(path)
    assert back.hotword_enabled is False
    assert back.hotwords == "小绫\n绫波"


def test_unparsable_secret_is_masked_in_log(caplog, monkeypatch):
    """手工改坏的 config.json 不该把明文密钥写进日志。

    SECRET_FIELDS 目前都是 str，正常走不到「无法解析」这条分支；但只要有人把
    config.json 改坏、或者以后把某个密钥字段改成非 str，明文就会顺着日志泄出去。
    """
    import logging

    from lcsay import settings as settings_mod

    real_coerce = settings_mod._coerce

    def fake_coerce(obj, key, value):
        if key in settings_mod.SECRET_FIELDS:
            raise ValueError("这个值解析不了")
        return real_coerce(obj, key, value)

    monkeypatch.setattr(settings_mod, "_coerce", fake_coerce)
    with caplog.at_level(logging.INFO, logger="settings"):
        loaded = Settings.from_dict({"api_key": "sk-plaintext-should-not-leak"})

    assert "sk-plaintext-should-not-leak" not in caplog.text
    assert "api_key" in caplog.text
    assert "***" in caplog.text
    # 解析失败 → 保留默认值（引擎预置 key），不是那个坏值
    assert loaded.api_key == Settings().api_key


def test_unparsable_normal_field_still_logs_value(caplog):
    """非密钥字段照旧打印原值（排查配置问题时需要看到它）。"""
    import logging

    with caplog.at_level(logging.INFO, logger="settings"):
        Settings.from_dict({"concurrency": "abc"})
    assert "concurrency" in caplog.text
    assert "abc" in caplog.text
    assert "***" not in caplog.text


def test_pin_style_settings_normalize():
    """窗口显示配置：越界值一律拉回可用范围，坏配置不能让窗口开不出来。"""
    s = Settings.from_dict({
        "config_version": 2,
        "speaker_pin_font_size": 99,
        "speaker_pin_line_height": 1,
        "speaker_pin_opacity": 9,
        "speaker_pin_history_limit": -5,
        "speaker_pin_theme": "紫",
        "speaker_pin_width": 10,
        "speaker_pin_height": 9000,
    })
    assert s.speaker_pin_font_size == 32
    assert s.speaker_pin_line_height >= s.speaker_pin_font_size + 4
    assert s.speaker_pin_opacity == 1.0
    assert s.speaker_pin_history_limit == 0
    assert s.speaker_pin_theme == "auto"
    assert s.speaker_pin_width == 280
    assert s.speaker_pin_height == 4000


def test_pin_style_settings_round_trip():
    s = Settings()
    s.speaker_pin_font_size = 15
    s.speaker_pin_width = 700
    s.speaker_pin_height = 330
    s.speaker_pin_show_time = False
    again = Settings.from_dict(s.to_storage_dict())
    assert again.speaker_pin_font_size == 15
    assert (again.speaker_pin_width, again.speaker_pin_height) == (700, 330)
    assert again.speaker_pin_show_time is False


def test_old_pin_height_is_recomputed_once():
    """版本 1 的高度是按 22 px/行写死的，升级后要清成 0 让窗口按字体重新量。"""
    s = Settings.from_dict({"config_version": 1, "speaker_pin_height": 260,
                            "speaker_pin_width": 640})
    assert s.speaker_pin_height == 0        # 0 = 按当前字体算十行
    assert s.speaker_pin_width == 640       # 宽度是用户拖出来的，不动
    assert s.config_version == 16            # 一路补到当前版本
    assert s.speaker_id_enabled is False


def test_new_settings_do_not_migrate_again():
    s = Settings()
    s.speaker_pin_height = 330              # 用户拖出来的高度
    again = Settings.from_dict(s.to_storage_dict())
    assert again.speaker_pin_height == 330  # 版本 2 不再被清掉


def test_untouched_pin_font_follows_new_default():
    """版本 3：还停在旧默认 11/22 的跟一次新默认 13/26，改过的不动。"""
    old = Settings.from_dict({"config_version": 2, "speaker_pin_font_size": 11,
                              "speaker_pin_line_height": 22, "speaker_pin_height": 300})
    assert (old.speaker_pin_font_size, old.speaker_pin_line_height) == (13, 26)
    assert old.speaker_pin_height == 0      # 按新字号重新量十行
    mine = Settings.from_dict({"config_version": 2, "speaker_pin_font_size": 15,
                               "speaker_pin_line_height": 22, "speaker_pin_height": 300})
    assert mine.speaker_pin_font_size == 15 and mine.speaker_pin_height == 300
    assert mine.config_version == 16


def test_bubble_pace_follows_new_defaults_unless_changed():
    s = Settings()
    assert (s.batch_sentences, s.min_interval_s, s.page_hold_s) == (2, 1.5, 3.5)
    old = Settings.from_dict({"config_version": 15, "batch_sentences": 3,
                              "min_interval_s": 3.0, "page_hold_s": 5.0})
    assert (old.batch_sentences, old.min_interval_s, old.page_hold_s) == (2, 1.5, 3.5)
    mine = Settings.from_dict({"config_version": 15, "batch_sentences": 4,
                               "min_interval_s": 2.0, "page_hold_s": 8.0})
    assert (mine.batch_sentences, mine.min_interval_s, mine.page_hold_s) == (4, 2.0, 8.0)
    again = Settings.from_dict({"config_version": 16, "batch_sentences": 3})
    assert again.batch_sentences == 3               # 换过之后自己调回去的，不再动


def test_hotwords_off_by_default_and_migrated():
    assert Settings().hotword_enabled is False
    empty = Settings.from_dict({"config_version": 3, "hotword_enabled": True, "hotwords": " "})
    assert empty.hotword_enabled is False and empty.config_version == 16
    used = Settings.from_dict({"config_version": 3, "hotword_enabled": True, "hotwords": "小绫"})
    assert used.hotword_enabled is True
    # 版本 4 之后用户自己打开的照办，哪怕表还是空的
    on = Settings.from_dict({"config_version": 4, "hotword_enabled": True})
    assert on.hotword_enabled is True


def test_ocr_off_by_default():
    assert Settings().ocr_enabled is False


def test_installer_no_stats_marker_applies_once_on_fresh_install(tmp_path, monkeypatch):
    # 安装向导取消勾选「匿名使用统计」→ 全新安装时留标记，首次读配置关统计并删标记
    monkeypatch.setattr("lcsay.settings.config_path", lambda: tmp_path / "config.json")
    marker = tmp_path / "install-no-stats"
    marker.write_text("1")
    assert Settings.load().usage_stats is False
    assert not marker.exists()
    assert Settings.load().usage_stats is True      # 标记只用一次


def test_installer_marker_ignored_when_config_exists(tmp_path, monkeypatch):
    monkeypatch.setattr("lcsay.settings.config_path", lambda: tmp_path / "config.json")
    Settings().save()
    (tmp_path / "install-no-stats").write_text("1")
    assert Settings.load().usage_stats is True


def test_non_finite_numbers_in_config_do_not_stop_startup():
    """config.json 里的 1e999 / Infinity 读进来是 inf，转整数会抛 OverflowError。"""
    huge = float("inf")
    loaded = Settings.from_dict({"config_version": huge, "osc_port": huge, "page_max": huge,
                                 "history_col_widths": [huge, float("nan"), 80]})
    loaded.normalize()
    assert loaded.osc_port == Settings().osc_port
    assert loaded.history_col_widths == [0, 0, 80]
