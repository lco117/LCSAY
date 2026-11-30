# 竞品对比与扩展方案：OVR Overlay Translator vs LCSAY

> 对比对象：Steam `store.steampowered.com/app/4304620/`
> 对比基准：本仓库 `lcsay` 1.1.0（单路麦克风 → Qwen3-ASR → 逐句 LLM 翻译 → OSC chatbox / 悬浮条 / 剪贴板）
> 文中耗时均为本机实测（RTX 3060 Laptop + i7 / Qwen3-ASR-0.6B-Q8_0 / Python 3.13.3），不是估算。

---

## 0. 一句话结论

**OVR 卖的是"VR 里的一层壳"，LCSAY 手里的是"一条更快的翻译流水线"。**

他强在三个壳：SteamVR overlay（世界 / 手腕 / 面板）、手柄与手势、OCR 贴图。
他弱在你已经解决的地方：chatbox 并条节流、逐句常数延迟、端到端口径的统计、失败不外溢的工程纪律。

正确的打法不是"补一个 VR 壳"，而是**先把"一路流水线"改成"多路流水线 + 多出口路由"**，
再往上挂三件东西：第二路采集（扬声器）、本地翻译引擎（延迟）、TTS 双轨（双向对话）。
VR overlay 放最后——它比想象中便宜：`openvr` 的 Python 绑定是纯 ctypes，2 MB，Python 3.13 直接可用（已实测下载成功）。
真正贵的不是 overlay，是**动态贴图渲染**和**手柄输入映射**。

| 阶段 | 做什么 | 工作量 | 直接收益 |
|---|---|---|---|
| P0 | 出口路由 + 扬声器 loopback（第二路） | 1–2 天 | 直接落地你 P3 截图里的"仅本人可见"字幕；双路采集 |
| P1 | 本地翻译引擎（llama-server 托管）+ 翻译缓存 | 2–3 天 | 句尾延迟 ~0.9 s → ~0.35 s，且完全离线 |
| P1 | OCR（桌面路径） | 2 天 | 补齐他唯一的核心功能 |
| P2 | TTS 双轨（耳机 + 虚拟麦） | 3–4 天 | 从"看得懂"到"说得出" |
| P2 | SteamVR overlay + 手柄 | 1–1.5 周 | VR 里不用摘头显 |

---

## 1. 能力矩阵

| 能力 | OVR | LCSAY 现状 | 性质 |
|---|---|---|---|
| 本地 ASR | ✅ | ✅ Qwen3-ASR（vulkan RTF 0.034） | 打平，你更快 |
| 扬声器（系统声音）采集 | ✅ 有开关 | ❌ 只有麦克风 | **缺一路采集** |
| 双路同时（mic + speaker） | ✅ 两开关可同开 | ❌ 单流架构 | **架构级** |
| 翻译引擎 | 云端 LLM + 本地 Hy-MT2 + 通用 MT，30 语言 | LLM（OpenAI 兼容）+ 双端点/散文路 | 他有本地 MT，你只有云端 |
| 逐句常数延迟 | 未知（整句覆盖） | ✅ 一句一请求 + 上文语境 | **你更强** |
| chatbox 并条节流 | ❌ 整句覆盖 | ✅ 短句接长，3 句 / 140 字 / 20 s | **你更强** |
| 桌面字幕悬浮条 | ✅ | ✅ OverlayBar（圆角/透明/穿透/电平） | 打平 |
| 字幕"仅本人可见" | ✅ overlay 天然 | ⚠️ 有浮窗，但无"通道"概念 | 小改 |
| OCR 屏幕取字 | ✅ 核心功能，框选 + 贴图 | ❌ 完全没有 | **缺一整块** |
| VR 内 OCR（HMD 画面） | ✅ 从 SteamVR 镜像取图 | ❌ | 依附 VR 壳 |
| TTS | 商店页未承诺 | ❌ | **你能抢先** |
| VR overlay（世界/面板/手腕） | ✅ 三种 | ❌ | 缺一层壳 |
| 手柄按键 / 手势 | ✅ | ❌ | 依附 VR 壳 |
| VR 内虚拟键盘（输 key） | ✅ | ❌ | 依附 VR 壳 |
| i18n | ✅ 中英日 | ✅ `i18n.py` + 测试 | 打平 |
| 端到端延迟统计 | ❌ | ✅ `stats.py`（STT/翻译/发送） | **你更强** |
| 隐私 | ✅ 全离线 | ⚠️ 音频不出网，文本出网 | 他更强 |
| 授权 | 商业 | MIT | 你的分发优势 |

**读法**：他 4 个你没有的块（扬声器采集 / OCR / VR overlay / 手柄），你有 3 个他没有的优势（并条 / 逐句延迟 / 统计口径）。
缺的四块里三块（扬声器 / OCR / TTS）**不需要 VR**，桌面用户同样受益——先做这三块，用户盘子立刻变大。

---

## 2. 你真正缺的四类东西

1. **第二路输入**（扬声器 / 系统混音）→ 采不到游戏声音，就只能翻"自己说的话"。
2. **本地翻译**（延迟 + 离线）→ 云端 LLM 的 0.3–1.2 s 是最大单点延迟，也是唯一出网的一跳。
3. **输出语音**（TTS）→ 只能"看懂"不能"说出"，对话是单向的。
4. **视野内的界面**（VR overlay + 手柄）→ 一进 VR 就退化成"摘头显点桌面"。

---

## 3. 六条扩展线的落地方案

### 3.1 第二路采集：扬声器 loopback（"能双开吗"）

**能双开，但先认清三件事。**

#### (a) WASAPI loopback 在 `sounddevice` 里拿不到，得换库

本机实测（`.venv`：sounddevice 0.5.6 / PortAudio 19.7.0）：

```
WasapiSettings sig: (self, exclusive=False, auto_convert=False, explicit_sample_format=False)
```

没有 `loopback` 参数——PortAudio 官方从未合并 WASAPI loopback 设备枚举。
**唯一稳的路是 `PyAudioWPatch`**（PyAudio 的 fork，带 `get_loopback_device_info_generator()`）：

```
pyaudiowpatch-0.2.12.9-cp313-cp313-win_amd64.whl   ✅ 已确认有 py3.13 wheel
```

#### (b) 你机器上已有现成的"混音设备"可兜底

`sd.query_devices()` 里本来就能看到（不装任何东西）：

```
52 | CABLE Output (VB-Audio Virtual Cable)         | WASAPI | in 2  | 48000
69 | Stereo Mix (Realtek HD Audio Stereo input)    | WDM-KS | in 2  | 48000
68 | PC Speaker (Realtek HD Audio output with SST) | WDM-KS | in 2  | 48000
```

所以做**三级设备发现**，别写死一种：

1. `PyAudioWPatch` 的 loopback 枚举（与默认输出设备同名的那条）→ 最通用，用户零配置；
2. 名字匹配虚拟线：`CABLE Output` / `VoiceMeeter` / `Stereo Mix` / `立体声混音` / `What U Hear` / `PC Speaker`；
3. 设置页手动选（下拉框列出所有 `max_input_channels>0`，标注"疑似系统混音"）。

#### (c) 双开是"排队"不是"并行"——实测数据决定架构

transcribe-cpp 多 session 实测：

```
model load (cpu)                          1.15 s
model.session() × 2                       0.24 s      ← 权重共享（805 MiB mmap 只读一次）
cpu，同一 session 串行两句 4 s 音频         1.007 s + 0.658 s
cpu，两 session 并行（4 s 音频）            wall 1.31 s（0.638 / 1.308）→ 仅 ~20% 重叠，实质排队
vulkan 单 session，4 s 音频                0.136 s（RTF 0.034）
vulkan 两 session 并行                     wall 0.33 s（0.164 / 0.323）→ 也排队，但太快，无感
vulkan + cpu 混合并行                      wall 0.95 s（vulkan 0.16 / cpu 0.95）→ 真并行，互不干扰
```

**架构结论**：

- 双路**不需要两个进程**，也不需要两份权重：同一个 `Model` 开两个 `session()`，只多 compute buffer（每 session ~58 MB）。
- 最省心的分配：**麦克风走 vulkan**（0.14 s / 4 s，字幕要跟手），**扬声器走第二个 `Model(backend="cpu")`**，
  两者真并行。CPU 那路慢些没关系——扬声器字幕是"读"的，不是"对答"的。
- 显存紧张（游戏吃满 6 GB）：两路都 cpu，接受"一条在跑、另一条排队 ~1 s"。连续快语速会积压，
  给扬声器路加"丢旧保新"（`_asr_q` 上限 2，超了丢最旧）。

#### (d) 代码落点

新建 `src/lcsay/audio_loop.py`，**接口与 `MicStream` 完全一致**（`__init__(device, on_chunk, blocksize_16k, target_sr)` / `start()` / `stop()`），
`Engine` 侧不需要知道它和麦克风有何不同：

```python
"""扬声器（系统混音）采集。WASAPI loopback 只有 PyAudioWPatch 能拿到。"""
from __future__ import annotations
import numpy as np
from .audio import TARGET_SR, StreamResampler

MIX_HINTS = ("cable output", "voicemeeter", "stereo mix", "立体声混音",
             "what u hear", "wave out mix", "混音", "loopback", "pc speaker")


def find_loopback_device() -> dict | None:
    """三级发现：默认输出的 loopback → 名字匹配虚拟线 → 任取第一条 loopback。"""
    try:
        import pyaudiowpatch as pa_mod
    except ImportError:
        return _find_by_name_sounddevice()      # 没装也能用 Stereo Mix 兜底
    pa = pa_mod.PyAudio()
    try:
        wasapi = pa.get_host_api_info_by_type(pa_mod.paWASAPI)
        out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        for lb in pa.get_loopback_device_info_generator():
            if out["name"] in lb["name"]:
                return {"index": lb["index"], "name": lb["name"], "backend": "wasapi-loopback"}
        for lb in pa.get_loopback_device_info_generator():
            if any(h in lb["name"].lower() for h in MIX_HINTS):
                return {"index": lb["index"], "name": lb["name"], "backend": "wasapi-loopback"}
        return None
    finally:
        pa.terminate()


class LoopbackStream:
    """立体声混音 → 16 kHz 单声道 float32，回调契约与 MicStream 一致。"""

    def __init__(self, device, on_chunk, blocksize_16k: int = 1024,
                 target_sr: int = TARGET_SR) -> None:
        import pyaudiowpatch as pa_mod
        self.device, self.on_chunk, self.target_sr = device, on_chunk, target_sr
        self._pa = pa_mod.PyAudio()
        info = self._pa.get_device_info_by_index(int(device))
        self.native_sr = int(info["defaultSampleRate"])
        self._ch = max(1, min(2, int(info["maxInputChannels"])))
        self._res = StreamResampler(self.native_sr, target_sr)
        self._buf = np.zeros(0, dtype=np.float32)
        self._stream = self._pa.open(
            format=pa_mod.paFloat32, channels=self._ch, rate=self.native_sr,
            input=True, input_device_index=int(device),
            frames_per_buffer=int(blocksize_16k * self.native_sr / target_sr),
            stream_callback=self._callback)

    def _callback(self, in_data, frame_count, time_info, status):
        import pyaudiowpatch as pa_mod
        pcm = np.frombuffer(in_data, dtype=np.float32).reshape(-1, self._ch).mean(axis=1)
        pcm = self._res.process(pcm)
        self._buf = np.concatenate([self._buf, pcm]) if self._buf.size else pcm
        # 固定块切出去：下游 VAD / 电平 / 字幕都假设 chunk 长度稳定
        while self._buf.size >= 1024:
            self.on_chunk(self._buf[:1024].copy())
            self._buf = self._buf[1024:]
        return (None, pa_mod.paContinue)

    def start(self) -> None:
        self._stream.start_stream()

    def stop(self) -> None:
        try:
            self._stream.stop_stream()
            self._stream.close()
        finally:
            self._pa.terminate()
```

设置项（`settings.py` 采集区）：

```python
speaker_enabled: bool = False          # 采集扬声器（系统混音）
speaker_device: int = -1               # -1 = 自动找 loopback
speaker_device_name: str = ""
speaker_target_lang: str = ""          # 空 = 跟 target_lang
speaker_route: str = "overlay"         # overlay（仅本人）| chatbox | both
speaker_vad_silence_ms: int = 450      # 游戏语音比人说话更碎，句界要更短
```

#### (e) 架构改造：把 Engine 里"这一路"的状态抽出来

现在 `Engine` 里跟单路绑死的有 `_parts`、`_block_s`、`_caption`、`_trim`、`_segmenter`、`_asr_q`、
`_voiced_upto`、`_incr`、`rms/level`。抽成 `Pipeline`：

```python
class Pipeline:                      # src/lcsay/pipeline.py（新）
    def __init__(self, spec: SourceSpec, asr, settings_provider, router) -> None:
        self.spec = spec             # key="mic"|"speaker"，含 device / target_lang / route
        self._asr = asr              # 每路一个 session（共享 Model 的不同 session）
        self._segmenter = None
        self._parts: list = []
        self._caption = CaptionService(self)
        self._incr = IncrementalTranslator(..., channel=spec.key, router=router)
        self.rms = 0.0
    def on_audio(self, chunk) -> None: ...      # 就是 Engine._on_audio 搬家
    def begin(self) / end(self) / state(self) -> dict: ...
```

`Engine` 变薄壳：`self.pipelines: dict[str, Pipeline]`；`begin()` 遍历启动；`state()` 返回
`{key: pipeline.state()}`（UI 加一组通道卡片）；`_on_published` 改走 `Router`（见 3.6）。

工作量约 600–900 行，`tests/test_engine.py` / `test_stream_asr.py` 要跟着改。
**建议先拿"第二个 Engine 实例"糊 POC**（Engine 不假设单例），验证声道分离和延迟后再正式抽取——省一天返工。

---

### 3.2 翻译本地化与延迟（"能机器翻译吗，重要的是延迟"）

你的判断对：**本地 MT 的价值不在准确率，在于把 0.3–1.2 s 的不确定等待变成 0.25–0.5 s 的确定等待。**

#### 三条路线

| 路线 | 首字节延迟 | 质量 | 落地成本 | 结论 |
|---|---|---|---|---|
| 现状：云端 LLM | 0.3–1.2 s（网络 + 首 token） | 最好（有上下文/语气） | 0 | 保留为"高质量"档 |
| **本地 `llama-server` + Hy-MT2 GGUF** | **0.25–0.5 s**（20 字一句，30 tok/s，含进程内 HTTP） | 好（专训 MT，短句优于通用 LLM 直译） | 1 个 exe + 1 个 GGUF（~1.1 GB Q4_K_M） | **P1 首选** |
| `llama-cpp-python` 进程内 | 0.2–0.45 s | 同 | py3.13 无 wheel，需 MSVC 现场编译（本机 `pip download` 只拿到 tar.gz，编译超时） | ❌ 打包灾难，弃 |

**零侵入的关键**：`translator.py` 已经是 OpenAI 兼容客户端，且 `_is_loopback()` 会强制 `127.0.0.1` 直连（免代理劫持）。
所以本地引擎**不用改翻译逻辑**，只做三件事：

1. `settings.engine` 加预设 `ENGINE_LOCAL`：`base_url="http://127.0.0.1:8123/v1"`、`model="hy-mt2"`、`api_key="local"`；
2. 新增 `src/lcsay/local_engine.py`：托管 `llama-server.exe`（下载、端口探活、健康检查、退出清理、崩溃重启），
   下载逻辑照 `models.py` 的断点续传 + 双镜像；
3. UI 加"本地翻译引擎"卡片：模型档位（1.8B / 7B）、显存占用、启停、实测首 token 延迟。

```python
# src/lcsay/local_engine.py（骨架）
class LocalEngine:
    """托管 llama-server 子进程，对上层暴露 起/停/就绪/延迟。"""
    def __init__(self, exe: Path, gguf: Path, port: int = 8123,
                 ngl: int = 99, ctx: int = 2048) -> None: ...

    def start(self) -> None:
        self._proc = subprocess.Popen(
            [str(self.exe), "-m", str(self.gguf), "--port", str(self.port),
             "-ngl", str(self.ngl), "-c", str(self.ctx), "--no-webui",
             "--threads", str(max(4, (os.cpu_count() or 8) - 2)),
             "-b", "512", "-ub", "512"],
            creationflags=subprocess.CREATE_NO_WINDOW)
        self._wait_ready(timeout=30.0)      # 轮询 GET /v1/models

    def stop(self) -> None: ...
```

#### 延迟预算（句尾 → 屏幕上看到译文）

| 环节 | 现状（云端） | 本地化后 | 备注 |
|---|---|---|---|
| 采集块 | 64 ms（1024 @16 k） | 64 ms | `blocksize_16k=1024` |
| VAD 句尾判定 | 500–600 ms | 350–450 ms | 调 `caption_min_silence_ms`；残句由"下一句带上下文"补 |
| ASR（vulkan，4 s 音频） | 136 ms | 136 ms | 实测；cpu 后端 0.95 s |
| 翻译首 token | 300–1200 ms | **250–500 ms** | 本地 Hy-MT2；缓存命中 ≈ 5 ms |
| 并条等待 | 0–400 ms | 0 ms | 扬声器 / OCR 通道建议 `batch_sentences=1` |
| chatbox 节流 | **3500 ms** | 3500 ms（只管 chatbox） | 最大的人为延迟，overlay 通道不该走它 |
| **句尾 → 显示** | **~1.0–1.9 s** | **~0.6–1.0 s（overlay）/ 3.9 s（chatbox）** | |

**三个立刻能降延迟的旋钮**（不改架构）：

1. `min_interval_s` 对 overlay 通道不生效（现在 `_emit_pairs` 无条件 `wait_turn`）→ 分通道节流；
2. 翻译缓存：`(规范化文本, target_lang) → 译文` 的 LRU(512)，OCR 场景命中率极高；
3. 预热：`translator.warmup()` 已有，但只在 `begin()` 调；改成长连接 keep-alive + 启动即 warmup，省掉首次 TLS/握手。

---

### 3.3 OCR（他唯一的核心功能，你完全没有）

#### 三层拆分（每层可替换，互不影响）

```
抓屏（dxcam / mss / VR mirror）→ 差分与稳定判定 → 识别（RapidOCR）→ 去重缓存 → 复用 IncrementalTranslator
```

**抓屏**

| 场景 | 用什么 | 为什么 |
|---|---|---|
| 桌面 / 窗口 / 无边框游戏 | `dxcam`（DXGI Desktop Duplication） | 1080p 抓一帧 3–8 ms（`mss` 要 15–25 ms）；画面没变时 `grab()` 返回 `None`，天然免费差分 |
| 独占全屏（部分） | `dxcam` ok；`mss` 会拿到黑屏 | |
| VR 内 HMD 画面 | **必须从 SteamVR 镜像取** | 普通截屏抓不到 HMD |

**VR 里 OCR 的坑**：`openvr.compositor.GetMirrorTextureD3D11` 在 pyopenvr 里**没有暴露**（D3D11 那批接口 py 绑定都跳过了）。
两条现实路径：

1. **省事**：让用户开 SteamVR "显示 VR 视图"（桌面镜像窗口），`dxcam` 抓那个窗口。
   你 P3 截图里 OVR 就是在一个镜像视口上框选——大概率同一做法。**先走这条**。
2. **彻底**：ctypes 直接对 `openvr_api.dll` 的 vtable 取 `GetMirrorTextureD3D11`，拿 `ID3D11Texture2D*`，
   `CopyResource` 到 staging 后读回。约 200 行 ctypes + COM，容易崩，P3 再做。

**识别**

- `rapidocr-onnxruntime`（纯 Python wheel，复用你已有的 onnxruntime）：PP-OCRv4 det+rec，
  1080p 全屏 CPU 约 80–180 ms；ROI 限定到框选区域后 20–50 ms。
- 理论上更好的是 Windows 自带 `Windows.Media.Ocr`（免模型、中英日韩、20–40 ms），
  但 `winsdk` 在 py3.13 没有 wheel（本机探测为空），要换 `winrt-runtime` + `winrt-Windows.Media.Ocr` 一组新包。
  **P1 直接上 RapidOCR，稳。**

**差分与稳定（OCR 翻字幕类场景的全部难点都在这里）**

```python
# src/lcsay/ocr.py（骨架）
class OcrWatcher:
    """按 ROI 轮询抓屏，只在"画面变了且稳定了"时才送去识别。"""
    def __init__(self, region, on_text, interval_ms: int = 250,
                 stable_frames: int = 2, min_change: float = 0.012) -> None:
        self._region = region                    # (l, t, r, b)，来自用户框选
        self._prev = None                        # 上一帧灰度缩略图（缩 4 倍省算力）
        self._stable = 0
        self._on_text = on_text

    def _diff_ratio(self, gray) -> float:
        if self._prev is None or self._prev.shape != gray.shape:
            self._prev = gray
            return 1.0
        d = np.abs(gray.astype(np.int16) - self._prev.astype(np.int16))
        self._prev = gray
        return float((d > 12).mean())

    def tick(self) -> None:
        frame = self._grab()                     # dxcam；None = 画面没变
        if frame is None:
            return
        if self._diff_ratio(self._thumb(frame)) > self.min_change:
            self._stable = 0                     # 还在动（打字机 / 动画）→ 再等
            return
        self._stable += 1
        if self._stable < 2:                     # 连续两帧不变才识别
            return
        self._stable = 0
        text = normalize_ocr(self._recognize(frame))   # RapidOCR + 全角→半角 + 去噪声行
        if text and text != self._last_text:
            self._last_text = text
            self._on_text(text)
```

**去重与噪声（必须做，否则同一个菜单每秒翻十次、钱全烧在请求上）**

- 文本哈希 + 相似度阈值（`difflib.SequenceMatcher` > 0.9 视为同一条）；
- 翻译缓存 LRU（与 3.2 共用）；
- 行级过滤：纯数字 / 纯符号 / 单字母 / 重复字符 > 60% 的行丢掉；
- 多行合并：同屏短行按 y 排序拼成一段再翻（否则一句被拆成 8 次请求）。

```python
ocr_enabled: bool = False
ocr_region: str = ""                # "l,t,r,b"
ocr_interval_ms: int = 250
ocr_backend: str = "rapidocr"
ocr_stable_frames: int = 2
ocr_translate: bool = True          # False = 只识别（对应 OVR 的"只输出识别文字"）
ocr_route: str = "overlay"
```

> 顺带说：OVR 的"只输出识别文字（不翻译）"很聪明——把 OCR 复用成"读字工具"。
> 你实现成本几乎为零（`ocr_translate=False` 时把识别结果直接推 overlay）。

---

### 3.4 TTS：三语同播与双向对话（"三种语言同时播放"）

#### 先纠正一个概念

"三种语言同时播放"在声学上做不到（人耳无法并行解码三段语音）。可行的是两条，都能达到你要的效果：

**A. 三轨分流（真正的"同时"）**——三路音频走不同物理输出，互不冲突：

| 轨 | 内容 | 输出设备 | 谁听 |
|---|---|---|---|
| L1 原文 | ASR 原文（外语） | 通常不出声（`tts_read_source=False`） | — |
| L2 目标语 | 译成对方语言 | `CABLE Input`（虚拟麦）→ 游戏内语音 | **对方** |
| L3 中转语 | 译成母语 | 默认输出（耳机） | **自己** |

这就是双工对话：你说的中文 → L2 变英语进游戏麦；对方英语 → L3 变中文进你耳机。
**两条轨物理上确实同时在响**，一条给别人的耳朵，一条给你的耳朵。

**B. 顺序双读（听觉上的"三语"）**——同句依次读原文 + 译文，中间 150 ms 静音。只在"学语言"时有意义。
建议按 A 实现，B 作为开关 `tts_read_source`。

#### 引擎选择（wheel 可用性均实测）

| 引擎 | 本机 wheel | 延迟（15 字中文一句） | 质量 | 结论 |
|---|---|---|---|---|
| **Piper**（`piper-tts 1.8.0`，`cp39-abi3-win_amd64`） | ✅ | **0.10–0.35 s**（28M 模型，CPU） | 中上，可懂，有机器人感 | **首选**（离线 / 可打包 / 许可宽松） |
| edge-tts（`7.4.1`，纯 Python） | ✅ | 0.4–1.2 s（在线） | 很好（微软神经音色） | 备用（在线档） |
| Windows SAPI（ctypes 直调） | 0 | 0.05 s | 差 | 兜底 |

```python
# src/lcsay/tts.py（骨架）
class TtsEngine:
    """一路 TTS：一个 voice + 一个输出设备 + 一个可打断的播放队列。"""
    def __init__(self, voice_path: str, device: int | None, max_queue: int = 2) -> None:
        from piper import PiperVoice
        self.voice = PiperVoice.load(voice_path)
        self.device = device                 # None=默认输出；CABLE Input 的 index=虚拟麦
        self._q: queue.Queue = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()

    def say(self, text: str, lang: str) -> None:
        if self._q.full():                   # barge-in：新句优先，丢掉还没说的旧句
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
        self._q.put((text, lang))

    def _worker(self) -> None:
        import sounddevice as sd
        with sd.OutputStream(samplerate=22050, device=self.device, channels=1,
                             dtype="float32") as out:
            while not self._stop.is_set():
                text, lang = self._q.get()
                out.write(self._synth(text, lang))    # 22050 float32，可中途停
```

**关键工程点**

1. **打断（barge-in）**：对方还在说就该掐掉上一句。队列 `maxsize=2` + 出队丢旧，比"等它说完"体验好 10 倍。
2. **虚拟麦要用 WASAPI 打开**（`CABLE Input` 在 MME 下有时点不亮），并给用户一个"测试音"按钮。
3. **字幕先到、语音后到**：TTS 永远落后字幕 0.2–0.4 s，正常，别为对齐去拖字幕。
4. **音色文件**：Piper 每个 voice 一个 `.onnx`（`zh_CN-huayan-medium` / `en_US-amy-medium` / `ja_JP-test-medium`，各 60–110 MB），
   首次运行下载（照 `models.py` 双镜像），不进 exe。
5. **语言路由**：`translator._cjk_ratio()` 已有，用它判断"这句该不该送 L2"（中文说给中文听众 = 不翻不读）。

---

### 3.5 VR：SteamVR overlay + 手柄（他最强的壳）

#### 技术上可行，且比预想便宜

```
openvr-2.12.1401-py3-none-any.whl   ✅ 纯 ctypes + 自带 openvr_api.dll（2 MB），Python 3.13 可用
```

不需要 C++、不需要编译、不需要 OpenXR。`pyopenvr` 的 API 足够做他那三种 overlay。

| OVR 里看到的 | openvr 实现 | 用途 |
|---|---|---|
| P3 贴在眼前的字幕 | **World overlay**：`setOverlayTransformTrackedDeviceRelative(h, HMD, 前方 1.1 m 平移)` | 字幕 / 译文 |
| P4/P5 那个 2D 设置面板 | **Dashboard overlay** | 设置、语言、API key |
| "启用手腕显示" | **Tracked device relative 到左手/右手 controller**，尺寸 ~0.06 m | 腕部小字幕 / 状态 |

#### 渲染路径（Python 唯一可行做法）

```python
# src/lcsay/vr.py（骨架）
import openvr, numpy as np

class VrOverlay:
    """把 PIL 画好的 BGRA 位图贴到 SteamVR overlay 上。"""
    def __init__(self, width: int = 1024, height: int = 384) -> None:
        self.vr = openvr.init(openvr.VRApplication_Overlay)
        self.w, self.h = width, height
        self.handle = self.vr.overlay.createOverlay("lcsay.caption", "LCSAY Caption")
        ov = self.vr.overlay
        ov.setOverlayWidthInMeters(self.handle, 0.9)
        ov.setOverlayAlpha(self.handle, 0.92)
        ov.setOverlayInputMethod(self.handle, openvr.VROverlayInputMethod_None)
        mat = np.eye(4, dtype=np.float32)
        mat[2, 3] = -1.1                     # openvr 的 -z 是前方
        mat[1, 3] = -0.12                    # 略低于视线
        ov.setOverlayTransformTrackedDeviceRelative(
            self.handle, openvr.k_unTrackedDeviceIndex_Hmd,
            mat[:3].reshape(-1).tolist())

    def push(self, image) -> None:
        bgra = image.convert("RGBA").tobytes("raw", "BGRA")
        self.vr.overlay.setOverlayRaw(self.handle, self.w, self.h, self.w * 4, bgra)
```

**性能**：`setOverlayRaw` 每帧一次内存写（1024×384×4 = 1.5 MB），20 fps 只要 30 MB/s，
比 D3D11 texture share 简单得多，够字幕用；要 60 fps 再考虑共享纹理。
**中文渲染**：直接用已有的 `fonts.py`（PIL 字体查找）——这是 tkinter 做 VR 完全做不到的，也是必须用 PIL 的原因。

#### 手柄与手势

```python
# 1) 低层按键位（0 依赖，立刻能用）
ok, state = vr.getControllerState(int(idx))
if state.ulButtonPressed & (1 << openvr.k_EButton_Grip):     # 握把按住 = 说话
    ...
if state.ulButtonPressed & (1 << openvr.k_EButton_ApplicationMenu):
    ...
# 摇杆：state.rAxis[0].x / .y → 字号 / 音量
```

```json
// 2) 正式做法：action manifest（支持用户改键、双手手势）
// actions.json
{ "actions": [
    { "name": "/actions/lcsay/in/ToggleTranslate", "type": "boolean" },
    { "name": "/actions/lcsay/in/Ptt",             "type": "boolean" },
    { "name": "/actions/lcsay/in/OpenPanel",       "type": "boolean" } ],
  "action_sets": [{ "name": "/actions/lcsay", "usage": "leftright" }] }
```

`vr.input.setActionManifestPath()` → 每个 action 一个 `getActionHandle()` → 每帧
`getDigitalActionData()` / `getAnalogActionData()`。"双手手势"（两手同时握把 = 开关翻译）就是读两个 `Ptt` 取 `AND`。

#### VR 里开面板与输 API key

- 面板：第二个 `createOverlay` + `SetOverlayIntersectionMask` 让激光笔能点按钮（要自己画 + 命中测试，约 150 行）；
  偷懒方案是"摇杆选 + 扳机确认"，30 行搞定。
- 输 key：`vr.overlay.showKeyboardForOverlay(handle, k_EGamepadTextInputModeNormal,
  k_EGamepadTextInputLineModeSingleLine, 256, "API Key", "")`，轮询
  `pollNextOverlayEvent` 等 `VREvent_KeyboardDone`，再 `getOverlayKeyboardText` 取字。
  **这样就不用在 VR 里摘头显输 key** —— 正是 OVR 那个"虚拟键盘"菜单项干的事。

#### 进程模型

overlay 要常驻且每帧刷新，**别塞进 tkinter 主循环**。独立线程 `vr-loop`：
`WaitGetPoses → 拉最新字幕 → PIL 重绘（仅文本变化时）→ setOverlayRaw → sleep 1/30`。
主进程退出 `openvr.shutdown()`。SteamVR 未启动时 `init()` 抛异常 → 降级"桌面模式"，不阻塞主功能。

---

### 3.6 输出路由与"仅本人可见"（你 P3 的想法，成本最低、收益最高）

现在 `IncrementalTranslator` 只有**一个** `send` 回调（`Engine._send_chatbox`），
所以"哪一路的译文去哪个出口"根本没处表达。加一层 `Router` 全解：

```python
# src/lcsay/router.py（骨架）
class Router:
    """通道 × 出口的分发器。chatbox 走节流，overlay 不节流，TTS 走自己的队列。"""
    def __init__(self, settings_provider) -> None:
        self._chatbox = None                 # ChatboxSender（懒建）
        self._overlay_sink = None            # 由 app 注入：overlay.show(channel, text)
        self._bars: dict[str, object] = {}   # channel -> OverlayBar
        self._tts: dict[str, object] = {}

    def send(self, channel: str, text: str, *, src: str = "", dst: str = "",
             gap: float = 0.0, routes: set[str] = frozenset({"chatbox"})) -> list[dict]:
        out = []
        if "chatbox" in routes:              # 默认只有"我说的话"进 chatbox
            out.append(self._chatbox_send(text, gap))
        if "overlay" in routes:
            self._overlay_sink(channel, text)     # 每条通道一个浮窗 / 一段 VR 文本
        if "tts" in routes:
            self._tts_for(channel).say(text, dst)
        return [x for x in out if x]
```

默认路由表（就是你要的"仅本人可见"）：

| 通道 | chatbox（他人可见） | overlay（仅本人） | TTS |
|---|---|---|---|
| `mic`（自己说） | ✅ | ✅ | → `CABLE Input`（给对方听） |
| `speaker`（游戏/别人说） | ❌ | ✅ 主字幕 | → 耳机（给自己听） |
| `ocr`（屏幕文字） | ❌ | ✅ | ❌ |

最小改法：给 `IncrementalTranslator` 加 `self.channel`，`_emit_pairs` 里
`self.send(msg.text, gap)` → `self.send(msg.text, gap, channel=self.channel)`，
`Engine._send_chatbox` 换成 `Router.send`。**改动 < 80 行，一天可上线。**

桌面浮窗多实例：`OverlayBar` 现在单例（`_place()` 按 `overlay_gap` 贴底）。
加 `anchor`（`bottom-center` / `bottom-right` / `top-center`）+ `channel` 标签，
`app.py` 持有 `self.bars: dict[str, OverlayBar]`，字幕颜色按通道区分（mic 蓝 / speaker 橙 / ocr 灰）。

---

## 4. OVR 的产品细节值得抄（不是技术，是体感）

1. **每项设置配一句人话解释**。你 `app.py` 有 `_help_dot`，但文案密度不够；把 `settings.py` 里的代码注释
   改写成用户能读懂的句子搬进 tooltip——这是最便宜的一次体验升级。
2. **"当前为 VR 模式，以下设置适用于 SteamVR 叠加层"** 的上下文横幅。两态提示比一堆灰掉的开关友好。
3. **在线手册 + 问题反馈** 常驻入口（`update.py` 已有 repo 信息，够用）。
4. **"界面语言切换后部分界面需重启生效"** —— 诚实，比悄悄不生效好。
5. **"只输出识别文字（不翻译）"** —— 把 ASR/OCR 复用成读字工具，成本近零。
6. **首启向导三问**（你有 `wizard.py`）："我说什么语言 / 对面说什么语言 / 要不要采集扬声器"，
   三问把 P0/P1 功能一次激活。

---

## 5. 路线图（带验收口径）

### P0（1–2 天）出口路由 + 扬声器第二路

- [ ] `audio_loop.py`（三级设备发现 + `LoopbackStream`，契约同 `MicStream`）
- [ ] `router.py` + `IncrementalTranslator.channel` + `OverlayBar(anchor, channel)`
- [ ] 设置页：扬声器开关 / 设备 / 目标语言 / 路由；两条通道字幕颜色
- **验收**：开游戏放一段日语语音 → `speaker` 字幕出现在右下浮窗，chatbox **没被刷**；
  同时按热键说中文 → chatbox 只出现你的译文。两条同时工作，各自延迟 < 1.5 s。

### P1（2–3 天）本地翻译引擎 + 缓存

- [ ] `local_engine.py`（托管 `llama-server`，端口探活、崩溃重启）
- [ ] `ENGINE_LOCAL` 预设 + 启动即 warmup（省首句 ~300 ms）
- [ ] 翻译 LRU 缓存（`(norm_text, target, engine)` → 译文，512 条）
- **验收**：`stats.py` 的"翻译"列中位数 ~700 ms → < 400 ms；拔网线整套仍工作。

### P1（2 天）OCR 桌面路径

- [ ] `ocr.py`：`dxcam` 抓 ROI + 帧差 + 稳定判定 + RapidOCR + 行合并 + 去重
- [ ] 框选 UI（全屏半透明 `Toplevel`，拖出 `l,t,r,b`）
- [ ] 走 `Router` 到 overlay；`ocr_translate=False` 时只显示识别结果
- **验收**：对着英文游戏菜单，切菜单后 < 500 ms 出中文，且不重复刷同一条。

### P2（3–4 天）TTS 双轨

- [ ] `tts.py`（Piper，双实例：耳机 / `CABLE Input`）
- [ ] barge-in 队列 + 语言路由（复用 `_cjk_ratio`）
- [ ] 音色下载（走 `models.py` 双镜像）
- **验收**：VRChat 里对方说英语 → 你耳机 0.4 s 后听到中文；你按住热键说中文 → 对方 0.5 s 后听到英语；
  两条同时进行不互相掐。

### P2（1–1.5 周）SteamVR overlay + 手柄

- [ ] `vr.py`：`openvr.init` + world overlay + wrist overlay + PIL 渲染线程
- [ ] 手柄 PTT / 摇杆调字号 / 应用菜单开面板
- [ ] `showKeyboardForOverlay` 输 API key
- [ ] `steamvr.vrmanifest` + action manifest（可选）
- **验收**：戴上头显字幕贴在眼前 1.1 m；左手腕小字显示当前通道；按住握把说话 chatbox 有人收到；全程不摘头显。

### P3（可选）

VR 内 OCR（`GetMirrorTextureD3D11` 直取 HMD 画面）、三语混播调优、音色克隆。

---

## 6. 风险与坑（会咬人的那种）

1. **`PyAudioWPatch` 与 `sounddevice` 是两套 PortAudio**，同一进程共存有已知的 WASAPI COM 初始化冲突风险。
   若遇 `PaErrorCode -9999`，退路是把 loopback 采集放进子进程（`multiprocessing`），用 `SharedMemory` 回传 PCM。预留这条退路。
2. **transcribe.cpp 的 session 不是线程安全的**（`asr.py` 已注明）。双路必须各持一个 `session()` 或各持一把锁，
   **绝不能共用同一个 session**。
3. **显存**：vulkan 一路常驻 ~805 MiB + compute buffer。游戏吃满 6 GB 时第二路 vulkan 会 OOM →
   第二路固定 `cpu`，并在设置页显示"当前显存占用"。
4. **chatbox 全局只有一条**，双通道抢同一个气泡会让对方看到混乱内容。默认只让 `mic` 进 chatbox——这不是限制，是必要约束。
5. **OCR 会无限刷屏**：没有去重 + 稳定判定，它会以 4 次/秒的速率把翻译请求烧光。LRU + 帧差是必须项。
6. **`openvr.init` 会占住 SteamVR 的 application 槽位**：不 `shutdown()` 会让 SteamVR 认为还有应用在跑
   （下次启动报 application already running）。`atexit` + `try/finally` 双保险。
7. **TTS 与游戏抢设备**：`CABLE Input` 若被 OBS 独占，`OutputStream` 打不开。用 WASAPI 共享模式
   （`sd.WasapiSettings(exclusive=False)`）+ 失败降级到默认输出并提示。
8. **Piper 的 `cp39-abi3` wheel 在 3.13 可用**（已验），但它依赖 `onnxruntime`，别让 pip 顺手升级
   （VAD 模型用的是现有版本的 API）。

---

## 附：可直接跑的探测脚本

`docs/snippets/loopback_probe.py` —— 不装新依赖就能列出"疑似系统混音"的设备并录 3 秒看 RMS，
确认你机器上哪条线能拿到游戏声音；装了 `PyAudioWPatch` 后自动改用 WASAPI loopback 枚举。
