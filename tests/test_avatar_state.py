from lcsay import avatar_state as av
from lcsay.avatar_state import AvatarState


def test_one_sentence_goes_through_listening_translating_sent():
    st = AvatarState()
    st.event("caption", {"stable": "你", "tentative": "好", "final": False}, 0.0)
    assert st.current(0.1) == av.LISTENING
    st.event("caption", {"stable": "你好", "tentative": "", "final": True}, 1.0)
    assert st.current(1.1) == av.TRANSLATING
    st.event("published", {"channel": "mic"}, 2.0)
    assert st.current(2.1) == av.SENT
    assert st.current(2.0 + av.HOLD[av.SENT] + 0.1) == av.IDLE


def test_push_to_talk_listens_while_recording_vad_does_not():
    st = AvatarState()
    st.phase("recording", "hold", 0.0)
    assert st.current(0.0) == av.LISTENING
    st.phase("finalizing", "hold", 1.0)
    assert st.current(1.0) == av.TRANSLATING

    st = AvatarState()
    st.phase("recording", "vad", 0.0)
    assert st.current(0.0) == av.IDLE


def test_speaking_covers_sent_and_failure_covers_speaking():
    st = AvatarState()
    st.event("published", {"channel": "mic"}, 0.0)
    st.speaking(True)
    assert st.current(0.1) == av.SPEAKING
    st.event("error", {"message": "x"}, 0.2)
    assert st.current(0.3) == av.FAILED


def test_the_other_side_is_reported_as_heard():
    st = AvatarState()
    st.event("speaker_caption", {"stable": "hi", "tentative": "", "final": False}, 0.0)
    assert st.current(0.1) == av.HEARD
    st.event("speaker_caption", {"stable": "", "tentative": "", "final": True}, 10.0)
    assert st.current(10.1) == av.IDLE
    st.event("published", {"channel": "speaker"}, 20.0)
    assert st.current(20.1) == av.HEARD


def test_link_sends_only_on_change_and_resets_when_switched_off(qapp):
    from PySide6.QtCore import QObject, Signal

    from lcsay.ui.avatar_link import AvatarLinkController

    class Bridge(QObject):
        engine_event = Signal(str, object)
        state = Signal(object)

    class Settings:
        osc_avatar_state = True
        osc_host, osc_port = "127.0.0.1", 9000

    class Ctx(QObject):
        saved = Signal()
        bridge = Bridge()
        settings = Settings()
        engine = None

    ctx, sent, now = Ctx(), [], [0.0]
    link = AvatarLinkController(ctx)
    link._send = sent.append
    link.clock = lambda: now[0]
    link.start()
    ctx.bridge.engine_event.emit("published", {"channel": "mic"})
    link.tick()
    assert sent == [av.SENT]
    ctx.settings.osc_avatar_state = False
    ctx.saved.emit()
    assert sent == [av.SENT, av.IDLE]
    link.stop()
