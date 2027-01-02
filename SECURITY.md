# 安全策略

## 报告漏洞

**不要开公开 issue。** 走 GitHub 的私密通道：

- 仓库页 → **Security** → **Advisories** → **Report a vulnerability**
  （<https://github.com/lco117/LCSAY/security/advisories/new>）

报告里请尽量带上：受影响版本（`LCSAY.exe --version` 或「关于」页下方）、
复现步骤、你观察到的行为、以及是否已在公开场合提过。

- 首次回应：3 个工作日内
- 修复与公告：确认后在下一个补丁版本修掉，并在 Release notes 里说明；
  需要时同步开 GitHub Security Advisory（`CVE` 视严重程度申请）

## 支持范围

| 版本 | 安全修复 |
|---|---|
| 1.4.x（当前） | ✅ |
| < 1.4 | ❌ 请先升级 |

## 这个程序的安全模型

想判断一个问题算不算漏洞，先看边界在哪：

**不出本机的**

- 麦克风与扬声器通道音频：用本地识别引擎时不上传（选了 Edge 在线识别时见下面「会出网的」）。默认只在进程
  内存里；打开「保存每句录音」后按句存在本机。
- 会话历史、录音、别人声音的声纹与试听片段：只在本机数据目录的 `history\` 里，不上传。
- 识别（Qwen3-ASR、SenseVoice）与切句（Silero VAD）：本地推理。
- `api_key` / `deepl_api_key` / `google_api_key` / `fish_api_key` / `update_token`：落盘前用 Windows DPAPI 加密（`dpapi:` 前缀），
  绑定当前 Windows 账户；`config.json` 与数据目录 ACL 收紧到
  「本账户 + SYSTEM + Administrators」。
- 聊天框输出：本机 OSC（默认 `127.0.0.1:9000`）。
- 静音联动（默认关）：打开时只在回环地址 `127.0.0.1:9001` 接收 OSC，只处理 `MuteSelf`。

**会出网的**

1. **翻译**：把识别出来的**文字**发给你配置的端点。默认是 B 站公开的
   `index-translate.bilibili.com`；改成局域网地址或用本地翻译模型，文字就不出内网。选 DeepL / Google 时发给
   `api.deepl.com` / `api-free.deepl.com` / `translation.googleapis.com`，密钥放请求头。
   另有不带文本的连通检查（启动、改配置、点状态点时）。可选走本机代理端口（默认关）。
2. **更新检查与更新下载**（自动检查可关）：查版本和取校验文件先走项目自己的中转
   `lcsay.lamacoco.live`，失败退回 `v4.gh-proxy.org` → `gh-proxy.com` → GitHub 直连；
   安装包只走后三条。中转按「日期 × 版本号 × 类型（自动检查 / 手动检查 / 安装）」累加计数，
   不记 IP、设备或账户标识；`update_home = "none"` 或 `LCSAY_UPDATE_HOME=none` 关闭中转。
3. **你点了下载才发生的**：识别模型（ModelScope → hf-mirror → Hugging Face）、图像识别与本地
   翻译模型（ModelScope）、朗读的本机小模型（ModelScope → hf-mirror → Hugging Face）、断句模型（ModelScope → Hugging Face → hf-mirror）、说话人识别模型（ModelScope → GitHub，经上面的代理）、本地翻译运行时（GitHub，经上面的代理）。其中断句模型和判断多人说话的模型默认开着，第一次用扬声器通道时自动下载，在「扬声器通道」页关掉对应开关就不下、日语注音词典（janome，同显卡加速库的 PyPI 镜像）、VB-CABLE 驱动包（`lcsay.lamacoco.live` 原样转存 → VB-Audio 官网）。
   每个文件都钉了大小与 SHA-256，对不上不落盘。VB-CABLE 核对通过后会请求管理员权限打开它自己的安装程序。

4. **显卡加速库的自动补下**（用显卡识别时）：更新换了新版识别引擎、本机还缺当前版本的
   显卡加速库（约 17 MB，清华 → 阿里 → 腾讯 → 中科大 → PyPI 官方源）时，启动后在后台
   自动下载，不弹框；下好后在当前进程里直接生效，不用重启。同样钉了大小与 SHA-256。

5. **匿名使用统计**（默认开启，「关于」页可关）：发到 `lcsay.lamacoco.live`，含随机安装编号、版本、
   系统与硬件概况、使用次数、部分设置和崩溃位置，字段见 [docs/TELEMETRY.md](docs/TELEMETRY.md)。

6. **Edge 在线识别**（默认不用；换回本地识别即关闭）：麦克风里说话的部分，以及扬声器通道开着时对方的声音，经 TLS
   发给 `speech.platform.bing.com`。
7. **在线朗读**（默认关）：选 Edge TTS 时把译文发给微软，选 Fish Audio 时发给 Fish Audio，选 DeepSeek 时发给 DeepSeek，选阿里云百炼时发给阿里云。

只有第 6 条上传音频。

**完整性**

- 更新包要过两道：`SHA256SUMS.txt` 里的哈希匹配，且这份校验和带**两个签名**——
  Ed25519 与后量子的 ML-DSA-87（FIPS 204），两个都验过才安装。公钥内置在程序里
  （主钥匙 + 离线备用钥匙，支持吊销），下载走的任何镜像或中转都不被信任。
  没有签名的发布默认不自动安装。
- TLS：发版包用自带 OpenSSL 3.5 的 Python 构建（流水线里检查版本），客户端会提出
  后量子混合密钥交换 X25519MLKEM768；**实际用不用得上取决于对端**，对端不支持就按
  经典 TLS 协商。证书与签名仍是经典算法。用旧版 Python 自己打的包没有这项能力
  （`LCSAY.exe --self-test` 会显示 OpenSSL 版本）。
- ASR 模型钉死官方 SHA256（`f081b2d5…`，与 HuggingFace `lfs.oid` 一致）；
  镜像不给哈希即拒绝安装。
- 更新 zip 解压前检查路径穿越；下载跳转限制在 GitHub 与已登记的镜像域名内。
- 替换脚本**不落盘**：参数内联后整段脚本走 `powershell -EncodedCommand`，
  临时目录名随机（`%TEMP%\lcsay-update-<随机串>`），所以既没有可被替换的 `.ps1`
  文件，也不需要 `-ExecutionPolicy Bypass`。

## 明确已知、暂不修复的行为

这些是设计取舍，不是漏洞，报过来也会被关掉——但如果你觉得取舍错了，欢迎开
普通 issue 讨论：

- **`history.jsonl` 是明文且无上限**：原文与译文逐句落盘，方便 `grep` 与导入表格。
  介意就删文件、设只读，或把数据目录指到加密盘（`LCSAY_HOME`）。
- **会话历史不加密**：`history\` 里的数据库、录音和声纹靠数据目录的 ACL 保护，能读你账户文件的
  程序也能读它们。录音与说话人识别默认关。
- **OSC 不校验来源**：UDP 9000 是本机端口，任何本机进程都能伪造 chatbox 输入；开着静音联动时，
  本机进程同样能向 9001 伪造静音状态让程序开始录音。
  VRChat 侧就是这么设计的，程序无法在其中加认证。
- **自动粘贴会向前台窗口发 Ctrl+V**：焦点在游戏里可能被吞键，默认关闭。
- **换机器/换账户后密钥解不开**：DPAPI 的正常行为，重填一次即可。

## 依赖与构建

- 运行时依赖见 `requirements.txt`，第三方组件与许可见 `THIRD_PARTY_NOTICES.md`。
- CI 构建在 GitHub Actions 上完成，工作流默认 `contents: read`，
  只有发布 job 在打标签时提权到 `write`。
- 发布产物附带 `SHA256SUMS.txt`；安装前可自行比对。
