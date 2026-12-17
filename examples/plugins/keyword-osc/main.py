"""示例插件：说到关键词就打开模型的一个参数，过几秒关掉。

所有回调都在这个插件自己的线程里一个一个执行，所以不用加锁。
接口说明见 docs/plugins.md。
"""

DEFAULTS = {"words": ["哈哈", "开心"], "parameter": "Smile", "seconds": 3, "hotkey": ""}

app = None


class App:
    def __init__(self, api):
        self.api = api
        self.off_timer = None
        self.sent_to = ""             # 打开着的是哪个参数：中途改了配置也能关对
        self.state = "还没收到过"
        self.key = api.hotkey(self.get("hotkey"), self.smile)
        api.on_text(self.on_text)
        api.on("config", self.on_config)
        api.on_avatar_change(lambda _info: self.smile_off())
        api.osc_on("/avatar/parameters/*", self.on_parameter)
        api.on_status(lambda: [{"name": "参数现在的值", "state": "ok", "text": self.state}])
        api.on_actions("试一下", lambda: [
            {"id": "try", "label": "触发", "text": "不用说话，直接触发一次。"}], self.on_action)

    def get(self, key):
        return self.api.config().get(key, DEFAULTS[key])

    def on_text(self, text, channel):
        if channel == "mic" and any(word in text for word in self.get("words")):
            self.smile()

    def smile(self):
        self.smile_off()              # 正开着就先收掉旧的，重新计时
        address = "/avatar/parameters/" + self.get("parameter")
        if self.api.osc_send(address, True):
            self.sent_to = address
            self.off_timer = self.api.after(float(self.get("seconds")), self.smile_off)

    def smile_off(self):
        if self.off_timer is not None:
            self.off_timer.cancel()
            self.off_timer = None
        if self.sent_to:
            self.api.osc_send(self.sent_to, False)
            self.sent_to = ""

    def on_parameter(self, address, value):
        if address == "/avatar/parameters/" + self.get("parameter"):
            self.state = str(value)

    def on_action(self, _action, _choice):
        # 这里不在插件线程里：用 after 转过去，和别的回调排队
        self.api.after(0, self.smile)
        return "已触发"

    def on_config(self, changed):
        if "hotkey" in changed:
            self.key.cancel()
            self.key = self.api.hotkey(changed["hotkey"], self.smile)


def register(api):
    global app
    app = App(api)


def unregister():
    if app is not None:
        app.smile_off()               # 卸载时别让表情一直开着
