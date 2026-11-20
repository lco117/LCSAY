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
- 勾选「安装后下载识别模型」就跑 `LCSAY.exe --fetch-model`（有进度，可断点续传）
- 取消勾选也没关系：首次启动程序自己会问

语言：`[Languages]` 里两条都指向 `Default.isl`（英文向导界面），程序本体是中文。
要中文向导就把 `ChineseSimplified.isl` 放进 Inno Setup 的 `Languages\` 目录，
再把 `MessagesFile` 指过去。

## 5. 模型分发

模型**不进包**。下载源在 `src/lcsay/models.py`：

| 镜像 | 地址 | 代理 |
|---|---|---|
| hf-mirror | `https://hf-mirror.com/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/main/...` | 直连 |
| huggingface | `https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/main/...` | 跟随系统代理 |

校验方式：下载写 `.part`，完成后比对字节数（`QWEN3_MIN_VALID` = 800 MB）再原子改名。
升级换模型时改 `QWEN3_FILE` / `QWEN3_SIZE` / `QWEN3_MIN_VALID` 三个常量。

## 6. 发布前检查清单

- [ ] `python -m pytest -q` 全绿
- [ ] `dist\LCSAY\LCSAY.exe --version` / `--list-devices` 正常
- [ ] `LCSAY.exe --wav tests\assets\zh_test.wav --target ja` 能出译文（真端点）
- [ ] `LCSAY.exe --self-test` 全 `[ok]`
- [ ] 干净机器上跑 `install.bat`：复制、快捷方式、模型下载、启动
- [ ] VRChat 里确认 chatbox 能收到（OSC 开着）
- [ ] `README.md`（英文主体）与 `README_CN.md`（中文）同步更新，章节结构保持一致
- [ ] `CHANGELOG.md` / 版本号三处一致（`__init__.py`、`pyproject.toml`、git tag）

## 7. 回滚

发布包是静态的 exe + 外部模型，回滚 = 把旧 zip 重新挂上去即可。用户侧：
删掉 `%LOCALAPPDATA%\LCSAY\config.json` 就回到默认配置（模型不用重下）。
