# 插件开发

插件是一个文件夹，里面一个 `plugin.json` 和一个 Python 文件。放进 `<数据目录>/plugins/<id>/`，在「插件」页点「重新扫描」，打开开关就会载入。

可以直接改的示例：[examples/plugins/keyword-osc](../examples/plugins/keyword-osc)，说到关键词就打开模型的一个参数。

下面标了 ★ 的是 1.6.1 起才有的，标了 ☆ 的是 1.7.1 起才有的。用到它们时，在 `plugin.json` 里把 `min_app` 写成第一个带这些接口的正式版本号。

## plugin.json

```json
{
  "id": "my-plugin",
  "name": "我的插件",
  "version": "1.0.0",
  "api": 1,
  "entry": "main.py",
  "description": "一句话说清它做什么",
  "permissions": ["text", "osc_send"],
  "settings": []
}
```

- `id`：小写字母开头，只能有小写字母、数字、`-`、`_`，要和文件夹同名。
- `api`：一直写 `1`。接口只增不改。
- `min_app` ★：最低软件版本，如 `"1.6.1"`。版本不够时插件页会说明，不载入。1.6.0 和更早的版本不认识这一项。
- `permissions` ★：会用到什么，插件页会列给用户看。

`main.py`：

```python
def register(api):          # 载入时调一次
    api.on_text(lambda text, channel: api.log.info("%s: %s", channel, text))

def unregister():           # 可选，卸载时调
    pass
```

## 线程

- 每个插件有自己的线程。事件、OSC、定时器、快捷键、`on_text` 的回调都在里面一个一个执行，不用加锁，慢了也不影响别的插件。
- `on_list`、`on_actions` 的 `items`、`on_flags`、`board_variables` 的函数在界面线程里调，**要马上返回**，别联网。
- `on_status` 的函数和 `on_actions` 的 `run` 在临时的后台线程里调，可以慢。要和其他回调排队，用 `api.after(0, fn)` 转过去。
- 积压超过 200 条时，新来的会丢掉。

## 权限 ★

没声明就调用对应接口，会抛 `PluginPermissionError`。

| 权限 | 管什么 |
| --- | --- |
| `translations` | `translated` 事件 |
| `speakers` | `speaker` 事件 |
| `status` | `state()`，`mic`、`speaker_channel`、`mute` 事件 |
| `room` | `room()`，`room`、`player_join`、`player_leave` 事件 |
| `osc_receive` | `osc_on()`，`avatar` 事件 |
| `osc_send` | `osc_send()` |
| `say` / `bubble` / `subtitle` / `speak` / `translate` | 同名的输出接口（`bubble` 是 `show_bubble()`，`subtitle` 是 `show_subtitle()`） |
| `control` | 开关通道、切场景 |
| `hotkey` | `hotkey()` |
| `text` / `media` / `network` | 听识别出的话、读歌和控制播放、联网。不写也能用，但请如实写上 |

插件和软件在同一个进程里运行，声明只是告诉用户，**拦不住恶意代码**。

## 听

`api.on_text(fn)`：每识别出一句调 `fn(text, channel)`。`channel` 是 `mic`（我说的）、`speaker`（扬声器里听到的）或 `ocr`（屏幕文字）。

`api.on(事件, fn)` ★：`fn` 收到一个字典。

| 事件 | 字典 |
| --- | --- |
| `translated` | `src` 原文、`dst` 译文、`channel`、`ts`、`typed`（打字或插件发的是 `true`）。也可以写 `api.on_translated(fn)` |
| `speaker` | 认出一句是谁说的：`src`、`name`、`number`、`also`（同一句里的其他人）。比识别晚一会儿 |
| `mic` / `speaker_channel` | 麦克风 / 扬声器通道开始或停止听：`on` |
| `mute` | 游戏里静音变了：`muted` |
| `avatar` | 换了模型：`id`。也可以写 `api.on_avatar_change(fn)` |
| `room` | 房间或名单变了：`world`、`players`（不含自己）。不在房间里时 `world` 是空的 |
| `player_join` / `player_leave` | 有人进出：`name`、`ts` |
| `config` | 用户在插件页改了配置：改动的键和新值 |

房间相关的事件要用户开了「读取 VRChat 房间名单」才有，插件不能替用户打开。

`api.state()` ★ 返回 `mic`、`speaker`、`tts`、`muted`、`source_lang`、`target_lang`、`scene`。`muted` 在收到第一次变化前是 `None`。`api.room()` ★ 返回 `{"world", "players"}`，没有就是 `{}`。

## OSC ★

```python
api.osc_on("/avatar/parameters/Hat", lambda address, value: ...)
api.osc_on("/avatar/parameters/*", fn)          # 末尾一个 *：开头相同的都收
api.osc_send("/avatar/parameters/Smile", True)
```

- 有插件要听时，软件自动打开接收端口，用的是静音联动那套设置。VRChat 里要开着 OSC。
- VRChat 只在值变化时发，所以刚载入时没有当前值。
- 小数变得太快、插件来不及处理时，只给最新的；布尔和整数一条不少。
- 发送每秒约 30 条，一口气最多 60 条，超了返回 `False`。返回 `True` 只表示发出去了，不代表 VRChat 收到了。
- `/chatbox` 不能发，会抛 `ValueError`；只有 `/chatbox/typing`（“正在输入”的指示，布尔）可以。
- 订阅 `/tracking/vrsystem/*`（`head`、`leftwrist`、`rightwrist` 的 `pose`，六个小数）时，软件会向 VRChat 广播这个地址，VRChat 才会把头和手腕的位姿发过来。
- `/tracking/...`（OSC 追踪器、眼动）单独限速：每秒约 120 条，一口气最多 240 条。
- 用 `/input/...` 模拟移动时，记得发 `0` 松开，`unregister()` 里也要发。

## 输出 ★

| 接口 | 说明 |
| --- | --- |
| `say(text)` | 和打字说话一样：翻译、发气泡、朗读、进历史 |
| `show_bubble(text)` | 原样写进气泡，不翻译。等用户 5 秒没用气泡才发；同一插件只排最新一条，30 秒轮不到就不发。VRChat 最多显示 144 字 |
| `show_subtitle(text)` ☆ | 在扬声器通道的字幕（桌面、VR）或聊天窗口里显示一行，前面带插件名。只有用户自己看得见，不发给别人、不进历史。字幕关着时只在状态栏提示。每秒一条，一口气最多 5 条，太密返回 `False` |
| `speak(text)` | 用同声传译设置的声音朗读，不翻译。同声传译关着时返回 `False` |
| `translate(text, target, source="auto")` | 返回译文。会联网，用的是用户自己的翻译服务。失败抛 `RuntimeError`，语言代码不对抛 `ValueError` |

`say` 和 `speak` 合计平均两秒一次，一口气最多 5 次，太密返回 `False`。`translate` 每秒约 2 次，太密抛 `RuntimeError`。

在 `translated` 事件里调 `say` 会触发新的 `translated`，用 `typed` 把自己发的跳过。

## 控制 ★

`set_mic(on)`、`set_speaker_channel(on)`、`set_tts(on)`、`scenes()`、`switch_scene(名字或 id)`。马上返回，稍后生效，结果看 `mic` / `speaker_channel` 事件。

## 快捷键和定时器 ★

```python
key = api.hotkey("ctrl+alt+k", fn)      # 没注册上会提示用户，key.ok 是 False，key.error 是原因
timer = api.every(5, fn)                # 最短 0.1 秒
once = api.after(2, fn)
```

都有 `cancel()`，卸载插件时也会自动取消。空字符串表示不注册，可以直接传用户没填的设置。单个按键只能用 F1–F24 和鼠标侧键。定时器不用声明权限。

## 插件页上的界面

- `on_status(fn)`：状态标签。返回 `[{"name", "state", "text"}]`，`state` 是 `ok` / `warn` / `bad`。
- `on_list(title, items, remove)`：列表，每行可以删除。`items()` 返回 `[{"id", "text"}]`。
- `on_actions(title, items, run)`：一行说明加一个按钮。`items()` 返回 `[{"id", "label", "text", "confirm", "choices"}]`，后两个可省；`run(id, choice)` 返回一句结果。执行中用 `report(text)` 报进度。
- `on_flags(fn)`：返回 `{名字: 布尔}`，给 `show_if` 用。
- `board_variables(group, items, provider)`：给气泡看板加变量。

`on_list` 和 `on_actions` 可以用不同的标题调多次，每个标题一张卡片 ★。

### 配置表单

`settings` 里一项一行，值用 `api.config()` 读（没改过的键不在里面，默认值要自己给）。改完 `api.config()` 返回的字典后，用 `api.save_config()` 存。

| `type` | 控件 | 另外能写 |
| --- | --- | --- |
| `text` | 单行文本 | `placeholder` ★ |
| `list` | 逗号分隔的文字，存成列表 | |
| `bool` | 开关 | |
| `choice` | 下拉 | `choices`：`[[值, 显示的字]]`；`ui: "header"` 放到「启用」旁边 |
| `number` ★ | 数字框 | `min`、`max`、`step`、`suffix` |
| `slider` ★ | 滑块 | 同上 |
| `password` ★ | 密码框，存盘时加密 | |
| `multiline` ★ | 多行文本 | |
| `file` / `folder` ★ | 路径加「选择…」 | `filter`，如 `"图片 (*.png *.jpg)"` |
| `hotkey` ★ | 录制快捷键 | |
| `section` ★ | 一行小标题，不用写 `key` | |

每项都可以写 `label`、`default`、`help` ★（旁边的「?」）和 `show_if`：`{"别的键": 值}` 或 `{"@旗标": true}`，都满足才显示。

## 其他

- `notify(text)`：在状态栏提示用户。
- `now_playing()`、`media_control(action)`：读系统正在放的歌、控制播放。会阻塞。1.7.3 起默认只认音乐软件，不认浏览器和视频软件。
- `use_player(*names)`（1.7.3 起）：只认这几个播放器，写程序名里的一段字，如 `use_player("cloudmusic")`。看板里的歌名也跟着变；不带参数就恢复默认。
- `download(url, dest, size=, sha256=)`：下载到插件自己的文件夹，只收 https，大小和散列必须对上。
- `open_uri(uri)`：打开 http(s)、网易云、Spotify 链接。
- `store_dir` ☆：放插件自己的数据（记录、缓存），在 `<数据目录>/plugin-data/<id>/`。更新、删除插件都不会动它。
- `data_dir`：插件文件夹本身。**更新插件时除了 `config.json`，里面的文件都会换掉**，别把用户的数据放这里。
- `log`：日志。
