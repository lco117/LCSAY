# Linux 版（开发中）

能打成 AppImage（一个文件，双击就能跑），还没有正式发布。测试包在 GitHub 的
[构建页面](https://github.com/lco117/LCSAY/actions/workflows/linux.yml?query=branch%3Afeat%2Flinux+is%3Asuccess)：登录后点开最新一次运行，
在最下面的 Artifacts 里下载，解压出来就是（保留 14 天）。也可以自己打包，或者从源码运行。
要求 x86_64、glibc 2.35 以上（Ubuntu 22.04、Fedora 36 起）。

## 用 AppImage

```bash
chmod +x LCSAY-*-x86_64.AppImage
./LCSAY-*-x86_64.AppImage
```

提示 `Cannot mount AppImage` 就是系统没装 FUSE：装上 `fuse3`，或者在命令前加 `APPIMAGE_EXTRACT_AND_RUN=1`。

它自带 Python 和 Qt。听别人说话要用系统里的 `pactl` 和 `parec`，多数桌面都装着；没有就装 `pulseaudio-utils`（Arch 上是 `libpulse`）。
麦克风走 ALSA，要装着 `pipewire-alsa` 或 `alsa-plugins-pulseaudio`（Ubuntu 上是 `libasound2-plugins`）。

自己打包：先按下面装好源码环境，再装 `squashfs-tools`，然后运行：

```bash
PYTHON=.venv/bin/python scripts/build_appimage.sh
```

在哪个系统上打，就只能在同样新或更新的系统上跑；要给别人用，请在 Ubuntu 22.04 上打。

## 从源码跑（Python 3.13）

先装系统库。

Fedora：

```bash
sudo dnf install portaudio pulseaudio-utils alsa-plugins-pulseaudio xcb-util-cursor google-noto-sans-cjk-vf-fonts dejavu-sans-fonts
```

Ubuntu / Debian：

```bash
sudo apt install libportaudio2 pulseaudio-utils libasound2-plugins libxcb-cursor0 libxcb-xtest0 libxcb-xinput0 libegl1 fonts-noto-cjk fonts-dejavu-core
```

再装 Python 依赖并启动：

```bash
python3.13 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-lock-linux.txt
.venv/bin/pip install -e . --no-deps --no-build-isolation
.venv/bin/lcsay
```

Wayland 桌面上默认走 XWayland，这样悬浮条和字幕才能置顶、摆到指定位置；要换就自己设 `QT_QPA_PLATFORM`。

设置、模型和历史记录在 `~/.local/share/LCSAY`（设了 `XDG_DATA_HOME` 就在它下面）。

## 能用的

- 麦克风 → 识别 → 翻译 → VRChat 气泡
- 听别人说话（扬声器通道）：听整个系统、听某个播放设备，或只听 VRChat 等指定程序。PipeWire 和 PulseAudio 都行
- 全局热键（含按住说话、鼠标侧键）、自动粘贴、边说边粘贴，见下面的限制
- 打字翻译、复制到剪贴板
- 屏幕翻译、看名牌认人，见下面的说明
- VR 头显（SteamVR）：代码写好了，**还没有在真的 SteamVR 上试过**，见下面的说明
- 会话历史；VRChat 的日志和照片从 Steam 的 Proton 文件夹里读

### 热键和粘贴的限制

X11 桌面上没有限制。Wayland 桌面上，系统只让它们在走 XWayland 的窗口里生效：

- VRChat 走 Proton，默认就是这种窗口，焦点在游戏里时可以用。
- 焦点在原生 Wayland 窗口（不少浏览器、终端）里时，热键收不到，也贴不进去；说完的句子留在剪贴板里，自己按 Ctrl+V。
- 有的桌面第一次粘贴时会问要不要允许控制键盘，要点允许。

另外，终端里粘贴用的是 Ctrl+Shift+V，自动粘贴发的是 Ctrl+V，贴不进去。键盘布局只装了俄语这类没有拉丁字母的，
很多程序认不出 Ctrl+V；再加一个英语布局就好。

### 截屏

- X11 桌面上直接读屏幕，不用设置。
- Wayland 桌面上，框选翻译要请桌面截一张图（`xdg-desktop-portal` 的截图接口，GNOME 和 KDE 自带）。
  第一次会问要不要允许，点允许；没同意过又想用，到系统设置的应用权限里打开。截出来的图片用完就删。
  sway、Hyprland 这类要装着对应的 `xdg-desktop-portal-wlr` / `xdg-desktop-portal-hyprland`。
- 看名牌认人只读 VRChat 自己的窗口，不走上面的截图，也不会弹窗；窗口被挡住也能看，最小化时不行。
  用 gamescope 套着玩时看不到它的窗口。

### VR 头显

跟着 SteamVR 走，画面用 OpenGL 传给它，所以界面要走 X11 / XWayland（默认就是），别把 `QT_QPA_PLATFORM` 设成 `wayland`。
Monado、WiVRn 这类不经过 SteamVR 的没有支持。VR 里的框选翻译要向 SteamVR 要眼前的画面，最没把握的是这一步：
要不到时会提示，别的 VR 功能不受影响。

### 本地翻译模型

和 Windows 一样，在「翻译」页点下载就行。显卡加速走 Vulkan，要装着显卡的 Vulkan 驱动（玩得了 VRChat 就有）；
没有时会用 CPU，也能翻，只是占 CPU（测试机上一句约 1 秒）。少数精简系统还要装 `libgomp`（Ubuntu 上是 `libgomp1`）。

## 还不能用的

| 功能 | 现在的表现 |
| --- | --- |
| 「监听来源」的程序列表 | 只列正在出声的程序；没在出声的先让它响一下再点开列表 |
| 「测试声音」 | 总是从默认播放设备放出来，不跟着选的监听设备走 |
| 把别的程序的声音送进 VB-CABLE | 没有 |
| Windows 自带语音、本机小模型朗读 | 没有；在线朗读还没验证 |
| 拖窗口边缘改大小 | 只能最大化，或用桌面自己的快捷键 |
| 自动更新 | 源码自己 `git pull`；AppImage 自己换新文件 |
| 中文输入法 | 软件自己的输入框走 ibus 接口；fcitx5 也支持这个接口，但还没实测过 |

API Key 在 Windows 上会加密，Linux 上现在是明文存在 `config.json` 里，只有你自己的账户能读。
