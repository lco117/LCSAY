# 第三方组件与许可

| 组件 | 版本 | 许可 | 用途 |
|---|---|---|---|
| transcribe-cpp | 0.6.0 | MIT | Qwen3-ASR 的 C++/Python 推理运行时 |
| Qwen3-ASR-0.6B-Q8_0.gguf | Q8_0 | Apache-2.0（Qwen） | 语音识别模型，运行时下载，不随仓库分发 |
| cohere-transcribe-2.0-nano-Q8_0.gguf | Q8_0 | Apache-2.0（Cohere） | 可选的语音识别模型，运行时下载，不随仓库分发 |
| SenseVoiceSmall-onnx（iic/SenseVoiceSmall-onnx） | model_quant.onnx | Apache-2.0（FunAudioLLM / 阿里通义实验室） | 可选的 CPU 语音识别模型，运行时从魔搭下载，不随仓库分发 |
| Silero VAD v4 (ONNX) | v4 | MIT | 语音段检测；`src/lcsay/assets/silero_vad_v4.onnx` 内置 |
| onnxruntime | 1.32.0 | MIT | 跑 Silero VAD 与图像识别模型 |
| sounddevice | 0.5.6 | MIT | 麦克风采集（内含 PortAudio，MIT） |
| numpy | 2.5.5 | BSD-3-Clause | 音频与数值处理 |
| httpx | 0.29.0 | BSD-3-Clause | 翻译端点客户端（OpenAI 兼容）与下载 |
| mldsa | 1.0.1 | CC0-1.0 / 0BSD | 更新包的 ML-DSA-87 验签 |
| OpenCC | 1.4.2 | Apache-2.0 | 简繁转换（含词典） |
| pypinyin | 0.55.0 | MIT | 中文译文注音（含拼音词典） |
| jieba 词典（裁剪） | 0.42.1 | MIT | `assets/zh_words.txt`，拼音按词连写；见 [`licenses/jieba-MIT.txt`](licenses/jieba-MIT.txt) |
| python-osc | 1.10.3 | Unlicense | VRChat 的 OSC 收发 |
| zeroconf | 0.154.1 | **LGPL-2.1-or-later** | OSCQuery 的 mDNS 广播 |
| ifaddr | 0.2.0 | MIT | zeroconf 的依赖 |
| PyAudioWPatch | 0.2.12.9 | Apache-2.0 | 扬声器通道的 WASAPI 回环采集（内含 PortAudio，MIT） |
| PySide6-Essentials / shiboken6 | 6.12.1 | **LGPL-3.0**（另有 GPL / 商业授权可选） | 界面（Qt Widgets） |
| openvr（pyopenvr，内含 Valve 的 openvr_api） | 2.12.1401 | BSD-3-Clause | SteamVR 叠加层与手柄输入 |
| edge-tts | 7.4.2 | LGPL-3.0（部分文件 MIT） | 朗读的 Edge 引擎 |
| aiohttp 及其依赖（multidict、yarl、frozenlist、propcache、aiosignal、aiohappyeyeballs、attrs）、tabulate | 见锁文件 | Apache-2.0 / MIT | edge-tts 的依赖 |
| miniaudio（Python 绑定）与 cffi、pycparser | 1.73 | MIT / BSD-3-Clause | 解码 Edge 返回的 MP3 |
| soundfile（python-soundfile） | 0.14.0 | BSD-3-Clause | 会话历史的录音压缩与读取 |
| libsndfile（soundfile 内含，独立的 `libsndfile_x64.dll`，可自行替换；其中有 FLAC、Ogg、Vorbis、Opus、LAME、mpg123） | 1.2.2 | **LGPL-2.1-or-later**（FLAC、Ogg、Vorbis、Opus 为 BSD；LAME、mpg123 为 LGPL） | 同上；许可全文随包在 `_soundfile_data/COPYING` |
| winrt-runtime 及 winrt-Windows.*（pywinrt） | 4.2.1 / 10.0.28000 | MIT | 朗读：调用 Windows 自带语音；气泡看板：读正在播放的音乐 |
| [chibi_tts_flutter](https://github.com/kevinzhow/chibi_tts_flutter)（编成 `chibi_tts_ffi.dll`，内含 chibi-runtime、mili-tts 的中文前端、jieba 与拼音词典） | 025bf301 | Apache-2.0（依赖与词典为 MIT / Apache-2.0） | 朗读的本机小模型；见 [`licenses/chibi-tts-NOTICE.txt`](licenses/chibi-tts-NOTICE.txt) 与 [`licenses/Apache-2.0.txt`](licenses/Apache-2.0.txt) |
| PyInstaller | 6.22.3 | GPL-2.0 with exception | 打包 exe（构建期工具，不进入运行时依赖树） |

`silero_vad_v4.onnx` 取自 silero-vad v4 的官方 ONNX 导出（MIT），
为方便离线首启而随仓库提供；如需自行获取，见 [`docs/BENCHMARKS_CN.md`](docs/BENCHMARKS_CN.md)
的「模型下载」一节。

## 用户点了下载才拿的（不随安装包分发）

| 组件 | 版本 | 许可 | 用途 |
|---|---|---|---|
| transcribe-cpp 的 Vulkan 原生库 | 0.6.0 | MIT | 用显卡识别 |
| llama.cpp（Windows Vulkan 发布包） | b12855 | MIT | 跑本地翻译模型 |
| Index-Translate-2B-GGUF（`IndexTeam`） | Q3_K_M / Q4_K_M / Q5_K_M | Apache-2.0 | 本地翻译模型 |
| PP-OCRv6 small det / rec ONNX（`PaddlePaddle`） | — | Apache-2.0 | 图像识别模型 |
| CAM++ 声纹模型 ONNX（[3D-Speaker](https://github.com/modelscope/3D-Speaker)，经 sherpa-onnx 发布页分发） | — | Apache-2.0 | 说话人识别 |
| [pyannote segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0) ONNX（经 sherpa-onnx 发布页分发） | 3.0 | MIT | 判断一句里是否多人、在哪换人；第一次用扬声器通道时下载 |
| [Smart Turn](https://github.com/pipecat-ai/smart-turn) ONNX（Daily） | v3.2 | BSD-2-Clause | 判断一句话说完了没有；第一次用扬声器通道时下载 |
| [janome](https://github.com/mocobeta/janome)（含 mecab-ipadic 词典） | 0.5.2 | Apache-2.0（词典沿用 IPADIC 许可） | 日语注音；按需从 PyPI 镜像下载，不随发行包带 |
| [chibi-tts](https://huggingface.co/simulacra-inc/chibi-tts) 与 [chibi-yomi](https://huggingface.co/simulacra-inc/chibi-yomi) | f1d97065 / d76d99c3 | Apache-2.0 | 本机小模型朗读：日语 |
| [mili-tts](https://huggingface.co/kevinzhow/mili-tts)（含 mili-yomi-zh） | 71f78eee | Apache-2.0 | 本机小模型朗读：普通话 |
| VB-CABLE 驱动包（VB-Audio，[www.vb-cable.com](https://www.vb-cable.com)） | Pack46 | 捐赠软件（donationware），作者允许原样复制传播；见包内 readme.txt | 同声传译的虚拟声卡。「一键安装」下载原样的官方压缩包（先走本项目官网的原样转存，不通再回官网，两边都要对上钉死的 sha256），再打开它自己的安装程序；不静默安装、不并入本软件的安装流程。VB-CABLE 是捐赠软件，欢迎到官网支持作者 |

## Qt 与 PySide6（LGPL-3.0）

界面使用 **Qt 6**（© The Qt Company Ltd. 及其他贡献者）和它的 Python 绑定
**PySide6 / shiboken6**，本项目按 **GNU LGPL v3** 使用它们。许可证全文见
[`licenses/LGPL-3.0.txt`](licenses/LGPL-3.0.txt)（它在
[`licenses/GPL-3.0.txt`](licenses/GPL-3.0.txt) 之上追加许可），打包产物里放在
`_internal\licenses\`。

- **动态链接**：Qt 与 PySide6 以独立的 `.dll` / `.pyd` 文件分发（安装版与 zip 版在
  `_internal\PySide6\`、`_internal\shiboken6\`），本项目没有修改它们，也没有静态链接。
  你可以用自己编译或另外下载的同大版本文件直接替换。
- **图片格式插件**：安装包带 Qt 的 `qjpeg.dll`（内含 libjpeg-turbo，IJG / BSD-3-Clause；
  This software is based in part on the work of the Independent JPEG Group）和 `qwebp.dll`
  （内含 libwebp，BSD-3-Clause，© Google Inc.），用来读 jpg / webp 背景图。
- **打包时只做删减**：用不到的模块、插件和翻译文件没有带上（清单见 `packaging/qt_trim.py`）。
- **单文件 Portable 版**：同样的 DLL 打在一个 exe 里、运行时解压。想换 Qt 的话，用本仓库的
  源码和 `lcsay-portable.spec` 在自己的环境里重新打包即可。
- **源码**：<https://code.qt.io/cgit/pyside/pyside-setup.git/>（PySide6 6.12.1）、
  <https://download.qt.io/official_releases/qt/>（Qt）。
- LCSAY 自身的代码按 AGPL-3.0-only 发布（全文见仓库根目录的 `LICENSE`）。

## 图标

`assets/brand/*.svg`（图标与字标）是本项目自己画的图形；`assets/lcsay.ico` /
`assets/lcsay.png` / `docs/assets/lcsay-icon.png` 由 `scripts/make_icon.py` 从这些 SVG
生成。它们都随 AGPL-3.0-only 许可分发。

`assets/github-mark.png` 是 GitHub 的官方猫头标记（OCTOCAT），只在「项目主页」按钮上
用来指回本仓库（<https://github.com/lco117/LCSAY>）；标记本身归 GitHub, Inc. 所有，
不适用本项目的 AGPL-3.0 许可。构建期由同一脚本转成白色透明版 `assets/github.png`。

## 字体

程序不随包带字体，界面和字幕窗使用 Windows 自带字体（微软雅黑、游黑、
Malgun Gothic、Segoe UI 等，按界面语言排优先级）。
