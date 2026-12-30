# Linux 版（开发中）

现在只能从源码运行，没有安装包。要求 x86_64、glibc 2.34 以上（Ubuntu 22.04、Fedora 35 起）、Python 3.13。

## 装和跑

先装系统库。

Fedora：

```bash
sudo dnf install portaudio alsa-plugins-pulseaudio xcb-util-cursor google-noto-sans-cjk-vf-fonts dejavu-sans-fonts
```

Ubuntu / Debian：

```bash
sudo apt install libportaudio2 libasound2-plugins libxcb-cursor0 libegl1 fonts-noto-cjk fonts-dejavu-core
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
- 打字翻译、复制到剪贴板
- 会话历史；VRChat 的日志和照片从 Steam 的 Proton 文件夹里读

## 还不能用的

| 功能 | 现在的表现 |
| --- | --- |
| 全局热键 | 热键列表里写明没有；用首页的按钮，或 VRChat 静音联动 |
| 自动粘贴、边说边粘贴 | 不会贴出去，译文留在剪贴板里，自己按 Ctrl+V |
| 听别人说话（扬声器通道）、只听某个程序 | 还没接 PipeWire |
| 屏幕翻译、看名牌认人 | 还不能截屏 |
| VR 头显 | 「VR 头显」页写明没有 |
| 本地翻译模型 | 下载时提示不能用 |
| Windows 自带语音、本机小模型朗读 | 没有；在线朗读还没验证 |
| 拖窗口边缘改大小 | 只能最大化，或用桌面自己的快捷键 |
| 自动更新 | 自己 `git pull` |

API Key 在 Windows 上会加密，Linux 上现在是明文存在 `config.json` 里，只有你自己的账户能读。
