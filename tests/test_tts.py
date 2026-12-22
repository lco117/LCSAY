"""朗读：选声音、混音、路由决策、顺序、停止；声卡和合成都用假的。"""

from __future__ import annotations

import time
from typing import ClassVar

import numpy as np
import pytest

from lcsay import tts_route
from lcsay.incr import IncrementalTranslator
from lcsay.settings import Settings
from lcsay.tts import TtsService, tone_present
from lcsay.tts_voices import Voice, pick_voice

VOICES = [Voice("ja1", "Haruka", "ja-JP"), Voice("ja2", "Ayumi", "ja-JP"),
          Voice("cn", "Huihui", "zh-CN"), Voice("tw", "Hanhan", "zh-TW")]
OUTPUTS = [{"index": 1, "name": "CABLE Input (VB-Audio Virtual Cable)", "default": False},
           {"index": 2, "name": "Speakers", "default": True}]
INPUTS = [{"index": 7, "name": "麦克风 (USB Audio Device)", "default": True},
          {"index": 8, "name": "CABLE Output (VB-Audio Virtual Cable)", "default": False}]


class FakeRoute:
    made: ClassVar[list[tuple]] = []

    def __init__(self, output, mic, monitor, use_monitor):
        FakeRoute.made.append((output, mic, use_monitor))
        self.mixer = tts_route.Mixer()
        self.monitoring = use_monitor
        self.closed = False

    def stalled(self, _limit):
        return False

    def close(self):
        self.closed = True


def service(settings, **kw):
    FakeRoute.made = []
    spoken: list[str] = []

    def synth(text, voice_id, rate):
        spoken.append(f"{voice_id}:{text}")
        return np.full(1600, 0.5, np.float32), 16000

    made = TtsService(lambda: settings, route_factory=FakeRoute,
                      devices=lambda kind: OUTPUTS if kind == "output" else INPUTS,
                      synth=synth, voices=lambda: VOICES, **kw)
    return made, spoken


def wait_for(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not check() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert check()


def test_pick_voice_follows_the_target_language():
    assert pick_voice(VOICES, "ja").id == "ja1"
    assert pick_voice(VOICES, "ja", "ja2").id == "ja2"
    assert pick_voice(VOICES, "zh", "ja2").id == "cn"       # 指定的声音语言对不上就不用
    assert pick_voice(VOICES, "zh-Hant").id == "tw"
    assert pick_voice(VOICES, "ru") is None


def test_mixer_adds_voice_over_mic_and_caps_the_mic_backlog():
    mixer = tts_route.Mixer()
    mixer.push_mic(np.full(480, 0.25, np.float32))
    mixer.say(np.full(240, 0.5, np.float32), monitor=True)
    out = mixer.pull(480)
    assert out[0] == pytest.approx(0.75) and out[-1] == pytest.approx(0.25)
    assert mixer.pull_monitor(480)[0] == pytest.approx(0.5)
    mixer.push_mic(np.ones(tts_route.RATE, np.float32))
    assert 0 < len(mixer._mic) <= tts_route.MIC_BACKLOG


def test_mixer_rides_out_bursty_delivery_without_gaps():
    """MME 一类驱动一阵一阵送数据：断粮后先攒够再放，放出来的那段不能有补零的缝。"""
    mixer = tts_route.Mixer()
    block = tts_route.BLOCK
    mixer.push_mic(np.ones(block // 2, np.float32))
    out = mixer.pull(block)                                 # 不够一块：淡出收尾
    assert out[block // 2:].max() == 0.0 and out[0] == 1.0 and out[block // 2 - 1] < 0.1
    assert mixer.mic_underruns == 1
    mixer.push_mic(np.ones(block, np.float32))
    assert not mixer.pull(block).any()                      # 还没攒够目标：先静着
    mixer.push_mic(np.ones(tts_route.MIC_TARGET, np.float32))
    first = mixer.pull(block)
    assert first[0] == 0.0 and first[-1] == pytest.approx(1.0)      # 淡入
    for _ in range(3):
        assert (mixer.pull(block) > 0.99).all()             # 之后一路连续


def test_mixer_drifts_speed_instead_of_dropping_samples():
    mixer = tts_route.Mixer()
    block = tts_route.BLOCK
    mixer.push_mic(np.ones(tts_route.MIC_HIGH + 4 * block, np.float32))
    before = len(mixer._mic)
    out = mixer.pull(block)
    assert (out > 0.99).all()                               # 常数信号插值后还是常数
    assert before - len(mixer._mic) > block                 # 攒多了：这一块多消耗了几个


def test_mixer_ducks_the_microphone_only_while_reading():
    mixer = tts_route.Mixer()
    mixer.duck = True
    mixer.push_mic(np.full(480, 0.25, np.float32))
    assert mixer.pull(480)[0] == pytest.approx(0.25)        # 没在朗读：照常直通
    mixer.push_mic(np.full(480, 0.25, np.float32))
    mixer.say(np.full(240, 0.5, np.float32), monitor=False)
    out = mixer.pull(480)
    assert out[0] == pytest.approx(0.5) and out[-1] == 0.0
    assert mixer.speaking()
    mixer.voice_until = 0.0
    mixer.push_mic(np.full(480, 0.25, np.float32))
    assert mixer.pull(480)[0] == pytest.approx(0.25)


def test_echo_suppression_follows_the_setting():
    settings = Settings(tts_enabled=True, target_lang="ja")
    tts, _spoken = service(settings)
    tts.sync()
    wait_for(lambda: tts.status[0] == "ok")
    route = tts._route
    assert not route.mixer.duck                              # 默认关
    settings.tts_echo_suppress = True
    wait_for(lambda: route.mixer.duck)
    assert tts._route is route                               # 切开关不重开声卡
    tts.close()


def test_only_for_me_keeps_the_voice_off_the_cable():
    mixer = tts_route.Mixer()
    mixer.push_mic(np.full(480, 0.25, np.float32))
    mixer.say(np.full(480, 0.5, np.float32), monitor=True, send=False)
    assert mixer.pending_s() > 0                             # 积压上限照样管得到
    assert mixer.pull(480)[0] == pytest.approx(0.25)         # 对方只听到原声
    assert mixer.pull_monitor(480)[0] == pytest.approx(0.5)


def test_only_for_me_works_without_a_virtual_cable():
    settings = Settings(tts_enabled=True, tts_to_others=False,
                        tts_output="没有这个设备", target_lang="ja")
    tts, spoken = service(settings)
    tts.say("こんにちは")
    wait_for(lambda: spoken == ["ja1:こんにちは"])
    assert FakeRoute.made[-1] == (None, None, True)          # 只开监听那一路
    assert tts.status == ("ok", "")
    settings.tts_to_others = True
    wait_for(lambda: tts.status[0] == "no_cable")
    tts.close()


def test_two_listening_switches_are_independent():
    settings = Settings(tts_enabled=True, tts_to_others=False, tts_monitor=False,
                        target_lang="ja")
    tts, spoken = service(settings)
    tts.say("こんにちは")
    wait_for(lambda: tts.status[0] == "ok" and tts._jobs.empty())
    assert FakeRoute.made[-1] == (1, 7, False)               # 麦克风照通，监听不开
    tts.close()
    assert not spoken                                        # 两边都关：不合成


def test_microphone_passes_without_the_interpreter():
    settings = Settings(mic_passthrough_always=True, tts_passthrough=False,
                        tts_to_others=False, target_lang="ja")
    tts, spoken = service(settings)
    tts.sync()
    wait_for(lambda: tts.status[0] == "ok")
    assert FakeRoute.made[-1] == (1, 7, False)
    tts.say("こんにちは")
    assert tts._jobs.empty() and not spoken
    settings.mic_passthrough_always = False
    wait_for(lambda: tts.status[0] == "off")
    tts.close()


def test_default_is_cable_with_microphone_passthrough():
    settings = Settings(tts_enabled=True, target_lang="ja")
    tts, spoken = service(settings)
    tts.say("こんにちは")
    wait_for(lambda: spoken == ["ja1:こんにちは"])
    assert FakeRoute.made[0] == (1, 7, True)
    assert tts.status[0] == "ok"
    route = tts._route
    wait_for(lambda: route.mixer.pending_s() > 0)
    tts.stop_speaking()
    assert route.mixer.pending_s() == 0
    tts.close()
    assert route.closed


def test_passthrough_off_and_reopen_on_setting_change():
    settings = Settings(tts_enabled=True, tts_passthrough=False, tts_output="Speakers")
    tts, _spoken = service(settings)
    tts.sync()
    wait_for(lambda: tts.status[0] == "ok")
    assert FakeRoute.made[-1] == (2, None, True)
    settings.tts_monitor = False
    wait_for(lambda: FakeRoute.made[-1] == (2, None, False))
    settings.tts_enabled = False
    wait_for(lambda: tts.status[0] == "off")
    tts.close()


@pytest.mark.parametrize(("changes", "state"), [
    ({"tts_output": "没有这个设备"}, "no_cable"),
    ({"mic_device_name": "CABLE Output (VB-Audio Virtual Cable)"}, "loop"),
])
def test_refuses_to_open_when_it_would_not_work(changes, state):
    tts, _spoken = service(Settings(tts_enabled=True, **changes))
    tts.sync()
    wait_for(lambda: tts.status[0] == state)
    assert not FakeRoute.made
    tts.close()


def test_disabled_says_nothing():
    tts, spoken = service(Settings())
    tts.say("hello")
    assert tts._thread is None and not spoken


def test_tone_detection():
    t = np.arange(16000) / 16000
    tone = (0.05 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
    noise = np.random.default_rng(1).normal(0, 0.05, 16000).astype(np.float32)
    assert tone_present(tone, 16000)
    assert not tone_present(noise, 16000) and not tone_present(np.zeros(16000), 16000)


def test_translations_are_handed_over_in_speaking_order():
    """第二句先翻完也要等第一句；翻失败的跳过；扬声器那路不读。"""
    heard: list[str] = []
    incr = IncrementalTranslator(lambda: None, lambda: Settings(), on_translated=heard.append)
    with incr._lock:
        incr._say_locked(1, "二")
        assert heard == []
        incr._say_locked(0, "一")
        incr._say_locked(2, "")
        incr._say_locked(3, "四")
    assert heard == ["一", "二", "四"]


def test_other_speech_language_translates_twice_and_reads_its_own():
    """朗读语言不同：气泡照旧发它那份，朗读单独翻一份，两个请求都发出。"""
    asked: list[tuple[str, str]] = []
    heard: list[str] = []
    sent: list[str] = []
    settings = Settings(tts_enabled=True, target_lang="ja", tts_target_lang="en",
                        min_interval_s=0.05, batch_sentences=1)

    class Translator:
        def __init__(self, target: str) -> None:
            self.target = target

        def translate_window(self, sentence: str):
            asked.append((self.target, sentence))
            return (sentence, f"{self.target}:{sentence}")

    incr = IncrementalTranslator(lambda variant=None: Translator((variant or settings).target_lang),
                                 lambda: settings, on_translated=heard.append,
                                 send=lambda text, _gap, **_kw: sent.append(text))
    incr.begin()
    incr.feed("你好")
    incr.feed("再见")
    assert incr.wait_drained(10)
    incr.end()
    assert heard == ["en:你好", "en:再见"]
    assert sorted(asked) == sorted((lang, s) for lang in ("ja", "en") for s in ("你好", "再见"))
    assert "ja:你好" in sent[0] and not any("en:" in text for text in sent)


@pytest.mark.parametrize(("speech", "spoken", "requests"), [
    ("", "ja:你好", 2),            # 朗读第一种
    ("en", "en:你好", 2),          # 和第二种相同：不多发一遍
    ("ko", "ko:你好", 3),
])
def test_bilingual_bubble_sends_both_and_reads_one(speech, spoken, requests):
    asked: list[str] = []
    heard: list[str] = []
    sent: list[str] = []
    settings = Settings(tts_enabled=True, target_lang="ja", second_lang_enabled=True,
                        second_target_lang="en", tts_target_lang=speech,
                        min_interval_s=0.05, batch_sentences=1)

    class Translator:
        def __init__(self, target: str) -> None:
            self.target = target

        def translate_window(self, sentence: str):
            asked.append(self.target)
            return (sentence, f"{self.target}:{sentence}")

    incr = IncrementalTranslator(lambda variant=None: Translator((variant or settings).target_lang),
                                 lambda: settings, on_translated=heard.append,
                                 send=lambda text, _gap, **_kw: sent.append(text))
    incr.begin()
    incr.feed("你好")
    assert incr.wait_drained(10)
    incr.end()
    assert sent == ["ja:你好\nen:你好\n(你好)"]
    assert heard == [spoken] and len(asked) == requests


def test_silence_around_the_speech_is_trimmed():
    from lcsay.tts_voices import trim_edges

    pcm = np.zeros(16000, np.float32)
    pcm[3000:5000] = 0.5
    out = trim_edges(pcm, 16000)
    assert len(out) == 320 + 2000 + 2399 and out[320] == pytest.approx(0.5)
    assert not len(trim_edges(np.zeros(100, np.float32), 16000))


def test_fish_ref_accepts_id_link_or_nothing():
    from lcsay import tts_online

    ref = "0123456789abcdef0123456789abcdef"
    assert tts_online.fish_ref("") == tts_online.FISH_REF_DEFAULT
    assert tts_online.fish_ref(f" https://fish.audio/m/{ref}/ ") == ref
    assert tts_online.fish_ref(ref.upper()) == ref


def test_edge_voice_and_rate():
    from lcsay import tts_online

    assert tts_online.edge_voice_for("ja") == "ja-JP-NanamiNeural"
    assert tts_online.edge_voice_for("zh-Hant") == "zh-TW-HsiaoChenNeural"
    assert tts_online.edge_voice_for("ja", "ja-JP-KeitaNeural") == "ja-JP-KeitaNeural"
    assert tts_online.edge_voice_for("en", "ja-JP-KeitaNeural").startswith("en-")
    assert tts_online.edge_rate(1.2) == "+20%" and tts_online.edge_rate(0.8) == "-20%"


def test_fish_request_and_split_samples():
    import json

    import httpx

    from lcsay import tts_online

    seen = {}

    class Pieces(httpx.SyncByteStream):
        def __iter__(self):
            yield b"\x00\x40\x00"             # 第二个采样被切成两半
            yield b"\x40"

    def handler(request):
        seen.update(json.loads(request.content), model=request.headers["model"],
                    auth=request.headers["authorization"])
        return httpx.Response(200, stream=Pieces())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = list(tts_online.stream_fish("こんにちは", "k", "", "", language="ja", client=client))
    assert np.concatenate([pcm for pcm, _r in got]).tolist() == [0.5, 0.5]
    assert seen["reference_id"] == tts_online.FISH_REF_DEFAULT and seen["format"] == "pcm"
    assert seen["model"] == "s2.1-pro-free" and seen["language"] == "ja"
    assert seen["auth"] == "Bearer k"
    refused = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(402)))
    with pytest.raises(RuntimeError, match="余额"):
        list(tts_online.stream_fish("x", "k", "", "s3-pro", client=refused))


def test_online_failure_falls_back_to_the_windows_voice_once_told():
    events: list[str] = []

    def broken(*_a):
        raise RuntimeError("连不上")
        yield

    settings = Settings(tts_enabled=True, tts_engine="fish", target_lang="ja")
    tts, spoken = service(settings, fish=broken, emit=lambda name, _p: events.append(name))
    tts.say("一")
    tts.say("二")
    wait_for(lambda: len(spoken) == 2)
    assert events == ["tts_fallback"]
    tts.close()


def test_online_audio_is_played_without_touching_the_local_voice():
    def edge(text, voice, rate, proxy):
        yield np.full(24000, 0.5, np.float32), 24000

    settings = Settings(tts_enabled=True, tts_engine="edge", target_lang="ja")
    tts, spoken = service(settings, edge=edge)
    tts.say("一")
    wait_for(lambda: tts._route is not None and tts._route.mixer.pending_s() > 0.9)
    assert not spoken
    tts.close()


def test_fish_retries_a_dropped_connection_and_falls_back_to_the_local_proxy(monkeypatch):
    import httpx

    from lcsay import tts_online

    def client(*errors):
        left = list(errors)

        def handler(_request):
            if left:
                raise left.pop(0)
            return httpx.Response(200, content=b"\x00\x40")

        return httpx.Client(transport=httpx.MockTransport(handler))

    dropped = client(httpx.RemoteProtocolError("gone"))
    assert len(list(tts_online.stream_fish("a", "k", "", "", client=dropped))) == 1

    used: list[str] = []
    direct, local = client(httpx.ConnectTimeout("no")), client()
    monkeypatch.setattr(tts_online, "_via_local", False)
    monkeypatch.setattr(tts_online, "_client",
                        lambda proxy: used.append(proxy) or (local if proxy else direct))
    for _ in range(2):
        list(tts_online.stream_fish("a", "k", "", "", local_proxy="http://127.0.0.1:7897"))
    assert used == ["", "http://127.0.0.1:7897", "http://127.0.0.1:7897"]
    with pytest.raises(RuntimeError, match="代理"):
        list(tts_online.stream_fish("a", "k", "", "",
                                    client=client(httpx.ConnectError("no"))))


def test_fish_key_prefers_the_setting_then_the_environment(monkeypatch):
    from lcsay import tts_online

    monkeypatch.setenv("FISHAUDIO_API_KEY", "from-env")
    assert tts_online.fish_key(" typed ") == "typed"
    assert tts_online.fish_key("") == "from-env"


def test_symbols_only_are_not_spoken():
    tts, spoken = service(Settings(tts_enabled=True))
    tts.say("……！？ ♪")
    assert tts._thread is None and not spoken


def test_asio_link_devices_are_opened_through_mme():
    apis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
    long = "Speakers5 (ASIOVADPRO Driver) extra"
    devices = [{"name": long[:31], "hostapi": 0, "max_output_channels": 2},
               {"name": long, "hostapi": 1, "max_output_channels": 2},
               {"name": "CABLE Input (VB-Audio Virtual Cable)", "hostapi": 1,
                "max_output_channels": 2}]
    assert tts_route.mme_twin(devices, apis, 1, "output") == 0
    assert tts_route.mme_twin(devices, apis, 2, "output") is None
