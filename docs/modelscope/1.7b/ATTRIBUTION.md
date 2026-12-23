# 归属与改动说明（Apache-2.0 §4）

本仓库是 **LCSAY 的下载镜像**，不是模型作者，也没有改动模型权重。

| 项目 | 内容 |
|---|---|
| 本仓库内容 | `Qwen3-ASR-1.7B-Q5_K_M.gguf`（字节与上游完全一致，未重命名、未重新量化） |
| 字节数 | `1517290464` |
| SHA-256 | `034c557fe92ff8fcd9a9c041cbdaad347be0a86a58d3a348f63cf3f0180879d0` |
| 直接上游（GGUF 转换方） | handy-computer, `Qwen3-ASR-1.7B-gguf` — https://huggingface.co/handy-computer/Qwen3-ASR-1.7B-gguf |
| 基础模型（权重来源） | Qwen, `Qwen3-ASR-1.7B` — https://huggingface.co/Qwen/Qwen3-ASR-1.7B |
| 许可证 | Apache License 2.0（全文见 `LICENSE`） |
| 上游 NOTICE | 见 `NOTICE`，原样保留、未修改 |
| 本镜像的上传者 | LCSAY contributors（仅为加速分发，见 https://github.com/lco117/LCSAY ） |

## 本镜像做了什么、没做什么

- **做了**：把上游同一个文件原样复制到国内 CDN（ModelScope），让国内用户下载更快。
- **没做**：没有重新量化、没有剪枝、没有微调、没有改名、没有去掉或改写许可证与 NOTICE。
- 因此本镜像的权重**改动声明为零**；真正的改动（safetensors → GGUF、Q5_K_M 量化）由
  handy-computer 完成，其声明见 `NOTICE`。

## Apache-2.0 义务对照

| 条款 | 本仓库的落实 |
|---|---|
| §4(a) 随附许可证副本 | `LICENSE`（Apache-2.0 全文，原样） |
| §4(b) 标明修改过的文件 | 本文件：改动为零；上游改动见 `NOTICE` |
| §4(c) 保留所有版权、专利、商标、归属声明 | 上游 `LICENSE` / `NOTICE` 原样保留，README 中注明两个上游地址 |
| §4(d) 若上游有 NOTICE 文件则随附其内容 | `NOTICE` 原样随附 |
| §6 商标 | 不使用 “Qwen” 作为本项目的名称或标识，不暗示 Qwen/Alibaba 对本镜像或 LCSAY 的背书 |
| §7 免责 | 见 `LICENSE` 第 7 条：按“现状”提供，不附带任何明示或默示担保 |

## 商标说明

“Qwen”“Qwen3-ASR” 是阿里巴巴集团 / Qwen 团队的商标，仅用于**指明模型来源**（合理引用）。
LCSAY 是独立项目，与 Qwen 团队、handy-computer 均无从属或背书关系。
