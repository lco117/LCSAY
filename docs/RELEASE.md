# 发布流程

## 1. 本地出包

```powershell
# exe（单目录，约 175 MB，不含模型）
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1 -Clean

# 便携 zip + SHA256SUMS（如果装了 Inno Setup 6，同时编 Setup.exe）
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.0.0
```

产物：

```
dist\LCSAY\                        # 绿色运行目录
dist\LCSAY-1.0.0-win64.zip         # 便携版：exe + install.bat/install.ps1 + 文档
dist\LCSAY-1.0.0-win64-Setup.exe   # 装有 Inno Setup 6 才有
dist\SHA256SUMS.txt
```

## 2. 版本号

只改 `pyproject.toml` 的 `version`；`build_release.ps1` 没有 `-Version` 时会读它。
`src/lcsay/__init__.py` 的 `__version__` 同步改（界面与 `--version` 用它）。

## 3. CI 发布

推 `v*` 标签即自动构建并挂到 GitHub Release：

```powershell
git tag v1.0.0
git push origin v1.0.0
```

工作流（`.github/workflows/build.yml`）：pip 装依赖 → pytest → PyInstaller →
`LCSAY.exe --version` 冒烟 → 打 zip → 上传 artifact → 打标签时发布 Release。

> 注意：CI 跑 `--list-devices` 是为了确认 sounddevice 的 PortAudio 被打进去了；
> Runner 没有麦克风，但枚举本身能跑通。

## 4. Setup.exe（可选）

1. 装 [Inno Setup 6](https://jrsoftware.org/isinfo.php)
2. `ISCC.exe /DMyAppVersion=1.0.0 installer\LCSAY.iss`
   （或直接跑 `build_release.ps1`，它会在找到 ISCC 时自动编译）

安装程序的行为：

- 装到 `%LOCALAPPDATA%\Programs\LCSAY`，`PrivilegesRequired=lowest`，不要管理员
- **只落盘 + 建快捷方式，向导里没有「下载模型」勾选项**，装完立刻结束
- 模型交给程序界面：首次启动问一次，之后设置页「下载模型」随时点

为什么不在安装向导里下载（踩过的坑）：以前 `[Tasks]` 有个 `fetchmodel`，
对应 `[Run]` 是 `LCSAY.exe --fetch-model`，参数 `Flags: runhidden waituntilterminated`。
勾上以后 Inno 在「正在完成安装」页**隐藏窗口阻塞等待**：没有进度、没有取消按钮，
811 MiB 在国内单连接要十几分钟，用户分不清是卡死还是在下载，直接杀进程，
`.part` 留在硬盘上，反馈成「装坏了」。安装器只做确定、秒级的事。

语言：`[Languages]` 里两条都指向 `Default.isl`（英文向导界面），程序本体是中文。
要中文向导就把 `ChineseSimplified.isl` 放进 Inno Setup 的 `Languages\` 目录，
再把 `MessagesFile` 指过去。

## 5. 模型分发

模型**不进包**。下载源在 `src/lcsay/models.py`：

| 镜像 | 地址 | 代理 | 说明 |
|---|---|---|---|
| modelscope | `https://modelscope.cn/api/v1/models/<repo>/repo?Revision=master&FilePath=...` | 直连 | 配了 `MODELSCOPE_REPO` 才启用，最快 |
| hf-mirror | `https://hf-mirror.com/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/main/...` | 直连 | 默认源；会 302 到 Xet CAS |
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

仓库：**https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf**（public，
`License: apache-2.0`，`Visibility: 5`）。里面 5 个文件：GGUF 850,423,456 字节 +
`README.md` / `ATTRIBUTION.md` / `LICENSE` / `NOTICE`，commit 说明写的是
`mirror of handy-computer/Qwen3-ASR-0.6B-gguf (apache-2.0, unmodified)`。

`src/lcsay/models.py` 里已经填好 `MODELSCOPE_REPO = "aawdawd/Qwen3-ASR-0.6B-gguf"`，
它自动成为首选源；已装的老版本不用重打包，设 `LCSAY_MODELSCOPE_REPO=...` 也能切过去。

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
`%TEMP%\lcsay-modelscope`（同卷不占第二份 811 MiB），再用 SDK `create_model` +
`upload_folder` 上传。不走 `modelscope upload` CLI：3.13 下 CLI 缺 `pkg_resources` 起不来。
Token 依次从 `--token`、`MODELSCOPE_API_TOKEN`/`MODELSCOPE_TOKEN`（进程环境或注册表）读取。

**不要做的三件事**：改文件名假装是自己的、删掉或改写 `LICENSE`/`NOTICE`、
拿 “Qwen” 当产品名或暗示官方背书（§6 商标条款）。

校验方式：钉死的 `QWEN3_SHA256`（HF LFS oid）优先，其次镜像的 `X-Linked-Etag`/`ETag`；
文件先写 `.part`（851 MB 预分配），`.part.json` 记录已完成分片（2 MiB 一片，共 406 片），
全部到齐再算 sha256，过了才原子改名，不过就删掉重来（`LCSAY_SKIP_MODEL_HASH=1` 是应急开关）。
升级换模型时改 `QWEN3_FILE` / `QWEN3_SIZE` / `QWEN3_MIN_VALID` / `QWEN3_SHA256` 四个常量。

## 6. 发布前检查清单

- [ ] `python -m pytest -q` 全绿
- [ ] `dist\LCSAY\LCSAY.exe --version` / `--list-devices` 正常
- [ ] `LCSAY.exe --wav tests\assets\zh_test.wav --target ja` 能出译文（真端点）
- [ ] `LCSAY.exe --self-test` 全 `[ok]`
- [ ] 干净机器上跑 `install.bat`：复制、快捷方式、启动；模型在程序里下（24 路并发）
- [ ] VRChat 里确认 chatbox 能收到（OSC 开着）
- [ ] `README.md`（英文主体）与 `README_CN.md`（中文）同步更新，章节结构保持一致
- [ ] `CHANGELOG.md` / 版本号三处一致（`__init__.py`、`pyproject.toml`、git tag）

## 7. 回滚

发布包是静态的 exe + 外部模型，回滚 = 把旧 zip 重新挂上去即可。用户侧：
删掉 `%LOCALAPPDATA%\LCSAY\config.json` 就回到默认配置（模型不用重下）。

## 8. 应用更新线路（代理优先）

`src/lcsay/update.py` 的 `DEFAULT_MIRRORS` 是唯一线路表，`src/lcsay/local_models.py`
的运行时下载复用同一份。前缀式镜像 = `镜像 + 完整原 URL`。

| 线路 | 用途 | 本机 2026-12 实测 |
|---|---|---|
| `https://v4.gh-proxy.org/` | 查版本（透传 api.github.com）、取校验和、下包 | 3.35–24.9 MB/s，`/api` 0.6 s |
| `https://gh-proxy.com/` | 同上，第二选择 | 0.26 MB/s |
| 直连 `api.github.com` | 查版本、取校验和（小文件够用） | JSON 1.0 s，sums 1.7 s |
| 直连 `github.com/.../releases/download/...` | 垫底 | 无系统代理时**不通**（12 s 零字节超时）；有系统代理时经它走，86 MB 用 44.6 s（1.84 MB/s） |
| 直连 `release-assets.githubusercontent.com` | 垫底 | 不通（618 / 断连） |

覆盖方式（优先级从高到低）：环境变量 `LCSAY_UPDATE_MIRROR` → 设置项 `update_mirror` →
内置 `DEFAULT_MIRRORS`。值可以是单个前缀、多个用逗号/空格分隔，或 `none`/`direct`/`off`/`0`
（只用直连）。运行时下载对应 `LCSAY_GITHUB_MIRROR`。

### 信任边界：字节流可以过代理，锚不行

`verify(zip, sums, expected_sha256=…)` 先比 `asset.digest`、再比 `SHA256SUMS.txt`，
两者都在就交叉比对，都没有时 `require_sums=True` 直接拒装。

但 digest 本身是 release JSON 里的一个字段 —— **谁能决定 JSON 来自哪，谁就能决定期望值**。
镜像能返回 JSON，就能自己填 `digest`、自己填 `browser_download_url`，那「包 + 期望值」
出自同一台代理，校验是自证。所以两条路分开：

| 东西 | 线路顺序 | 不可信时的后果 |
|---|---|---|
| release JSON（版本号、digest、下载地址） | 官方 `api.github.com` 直连 → 镜像兜底 | `info.trusted=False`，`can_auto_install()` 为假，只打开下载页 |
| zip 字节流 | 镜像（v4 → gh-proxy）→ 直连 | 无所谓，要过上面那个锚 |

`update_trust_proxy=true` / `LCSAY_UPDATE_TRUST_PROXY=1` 是显式的「我信任这台代理」开关，
打开后镜像 JSON 也能当锚 —— 别在不可控网络里开。

彻底方案是签名而不是哈希：离机私钥（minisign / Ed25519）签 `SHA256SUMS.txt`，公钥编进程序，
镜像怎么投毒都验不过；Windows 侧再加 Authenticode 主题名 + 指纹 pin（现在包没签名）。

排查：`LCSAY.exe check-update` 会打印命中的线路和 digest 有无；更新卡住看
`%TEMP%\lcsay-update\` 下的 `.part` 与日志里的「线路 x/y 失败」。

注意 `urllib` 会自带系统代理（Windows 读 WinINET 设置，不是环境变量）：装了 Clash
之类的机器上「直连」也会走本机代理，只是慢 —— 同机器同一包，v4 18.5 MB/s、
经系统代理的直连 1.84 MB/s。用 `curl` 测速只能看到「无代理」那一列。
