"""首次使用向导"""

from __future__ import annotations

import logging

from ..i18n import tr

log = logging.getLogger("app")


class WizardMixin:
    """首次使用向导（LCSAYApp 的 Mixin，方法体原样搬自 app.py）。"""

    def start_wizard(self) -> None:
        """八步向导：界面语言 → OSC → 麦克风 → 说话方式 → 目标语言 →
        统计 → 悬浮条 → 热键。

        每一步都是「切到那一页 + 把那一行圈出来 + 说清为什么」，因为新手最容易
        卡的地方就是「设置项太多，不知道先动哪个」。向导是浮在窗口底部的卡片，
        不是模态窗口 —— 模态会把要指的控件挡住。
        """
        if getattr(self, "wizard", None) is not None:
            try:
                self.wizard.render()
                return
            except Exception:                   # noqa: BLE001
                self.wizard = None
        try:
            from ..wizard import FirstRunWizard

            self.wizard = FirstRunWizard(self, self._wizard_steps())
            self.wizard.show()
        except Exception as exc:                # noqa: BLE001
            log.info("向导打不开（跳过）：%s", exc)
            self.wizard = None
            self._on_wizard_done(skipped=True)

    def _wizard_steps(self) -> list[dict]:
        from ..wizard import osc_step_body, osc_step_images

        return [
            {"title": "① 选择界面语言",
             "body": "在下拉框里选你的语言，整份界面会立刻跟着变。"
                     "之后在「关于」页随时能改。",
             "tab": "关于", "anchor": lambda: getattr(self, "lang_combo", None)},
            {"title": "② 打开 VRChat 的 OSC",
             "body": osc_step_body(),
             "tab": "输出", "anchor": lambda: getattr(self, "osc_guide_btn", None),
             "images": osc_step_images()},
            {"title": "③ 选择麦克风",
             "body": "对着麦克风说一句话，上面的电平条会跟着动 —— 动了就说明选对了。"
                     "列表里没有你要的麦克风，就先换上面的「驱动」，再点右边的刷新按钮。",
             "tab": "语音识别", "anchor": lambda: getattr(self, "device_combo", None)},
            {"title": "④ 选择说话方式",
             "body": "按一下热键说一句（默认），或者开「常开连续监听」让程序自己断句。"
                     "在 VR 里手都在控制器上、眼睛还被头显挡着，推荐常开连续监听；"
                     "识别后端推荐 vulkan（约 30 倍实时，字幕才跟得上，"
                     "代价是常驻约 800 MiB 显存）。",
             "tab": "语音识别", "anchor": lambda: getattr(self, "mode_combo", None)},
            {"title": "⑤ 选择目标语言",
             "body": "左边是你说的话的语言，右边是要翻成的语言。"
                     "选完点「完成」，之后在这一页随时能改。",
             "tab": "翻译", "anchor": lambda: getattr(self, "target_combo", None)},
            {"title": "⑥ 看看用了多少",
             "body": "统计页只记数字、不记文本：说了多少句、多少字、平均识别与翻译耗时、"
                     "最近 14 天的用量和目标语言分布。全部存在本地数据目录的 stats.json "
                     "里，随时能删掉重来。",
             "tab": "统计",
             # 整块：标题 + 八张卡片 + 两张图 + 底部那行汇总，一起框
             "anchor": lambda: (getattr(self, "stats_head", None),
                                getattr(self, "stats_cards", None),
                                getattr(self, "stats_charts", None),
                                getattr(self, "stats_misc", None))},
            {"title": "⑦ 调一调底部悬浮条",
             "body": "输出页最下面是底部悬浮条：关掉「显示底部悬浮条」就完全不占屏幕；"
                     "尺寸分小 / 中 / 大三档，主题可以跟随主界面也可以单独指定，"
                     "透明度和离底距离也在这一组里。改完立刻生效，不用重启。",
             "tab": "输出",
             # 整块：小标题 + 显示开关 + 尺寸 / 主题 / 透明度，一起框
             "anchor": lambda: (getattr(self, "overlay_heading", None),
                                getattr(self, "overlay_switch", None),
                                getattr(self, "overlay_size_combo", None),
                                getattr(self, "overlay_theme_combo", None),
                                getattr(self, "overlay_tweak", None))},
            {"title": "⑧ 换个顺手的键",
             "body": "热键就是那个开关：按一次开始说话，再按一次结束；常开监听时就是"
                     "开始 / 停止监听。点「录制」，按下想要的组合就改好了 —— 被别的程序占着时，"
                     "下面这一行会直接写清被谁占用。",
             "tab": "关于",
             # 整块：热键输入 + 录制 / 应用 + 下面那行提示
             "anchor": lambda: tuple(
                 entry.master for entry in
                 (getattr(self, "_hotkey_entries", None) or {}).values())},
            {"title": "⑨ 听懂扬声器里的声音（可选）",
             "body": "想让程序听懂电脑里正在放的声音——游戏对白、别人在语音里说的话——"
                     "就打开这一项。识别结果只显示在屏幕左上角那个固定窗口里，"
                     "不会贴进 VRChat 气泡；它跟随系统默认播放设备，不需要装虚拟声卡；"
                     "热键默认 shift+alt+r，和麦克风那个互不影响，可以同时开。"
                     "这条通道不做边说边改的实时字幕，只显示整句定稿。用不上就点跳过。",
             "tab": "语音识别",
             "anchor": lambda: getattr(self, "speaker_card", None)},
            {"title": "⑩ 读屏幕上的字（可选）",
             "body": "外语界面、菜单、说明看不清时，把这里打开（默认是关的），"
                     "然后按 shift+alt+g 框一块屏幕区域：拖出矩形松手，程序就把这一块读出来"
                     "再翻成你的语言。识别是一次性的——框一次识别一次，不会一直盯着屏幕，"
                     "也不记住上次框在哪里。首次使用要先下载检测与识别两个模型（约 30 MB）。"
                     "用不上就点跳过。",
             "tab": "图像识别",
             "anchor": lambda: self.widgets.get("ocr_enabled")},
        ]

    def _on_wizard_done(self, skipped: bool = False) -> None:
        self.wizard = None
        self.settings.wizard_done = True
        self._schedule_save()
        if skipped:
            self.status_label.configure(text=tr("向导已跳过（「模型与关于」页可以重看）"))
        self.root.after(400, self._first_run_check)

    def _wizard_reveal(self, target, bottom_margin: int = 0,
                       top_margin: int = 0) -> None:
        """把向导要指的控件（一个，或者一整块）滚到看得见的位置。

        设置页是 Canvas + 滚动条。`target` 给一组控件时按并集算 —— 这一步讲的是
        「这一整块」，滚动也得按整块让位，否则只有其中一行进了视野。

        卡片贴着窗口哪一头，就在那一头留出 margin（bottom_margin / top_margin）：
        落在卡片后面同样算「没看见」。
        """
        canvas = getattr(self, "_active_scroll", None)
        if canvas is None or target is None:
            return
        widgets = target if isinstance(target, (list, tuple, set)) else [target]
        try:
            canvas.update_idletasks()
            box = canvas.bbox("all")
            if not box:
                return
            tops, bottoms = [], []
            for widget in widgets:
                if widget is None or not widget.winfo_exists():
                    continue
                top = widget.winfo_rooty() - canvas.winfo_rooty()
                tops.append(top)
                bottoms.append(top + widget.winfo_height())
            if not tops:
                return
            top_px, bottom_px = min(tops), max(bottoms)
            height = max(1, canvas.winfo_height())
            room_top = int(top_margin or 0) + 8
            room_bottom = max(room_top + 1, height - int(bottom_margin or 0) - 8)
            if top_px >= room_top and bottom_px <= room_bottom:
                return                    # 已经完整在视野里，别为了它把上面那行切掉
            total = max(1, box[3] - box[1])
            block = bottom_px - top_px
            room = max(1, room_bottom - room_top)
            offset = canvas.canvasy(0)
            if block <= room * 0.9:
                # 放得下：贴着可用区的下沿放 —— 卡片就正好落在这一块下面
                # （第 1 步要的效果：「下拉栏在上、向导卡片紧跟着在下面」）
                want = bottom_px + offset - (room_bottom - 8)
            else:
                # 比可用区还高：贴上沿，尽量多露
                want = top_px + offset - room_top
            canvas.yview_moveto(max(0.0, min(want, total - height)) / total)
        except Exception as exc:                # noqa: BLE001
            log.info("向导滚动定位失败：%s", exc)
