"""匿名使用统计：发什么、什么时候发、关掉之后怎样。"""

from __future__ import annotations

import json

import pytest

from lcsay import request_stats, telemetry
from lcsay.settings import Settings
from lcsay.stats import Stats


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv(telemetry.URL_ENV, "https://example.invalid")
    monkeypatch.setattr(telemetry, "system_info", lambda: {"os": "Windows", "gpu": "GPU"})
    settings, stats, sent = Settings(), Stats(), []

    request_stats.drain()

    def post(_url, body, _timeout):
        sent.append(json.loads(body))
        return 204

    usage = telemetry.Telemetry(lambda: settings, lambda: stats, directory=tmp_path, post=post)
    return usage, settings, stats, sent, tmp_path


def _use(usage, stats):
    usage.sample()
    stats.record_publish("secret source", "secret target", "ja", "zh", stt_ms=100, translate_ms=50)
    usage.sample(minutes=1)


def test_first_run_reports_without_waiting(setup):
    usage, _settings, stats, sent, _ = setup
    _use(usage, stats)
    assert usage.send()
    assert "first_launch" in [e["type"] for e in sent[0]["events"]]


def test_report_carries_counts_but_no_text_keys_or_custom_endpoint(setup):
    usage, settings, stats, sent, _ = setup
    settings.engine = "openai"
    settings.base_url = "https://private.example.com/v1"
    settings.model = "private-model"
    settings.api_key = "sk-private"
    settings.hotwords = "private-word"
    usage.sample()
    request_stats.record(request_stats.describe_endpoint(settings.base_url, settings.model),
                         2, "429", ok=False)
    _use(usage, stats)
    assert usage.send()
    text = json.dumps(sent[0])
    assert "secret" not in text and "private" not in text
    day = sent[0]["days"][0]
    assert day["sentences"] == 1 and day["charsSource"] == len("secret source")
    assert day["engines"] == [{"engine": "openai", "model": "custom",
                               "endpointKind": "custom-remote", "calls": 2, "failed": 1,
                               "failedStatus": {"429": 1}, "durations": {}}]


def test_switching_off_before_anything_was_sent_stays_silent(setup):
    usage, settings, stats, sent, directory = setup
    _use(usage, stats)
    settings.usage_stats = False
    assert not usage.send() and not sent
    assert not (directory / telemetry.ID_FILE).exists()


def test_switching_off_later_sends_one_goodbye(setup):
    usage, settings, stats, sent, directory = setup
    _use(usage, stats)
    assert usage.send()
    assert (directory / telemetry.ID_FILE).exists()
    settings.usage_stats = False
    assert usage.send()
    assert [e["type"] for e in sent[-1]["events"]] == ["telemetry_disabled"]
    assert sent[-1]["days"] == [] and "gpu" not in sent[-1]
    assert not usage.send() and len(sent) == 2
    assert not (directory / telemetry.ID_FILE).exists()


def test_failed_send_keeps_the_queue(setup):
    usage, _settings, _stats, _sent, _ = setup
    usage.set_source("github")
    usage.set_source("friend")

    def offline(*_args):
        raise OSError("offline")

    good, usage._post = usage._post, offline
    assert not usage.send()
    usage._post = good
    assert usage.send()
    assert [e.get("answer") for e in _sent[-1]["events"] if e["type"] == "source"] == ["friend"]


def test_source_runs_and_dev_builds_do_not_report(tmp_path, monkeypatch):
    monkeypatch.delenv(telemetry.URL_ENV, raising=False)
    usage = telemetry.Telemetry(Settings, Stats, directory=tmp_path)
    usage.event("first_launch")
    usage.start()
    assert not usage.active and not usage.send() and not list(tmp_path.iterdir())


def test_opting_out_of_our_site_also_opts_out(monkeypatch):
    monkeypatch.delenv(telemetry.URL_ENV, raising=False)
    monkeypatch.setattr(telemetry, "is_frozen", lambda: True)
    settings = Settings()
    assert telemetry.Telemetry(lambda: settings, Stats).url() == "https://lcsay.lamacoco.live"
    settings.update_home = "none"
    assert telemetry.Telemetry(lambda: settings, Stats).url() == ""


def test_components_list_speaker_id_and_vr_only_when_on():
    settings = Settings()
    off = telemetry.describe_settings(settings)["components"]
    assert "speaker_id" not in off and "vr" not in off
    settings.speaker_id_enabled = settings.vr_enabled = True
    on = telemetry.describe_settings(settings)["components"]
    assert "speaker_id" in on and "vr" in on


def test_crash_fields_name_only_our_own_frames():
    try:
        telemetry.describe_settings(None)
    except AttributeError as exc:
        fields = telemetry.crash_fields(exc)
    assert fields["error"] == "AttributeError"
    assert fields["frames"] and all(f.startswith("lcsay/telemetry.py:") for f in fields["frames"])


class _Response:
    def __init__(self, status):
        self.status_code, self.text = status, "x"

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}]}


@pytest.mark.parametrize(("status", "failed"), [(200, {}), (503, {"503": 1})])
def test_translator_counts_status_and_duration(monkeypatch, status, failed):
    from lcsay.translator import LLMTranslator, TranslatorConfig

    request_stats.drain()
    translator = LLMTranslator(TranslatorConfig(base_url="https://private.example.com/v1",
                                                model="private-model"))
    monkeypatch.setattr(translator._http, "post", lambda *_a, **_k: _Response(status))
    try:
        translator._create({})
    except Exception:  # noqa: BLE001
        assert failed
    [row] = request_stats.drain()
    assert row["calls"] == 1 and row["failedStatus"] == failed
    assert row["durations"] == ({} if failed else {"0.5s": 1})
    assert "private" not in json.dumps(row)


def test_duration_buckets():
    assert [request_stats.bucket(s) for s in (0.2, 0.9, 4, 60)] == ["0.5s", "1s", "5s", "more"]


def test_unreadable_state_file_does_not_mint_a_new_id(setup, monkeypatch):
    usage, _settings, stats, sent, directory = setup
    _use(usage, stats)
    assert usage.send()
    saved = (directory / telemetry.STATE_FILE).read_bytes()
    real = type(directory).read_text

    def locked(path, *args, **kwargs):
        if path.name == telemetry.STATE_FILE:
            raise PermissionError("in use")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(type(directory), "read_text", locked)
    again = telemetry.Telemetry(usage._settings, usage._stats, directory=directory,
                                post=usage._post)
    _use(again, stats)
    assert not again.send() and len(sent) == 1
    assert (directory / telemetry.STATE_FILE).read_bytes() == saved


def test_push_sends_the_event_right_away(setup):
    """启动失败、更新开始这类事不能等半小时：push 记下就发，发不出去也留在队列里。"""
    import time

    usage, _settings, _stats, sent, _ = setup
    usage.push("update_start", ver="1.6.3", where="restart", **{"from": "1.6.2"})
    for _ in range(100):                               # 发送在后台线程里
        if sent:
            break
        time.sleep(0.05)
    event = next(e for e in sent[0]["events"] if e["type"] == "update_start")
    assert event["ver"] == "1.6.3" and event["from"] == "1.6.2" and event["where"] == "restart"


def test_push_failure_keeps_the_event_queued(setup):
    usage, _settings, _stats, _sent, _ = setup

    def broken(_url, _body, _timeout):
        raise OSError("offline")

    import time

    usage._post = broken
    usage.push("startup_failed", ver="1.6.1")
    time.sleep(0.5)                                    # 让后台那次失败的发送跑完
    queued = [e["type"] for e in usage._load()["queue"]]
    assert "startup_failed" in queued
