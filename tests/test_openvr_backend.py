"""`vr/openvr_api.py`：用假的 openvr 模块走一遍，验证传给 SteamVR 的参数和返回值换算。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from lcsay.vr import openvr_api
from lcsay.vr.openvr_api import HANDS, OpenVrBackend, VrError, _describe, stick_direction

IDENTITY = [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0]]


class Recorder:
    """任何没单独写的方法都记下来并返回 None。"""

    def __init__(self):
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def method(*args):
            self.calls.append((name, args))

        return method

    def names(self):
        return [c[0] for c in self.calls]


def matrix34():
    return [[0.0] * 4 for _ in range(3)]


def make_pose(valid=True, tx=0.0):
    m = [list(row) for row in IDENTITY]
    m[0][3] = tx
    return SimpleNamespace(bPoseIsValid=valid, mDeviceToAbsoluteTracking=m)


class PoseArray:
    """模仿 `(Pose * n)()`。"""

    def __mul__(self, n):
        return lambda: [make_pose(False) for _ in range(n)]


class FakeSystem(Recorder):
    def __init__(self):
        super().__init__()
        self.pose = {0: make_pose(tx=0.5), 1: make_pose(tx=-1.0), 2: make_pose(tx=1.0)}
        self.roles = {1: 1, 2: 2}
        self.queue: list[int] = []

    def getDXGIOutputInfo(self):
        return 2

    def pollNextEvent(self, event):
        if not self.queue:
            return False
        event.eventType = self.queue.pop(0)
        return True

    def getDeviceToAbsoluteTrackingPose(self, _universe, _secs, poses):
        for index, pose in self.pose.items():
            poses[index] = pose

    def getTrackedDeviceIndexForControllerRole(self, role):
        return self.roles.get(role, 99)

    def getEyeToHeadTransform(self, _which):
        return IDENTITY

    def getProjectionRaw(self, _which):
        return (-1, 1, -2, 2)


class FakeInput(Recorder):
    def __init__(self):
        super().__init__()
        self.pressed: set = set()
        self.stick = SimpleNamespace(bActive=True, x=0.9, y=0.0)
        self.tip = SimpleNamespace(bActive=True, pose=make_pose(tx=7.0))

    def getActionHandle(self, path):
        return path

    def getInputSourceHandle(self, path):
        return path.rsplit("/", 1)[-1]

    def getActionSetHandle(self, _path):
        return 5

    def getDigitalActionData(self, action, source):
        down = (source, action.rsplit("/", 1)[-1]) in self.pressed
        return SimpleNamespace(bActive=down, bState=down)

    def getAnalogActionData(self, _action, _source):
        return self.stick

    def getPoseActionDataRelativeToNow(self, *_args):
        if isinstance(self.tip, Exception):
            raise self.tip
        return self.tip


class FakeOverlay(Recorder):
    def __init__(self):
        super().__init__()
        self.next = 0
        self.events_queue: list = []
        self.function_table = SimpleNamespace(getKeyboardText=self._keyboard)

    def _keyboard(self, buffer, _size):
        buffer.value = "打字".encode()

    def createOverlay(self, _key, _name):
        self.next += 1
        return self.next

    def createDashboardOverlay(self, _key, _name):
        return 100, 101

    def getOverlayImageData(self, _handle, buffer, _size):
        buffer[0] = 9
        return 1, 1

    def isDashboardVisible(self):
        return True

    def isActiveDashboardOverlay(self, handle):
        return handle == 100

    def pollNextOverlayEvent(self, _handle, event):
        if not self.events_queue:
            return (False,)
        item = self.events_queue.pop(0)
        event.eventType, event.data = item
        return (True,)


class Fake:
    def __init__(self):
        self.system = FakeSystem()
        self.overlay = FakeOverlay()
        self.input = FakeInput()
        self.apps = Recorder()
        self.compositor_error = 0
        self.released: list = []
        self.down = False


def make_openvr(state: Fake) -> SimpleNamespace:
    def mirror(_eye, _device, ref):
        ref._obj.value = 1234
        return state.compositor_error

    def mirror_gl(_eye, texture, shared):
        texture._obj.value, shared._obj.value = 1234, 88
        return state.compositor_error

    table = SimpleNamespace(getMirrorTextureGL=mirror_gl,
                            lockGLSharedTextureForAccess=lambda _s: None,
                            unlockGLSharedTextureForAccess=lambda _s: None,
                            releaseSharedGLTexture=lambda v, _s: state.released.append(v),
                            getMirrorTextureD3D11=mirror,
                            releaseMirrorTextureD3D11=lambda v: state.released.append(v.value))
    names = ["VREvent_Quit", "VREvent_MouseMove", "VREvent_MouseButtonDown",
             "VREvent_MouseButtonUp", "VREvent_ScrollSmooth", "VREvent_ScrollDiscrete",
             "VREvent_KeyboardDone", "VREvent_KeyboardClosed"]
    constants = {name: i + 1 for i, name in enumerate(names)}
    return SimpleNamespace(
        **constants,
        VRApplication_Overlay=2,
        init=lambda _kind: state.system,
        shutdown=lambda: setattr(state, "down", True),
        IVROverlay=lambda: state.overlay,
        IVRInput=lambda: state.input,
        IVRApplications=lambda: state.apps,
        VRCompositor=lambda: SimpleNamespace(function_table=table),
        VRActiveActionSet_t=_SetArray(),
        TrackedDevicePose_t=PoseArray(),
        k_unMaxTrackedDeviceCount=4,
        k_unTrackedDeviceIndex_Hmd=0,
        TrackingUniverseStanding=1,
        TrackedControllerRole_LeftHand=1,
        TrackedControllerRole_RightHand=2,
        Eye_Left=0,
        Eye_Right=1,
        VREvent_t=lambda: SimpleNamespace(eventType=0, data=None),
        VROverlayInputMethod_Mouse=1,
        VROverlayFlags_SendVRSmoothScrollEvents=2,
        VRMouseButton_Left=1,
        HmdMatrix34_t=matrix34,
        HmdVector2_t=lambda: SimpleNamespace(v=[0.0, 0.0]),
        Texture_t=lambda: SimpleNamespace(),
        TextureType_DirectX=0,
        TextureType_OpenGL=1,
        ColorSpace_Auto=0,
        k_EGamepadTextInputModePassword=1,
        k_EGamepadTextInputModeNormal=0,
        k_EGamepadTextInputLineModeMultipleLines=1,
        k_EGamepadTextInputLineModeSingleLine=0,
        KeyboardFlag_Modal=1,
    )


class _SetArray:
    def __mul__(self, n):
        return lambda: [SimpleNamespace(ulActionSet=0) for _ in range(n)]


@pytest.fixture
def state(monkeypatch):
    fake = Fake()
    monkeypatch.setitem(sys.modules, "openvr", make_openvr(fake))
    return fake


@pytest.fixture
def backend(state, tmp_path):
    out = OpenVrBackend()
    out.connect(tmp_path / "actions.json", tmp_path / "vr")
    return out


def test_stick_direction():
    assert stick_direction(0.1, 0.1) == ""
    assert stick_direction(0.9, 0.0) == "stick_right"
    assert stick_direction(-0.9, 0.0) == "stick_left"
    assert stick_direction(0.0, 0.9) == "stick_up"
    assert stick_direction(0.0, -0.9) == "stick_down"


def test_describe():
    assert _describe(ValueError("x")) == "ValueError: x"
    assert _describe(type("InitError_Init_NoServer", (Exception,), {})()) == "Init_NoServer"


def test_connect_registers_app_and_input(backend, state, tmp_path):
    assert (tmp_path / "vr" / "lcsay.vrmanifest").is_file()
    assert "identifyApplication" in state.apps.names()
    assert backend.input is state.input
    assert "setActionManifestPath" in state.input.names()


def test_connect_failures(monkeypatch, state, tmp_path):
    monkeypatch.setitem(sys.modules, "openvr", None)
    with pytest.raises(VrError, match="openvr"):
        OpenVrBackend().connect(tmp_path, tmp_path)

    broken = make_openvr(state)
    broken.init = lambda _k: (_ for _ in ()).throw(RuntimeError("no hmd"))
    monkeypatch.setitem(sys.modules, "openvr", broken)
    with pytest.raises(VrError, match="no hmd"):
        OpenVrBackend().connect(tmp_path, tmp_path)
    assert state.down


def test_connect_survives_manifest_and_input_errors(monkeypatch, state, tmp_path):
    broken = make_openvr(state)
    broken.IVRApplications = lambda: (_ for _ in ()).throw(RuntimeError("apps"))
    broken.IVRInput = lambda: (_ for _ in ()).throw(RuntimeError("input"))
    monkeypatch.setitem(sys.modules, "openvr", broken)
    out = OpenVrBackend()
    out.connect(tmp_path / "a.json", tmp_path)
    assert out.input is None
    assert out.buttons() == {hand: set() for hand in HANDS}
    out.haptic("left", 0.1, 1.0)
    aim = out.aim_matrices()
    assert aim["left"] is not None and aim["left"] != state.system.pose[1]


def test_close_destroys_overlays_and_tolerates_errors(backend, state):
    backend.create_bar()

    def boom(*_a):
        raise RuntimeError("gone")

    state.overlay.destroyOverlay = boom
    backend.vr.shutdown = boom
    backend.close()
    assert backend.vr is None and backend._handles == []
    backend.close()                                     # 第二次什么都不做


def test_adapter_and_quit(backend, state):
    assert backend.adapter_index() == 2
    state.system.queue = [99, backend.vr.VREvent_Quit]
    assert backend.quit_requested()
    assert "acknowledgeQuit_Exiting" in state.system.names()
    assert not backend.quit_requested()
    backend.system = None
    assert backend.adapter_index() == -1


def test_poses_and_hand_matrices(backend, state):
    head, hands = backend.poses()
    assert head[0][3] == 0.5
    assert hands["left"] == (-1.0, 0.0, 0.0) and hands["right"] == (1.0, 0.0, 0.0)
    state.system.roles = {2: 2}                          # 左手没连
    assert backend.poses()[1]["left"] is None
    found = backend.hand_matrices()
    assert found["left"] is None and found["right"][0][3] == 1.0


def test_head_of_the_shown_frame(backend, monkeypatch):
    matrix = [[1.0, 0.0, 0.0, 9.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
    pose = SimpleNamespace(bPoseIsValid=True, mDeviceToAbsoluteTracking=matrix)
    compositor = SimpleNamespace(getTrackingSpace=lambda: 1,
                                 getLastPoseForTrackedDeviceIndex=lambda _i: (pose, pose))
    monkeypatch.setattr(backend.vr, "VRCompositor", lambda: compositor)
    assert backend.frame_head() == matrix
    compositor.getTrackingSpace = lambda: 0              # 游戏用坐姿坐标系：对不上，用此刻的
    assert backend.frame_head()[0][3] == 0.5
    del compositor.getTrackingSpace
    assert backend.frame_head()[0][3] == 0.5


def test_aim_uses_tip_pose_then_falls_back(backend, state):
    assert backend.aim_matrices()["left"][0][3] == 7.0
    state.input.tip = RuntimeError("no binding")
    assert backend.aim_matrices()["left"][0][3] == -1.0
    state.system.roles = {2: 2}
    assert backend.aim_matrices()["left"] is None
    backend.aim_trim = (10.0, 5.0)
    trimmed = backend.aim_matrices()
    assert trimmed["left"] is None and trimmed["right"] is not None


def test_mirror_on_linux_gives_the_shared_texture_back(backend, state, monkeypatch):
    monkeypatch.setattr("lcsay.vr.openvr_api.sys.platform", "linux")
    assert backend.mirror_view(0, right=True) == 1234
    backend.release_mirror(1234)
    backend.release_mirror(1234)                        # 还过了就不再还
    assert state.released[0] == 1234
    state.compositor_error = 3
    with pytest.raises(VrError, match="3"):
        backend.mirror_view(0)


@pytest.mark.skipif(sys.platform != "win32", reason="Direct3D 的那条路")
def test_eyes_and_mirror(backend, state):
    eye, raw = backend.left_eye()
    assert eye == IDENTITY and raw == (-1.0, 1.0, -2.0, 2.0)
    assert backend.right_eye()[1] == raw
    assert backend.mirror_view(1) == 1234
    assert backend.mirror_view(1, right=True) == 1234
    backend.release_mirror(0)
    backend.release_mirror(55)
    assert state.released == [55]
    state.compositor_error = 3
    with pytest.raises(VrError, match="3"):
        backend.mirror_view(1)


def test_buttons_and_haptic(backend, state):
    state.input.pressed = {("left", "trigger")}
    found = backend.buttons()
    assert found["left"] == {"trigger", "stick_right"}
    assert found["right"] == {"stick_right"}
    state.input.stick = SimpleNamespace(bActive=True, x=0.0, y=0.0)
    assert backend.buttons()["right"] == set()
    backend.haptic("right", 0.1, 0.5)
    assert state.input.names()[-1] == "triggerHapticVibrationAction"

    def boom(*_a):
        raise RuntimeError("x")

    state.input.triggerHapticVibrationAction = boom
    backend.haptic("right", 0.1, 0.5)


def test_overlay_placement(backend, state):
    handle = backend.create_overlay("k", "n")
    backend.place_absolute(handle, IDENTITY, 1.0)
    assert backend.place_on_hand(handle, "left", IDENTITY, 0.3)
    assert backend.place_on_hand(handle, "right", IDENTITY, 0.3)
    state.system.roles = {}
    assert not backend.place_on_hand(handle, "left", IDENTITY, 0.3)
    backend.place_on_head_at(handle, IDENTITY, 0.5)
    backend.place_on_head(handle, 0.5, 1.2, 0.3, side=0.1)
    name, args = state.overlay.calls[-1]
    assert name == "setOverlayTransformTrackedDeviceRelative"
    assert [args[2][r][3] for r in range(3)] == [0.1, -0.3, -1.2]


def test_overlay_properties(backend, state):
    backend.accept_pointer(1)
    backend.set_sort_order(1, 3)
    backend.set_alpha(1, 0.5)
    backend.set_visible(1, True)
    backend.set_visible(1, False)
    backend.set_texture(1, 77)
    backend.set_mouse_scale(1, 640, 480)
    names = state.overlay.names()
    for expected in ("showOverlay", "hideOverlay", "setOverlayTexture", "setOverlayAlpha"):
        assert expected in names
    width, height, data = backend.image_data(1)
    assert (width, height, data) == (1, 1, bytes([9, 0, 0, 0]))


def test_dashboard(backend, state, tmp_path):
    assert backend.create_dashboard(tmp_path / "i.png", 2.0) == 100
    assert backend.dashboard_shown(100) and not backend.dashboard_shown(1)
    assert backend.dashboard_open()

    def boom(*_a):
        raise RuntimeError("bad icon")

    state.overlay.setOverlayFromFile = boom
    assert backend.create_dashboard(tmp_path / "i.png", 2.0) == 100


def test_overlay_events(backend, state):
    vr = backend.vr
    mouse = SimpleNamespace(mouse=SimpleNamespace(x=1, y=2, button=1))
    right = SimpleNamespace(mouse=SimpleNamespace(x=1, y=2, button=2))
    scroll = SimpleNamespace(scroll=SimpleNamespace(xdelta=0, ydelta=-1))
    state.overlay.events_queue = [
        (vr.VREvent_MouseMove, right), (vr.VREvent_MouseButtonDown, mouse),
        (vr.VREvent_MouseButtonUp, right), (vr.VREvent_ScrollSmooth, scroll),
        (vr.VREvent_KeyboardDone, None), (vr.VREvent_KeyboardClosed, None), (999, None)]
    assert backend.events(1) == [
        ("move", 1.0, 2.0), ("down", 1.0, 2.0), ("scroll", 0.0, -1.0), ("key_done",),
        ("key_closed",)]


def test_keyboard(backend, state):
    backend.show_keyboard(1, "old", True, False, "p")
    backend.show_keyboard(1, "old", False, True, "p")
    shown = [c for c in state.overlay.calls if c[0] == "showKeyboardForOverlay"]
    assert shown[0][1][1:3] == (1, 0) and shown[1][1][1:3] == (0, 1)
    assert backend.keyboard_text() == "打字"


def test_app_key_prefixes():
    assert all(k.startswith(openvr_api.APP_KEY) for k in
               (openvr_api.BAR_KEY, openvr_api.OCR_KEY, openvr_api.DASHBOARD_KEY))
