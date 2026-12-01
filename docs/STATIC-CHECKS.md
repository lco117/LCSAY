# 静态检查

仓库有两道门禁，都在 CI 里 blocking：`ruff`（风格 + 真 bug）和 `mypy`（类型）。
本文说明**怎么跑**、**为什么这么配**、以及**新增代码要遵守哪些约定**。

## 本地怎么跑

```powershell
pip install -e .[dev]
ruff check .          # 或 ruff check --fix
mypy                  # 直接读 pyproject 的 files 白名单
```

`dev` extra 里钉死了版本（`ruff==0.17.6` / `mypy==2.4.1`）。**不要升到 latest**：
ruff 的规则集半年一动（`ANN101`/`ANN102` 已在 0.9 被删除），跟着 latest 跑会让
CI 无缘无故变红。升版本是一件单独的事，升完要重新看一遍 `--statistics`。

CI 不装 `dev` extra，读的是 `requirements-lock.txt`：

```powershell
pip install --require-hashes -r requirements-lock.txt
pip install -e . --no-deps --no-build-isolation
```

所以 `ruff` / `mypy` 也必须出现在 lock 里 —— 它们写在 `requirements-dev.txt`，生成时
一起进依赖闭包。改了 `requirements-dev.txt` 或 `pyproject.toml` 的 `[dev]` 之后，
重跑 `scripts/gen_requirements_lock.ps1` 并把 lock 一起提交；漏跑会被
`tests/test_requirements.py` 拦住。否则 CI 装到的 ruff 版本和本地看到的不是同一个，
本地绿、CI 红。

CI 在 `.github/workflows/static.yml`，跑在 `windows-latest` 上 —— mypy 的结论
与平台相关，`os.startfile`、`ctypes.windll` 只在 Windows 存在，换 Linux 会多出
一批「unused type: ignore」假错。

## ruff：开了什么，关了为什么

```toml
select = ["E", "F", "W", "I", "UP", "B", "SIM", "RUF", "BLE"]
ignore = ["RUF001", "RUF002", "RUF003", "SIM105"]
```

| 族 | 管什么 | 为什么开 |
| --- | --- | --- |
| `E` `W` | 缩进、空格、行宽 | 基本卫生 |
| `F` | 未用 import/variable、f-string 无占位符 | **真 bug** |
| `I` | import 排序分组 | 免掉 merge 冲突与漏 import |
| `UP` | 老写法升级 | `%`→f-string、引号注解、`typing.List`→`list` |
| `B` | 合法但易错 | `zip()` 不写 `strict`、可变默认参数 |
| `SIM` | 可以更简单的写法 | 嵌套 if 合并之类 |
| `RUF` | 杂项，含 RUF100「无效 noqa」 | 让过期抑制语句自动暴露 |
| `BLE` | `except Exception` 吞一切 | 见下面「盲 except 约定」 |

关掉的三条：

- **`RUF001`/`RUF002`/`RUF003`（歧义 Unicode）**：这三条是为拉丁字母项目设计的，
  中文项目的全角标点（`，（）：「」`）会被判成「易混字符」。实测在这个仓库刷出
  **5173 条**，与代码质量无关。
- **`SIM105`（改用 `contextlib.suppress`）**：与下面的 BLE001 约定冲突。
  `except Exception: pass` 改成 `suppress(Exception): pass` 只是换个写法，
  异常类型信息照样丢。

## 约定一：盲 except 必须逐行标注

本项目在 GUI 事件回调、设备热插拔、网络与外部进程这些边界上一律 catch-all
后记日志降级 —— 让异常逃出去只会打死整个窗口。所以 `BLE001` 不关掉，而是
要求每一处盲 except 显式写 `# noqa: BLE001`：

```python
try:
    self.status_label.configure(text=...)
except Exception:  # noqa: BLE001
    pass
```

现有 341 处（含原有 146 处与本次补齐的 195 处）。代价是一行注释，换来的是：
**新写一个没标注的盲 except，CI 当场变红。** 吞异常从「凭习惯」变成「必须写下来」。

注意 ruff 的 BLE001 只在**真的吞掉**时报：`except Exception as exc:` 后面把 `exc`
用掉了（记日志）不算盲吞，不会报。

## 约定二：界面文案不拆字符串，超长就按行 noqa

`tr("…")` 的 msgid 必须是一条**完整字面量**：

- `tests/test_i18n.py::test_app_source_msgids_are_all_in_catalog` 按整串比对目录；
- 译者靠 grep 原文找条目。

所以这类行超长时**不要**为了行宽把字符串拆成两半，而是：

```python
text=tr("三个热键各自独立。点「录制」按一次组合键，或者直接输；改完点「应用热键」。清空会回到默认值。"),  # noqa: E501
```

`i18n.py` 整文件 ignore 了 `E501`：它是中英对照表，一条一个 `key: value`，
换行会毁掉对照可读性，formatter 也拆不动字符串字面量。

## mypy：白名单制

`[tool.mypy] files` 是一份**欠债台账**：只有列进去的模块被检查。现在 25 个模块零错误，
其余按错误数逐个清（全量 135 条：`app.py` 56、`engine.py` 25、`theme.py` 18、
`translator.py` 9、`chrome.py` 9、`settings.py` 8、`audio_loop.py` 8……）。

清完一个模块的正确姿势：

```powershell
mypy                      # 先确认现状
# 把模块加进 pyproject 的 files 列表
mypy                      # 必须仍然是 Success
```

有错就先别加，别让 CI 变成人人无视的红灯。

三项设置值得知道：

- `follow_imports = "silent"`：被 import 的模块照样解析（类型能传过来），但不报
  它们的错。否则 `app.py` 那 56 条会把白名单的意义冲掉。
- `warn_unused_ignores`：写了 `# type: ignore` 却没起作用就报错。抑制语句会腐烂
  （上游修好了、重构后不再需要），这条让它们自动失效。全仓库只有 5 处。
- `[[tool.mypy.overrides]]` 只列**真的没有 `py.typed`** 的包：
  `onnxruntime`、`sounddevice`、`pyaudiowpatch`。
  `transcribe_cpp`、`pythonosc`、`openai`、`httpx`、`numpy` 都自带类型，
  写进去等于把真类型降级成 `Any`，反而更差。

## 还没做的：类型注解（ANN）

`ruff` 的 `ANN` 族（要求参数与返回值写注解）**当前没开**。实测缺口：

| 范围 | 缺口 | 说明 |
| --- | --- | --- |
| `src/lcsay` 合计 | **305** | |
| `app.py` | 87 | GUI 巨文件，回调最多 |
| `theme.py` | 32 | 自定义控件 |
| 其余 30 个文件 | 186 | 逻辑层 + 小 GUI，多数从函数体就能断定 |

不开的原因不是成本 —— 是**这些参数的类型要靠人确认**。`parent` 是 `tk.Frame`
还是 `ttk.Frame`、`low`/`high` 是 `int` 还是 `float`、回调是 `Callable[[str], None]`
还是 `Callable[..., object]`，猜出来的是噪音而不是信号。返回值注解（`-> None`
这类）反而是纯机械的，占缺口的三分之一。

要开的时候，一次只动一个文件，改完跑：

```powershell
ruff check --select ANN src/lcsay/<file>.py
```

全部清完再把 `"ANN"` 加进 `select` 并补上：

```toml
[tool.ruff.lint]
ignore = ["ANN401"]          # Any 是有意为之，要求写具体类型只会制造噪音

[tool.ruff.lint.per-file-ignores]
"tests/*" = ["ANN"]
"scripts/*" = ["ANN"]
```

## 常见失败怎么处理

| 报错 | 处理 |
| --- | --- |
| `RUF100 Unused noqa` | 抑制的那条规则已经不触发了。删掉 noqa；若是本轮改动导致，说明改对了。 |
| `E501` 在 `tr("…")` 行上 | 加 `# noqa: E501`，**不要拆字符串**（见约定二） |
| `BLE001` | 加 `# noqa: BLE001`；如果确实只该捕特定异常，改成 `except (ValueError, RuntimeError):` |
| `mypy: unused "type: ignore"` | 上游类型修好了，删掉那条 ignore |
| ruff 突然冒出大量新报错 | 检查是不是有人把工具版本升上去了 |
