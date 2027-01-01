# 发布流程

## 1. 本地出包

```powershell
# exe（单目录，解开约 138 MiB、zip 约 55 MiB，不含模型）。需要 Python ≥ 3.13.16（自带 OpenSSL 3.5）
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1 -Clean

# 便携 zip + SHA256SUMS（如果装了 Inno Setup 6，同时编 Setup.exe）
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.2.0
```

产物：

```
dist\LCSAY\                        # 绿色运行目录
dist\LCSAY-1.2.0-win64.zip         # 便携版：exe + install.bat/install.ps1 + 文档
dist\LCSAY-1.2.0-win64-Setup.exe   # 装有 Inno Setup 6 才有
dist\SHA256SUMS.txt
```

## 2. 版本号

只改 `src/lcsay/__init__.py` 的 `__version__`（唯一来源，`pyproject.toml` 动态读它）；`build_release.ps1` 没有 `-Version` 时也读它，界面与 `--version` 用的也是它。

## 3. CI 发布

推 `v*` 标签即自动构建并挂到 GitHub Release：

```powershell
git tag v1.2.0
git push origin v1.2.0
```

`.github/workflows/release.yml`（只在标签与手动触发时跑）：按 lock 装依赖 → pytest →
PyInstaller → 冒烟（`--version` 与离屏启动界面）→ 打包与校验和 → 签名 → 发布 Release。
`build.yml` 只在分支 / PR 上跑单元测试，不打包。

发版前确认仓库 secret `LCSAY_SIGNING_KEY` 是当前主钥匙（换过钥匙就要更新）。

### 三道关（防止把「一打开就崩」的包发出去）

1.6.1 因打包时裁掉了单实例要用的 Qt 模块，装完一打开就崩，源码里的测试和打包时的
`--smoke-ui` 都没挡住。现在发布分三关，都不通过就停在草稿，只有你看得见：

1. **构建后真实启动检查**（`scripts/smoke_launch.ps1`）：zip 解开、Setup 静默装一遍、Portable 直接跑，
   各自检查 `--version`、`--smoke-ui`、正常启动（`startup.json` 写出「已启动」）、再开第二个会让位。
2. **草稿 + 干净机器复验**：Release 一律先建草稿；`verify` 作业只检出 `scripts/`、不装任何开发环境，
   从草稿里下载用户真正会拿到的包，核对校验和后再跑一遍上面的检查。
3. **验过才公开**：`publish` 作业把草稿转成公开。没签名的（本机签）仍走 `sign_and_publish.ps1`。

想不发布、只试跑前两关：Actions 里手动触发 `release`，勾 `dry_run`（不需要 tag）。
本机也可以对产物直接跑 `scripts/smoke_launch.ps1 -Zip … -Portable …`（`-Setup` 会改写本机的
卸载信息，只在干净的机器上用）。

### 出事了：紧急刹车

在官网 Worker 的数据库里封掉那个版本，**马上**生效（不用等 GitHub 缓存、不用重新部署）：

```powershell
npx wrangler d1 execute LCSAY --remote --command "INSERT INTO blocked_tags(tag,reason,created_at) VALUES('v1.6.1','启动即崩',datetime('now'))"
```

被封的版本不再作为「最新版」提供（改给最新的、没被封的），列表里也看不到，它的 `SHA256SUMS.txt` 和
`.sig` 会返回 410，已经看到过它的客户端验不了、就不会装。解封：`DELETE FROM blocked_tags WHERE tag='v1.6.1'`。
同时别忘了把 GitHub 上那个 Release 改成草稿。

### 客户端自己的保护（从 1.7.0 起，在 1.7.0 或更新的版本里点更新时才生效）

更新脚本替换完文件后，先把新版本以 `--smoke-ui` 在临时数据目录里试跑一次（60 秒内要起到界面），确定起不来（退出码非 0、
连启动都不行）就用备份还原，用户从头到尾没碰过坏版本；点「立即重启安装」的这条路，还会盯正式启动的
那一次 90 秒：主窗口没出来（进程退出或超时），就结束它、还原、重新拉起旧版本。回退后弹一句提示，
这个版本进 `update-state.json` 的 `bad_versions`，自动更新不再提供它（手动检查更新不受影响）。
更新前还会把历史库和配置备份到 `data\update-backup`（只留最近一份，回退时不会自动还原数据）。
这些事件（`update_start`、`update_rollback`、`startup_failed`）会立刻上报，后台页「启动失败与更新」能看到。
注意：替换脚本是**正在运行的旧版本**生成的，所以保护要等用户先装上 1.7.0，再从 1.7.0 更新到下一版才有；从 1.6.2 及更早的版本更新到 1.7.0 时没有这层保护（真实启动检查和草稿复验仍然在 CI 里挡着）。

## 4. Setup.exe（可选）

1. 装 [Inno Setup 6](https://jrsoftware.org/isinfo.php)
2. `ISCC.exe /DMyAppVersion=1.2.0 installer\LCSAY.iss`
   （或直接跑 `build_release.ps1`，它会在找到 ISCC 时自动编译）

安装程序的行为：

- 装到 `%LOCALAPPDATA%\Programs\LCSAY`，`PrivilegesRequired=lowest`，不要管理员
- **只落盘 + 建快捷方式，向导里没有「下载模型」勾选项**，装完立刻结束
- 模型交给程序界面：首次启动问一次，之后「语音识别」页随时下载

为什么不在安装向导里下载（踩过的坑）：以前 `[Tasks]` 有个 `fetchmodel`，
对应 `[Run]` 是 `LCSAY.exe --fetch-model`，参数 `Flags: runhidden waituntilterminated`。
勾上以后 Inno 在「正在完成安装」页**隐藏窗口阻塞等待**：没有进度、没有取消按钮，
811 MiB 在国内单连接要十几分钟，用户分不清是卡死还是在下载，直接杀进程，
`.part` 留在硬盘上，反馈成「装坏了」。安装器只做确定、秒级的事。

语言：向导和界面语言一样有七种（中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский）。
语言框默认选 Windows 的显示语言、认不出就是 English（`LanguageDetectionMethod=uilanguage` + English 排第一），覆盖安装时沿用上次选的。
中文翻译是 `installer/ChineseSimplified.isl`（取自 Inno Setup 仓库，随仓库带着），其余用 Inno Setup 自带的；
脚本自己的文案在 `[CustomMessages]` 里每种语言各一份，加界面语言时这里要一起加。
升级 Inno Setup 后若编译报缺中文消息，从同一仓库换一份新的。

## 5. 模型分发

模型**不进包**。下载源在 `src/lcsay/models.py`：

| 镜像 | 地址 | 代理 | 说明 |
|---|---|---|---|
| modelscope | `https://modelscope.cn/api/v1/models/<repo>/repo?Revision=master&FilePath=...` | 直连 | 配了 `MODELSCOPE_REPO` 才启用，最快 |
| hf-mirror | `https://hf-mirror.com/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/main/...` | 直连 | 第二选择；会 302 到 Xet CAS |
| huggingface | `https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/main/...` | 跟随系统代理 | 海外 |
| 自定义 | 环境变量 `LCSAY_MODEL_MIRROR_URL=<完整文件 URL>` | 直连 | 临时换源，不改代码 |

### 国内下载速度（2026-11 实测，同一台机器、同一时段）

| 路径 | 单连接 | 多路并发 | 811 MiB 耗时 |
|---|---|---|---|
| hf-mirror（原单连接实现） | 0.12~0.25 MB/s | — | 约 60~120 分钟 |
| hf-mirror 经 Xet 302，每片重跳 | 0.12 MB/s | 16 路 ≈ 1.6 MB/s | 约 9 分钟 |
| hf-mirror 经 Xet，**先解析 302 再分片** | 0.12 MB/s | 24 路 ≈ 3.2~5 MB/s | **约 3~5 分钟** |
| ModelScope 魔搭（`Qwen/Qwen3-ASR-0.6B` 的 safetensors 测速） | 20.5 MB/s | 6 路 ≈ 25 MB/s | 约 40 秒 |
| **ModelScope 魔搭（我们的 `aawdawd/Qwen3-ASR-0.6B-gguf`，LCSAY 实测）** | 20.2 MB/s | 24 路 ≈ **35 MB/s** | **约 23 秒** |
| aifasthub（另一个 HF 镜像） | 0.08 MB/s | — | 太慢，不列 |

结论：hf-mirror 的瓶颈是 `cas-bridge.xethub.hf.co` 的**单连接限速**，
按连接线性叠加，所以并发数是第一杠杆（`LCSAY_MODEL_CONNECTIONS`，默认 24，上限 48）。
第二杠杆是把文件放到魔搭：内地 CDN 单连接就 20 MB/s。

### ModelScope 镜像（已上线）

小模型和 Cohere 2 Nano 另有三个仓库，用 `scripts/upload_modelscope_bundles.py` 传：
`aawdawd/lcsay-tts`（本机小模型朗读）、`aawdawd/lcsay-speaker-models`（说话人识别）、
`aawdawd/cohere-transcribe-2.0-nano-gguf`。换了文件要先传再发版。

仓库：**https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf**（public，
`License: apache-2.0`，`Visibility: 5`）。里面 5 个文件：GGUF 850,423,456 字节 +
`README.md` / `ATTRIBUTION.md` / `LICENSE` / `NOTICE`，commit 说明写的是
`mirror of handy-computer/Qwen3-ASR-0.6B-gguf (apache-2.0, unmodified)`。

`src/lcsay/models.py` 里已经填好 `MODELSCOPE_REPO = "aawdawd/Qwen3-ASR-0.6B-gguf"`，
它自动成为首选源；已装的老版本不用重打包，设 `LCSAY_MODELSCOPE_REPO=...` 也能切过去。

可选的大模型（设置 `asr_model = "1.7b"`）是另一个仓库：
**https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-1.7B-gguf**，上游
`handy-computer/Qwen3-ASR-1.7B-gguf`，文件 `Qwen3-ASR-1.7B-Q5_K_M.gguf`，1,517,290,464 字节。
合规文件在 `docs/modelscope/1.7b/`（`LICENSE` 两边共用），上传时加 `--size 1.7b`。
它的文件名、大小、校验值写在 `models.py` 的 `QWEN3_LARGE` 里；上面两个换源的环境变量只管
默认的 0.6B（自定义地址里带着 1.7B 的文件名时除外）。

**合法**：`Qwen/Qwen3-ASR-0.6B` 与其 GGUF 转换版都是 Apache-2.0
（HF API `license: apache-2.0`、`base_model: Qwen/Qwen3-ASR-0.6B`），再分发只要履行 §4 四条义务；
`ggml-org/Qwen3-ASR-0.6B-GGUF` 已经在魔搭公开转发了同款，有先例。合规材料：

| 文件 | 作用 | 条款 |
|---|---|---|
| `LICENSE` | Apache-2.0 全文（从上游原样拷） | §4(a) |
| `NOTICE` | 上游改动声明（原样保留） | §4(d) |
| `ATTRIBUTION.md` | 这份镜像改了 0 字节、字节数、sha256、两级上游地址 | §4(b)(c) |
| `README.md` | 魔搭模型卡：来源、哈希、许可证、商标声明 | §4、§6 |

重传 / 换仓库：

```powershell
set MODELSCOPE_API_TOKEN=<魔搭 access token>       # modelscope.cn/my/myaccesstoken
python scripts\upload_modelscope.py --dry-run      # 只核对 sha256 + 拼 staging（硬链接，不复制）
python scripts\upload_modelscope.py                # 真传；--repo 可指定 owner/name
```

脚本先核对字节数与 SHA-256（对不上直接退出），用 `os.link` 把 GGUF 硬链接进
`%TEMP%\lcsay-modelscope-<大小>`（同卷不占第二份 811 MiB），再用 SDK `create_model` +
`upload_folder` 上传。不走 `modelscope upload` CLI：3.13 下 CLI 缺 `pkg_resources` 起不来。
Token 依次从 `--token`、`MODELSCOPE_API_TOKEN`/`MODELSCOPE_TOKEN`（进程环境或注册表）读取。

**不要做的三件事**：改文件名假装是自己的、删掉或改写 `LICENSE`/`NOTICE`、
拿 “Qwen” 当产品名或暗示官方背书（§6 商标条款）。

校验方式：钉死的 `QWEN3_SHA256`（HF LFS oid）优先，其次镜像的 `X-Linked-Etag`/`ETag`；
文件先写 `.part`（不预分配），`.part.json` 记录已完成分片（2 MiB 一片，共 406 片），
全部到齐再算 sha256，过了才原子改名，不过就删掉重来（`LCSAY_SKIP_MODEL_HASH=1` 是应急开关）。
升级换模型时改 `QWEN3_FILE` / `QWEN3_SIZE` / `QWEN3_MIN_VALID` / `QWEN3_SHA256` 四个常量；
1.7B 改 `QWEN3_LARGE`。

## 6. 发布前检查清单

- [ ] `python -m pytest -q`、`ruff check .`、`mypy` 全绿
- [ ] `docs/releases/v<版本>.md` 写好
- [ ] 产物里下载显卡加速库后 vulkan 识别正常
- [ ] `dist\LCSAY\LCSAY.exe --version` / `--list-devices` 正常
- [ ] `LCSAY.exe --wav tests\assets\zh_test.wav --target ja` 能出译文（真端点）
- [ ] `LCSAY.exe --self-test` 全 `[ok]`
- [ ] 干净机器上跑 `install.bat`：复制、快捷方式、启动；模型在程序里下（24 路并发）
- [ ] VRChat 里确认 chatbox 能收到（OSC 开着）
- [ ] `README.md`（英文主体）与 `README_CN.md`（中文）同步更新，章节结构保持一致
- [ ] `CHANGELOG.md` / 版本号两处一致（`__init__.py`、git tag），且 CHANGELOG 有对应小节（`tests/test_version.py` 会检查）

## 7. 回滚

发布包是静态的 exe + 外部模型，回滚 = 把旧 zip 重新挂上去即可。用户侧：
删掉 `%LOCALAPPDATA%\LCSAY\config.json` 就回到默认配置（模型不用重下）。

## 8. 应用更新线路（代理优先）

`src/lcsay/update.py` 的 `DEFAULT_MIRRORS` 是唯一线路表，`src/lcsay/local_models.py`
的运行时下载复用同一份。前缀式镜像 = `镜像 + 完整原 URL`。

| 线路 | 用途 | 本机 2026-12 实测 |
|---|---|---|
| `https://lcsay.lamacoco.live/`（自家 Worker，仓库 `lcsay-web`） | **只管查版本、取 `SHA256SUMS.txt` / `.sig`、取更新说明**，排在最前；不碰 zip | 反代 GitHub，边缘缓存 300 s；顺手按「日期 × 版本」计数 |
| `https://v4.gh-proxy.org/` | 查版本（透传 api.github.com）、取校验和、下包 | 3.35–24.9 MB/s，`/api` 0.6 s |
| `https://gh-proxy.com/` | 同上，第二选择 | 0.26 MB/s |
| 直连 `api.github.com` | 查版本、取校验和（小文件够用） | JSON 1.0 s，sums 1.7 s |
| 直连 `github.com/.../releases/download/...` | 垫底 | 无系统代理时**不通**（12 s 零字节超时）；有系统代理时经它走，86 MB 用 44.6 s（1.84 MB/s） |
| 直连 `release-assets.githubusercontent.com` | 垫底 | 不通（618 / 断连） |

自家入口的覆盖：环境变量 `LCSAY_UPDATE_HOME` → 设置项 `update_home` → 内置
`HOME_DEFAULT`；`none`/`off`/`direct`/`0` 关闭（回到只走镜像与直连）。换了 `update_repo` 也
不走它（Worker 只反代 `lco117/LCSAY` 一个仓库）。老版本（1.1.0 及更早）不认它，但把
`update_mirror` 填成 `https://lcsay.lamacoco.live/` 就能当前缀式镜像用（Worker 带 gh-proxy 形状的垫片，
只放行本仓库）。

覆盖方式（优先级从高到低）：环境变量 `LCSAY_UPDATE_MIRROR` → 设置项 `update_mirror` →
内置 `DEFAULT_MIRRORS`。值可以是单个前缀、多个用逗号/空格分隔，或 `none`/`direct`/`off`/`0`
（只用直连）。运行时下载对应 `LCSAY_GITHUB_MIRROR`。

### 信任边界：锚是签名，不是哈希

`verify()` 的顺序：**先用内置公钥验 `SHA256SUMS.txt.sig`**（`require_signature=True` 时
缺失即拒）→ 再从校验和里取本包的期望 sha256 → 再比实际 sha256。`asset.digest` 只作为
附加证据，不是锚。

**签名必须覆盖这个 zip，也必须覆盖它的版本**：验签通过后，zip 的文件名必须出现在被签名的
`SHA256SUMS.txt` 里（否则签名只证明「这是我们签过的某个文件」，JSON 里那个不可信的 digest
就能顶替它）；`SHA256SUMS.txt` 第一行 `# lcsay-version: <版本>` 还要与 Release 标签同版
（否则旧版本的合法 sums + sig 配上伪造的新 tag 就是一次回滚）。该行是注释，老客户端
（1.1.0 及更早）按「文件名」找哈希，读到它也无影响。`sign_release.py` 缺这一行会拒签。

`asset.digest` 是 release JSON 里的一个字段 —— **谁能决定 JSON 来自哪，谁就能决定期望值**。
镜像能返回 JSON 就能自己填 digest、自己填 `browser_download_url`，那时「包 + 期望值」出自
同一台代理，校验是自证。所以锚必须是离机私钥的签名：

| 东西 | 线路顺序 | 需不需要信代理 |
|---|---|---|
| release JSON（版本号、下载地址） | 自家入口 → 镜像（v4 → gh-proxy）→ 直连 | 不需要，签名才是锚 |
| zip 字节流 | 镜像（v4 → gh-proxy）→ 直连（**不经自家入口**） | 不需要，hash 对得上才装 |
| `SHA256SUMS.txt` | 自家入口 → 镜像 → 直连 | 不需要，验签 |
| `SHA256SUMS.txt.sig` | 自家入口 → 镜像 → 直连 | 不需要，公钥在程序里 |
| 更新说明（`/api/v1/releases`） | 只问自家入口，失败退回 release 自带的 body | 只是展示文本，不参与校验 |

### 读取上限（endless data）

`asset.size` 来自可能被代理控制的 JSON，所以**所有读取都有硬上限**，不信上游自报：

| 对象 | 上限 | 超出时 |
|---|---|---|
| release JSON / 更新说明列表 | `MAX_JSON_BYTES` = 2 MiB | 当作这条线路失败，换下一条 |
| `SHA256SUMS.txt`、`.sig` | `MAX_SMALL_ASSET_BYTES` = 64 KiB（声明与实读都查） | 当作没有这个文件 |
| zip | JSON 声明的 `asset.size`，且声明本身不得 ≤ 0 或 > `MAX_PACKAGE_BYTES`（512 MiB） | `Content-Length` 超声明直接跳线路；流超声明立即中止、删 `.part`、换线路 |

**重定向每一跳都校验**：`urllib` 默认无条件跟随 302 并把 `Authorization` 复制到新请求。
所有更新请求现在走 `Updater._opener()`（`_GuardedRedirect`）：跳转目标必须是 https 且在白名单
（GitHub 官方域名 + 已登记的镜像/自家入口）内，否则这条线路作废、换下一条；跨主机跳转时
`Authorization`/`Cookie` 一并丢掉。token 因此只会留在它发给的那台主机上。

### 自家入口的统计

Worker（独立仓库 `lcsay-web`，D1 库 `LCSAY`）只记 `日期 × 版本号 × 类型` 的计数：
`check_auto` / `check_manual`（客户端带 `X-LCSAY-Check` 头）与 `install`（用户点了「更新」
后才会取 `.sig`）。这部分计数不存 IP、UA 原文、国家或任何标识。另有匿名使用统计（`/v1/report`，
字段见 [TELEMETRY.md](TELEMETRY.md)）。看板在 `/stats`，受 Cloudflare Access 保护。

**没有签名的发布默认不自动安装**（只打开下载页）。要自动装老的无签名包，必须显式设
`update_allow_unsigned=true` / `LCSAY_UPDATE_ALLOW_UNSIGNED=1`，且 JSON 来自官方直连
（或再加 `update_trust_proxy=true` / `LCSAY_UPDATE_TRUST_PROXY=1` 信任代理给的 JSON）。
这两个开关不影响带 `.sig` 的发布 —— 有签名的一律验签，验不过就拒。默认关的原因：GitHub 账号
或 CI 被盗时，攻击者发一个无签名发布就能推给所有人，离线私钥的防护就白费了。

### 签名怎么出、怎么验

```powershell
# 1) 一次性：生成密钥对（私钥写 ~/.lcsay-signing/v2/main/lcsay-update.key）
python scripts\gen_update_key.py                 # 换介质：--out E:\keys
#    把同目录 lcsay-update.pub 里的片段贴进 src/lcsay/update_keys.py 的 TRUSTED_KEYS

# 2) 每次出包：build_release.ps1 会自动签；也可以手动
python scripts\sign_release.py --sums dist\SHA256SUMS.txt
#    产物：dist\SHA256SUMS.txt.sig（四行：lcsay-sig-v2 / keyid / ed25519 / mldsa87）

# 3) 发版：把 .sig 和 SHA256SUMS.txt 一起传给 release（CI 已加进 files 列表）
```

**后量子双签名**：每个发布同时带 Ed25519 与 ML-DSA-87（FIPS 204）两个签名，客户端要求
**两个都验过**。任一算法单独被攻破都伪造不出可安装的更新。验签是纯 Python（依赖
`mldsa`，只验不签）；签名端用开发依赖 `cryptography`，不进发布包。

签名覆盖的是 `SHA256SUMS.txt` 的**原始字节**，不做换行归一化 —— 所以出包脚本要用
`WriteAllText` 一次写死（现在是这么做的），别事后改动这个文件。

### 两种签名方式（可以并存）

`release.yml` 在 tag 推送时构建并发布。**无论哪种方式，都不会公开发布没有签名的 Release。**

| | A. CI 签名 | B. 本机签名 |
|---|---|---|
| 前提 | 仓库配了 secret `LCSAY_SIGNING_KEY`（私钥文件的内容：128 个十六进制字符） | 没有 secret，或手动触发时勾 `skip_ci_signing` |
| CI 做什么 | 构建 → 签名 → **公开发布** | 构建 → 只建**草稿**（zip + `SHA256SUMS.txt`，无 `.sig`；用户与更新接口都看不到） |
| 你做什么 | 打 tag | 打 tag，等 CI 变绿后在本机运行 `scripts\sign_and_publish.ps1 -Tag vX.Y.Z` |
| 私钥在哪 | GitHub secret（账号/CI 被盗时私钥可被利用） | 只在你本机，离线 |

`sign_and_publish.ps1` 会：取草稿里的 `SHA256SUMS.txt` → 核对版本行与 Tag、zip 的 sha256 与
GitHub 上的实际文件 → 签名 → 上传 `.sig` → 转为公开（`-NoPublish` 只上传 `.sig`，不转正）。
需要 `gh` 已登录。

两个保险：
- `sign_release.py` 签完会用**客户端内置公钥表**再验一遍。secret 贴错、换了 key 没更新
  `TRUSTED_KEYS`，会当场失败（并删掉刚生成的 `.sig`），不会发出一个所有客户端都拒装的 Release。
- 已公开的 Release 不能用无签名流程覆盖（CI 会报错），也不能补签；要重发先删掉它让 CI 重建。

**不要混用两次构建的产物**：zip 不是逐字节可复现的，CI 构建的 zip 与本机 `build_release.ps1`
构建的 zip 哈希不同。同一个 Release 里的 zip、`SHA256SUMS.txt`、`.sig` 必须出自**同一次构建**，
否则客户端验签会失败。所以 B 方式让 CI 出 zip 和校验和、本机只补 `.sig`。
如果你完全在本机出包（`build_release.ps1` + 手动 `gh release create` 上传三个文件），就不要再推同名
tag 触发 CI；若 CI 已触发，它会用自己那次构建**整组**覆盖（zip、校验和、`.sig` 一起换），结果仍然一致。

### 主钥匙出事了怎么办（吊销 + 备用钥匙）

场景：主私钥泄露 / 丢失 / 怀疑被动过。**前提是事先准备好备用钥匙**，并且它的公钥已经编进
某个已发布的版本（`TRUSTED_KEYS` 里同时有主钥匙和备用钥匙；老版本只认它编进去的那批，
所以备用钥匙必须在出事**之前**就随正常版本发出去）。

1. 备用钥匙最好在**离线机器**上生成：`python scripts\gen_update_key.py --out <离线目录>`，
   只把 `lcsay-update.pub`（公钥片段）带回来填进 `TRUSTED_KEYS`；私钥不进仓库、不进 CI。
2. 出事后：用**备用私钥**签一个新版本，并吊销主钥匙（吊销行被签名覆盖，客户端才信）：
   ```powershell
   scripts\sign_and_publish.ps1 -Tag vX.Y.Z -Key <备用私钥文件> -Revoke <主钥匙keyid>
   # 或手动：python scripts\sign_release.py --key <备用私钥> --revoke <主钥匙keyid>
   ```
   `sign_release.py` 会拒绝「签名的同时吊销自己」。
3. 客户端收到这个版本、验签通过后，把主钥匙的 keyid 记进本机状态（`update-state.json` 的
   `revoked_keys`）；此后主钥匙签的任何东西（包括攻击者拿泄露私钥签的「新版」）一律拒绝，
   且记录**只增不减**：回放旧的合法校验和不会让它复活。
4. 同时把这个 keyid 加进 `src/lcsay/update.py` 的 `REVOKED_KEYS`，让之后的新安装/新版本
   从一开始就不信它（`TRUSTED_KEYS` 里的公钥条目仍然**别删**）。

边界（诚实说明）：
- 还没更新到「带吊销行的版本」的客户端，在它收到之前仍然信主钥匙 —— 吊销防的是**之后**的攻击，
  已经被骗装了恶意版本的机器要靠别的渠道通知用户重装。
- 任何一把可信钥匙都能吊销**另一把**可信钥匙（不能吊销自己）。所以备用私钥要比主私钥保管得更严。

### 升级路径（谁需要手动装）

| 手上是什么 | 目标版本 | 结果 |
|---|---|---|
| 1.1.0 及更早（旧代码：只认 `SHA256SUMS.txt`，没有镜像/签名逻辑） | 第一个带 `.sig` 的新版 | **能自动更新**（`.sig` 被当未知资产忽略；实测 `_parse_release` / `verify` 都正常） |
| 带签名逻辑的新版 | 带 `.sig` 的版本 | 验签后自动装 |
| 带签名逻辑的新版 | 漏签/漏传 `.sig` 的版本 | 拦下，只打开下载页（`can_auto_install()` 为假；除非用户显式 `update_allow_unsigned`） |
| 带签名逻辑的新版 | 更旧的版本 | 不算更新（`is_newer` 否），不会去装无签名旧包 |

所以「必须手动装一次才能回到正轨」不成立：老客户端照常升级，签名只是从新版开始生效的护栏。
唯一的现实障碍是老代码不走镜像 —— 纯国内无代理的用户第一次自动更新可能卡在下载，
发布说明里附一条镜像直链（`https://gh-proxy.com/https://github.com/...`）即可。

**密钥保管**：私钥丢了就再也签不出这个 keyid 的包，老版本程序验不过新签名。换 key 时：
`gen_update_key.py` 生成新对 → 新 keyid 加进 `update_keys.py` 的 `TRUSTED_KEYS`（**旧的不删**，老版本只认它
编进去那批）→ 发一版带新公钥的程序 → 之后才能只用新 key 签。

排查：`LCSAY.exe --check-update` 会打印命中的线路、签名有无与 keyid；更新卡住看
`%TEMP%\lcsay-update-<随机串>\` 下的 `.part` 与 `apply.log` 里的「线路 x/y 失败」。
工作目录每次更新都是新的随机名（`tempfile.mkdtemp`），脚本本身不落盘 —— 参数内联后
走 `powershell -EncodedCommand`，磁盘上没有可以被替换的 `.ps1`。

注意 `urllib` 会自带系统代理（Windows 读 WinINET 设置，不是环境变量）：装了 Clash
之类的机器上「直连」也会走本机代理，只是慢 —— 同机器同一包，v4 18.5 MB/s、
经系统代理的直连 1.84 MB/s。用 `curl` 测速只能看到「无代理」那一列。

## 9. 依赖锁定（`requirements-lock.txt`）

出包链路只在两处会装依赖：CI 的 `.github/actions/build-win`，和本地 `build_exe.ps1`
新建 venv 时的第一次（`-SkipDeps` 之外）。两处都读**同一份** `requirements-lock.txt`：

```powershell
pip install --require-hashes -r requirements-lock.txt
pip install -e . --no-deps --no-build-isolation
```

为什么不是 `requirements-dev.txt` 那一套：`requirements*.txt` 只钉版本号，
而 PyPI 账号被盗之后最常见的投毒手法是**重新上传一个同名同版本的 wheel** —— 版本号
完全对得上，只有 sha256 能发现。`--require-hashes` 会让这种包直接装不上。

- `requirements-lock.txt` 是**生成物**：完整依赖闭包（runtime + pytest + pyinstaller +
  构建后端 hatchling/editables），目标平台 `windows` / Python 3.13，与 CI 一致。
- 生成：`pwsh -File scripts/gen_requirements_lock.ps1`（内部是 `uv pip compile
  --generate-hashes`；没装 uv 的等价命令写在脚本头注释里）。
- 改了 `requirements.txt` / `requirements-dev.txt` / `pyproject.toml` 的依赖 →
  **重跑生成脚本并把 `requirements-lock.txt` 一起提交**，否则 CI 装到的还是 lock 里的
  旧版本（看起来「改了没生效」，其实是被 lock 覆盖）。
- `--no-build-isolation` 是为了让构建后端也走 lock：默认的隔离构建会在
  `pip install -e .` 时从 PyPI 现抓一个未经校验的 hatchling，那正是这条锁要堵的口子。
- 更新依赖时先看 `pip index versions <包>`，改版本 → 重生成 → 本地跑一遍
  `pytest` 再提。lock 只覆盖 Windows + 3.13；其它平台上请直接用
  `requirements-dev.txt`（不保证与出包一致）。

## Authenticode 代码签名（SignPath Foundation，证书批下来后再开）

这和上面「更新包签名」（Ed25519 + ML-DSA，保护更新通道）是两回事：它让 Windows 的
SmartScreen / 浏览器下载提示里显示发布者，**不替代**更新包签名，两者并存。

**现状：开关默认关。** 不设下面的变量，`release.yml` 的行为与以前完全一致。

### 申请与开启

1. 在 <https://signpath.org> 申请开源项目（需要仓库公开、OSI 许可证、已发布过、
   [`CODE_SIGNING_POLICY.md`](../CODE_SIGNING_POLICY.md) 已放在仓库首页可见处）。
2. 批准后在 SignPath 里建项目 `lcsay`、签名策略 `release-signing`、制品配置 `exe`
   （把 zip 里每个 `.exe` 用 Authenticode 签；slug 要与
   `.github/actions/build-win/action.yml` 里一致，不一致就改其中一边）。
3. 在 SignPath 里把 GitHub 设为受信任的构建系统，并限定只签 `release.yml` 从 `v*` 标签构建的产物。
4. 仓库 Settings → Secrets and variables → Actions：
   - Secret `SIGNPATH_API_TOKEN`
   - Variable `SIGNPATH_ORGANIZATION_ID`
   - Variable `SIGNPATH_ENABLED` = `true`（最后再设，这是总开关）

### 流程（打开后）

`build_exe` / `build_portable` → 把 `LCSAY.exe` 与 Portable.exe 交 SignPath 签 → 用签好的 exe
打 zip、编 Setup.exe（`build_release.ps1 -Stage package`）→ 再签 Setup.exe →
对**签完之后的**文件算 `SHA256SUMS.txt` 并做更新包签名（`-Stage sums`）→ 发 Release。

铁律：校验和必须在所有 exe 签完之后才算，否则更新器会因哈希对不上拒装。
签名这一段**没有在真实 SignPath 上跑过**，首次启用请先用测试标签在私有 fork 演练，
并确认 `Get-AuthenticodeSignature` 的断言通过。启用 SignPath 时 CI 会短暂用到
`actions/upload-artifact`（留存 1 天），这是它与「全程不占 Actions 配额」那条的唯一例外。
