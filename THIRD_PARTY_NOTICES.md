# 第三方组件与许可

| 组件 | 版本 | 许可 | 用途 |
|---|---|---|---|
| transcribe-cpp | 0.4.2 | MIT | Qwen3-ASR 的 C++/Python 推理运行时 |
| Qwen3-ASR-0.6B-Q8_0.gguf | Q8_0 | Apache-2.0（Qwen） | 语音识别模型，运行时下载，不随仓库分发 |
| Silero VAD v4 (ONNX) | v4 | MIT | 语音段检测；`src/lcsay/assets/silero_vad_v4.onnx` 内置 |
| onnxruntime | >=1.17 | MIT | 跑 Silero VAD |
| sounddevice | >=0.4.6 | MIT | 麦克风采集（内含 PortAudio，MIT） |
| numpy | >=1.26 | BSD-3-Clause | 音频与数值处理 |
| openai | >=1.40 | Apache-2.0 | 翻译端点客户端（OpenAI 兼容） |
| httpx | >=0.27 | BSD-3-Clause | HTTP 连接池 |
| python-osc | >=1.8 | MIT | VRChat chatbox OSC |
| PyAudioWPatch | 0.2.12.9 | MIT | 扬声器通道的 WASAPI 回环采集 |
| PySide6-Essentials / shiboken6 | 6.12.1 | **LGPL-3.0**（另有 GPL / 商业授权可选） | 界面（Qt Widgets） |
| PyInstaller | >=6.6 | GPL-2.0 with exception | 打包 exe（构建期工具，不进入运行时依赖树） |
| Noto Sans SC | Regular / Medium | **SIL OFL 1.1** | 界面字体；`src/lcsay/assets/fonts/`，运行时私有注册，不安装到系统 |

`silero_vad_v4.onnx` 取自 silero-vad v4 的官方 ONNX 导出（MIT），
为方便离线首启而随仓库提供；如需自行获取，见 README「模型」一节。

## Qt 与 PySide6（LGPL-3.0）

界面使用 **Qt 6**（© The Qt Company Ltd. 及其他贡献者）和它的 Python 绑定
**PySide6 / shiboken6**，本项目按 **GNU LGPL v3** 使用它们。许可证全文见
[`licenses/LGPL-3.0.txt`](licenses/LGPL-3.0.txt)（它在
[`licenses/GPL-3.0.txt`](licenses/GPL-3.0.txt) 之上追加许可），打包产物里放在
`_internal\licenses\`。

- **动态链接**：Qt 与 PySide6 以独立的 `.dll` / `.pyd` 文件分发（安装版与 zip 版在
  `_internal\PySide6\`、`_internal\shiboken6\`），本项目没有修改它们，也没有静态链接。
  你可以用自己编译或另外下载的同大版本文件直接替换。
- **打包时只做删减**：用不到的模块、插件和翻译文件没有带上（清单见 `packaging/qt_trim.py`）。
- **单文件 Portable 版**：同样的 DLL 打在一个 exe 里、运行时解压。想换 Qt 的话，用本仓库的
  源码和 `lcsay-portable.spec` 在自己的环境里重新打包即可。
- **源码**：<https://code.qt.io/cgit/pyside/pyside-setup.git/>（PySide6 6.12.1）、
  <https://download.qt.io/official_releases/qt/>（Qt）。
- LCSAY 自身的代码仍按 MIT 许可发布。

## 图标

`assets/lcsay.ico` / `assets/lcsay.png` / `docs/assets/lcsay-icon.png` 是本项目自己的
图形，由 `scripts/make_icon.py` 生成，随 MIT 许可分发。

`assets/github-mark.png` 是 GitHub 的官方猫头标记（OCTOCAT），只在「项目主页」按钮上
用来指回本仓库（<https://github.com/lco117/LCSAY>）；标记本身归 GitHub, Inc. 所有，
不适用本项目的 MIT 许可。构建期由同一脚本转成白色透明版 `assets/github.png`。

## 字体

界面使用 **Noto Sans SC**（SIL Open Font License 1.1），随程序分发，
许可证全文见 `src/lcsay/assets/fonts/OFL.txt`。

选它的原因：一套字形覆盖中日韩 + 拉丁，界面 7 种语言、翻译 8 种语言都能用同一套
字体；OFL 允许随程序分发与再分发。加载方式是 Windows 的
`AddFontResourceExW(FR_PRIVATE)` —— 只在当前进程生效，不写注册表、不装进系统。
