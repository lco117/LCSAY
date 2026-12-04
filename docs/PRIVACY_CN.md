# 隐私与数据流

[README](../README_CN.md) · [English](PRIVACY.md)

先把边界说清楚：**麦克风音频不出本机，识别出来的文字会出网**（除非你把端点换到局域网）。

| 数据 | 去哪儿 | 存在哪 | 怎么关 |
|---|---|---|---|
| 麦克风音频 | **不出本机**（Silero VAD + Qwen3-ASR 都在本地进程里跑） | 只在内存里，说完即弃 | — |
| 识别出的文字 + 译文 | 发给你配置的翻译端点；默认是 B 站公开的 `index-translate.bilibili.com` | — | 「翻译」页把引擎切成局域网/本机的 OpenAI 兼容端点，文字就只走内网 |
| 同上（选了 DeepL / Google 时） | 发给 `api.deepl.com`（免费版 `api-free.deepl.com`）或 `translation.googleapis.com`，带你自己的 API Key，受对方条款约束 | — | 换回别的引擎 |
| 每句原文与译文 | 不联网 | `%LOCALAPPDATA%\LCSAY\history.jsonl`（明文 JSONL，无上限） | 「首页 → 清空」只清界面；要真删就删这个文件，或把它设成只读 |
| `api_key` / `deepl_api_key` / `google_api_key` / `update_token` | 只随请求发给对应服务 | `config.json`，用 **Windows DPAPI** 加密（`dpapi:` 前缀），绑定当前账户 | 清空设置项即删除 |
| 配置文件与日志 | 不联网 | `%LOCALAPPDATA%\LCSAY\`，ACL 已收紧到「本账户 + SYSTEM + 管理员」 | 删目录即可 |

补充几条实话：

- **匿名使用统计默认开启**，可在「关于」页关掉；发送的全部字段见 [TELEMETRY.md](TELEMETRY.md)。
  不含音频、原文、译文和密钥。会连出去的还有：你配的翻译端点、更新检查与下载，以及你点了
  下载才发生的模型 / 运行时 / 显卡加速库下载（ModelScope、Hugging Face 及其镜像、GitHub
  及其代理、PyPI 镜像；每个文件都钉了 SHA-256）。更新检查先走 `lcsay.lamacoco.live`（一个
  Cloudflare Worker，转发 GitHub 的版本信息与 `SHA256SUMS.txt` / `.sig`，失败再退回镜像和
  GitHub）。更新检查只按**日期 × 版本号 × 类型**累加计数；使用统计另带随机安装编号和系统、
  硬件概况。服务器不保存 IP，说的话一个字都不发过去。在 `config.json` 里设
  `update_home = "none"` 或设环境变量 `LCSAY_UPDATE_HOME=none` 即可关闭。安装包本身不经过它；
  而且校验和的签名用程序内置公钥验证，中转只能影响快慢，影响不了装进去的是什么。
- **历史记录是明文**（`history.jsonl`）。这是刻意的取舍：要能直接 `grep` 与导入 Excel。
  介意的话把它指向加密盘，或者用完就删。
- **更新与模型都做完整性校验**：更新包必须哈希对得上、且校验和带 Ed25519 与 ML-DSA-87
  两个有效签名才安装；ASR 模型钉死了官方 SHA256（`f081b2d5…`，与 HuggingFace `lfs.oid`
  一致），镜像不给哈希就拒绝安装，应急可设 `LCSAY_SKIP_MODEL_HASH=1` 绕过。
- **聊天框输出走本机 OSC**（默认 `127.0.0.1:9000`），不经过任何服务器。
- **翻译连通检查**：启动、改翻译配置、点侧边栏「翻译」状态点时，向当前端点发一次不带任何文本
  的请求（模型列表 / 用量 / 语言列表，带密钥）。
- **其余状态点只看本机**：进程名列表、UDP 端口由谁占用、音频设备列表，只读、不外传。
- **静音联动**（默认关）打开时在 `127.0.0.1:9001` 接收 VRChat 的静音状态。
- **翻译代理**（默认关）打开后，远程翻译请求经你指定的本机端口；那个代理软件能看到连接目标。
