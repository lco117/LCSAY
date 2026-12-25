"""翻译服务页：本地 / 云端端点、语言对、并发与并条；本地翻译模型的下载与加载。

"""

from __future__ import annotations

import copy
import logging
import threading

from PySide6.QtWidgets import (
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QWidget,
)

from ... import providers
from ...i18n import current_language, tr
from ...local_models import model_path
from ...model_cleanup import delete_local_mt, local_mt_deletable
from ...settings import (
    ENGINE_DEEPL,
    ENGINE_GOOGLE,
    ENGINE_INDEX,
    ENGINE_LOCAL,
    ENGINE_MICROSOFT,
    ENGINE_OPENAI,
    ENGINE_PRESETS,
    FREE_ENGINES,
    ISO_LANGS,
    LANG_LABELS,
    LOCAL_QUANTS,
    SERVICE_ENGINES,
    refresh_languages,
)
from ..context import AppContext
from ..forms import AutoOption, Card, FormBuilder, hbox, lang_options, with_help
from ..widgets.controls import Combo
from ..widgets.model_files import delete_button, move_button, path_label, path_row, show_path
from ..widgets.search_popup import SearchCombo
from . import Page, PageSpec

log = logging.getLogger("ui.translate")


def iso_name(english: str, chinese: str) -> str:
    """ISO 全表只有中英两种名字：中文界面用中文名，其它界面用英文名。"""
    return (chinese or english) if current_language() == "zh" else english


def preset_of(engine: str) -> dict[str, str]:
    """ENGINE_PRESETS 里一项，值一律转成字符串（表的声明类型是 object）。"""
    raw = ENGINE_PRESETS.get(engine)
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def quant_label(key: str) -> str:
    info = LOCAL_QUANTS.get(key) or LOCAL_QUANTS["standard"]
    return tr("{label}（{size}，显存约 {vram}）", label=tr(info["label"]),
              size=info["size_text"], vram=info["vram_text"])


class TranslatePage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._engine_before = str(ctx.settings.engine)
        self._provider_before = str(ctx.settings.openai_provider)
        self._mt_downloading = False
        self._mt_loading = False
        self._mt_cancel: threading.Event | None = None
        self._mt_stage = ""

        card = Card("引擎与接口", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        self.form = form
        # 本地 / 云端是两套互斥的端点配置：开关放最上面，一拨连配置一起换
        form.check("mt_local_enabled", "使用本地翻译模型（关闭走云端端点）",
                   on_change=self._on_local_toggle)
        self.engine_combo = form.combo(
            "engine", "翻译引擎",
            [(key, preset_of(key).get("label", key)) for key in ENGINE_PRESETS],
            on_change=self._on_engine_change)
        self.anchors["engine"] = self.engine_combo
        self._remote_rows: list[QWidget] = []
        start = form.grid.count()
        form.combo("openai_provider", "服务商", [(p.id, p.label) for p in providers.CHAT],
                   on_change=self._on_provider_change)
        self._provider_rows = form.widgets_since(start)
        self._remote_rows += self._provider_rows
        for key, label, secret in (("base_url", "接口地址 base_url", False),
                                   ("model", "模型名", False),
                                   ("api_key", "API Key", True)):
            edit = form.entry(key, None, password=secret)
            head = form.add_row(label, edit)
            self._remote_rows += [head, edit]
            if key == "model":
                self._build_model_picker(form, card)
        self._llm_rows = [w for w in self._remote_rows if w not in self._provider_rows]
        self._service_rows = self._build_service_rows(form, card)
        for rows in self._service_rows.values():
            self._remote_rows += rows
        start = form.grid.count()
        form.check("translate_proxy_enabled", "翻译请求走本机代理端口")
        form.hint("端口在「通用与关于」页改；本机和局域网地址仍然直连。",
                  more='打开后远程翻译请求走 127.0.0.1 上的 HTTP 代理端口（Clash 常用 7897）；本机与局域网地址仍直连。关闭时跟随系统代理。')  # noqa: E501
        self._remote_rows += form.widgets_since(start)

        start = form.grid.count()
        form.check("mt_fallback_enabled", "默认引擎连不上时自动改用备用引擎")
        form.hint("备用是免密钥的公开接口，用到时你的话会发给对应的公司。",
                  more="默认引擎连续失败两次后，按微软 Edge → 火山 → Google → Bing 的顺序换用，过 3 分钟再试回默认；换过去和换回来时状态栏会说一声。这几个都不是官方开放的接口，随时可能失效。")  # noqa: E501
        self._fallback_rows = form.widgets_since(start)
        self._remote_rows += self._fallback_rows

        start = form.grid.count()
        form.check("translate_context", "翻译时参考前几句")
        form.hint("把同一声道刚说过的几句一起给模型看，「它」「那个」和省掉的主语翻得更准。",
                  more="最多带一分钟内的前 3 句和译文，都是已经发给过这个引擎的。只对大模型翻译有效：默认引擎、本地模型和 OpenAI 兼容端点。按量收费的接口会多算一点输入的费用。")  # noqa: E501
        self._context_rows = form.widgets_since(start)

        start = form.grid.count()
        self.speed_btn = QPushButton(tr("测速：哪个端点最快"), card)
        self.speed_btn.clicked.connect(self._speed_test)
        self.speed_label = QLabel("", card)
        self.speed_label.setProperty("role", "hint")
        self.speed_label.setWordWrap(True)
        speed_row = hbox(self.speed_btn, 10, self.speed_label)
        speed_row.setStretchFactor(self.speed_label, 1)
        form.add_row("", speed_row)
        self._remote_rows += form.widgets_since(start)

        self._local_rows = self._build_local_rows(form, card)
        self.body.addWidget(card)

        card = Card("语言", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        # 源语言 → 目标语言 + 添加语言
        self.source_combo = form.combo("source_lang", None, lang_options(True),
                                       translate=False, width=150, search=True)
        self.target_combo = form.combo("target_lang", None, lang_options(False),
                                       translate=False, width=150, search=True)
        for combo in (self.source_combo, self.target_combo):
            combo.setMinimumWidth(120)          # 窗口最小时和「添加语言」挤在一行也放得下
        AutoOption(ctx, self.source_combo, "source_lang", f"auto {tr('自动')}")
        add_lang = QPushButton(tr("添加语言"), self)
        add_lang.setProperty("kind", "ghost")
        add_lang.clicked.connect(self._add_custom_language)
        form.add_row("源语言 → 目标语言",
                     hbox(self.source_combo, QLabel("→"), self.target_combo, 10, add_lang, -1))
        form.check("follow_lang", "气泡语言跟着对方换")
        form.hint("听扬声器通道里对方说什么语言，换了就把目标语言也换过去，并在悬浮条上说一声。",
                  more="要开着扬声器通道。最近 5 句外语里至少 4 句是同一种才换，说你自己语言的人不算。你自己改过目标语言后会一直保持，直到对方换了语言或你换了房间。")  # noqa: E501
        form.check("back_check", "每句都把译文翻回来给我看")
        form.hint("我说的话翻完后，把译文再翻回我的语言，在自己的字幕里显示一行，看意思有没有走样。只有自己看得见。",
                  more="每句多发一次翻译请求。四个字以下的短句不翻。只想看某一句时不用开：在首页的表格或会话历史里右键那一句，选「看看翻得对不对」。")
        self.second_switch = form.check("second_lang_enabled", "气泡同时发第二种语言",
                                        on_change=self._on_second_toggled)
        start = form.grid.count()
        self.second_combo = form.combo("second_target_lang", None, lang_options(False),
                                       translate=False, width=150, search=True)
        self.second_combo.setMinimumWidth(120)
        form.add_row("第二目标语言", hbox(self.second_combo, -1))
        self._second_rows = form.widgets_since(start)
        self.lang_form = form
        ctx.settings_changed.connect(self._show_second)
        self._show_second()

        self.body.addWidget(card)

        card = Card("发送节奏", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        form.spin("concurrency", "同时翻译几句（并发）", 1, 4, 1, unit="句")
        form.spin("timeout_s", "请求超时", 2, 60, 1, unit="秒")
        self.body.addWidget(card)
        note = QLabel(tr("默认接口免费、不用填任何东西；要用自己的网关，翻译引擎选「OpenAI 兼容端点」。"),  # noqa: E501
                      self)
        note.setProperty("role", "hint")
        note.setWordWrap(True)
        self.body.addWidget(note)
        self.body.addStretch(1)

        ctx.bridge.engine_event.connect(self._on_engine_event)
        self._apply_local_visibility()
        self._refresh_mt_local_labels()

    # ---------- 第二个目标语言 ----------
    def _on_second_toggled(self, on: bool) -> None:
        s = self.ctx.settings
        if on and s.second_target_lang == s.target_lang:    # 两个一样等于没开
            s.second_target_lang = "ja" if s.target_lang == "en" else "en"
            self.lang_form.reload()
        self._show_second()

    def _show_second(self, _key: str = "") -> None:
        for widget in self._second_rows:
            widget.setVisible(bool(self.ctx.settings.second_lang_enabled))

    # ---------- DeepL / Google ----------
    def _build_service_rows(self, form: FormBuilder,
                            parent: QWidget) -> dict[str, list[QWidget]]:
        """每家一组：密钥框 + 「测试连接」。只显示当前引擎那一组。"""
        groups: dict[str, list[QWidget]] = {}
        self.test_labels: dict[str, QLabel] = {}
        for engine, key, label in ((ENGINE_DEEPL, "deepl_api_key", "DeepL API Key"),
                                   (ENGINE_GOOGLE, "google_api_key", "Google API Key"),
                                   (ENGINE_MICROSOFT, "microsoft_api_key", "微软翻译 API Key")):
            start = form.grid.count()
            form.add_row(label, form.entry(key, None, password=True))
            if engine == ENGINE_MICROSOFT:
                form.entry("microsoft_region", "区域")
                form.hint("Azure 资源的「位置 / 区域」，例如 eastasia；全局资源留空。")
            button = QPushButton(tr("测试连接"), parent)
            button.clicked.connect(lambda _c=False, e=engine: self._test_service(e))
            self._test_row(form, engine, button)
            groups[engine] = form.widgets_since(start)
        start = form.grid.count()
        button = QPushButton(tr("测试连接"), parent)
        button.setToolTip(tr("真翻一句试试，会用掉一点点额度"))
        button.clicked.connect(lambda: self._test_service(ENGINE_OPENAI))
        self._test_row(form, ENGINE_OPENAI, button)
        groups[ENGINE_OPENAI] = form.widgets_since(start)
        for engine in FREE_ENGINES:
            start = form.grid.count()
            form.hint("不是官方开放的接口，没有保证；不吃热词、前文和输出风格。")
            button = QPushButton(tr("测试连接"), parent)
            button.clicked.connect(lambda _c=False, e=engine: self._test_service(e))
            self._test_row(form, engine, button)
            groups[engine] = form.widgets_since(start)
        return groups

    def _test_row(self, form: FormBuilder, engine: str, button: QPushButton) -> None:
        result = QLabel("", button.parentWidget())
        result.setProperty("role", "hint")
        result.setWordWrap(True)
        row = hbox(button, 10, result)
        row.setStretchFactor(result, 1)
        form.add_row("", row)
        self.test_labels[engine] = result

    def _test_service(self, engine: str) -> None:
        s = copy.copy(self.ctx.settings)
        s.engine = engine
        self.test_labels[engine].setText(tr("正在测试…"))
        post = self.ctx.bridge.post

        def work() -> None:
            from ...mt_services import ServiceTranslator, build_service
            from ...translator import LLMTranslator, llm_config

            service: ServiceTranslator | LLMTranslator | None = None
            try:
                if engine == ENGINE_OPENAI:
                    service = LLMTranslator(llm_config(s))
                    text = service.try_out()
                else:
                    service = build_service(s)
                    text = service.check()
            except Exception as exc:            # noqa: BLE001
                text = str(exc)
            finally:
                if service is not None:
                    service.close()
            post("mt_test_done", {"engine": engine, "text": text})

        threading.Thread(target=work, name="mt-test", daemon=True).start()

    # ---------- 端点测速 ----------
    def _speed_candidates(self) -> list[tuple[str, str, object]]:
        """要比的端点：当前这套、内置的 Index、免密钥的几家，和填了密钥的几家。"""
        s = self.ctx.settings
        found: list[tuple[str, str, object]] = []
        current = copy.copy(s)
        found.append((str(preset_of(s.engine).get("label", s.engine)).split("（")[0],
                      s.engine, current))
        for engine in (ENGINE_INDEX, *FREE_ENGINES, ENGINE_DEEPL, ENGINE_GOOGLE,
                       ENGINE_MICROSOFT):
            if engine == s.engine:
                continue
            if engine == ENGINE_DEEPL and not s.deepl_api_key:
                continue
            if engine == ENGINE_GOOGLE and not s.google_api_key:
                continue
            if engine == ENGINE_MICROSOFT and not s.microsoft_api_key:
                continue
            other = copy.copy(s)
            other.engine = engine
            if engine == ENGINE_INDEX:
                for key in ("base_url", "model", "api_key", "user_agent"):
                    setattr(other, key, preset_of(engine).get(key, ""))
            found.append((str(preset_of(engine).get("label", engine)).split("（")[0],
                          engine, other))
        return found

    def _speed_test(self) -> None:
        if self.ctx.settings.mt_local_enabled:
            return
        candidates = self._speed_candidates()
        self.speed_btn.setEnabled(False)
        self.speed_label.setText(tr("正在测速…"))
        post = self.ctx.bridge.post
        results: list[tuple[str, float, str]] = []
        lock = threading.Lock()

        def one(name: str, engine: str, settings: object) -> None:
            import time

            from ...mt_services import build_service
            from ...translator import build_translator

            client = None
            t0 = time.perf_counter()
            error = ""
            try:
                client = (build_service(settings) if engine in SERVICE_ENGINES
                          else build_translator(settings))
                client.check(8.0)  # type: ignore[attr-defined]
            except Exception as exc:            # noqa: BLE001
                error = str(exc)[:40] or "失败"
            finally:
                if client is not None:
                    client.close()
            with lock:
                results.append((name, time.perf_counter() - t0, error))

        def work() -> None:
            threads = [threading.Thread(target=one, args=c, daemon=True) for c in candidates]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            ok = sorted((r for r in results if not r[2]), key=lambda r: r[1])
            bad = [r for r in results if r[2]]
            lines = [f"{i + 1}. {n} {sec * 1000:.0f} ms" for i, (n, sec, _e) in enumerate(ok)]
            lines += [f"× {n}：{e}" for n, _s, e in bad]
            post("mt_speed_done", {"text": "\n".join(lines)})

        threading.Thread(target=work, name="mt-speed", daemon=True).start()

    # ---------- 本地模型块 ----------
    def _build_local_rows(self, form: FormBuilder, parent: QWidget) -> list[QWidget]:
        """本地模型那几行：直接排进同一张网格（标签列才对得齐），返回整组控件。"""
        start = form.grid.count()
        form.combo("mt_local_quant", "本地模型",
                   [(key, quant_label(key)) for key in LOCAL_QUANTS], translate=False,
                   on_change=lambda _v: self._refresh_mt_local_labels())
        self.mt_size_label = QLabel("", parent)
        self.mt_size_label.setProperty("role", "hint")
        form.add_row("", self.mt_size_label)
        # 样子和语音识别页的模型卡一致：状态、按钮、进度条、说明、位置
        self.mt_state_label = QLabel("", parent)
        self.mt_state_label.setWordWrap(True)
        form.add_row("状态", self.mt_state_label)
        self.mt_download_btn = QPushButton(tr("下载模型"), parent)
        self.mt_download_btn.clicked.connect(self._mt_local_download)
        self.mt_cancel_btn = QPushButton(tr("中断"), parent)
        self.mt_cancel_btn.clicked.connect(self._mt_local_cancel)
        self.mt_cancel_btn.setEnabled(False)
        load = self.mt_load_btn = QPushButton(tr("加载模型"), parent)
        load.clicked.connect(self._mt_local_load)
        unload = QPushButton(tr("卸载"), parent)
        unload.clicked.connect(self._mt_local_unload)
        self.mt_delete_btn = delete_button(self.ctx, parent, self._mt_local_delete,
                                           self._refresh_mt_local_labels)
        move = move_button(self.ctx, parent, lambda: "local", self._release_mt_local,
                           self._refresh_mt_local_labels,
                           busy=lambda: self._mt_downloading or self._mt_loading)
        holder = QWidget(parent)
        holder.setLayout(hbox(self.mt_download_btn, self.mt_cancel_btn, load, unload,
                              self.mt_delete_btn, -1))
        form.add_full(holder)
        self.mt_progress = QProgressBar(parent)
        self.mt_progress.setRange(0, 100)
        self.mt_progress.setFixedHeight(6)
        form.add_full(self.mt_progress)
        self.mt_progress_text = QLabel("", parent)
        self.mt_progress_text.setProperty("role", "hint")
        form.add_full(self.mt_progress_text)
        self.mt_path_label = path_label(parent)
        form.add_full(path_row(parent, self.mt_path_label, move))
        warn = QLabel(tr("本地模型常驻显存，6 GB 显卡跑 VRChat 可能不够。"), parent)
        warn.setWordWrap(True)
        warn.setProperty("role", "danger")
        form.add_full(with_help(warn, '注意：本地模型常驻显存，与语音识别同时使用约需 2.6 GB；六吉字节显卡运行 VRChat 时可能不足，建议需要时再加载。', parent))  # noqa: E501
        return form.widgets_since(start)

    def _apply_local_visibility(self) -> None:
        """「使用本地翻译模型」：云端那三行与本地那一块互斥显示。"""
        local = bool(self.ctx.settings.mt_local_enabled)
        engine = self.ctx.settings.engine
        for widget in self._remote_rows:
            widget.setVisible(not local)
        # Index-Translate 内置好了，不用填；以前在它下面改过地址或 Key 的仍显示出来
        built_in = engine == ENGINE_INDEX and all(
            str(getattr(self.ctx.settings, key)) == preset_of(engine).get(key, "")
            for key in ("base_url", "model", "api_key"))
        for widget in self._llm_rows:
            widget.setVisible(not local and engine not in SERVICE_ENGINES and not built_in)
        for widget in self._provider_rows:
            widget.setVisible(not local and engine == ENGINE_OPENAI)
        for widget in self._picker_rows:
            widget.setVisible(not local and engine == ENGINE_OPENAI
                              and self.model_picker.count() > 1)
        self.models_btn.setVisible(engine == ENGINE_OPENAI)
        for name, rows in self._service_rows.items():
            for widget in rows:
                widget.setVisible(not local and engine == name)
        for widget in self._fallback_rows:
            widget.setVisible(not local and engine == ENGINE_INDEX)
        for widget in self._context_rows:
            widget.setVisible(local or engine not in SERVICE_ENGINES)
        for widget in self._local_rows:
            widget.setVisible(local)
        self.mt_progress_text.setVisible(local and bool(self.mt_progress_text.text()))

    def _on_local_toggle(self, local: bool) -> None:
        self._apply_local_visibility()
        self._switch_translate_profile(bool(local))

    def _switch_translate_profile(self, local: bool) -> None:
        """开关一动就把端点配置换过去：云端那份先记住，切回来原样还原。"""
        s = self.ctx.settings
        if local:
            s.apply_engine_preset(ENGINE_LOCAL)
        else:
            s.restore_remote_endpoint()
        self._engine_before = s.engine
        self.form.reload()
        self._apply_local_visibility()
        self.ctx.schedule_save()

    def _on_engine_change(self, engine: str) -> None:
        """选了预设：接口地址 / 模型名 / Key 换成预设值；选本地预设 = 打开本地开关。"""
        preset = preset_of(engine)
        if not preset:
            return
        s = self.ctx.settings
        if self._engine_before == ENGINE_OPENAI:
            providers.remember(s, "chat")
        if engine == ENGINE_LOCAL:              # 下面就要覆盖端点字段了，先记下云端那套
            s.remember_remote_endpoint(self._engine_before)
        self._engine_before = engine
        s.base_url = preset.get("base_url", "")
        s.model = preset.get("model", "")
        s.api_key = preset.get("api_key", "")
        if engine == ENGINE_OPENAI and (s.openai_provider != providers.CUSTOM
                                        or providers.profiles(s.openai_profiles).get(
                                            providers.CUSTOM)):
            providers.recall(s, "chat", s.openai_provider)
        self._clear_models()
        is_local = engine == ENGINE_LOCAL
        if bool(s.mt_local_enabled) != is_local:
            s.mt_local_enabled = is_local
        self.form.reload()
        self._apply_local_visibility()
        self.ctx.schedule_save()

    # ---------- OpenAI 兼容端点：选哪家、有哪些模型 ----------
    def _build_model_picker(self, form: FormBuilder, card: QWidget) -> None:
        """「获取模型列表」和取回来以后的下拉框；选中一个就填进上面那格。"""
        start = form.grid.count()
        self.models_btn = QPushButton(tr("获取模型列表"), card)
        self.models_btn.clicked.connect(self._fetch_models)
        self.models_label = QLabel("", card)
        self.models_label.setProperty("role", "hint")
        self.models_label.setWordWrap(True)
        row = hbox(self.models_btn, 10, self.models_label)
        row.setStretchFactor(self.models_label, 1)
        form.add_row("", row)
        self._remote_rows += form.widgets_since(start)
        start = form.grid.count()
        self.model_picker = SearchCombo(card)
        self.model_picker.addItem(tr("选一个模型"), "")
        self.model_picker.currentIndexChanged.connect(self._on_model_picked)
        form.add_row("模型列表", self.model_picker)
        self._picker_rows = form.widgets_since(start)
        self._remote_rows += self._picker_rows
        self._models_ticket = 0

    def _fetch_models(self) -> None:
        s = self.ctx.settings
        self._models_ticket += 1
        ticket, url, key, proxy = self._models_ticket, s.base_url, s.api_key, s.translate_proxy
        self.models_label.setText(tr("正在获取…"))
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                found, error = providers.model_ids(url, key, proxy), ""
            except Exception as exc:            # noqa: BLE001
                found, error = [], str(exc)
            post("mt_models_done", {"ticket": ticket, "models": found, "error": error})

        threading.Thread(target=work, name="mt-models", daemon=True).start()

    def _on_models(self, payload: dict) -> None:
        if payload.get("ticket") != self._models_ticket:
            return                              # 取列表的时候换了一家
        found = list(payload.get("models") or [])
        self.models_label.setText(str(payload.get("error") or "")
                                  or tr("共 {n} 个模型", n=len(found)))
        self._fill_models(found)
        self._apply_local_visibility()

    def _fill_models(self, names: list[str]) -> None:
        self.model_picker.blockSignals(True)
        self.model_picker.clear()
        self.model_picker.addItem(tr("选一个模型"), "")
        for name in names:
            self.model_picker.addItem(name, name)
        self.model_picker.setCurrentIndex(
            max(0, self.model_picker.findData(self.ctx.settings.model)))
        self.model_picker.blockSignals(False)

    def _clear_models(self) -> None:
        self._models_ticket += 1
        self._fill_models([])
        self.models_label.setText("")
        self.test_labels[ENGINE_OPENAI].setText("")

    def _on_model_picked(self, index: int) -> None:
        name = self.model_picker.itemData(index)
        edit = self.form.widgets["model"]
        if name and isinstance(edit, QLineEdit):
            edit.setText(name)

    def _on_provider_change(self, value: object) -> None:
        """换一家：原来那家填的先记住，新的这家填过就还原。"""
        s = self.ctx.settings
        providers.remember(s, "chat", self._provider_before)
        providers.recall(s, "chat", str(value))
        self._provider_before = s.openai_provider
        self._clear_models()
        self.form.reload()
        self._apply_local_visibility()
        self.ctx.schedule_save()

    def _refresh_mt_local_labels(self) -> None:
        s = self.ctx.settings
        info = LOCAL_QUANTS.get(s.mt_local_quant) or LOCAL_QUANTS["standard"]
        engine_info: dict = {}
        engine = self.ctx.engine
        if engine is not None:
            try:
                engine_info = engine.local_status()
            except Exception:                   # noqa: BLE001
                engine_info = {}
        model = engine_info.get("model") or {}
        runtime = engine_info.get("runtime") or {}
        service = engine_info.get("service") or {}
        if not self._mt_downloading:
            self.mt_progress.setValue(100 if model.get("installed") else 0)
        self.mt_size_label.setText(tr("文件 {size} · 加载后约占用 {vram} 显存").format(
            size=info["size_text"], vram=info["vram_text"]))
        parts = [
            tr("模型已下载") if model.get("installed") else tr("模型未下载"),
            tr("运行时已安装") if runtime.get("installed") else tr("运行时未安装"),
            (tr("服务运行中（端口 {port}）").format(port=service.get("port", 0))
             if service.get("running") else tr("服务未运行")),
        ]
        self.mt_state_label.setText(" · ".join(parts))
        self.mt_load_btn.setText(tr("重新加载") if service.get("running") else tr("加载模型"))
        quant = s.mt_local_quant
        self.mt_download_btn.setEnabled(not self._mt_downloading and not model.get("installed"))
        self.mt_delete_btn.setEnabled(not self._mt_downloading and local_mt_deletable(quant))
        show_path(self.mt_path_label, model_path(quant), "local")

    # ---------- 下载 / 加载 / 卸载 ----------
    def _mt_local_download(self) -> None:
        if self._mt_downloading:
            return
        self._mt_downloading = True
        # 每次下载一个全新的事件：上一次按过中断不能把这一次立刻掐掉
        cancel = threading.Event()
        self._mt_cancel = cancel
        self.mt_cancel_btn.setEnabled(True)
        quant = self.ctx.settings.mt_local_quant
        post = self.ctx.bridge.post

        def reporter(stage: str):
            def progress(have: int, total: int) -> None:
                post("mt_local_bytes", {"stage": stage, "have": have, "total": total})
            return progress

        def work() -> None:
            from ...models import DownloadCanceled

            try:
                from ...local_models import download_model, ensure_runtime

                post("mt_local_progress", {"step": "runtime"})
                runtime = ensure_runtime(reporter("runtime"), cancel=cancel)
                post("mt_local_progress", {"step": "model"})
                model = download_model(quant, reporter("model"), cancel=cancel)
                post("mt_local_done", {"ok": True, "runtime": runtime, "model": model})
            except DownloadCanceled:
                post("mt_local_done", {"ok": False, "canceled": True, "error": tr("已中断")})
            except Exception as exc:            # noqa: BLE001
                post("mt_local_done", {"ok": False, "error": str(exc)})

        threading.Thread(target=work, name="mt-local-download", daemon=True).start()
        self.mt_progress.setValue(0)
        self.mt_progress_text.setText("0%")
        self.mt_progress_text.setVisible(True)
        self.ctx.flash(tr("正在下载推理运行时（约 30 MB）…"))

    def _mt_local_cancel(self) -> None:
        """中断本地模型/运行时的下载：已下好的部分保留，下次续传。"""
        if self._mt_cancel is None or not self._mt_downloading:
            return
        self._mt_cancel.set()
        self.mt_cancel_btn.setEnabled(False)
        self.mt_progress_text.setText(tr("正在中断…（已下好的部分会保留）"))

    def _mt_local_load(self) -> None:
        engine = self.ctx.engine
        if self._mt_loading or engine is None:
            return
        self._mt_loading = True
        post = self.ctx.bridge.post

        def work() -> None:
            try:
                result = engine.load_local_model()
            except Exception as exc:            # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            post("mt_local_load_done", result)

        threading.Thread(target=work, name="mt-local-load", daemon=True).start()
        self.ctx.flash(tr("正在加载本地模型（首次约 3~8 秒）…"))

    def _mt_local_unload(self) -> None:
        engine = self.ctx.engine
        if engine is None:
            return
        result = engine.unload_local_model()
        self._mt_loading = False
        self._refresh_mt_local_labels()
        self.ctx.flash(tr("已卸载本地模型") if result.get("was_running")
                       else tr("当前没有已加载的本地模型。"))

    def _release_mt_local(self) -> None:
        if self.ctx.engine is not None:
            self.ctx.engine.unload_local_model()

    def _mt_local_delete(self) -> None:
        if self._mt_downloading or self._mt_loading:
            return
        if self.ctx.engine is not None:
            self.ctx.engine.unload_local_model()
        delete_local_mt(self.ctx.settings.mt_local_quant)

    # ---------- 引擎事件 ----------
    def _on_engine_event(self, name: str, payload: dict) -> None:
        payload = payload or {}
        if name == "mt_local_progress":
            self._mt_stage = str(payload.get("step") or "")
            self.mt_progress.setValue(0)        # 换阶段：条归零，别让 100% 挂着
            self.ctx.flash(tr("正在下载推理运行时（约 30 MB）…") if self._mt_stage == "runtime"
                           else tr("正在下载模型文件（1.13~1.45 GB，取决于档位）…"))
        elif name == "mt_local_bytes":
            stage = payload.get("stage") or self._mt_stage
            total = max(1, int(payload.get("total") or 1))
            have = int(payload.get("have") or 0)
            percent = min(100.0, have / total * 100.0)
            self.mt_progress.setValue(round(percent))
            label = tr("推理运行时") if stage == "runtime" else tr("模型文件")
            self.mt_progress_text.setText(
                f"{label} {have / 1048576:.1f} / {total / 1048576:.1f} MB · {percent:.0f}%")
        elif name == "mt_test_done":
            result = self.test_labels.get(str(payload.get("engine")))
            if result is not None:
                result.setText(str(payload.get("text") or ""))
        elif name == "mt_models_done":
            self._on_models(payload)
        elif name == "mt_speed_done":
            self.speed_btn.setEnabled(True)
            self.speed_label.setText(str(payload.get("text") or ""))
        elif name == "mt_local_done":
            self._on_mt_local_done(payload)
        elif name == "mt_local_load_done":
            self._on_mt_local_load_done(payload)

    def _on_mt_local_done(self, payload: dict) -> None:
        self._mt_downloading = False
        self._mt_cancel = None
        self.mt_cancel_btn.setEnabled(False)
        ok = bool(payload.get("ok"))
        canceled = bool(payload.get("canceled"))
        self.mt_progress.setValue(100 if ok else 0)
        if ok:
            self.mt_progress_text.setText("")
        elif canceled:
            self.mt_progress_text.setText(tr("已中断（下次从断点继续）"))
        else:
            self.mt_progress_text.setText(
                tr("下载失败：{err}").format(err=str(payload.get("error"))[:80]))
        self._refresh_mt_local_labels()
        if canceled:
            self.ctx.flash(tr("已中断本地模型的下载"))
            return
        if ok:
            runtime = payload.get("runtime") or {}
            model = payload.get("model") or {}
            text = tr("下载完成：运行时 {tag}，模型 {size}").format(
                tag=runtime.get("tag") or tr("已安装"),
                size=f"{int(model.get('bytes', 0)) / 1073741824:.2f} GB")
        else:
            text = tr("下载失败：{err}").format(err=str(payload.get("error"))[:90])
        self.ctx.flash(text)

    def _on_mt_local_load_done(self, payload: dict) -> None:
        self._mt_loading = False
        self._refresh_mt_local_labels()
        if payload.get("ok"):
            s = self.ctx.settings
            s.apply_engine_preset(ENGINE_LOCAL)
            s.base_url = payload.get("base_url") or s.base_url
            self.form.reload()
            self.ctx.schedule_save()
            text = tr("本地翻译服务已就绪（端口 {port}，{s} 秒）").format(
                port=payload.get("port", 0), s=payload.get("ready_s", 0))
        else:
            text = tr("加载失败：{err}").format(err=str(payload.get("error"))[:90])
        self.ctx.flash(text)

    # ---------- 添加语言 ----------
    def _add_custom_language(self) -> None:
        """从 ISO 639-1 全表里下拉选一门语言，选完立刻出现在两个语言下拉框里。"""
        taken = {str(code).lower() for code in LANG_LABELS}
        pending = [(code, en, cn) for code, en, cn in ISO_LANGS if code.lower() not in taken]
        if not pending:
            self.ctx.flash(tr("内置列表已经包含全部 ISO 语言"))
            return
        holder: dict[str, Combo] = {}

        def extra(card, column) -> None:
            combo = SearchCombo(card)
            for code, en, cn in pending:
                combo.addItem(f"{code} · {iso_name(en, cn)}", code)
            column.addWidget(combo)
            holder["combo"] = combo

        def done(value: object) -> None:
            combo = holder.get("combo")
            if value and combo is not None and 0 <= combo.currentIndex() < len(pending):
                self._commit_custom_language(pending[combo.currentIndex()])

        host = self.ctx.host
        if host is None:
            return
        host.choice("添加语言",
                    "从 ISO 639-1 全表里选一门语言，选完它就会出现在上面两个语言下拉框里。",
                    [("取消", False, "ghost"), ("确定", True, "primary")],
                    on_done=done, extra=extra)

    def _commit_custom_language(self, entry: tuple[str, str, str]) -> None:
        code, english, chinese = entry
        s = self.ctx.settings
        lines = [ln.strip() for ln in (s.custom_langs or "").splitlines() if ln.strip()]
        lines = [ln for ln in lines if ln.partition("=")[0].strip().lower() != code.lower()]
        lines.append(f"{code}={english}")
        s.custom_langs = chr(10).join(lines)
        refresh_languages(s.custom_langs)
        self.ctx.schedule_save()
        self.ctx.flash(tr("已添加语言：{name}", name=iso_name(english, chinese)))
        self.ctx.rebuild_requested.emit()       # 各页的语言下拉立刻能选到
