---
license: apache-2.0
base_model: Qwen/Qwen3-ASR-1.7B
base_model_relation: quantized
library_name: transcribe.cpp
pipeline_tag: automatic-speech-recognition
tags:
  - gguf
  - asr
  - transcribe.cpp
  - lcsay-mirror
---

# Qwen3-ASR-1.7B-Q5_K_M.gguf（LCSAY 国内加速镜像）

> **这不是我们的模型。** 本仓库只是 LCSAY 的下载镜像：把上游同一个 GGUF 原样放到
> 国内 CDN，让国内用户不用从境外拉 1447 MiB。权重未经任何改动。
> 直接上游：https://huggingface.co/handy-computer/Qwen3-ASR-1.7B-gguf
> 基础模型：https://huggingface.co/Qwen/Qwen3-ASR-1.7B

## 文件

| 文件 | 大小（字节） | SHA-256 |
|---|---|---|
| `Qwen3-ASR-1.7B-Q5_K_M.gguf` | 1517290464 | `034c557fe92ff8fcd9a9c041cbdaad347be0a86a58d3a348f63cf3f0180879d0` |

下载后请核对哈希：

```powershell
(Get-FileHash .\Qwen3-ASR-1.7B-Q5_K_M.gguf -Algorithm SHA256).Hash.ToLower()
```

## 用它做什么

面向 [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp) 的单个 GGUF
（语音编码器在文件内，不需要额外的 mmproj）。LCSAY 直接加载它做实时语音识别：在「语音识别」页把
「识别模型」选成 1.7B（要用带这个选项的版本），点「下载模型」（自动选源、断点续传、校验 SHA-256）。

## 许可证与归属

- 许可证：**Apache License 2.0**（`LICENSE`，全文随附）
- 上游改动声明：`NOTICE`（handy-computer 做的 safetensors → GGUF、Q5_K_M 量化，原样保留）
- 本镜像的改动：**无**，见 `ATTRIBUTION.md`
- “Qwen”“Qwen3-ASR” 是阿里巴巴集团 / Qwen 团队的商标，此处仅用于指明模型来源；
  LCSAY 与 Qwen 团队、handy-computer 均无从属或背书关系
- 本镜像按 Apache-2.0 §7 以“现状”提供，不附带任何明示或默示担保

## 引用

```bibtex
@misc{qwen3asr,
  title  = {Qwen3-ASR},
  author = {Qwen Team},
  year   = {2026},
  url    = {https://huggingface.co/Qwen/Qwen3-ASR-1.7B}
}
```
