"""pyopenvr 的薄封装：界面层只见到这里的方法与普通 Python 类型（测试用假实现替换）。

所有调用都在主线程。`openvr` 在 `connect()` 里才导入：没开 VR 功能就不加载它的 DLL。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from .frame import pitched, trimmed

log = logging.getLogger("vr.api")

APP_KEY = "lco117.lcsay"
BAR_KEY = f"{APP_KEY}.bar"
OCR_KEY = f"{APP_KEY}.ocr"
RESULT_KEY = f"{APP_KEY}.ocr_result"
TOOL_KEY = f"{APP_KEY}.ocr_tool"
SPEAKER_KEY = f"{APP_KEY}.speaker"
PET_KEY = f"{APP_KEY}.pet"
WINDOW_KEY = f"{APP_KEY}.window"
DASHBOARD_KEY = f"{APP_KEY}.dashboard"
ACTION_SET = "/actions/lcsay"
TRIGGER_ACTION = f"{ACTION_SET}/in/trigger"
HAPTIC_ACTION = f"{ACTION_SET}/out/haptic"
STICK_ACTION = f"{ACTION_SET}/in/stick_pos"
#: 摇杆推过这么多算「往那边推」
STICK_PUSH = 0.7
AIM_ACTION = f"{ACTION_SET}/in/aim"
HANDS = ("left", "right")
#: 快捷键能用的按键，和动作清单里的名字一致
BUTTONS = ("trigger", "grip", "a", "b", "stick", "trackpad")
_KEYBOARD_MAX = 2048
#: 拿不到指尖姿态时，把手柄原始朝向下压这么多度（Pico 4 / Touch 的指尖大约在这个角度）
FALLBACK_TILT_DEG = 37.0


def stick_direction(x: float, y: float) -> str:
    """摇杆推向哪边（按键名）；没推够是空串。"""
    if max(abs(x), abs(y)) < STICK_PUSH:
        return ""
    if abs(x) > abs(y):
        return "stick_right" if x > 0 else "stick_left"
    return "stick_up" if y > 0 else "stick_down"


def _binary() -> dict[str, str]:
    """应用清单里写的程序位置。AppImage 里的那个退出后就没了，要写外面的文件。"""
    if sys.platform == "linux":
        return {"binary_path_linux": os.environ.get("APPIMAGE") or sys.executable}
    return {"binary_path_windows": sys.executable}


class VrError(Exception):
    """连接或调用 SteamVR 失败。"""


class OpenVrBackend:
    def __init__(self) -> None:
        self.vr: Any = None
        self.system: Any = None
        self.overlay: Any = None
        self.input: Any = None
        self._handles: list[int] = []
        self._buttons: dict[str, int] = {}
        self._haptic = 0
        self._stick = 0
        self._aim = 0
        self._sources: dict[str, int] = {}
        self._action_sets: Any = None
        #: 用户微调射线的角度（度）：(往上, 往外)。往外 = 右手偏右、左手偏左
        self.aim_trim = (0.0, 0.0)
        self._gl_shared: dict[int, Any] = {}    # Linux：取来的 VR 画面 → 还回去时要的句柄
        self._aim_source: bool | None = None    # 上次射线用的是不是指尖姿态（只为记日志）

    # ---------- 连接 ----------
    def connect(self, action_manifest: Path, app_manifest_dir: Path) -> None:
        try:
            import openvr
        except Exception as exc:
            raise VrError(f"openvr 加载失败：{exc}") from exc
        self.vr = openvr
        try:
            self.system = openvr.init(openvr.VRApplication_Overlay)
            self.overlay = openvr.IVROverlay()
        except Exception as exc:
            self.close()
            raise VrError(_describe(exc)) from exc
        self._identify(app_manifest_dir)
        try:
            self._setup_input(action_manifest)
        except Exception as exc:                # noqa: BLE001 - 手势用不了，其余照常
            log.warning("SteamVR 手柄输入初始化失败：%s", _describe(exc))
            self.input = None

    def _identify(self, directory: Path) -> None:
        """告诉 SteamVR 我们是谁：按键绑定按这个应用键保存。登记是临时的，不留在对方配置里。"""
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "lcsay.vrmanifest"
            path.write_text(json.dumps({"source": "builtin", "applications": [{
                "app_key": APP_KEY, "launch_type": "binary",
                **_binary(), "is_dashboard_overlay": True,
                "strings": {"en_us": {"name": "LCSAY", "description": "LCSAY"}},
            }]}, indent=2), encoding="utf-8")
            apps = self.vr.IVRApplications()
            apps.addApplicationManifest(str(path), True)
            apps.identifyApplication(os.getpid(), APP_KEY)
        except Exception as exc:                # noqa: BLE001
            log.info("向 SteamVR 登记应用失败：%s", _describe(exc))

    def _setup_input(self, manifest: Path) -> None:
        openvr = self.vr
        vr_input = openvr.IVRInput()
        vr_input.setActionManifestPath(str(manifest))
        self._buttons = {name: vr_input.getActionHandle(f"{ACTION_SET}/in/{name}")
                         for name in BUTTONS}
        self._haptic = vr_input.getActionHandle(HAPTIC_ACTION)
        self._stick = vr_input.getActionHandle(STICK_ACTION)
        self._aim = vr_input.getActionHandle(AIM_ACTION)
        self._sources = {h: vr_input.getInputSourceHandle(f"/user/hand/{h}") for h in HANDS}
        sets = (openvr.VRActiveActionSet_t * 1)()
        sets[0].ulActionSet = vr_input.getActionSetHandle(ACTION_SET)
        self._action_sets = sets
        self.input = vr_input

    def close(self) -> None:
        if self.vr is None:
            return
        if self.overlay is not None:
            for handle in self._handles:
                try:
                    self.overlay.destroyOverlay(handle)
                except Exception:               # noqa: BLE001
                    pass
        self._handles.clear()
        try:
            self.vr.shutdown()
        except Exception as exc:                # noqa: BLE001
            log.info("断开 SteamVR 时出错：%s", exc)
        self.vr = self.system = self.overlay = self.input = None

    # ---------- 系统事件 / 设备 ----------
    def adapter_index(self) -> int:
        """SteamVR 合成器用的显卡序号（DXGI）；问不到返回 -1。"""
        try:
            return int(self.system.getDXGIOutputInfo())
        except Exception as exc:                # noqa: BLE001 - 退回系统默认显卡
            log.info("查询 SteamVR 使用的显卡失败：%s", _describe(exc))
            return -1

    def quit_requested(self) -> bool:
        """SteamVR 要退出了。回一声，让它别等我们。"""
        event = self.vr.VREvent_t()
        quitting = False
        while self.system.pollNextEvent(event):
            if event.eventType == self.vr.VREvent_Quit:
                self.system.acknowledgeQuit_Exiting()
                quitting = True
        return quitting

    def poses(self) -> tuple[list[list[float]] | None, dict[str, tuple | None]]:
        """（头显的 3x4 矩阵, {手: 位置}）；没有有效跟踪的是 None。"""
        openvr = self.vr
        poses = (openvr.TrackedDevicePose_t * openvr.k_unMaxTrackedDeviceCount)()
        self.system.getDeviceToAbsoluteTrackingPose(
            openvr.TrackingUniverseStanding, 0.0, poses)

        def matrix(index: int) -> list[list[float]] | None:
            if index >= openvr.k_unMaxTrackedDeviceCount or not poses[index].bPoseIsValid:
                return None
            m = poses[index].mDeviceToAbsoluteTracking
            return [[float(m[r][c]) for c in range(4)] for r in range(3)]

        hands: dict[str, tuple | None] = {}
        for hand, role in (("left", openvr.TrackedControllerRole_LeftHand),
                           ("right", openvr.TrackedControllerRole_RightHand)):
            found = matrix(self.system.getTrackedDeviceIndexForControllerRole(role))
            hands[hand] = None if found is None else tuple(row[3] for row in found)
        return matrix(openvr.k_unTrackedDeviceIndex_Hmd), hands

    def frame_head(self) -> list[list[float]] | None:
        """眼前这帧画面是按头在哪、朝哪画的。

        `poses()` 是「此刻」，转头时和画面差着几十毫秒，译文会贴歪。游戏用的不是站立
        坐标系、或取不到时，退回 `poses()`。
        """
        openvr = self.vr
        try:
            compositor = openvr.VRCompositor()
            if compositor.getTrackingSpace() == openvr.TrackingUniverseStanding:
                pose, _game = compositor.getLastPoseForTrackedDeviceIndex(
                    openvr.k_unTrackedDeviceIndex_Hmd)
                if pose.bPoseIsValid:
                    m = pose.mDeviceToAbsoluteTracking
                    return [[float(m[r][c]) for c in range(4)] for r in range(3)]
        except Exception as exc:                # noqa: BLE001
            log.debug("取不到画面那一刻的头部位置：%s", exc)
        return self.poses()[0]

    def hand_matrices(self) -> dict[str, list[list[float]] | None]:
        """{手: 3x4 矩阵}（站立坐标系）；手柄的 -z 是它指着的方向。"""
        openvr = self.vr
        poses = (openvr.TrackedDevicePose_t * openvr.k_unMaxTrackedDeviceCount)()
        self.system.getDeviceToAbsoluteTrackingPose(
            openvr.TrackingUniverseStanding, 0.0, poses)
        found: dict[str, list[list[float]] | None] = {}
        for hand, role in (("left", openvr.TrackedControllerRole_LeftHand),
                           ("right", openvr.TrackedControllerRole_RightHand)):
            index = self.system.getTrackedDeviceIndexForControllerRole(role)
            if index >= openvr.k_unMaxTrackedDeviceCount or not poses[index].bPoseIsValid:
                found[hand] = None
                continue
            m = poses[index].mDeviceToAbsoluteTracking
            found[hand] = [[float(m[r][c]) for c in range(4)] for r in range(3)]
        return found

    def aim_matrices(self) -> dict[str, list[list[float]] | None]:
        """{手: 3x4 矩阵}，-z 是食指指出去的方向（SteamVR 的指尖姿态，和游戏里的激光一致）。

        手势要看按键时由 `buttons()` 刷新动作状态；没绑到姿态（旧的自定义绑定）就拿
        手柄原始朝向下压一个固定角度顶上。
        """
        up, out = self.aim_trim
        found = self._tip_matrices()
        if not (up or out):
            return found
        return {hand: None if m is None else trimmed(m, up, out if hand == "right" else -out)
                for hand, m in found.items()}

    def _tip_matrices(self) -> dict[str, list[list[float]] | None]:
        raw = self.hand_matrices()
        if self.input is None:
            return {hand: None if m is None else pitched(m, FALLBACK_TILT_DEG)
                    for hand, m in raw.items()}
        self.input.updateActionState(self._action_sets)
        found: dict[str, list[list[float]] | None] = {}
        for hand, matrix in raw.items():
            if matrix is None:
                found[hand] = None
                continue
            try:
                data = self.input.getPoseActionDataRelativeToNow(
                    self._aim, self.vr.TrackingUniverseStanding, 0.0, self._sources[hand])
            except Exception as exc:            # noqa: BLE001 - 退回固定角度
                log.debug("读指尖姿态失败：%s", exc)
                data = None
            tip = bool(data is not None and data.bActive and data.pose.bPoseIsValid)
            if tip != self._aim_source:
                self._aim_source = tip
                log.info("VR 射线：%s", "用的是指尖姿态" if tip
                         else f"没拿到指尖姿态，手柄朝向下压 {FALLBACK_TILT_DEG:.0f} 度顶上")
            if tip:
                m = data.pose.mDeviceToAbsoluteTracking
                found[hand] = [[float(m[r][c]) for c in range(4)] for r in range(3)]
            else:
                found[hand] = pitched(matrix, FALLBACK_TILT_DEG)
        return found

    def left_eye(self) -> tuple[list[list[float]], tuple[float, float, float, float]]:
        """左眼相对头显的 3x4 矩阵，和投影的四个正切（左、右、上、下；上为负、下为正）。"""
        return self._eye(self.vr.Eye_Left)

    def right_eye(self) -> tuple[list[list[float]], tuple[float, float, float, float]]:
        return self._eye(self.vr.Eye_Right)

    def _eye(self, which: int) -> tuple[list[list[float]], tuple[float, float, float, float]]:
        m = self.system.getEyeToHeadTransform(which)
        eye = [[float(m[r][c]) for c in range(4)] for r in range(3)]
        left, right, top, bottom = self.system.getProjectionRaw(which)
        return eye, (float(left), float(right), float(top), float(bottom))

    def mirror_view(self, device: int, right: bool = False) -> int:
        """一只眼的画面（合成后、未畸变）的 `ID3D11ShaderResourceView*`；用完要 `release_mirror`。

        pyopenvr 包装的这两个函数把指针再取了一次地址，直接走函数表。
        """
        if sys.platform == "linux":
            return self._mirror_gl(right)
        openvr = self.vr
        compositor = openvr.VRCompositor()
        view = ctypes.c_void_p()
        error = compositor.function_table.getMirrorTextureD3D11(
            openvr.Eye_Right if right else openvr.Eye_Left, ctypes.c_void_p(device),
            ctypes.byref(view))
        if error:
            raise VrError(f"取不到 VR 画面（CompositorError {int(error)}）")
        return int(view.value or 0)

    def _mirror_gl(self, right: bool) -> int:
        """同上，给的是 OpenGL 纹理号。调之前上下文要是当前的。"""
        openvr = self.vr
        table = openvr.VRCompositor().function_table
        texture, shared = ctypes.c_uint32(), ctypes.c_void_p()
        error = table.getMirrorTextureGL(openvr.Eye_Right if right else openvr.Eye_Left,
                                         ctypes.byref(texture), ctypes.byref(shared))
        if error or not texture.value:
            raise VrError(f"取不到 VR 画面（CompositorError {int(error)}）")
        table.lockGLSharedTextureForAccess(shared)
        self._gl_shared[texture.value] = shared
        return int(texture.value)

    def release_mirror(self, view: int) -> None:
        shared = self._gl_shared.pop(view, None)
        if shared is not None:
            table = self.vr.VRCompositor().function_table
            table.unlockGLSharedTextureForAccess(shared)
            table.releaseSharedGLTexture(view, shared)
        elif view:
            self.vr.VRCompositor().function_table.releaseMirrorTextureD3D11(
                ctypes.c_void_p(view))

    def buttons(self) -> dict[str, set[str]]:
        """{手: 正按着的键}。没绑的键（这种手柄上没有）永远不在里面。"""
        found: dict[str, set[str]] = {hand: set() for hand in HANDS}
        if self.input is None:
            return found
        self.input.updateActionState(self._action_sets)
        for hand in HANDS:
            for name, action in self._buttons.items():
                data = self.input.getDigitalActionData(action, self._sources[hand])
                if data.bActive and data.bState:
                    found[hand].add(name)
            stick = self.input.getAnalogActionData(self._stick, self._sources[hand])
            if stick.bActive:
                pushed = stick_direction(stick.x, stick.y)
                if pushed:
                    found[hand].add(pushed)
        return found

    def haptic(self, hand: str, seconds: float, strength: float) -> None:
        if self.input is None:
            return
        try:
            self.input.triggerHapticVibrationAction(
                self._haptic, 0.0, seconds, 100.0, strength, self._sources[hand])
        except Exception as exc:                # noqa: BLE001 - 震不了不影响功能
            log.debug("手柄震动失败：%s", exc)

    # ---------- 叠加层 ----------
    def create_bar(self) -> int:
        return self.create_overlay(BAR_KEY, "LCSAY")

    def create_overlay(self, key: str, name: str) -> int:
        handle = self.overlay.createOverlay(key, name)
        self._handles.append(handle)
        return handle

    def _matrix(self, rows: list[list[float]]) -> Any:
        transform = self.vr.HmdMatrix34_t()
        for r in range(3):
            for c in range(4):
                transform[r][c] = float(rows[r][c])
        return transform

    def place_absolute(self, handle: int, matrix: list[list[float]], width_m: float) -> None:
        """固定在空间里（站立坐标系），转头不跟着动。"""
        self.overlay.setOverlayWidthInMeters(handle, width_m)
        self.overlay.setOverlayTransformAbsolute(
            handle, self.vr.TrackingUniverseStanding, self._matrix(matrix))

    def place_on_hand(self, handle: int, hand: str, matrix: list[list[float]],
                      width_m: float) -> bool:
        """挂在手柄上；手柄没连上返回 False。"""
        openvr = self.vr
        role = (openvr.TrackedControllerRole_LeftHand if hand == "left"
                else openvr.TrackedControllerRole_RightHand)
        index = self.system.getTrackedDeviceIndexForControllerRole(role)
        if index >= openvr.k_unMaxTrackedDeviceCount:
            return False
        self.overlay.setOverlayWidthInMeters(handle, width_m)
        self.overlay.setOverlayTransformTrackedDeviceRelative(handle, index,
                                                               self._matrix(matrix))
        return True

    def place_on_head_at(self, handle: int, matrix: list[list[float]], width_m: float) -> None:
        """相对头显任意摆放（用户拖过位置之后）。"""
        self.overlay.setOverlayWidthInMeters(handle, width_m)
        self.overlay.setOverlayTransformTrackedDeviceRelative(
            handle, self.vr.k_unTrackedDeviceIndex_Hmd, self._matrix(matrix))

    def accept_pointer(self, handle: int) -> None:
        """让仪表盘打开时的激光能点到这块叠加层（`events` 里收得到按下 / 松开）。"""
        self.overlay.setOverlayInputMethod(handle, self.vr.VROverlayInputMethod_Mouse)

    def set_sort_order(self, handle: int, order: int) -> None:
        self.overlay.setOverlaySortOrder(handle, order)

    def image_data(self, handle: int) -> tuple[int, int, bytes]:
        """回读叠加层当前的画面（RGBA）。只给自检用：确认 SteamVR 真拿到了图。"""
        size = 4096 * 4096 * 4
        buffer = (ctypes.c_ubyte * size)()
        width, height = self.overlay.getOverlayImageData(handle, buffer, size)
        return width, height, bytes(buffer[:width * height * 4])

    def create_dashboard(self, icon: Path, width_m: float) -> int:
        openvr = self.vr
        handle, thumbnail = self.overlay.createDashboardOverlay(DASHBOARD_KEY, "LCSAY")
        self._handles.append(handle)        # 缩略图随主叠加层一起销毁
        self.overlay.setOverlayWidthInMeters(handle, width_m)
        self.overlay.setOverlayInputMethod(handle, openvr.VROverlayInputMethod_Mouse)
        self.overlay.setOverlayFlag(handle, openvr.VROverlayFlags_SendVRSmoothScrollEvents, True)
        try:
            self.overlay.setOverlayFromFile(thumbnail, str(icon))
        except Exception as exc:                # noqa: BLE001
            log.info("仪表盘图标加载失败：%s", _describe(exc))
        return handle

    def place_on_head(self, handle: int, width_m: float, distance: float, drop: float,
                      side: float = 0.0) -> None:
        """固定在头显前方：`distance` 米远、低于视线中心 `drop` 米、往右 `side` 米，面朝人。"""
        openvr = self.vr
        transform = openvr.HmdMatrix34_t()
        for r in range(3):
            for c in range(4):
                transform[r][c] = 1.0 if r == c else 0.0
        transform[0][3] = side
        transform[1][3] = -drop
        transform[2][3] = -distance
        self.overlay.setOverlayWidthInMeters(handle, width_m)
        self.overlay.setOverlayTransformTrackedDeviceRelative(
            handle, openvr.k_unTrackedDeviceIndex_Hmd, transform)

    def set_alpha(self, handle: int, alpha: float) -> None:
        self.overlay.setOverlayAlpha(handle, alpha)

    def set_visible(self, handle: int, visible: bool) -> None:
        if visible:
            self.overlay.showOverlay(handle)
        else:
            self.overlay.hideOverlay(handle)

    def set_texture(self, handle: int, texture_pointer: int) -> None:
        """`texture_pointer` 是 `ID3D11Texture2D*`；Linux 上是 OpenGL 的纹理号。"""
        openvr = self.vr
        texture = openvr.Texture_t()
        texture.handle = int(texture_pointer)
        texture.eType = (openvr.TextureType_OpenGL if sys.platform == "linux"
                         else openvr.TextureType_DirectX)
        texture.eColorSpace = openvr.ColorSpace_Auto
        self.overlay.setOverlayTexture(handle, texture)

    def set_mouse_scale(self, handle: int, width: int, height: int) -> None:
        scale = self.vr.HmdVector2_t()
        scale.v[0], scale.v[1] = float(width), float(height)
        self.overlay.setOverlayMouseScale(handle, scale)

    def dashboard_shown(self, handle: int) -> bool:
        """仪表盘开着、而且当前选中的是我们这一页。"""
        return bool(self.overlay.isDashboardVisible()
                    and self.overlay.isActiveDashboardOverlay(handle))

    def dashboard_open(self) -> bool:
        return bool(self.overlay.isDashboardVisible())

    def events(self, handle: int) -> list[tuple]:
        """("move"|"down"|"up", x, y) / ("scroll", dx, dy) / ("key_done",) / ("key_closed",)。
        坐标是鼠标比例尺下的值，原点在**左下角**。"""
        openvr = self.vr
        kinds = {openvr.VREvent_MouseMove: "move", openvr.VREvent_MouseButtonDown: "down",
                 openvr.VREvent_MouseButtonUp: "up"}
        found: list[tuple] = []
        event = openvr.VREvent_t()
        while self.overlay.pollNextOverlayEvent(handle, event)[0]:
            kind = event.eventType
            if kind in kinds:
                mouse = event.data.mouse
                if kind == openvr.VREvent_MouseMove or mouse.button == openvr.VRMouseButton_Left:
                    found.append((kinds[kind], float(mouse.x), float(mouse.y)))
            elif kind in (openvr.VREvent_ScrollSmooth, openvr.VREvent_ScrollDiscrete):
                scroll = event.data.scroll
                found.append(("scroll", float(scroll.xdelta), float(scroll.ydelta)))
            elif kind == openvr.VREvent_KeyboardDone:
                found.append(("key_done",))
            elif kind == openvr.VREvent_KeyboardClosed:
                found.append(("key_closed",))
        return found

    def show_keyboard(self, handle: int, text: str, password: bool, multiline: bool,
                      prompt: str) -> None:
        openvr = self.vr
        self.overlay.showKeyboardForOverlay(
            handle,
            (openvr.k_EGamepadTextInputModePassword if password
             else openvr.k_EGamepadTextInputModeNormal),
            (openvr.k_EGamepadTextInputLineModeMultipleLines if multiline
             else openvr.k_EGamepadTextInputLineModeSingleLine),
            openvr.KeyboardFlag_Modal, prompt, _KEYBOARD_MAX, text, 0)

    def keyboard_text(self) -> str:
        # pyopenvr 自带的 getKeyboardText 传参有误，直接走函数表
        buffer = ctypes.create_string_buffer(_KEYBOARD_MAX * 4)
        self.overlay.function_table.getKeyboardText(buffer, len(buffer))
        return buffer.value.decode("utf-8", errors="replace")


def _describe(exc: BaseException) -> str:
    """pyopenvr 的异常大多没有消息，类名里带着错误码。"""
    text = str(exc).strip()
    name = type(exc).__name__.replace("InitError_", "")
    return f"{name}: {text}" if text else name
