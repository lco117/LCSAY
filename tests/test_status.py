"""首页状态点：四项判定、UDP 端口归属查询、控制器与页面。"""

from __future__ import annotations

import os
import socket
import sys

import httpx
import pytest

from lcsay import i18n
from lcsay.probes import (
    BAD,
    OK,
    WARN,
    Probe,
    asr_probe,
    check_translator,
    mic_probe,
    osc_probe,
    udp_port_owners,
)
from lcsay.settings import Settings
from lcsay.translator import LLMTranslator, TranslatorConfig, TranslatorError
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index

VRC = {10: "vrchat.exe", 20: "router.exe"}


@pytest.fixture(autouse=True)
def _chinese():
    previous = i18n.current_language()
    i18n.set_language("zh")
    yield
    i18n.set_language(previous)


@pytest.mark.parametrize(("enabled", "host", "processes", "owners", "level"), [
    (False, "127.0.0.1", VRC, {10}, BAD),
    (True, "192.168.1.9", {}, None, WARN),          # 发往一体机：查不了
    (True, "127.0.0.1", {20: "router.exe"}, {20}, BAD),
    (True, "127.0.0.1", VRC, {10}, OK),
    (True, "127.0.0.1", VRC, {20}, WARN),           # 端口在别的程序手里
    (True, "localhost", VRC, set(), WARN),
    (True, "127.0.0.1", VRC, None, WARN),
])
def test_osc_probe(enabled, host, processes, owners, level):
    assert osc_probe(enabled, host, 9000, processes, owners).level == level


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UDP 表")
@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_udp_port_owners_sees_this_process(family):
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
        port = sock.getsockname()[1]
        assert os.getpid() in (udp_port_owners(port) or set())
    assert os.getpid() not in (udp_port_owners(port) or set())


def test_asr_probe():
    assert asr_probe(True, False, "", True, "cpu").level == OK
    assert asr_probe(False, True, "", True).level == WARN
    assert asr_probe(False, False, "加载识别模型失败：x", True).level == BAD
    assert asr_probe(False, False, "", True).level == WARN
    assert asr_probe(False, False, "", False).level == BAD


def test_mic_probe():
    devices = [{"index": 1, "name": "A", "hostapi": "WASAPI", "default": True},
               {"index": 3, "name": "B", "hostapi": "WASAPI", "default": False}]
    assert mic_probe([], -1, "", "").level == BAD
    assert mic_probe(devices, -1, "", "") == Probe(OK, "系统默认设备：A")
    assert mic_probe(devices, 9, "B", "WASAPI") == Probe(OK, "B")        # 序号挪位按名称找
    assert mic_probe(devices, 3, "拔掉了", "").level == WARN
    assert mic_probe(devices, 9, "", "").level == WARN
    assert mic_probe(devices, 3, "B", "", error="打开麦克风失败：x").level == BAD


@pytest.mark.parametrize(("status", "ok"), [(200, True), (404, True), (401, False),
                                            (503, False)])
def test_llm_check_sends_no_text(status, ok):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status)

    translator = LLMTranslator(TranslatorConfig(base_url="https://example.test/v1", api_key="k"))
    translator._http.close()
    translator._http = httpx.Client(transport=httpx.MockTransport(handler))
    if ok:
        translator.check()
    else:
        with pytest.raises(TranslatorError):
            translator.check()
    assert seen[0].method == "GET" and not seen[0].content
    assert str(seen[0].url) == "https://example.test/v1/models"


def test_check_translator_reports_the_error():
    s = Settings()
    s.apply_engine_preset("deepl")                     # 没填密钥：不联网就失败
    probe = check_translator(s)
    assert probe.level == BAD and "API Key" in probe.reason


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    return context


def test_dots_follow_results_and_jump_to_pages(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show_page(page_index("home"))
    health = ctx.health
    assert health is not None and not health.started    # 没 start：不探测、不联网
    ctx.bridge.engine_event.emit("published", {"dst": "a", "translate_ms": 320})
    assert win.dots["mt"].level == OK and "320" in win.dots["mt"].toolTip()
    ctx.bridge.engine_event.emit("untranslated", {"src": "a"})
    assert win.dots["mt"].level == BAD
    assert win.dots["mt"].badge() == "异常"
    ctx.bridge.engine_event.emit("status_probe", {"osc": Probe(OK, "好")})
    assert win.dots["osc"].level == OK and win.dots["osc"].badge() == ""
    win.dots["osc"].click()
    assert win.current_page.spec.key == "output"
    win.sidebar.set_collapsed(True, animate=False)        # 折叠后标题收成细线，圆点还在
    assert win.sidebar.footer_header is not None and win.sidebar.footer_header.text() == ""
    ticked: list[bool] = []
    health.tick = lambda: ticked.append(True)             # 不在首页也照样重探
    win.show()
    win._on_state({"phase": "ready"})
    assert ticked
    win.allow_close()


def test_refresh_posts_all_probes(qtbot, ctx, monkeypatch):
    from lcsay.ui import status

    monkeypatch.setattr(status, "list_devices", lambda: [])
    monkeypatch.setattr(status, "process_table", lambda: {})
    monkeypatch.setattr(status, "udp_port_owners", lambda port: set())
    monkeypatch.setattr(status, "check_translator", lambda s: Probe(OK, "通"))
    ctx.health.start()
    qtbot.waitUntil(lambda: ctx.health.probes["mt"].level == OK
                    and ctx.health.probes["mic"].level == BAD, timeout=5000)
    assert ctx.health.probes["osc"].level == BAD
