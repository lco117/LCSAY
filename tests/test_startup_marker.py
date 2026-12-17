"""启动记录条：上一次没启动成功要留下痕迹，正常退出和冒烟测试不能误报。"""

from __future__ import annotations

import json

import pytest

from lcsay import startup_marker


@pytest.fixture
def marker(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(startup_marker, "_began", False)
    monkeypatch.setattr(startup_marker, "_previous_failure", None)
    return startup_marker


def test_first_ever_start_is_not_a_failure(marker):
    assert marker.begin("1.6.2") is None
    assert marker.previous_failure() is None


def test_start_that_never_finished_is_reported_next_time(marker):
    marker.begin("1.6.1")                            # 崩了：没有 mark_ok
    failed = marker.begin("1.6.2")
    assert failed is not None and failed["version"] == "1.6.1"
    assert marker.previous_failure() == failed


def test_start_that_finished_is_not_reported(marker):
    marker.begin("1.6.1")
    marker.mark_ok("1.6.1")
    assert marker.begin("1.6.1") is None


def test_smoke_run_without_begin_never_writes_the_marker(marker):
    marker.mark_ok("1.6.2")                          # 冒烟测试没调用 begin
    assert not marker.marker_path().exists()


def test_has_started_ok_needs_the_same_version(marker):
    marker.begin("1.6.2")
    marker.mark_ok("1.6.2")
    assert marker.has_started_ok("1.6.2") and not marker.has_started_ok("1.6.3")


def test_unreadable_marker_is_treated_as_no_record(marker):
    marker.marker_path().write_text("{not json", encoding="utf-8")
    assert marker.begin("1.6.2") is None
    assert json.loads(marker.marker_path().read_text(encoding="utf-8"))["state"] == "starting"
