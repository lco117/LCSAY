# 参与 LCSAY

LCSAY 是 Windows 上的本地实时语音翻译工具：麦克风 / 扬声器通道 / 屏幕文字三条通道进来，
Qwen3-ASR 在本地识别，Index-Translate（或任意 OpenAI 兼容端点）翻译，最后输出到 VRChat
chatbox / 悬浮字幕 / 剪贴板。目标用户是自己坐在电脑前、想要「说完就看见译文」的人。

这份文件说的是这个项目**要什么、不要什么**，以及提交之前必须跑的检查。它不是模板：
下面每一条都对应仓库里已经发生过的一次取舍。

## 取向

- **本机优先**。识别与切句全在本地推理；说的话只以识别后的文字发给你配置的翻译端点；
  其余出网只有更新检查 / 下载和用户点了才发生的模型下载。这条边界写在 [SECURITY.md](SECURITY.md)，动它的 PR 要同时更新那份文件。
- **一个程序，一份配置**。不做多实例管理器、账号体系、服务端、Web 前端。需要的人
  基于现有的 OSC 输出自己做一个。
- **数字要有出处**。队列上限、缓存条数、重试次数、超时，都是针对已经观测到的失败加上的，
  见下面「上限与守卫」。
- **失败不外溢**。OSC 发不出去、剪贴板被占、历史写不进，都只记日志，不许把窗口打死。
  这是不变式，完整五条在 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 一条硬规矩

**提交的每一行代码你都要能讲清楚**，包括用 AI 或别的工具生成的。被问到「为什么这么写、
为什么是这个数」时答不上来的 PR 会被关掉，而不是被顺手帮改一遍。

## 接受的

- **有复现的 bug 修复**，附带一个修之前会失败的测试。
- **边界修复**：把平台相关的东西收回下层（`secrets.py` / `audio_loop.py`），
  把通道语义收回各自的采集模块，让纯逻辑模块不依赖 Windows。
- **新的输出端、新的采集后端、新的界面语言**，按现有接口加，不改被测模块的契约。
- **i18n 补齐**：新增文案时 6 个语言包一起补（中文就是原文），见「界面文案」。
- **文档与实测数据**：安装体积、下载速度、延迟、显存占用这类数字，附测量方法与环境。
- **性能改进**，附 `scripts/bench.py` 或 profile 输出。

## 不接受的

- **为某台机器的环境打的补丁**。代理、杀软、驱动、输入法造成的失败，回复里说明原因和
  用户能做什么，代码不改。例外是程序自己判断错了 —— 那是 bug，按 bug 修。
- **GUI 壳功能**：多实例、账号、远程控制台、内置浏览器。同上，基于 OSC 输出自己做。
- **模型或权重进仓库 / 进 exe**。811 MiB 的 GGUF 在首次运行时下载，断点续传 + 多镜像，
  哈希钉死在 `models.py`。往仓库塞权重、或把下载源换成一个不给哈希的镜像，都不接受。
- **在共享代码里为某一家翻译服务的怪癖写兼容**。端点差异留在 `translator.py` 的端点配置
  里，默认关；共享的解析与传输只为协议本身也会拒绝的输入让步。
- **「看着更安全」的防御分支**。见下一节。
- **第三方代码、字体、素材**：许可不允许随程序分发、或 notice 不跟着文件走的一律不要。
  现有清单在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- **随包带字体**。界面用系统字体链（`fonts.py`），带字体会让下载包大十几 MB。
- **把 `tr("…")` 的字符串拆成两半凑行宽**。i18n 目录按整串比对，拆了就是漏翻。

## 上限与守卫

一个上限、一个队列边界、一个超时、一次重试，必须带**它防的失败真的发生过**的证据
（日志、崩溃、profile、issue 里的复现），并且能说出这个数字从哪来：谁产生负载、谁消费、
为什么是这个值而不是别的。

够不着的守卫是死代码 —— 它在断言一个代码并没有的风险，删掉。会丢真实工作的守卫，要在
注释里写明丢的是哪一类、为什么这比另一种结果好。

同一个道理适用于兜底分支：修一个问题就只覆盖被报告的那个问题。顺手给「旁边的、没人见过
的情况」加的防御，单独一个 PR、单独的证据，否则留在外面。

## 平台边界

程序只在 Windows 上跑（DPAPI、WASAPI 回环、托盘、热键、字体私有注册）。但这不等于整个
仓库都得是 Windows 代码：

- 平台调用收在 `ui/window.py`、`secrets.py`、`audio_loop.py`、`fonts.py`、`hotkey.py`
  这些边界模块里；新增的先用它们已有的封装。
- `chunking.py`、`incr.py`、`vad.py`、`cache.py` 和 `translator.py` 的解析层是纯逻辑，
  它们 import `ctypes` / `winreg` 就是设计错误 —— 也正因为如此它们才能在测试里直接跑。
- mypy 必须在 Windows 上跑才有意义：`os.startfile`、`ctypes.windll` 只在 Windows 存在，
  换平台会多出一批「unused type: ignore」假错，见 [docs/STATIC-CHECKS.md](docs/STATIC-CHECKS.md)。

## 提交之前

本地四道门禁，和 CI 上是同一套（CI 装的是 `requirements-lock.txt`）：

```powershell
.venv\Scripts\python -m pytest -q               # 单元测试
.venv\Scripts\ruff check .                     # 风格 + 真 bug
.venv\Scripts\mypy                             # 类型（读 pyproject 的白名单）
.venv\Scripts\python scripts\check_readme.py   # 中英文档一致、链接与图片有效
```

三条容易绊到的约定：

1. **盲 `except` 必须逐行标注** `# noqa: BLE001`。GUI 回调、设备热插拔、网络、外部进程
   这些边界上一律 catch-all 后降级，标注是把「我知道这里吞了异常」变成写下来的东西。
   新加一个没标注的盲 except，CI 当场红。
2. **mypy 是白名单制**。`[tool.mypy] files` 是一份欠债台账，只列已经零错误的模块。
   清完一个模块再往名单里加一个，加之前本地必须仍然是 `Success`。别让 CI 变成人人无视
   的红灯。
3. **版本钉死，不跟 latest**。ruff 规则集半年一动，跟着 latest 跑会让 CI 无缘无故变红。
   升版本是单独一次改动，升完看一遍 `ruff check --statistics`，再决定要不要补 noqa。

## 测试怎么写

- **测行为，不测实现**。断言「第 N 句不会赶在第 N-1 句前面发出去」「队列满了丢最旧的
  低优先级」，而不是断言内部字段。
- **能不建窗口就不建**。表格、徽章、时钟这类格式化逻辑抽成纯函数测，参考
  `tests/test_app_text.py`；界面行为用 pytest-qt，走离屏平台（`tests/conftest.py` 已设
  `QT_QPA_PLATFORM=offscreen`），参考 `tests/test_qt_shell.py`。
- **边界用 `tests/conftest.py` 的 `FakeTranslator`**，别把被测逻辑本身 mock 掉。
- **修复必须带一个「修之前红」的测试**。只改代码不带测试的 bug 修复会被要求补上。
- **界面改动请真跑一次**。`scripts/make_demo_gif.py` 生成动图、`scripts/make_screenshots.py` 出截图，贴到 PR 里比文字描述有用。
- **看覆盖率**：`pytest --cov --cov-report=term-missing`（分支覆盖，配置在 pyproject 的 `[tool.coverage]`）。CI 在 PR 的 Summary 里贴一份，只汇报、不设门槛——用它找没被测到的分支，别为了数字写没断言的测试。

## 改依赖

- 改了 `requirements.txt` / `requirements-dev.txt` / `pyproject.toml` 的依赖，**必须重跑**
  `pwsh -File scripts/gen_requirements_lock.ps1`，并把 `requirements-lock.txt` 一起提交。
  漏跑会被 `tests/test_requirements.py` 拦住 —— CI 只装 lock，不装 `requirements*.txt`。
- 加依赖之前先问：标准库能不能做？已有的 numpy / httpx / onnxruntime 能不能做？
  每多一个运行时依赖，exe 体积和供应链面都长一点。
- 版本写 `==`，不写范围。lock 里每个包都带 sha256，CI 用 `--require-hashes` 安装。

## 界面文案

文案走 `i18n.tr("中文原文")`：msgid 就是中文原文，目录里查不到就原样返回（漏翻退化成
中文，不会出现空串或 key）。加一行文案的完整动作是：

1. 代码里写 `tr("中文原文")`，带变量用 `{}` 占位：`tr("已加载 · {backend}", backend=...)`；
2. `src/lcsay/locales/` 下 **6 个 JSON 语言包**都补上；
3. 跑 `pytest -q tests/test_i18n.py` —— 它按整串比对源码里的 msgid 与目录，少一条就红。

面向用户的文档中英各一份，章节结构必须一致：`README.md` ↔ `README_CN.md`、
`docs/USAGE.md` ↔ `docs/USAGE_CN.md`，由 `scripts/check_readme.py` 校验。改一边就得改
另一边。

## 提交信息与 PR

- **commit message**：`type(scope): 一句话说清做了什么`。type 用
  `feat` / `fix` / `docs` / `chore` / `build` / `test` / `ci` / `refactor` / `merge`，
  描述用中文，和仓库历史一致。正文说**为什么**，不复述 diff。
- **大改动先开 issue**。新的识别或翻译模型、新功能，以及会动到识别、字幕、粘贴主流程的改动，
  先开 issue 说清想解决什么、打算怎么做，等维护者同意再写。没有先商量的大 PR，写得再好也
  可能直接关掉。
- **一个 PR 一个主题**。顺手重构、顺手改格式、顺手补测试，拆成单独的 PR。
- **PR 描述**写三件事：问题是什么（附复现）、怎么改的、怎么验证的（贴命令与输出）。
  动界面的附前后截图或动图。
- **用户看得见的行为变了**，同时更新 `CHANGELOG.md` 的「未发布」段。那一段写的是
  「用户看到什么变化」，不是文件清单。
- **改动落盘布局或旧配置的含义，必须带迁移**：默认不破坏旧数据、写之前备份、原子替换、
  老 `config.json` 继续能读。参考 `paths._migrate_legacy_home()` 的取舍 —— 只搬小文件，
  几百 MB 的模型让用户自己决定，不替他们复制。
- **不要 force push 到别人正在审的分支**。

## 审查与合并

给回答问题、审 PR、合代码的人。

- 做什么、做多少，是维护者的判断。没定之前，回复只陈述已验证的事实和还缺什么，
  不宣布计划，也不预先排除请求里的某一部分。
- 回复里给出的原因要对着证据核过：日志、复现步骤、代码。报告常常是拿模型写的，里面的
  函数名、行号、根因在转述之前先自己确认。
- 归因于上游服务（翻译端点、镜像、模型源）的失败，先对着那个服务直接复现，再改代码。
- 已发布的修复说版本号，没发布的就说「下个版本」。
- 同一时间只有一个人往 `master` 合。合别人的 PR 之前重读它最新的 commit 与评论；有人推了
  新提交、提了还开着的疑问，就等。
- 合并前确认基分支。线性历史用 `--ff-only`；需要保留一条合并脉络时用 `--no-ff`
  （比如同时落地两条并行工作线），别在别人的 PR 上留下意外的主干合并。
- 发布由维护者做：打 tag、签名、走 [docs/RELEASE.md](docs/RELEASE.md) 那套流程。
  签名私钥不在仓库里，也不应该在。

## 安全

漏洞走 [SECURITY.md](SECURITY.md) 的私密通道，不要开公开 issue。已知且暂不修复的设计
取舍也列在那里 —— 觉得取舍错了，开普通 issue 讨论。

## 许可

项目按 AGPL-3.0-only 发布。合并 PR 之前需要签一次 [CLA](CLA.md)：你保留自己那部分的版权，同时
允许项目以任何许可（包括闭源与商业许可）再授权你的贡献。签法是在 PR 里回一条评论，机器人会
提示。

第三方代码、数据表、素材必须许可允许随程序分发，且 notice 跟着文件走（汇总在
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。

## 提问

开 issue：一个 issue 一个问题，写清现象、期望、复现步骤、版本（`LCSAY.exe --version`）。
运行期的问题请附日志里的相关行（`%LOCALAPPDATA%\LCSAY\logs`，便携版是 exe 旁边的
`data\logs`），截图帮不上排查。
