"""「朗读声音」卡片里本机小模型那几行：挑声音、模型的状态 / 下载 / 删除 / 换位置。"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from ... import model_move, tts_local
from ...i18n import tr
from ..context import AppContext
from ..forms import FormBuilder
from ..small_models import SmallModel, small_models
from .model_files import delete_button, model_row, move_button, show_buttons, show_place
from .turn_end_model import state_text


class SmallVoiceRows:
    """只显示现在这种朗读语言用得上的行；中文、日语以外的语言只留一句说明。"""

    def __init__(self, ctx: AppContext, form: FormBuilder, parent: QWidget) -> None:
        self.ctx = ctx
        self.models = small_models(ctx).voices
        start = form.grid.count()
        form.hint("不联网，不用 Key。只会说普通话和日语；别的语言，还有夹着英文单词的中文，会用系统语音。")  # noqa: E501
        self.hint = form.widgets_since(start)
        self.voices: dict[str, list[QWidget]] = {}
        for lang, key in (("ja", "tts_ja_voice"), ("zh", "tts_zh_voice")):
            start = form.grid.count()
            form.combo(key, "声音", list(tts_local.VOICES[lang]))
            self.voices[lang] = form.widgets_since(start)
        self.row = QWidget(parent)
        self.state = QLabel("", self.row)
        self.download_btn = QPushButton(tr("下载模型"), self.row)
        self.download_btn.clicked.connect(lambda _c=False: self._start())
        self.cancel_btn = QPushButton(tr("中断"), self.row)
        self.cancel_btn.clicked.connect(lambda _c=False: self._stop())
        self.delete_btn = delete_button(ctx, self.row, self._delete, self.refresh)
        self.move_btn = move_button(ctx, self.row, lambda: "tts", lambda: None, self.refresh,
                                    busy=self._busy)
        layout = model_row(self.state, self.download_btn, self.cancel_btn, self.delete_btn,
                           self.move_btn)
        layout.setContentsMargins(0, 0, 0, 0)
        self.row.setLayout(layout)
        form.add_full(self.row)
        for model in self.models.values():
            model.changed.connect(self.refresh)

    @property
    def shown(self) -> bool:
        return self.ctx.settings.tts_engine == "local"

    def model(self) -> SmallModel | None:
        return self.models.get(tts_local.lang_of(self.ctx.settings.speech_lang))

    def chosen(self) -> None:
        """刚选了这个引擎或换了语言：缺模型就开始下。"""
        model = self.model()
        if self.shown and model is not None and not model.installed():
            model.start()

    def _busy(self) -> bool:
        return any(model.busy for model in self.models.values())

    def _start(self) -> None:
        model = self.model()
        if model is not None:
            model.start()

    def _stop(self) -> None:
        for model in self.models.values():
            model.stop()

    def _delete(self) -> None:
        if not self._busy():
            for model in self.models.values():
                model.declined = True
            model_move.delete("tts")

    def refresh(self) -> None:
        lang, model = tts_local.lang_of(self.ctx.settings.speech_lang), self.model()
        for widget in self.hint:
            widget.setVisible(self.shown)
        for code, widgets in self.voices.items():
            for widget in widgets:
                widget.setVisible(self.shown and code == lang)
        self.row.setVisible(self.shown and model is not None)
        if model is None:
            return
        busy, have = self._busy(), model.installed()
        self.state.setText(f"{tr('朗读模型')} · {state_text(model)}")
        show_buttons({self.download_btn: not have and not busy, self.cancel_btn: busy,
                      self.delete_btn: not busy and bool(model_move.files("tts")),
                      self.move_btn: not busy})
        show_place(self.state, tts_local.model_dir(), "tts")
