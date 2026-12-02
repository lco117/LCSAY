"""界面多语言（i18n）。

约定：
- **msgid 就是中文原文**。代码里所有界面文案都写成 `tr("中文原文")`，
  目录里查不到就原样返回 —— 漏翻的地方退化成中文，不会出现空字符串或 key。
- 带变量的文案用 `{}` 占位，调用处 `tr("已加载 · {backend}", backend=...)`。
- 切换语言不需要重启：`set_language()` 之后 App 重建一次界面（`_apply_theme` 的
  同一条路径），所有文案重新取一遍。
- 反向表 `untr()` 给下拉框用：控件里显示的是译文，读回来要还原成 msgid。

当前支持 7 种界面语言：中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский。
"""

from __future__ import annotations

import logging

log = logging.getLogger("i18n")

#: 兜底语言：非法/缺失的 ui_lang 一律退回英文（第一次打开的人多半还没选过语言）
DEFAULT = "en"

# 界面语言清单（code, 该语言自己的写法）
LANGUAGES: list[tuple[str, str]] = [
    ("zh", "中文"),
    ("en", "English"),
    ("ja", "日本語"),
    ("de", "Deutsch"),
    ("ko", "한국어"),
    ("es", "Español"),
    ("ru", "Русский"),
]

_current = DEFAULT
_reverse: dict[str, str] = {}

CATALOG: dict[str, dict[str, str]] = {
    "en": {
        # 主界面
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "Say one sentence — it lands in chatbox and overlay as translation",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "Press the hotkey to speak; captions appear here and at the bottom of the screen",
        "本次会话": "This session",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "Source (ASR) / translation; the two right columns are per-row latency",
        "原文（STT）": "Source (STT)",
        "译文": "Translation",
        "翻译": "Translate",
        "复制表格": "Copy table",
        "清空": "Clear",
        "打开历史": "Open history",
        "共 {n} 条": "{n} rows",
        # 页签
        "控制": "Control",
        "识别": "Speech",
        "热词表": "Hotwords",
        "启用热词表": "Enable hotword list",
        "填入示例": "Fill example",
        "立即生效": "Apply now",
        "输出": "Output",
        "模型与关于": "Model & about",
        # 识别页
        "麦克风": "Microphone",
        "刷新": "Refresh",
        "说话方式": "Talk mode",
        "识别后端": "ASR backend",
        "字幕重识别间隔 ms（0=自动）": "Caption re-decode interval ms (0=auto)",
        "字幕窗口秒数": "Caption window (s)",
        "静音判定 ms（连续监听）": "Silence threshold ms (VAD mode)",
        "单段上限秒": "Max segment (s)",
        "实时字幕（边说边出字；连续监听时也显示）": "Live captions (type-as-you-speak; also in VAD mode)",
        "启动时自动加载模型（不用等第一次按热键）": "Load model at startup (no wait on the first hotkey)",
        # 翻译页
        "翻译引擎": "Translation engine",
        "接口地址 base_url": "Base URL",
        "模型名": "Model",
        "源语言 → 目标语言": "Source → target",
        "并发 / 并条句数": "Workers / sentences per bubble",
        "前文句数": "Context sentences",
        "短句并条上限字数": "Merge short bubbles below (chars)",
        "单条最短停留秒": "Min dwell per bubble (s)",
        "请求超时秒": "Request timeout (s)",
        "自定义系统提示词（留空用内置）": "Custom system prompt (empty = built-in)",
        "译文后面带上原文（译文 (原文)）": "Append source after translation",
        # 输出页
        "发送到 VRChat chatbox（OSC）": "Send to VRChat chatbox (OSC)",
        "OSC 地址 / 端口": "OSC address / port",
        "同时写入系统剪贴板": "Also write to clipboard",
        "剪贴板内容": "Clipboard content",
        "粘贴时机": "When to paste",
        "粘贴前延迟 ms": "Paste delay (ms)",
        "显示底部悬浮条（鼠标穿透）": "Show bottom overlay (click-through)",
        "气泡单条硬限 144 字符。": "VRChat caps a bubble at 144 characters.",
        "单条字符上限": "Chars per bubble",
        "翻页上限 / 每页秒": "Max pages / dwell per page (s)",
        "句间分隔": "Sentence separator",
        "悬浮条尺寸": "Overlay size",
        "悬浮条主题": "Overlay theme",
        "透明度 / 底部间距": "Opacity / bottom gap",
        "距底 px": "Gap px",
        "发送时播放提示音": "Play a sound on send",
        # 模型页
        "ASR 模型": "ASR model",
        "下载源": "Download source",
        "下载模型": "Download model",
        "加载模型": "Load model",
        "重新加载": "Reload",
        "热键": "Hotkey",
        "应用热键": "Apply hotkey",
        "外观主题": "Theme",
        "界面语言": "Language",
        "日志级别": "Log level",
        "打开数据目录": "Open data folder",
        "打开日志": "Open log",
        "检查更新": "Check for updates",
        "项目主页": "Project page",
        "按热键说话，再按一次收尾": "Press the hotkey to talk, press again to finish",
        # 取值标签
        "深色": "Dark",
        "浅色": "Light",
        "跟随主界面": "Follow app",
        "小": "Small",
        "中": "Medium",
        "大": "Large",
        "一句一行（nl）": "One per line (nl)",
        "空格隔开（space）": "Space separated (space)",
        "不分行，直接接在后面（none）": "Continuous (none)",
        "按住/按一下热键定界（ptt）": "Hold / toggle hotkey (ptt)",
        "常开连续监听，VAD 自动切句（vad）": "Always listening, VAD splits (vad)",
        "cpu（不占显存，约 4 倍实时）": "cpu (no VRAM, ~4x realtime)",
        "vulkan（低延迟，占显存）": "vulkan (low latency, uses VRAM)",
        "原文（ASR）": "Source (ASR)",
        "译文 (原文)": "Translation (source)",
        "会话结束时粘一次": "Once per session",
        "每发一条就粘": "Paste every bubble",
        "中文": "Chinese",
        "英语": "English",
        "日语": "Japanese",
        "韩语": "Korean",
        "西班牙语": "Spanish",
        "法语": "French",
        "德语": "German",
        "俄语": "Russian",
    },
    "ja": {
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "話すだけで、チャットボックスとオーバーレイに訳文が出ます",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "ホットキーで話し始めます。字幕はここ左上と画面下部に同時に出ます",
        "本次会话": "今回のセッション",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "原文（ASR）/ 訳文。右の2列はそれぞれの所要時間",
        "原文（STT）": "原文（STT）",
        "译文": "訳文",
        "翻译": "翻訳",
        "复制表格": "表をコピー",
        "清空": "クリア",
        "打开历史": "履歴を開く",
        "共 {n} 条": "{n} 件",
        "控制": "操作",
        "识别": "音声認識",
        "热词表": "ホットワード",
        "启用热词表": "ホットワードを有効化",
        "填入示例": "例を入力",
        "立即生效": "すぐ反映",
        "输出": "出力",
        "模型与关于": "モデル・情報",
        "麦克风": "マイク",
        "刷新": "更新",
        "说话方式": "話し方",
        "识别后端": "認識バックエンド",
        "字幕重识别间隔 ms（0=自动）": "字幕の再認識間隔 ms（0=自動）",
        "字幕窗口秒数": "字幕ウィンドウ秒数",
        "静音判定 ms（连续监听）": "無音判定 ms（連続監視）",
        "单段上限秒": "1区間の上限秒",
        "实时字幕（边说边出字；连续监听时也显示）": "リアルタイム字幕（話しながら表示・連続監視でも表示）",
        "启动时自动加载模型（不用等第一次按热键）": "起動時にモデルを読み込む（初回のホットキーを待たない）",
        "翻译引擎": "翻訳エンジン",
        "接口地址 base_url": "エンドポイント base_url",
        "模型名": "モデル名",
        "源语言 → 目标语言": "原文言語 → 訳文言語",
        "并发 / 并条句数": "並列数 / 1通りの文数",
        "前文句数": "文脈の文数",
        "短句并条上限字数": "短文をまとめる上限文字数",
        "单条最短停留秒": "1件の最短表示秒",
        "请求超时秒": "リクエストのタイムアウト秒",
        "自定义系统提示词（留空用内置）": "カスタム system プロンプト（空欄で内蔵）",
        "译文后面带上原文（译文 (原文)）": "訳文の後ろに原文を付ける",
        "发送到 VRChat chatbox（OSC）": "VRChat チャットボックスへ送信（OSC）",
        "OSC 地址 / 端口": "OSC アドレス / ポート",
        "同时写入系统剪贴板": "クリップボードにも書き込む",
        "剪贴板内容": "クリップボードの中身",
        "粘贴时机": "貼り付けのタイミング",
        "粘贴前延迟 ms": "貼り付け前の待ち ms",
        "显示底部悬浮条（鼠标穿透）": "下部オーバーレイを表示（マウス透過）",
        "气泡单条硬限 144 字符。": "チャットボックスは1件144文字まで。",
        "单条字符上限": "1件の文字数上限",
        "翻页上限 / 每页秒": "最大ページ数 / ページ表示秒",
        "句间分隔": "文の区切り",
        "悬浮条尺寸": "オーバーレイのサイズ",
        "悬浮条主题": "オーバーレイのテーマ",
        "透明度 / 底部间距": "不透明度 / 下端の余白",
        "距底 px": "下端 px",
        "发送时播放提示音": "送信時に音を鳴らす",
        "ASR 模型": "ASR モデル",
        "下载源": "ダウンロード元",
        "下载模型": "モデルをダウンロード",
        "加载模型": "モデルを読み込む",
        "重新加载": "再読み込み",
        "热键": "ホットキー",
        "应用热键": "ホットキーを適用",
        "外观主题": "外観テーマ",
        "界面语言": "表示言語",
        "日志级别": "ログレベル",
        "打开数据目录": "データフォルダを開く",
        "打开日志": "ログを開く",
        "检查更新": "更新を確認",
        "项目主页": "プロジェクトページ",
        "按热键说话，再按一次收尾": "ホットキーで話し、もう一度押すと終了",
        "深色": "ダーク",
        "浅色": "ライト",
        "跟随主界面": "アプリに合わせる",
        "小": "小",
        "中": "中",
        "大": "大",
        "一句一行（nl）": "1文1行（nl）",
        "空格隔开（space）": "スペース区切り（space）",
        "不分行，直接接在后面（none）": "改行なしで連結（none）",
        "按住/按一下热键定界（ptt）": "ホットキーで区切る（ptt）",
        "常开连续监听，VAD 自动切句（vad）": "常時監視・VAD で自動区切り（vad）",
        "cpu（不占显存，约 4 倍实时）": "cpu（VRAM 未使用・約4倍速）",
        "vulkan（低延迟，占显存）": "vulkan（低遅延・VRAM 使用）",
        "原文（ASR）": "原文（ASR）",
        "译文 (原文)": "訳文（原文）",
        "会话结束时粘一次": "セッション終了時に1回",
        "每发一条就粘": "1件ごとに貼り付け",
        "中文": "中国語",
        "英语": "英語",
        "日语": "日本語",
        "韩语": "韓国語",
        "西班牙语": "スペイン語",
        "法语": "フランス語",
        "德语": "ドイツ語",
        "俄语": "ロシア語",
    },
    "de": {
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "Sprich einen Satz — Untertitel erscheinen in Chatbox und Overlay",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "Hotkey drücken und sprechen; Untertitel erscheinen hier und unten am Bildschirm",
        "本次会话": "Diese Sitzung",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "Original (ASR) / Übersetzung; die zwei rechten Spalten sind die Latenzen",
        "原文（STT）": "Original (STT)",
        "译文": "Übersetzung",
        "翻译": "Übersetzen",
        "复制表格": "Tabelle kopieren",
        "清空": "Leeren",
        "打开历史": "Verlauf öffnen",
        "共 {n} 条": "{n} Zeilen",
        "控制": "Steuerung",
        "识别": "Sprache",
        "热词表": "Hotwords",
        "启用热词表": "Hotword-Liste aktivieren",
        "填入示例": "Beispiel einfügen",
        "立即生效": "Sofort anwenden",
        "输出": "Ausgabe",
        "模型与关于": "Modell & Info",
        "麦克风": "Mikrofon",
        "刷新": "Aktualisieren",
        "说话方式": "Sprechmodus",
        "识别后端": "ASR-Backend",
        "字幕重识别间隔 ms（0=自动）": "Untertitel-Intervall ms (0=auto)",
        "字幕窗口秒数": "Untertitel-Fenster (s)",
        "静音判定 ms（连续监听）": "Stille-Schwelle ms (VAD-Modus)",
        "单段上限秒": "Max. Segment (s)",
        "实时字幕（边说边出字；连续监听时也显示）": "Live-Untertitel (beim Sprechen; auch im VAD-Modus)",
        "启动时自动加载模型（不用等第一次按热键）": "Modell beim Start laden (kein Warten beim ersten Hotkey)",
        "翻译引擎": "Übersetzungs-Engine",
        "接口地址 base_url": "Basis-URL",
        "模型名": "Modell",
        "源语言 → 目标语言": "Quelle → Ziel",
        "并发 / 并条句数": "Worker / Sätze pro Bubble",
        "前文句数": "Kontextsätze",
        "短句并条上限字数": "Kurze Bubbles zusammenfassen ab (Zeichen)",
        "单条最短停留秒": "Min. Anzeige pro Bubble (s)",
        "请求超时秒": "Zeitlimit (s)",
        "自定义系统提示词（留空用内置）": "Eigener System-Prompt (leer = eingebaut)",
        "译文后面带上原文（译文 (原文)）": "Original hinter der Übersetzung anhängen",
        "发送到 VRChat chatbox（OSC）": "An VRChat-Chatbox senden (OSC)",
        "OSC 地址 / 端口": "OSC-Adresse / Port",
        "同时写入系统剪贴板": "Auch in die Zwischenablage schreiben",
        "剪贴板内容": "Inhalt der Zwischenablage",
        "粘贴时机": "Zeitpunkt des Einfügens",
        "粘贴前延迟 ms": "Verzögerung vor dem Einfügen (ms)",
        "显示底部悬浮条（鼠标穿透）": "Overlay unten anzeigen (klickdurchlässig)",
        "气泡单条硬限 144 字符。": "Die Chatbox erlaubt 144 Zeichen pro Bubble.",
        "单条字符上限": "Zeichen pro Bubble",
        "翻页上限 / 每页秒": "Max. Seiten / Sekunden je Seite",
        "句间分隔": "Satz-Trenner",
        "悬浮条尺寸": "Overlay-Größe",
        "悬浮条主题": "Overlay-Design",
        "透明度 / 底部间距": "Deckkraft / Abstand unten",
        "距底 px": "Abstand px",
        "发送时播放提示音": "Ton beim Senden abspielen",
        "ASR 模型": "ASR-Modell",
        "下载源": "Download-Quelle",
        "下载模型": "Modell herunterladen",
        "加载模型": "Modell laden",
        "重新加载": "Neu laden",
        "热键": "Hotkey",
        "应用热键": "Hotkey übernehmen",
        "外观主题": "Design",
        "界面语言": "Sprache",
        "日志级别": "Log-Level",
        "打开数据目录": "Datenordner öffnen",
        "打开日志": "Log öffnen",
        "检查更新": "Nach Updates suchen",
        "项目主页": "Projektseite",
        "按热键说话，再按一次收尾": "Hotkey drücken zum Sprechen, erneut drücken zum Beenden",
        "深色": "Dunkel",
        "浅色": "Hell",
        "跟随主界面": "Wie die App",
        "小": "Klein",
        "中": "Mittel",
        "大": "Groß",
        "一句一行（nl）": "Eine pro Zeile (nl)",
        "空格隔开（space）": "Mit Leerzeichen (space)",
        "不分行，直接接在后面（none）": "Fortlaufend (none)",
        "按住/按一下热键定界（ptt）": "Hotkey halten/umschalten (ptt)",
        "常开连续监听，VAD 自动切句（vad）": "Dauerhören, VAD trennt (vad)",
        "cpu（不占显存，约 4 倍实时）": "cpu (kein VRAM, ca. 4x Echtzeit)",
        "vulkan（低延迟，占显存）": "vulkan (geringe Latenz, nutzt VRAM)",
        "原文（ASR）": "Original (ASR)",
        "译文 (原文)": "Übersetzung (Original)",
        "会话结束时粘一次": "Einmal pro Sitzung",
        "每发一条就粘": "Bei jeder Bubble",
        "中文": "Chinesisch",
        "英语": "Englisch",
        "日语": "Japanisch",
        "韩语": "Koreanisch",
        "西班牙语": "Spanisch",
        "法语": "Französisch",
        "德语": "Deutsch",
        "俄语": "Russisch"
    },
    "ko": {
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "말하면 채팅박스와 오버레이에 번역이 바로 나옵니다",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "핫키를 눌러 말하세요. 자막은 여기와 화면 아래에 동시에 표시됩니다",
        "本次会话": "이번 세션",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "원문(ASR) / 번역. 오른쪽 두 열은 각 단계 소요 시간",
        "原文（STT）": "원문(STT)",
        "译文": "번역",
        "翻译": "번역",
        "复制表格": "표 복사",
        "清空": "비우기",
        "打开历史": "기록 열기",
        "共 {n} 条": "{n}건",
        "控制": "제어",
        "识别": "음성 인식",
        "热词表": "핫워드",
        "启用热词表": "핫워드 목록 사용",
        "填入示例": "예시 채우기",
        "立即生效": "바로 적용",
        "输出": "출력",
        "模型与关于": "모델 · 정보",
        "麦克风": "마이크",
        "刷新": "새로 고침",
        "说话方式": "말하기 방식",
        "识别后端": "인식 백엔드",
        "字幕重识别间隔 ms（0=自动）": "자막 재인식 간격 ms (0=자동)",
        "字幕窗口秒数": "자막 창 초",
        "静音判定 ms（连续监听）": "무음 판정 ms (연속 청취)",
        "单段上限秒": "구간 최대 초",
        "实时字幕（边说边出字；连续监听时也显示）": "실시간 자막 (말하는 동시에 표시 · 연속 청취에서도 표시)",
        "启动时自动加载模型（不用等第一次按热键）": "시작 시 모델 로드 (첫 핫키를 기다리지 않음)",
        "翻译引擎": "번역 엔진",
        "接口地址 base_url": "엔드포인트 base_url",
        "模型名": "모델 이름",
        "源语言 → 目标语言": "원문 언어 → 번역 언어",
        "并发 / 并条句数": "동시 처리 / 한 줄 문장 수",
        "前文句数": "문맥 문장 수",
        "短句并条上限字数": "짧은 문장 합치기 기준 글자 수",
        "单条最短停留秒": "한 줄 최소 표시 초",
        "请求超时秒": "요청 타임아웃 초",
        "自定义系统提示词（留空用内置）": "사용자 시스템 프롬프트 (비우면 내장)",
        "译文后面带上原文（译文 (原文)）": "번역 뒤에 원문 붙이기",
        "发送到 VRChat chatbox（OSC）": "VRChat 채팅박스로 전송 (OSC)",
        "OSC 地址 / 端口": "OSC 주소 / 포트",
        "同时写入系统剪贴板": "클립보드에도 쓰기",
        "剪贴板内容": "클립보드 내용",
        "粘贴时机": "붙여넣기 시점",
        "粘贴前延迟 ms": "붙여넣기 전 지연 ms",
        "显示底部悬浮条（鼠标穿透）": "하단 오버레이 표시 (마우스 통과)",
        "气泡单条硬限 144 字符。": "채팅박스는 한 줄에 144자까지입니다.",
        "单条字符上限": "한 줄 글자 수 제한",
        "翻页上限 / 每页秒": "최대 페이지 / 페이지당 초",
        "句间分隔": "문장 구분",
        "悬浮条尺寸": "오버레이 크기",
        "悬浮条主题": "오버레이 테마",
        "透明度 / 底部间距": "투명도 / 하단 여백",
        "距底 px": "하단 px",
        "发送时播放提示音": "전송 시 소리 재생",
        "ASR 模型": "ASR 모델",
        "下载源": "다운로드 소스",
        "下载模型": "모델 다운로드",
        "加载模型": "모델 불러오기",
        "重新加载": "다시 불러오기",
        "热键": "핫키",
        "应用热键": "핫키 적용",
        "外观主题": "테마",
        "界面语言": "언어",
        "日志级别": "로그 레벨",
        "打开数据目录": "데이터 폴더 열기",
        "打开日志": "로그 열기",
        "检查更新": "업데이트 확인",
        "项目主页": "프로젝트 페이지",
        "按热键说话，再按一次收尾": "핫키로 말하고 다시 눌러 마무리",
        "深色": "어둡게",
        "浅色": "밝게",
        "跟随主界面": "앱 설정 따르기",
        "小": "작게",
        "中": "보통",
        "大": "크게",
        "一句一行（nl）": "한 줄에 한 문장 (nl)",
        "空格隔开（space）": "공백으로 구분 (space)",
        "不分行，直接接在后面（none）": "줄바꿈 없이 이어 붙이기 (none)",
        "按住/按一下热键定界（ptt）": "핫키로 구간 지정 (ptt)",
        "常开连续监听，VAD 自动切句（vad）": "항상 청취, VAD 자동 분할 (vad)",
        "cpu（不占显存，约 4 倍实时）": "cpu (VRAM 미사용, 약 4배속)",
        "vulkan（低延迟，占显存）": "vulkan (저지연, VRAM 사용)",
        "原文（ASR）": "원문(ASR)",
        "译文 (原文)": "번역 (원문)",
        "会话结束时粘一次": "세션 종료 시 한 번",
        "每发一条就粘": "한 줄마다 붙여넣기",
        "中文": "중국어",
        "英语": "영어",
        "日语": "일본어",
        "韩语": "한국어",
        "西班牙语": "스페인어",
        "法语": "프랑스어",
        "德语": "독일어",
        "俄语": "러시아어"
    },
    "es": {
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "Di una frase — la traducción aparece en el chatbox y en el overlay",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "Pulsa la tecla rápida para hablar; los subtítulos salen aquí y abajo",
        "本次会话": "Esta sesión",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "Original (ASR) / traducción; las dos columnas de la derecha son las latencias",
        "原文（STT）": "Original (STT)",
        "译文": "Traducción",
        "翻译": "Traducir",
        "复制表格": "Copiar tabla",
        "清空": "Vaciar",
        "打开历史": "Abrir historial",
        "共 {n} 条": "{n} filas",
        "控制": "Control",
        "识别": "Voz",
        "热词表": "Palabras clave",
        "启用热词表": "Activar lista de palabras clave",
        "填入示例": "Rellenar ejemplo",
        "立即生效": "Aplicar ahora",
        "输出": "Salida",
        "模型与关于": "Modelo e info",
        "麦克风": "Micrófono",
        "刷新": "Actualizar",
        "说话方式": "Modo de habla",
        "识别后端": "Backend ASR",
        "字幕重识别间隔 ms（0=自动）": "Intervalo de subtítulos ms (0=auto)",
        "字幕窗口秒数": "Ventana de subtítulos (s)",
        "静音判定 ms（连续监听）": "Umbral de silencio ms (modo VAD)",
        "单段上限秒": "Segmento máx. (s)",
        "实时字幕（边说边出字；连续监听时也显示）": "Subtítulos en vivo (mientras hablas; también en modo VAD)",
        "启动时自动加载模型（不用等第一次按热键）": "Cargar el modelo al iniciar (sin esperar la primera tecla)",
        "翻译引擎": "Motor de traducción",
        "接口地址 base_url": "URL base",
        "模型名": "Modelo",
        "源语言 → 目标语言": "Origen → destino",
        "并发 / 并条句数": "Hilos / frases por burbuja",
        "前文句数": "Frases de contexto",
        "短句并条上限字数": "Unir burbujas cortas por debajo de (caracteres)",
        "单条最短停留秒": "Permanencia mínima (s)",
        "请求超时秒": "Tiempo límite (s)",
        "自定义系统提示词（留空用内置）": "Prompt de sistema propio (vacío = integrado)",
        "译文后面带上原文（译文 (原文)）": "Añadir el original tras la traducción",
        "发送到 VRChat chatbox（OSC）": "Enviar al chatbox de VRChat (OSC)",
        "OSC 地址 / 端口": "Dirección / puerto OSC",
        "同时写入系统剪贴板": "Escribir también en el portapapeles",
        "剪贴板内容": "Contenido del portapapeles",
        "粘贴时机": "Cuándo pegar",
        "粘贴前延迟 ms": "Retardo antes de pegar (ms)",
        "显示底部悬浮条（鼠标穿透）": "Mostrar overlay inferior (clics pasan)",
        "气泡单条硬限 144 字符。": "El chatbox admite 144 caracteres por burbuja.",
        "单条字符上限": "Caracteres por burbuja",
        "翻页上限 / 每页秒": "Máx. páginas / seg. por página",
        "句间分隔": "Separador de frases",
        "悬浮条尺寸": "Tamaño del overlay",
        "悬浮条主题": "Tema del overlay",
        "透明度 / 底部间距": "Opacidad / margen inferior",
        "距底 px": "Margen px",
        "发送时播放提示音": "Reproducir sonido al enviar",
        "ASR 模型": "Modelo ASR",
        "下载源": "Origen de descarga",
        "下载模型": "Descargar modelo",
        "加载模型": "Cargar modelo",
        "重新加载": "Recargar",
        "热键": "Tecla rápida",
        "应用热键": "Aplicar tecla",
        "外观主题": "Tema",
        "界面语言": "Idioma",
        "日志级别": "Nivel de log",
        "打开数据目录": "Abrir carpeta de datos",
        "打开日志": "Abrir registro",
        "检查更新": "Buscar actualizaciones",
        "项目主页": "Página del proyecto",
        "按热键说话，再按一次收尾": "Pulsa la tecla para hablar y otra vez para terminar",
        "深色": "Oscuro",
        "浅色": "Claro",
        "跟随主界面": "Igual que la app",
        "小": "Pequeño",
        "中": "Mediano",
        "大": "Grande",
        "一句一行（nl）": "Una por línea (nl)",
        "空格隔开（space）": "Separadas por espacio (space)",
        "不分行，直接接在后面（none）": "Continuo (none)",
        "按住/按一下热键定界（ptt）": "Mantener/alternar tecla (ptt)",
        "常开连续监听，VAD 自动切句（vad）": "Escucha continua, VAD separa (vad)",
        "cpu（不占显存，约 4 倍实时）": "cpu (sin VRAM, ~4x tiempo real)",
        "vulkan（低延迟，占显存）": "vulkan (baja latencia, usa VRAM)",
        "原文（ASR）": "Original (ASR)",
        "译文 (原文)": "Traducción (original)",
        "会话结束时粘一次": "Una vez por sesión",
        "每发一条就粘": "En cada burbuja",
        "中文": "Chino",
        "英语": "Inglés",
        "日语": "Japonés",
        "韩语": "Coreano",
        "西班牙语": "Español",
        "法语": "Francés",
        "德语": "Alemán",
        "俄语": "Ruso"
    },
    "ru": {
        "说一句话，VRChat 气泡与悬浮条里直接出译文": "Скажи фразу — перевод сразу в чатбоксе и оверлее",
        "按热键开始说话；字幕会在这里和屏幕底部同时出现": "Нажмите горячую клавишу и говорите; субтитры появятся здесь и внизу экрана",
        "本次会话": "Этот сеанс",
        "原文（ASR）/ 译文，右侧两列是各自的耗时": "Оригинал (ASR) / перевод; два правых столбца — задержки",
        "原文（STT）": "Оригинал (STT)",
        "译文": "Перевод",
        "翻译": "Перевод",
        "复制表格": "Копировать таблицу",
        "清空": "Очистить",
        "打开历史": "Открыть историю",
        "共 {n} 条": "{n} строк",
        "控制": "Управление",
        "识别": "Речь",
        "热词表": "Ключевые слова",
        "启用热词表": "Включить список слов",
        "填入示例": "Заполнить примером",
        "立即生效": "Применить сейчас",
        "输出": "Вывод",
        "模型与关于": "Модель и инфо",
        "麦克风": "Микрофон",
        "刷新": "Обновить",
        "说话方式": "Режим речи",
        "识别后端": "Бэкенд ASR",
        "字幕重识别间隔 ms（0=自动）": "Интервал субтитров мс (0=авто)",
        "字幕窗口秒数": "Окно субтитров (с)",
        "静音判定 ms（连续监听）": "Порог тишины мс (режим VAD)",
        "单段上限秒": "Макс. сегмент (с)",
        "实时字幕（边说边出字；连续监听时也显示）": "Живые субтитры (печатаются во время речи; и в режиме VAD)",
        "启动时自动加载模型（不用等第一次按热键）": "Загружать модель при старте (без ожидания первой клавиши)",
        "翻译引擎": "Движок перевода",
        "接口地址 base_url": "Базовый URL",
        "模型名": "Модель",
        "源语言 → 目标语言": "Исходный → целевой",
        "并发 / 并条句数": "Потоки / фраз в сообщении",
        "前文句数": "Фраз контекста",
        "短句并条上限字数": "Объединять короткие до (символов)",
        "单条最短停留秒": "Мин. показ сообщения (с)",
        "请求超时秒": "Таймаут запроса (с)",
        "自定义系统提示词（留空用内置）": "Свой system-промпт (пусто = встроенный)",
        "译文后面带上原文（译文 (原文)）": "Добавлять оригинал после перевода",
        "发送到 VRChat chatbox（OSC）": "Отправлять в чатбокс VRChat (OSC)",
        "OSC 地址 / 端口": "Адрес / порт OSC",
        "同时写入系统剪贴板": "Также писать в буфер обмена",
        "剪贴板内容": "Содержимое буфера",
        "粘贴时机": "Когда вставлять",
        "粘贴前延迟 ms": "Задержка перед вставкой мс",
        "显示底部悬浮条（鼠标穿透）": "Показывать нижний оверлей (клики проходят)",
        "气泡单条硬限 144 字符。": "Чатбокс вмещает 144 символа на сообщение.",
        "单条字符上限": "Символов на сообщение",
        "翻页上限 / 每页秒": "Макс. страниц / сек. на страницу",
        "句间分隔": "Разделитель фраз",
        "悬浮条尺寸": "Размер оверлея",
        "悬浮条主题": "Тема оверлея",
        "透明度 / 底部间距": "Прозрачность / отступ снизу",
        "距底 px": "Отступ px",
        "发送时播放提示音": "Звук при отправке",
        "ASR 模型": "Модель ASR",
        "下载源": "Источник загрузки",
        "下载模型": "Скачать модель",
        "加载模型": "Загрузить модель",
        "重新加载": "Перезагрузить",
        "热键": "Горячая клавиша",
        "应用热键": "Применить клавишу",
        "外观主题": "Тема",
        "界面语言": "Язык",
        "日志级别": "Уровень логов",
        "打开数据目录": "Открыть папку данных",
        "打开日志": "Открыть лог",
        "检查更新": "Проверить обновления",
        "项目主页": "Страница проекта",
        "按热键说话，再按一次收尾": "Нажмите клавишу, чтобы говорить, ещё раз — чтобы закончить",
        "深色": "Тёмная",
        "浅色": "Светлая",
        "跟随主界面": "Как в приложении",
        "小": "Малый",
        "中": "Средний",
        "大": "Большой",
        "一句一行（nl）": "По одному в строке (nl)",
        "空格隔开（space）": "Через пробел (space)",
        "不分行，直接接在后面（none）": "Без переносов (none)",
        "按住/按一下热键定界（ptt）": "Удержание/переключение (ptt)",
        "常开连续监听，VAD 自动切句（vad）": "Постоянное прослушивание, VAD режет (vad)",
        "cpu（不占显存，约 4 倍实时）": "cpu (без VRAM, ~4x реального времени)",
        "vulkan（低延迟，占显存）": "vulkan (низкая задержка, использует VRAM)",
        "原文（ASR）": "Оригинал (ASR)",
        "译文 (原文)": "Перевод (оригинал)",
        "会话结束时粘一次": "Один раз за сеанс",
        "每发一条就粘": "На каждое сообщение",
        "中文": "Китайский",
        "英语": "Английский",
        "日语": "Японский",
        "韩语": "Корейский",
        "西班牙语": "Испанский",
        "法语": "Французский",
        "德语": "Немецкий",
        "俄语": "Русский"
    },
}


# ---------- 后补文案 ----------
# 上面七个语言的大字典是按主题排好的，往中间插行很容易插到别的段落里。
# 后来新加的条目统一放这张表，模块加载时并进 CATALOG（同 key 后者覆盖）。
_EXTRA_CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "分通道统计": "Per-channel stats",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "Microphone, speaker and screen text are three separate pipelines, so their "
            "latency is never averaged together: a slow microphone sentence and a slow "
            "speaker sentence are two different things. The ring on the left is the share "
            "of sentences; on the right each channel has two bars comparing its average "
            "recognition / translation time.",
        "还没有数据": "No data yet",
        "说几句话就有了": "Say a few sentences and it fills in",
        "{n} 句 · {pct}%": "{n} sentences · {pct}%",
        "0 句": "0 sentences",
        "总句数": "Total sentences",
    },
    "ja": {
        "分通道统计": "チャンネル別統計",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "マイク・スピーカー・画面テキストは別々の経路なので、遅延をまとめて平均しません。"
            "左のリングは文数の割合、右は各経路の平均認識／平均翻訳時間を2本のバーで比べたものです。",
        "还没有数据": "まだデータがありません",
        "说几句话就有了": "数文話すと表示されます",
        "{n} 句 · {pct}%": "{n} 文 · {pct}%",
        "0 句": "0 文",
        "总句数": "合計文数",
    },
    "de": {
        "分通道统计": "Statistik je Kanal",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "Mikrofon, Lautsprecher und Bildschirmtext sind drei getrennte Wege, ihre "
            "Latenz wird nie zusammen gemittelt: ein langsamer Mikrofonsatz und ein "
            "langsamer Lautsprecher-Satz sind zwei Dinge. Der Ring links zeigt den Anteil "
            "an Sätzen, rechts vergleichen zwei Balken je Kanal die mittlere "
            "Erkennungs- / Übersetzungszeit.",
        "还没有数据": "Noch keine Daten",
        "说几句话就有了": "Sprich ein paar Sätze, dann füllt es sich",
        "{n} 句 · {pct}%": "{n} Sätze · {pct}%",
        "0 句": "0 Sätze",
        "总句数": "Sätze gesamt",
    },
    "ko": {
        "分通道统计": "채널별 통계",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "마이크, 스피커, 화면 텍스트는 서로 다른 경로이므로 지연 시간을 함께 평균하지 않습니다. "
            "왼쪽 링은 문장 비율, 오른쪽은 경로별 평균 인식/번역 시간을 두 개의 막대로 비교한 것입니다.",
        "还没有数据": "아직 데이터가 없습니다",
        "说几句话就有了": "몇 문장 말하면 채워집니다",
        "{n} 句 · {pct}%": "{n} 문장 · {pct}%",
        "0 句": "0 문장",
        "总句数": "총 문장 수",
    },
    "es": {
        "分通道统计": "Estadísticas por canal",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "Micrófono, altavoz y texto de pantalla son tres rutas distintas, así que su "
            "latencia nunca se promedia en conjunto: una frase lenta del micrófono y una "
            "del altavoz son cosas distintas. El anillo de la izquierda es el reparto de "
            "frases; a la derecha cada canal tiene dos barras que comparan su tiempo medio "
            "de reconocimiento / traducción.",
        "还没有数据": "Aún no hay datos",
        "说几句话就有了": "Di algunas frases y se llena",
        "{n} 句 · {pct}%": "{n} frases · {pct}%",
        "0 句": "0 frases",
        "总句数": "Frases totales",
    },
    "ru": {
        "分通道统计": "Статистика по каналам",
        "麦克风、扬声器通道、屏幕文字走的是三条链路，延迟不放在一起平均："
        "麦克风一条慢与扬声器一条慢是两回事。左边的环是句数占比，"
        "右边每一路各有两条横条，比的是这一路的平均识别 / 平均翻译耗时。":
            "Микрофон, динамики и текст с экрана — три разных тракта, их задержки не "
            "усредняются вместе: медленная фраза с микрофона и медленная с динамиков — "
            "разные вещи. Кольцо слева — доля предложений, справа у каждого канала две "
            "полосы: среднее время распознавания и перевода.",
        "还没有数据": "Пока нет данных",
        "说几句话就有了": "Скажите пару фраз — и появится",
        "{n} 句 · {pct}%": "{n} фраз · {pct}%",
        "0 句": "0 фраз",
        "总句数": "Всего фраз",
    },
}

for _code, _table in _EXTRA_CATALOG.items():
    CATALOG.setdefault(_code, {}).update(_table)


def available_languages() -> list[tuple[str, str]]:
    """界面语言清单：[(code, 该语言自己的写法), ...]。"""
    return list(LANGUAGES)


def normalize(code: str | None) -> str:
    code = (code or "").strip().lower()
    return code if code in dict(LANGUAGES) else DEFAULT


def set_language(code: str | None) -> str:
    """切界面语言；返回实际生效的 code（非法值退回中文）。"""
    global _current, _reverse
    _current = normalize(code)
    _reverse = {v: k for k, v in (CATALOG.get(_current) or {}).items()}
    log.info("界面语言：%s", _current)
    return _current


def current_language() -> str:
    return _current


def language_label(code: str | None) -> str:
    """界面上显示的语言名（用它自己的写法，不翻译）。"""
    return dict(LANGUAGES).get(normalize(code), LANGUAGES[0][1])


def _split_translate(text: str, table: dict[str, str]) -> str | None:
    """`打开麦克风失败：WinError 1234` 这种「前缀 + 动态尾巴」只翻前缀。

    引擎层抛的异常文案大多是这个形状，逐个拼 msgid 不现实，
    所以按冒号拆一次：前半段查表命中就翻译，后半段原样保留。
    """
    for sep in ("：", ": ", ":  "):
        if sep in text:
            head, _, tail = text.partition(sep)
            translated = table.get(head.strip())
            if translated:
                return f"{translated}{sep}{tail}"
    return None


def tr(text: str, **kw) -> str:
    """取当前语言的译文；没有译文就返回原文（中文）。支持 {name} 占位。"""
    if not text:
        return text or ""
    table = CATALOG.get(_current) or {}
    out = table.get(text)
    if out is None:
        out = _split_translate(text, table) or text
    if kw:
        try:
            out = out.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
    return out


def tr_in(text: str, lang: str | None, **kw) -> str:
    """按**指定**语言取译文，不动当前语言。

    向导第一步固定显示英文（那时用户还没选语言），但它后面的步骤要跟着刚选的语言走，
    所以需要一个「临时指定语言」的翻译入口，而不是 set_language 来回切。
    """
    if not text:
        return text or ""
    code = normalize(lang)
    if code == _current:
        return tr(text, **kw)
    table = CATALOG.get(code) or {}
    out = table.get(text)
    if out is None:
        out = _split_translate(text, table) or text
    if kw:
        try:
            out = out.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
    return out


def untr(text: str) -> str:
    """反向查表：控件里存的是译文，读回来要还给 msgid（中文）。"""
    if not text:
        return text or ""
    return _reverse.get(text, text)


set_language(DEFAULT)


# 动态文案与状态词：并入 CATALOG（漏了不影响启动，只是那条退化成中文）
EXTRA: dict[str, dict[str, str]] = {
    "开始说话": {"en": "Start talking", "ja": "話し始める", "de": "Sprechen",
                 "ko": "말하기 시작", "es": "Empezar a hablar", "ru": "Говорить"},
    "结束": {"en": "Finish", "ja": "終了", "de": "Beenden",
             "ko": "종료", "es": "Terminar", "ru": "Завершить"},
    "开始监听": {"en": "Start listening", "ja": "監視を開始", "de": "Zuhören",
                 "ko": "청취 시작", "es": "Empezar a escuchar", "ru": "Слушать"},
    "停止监听": {"en": "Stop listening", "ja": "監視を停止", "de": "Zuhören beenden",
                 "ko": "청취 중지", "es": "Dejar de escuchar", "ru": "Остановить"},
    "就绪": {"en": "Ready", "ja": "待機中", "de": "Bereit",
             "ko": "대기", "es": "Listo", "ru": "Готово"},
    "录音中": {"en": "Recording", "ja": "録音中", "de": "Aufnahme",
               "ko": "녹음 중", "es": "Grabando", "ru": "Запись"},
    "录音中 {s}s": {"en": "Recording {s}s", "ja": "録音中 {s}s", "de": "Aufnahme {s}s",
                    "ko": "녹음 중 {s}s", "es": "Grabando {s}s", "ru": "Запись {s}s"},
    "监听中 {s}s": {"en": "Listening {s}s", "ja": "監視中 {s}s", "de": "Zuhören {s}s",
                    "ko": "청취 중 {s}s", "es": "Escuchando {s}s", "ru": "Слушаю {s}s"},
    "监听中": {"en": "Listening", "ja": "監視中", "de": "Zuhören",
               "ko": "청취 중", "es": "Escuchando", "ru": "Слушаю"},
    "翻译中": {"en": "Translating", "ja": "翻訳中", "de": "Übersetze",
               "ko": "번역 중", "es": "Traduciendo", "ru": "Перевод"},
    "出错了": {"en": "Something went wrong", "ja": "エラーが発生しました",
               "de": "Ein Fehler ist aufgetreten", "ko": "오류가 발생했습니다",
               "es": "Se produjo un error", "ru": "Произошла ошибка"},
    "打开失败": {"en": "Could not open", "ja": "開けませんでした", "de": "Öffnen fehlgeschlagen",
                 "ko": "열지 못했습니다", "es": "No se pudo abrir", "ru": "Не удалось открыть"},
    "更新失败": {"en": "Update failed", "ja": "更新に失敗しました", "de": "Update fehlgeschlagen",
                 "ko": "업데이트 실패", "es": "Error de actualización", "ru": "Обновление не удалось"},
    "已经是最新版本": {"en": "Already up to date", "ja": "最新です", "de": "Bereits aktuell",
                       "ko": "최신 버전입니다", "es": "Ya está actualizado", "ru": "Уже последняя версия"},
    "检查更新失败": {"en": "Update check failed", "ja": "更新の確認に失敗しました",
                     "de": "Update-Prüfung fehlgeschlagen", "ko": "업데이트 확인 실패",
                     "es": "Error al buscar actualizaciones", "ru": "Проверка обновлений не удалась"},
    "下载中…": {"en": "Downloading…", "ja": "ダウンロード中…", "de": "Wird geladen…",
                "ko": "다운로드 중…", "es": "Descargando…", "ru": "Загрузка…"},
    "下载并安装": {"en": "Download & install", "ja": "ダウンロードしてインストール",
                   "de": "Laden & installieren", "ko": "다운로드 후 설치",
                   "es": "Descargar e instalar", "ru": "Скачать и установить"},
    "稍后": {"en": "Later", "ja": "あとで", "de": "Später", "ko": "나중에",
             "es": "Más tarde", "ru": "Позже"},
    "跳过此版本": {"en": "Skip this version", "ja": "この版をスキップ", "de": "Version überspringen",
                   "ko": "이 버전 건너뛰기", "es": "Omitir esta versión", "ru": "Пропустить версию"},
    "主题：{label}": {"en": "Theme: {label}", "ja": "テーマ：{label}", "de": "Design: {label}",
                      "ko": "테마: {label}", "es": "Tema: {label}", "ru": "Тема: {label}"},
    "   热键 {hk}": {"en": "   Hotkey {hk}", "ja": "   ホットキー {hk}", "de": "   Hotkey {hk}",
                    "ko": "   핫키 {hk}", "es": "   Tecla {hk}", "ru": "   Клавиша {hk}"},
    "Index-Translate（B 站公开端点，免密钥）": {
        "en": "Index-Translate (public Bilibili endpoint, no key)",
        "ja": "Index-Translate（B站の公開エンドポイント・キー不要）",
        "de": "Index-Translate (öffentlicher Bilibili-Endpunkt, ohne Schlüssel)",
        "ko": "Index-Translate (Bilibili 공개 엔드포인트, 키 불필요)",
        "es": "Index-Translate (extremo público de Bilibili, sin clave)",
        "ru": "Index-Translate (публичный эндпоинт Bilibili, без ключа)"},
    "OpenAI 兼容端点（本机网关 / DeepSeek / Ollama）": {
        "en": "OpenAI-compatible endpoint (local gateway / DeepSeek / Ollama)",
        "ja": "OpenAI 互換エンドポイント（ローカル / DeepSeek / Ollama）",
        "de": "OpenAI-kompatibler Endpunkt (lokales Gateway / DeepSeek / Ollama)",
        "ko": "OpenAI 호환 엔드포인트 (로컬 게이트웨이 / DeepSeek / Ollama)",
        "es": "Extremo compatible con OpenAI (gateway local / DeepSeek / Ollama)",
        "ru": "Эндпоинт, совместимый с OpenAI (локальный шлюз / DeepSeek / Ollama)"},
}

for _msgid, _per_lang in EXTRA.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


# ---------------------------------------------------------------- 控件树翻译
def _translate_widget(widget) -> int:
    """翻一个控件；返回改了几处。

    覆盖四类：自绘控件的 _text（RoundButton / StatusPill）、ttk 的 text、
    下拉框的 values、Treeview 的表头。翻不动的静默跳过。
    """
    changed = 0

    if hasattr(widget, "_labels") and hasattr(widget, "_layout"):
        labels = list(widget._labels)
        translated = [tr(x) for x in labels]
        if translated != labels:
            widget._labels = translated
            try:
                widget._layout()
                widget._draw()
            except Exception:  # noqa: BLE001
                pass
            changed += 1
        return changed

    if hasattr(widget, "_text") and hasattr(widget, "_draw"):
        old = widget._text
        if isinstance(old, str) and old:
            new = tr(old)
            if new != old:
                setter = getattr(widget, "set_text", None)
                if callable(setter):
                    # 有 set_text 的控件（ToggleSwitch）会顺手重新量一次宽度，
                    # 否则译文一变长就被画布裁掉
                    try:
                        setter(new)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    widget._text = new
                    try:
                        widget._draw()
                    except Exception:  # noqa: BLE001
                        pass
                changed += 1
        return changed

    try:
        text = widget.cget("text")
    except Exception:  # noqa: BLE001
        text = None
    if isinstance(text, str) and text:
        # 有些标签靠前置空格做对齐（"  前文句数"），查表要用去空白的 msgid
        stripped = text.strip()
        new = tr(stripped)
        if new != stripped:
            pad = text[: len(text) - len(text.lstrip())]
            new = pad + new
        else:
            new = text
        if new != text:
            try:
                widget.configure(text=new)
                changed += 1
            except Exception:  # noqa: BLE001
                pass

    try:
        values = widget.cget("values")
    except Exception:  # noqa: BLE001
        values = None
    if values:
        values = list(values)
        translated = [tr(v) for v in values]
        if translated != values:
            try:
                widget.configure(values=translated)
                changed += 1
            except Exception:  # noqa: BLE001
                pass

    if hasattr(widget, "heading") and hasattr(widget, "cget"):
        try:
            columns = widget.cget("columns") or ()
        except Exception:  # noqa: BLE001
            columns = ()
        for column in columns:
            try:
                head = widget.heading(column) or {}
                old = head.get("text")
                if isinstance(old, str) and old:
                    new = tr(old)
                    if new != old:
                        widget.heading(column, text=new)
                        changed += 1
            except Exception:  # noqa: BLE001
                pass
    return changed


def apply_to_tree(root) -> int:
    """把已建好的控件树按当前语言就地翻一遍，返回改动处数。

    App 每次重建界面（`_build_layout`）后调一次，所以切语言不需要重启。
    动态文案（状态、按钮显隐）在各自的 set 点用 tr() 单独处理。
    """
    total = 0
    stack = [root]
    while stack:
        node = stack.pop()
        try:
            stack.extend(node.winfo_children())
        except Exception:  # noqa: BLE001
            pass
        try:
            total += _translate_widget(node)
        except Exception:  # noqa: BLE001
            pass
    return total


EXTRA2: dict[str, dict[str, str]] = {
    "vulkan（低延迟 ~30 倍实时，常驻约 800 MiB 显存）": {
        "en": "vulkan (~30x realtime, ~800 MiB VRAM)",
        "ja": "vulkan（低遅延 ~30倍速・常駐約 800 MiB）",
        "de": "vulkan (~30x Echtzeit, ca. 800 MiB VRAM)",
        "ko": "vulkan (저지연 ~30배속, 상주 약 800 MiB)",
        "es": "vulkan (~30x tiempo real, ~800 MiB de VRAM)",
        "ru": "vulkan (~30x реального времени, ~800 MiB VRAM)"},
    "自动粘贴到当前前台窗口（Ctrl+V）": {
        "en": "Auto-paste into the focused window (Ctrl+V)",
        "ja": "前面ウィンドウに自動貼り付け（Ctrl+V）",
        "de": "Automatisch ins aktive Fenster einfügen (Ctrl+V)",
        "ko": "포그라운드 창에 자동 붙여넣기 (Ctrl+V)",
        "es": "Pegar automáticamente en la ventana activa (Ctrl+V)",
        "ru": "Автовставка в активное окно (Ctrl+V)"},
    "正在检查更新…": {"en": "Checking for updates…", "ja": "更新を確認中…",
                       "de": "Suche nach Updates…", "ko": "업데이트 확인 중…",
                       "es": "Buscando actualizaciones…", "ru": "Проверяю обновления…"},
    "已跳过这个版本": {"en": "This version is skipped", "ja": "この版はスキップしました",
                       "de": "Diese Version wird übersprungen", "ko": "이 버전을 건너뜁니다",
                       "es": "Esta versión está omitida", "ru": "Эта версия пропущена"},
    "稍后提醒（24 小时内不再检查）": {
        "en": "Remind me later (no check for 24 h)", "ja": "あとで通知（24時間は確認しない）",
        "de": "Später erinnern (24 h keine Prüfung)", "ko": "나중에 알림 (24시간 확인 안 함)",
        "es": "Recordar más tarde (sin comprobar 24 h)", "ru": "Напомнить позже (24 ч без проверки)"},
    "正在加载识别模型…": {"en": "Loading ASR model…", "ja": "認識モデルを読み込み中…",
                          "de": "ASR-Modell wird geladen…", "ko": "인식 모델 로드 중…",
                          "es": "Cargando modelo ASR…", "ru": "Загружаю модель ASR…"},
    "模型已下载完成": {"en": "Model download complete", "ja": "モデルのダウンロード完了",
                       "de": "Modell heruntergeladen", "ko": "모델 다운로드 완료",
                       "es": "Modelo descargado", "ru": "Модель загружена"},
    "点『下载模型』，支持断点续传（下载到 {path}）": {
        "en": "Click “Download model”; resumable (saves to {path})",
        "ja": "「モデルをダウンロード」を押してください。レジューム対応（{path} に保存）",
        "de": "„Modell herunterladen“ klicken; fortsetzbar (nach {path})",
        "ko": "‘모델 다운로드’를 누르세요. 이어받기 지원 ({path}에 저장)",
        "es": "Pulsa «Descargar modelo»; reanudable (se guarda en {path})",
        "ru": "Нажмите «Скачать модель»; с докачкой (в {path})"},
    "LCSAY {ver} 可用": {"en": "LCSAY {ver} is available", "ja": "LCSAY {ver} が利用可能",
                         "de": "LCSAY {ver} ist verfügbar", "ko": "LCSAY {ver} 사용 가능",
                         "es": "LCSAY {ver} disponible", "ru": "Доступна версия LCSAY {ver}"},
    "当前 {cur} · 新版本 {size} MB · 下载后自动替换并重启": {
        "en": "Current {cur} · new {size} MB · replaces itself and restarts",
        "ja": "現在 {cur} · 新 {size} MB · ダウンロード後に自動置換して再起動",
        "de": "Aktuell {cur} · neu {size} MB · ersetzt sich und startet neu",
        "ko": "현재 {cur} · 새 버전 {size} MB · 다운로드 후 자동 교체·재시작",
        "es": "Actual {cur} · nueva {size} MB · se reemplaza y reinicia",
        "ru": "Сейчас {cur} · новая {size} MB · заменит себя и перезапустится"},
    "下载中 {pct}% · {done} / {total} MB": {
        "en": "Downloading {pct}% · {done} / {total} MB",
        "ja": "ダウンロード中 {pct}% · {done} / {total} MB",
        "de": "Lädt {pct}% · {done} / {total} MB",
        "ko": "다운로드 중 {pct}% · {done} / {total} MB",
        "es": "Descargando {pct}% · {done} / {total} MB",
        "ru": "Загрузка {pct}% · {done} / {total} MB"},
    "已加载 · {backend} · {size}": {"en": "Loaded · {backend} · {size}",
                                    "ja": "読み込み済み · {backend} · {size}",
                                    "de": "Geladen · {backend} · {size}",
                                    "ko": "로드됨 · {backend} · {size}",
                                    "es": "Cargado · {backend} · {size}",
                                    "ru": "Загружено · {backend} · {size}"},
    "已下载 · {size}": {"en": "Downloaded · {size}", "ja": "ダウンロード済み · {size}",
                        "de": "Heruntergeladen · {size}", "ko": "다운로드됨 · {size}",
                        "es": "Descargado · {size}", "ru": "Загружено · {size}"},
    "未下载 · 需要 {size}": {"en": "Not downloaded · needs {size}",
                             "ja": "未ダウンロード · {size} 必要",
                             "de": "Nicht geladen · {size} nötig",
                             "ko": "다운로드 안 됨 · {size} 필요",
                             "es": "Sin descargar · requiere {size}",
                             "ru": "Не загружено · нужно {size}"},
    "已复制 {n} 行（TSV，可直接粘进表格）": {
        "en": "Copied {n} rows (TSV, paste straight into a sheet)",
        "ja": "{n} 行コピーしました（TSV・表計算にそのまま貼れます）",
        "de": "{n} Zeilen kopiert (TSV, direkt in Tabellen einfügbar)",
        "ko": "{n}행 복사됨 (TSV, 표에 바로 붙여넣기 가능)",
        "es": "{n} filas copiadas (TSV, se pega en una hoja)",
        "ru": "Скопировано строк: {n} (TSV, вставляется в таблицу)"},
    "已粘贴 {n} 字到前台窗口": {"en": "Pasted {n} chars into the focused window",
                                "ja": "{n} 文字を前面ウィンドウに貼り付けました",
                                "de": "{n} Zeichen ins aktive Fenster eingefügt",
                                "ko": "포그라운드 창에 {n}자 붙여넣음",
                                "es": "{n} caracteres pegados en la ventana activa",
                                "ru": "Вставлено символов: {n}"},
    "热键已更新：{hk}": {"en": "Hotkey updated: {hk}", "ja": "ホットキーを更新しました：{hk}",
                         "de": "Hotkey geändert: {hk}", "ko": "핫키 변경됨: {hk}",
                         "es": "Tecla actualizada: {hk}", "ru": "Клавиша обновлена: {hk}"},
    "悬浮条已关闭（「输出」页可重新打开）": {
        "en": "Overlay hidden (re-enable it on the Output tab)",
        "ja": "オーバーレイを閉じました（「出力」タブで再表示できます）",
        "de": "Overlay ausgeblendet (im Tab „Ausgabe“ wieder aktivierbar)",
        "ko": "오버레이를 닫았습니다 (‘출력’ 탭에서 다시 켤 수 있습니다)",
        "es": "Overlay oculto (se reactiva en la pestaña Salida)",
        "ru": "Оверлей скрыт (включается на вкладке «Вывод»)"},
}

for _msgid, _per_lang in EXTRA2.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


EXTRA3: dict[str, dict[str, str]] = {
    "LCSAY · 实时语音翻译": {"en": "LCSAY · realtime speech translation",
                            "ja": "LCSAY · リアルタイム音声翻訳",
                            "de": "LCSAY · Echtzeit-Sprachübersetzung",
                            "ko": "LCSAY · 실시간 음성 번역",
                            "es": "LCSAY · traducción de voz en tiempo real",
                            "ru": "LCSAY · перевод речи в реальном времени"},
    "HF 镜像（国内直连）": {"en": "HF mirror (direct, CN)", "ja": "HF ミラー（中国国内直結）",
                            "de": "HF-Spiegel (direkt, CN)", "ko": "HF 미러 (중국 직결)",
                            "es": "Espejo HF (directo, CN)", "ru": "Зеркало HF (напрямую, CN)"},
    "Hugging Face（走系统代理）": {"en": "Hugging Face (via system proxy)",
                                  "ja": "Hugging Face（システムプロキシ経由）",
                                  "de": "Hugging Face (über Systemproxy)",
                                  "ko": "Hugging Face (시스템 프록시 경유)",
                                  "es": "Hugging Face (vía proxy del sistema)",
                                  "ru": "Hugging Face (через системный прокси)"},
}

for _msgid, _per_lang in EXTRA3.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


EXTRA4: dict[str, dict[str, str]] = {
    "系统默认": {"en": "System default", "ja": "システム既定", "de": "Systemstandard",
                 "ko": "시스템 기본", "es": "Predeterminado del sistema", "ru": "По умолчанию"},
    "字幕是滚动重解码，和最终译文用的整段识别是两条路：cpu 下会落后（自动放宽到 900 ms 一轮），vulkan 才跟得上。": {
        "en": "Captions re-decode a rolling window; the final translation uses one-shot decode. "
              "On cpu captions lag (the loop relaxes to 900 ms); only vulkan keeps up.",
        "ja": "字幕はローリング再デコード、最終訳は区間まるごと認識で別経路。"
              "cpu では遅れる（900 ms 間隔に自動で緩む）。vulkan なら追従します。",
        "de": "Untertitel kommen aus rollierendem Neu-Dekodieren, die Übersetzung aus einem "
              "Durchlauf über das ganze Segment. Auf cpu hinken sie nach (Intervall lockert auf 900 ms).",
        "ko": "자막은 롤링 재디코딩, 최종 번역은 구간 전체 인식으로 경로가 다릅니다. "
              "cpu에서는 자막이 늦어집니다(900 ms로 자동 완화). vulkan만 따라갑니다.",
        "es": "Los subtítulos se redecodifican en ventana; la traducción usa una decodificación "
              "del segmento completo. En cpu los subtítulos se atrasan (900 ms por vuelta).",
        "ru": "Субтитры — повторное декодирование окна, перевод — один проход по всему сегменту. "
              "На cpu субтитры отстают (интервал ослабляется до 900 мс)."},
    "连续监听：字幕只做显示，译文仍按 VAD 静音定段后整段识别，避免同一句被翻两次；最后半句在停止时也会补上。": {
        "en": "Always-listening: captions are display-only; translation still runs on the whole "
              "VAD segment, so one sentence is not translated twice. The trailing half-sentence is flushed on stop.",
        "ja": "常時監視：字幕は表示のみ。訳文は VAD の区間全体で認識するので同じ文を二度訳しません。"
              "停止時に最後の半文も補完します。",
        "de": "Dauerhören: Untertitel sind reine Anzeige; übersetzt wird das ganze VAD-Segment, "
              "damit kein Satz doppelt läuft. Der letzte halbe Satz wird beim Stoppen nachgeholt.",
        "ko": "연속 청취: 자막은 표시 전용. 번역은 VAD 구간 전체를 인식하므로 같은 문장을 두 번 번역하지 않습니다. "
              "중지 시 마지막 반 문장도 처리합니다.",
        "es": "Escucha continua: los subtítulos solo se muestran; la traducción usa el segmento "
              "completo del VAD, así una frase no se traduce dos veces. Al parar se completa la última.",
        "ru": "Постоянное прослушивание: субтитры только показываются, перевод идёт по всему "
              "сегменту VAD — одна фраза не переводится дважды. Последняя половина дорабатывается при остановке."},
    "Index-Translate 是免费公开端点、不校验 Key；换成自己的网关时改 base_url/model 即可。": {
        "en": "Index-Translate is a free public endpoint and ignores the key; for your own gateway "
              "just change base_url/model.",
        "ja": "Index-Translate は無料の公開エンドポイントでキーを見ません。自前のゲートウェイなら "
              "base_url/model を変えるだけです。",
        "de": "Index-Translate ist ein kostenloser öffentlicher Endpunkt und prüft keinen Key; "
              "für ein eigenes Gateway nur base_url/model ändern.",
        "ko": "Index-Translate는 무료 공개 엔드포인트로 키를 검사하지 않습니다. 자체 게이트웨이는 "
              "base_url/model만 바꾸면 됩니다.",
        "es": "Index-Translate es un extremo público y gratuito que no valida la clave; para tu "
              "propio gateway basta cambiar base_url/model.",
        "ru": "Index-Translate — бесплатный публичный эндпоинт, ключ не проверяет; для своего "
              "шлюза достаточно поменять base_url/model."},
    "VRChat 侧要开：Action Menu → Options → OSC → Enabled。气泡单条硬限 144 字符。": {
        "en": "Enable OSC in VRChat: Action Menu → Options → OSC → Enabled. A bubble caps at 144 chars.",
        "ja": "VRChat 側で OSC を有効に：Action Menu → Options → OSC → Enabled。1件144文字まで。",
        "de": "OSC in VRChat aktivieren: Action Menu → Options → OSC → Enabled. Max. 144 Zeichen pro Bubble.",
        "ko": "VRChat에서 OSC를 켜세요: Action Menu → Options → OSC → Enabled. 한 줄 144자 제한.",
        "es": "Activa OSC en VRChat: Action Menu → Options → OSC → Enabled. Máx. 144 caracteres.",
        "ru": "Включите OSC в VRChat: Action Menu → Options → OSC → Enabled. Не более 144 символов."},
    "自动粘贴会向前台窗口发 Ctrl+V；焦点在游戏里时小心它把键吞掉，默认关闭。": {
        "en": "Auto-paste sends Ctrl+V to the focused window — if the game has focus it may swallow "
              "the key. Off by default.",
        "ja": "自動貼り付けは前面ウィンドウに Ctrl+V を送ります。ゲームにフォーカスがあるとキーを"
              "飲まれるので既定はオフです。",
        "de": "Auto-Einfügen sendet Ctrl+V an das aktive Fenster — bei Spielfokus kann die Taste "
              "verschluckt werden. Standard: aus.",
        "ko": "자동 붙여넣기는 포그라운드 창에 Ctrl+V를 보냅니다. 게임에 포커스가 있으면 키를 삼킬 수 있어 기본은 꺼짐입니다.",
        "es": "El pegado automático envía Ctrl+V a la ventana activa; con el juego en foco puede "
              "tragarse la tecla. Desactivado por defecto.",
        "ru": "Автовставка шлёт Ctrl+V в активное окно; при фокусе в игре клавиша может «съесться». "
              "По умолчанию выключено."},
}

for _msgid, _per_lang in EXTRA4.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


# 引擎层（engine/asr/translator）抛出的错误文案：这些字符串在 app 里被
# status/弹窗原样显示，所以也进目录。带动态尾巴的走 tr() 的「冒号拆分」。
EXTRA5: dict[str, dict[str, str]] = {
    "缺少 ASR 模型": {"en": "ASR model missing", "ja": "ASR モデルがありません",
                      "de": "ASR-Modell fehlt", "ko": "ASR 모델 없음",
                      "es": "Falta el modelo ASR", "ru": "Нет модели ASR"},
    "打开麦克风失败": {"en": "Could not open the microphone", "ja": "マイクを開けませんでした",
                       "de": "Mikrofon konnte nicht geöffnet werden",
                       "ko": "마이크를 열지 못했습니다", "es": "No se pudo abrir el micrófono",
                       "ru": "Не удалось открыть микрофон"},
    "翻译请求失败": {"en": "Translation request failed", "ja": "翻訳リクエストに失敗しました",
                     "de": "Übersetzungsanfrage fehlgeschlagen", "ko": "번역 요청 실패",
                     "es": "Falló la petición de traducción", "ru": "Запрос перевода не удался"},
    "加载模型失败": {"en": "Model load failed", "ja": "モデルの読み込みに失敗しました",
                     "de": "Modell konnte nicht geladen werden", "ko": "모델 로드 실패",
                     "es": "No se pudo cargar el modelo", "ru": "Не удалось загрузить модель"},
    "找不到 Qwen3-ASR 模型，请先下载（设置页 → 模型 → 下载）": {
        "en": "Qwen3-ASR model not found — download it first (Settings → Model → Download)",
        "ja": "Qwen3-ASR モデルが見つかりません。先にダウンロードしてください（設定 → モデル → ダウンロード）",
        "de": "Qwen3-ASR-Modell nicht gefunden — zuerst herunterladen (Einstellungen → Modell → Download)",
        "ko": "Qwen3-ASR 모델이 없습니다. 먼저 내려받으세요 (설정 → 모델 → 다운로드)",
        "es": "No se encontró el modelo Qwen3-ASR: descárgalo primero (Ajustes → Modelo → Descargar)",
        "ru": "Модель Qwen3-ASR не найдена — сначала скачайте (Настройки → Модель → Скачать)"},
    "找不到 Qwen3-ASR 模型。请运行 `lcsay --fetch-model` 下载，或在设置页点『下载模型』。": {
        "en": "Qwen3-ASR model not found. Run `lcsay --fetch-model`, or click “Download model” in settings.",
        "ja": "Qwen3-ASR モデルが見つかりません。`lcsay --fetch-model` を実行するか、設定で"
              "「モデルをダウンロード」を押してください。",
        "de": "Qwen3-ASR-Modell nicht gefunden. `lcsay --fetch-model` ausführen oder in den "
              "Einstellungen „Modell herunterladen“ klicken.",
        "ko": "Qwen3-ASR 모델이 없습니다. `lcsay --fetch-model`을 실행하거나 설정에서 ‘모델 다운로드’를 누르세요.",
        "es": "No se encontró el modelo Qwen3-ASR. Ejecuta `lcsay --fetch-model` o pulsa "
              "«Descargar modelo» en los ajustes.",
        "ru": "Модель Qwen3-ASR не найдена. Запустите `lcsay --fetch-model` или нажмите "
              "«Скачать модель» в настройках."},
    "只支持 16-bit PCM 的 WAV；其它格式请先转成 16-bit 单声道": {
        "en": "Only 16-bit PCM WAV is supported; convert other formats to 16-bit mono first",
        "ja": "16-bit PCM の WAV のみ対応。他の形式は 16-bit モノラルに変換してください",
        "de": "Nur 16-Bit-PCM-WAV wird unterstützt; andere Formate zuerst in 16-Bit-Mono wandeln",
        "ko": "16-bit PCM WAV만 지원합니다. 다른 형식은 16-bit 모노로 변환하세요",
        "es": "Solo se admite WAV PCM de 16 bits; convierte otros formatos a 16 bits mono",
        "ru": "Поддерживается только WAV 16-bit PCM; другие форматы переведите в 16-bit моно"},
    "{n} 条句子两次请求后仍未得到译文，已跳过本段": {
        "en": "{n} sentence(s) still untranslated after two attempts — segment skipped",
        "ja": "2 回の要求後も {n} 文が未訳のため、この区間はスキップしました",
        "de": "{n} Satz/Sätze nach zwei Versuchen noch unübersetzt — Segment übersprungen",
        "ko": "두 번 요청 후에도 {n}문장이 번역되지 않아 이 구간을 건너뜁니다",
        "es": "{n} frase(s) siguen sin traducir tras dos intentos: segmento omitido",
        "ru": "После двух попыток {n} фраз остались без перевода — сегмент пропущен"},
}

for _msgid, _per_lang in EXTRA5.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


EXTRA6: dict[str, dict[str, str]] = {
    "还没有模型": {"en": "Model not downloaded yet", "ja": "モデルが未取得です",
                   "de": "Modell noch nicht geladen", "ko": "모델이 아직 없습니다",
                   "es": "Aún no hay modelo", "ru": "Модели ещё нет"},
    "需要下载识别模型": {"en": "ASR model required", "ja": "認識モデルのダウンロードが必要",
                         "de": "ASR-Modell erforderlich", "ko": "인식 모델 다운로드 필요",
                         "es": "Se necesita el modelo ASR", "ru": "Нужна модель ASR"},
    "LCSAY 启动失败": {"en": "LCSAY failed to start", "ja": "LCSAY の起動に失敗しました",
                       "de": "LCSAY konnte nicht starten", "ko": "LCSAY 시작 실패",
                       "es": "LCSAY no pudo iniciarse", "ru": "LCSAY не удалось запустить"},
    "先点『下载模型』把 Qwen3-ASR 拉下来（约 811 MiB），再加载。": {
        "en": "Click “Download model” first to fetch Qwen3-ASR (~811 MiB), then load it.",
        "ja": "先に「モデルをダウンロード」で Qwen3-ASR（約 811 MiB）を取得してから読み込んでください。",
        "de": "Zuerst „Modell herunterladen“ für Qwen3-ASR (~811 MiB), dann laden.",
        "ko": "먼저 ‘모델 다운로드’로 Qwen3-ASR(약 811 MiB)을 받은 뒤 로드하세요.",
        "es": "Pulsa antes «Descargar modelo» para bajar Qwen3-ASR (~811 MiB) y luego cárgalo.",
        "ru": "Сначала нажмите «Скачать модель», чтобы получить Qwen3-ASR (~811 MiB), затем загрузите."},
    "首次运行需要下载 Qwen3-ASR 模型（约 811 MiB，支持断点续传）。\n现在开始下载吗？": {
        "en": "First run needs the Qwen3-ASR model (~811 MiB, resumable).\nDownload it now?",
        "ja": "初回は Qwen3-ASR モデル（約 811 MiB・レジューム対応）が必要です。\n今ダウンロードしますか？",
        "de": "Beim ersten Start wird das Qwen3-ASR-Modell benötigt (~811 MiB, fortsetzbar).\nJetzt herunterladen?",
        "ko": "첫 실행에는 Qwen3-ASR 모델(약 811 MiB, 이어받기 지원)이 필요합니다.\n지금 다운로드할까요?",
        "es": "La primera vez se necesita el modelo Qwen3-ASR (~811 MiB, reanudable).\n¿Descargarlo ahora?",
        "ru": "При первом запуске нужна модель Qwen3-ASR (~811 MiB, с докачкой).\nСкачать сейчас?"},
}

for _msgid, _per_lang in EXTRA6.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


EXTRA7: dict[str, dict[str, str]] = {
    "打开设置…": {"en": "Open settings…", "ja": "設定を開く…", "de": "Einstellungen öffnen…",
                  "ko": "설정 열기…", "es": "Abrir ajustes…", "ru": "Открыть настройки…"},
    "关闭悬浮栏（不影响录音与发送）": {
        "en": "Turn off the overlay (keeps recording and sending)",
        "ja": "オーバーレイを閉じる（録音と送信は継続）",
        "de": "Overlay ausschalten (Aufnahme und Senden laufen weiter)",
        "ko": "오버레이 끄기 (녹음과 전송은 계속)",
        "es": "Apagar el overlay (sigue grabando y enviando)",
        "ru": "Отключить оверлей (запись и отправка продолжаются)"},
    "隐藏这一条（下次说话再出来）": {
        "en": "Hide this one (back on the next line)",
        "ja": "このバーを隠す（次に話すと再表示）",
        "de": "Diese Leiste ausblenden (erscheint beim nächsten Satz)",
        "ko": "이 바 숨기기 (다음에 말하면 다시 표시)",
        "es": "Ocultar esta barra (vuelve con la próxima frase)",
        "ru": "Скрыть эту полосу (появится на следующей фразе)"},
}

for _msgid, _per_lang in EXTRA7.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

# 统计页
EXTRA8: dict[str, dict[str, str]] = {
    "统计": {
        "en": "Statistics",
        "ja": "統計",
        "de": "Statistik",
        "ko": "통계",
        "es": "Estadísticas",
        "ru": "Статистика",
    },
    "总句数": {
        "en": "Sentences",
        "ja": "発話数",
        "de": "Sätze",
        "ko": "문장 수",
        "es": "Frases",
        "ru": "Фраз",
    },
    "总字数": {
        "en": "Characters",
        "ja": "文字数",
        "de": "Zeichen",
        "ko": "글자 수",
        "es": "Caracteres",
        "ru": "Символов",
    },
    "累计说话": {
        "en": "Talk time",
        "ja": "通話時間",
        "de": "Sprechzeit",
        "ko": "말한 시간",
        "es": "Tiempo hablado",
        "ru": "Время речи",
    },
    "使用天数": {
        "en": "Active days",
        "ja": "利用日数",
        "de": "Aktive Tage",
        "ko": "사용 일수",
        "es": "Días activos",
        "ru": "Дней",
    },
    "平均识别": {
        "en": "Avg ASR",
        "ja": "平均認識",
        "de": "Ø ASR",
        "ko": "평균 인식",
        "es": "ASR medio",
        "ru": "Ср. ASR",
    },
    "平均翻译": {
        "en": "Avg translate",
        "ja": "平均翻訳",
        "de": "Ø Übersetzung",
        "ko": "평균 번역",
        "es": "Traducción media",
        "ru": "Ср. перевод",
    },
    "守卫拦截": {
        "en": "Guard rejects",
        "ja": "ガード却下",
        "de": "Abgewiesen",
        "ko": "가드 차단",
        "es": "Rechazos",
        "ru": "Отклонено",
    },
    "最近 14 天": {
        "en": "Last 14 days",
        "ja": "直近14日",
        "de": "Letzte 14 Tage",
        "ko": "최근 14일",
        "es": "Últimos 14 días",
        "ru": "Последние 14 дней",
    },
    "目标语言分布": {
        "en": "Target languages",
        "ja": "訳文言語の内訳",
        "de": "Zielsprachen",
        "ko": "대상 언어 분포",
        "es": "Idiomas destino",
        "ru": "Целевые языки",
    },
    "会话数": {
        "en": "Sessions",
        "ja": "セッション",
        "de": "Sitzungen",
        "ko": "세션",
        "es": "Sesiones",
        "ru": "Сеансы",
    },
    "最长一次": {
        "en": "Longest",
        "ja": "最長",
        "de": "Längste",
        "ko": "최장",
        "es": "Más larga",
        "ru": "Самая долгая",
    },
    "每分钟字数": {
        "en": "Chars/min",
        "ja": "毎分文字数",
        "de": "Zeichen/Min",
        "ko": "분당 글자",
        "es": "Caracteres/min",
        "ru": "Симв/мин",
    },
    "重试": {
        "en": "Retries",
        "ja": "再試行",
        "de": "Wiederholungen",
        "ko": "재시도",
        "es": "Reintentos",
        "ru": "Повторы",
    },
    "失败": {
        "en": "Failures",
        "ja": "失敗",
        "de": "Fehlschläge",
        "ko": "실패",
        "es": "Fallos",
        "ru": "Сбои",
    },
    "chatbox 发送": {
        "en": "Chatbox sends",
        "ja": "チャットボックス送信",
        "de": "Chatbox-Sendungen",
        "ko": "채팅박스 전송",
        "es": "Envíos al chatbox",
        "ru": "Отправок",
    },
    "剪贴板写入": {
        "en": "Clipboard writes",
        "ja": "クリップボード",
        "de": "Zwischenablage",
        "ko": "클립보드",
        "es": "Portapapeles",
        "ru": "Буфер",
    },
    "模型加载": {
        "en": "Model loads",
        "ja": "モデル読込",
        "de": "Modell-Laden",
        "ko": "모델 로드",
        "es": "Cargas del modelo",
        "ru": "Загрузок модели",
    },
    "首次使用": {
        "en": "First used",
        "ja": "初回利用",
        "de": "Erste Nutzung",
        "ko": "처음 사용",
        "es": "Primer uso",
        "ru": "Первый запуск",
    },
    "最佳单日": {
        "en": "Best day",
        "ja": "最多の日",
        "de": "Bester Tag",
        "ko": "최고의 날",
        "es": "Mejor día",
        "ru": "Лучший день",
    },
    "统计只记数字，不记任何文本内容。": {
        "en": "Counters only — no text is stored.",
        "ja": "数値のみ記録し、テキストは保存しません。",
        "de": "Nur Zähler – es wird kein Text gespeichert.",
        "ko": "숫자만 기록하며 텍스트는 저장하지 않습니다.",
        "es": "Solo contadores: no se guarda ningún texto.",
        "ru": "Только счётчики — текст не сохраняется.",
    },
    "还没有数据：说几句话就有了。": {
        "en": "No data yet — speak a few lines and it fills in.",
        "ja": "データがありません。数回話せば記録されます。",
        "de": "Noch keine Daten – sprich ein paar Sätze.",
        "ko": "아직 데이터가 없습니다. 몇 문장 말해 보세요.",
        "es": "Aún no hay datos: di algunas frases.",
        "ru": "Пока нет данных — скажите пару фраз.",
    },
}

for _msgid, _per_lang in EXTRA8.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


EXTRA9: dict[str, dict[str, str]] = {
    "驱动": {"en": "Driver", "ja": "ドライバー", "de": "Treiber",
             "ko": "드라이버", "es": "Controlador", "ru": "Драйвер"},
}

for _msgid, _per_lang in EXTRA9.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

EXTRA10: dict[str, dict[str, str]] = {
    "现在下载": {"en": "Download now", "ja": "今すぐダウンロード", "de": "Jetzt herunterladen",
                 "ko": "지금 다운로드", "es": "Descargar ahora", "ru": "Скачать сейчас"},
    "首次运行需要下载 Qwen3-ASR 模型（约 811 MiB，支持断点续传）。\n"
    "下载完就能开始说话，也可以稍后到「模型与关于」页自己点下载。": {
        "en": "The first run needs the Qwen3-ASR model (about 811 MiB, resumable). "
              "Once it downloads you can start talking right away; you can also do it "
              "later from the Model & about page.",
        "ja": "初回起動時に Qwen3-ASR モデル（約 811 MiB、レジューム対応）を"
              "ダウンロードします。完了すればすぐ話せます。「モデル・情報」ページから"
              "後で実行することもできます。",
        "de": "Beim ersten Start wird das Qwen3-ASR-Modell (ca. 811 MiB, fortsetzbar) "
              "heruntergeladen. Danach kann es sofort losgehen; du kannst es auch später "
              "auf der Seite „Modell & Info“ starten.",
        "ko": "첫 실행 시 Qwen3-ASR 모델(약 811 MiB, 이어받기 지원)을 내려받습니다. "
              "완료되면 바로 말할 수 있고, 「모델 및 정보」 페이지에서 나중에 받아도 됩니다.",
        "es": "En el primer inicio hay que descargar el modelo Qwen3-ASR (unos 811 MiB, "
              "reanudable). Cuando termine podrás empezar a hablar; también puedes hacerlo "
              "más tarde desde la página «Modelo e información».",
        "ru": "При первом запуске нужно скачать модель Qwen3-ASR (около 811 MiB, "
              "с докачкой). После загрузки можно сразу говорить; можно и позже на "
              "странице «Модель и о программе».",
    },
}

for _msgid, _per_lang in EXTRA10.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)
EXTRA11: dict[str, dict[str, str]] = {
    "显示窗口": {"en": "Show window", "ja": "ウィンドウを表示", "de": "Fenster zeigen",
                 "ko": "창 보이기", "es": "Mostrar ventana", "ru": "Показать окно"},
    "退出": {"en": "Quit", "ja": "終了", "de": "Beenden", "ko": "종료",
             "es": "Salir", "ru": "Выход"},
}

for _msgid, _per_lang in EXTRA11.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)
EXTRA12: dict[str, dict[str, str]] = {
    "开启步骤": {"en": "Setup steps", "ja": "設定手順", "de": "Einrichten",
                 "ko": "설정 단계", "es": "Pasos", "ru": "Как включить"},
    "关闭": {"en": "Close", "ja": "閉じる", "de": "Schließen", "ko": "닫기",
             "es": "Cerrar", "ru": "Закрыть"},
    "开启 VRChat 的 OSC": {"en": "Turn on OSC in VRChat", "ja": "VRChat の OSC を有効にする",
                           "de": "OSC in VRChat einschalten", "ko": "VRChat의 OSC 켜기",
                           "es": "Activar OSC en VRChat", "ru": "Включить OSC в VRChat"},
    "VRChat 的 Action Menu 默认按 R 打开；下面三步做完，游戏才会开始接收本程序发出的消息。": {
        "en": "VRChat opens the Action Menu with R by default. Do the three steps below "
              "and the game will start receiving messages from this app.",
        "ja": "VRChat は既定で R キーで Action Menu が開きます。下の 3 手順を終えると、"
              "ゲームが本アプリのメッセージを受け取れるようになります。",
        "de": "VRChat öffnet das Action Menu standardmäßig mit R. Nach diesen drei "
              "Schritten empfängt das Spiel Nachrichten dieser App.",
        "ko": "VRChat은 기본적으로 R 키로 Action Menu를 엽니다. 아래 세 단계를 마치면 "
              "게임이 이 프로그램의 메시지를 받기 시작합니다.",
        "es": "VRChat abre el Action Menu con R por defecto. Tras estos tres pasos el "
              "juego empezará a recibir los mensajes de esta aplicación.",
        "ru": "VRChat открывает Action Menu по клавише R. После трёх шагов ниже игра "
              "начнёт принимать сообщения от этой программы.",
    },
    "按 R 打开圆盘，点中间上方的「选项」": {
        "en": "Press R to open the wheel, then click Options at the top",
        "ja": "R で円盤を開き、上中央の「オプション」をクリック",
        "de": "R drücken, dann oben „Optionen“ anklicken",
        "ko": "R 키로 원형 메뉴를 열고 위쪽 「옵션」을 클릭",
        "es": "Pulsa R para abrir el menú circular y haz clic en «Opciones»",
        "ru": "Нажмите R, затем выберите «Опции» сверху",
    },
    "在「选项」里点右侧的「OSC」": {
        "en": "In Options, click OSC on the right",
        "ja": "「オプション」の中で右側の「OSC」をクリック",
        "de": "In „Optionen“ rechts auf „OSC“ klicken",
        "ko": "「옵션」에서 오른쪽 「OSC」를 클릭",
        "es": "Dentro de «Opciones», haz clic en «OSC» a la derecha",
        "ru": "В «Опциях» нажмите «OSC» справа",
    },
    "点底部开关，等到它变成「已开启」": {
        "en": "Tap the switch at the bottom until it reads Enabled",
        "ja": "下のスイッチを押して「有効」になるまで待つ",
        "de": "Unten den Schalter antippen, bis „Aktiviert“ steht",
        "ko": "아래 스위치를 눌러 「사용」이 될 때까지 기다리기",
        "es": "Pulsa el interruptor de abajo hasta que diga «Activado»",
        "ru": "Нажмите переключатель внизу, пока не появится «Включено»",
    },
    "开好之后回到「输出」页：勾上「发送到 VRChat chatbox（OSC）」，端口保持 9000。": {
        "en": "Then come back to Output: tick “Send to VRChat chatbox (OSC)” and keep "
              "the port at 9000.",
        "ja": "終わったら「出力」ページに戻り、「VRChat のチャットボックスへ送信（OSC）」を"
              "オンにして、ポートは 9000 のままにします。",
        "de": "Danach zurück zu „Ausgabe“: „An VRChat-Chatbox senden (OSC)“ anhaken, "
              "Port auf 9000 lassen.",
        "ko": "끝나면 「출력」 페이지로 돌아와 「VRChat 채팅박스로 보내기(OSC)」를 켜고 "
              "포트는 9000으로 둡니다.",
        "es": "Luego vuelve a «Salida»: marca «Enviar al chatbox de VRChat (OSC)» y deja "
              "el puerto en 9000.",
        "ru": "Затем вернитесь в «Вывод»: включите «Отправлять в чатбокс VRChat (OSC)» "
              "и оставьте порт 9000.",
    },
    "图片缺失": {"en": "Image missing", "ja": "画像が見つかりません",
                 "de": "Bild fehlt", "ko": "이미지 없음", "es": "Falta la imagen",
                 "ru": "Изображение не найдено"},
}

for _msgid, _per_lang in EXTRA12.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 关闭窗口的三选对话框（退出 / 收进托盘 / 取消）。
EXTRA13: dict[str, dict[str, str]] = {
    "要退出 LCSAY 吗？": {
        "en": "Quit LCSAY?",
        "ja": "LCSAY を終了しますか？",
        "de": "LCSAY beenden?",
        "ko": "LCSAY를 종료할까요?",
        "es": "¿Salir de LCSAY?",
        "ru": "Выйти из LCSAY?",
    },
    "「后台运行」会把窗口收进系统托盘，识别与翻译照常工作；「最小化」同样不会退出程序。": {
        "en": '"Run in background" hides the window in the tray and keeps recognition and '
              'translation running; "Minimize" does not quit either.',
        "ja": "「バックグラウンドで実行」はウィンドウをトレイにしまい、認識と翻訳はそのまま"
              "動き続けます。「最小化」でも終了はしません。",
        "de": "„Im Hintergrund“ legt das Fenster in den Infobereich, Erkennung und "
              "Übersetzung laufen weiter. Auch „Minimieren“ beendet nichts.",
        "ko": "「백그라운드로 실행」은 창을 트레이로 숨기고 인식과 번역은 계속 동작합니다. "
              "「최소화」도 종료가 아닙니다.",
        "es": "«Seguir en segundo plano» oculta la ventana en la bandeja y mantiene el "
              "reconocimiento y la traducción; «Minimizar» tampoco sale.",
        "ru": "«Работать в фоне» уберёт окно в трей, распознавание и перевод продолжат "
              "работу. «Свернуть» тоже не завершает программу.",
    },
    "退出程序": {"en": "Quit", "ja": "終了する", "de": "Beenden", "ko": "종료",
                 "es": "Salir", "ru": "Выйти"},
    "后台运行": {"en": "Run in background", "ja": "バックグラウンドで実行",
                 "de": "Im Hintergrund", "ko": "백그라운드로 실행",
                 "es": "Seguir en segundo plano", "ru": "Работать в фоне"},
    "取消": {"en": "Cancel", "ja": "キャンセル", "de": "Abbrechen", "ko": "취소",
             "es": "Cancelar", "ru": "Отмена"},
    "已收进托盘，右键托盘图标可以退出": {
        "en": "Moved to the tray - right-click the tray icon to quit",
        "ja": "トレイにしまいました。トレイアイコンを右クリックすると終了できます",
        "de": "In den Infobereich gelegt - Rechtsklick auf das Symbol beendet das Programm",
        "ko": "트레이로 넣었습니다. 트레이 아이콘을 오른쪽 클릭하면 종료할 수 있습니다",
        "es": "Guardado en la bandeja: clic derecho en el icono para salir",
        "ru": "Окно убрано в трей: правый клик по значку — выход",
    },
    "已最小化到任务栏（托盘不可用）": {
        "en": "Minimized to the taskbar (tray unavailable)",
        "ja": "タスクバーに最小化しました（トレイは使えません）",
        "de": "In die Taskleiste minimiert (Infobereich nicht verfügbar)",
        "ko": "작업 표시줄로 최소화했습니다(트레이 사용 불가)",
        "es": "Minimizado a la barra de tareas (bandeja no disponible)",
        "ru": "Свёрнуто в панель задач (трей недоступен)",
    },
}

for _msgid, _per_lang in EXTRA13.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 日志页的图标按钮（没有文字，靠 hover 提示说明用途）。
EXTRA14: dict[str, dict[str, str]] = {
    "所在文件夹": {"en": "Open containing folder", "ja": "フォルダーを開く",
                   "de": "Ordner öffnen", "ko": "폴더 열기",
                   "es": "Abrir carpeta", "ru": "Открыть папку"},
}

for _msgid, _per_lang in EXTRA14.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 自定义语言入口（翻译页「添加语言」）。
EXTRA15: dict[str, dict[str, str]] = {
    "添加语言": {"en": "Add language", "ja": "言語を追加", "de": "Sprache hinzufügen",
                 "ko": "언어 추가", "es": "Añadir idioma", "ru": "Добавить язык"},
    "确定": {"en": "OK", "ja": "OK", "de": "OK", "ko": "확인",
             "es": "Aceptar", "ru": "ОК"},
    "语言代码": {"en": "Language code", "ja": "言語コード", "de": "Sprachcode",
                 "ko": "언어 코드", "es": "Código de idioma", "ru": "Код языка"},
    "显示名称": {"en": "Display name", "ja": "表示名", "de": "Anzeigename",
                 "ko": "표시 이름", "es": "Nombre visible", "ru": "Отображаемое имя"},
    "语言代码用 ISO 639-1 这类短代码（pt、th、yue…），显示名称随便写。两栏都会进翻译提示词，所以名称要写成模型看得懂的那种。加过的都记在配置文件里，可以重复添加别的语言。": {
        "en": "Use a short ISO 639-1 style code (pt, th, yue...) and any display name. "
              "Both go into the translation prompt, so the name must be something the "
              "model understands. Everything you add is stored in the config file, and "
              "you can add as many languages as you like.",
        "ja": "短い ISO 639-1 形式のコード（pt、th、yue…）と、好きな表示名を入れてください。"
              "どちらも翻訳プロンプトに入るので、名前はモデルが理解できる書き方にします。"
              "追加した内容は設定ファイルに保存され、いくつでも追加できます。",
        "de": "Kurzen Code im ISO-639-1-Stil (pt, th, yue...) und einen beliebigen "
              "Anzeigenamen eintragen. Beides landet im Übersetzungs-Prompt, der Name "
              "muss also für das Modell verständlich sein. Alles wird in der "
              "Konfigurationsdatei gespeichert, beliebig viele Sprachen möglich.",
        "ko": "짧은 ISO 639-1 형식 코드(pt, th, yue…)와 원하는 표시 이름을 넣으세요. "
              "둘 다 번역 프롬프트에 들어가므로 이름은 모델이 이해할 수 있는 표기여야 합니다. "
              "추가한 내용은 설정 파일에 저장되고, 얼마든지 더 추가할 수 있습니다.",
        "es": "Usa un código corto estilo ISO 639-1 (pt, th, yue...) y el nombre que "
              "quieras. Ambos entran en el prompt de traducción, así que el nombre debe "
              "ser algo que el modelo entienda. Todo se guarda en el archivo de "
              "configuración y puedes añadir tantos idiomas como quieras.",
        "ru": "Укажите короткий код в стиле ISO 639-1 (pt, th, yue…) и любое отображаемое "
              "имя. И то и другое попадает в промпт перевода, поэтому имя должно быть "
              "понятно модели. Всё сохраняется в файле конфигурации, языков можно "
              "добавить сколько угодно.",
    },
    "语言代码和显示名称都要填": {
        "en": "Fill in both the code and the display name",
        "ja": "言語コードと表示名の両方を入力してください",
        "de": "Bitte Code und Anzeigenamen ausfüllen",
        "ko": "언어 코드와 표시 이름을 모두 입력하세요",
        "es": "Rellena el código y el nombre visible",
        "ru": "Заполните и код, и отображаемое имя",
    },
    "这个语言已经在内置列表里了": {
        "en": "That language is already in the built-in list",
        "ja": "その言語はすでに内蔵リストにあります",
        "de": "Diese Sprache steht bereits in der eingebauten Liste",
        "ko": "그 언어는 이미 내장 목록에 있습니다",
        "es": "Ese idioma ya está en la lista integrada",
        "ru": "Этот язык уже есть во встроенном списке",
    },
    "已添加语言：{name}": {
        "en": "Language added: {name}", "ja": "言語を追加しました：{name}",
        "de": "Sprache hinzugefügt: {name}", "ko": "언어 추가됨: {name}",
        "es": "Idioma añadido: {name}", "ru": "Язык добавлен: {name}",
    },
}

for _msgid, _per_lang in EXTRA15.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 「实时字幕」开关改名（括号里的解释挪进了问号气泡）。
EXTRA16: dict[str, dict[str, str]] = {
    "实时字幕": {"en": "Live captions", "ja": "リアルタイム字幕",
                 "de": "Live-Untertitel", "ko": "실시간 자막",
                 "es": "Subtítulos en vivo", "ru": "Живые субтитры"},
}

for _msgid, _per_lang in EXTRA16.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 首次运行向导（浮在主窗口底部的八步卡片）。
EXTRA17: dict[str, dict[str, str]] = {
    "首次设置": {"en": "First-time setup", "ja": "初回設定", "de": "Erste Einrichtung",
                 "ko": "첫 설정", "es": "Configuración inicial", "ru": "Первая настройка"},
    "第 {n} / {total} 步": {"en": "Step {n} of {total}", "ja": "ステップ {n} / {total}",
                            "de": "Schritt {n} von {total}", "ko": "{n} / {total} 단계",
                            "es": "Paso {n} de {total}", "ru": "Шаг {n} из {total}"},
    "上一步": {"en": "Back", "ja": "戻る", "de": "Zurück", "ko": "이전",
               "es": "Atrás", "ru": "Назад"},
    "下一步": {"en": "Next", "ja": "次へ", "de": "Weiter", "ko": "다음",
               "es": "Siguiente", "ru": "Далее"},
    "完成": {"en": "Finish", "ja": "完了", "de": "Fertig", "ko": "완료",
             "es": "Finalizar", "ru": "Готово"},
    "跳过向导": {"en": "Skip the tour", "ja": "ガイドをスキップ",
                 "de": "Anleitung überspringen", "ko": "안내 건너뛰기",
                 "es": "Omitir la guía", "ru": "Пропустить обучение"},
    "首次设置向导": {"en": "First-time setup tour", "ja": "初回設定ガイド",
                     "de": "Einrichtungsassistent", "ko": "첫 설정 안내",
                     "es": "Guía de configuración", "ru": "Мастер настройки"},
    "向导已跳过（「模型与关于」页可以重看）": {
        "en": "Tour skipped - you can replay it on Model & about",
        "ja": "ガイドをスキップしました（「モデル・情報」から再表示できます）",
        "de": "Anleitung übersprungen - auf „Modell & Info“ erneut aufrufbar",
        "ko": "안내를 건너뛰었습니다. 「모델 및 정보」에서 다시 볼 수 있습니다",
        "es": "Guía omitida: puedes verla otra vez en «Modelo e información»",
        "ru": "Обучение пропущено — его можно запустить снова на «Модель и о программе»",
    },
    "① 选择界面语言": {"en": "1. Choose the interface language",
                       "ja": "① 表示言語を選ぶ", "de": "1. Sprache der Oberfläche wählen",
                       "ko": "① 인터페이스 언어 선택", "es": "1. Elige el idioma de la interfaz",
                       "ru": "1. Выберите язык интерфейса"},
    "在下拉框里选你的语言，整份界面会立刻跟着变。之后在「模型与关于」页随时能改。": {
        "en": "Pick your language in the dropdown - the whole UI switches right away. "
              "You can change it later on Model & about.",
        "ja": "プルダウンで言語を選ぶと、画面全体がすぐ切り替わります。"
              "あとから「モデル・情報」ページで変更できます。",
        "de": "Sprache im Auswahlfeld wählen - die ganze Oberfläche wechselt sofort. "
              "Später auf „Modell & Info“ änderbar.",
        "ko": "드롭다운에서 언어를 고르면 화면 전체가 즉시 바뀝니다. "
              "나중에 「모델 및 정보」 페이지에서 바꿀 수 있습니다.",
        "es": "Elige tu idioma en la lista: toda la interfaz cambia al instante. "
              "Puedes cambiarlo luego en «Modelo e información».",
        "ru": "Выберите язык в списке — интерфейс переключится сразу. "
              "Позже его можно сменить на странице «Модель и о программе».",
    },
    "② 打开 VRChat 的 OSC": {"en": "2. Turn on OSC in VRChat", "ja": "② VRChat の OSC を有効にする",
                             "de": "2. OSC in VRChat einschalten", "ko": "② VRChat OSC 켜기",
                             "es": "2. Activa OSC en VRChat", "ru": "2. Включите OSC в VRChat"},
}

for _msgid, _per_lang in EXTRA17.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

EXTRA18: dict[str, dict[str, str]] = {
    "③ 选择麦克风": {"en": "3. Choose the microphone", "ja": "③ マイクを選ぶ",
                     "de": "3. Mikrofon wählen", "ko": "③ 마이크 선택",
                     "es": "3. Elige el micrófono", "ru": "3. Выберите микрофон"},
    "对着麦克风说一句话，上面的电平条会跟着动 —— 动了就说明选对了。列表里没有你要的麦克风，就先换上面的「驱动」，再点右边的刷新按钮。": {
        "en": "Say something into the mic: the level bar above should move - if it does, "
              "you picked the right one. If your microphone is missing, change the "
              "driver above first, then hit the refresh button on the right.",
        "ja": "マイクに向かって話すと、上のレベルバーが動きます。動けば正解です。"
              "一覧に自分のマイクが無いときは、上の「ドライバー」を変えてから"
              "右の更新ボタンを押してください。",
        "de": "Ins Mikrofon sprechen: Der Pegel oben muss sich bewegen - dann stimmt die "
              "Auswahl. Fehlt dein Mikrofon, oben zuerst den Treiber wechseln und dann "
              "rechts auf Aktualisieren klicken.",
        "ko": "마이크에 대고 말해 보세요. 위의 레벨 바가 움직이면 제대로 고른 것입니다. "
              "목록에 마이크가 없다면 위의 「드라이버」를 먼저 바꾸고 오른쪽 새로 고침 버튼을 누르세요.",
        "es": "Habla al micrófono: la barra de nivel de arriba debe moverse; si se mueve, "
              "elegiste bien. Si tu micrófono no aparece, cambia primero el «driver» de "
              "arriba y luego pulsa el botón de refrescar de la derecha.",
        "ru": "Скажите что-нибудь в микрофон — индикатор уровня выше должен шевелиться. "
              "Если он двигается, микрофон выбран верно. Если вашего микрофона нет в "
              "списке, смените «драйвер» выше и нажмите кнопку обновления справа.",
    },
    "④ 选择说话方式": {"en": "4. Choose how you talk", "ja": "④ 話し方を選ぶ",
                       "de": "4. Sprechweise wählen", "ko": "④ 말하는 방식 선택",
                       "es": "4. Elige cómo hablar", "ru": "4. Выберите режим речи"},
    "按一下热键说一句（默认），或者开「常开连续监听」让程序自己断句。在 VR 里手都在控制器上、眼睛还被头显挡着，推荐常开连续监听；识别后端推荐 vulkan（约 30 倍实时，字幕才跟得上，代价是常驻约 800 MiB 显存）。": {
        "en": "Press the hotkey to delimit a sentence (default), or turn on always-listening "
              "and let the app cut sentences for you. In VR your hands are on the "
              "controllers and the headset covers your eyes, so always-listening is the "
              "one to pick; for the ASR backend prefer vulkan (~30x realtime, the captions "
              "can keep up; the cost is ~800 MiB of VRAM held resident).",
        "ja": "ホットキーで 1 文を区切る（既定）か、常時 listening にして自動で区切らせるか。"
              "VR では両手がコントローラーで視界も HMD に塞がれるので常時 listening がおすすめ。"
              "認識バックエンドは vulkan 推奨（約 30 倍速、字幕が追いつきます。"
              "代わりに約 800 MiB の VRAM を常駐）。",
        "de": "Hotkey drücken und einen Satz abgrenzen (Standard) oder Dauerhören einschalten "
              "und die App die Sätze schneiden lassen. In VR sind die Hände am Controller "
              "und das Headset verdeckt die Augen - nimm Dauerhören; als ASR-Backend "
              "vulkan (~30x Echtzeit, die Untertitel kommen mit; kostet ca. 800 MiB VRAM).",
        "ko": "단축키로 한 문장을 끊거나(기본), 상시 청취를 켜서 프로그램이 알아서 끊게 하세요. "
              "VR에서는 양손이 컨트롤러에 있고 시야도 HMD에 가려지므로 상시 청취를 권합니다. "
              "인식 백엔드는 vulkan 권장(약 30배속, 자막이 따라옵니다. 대신 약 800 MiB VRAM 상주).",
        "es": "Pulsa la tecla de atajo para delimitar una frase (por defecto), o activa la "
              "escucha continua y deja que la app corte las frases. En VR las manos están en "
              "los mandos y el visor tapa la vista, así que conviene la escucha continua; "
              "para el backend de ASR usa vulkan (~30x tiempo real, los subtítulos siguen el "
              "ritmo; a cambio ocupa ~800 MiB de VRAM).",
        "ru": "Нажимайте горячую клавишу, чтобы ограничить фразу (по умолчанию), либо включите "
              "постоянное прослушивание и пусть программа сама режет фразы. В VR руки заняты "
              "контроллерами, а глаза закрыты шлемом — берите постоянное прослушивание; "
              "для бэкенда распознавания лучше vulkan (~30x реального времени, субтитры "
              "успевают; цена — около 800 MiB видеопамяти).",
    },
    "⑤ 选择目标语言": {"en": "5. Choose the target language", "ja": "⑤ 翻訳先の言語を選ぶ",
                       "de": "5. Zielsprache wählen", "ko": "⑤ 대상 언어 선택",
                       "es": "5. Elige el idioma de destino", "ru": "5. Выберите целевой язык"},
    "左边是你说的话的语言，右边是要翻成的语言。选完点「完成」，之后在这一页随时能改。": {
        "en": "Left is the language you speak, right is the language to translate into. "
              "Press Finish when done - you can change both on this page any time.",
        "ja": "左が自分が話す言語、右が翻訳先の言語です。選んだら「完了」を押します。"
              "このページでいつでも変更できます。",
        "de": "Links ist die Sprache, die du sprichst, rechts die Zielsprache. Danach auf "
              "„Fertig“ - beides ist auf dieser Seite jederzeit änderbar.",
        "ko": "왼쪽은 내가 말하는 언어, 오른쪽은 번역할 언어입니다. 고른 뒤 「완료」를 누르세요. "
              "이 페이지에서 언제든 바꿀 수 있습니다.",
        "es": "A la izquierda el idioma que hablas, a la derecha el idioma al que se traduce. "
              "Pulsa Finalizar; ambos se pueden cambiar en esta página cuando quieras.",
        "ru": "Слева язык, на котором вы говорите, справа — на который переводить. "
              "Нажмите «Готово»; оба можно поменять на этой странице в любой момент.",
    },
}

for _msgid, _per_lang in EXTRA18.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 页签「日志」一直漏翻（其它页签都在目录里，只它没进），英文界面上会蹦出一个中文。
EXTRA19: dict[str, dict[str, str]] = {
    "日志": {"en": "Log", "ja": "ログ", "de": "Protokoll", "ko": "로그",
             "es": "Registro", "ru": "Журнал"},
}

for _msgid, _per_lang in EXTRA19.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 「下载源」第一项以前没进目录，英文界面上是「ModelScope 魔搭（国内 CDN，最快）」半中半英。
EXTRA20: dict[str, dict[str, str]] = {
    "ModelScope 魔搭（国内 CDN，最快）": {
        "en": "ModelScope (CN CDN, fastest)",
        "ja": "ModelScope（中国 CDN・最速）",
        "de": "ModelScope (CN-CDN, am schnellsten)",
        "ko": "ModelScope (중국 CDN, 가장 빠름)",
        "es": "ModelScope (CDN en China, el más rápido)",
        "ru": "ModelScope (CDN в Китае, самый быстрый)",
    },
}

for _msgid, _per_lang in EXTRA20.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 「添加语言」改成 ISO 639-1 下拉框。
EXTRA21: dict[str, dict[str, str]] = {
    "内置列表已经包含全部 ISO 语言": {
        "en": "Every ISO language is already in the list",
        "ja": "内蔵リストにすべての ISO 言語が入っています",
        "de": "Alle ISO-Sprachen sind bereits in der Liste",
        "ko": "내장 목록에 모든 ISO 언어가 있습니다",
        "es": "Todos los idiomas ISO ya están en la lista",
        "ru": "В списке уже есть все языки ISO",
    },
    "从 ISO 639-1 全表里选一门语言，选完它就会出现在上面两个语言下拉框里。": {
        "en": "Pick a language from the full ISO 639-1 list; it then shows up in the "
              "two language dropdowns above.",
        "ja": "ISO 639-1 の全一覧から言語を選んでください。選ぶと上の 2 つの"
              "言語プルダウンに追加されます。",
        "de": "Eine Sprache aus der vollständigen ISO-639-1-Liste wählen - danach steht "
              "sie in den beiden Sprach-Auswahlfeldern oben.",
        "ko": "ISO 639-1 전체 목록에서 언어를 고르세요. 고르면 위의 두 언어 "
              "드롭다운에 추가됩니다.",
        "es": "Elige un idioma de la lista completa ISO 639-1; después aparece en los "
              "dos desplegables de idioma de arriba.",
        "ru": "Выберите язык из полного списка ISO 639-1 — после этого он появится в "
              "двух списках языков выше.",
    },
}

for _msgid, _per_lang in EXTRA21.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 识别页 / 输出页里几段以前一直是中文的说明（它们都是跨行拼接的长句，
#: i18n 校验只扫单行 tr("…")，所以一直没被发现）。
EXTRA22: dict[str, dict[str, str]] = {
    "字幕定稿静音 ms": {
        "en": "Caption finalize silence (ms)", "ja": "字幕確定の無音 (ms)",
        "de": "Stille bis Untertitel fest (ms)", "ko": "자막 확정 무음 (ms)",
        "es": "Silencio para cerrar subtítulo (ms)",
        "ru": "Тишина до фиксации (мс)",
    },
    "字幕是滚动重解码，和最终译文用的整段识别是两条路：cpu 下会落后（自动放宽到 900 ms 一轮），vulkan 才跟得上。": {
        "en": "Captions are a rolling re-decode and a separate path from the full-segment "
              "recognition used for translation: on cpu they lag (auto-widened to 900 ms "
              "per round), only vulkan keeps up.",
        "ja": "字幕はローリング再デコードで、翻訳に使う全体認識とは別経路です。cpu では"
              "追いつかず（自動で 900 ms 間隔に広げます）、vulkan なら追従します。",
        "de": "Untertitel werden rollierend neu dekodiert - ein anderer Weg als die "
              "Ganzsegment-Erkennung für die Übersetzung: auf cpu hinken sie hinterher "
              "(automatisch auf 900 ms pro Runde geweitet), nur vulkan hält mit.",
        "ko": "자막은 계속 다시 디코딩하는 별도 경로입니다(번역에 쓰는 전체 구간 인식과 다름). "
              "cpu에서는 뒤처지고(자동으로 900 ms 간격), vulkan에서만 따라옵니다.",
        "es": "Los subtítulos son una re-decodificación continua, una ruta distinta del "
              "reconocimiento completo que usa la traducción: en cpu van por detrás "
              "(se amplía solo a 900 ms por vuelta), solo vulkan los sigue.",
        "ru": "Субтитры — это повторное декодирование на лету, отдельный путь от "
              "распознавания целого сегмента для перевода: на cpu они отстают "
              "(интервал автоматически растягивается до 900 мс), успевает только vulkan.",
    },
    "「字幕定稿静音」就是 ptt 模式下的一句边界：连续静音到这么久才封句投给翻译 —— 调小出译文更快但换气会被切断，调大更稳但句末更慢。": {
        "en": "Finalize silence is the sentence boundary in hotkey mode: the sentence is "
              "closed and sent to translation only after this much silence. Smaller = "
              "faster result but breaths split it; larger = steadier but the sentence "
              "ends later.",
        "ja": "「字幕確定の無音」はホットキーモードの文の区切りです。これだけ無音が続いて"
              "初めて文を閉じて翻訳へ送ります。小さくすると速い代わりに息継ぎで切れ、"
              "大きくすると安定する代わりに文末が遅くなります。",
        "de": "Die Stille bis zum Festlegen ist die Satzgrenze im Hotkey-Modus: Erst nach "
              "so viel Stille wird der Satz geschlossen und übersetzt. Kleiner = schneller, "
              "aber Atempausen zerschneiden ihn; größer = stabiler, aber später.",
        "ko": "「자막 확정 무음」은 단축키 모드의 문장 경계입니다. 이만큼 조용해야 문장을 "
              "닫아 번역으로 보냅니다. 작게 하면 빨라지지만 숨소리에 끊기고, 크게 하면 "
              "안정적이지만 문장 끝이 느려집니다.",
        "es": "El silencio de cierre es el límite de frase en modo tecla: solo tras ese "
              "silencio se cierra y se traduce. Menos = más rápido pero las respiraciones "
              "la cortan; más = más estable pero el final tarda.",
        "ru": "«Тишина до фиксации» — граница фразы в режиме клавиши: фраза закрывается и "
              "уходит в перевод только после такой паузы. Меньше — быстрее, но вдохи "
              "режут фразу; больше — стабильнее, но конец фразы позже.",
    },
    "VRChat 侧要开：Action Menu → Options → OSC → Enabled。气泡单条硬限 144 字符。": {
        "en": "On the VRChat side enable Action Menu -> Options -> OSC -> Enabled. A "
              "chatbox line is hard-capped at 144 characters.",
        "ja": "VRChat 側で Action Menu → Options → OSC → Enabled を有効にします。"
              "チャットボックス 1 行は 144 文字が上限です。",
        "de": "In VRChat: Action Menu -> Options -> OSC -> Enabled aktivieren. Eine "
              "Chatbox-Zeile ist hart auf 144 Zeichen begrenzt.",
        "ko": "VRChat에서 Action Menu → Options → OSC → Enabled를 켜세요. 채팅박스 한 줄은 "
              "144자까지만 됩니다.",
        "es": "En VRChat activa Action Menu -> Options -> OSC -> Enabled. Una línea del "
              "chatbox tiene un límite duro de 144 caracteres.",
        "ru": "В VRChat включите Action Menu -> Options -> OSC -> Enabled. Строка чатбокса "
              "жёстко ограничена 144 символами.",
    },
    "自动粘贴会向前台窗口发 Ctrl+V；焦点在游戏里时小心它把键吞掉，默认关闭。": {
        "en": "Auto-paste sends Ctrl+V to the focused window; if the game has focus it may "
              "swallow the keys, so it is off by default.",
        "ja": "自動貼り付けは前面ウィンドウに Ctrl+V を送ります。ゲームにフォーカスがあると"
              "キーを吸われることがあるため、既定ではオフです。",
        "de": "Automatisches Einfügen schickt Ctrl+V an das aktive Fenster; hat das Spiel "
              "den Fokus, kann es die Tasten schlucken - daher standardmäßig aus.",
        "ko": "자동 붙여넣기는 포그라운드 창에 Ctrl+V를 보냅니다. 게임에 포커스가 있으면 "
              "키를 먹을 수 있어 기본은 꺼짐입니다.",
        "es": "El pegado automático envía Ctrl+V a la ventana activa; si el juego tiene el "
              "foco puede tragarse las teclas, por eso está desactivado por defecto.",
        "ru": "Автовставка посылает Ctrl+V в активное окно; если фокус в игре, она может "
              "съесть нажатия — поэтому по умолчанию выключено.",
    },
}

for _msgid, _per_lang in EXTRA22.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

EXTRA23: dict[str, dict[str, str]] = {
    "热词只作用于识别阶段：它决定 ASR 把你的口语听成哪个写法（小玲 → 小绫、同古何人 → 桐谷和人），不改变翻译层怎么译。": {
        "en": "Hotwords only affect recognition: they decide which spelling the ASR hears "
              "(Xiaoling -> Xiaoling/Aya, Tongguheren -> Kirito) and do not change how "
              "the translation layer renders it.",
        "ja": "ホットワードは認識段階だけに効きます。ASR がどの表記で聞き取るかを決めるもので"
              "（小玲 → 小綾、同古何人 → 桐ヶ谷和人）、翻訳層の訳し方は変えません。",
        "de": "Hotwords wirken nur auf die Erkennung: Sie bestimmen, welche Schreibweise "
              "die ASR hört, und ändern nicht, wie die Übersetzung formuliert.",
        "ko": "핫워드는 인식 단계에만 적용됩니다. ASR이 어떤 표기로 듣는지를 정하고, "
              "번역 방식은 바꾸지 않습니다.",
        "es": "Las palabras clave solo afectan al reconocimiento: deciden con qué grafía "
              "oye el ASR, y no cambian cómo traduce la capa de traducción.",
        "ru": "Хотворды влияют только на распознавание: они задают, в каком написании ASR "
              "услышит слово, и не меняют, как переводит слой перевода.",
    },
    "一行一个，也认逗号 / 顿号 / 分号；先写的更优先（词表按顺序进解码上下文）。": {
        "en": "One per line; commas, ideographic commas and semicolons also work. Earlier "
              "entries win (the list enters the decoding context in order).",
        "ja": "1 行に 1 語。カンマ・読点・セミコロンでも区切れます。先に書いたものが優先"
              "（リストは順番にデコード文脈へ入ります）。",
        "de": "Eine pro Zeile; Komma, ideographisches Komma und Semikolon trennen auch. "
              "Frühere Einträge gewinnen (die Liste geht der Reihe nach in den Kontext).",
        "ko": "한 줄에 하나. 쉼표·모점·세미콜론으로도 구분됩니다. 먼저 쓴 것이 우선합니다"
              "(목록이 순서대로 디코딩 문맥에 들어감).",
        "es": "Una por línea; también valen comas, comas ideográficas y punto y coma. "
              "Gana lo escrito antes (la lista entra en orden en el contexto).",
        "ru": "По одному в строке; подходят запятая, идеографическая запятая и точка с "
              "запятой. Раньше записанные важнее (список идёт по порядку в контекст).",
    },
    "只放名词：朋友昵称、人名、游戏名、平台名。别放整句 —— 热词是偏置不是替换，放句子只会白付预填充时间。": {
        "en": "Nouns only: nicknames, personal names, game and platform names. No full "
              "sentences - hotwords bias rather than replace, so a sentence just costs "
              "prefill time.",
        "ja": "名詞だけ：友人のニックネーム、人名、ゲーム名、プラットフォーム名。文は"
              "入れないでください。ホットワードはバイアスであって置換ではなく、"
              "文を入れるとプリフィル時間が無駄に増えるだけです。",
        "de": "Nur Nomen: Spitznamen, Personennamen, Spiel- und Plattformnamen. Keine "
              "ganzen Sätze - Hotwords gewichten, sie ersetzen nichts; ein Satz kostet "
              "nur zusätzliche Prefill-Zeit.",
        "ko": "명사만: 친구 별명, 인명, 게임명, 플랫폼명. 문장은 넣지 마세요. 핫워드는 "
              "편향이지 치환이 아니므로 문장을 넣으면 프리필 시간만 낭비입니다.",
        "es": "Solo sustantivos: apodos, nombres, juegos y plataformas. Nada de frases: "
              "las palabras clave sesgan, no sustituyen, y una frase solo cuesta tiempo "
              "de prefill.",
        "ru": "Только существительные: ники, имена, названия игр и платформ. Целые фразы "
              "не нужны — хотворды смещают, а не заменяют, фраза лишь добавит время "
              "префилла.",
    },
}

for _msgid, _per_lang in EXTRA23.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 热词表的「保存」按钮（有改动才亮）。
EXTRA24: dict[str, dict[str, str]] = {
    "保存": {"en": "Save", "ja": "保存", "de": "Speichern", "ko": "저장",
             "es": "Guardar", "ru": "Сохранить"},
    "已保存": {"en": "Saved", "ja": "保存済み", "de": "Gespeichert",
               "ko": "저장됨", "es": "Guardado", "ru": "Сохранено"},
    "有改动，点「保存」生效": {
        "en": "Unsaved changes - press Save", "ja": "変更あり・「保存」で反映",
        "de": "Ungespeichert - auf Speichern drücken",
        "ko": "변경됨 - 「저장」을 누르세요",
        "es": "Cambios sin guardar: pulsa Guardar",
        "ru": "Есть изменения — нажмите «Сохранить»",
    },
    "热词表已生效：{n} 条": {
        "en": "Hotwords applied: {n} entries", "ja": "ホットワード反映：{n} 件",
        "de": "Hotwords aktiv: {n} Einträge", "ko": "핫워드 적용됨: {n}개",
        "es": "Palabras clave aplicadas: {n}", "ru": "Хотворды применены: {n}",
    },
    "已保存；模型未加载，热词表会在下次加载时带上": {
        "en": "Saved; the model is not loaded, the list is applied on next load",
        "ja": "保存しました。モデル未読み込みのため、次回読み込み時に反映されます",
        "de": "Gespeichert; Modell nicht geladen - die Liste greift beim nächsten Laden",
        "ko": "저장했습니다. 모델이 로드되지 않아 다음 로드 때 적용됩니다",
        "es": "Guardado; el modelo no está cargado, se aplicará al cargarlo",
        "ru": "Сохранено; модель не загружена — список применится при загрузке",
    },
}

for _msgid, _per_lang in EXTRA24.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 控制页搜索/导出、热键录制与占用提示、向导最后两步。
EXTRA25: dict[str, dict[str, str]] = {
    "搜索": {"en": "Search", "ja": "検索", "de": "Suchen", "ko": "검색",
             "es": "Buscar", "ru": "Поиск"},
    "导出 CSV": {"en": "Export CSV", "ja": "CSV 書き出し",
                 "de": "CSV exportieren", "ko": "CSV 내보내기",
                 "es": "Exportar CSV", "ru": "Экспорт CSV"},
    "导出 SRT": {"en": "Export SRT", "ja": "SRT 書き出し",
                 "de": "SRT exportieren", "ko": "SRT 내보내기",
                 "es": "Exportar SRT", "ru": "Экспорт SRT"},
    "复制选中": {"en": "Copy selection", "ja": "選択をコピー",
                 "de": "Auswahl kopieren", "ko": "선택 복사",
                 "es": "Copiar selección", "ru": "Копировать выделенное"},
    "匹配 {n} 条": {"en": "{n} matches", "ja": "{n} 件一致",
                    "de": "{n} Treffer", "ko": "{n}개 일치",
                    "es": "{n} coincidencias", "ru": "Совпадений: {n}"},
    "共 {n} 条 · 显示 {m} 条": {
        "en": "{n} rows - showing {m}", "ja": "全 {n} 件・表示 {m} 件",
        "de": "{n} Zeilen - {m} sichtbar", "ko": "총 {n}개 · {m}개 표시",
        "es": "{n} filas: mostrando {m}", "ru": "Всего {n} — показано {m}"},
    "导出 {kind}": {"en": "Export {kind}", "ja": "{kind} を書き出す",
                    "de": "{kind} exportieren", "ko": "{kind} 내보내기",
                    "es": "Exportar {kind}", "ru": "Экспорт {kind}"},
    "表格是空的，没有可导出的内容": {
        "en": "The table is empty - nothing to export",
        "ja": "表が空です。書き出せる内容がありません",
        "de": "Die Tabelle ist leer - nichts zu exportieren",
        "ko": "표가 비어 있어 내보낼 내용이 없습니다",
        "es": "La tabla está vacía: no hay nada que exportar",
        "ru": "Таблица пуста — экспортировать нечего"},
    "导出失败：{err}": {"en": "Export failed: {err}", "ja": "書き出しに失敗: {err}",
                        "de": "Export fehlgeschlagen: {err}",
                        "ko": "내보내기 실패: {err}",
                        "es": "Error al exportar: {err}",
                        "ru": "Не удалось экспортировать: {err}"},
    "已导出 {n} 行到 {name}": {
        "en": "Exported {n} rows to {name}", "ja": "{n} 行を {name} に書き出しました",
        "de": "{n} Zeilen nach {name} exportiert", "ko": "{n}개를 {name}에 내보냈습니다",
        "es": "{n} filas exportadas a {name}", "ru": "Экспортировано строк: {n} → {name}"},
    "先选中一行（Ctrl+C 复制选中行）": {
        "en": "Select a row first (Ctrl+C copies it)",
        "ja": "先に行を選んでください（Ctrl+C でコピー）",
        "de": "Erst eine Zeile auswählen (Ctrl+C kopiert sie)",
        "ko": "먼저 행을 선택하세요 (Ctrl+C 복사)",
        "es": "Selecciona una fila (Ctrl+C la copia)",
        "ru": "Сначала выберите строку (Ctrl+C копирует)"},
    "已复制 {n} 行（原文 / 译文）": {
        "en": "Copied {n} rows (source / translation)",
        "ja": "{n} 行をコピー（原文 / 訳文）",
        "de": "{n} Zeilen kopiert (Original / Übersetzung)",
        "ko": "{n}개 복사됨 (원문 / 번역)",
        "es": "{n} filas copiadas (original / traducción)",
        "ru": "Скопировано строк: {n} (оригинал / перевод)"},
    "底部悬浮条": {"en": "Bottom overlay", "ja": "下部オーバーレイ",
                   "de": "Untere Leiste", "ko": "하단 오버레이",
                   "es": "Barra inferior", "ru": "Нижняя панель"},
    "录制": {"en": "Capture", "ja": "キャプチャ", "de": "Aufnehmen",
             "ko": "기록", "es": "Capturar", "ru": "Записать"},
    "按组合键…": {"en": "Press keys…", "ja": "キーを押す…",
                  "de": "Tasten drücken…", "ko": "키를 누르세요…",
                  "es": "Pulsa las teclas…", "ru": "Нажмите клавиши…"},
    "按下想用的组合键；单按 Esc 取消": {
        "en": "Press the shortcut you want; Esc alone cancels",
        "ja": "使いたい組み合わせを押してください（Esc 単独で中止）",
        "de": "Gewünschte Tastenkombination drücken; Esc allein bricht ab",
        "ko": "원하는 조합을 누르세요. Esc만 누르면 취소",
        "es": "Pulsa la combinación que quieras; Esc sola cancela",
        "ru": "Нажмите нужное сочетание; один Esc — отмена"},
    "已取消录制": {"en": "Capture cancelled", "ja": "キャプチャを中止しました",
                   "de": "Aufnahme abgebrochen", "ko": "기록을 취소했습니다",
                   "es": "Captura cancelada", "ru": "Запись отменена"},
    "热键至少要带一个修饰键（Ctrl / Alt / Shift / Win）": {
        "en": "A hotkey needs a modifier (Ctrl / Alt / Shift / Win)",
        "ja": "ホットキーには修飾キーが必要です（Ctrl / Alt / Shift / Win）",
        "de": "Ein Hotkey braucht eine Modifikatortaste (Ctrl / Alt / Shift / Win)",
        "ko": "핫키에는 보조키가 필요합니다 (Ctrl / Alt / Shift / Win)",
        "es": "Un atajo necesita un modificador (Ctrl / Alt / Shift / Win)",
        "ru": "Хоткей требует модификатора (Ctrl / Alt / Shift / Win)"},
    "热键 {hk} 已生效": {"en": "Hotkey {hk} is active",
                         "ja": "ホットキー {hk} は有効です",
                         "de": "Hotkey {hk} ist aktiv",
                         "ko": "핫키 {hk} 사용 중",
                         "es": "Atajo {hk} activo",
                         "ru": "Хоткей {hk} активен"},
    "热键 {hk} 被 {owner} 占用，换一个组合再试。": {
        "en": "Hotkey {hk} is taken by {owner} - pick another combination.",
        "ja": "ホットキー {hk} は {owner} が使用中です。別の組み合わせにしてください。",
        "de": "Hotkey {hk} ist von {owner} belegt - bitte eine andere Kombination wählen.",
        "ko": "핫키 {hk}은(는) {owner}이(가) 사용 중입니다. 다른 조합을 선택하세요.",
        "es": "El atajo {hk} lo usa {owner}; elige otra combinación.",
        "ru": "Хоткей {hk} занят: {owner}. Выберите другое сочетание."},
    "热键 {hk} 注册失败（Win32 错误 {code}）：可能被 {owner} 占用。": {
        "en": "Could not register hotkey {hk} (Win32 error {code}): {owner} may hold it.",
        "ja": "ホットキー {hk} を登録できません（Win32 エラー {code}）。{owner} が使用中の可能性があります。",
        "de": "Hotkey {hk} konnte nicht registriert werden (Win32-Fehler {code}) - vermutlich von {owner} belegt.",
        "ko": "핫키 {hk} 등록 실패 (Win32 오류 {code}): {owner}이(가) 사용 중일 수 있습니다.",
        "es": "No se pudo registrar el atajo {hk} (error Win32 {code}): puede que lo use {owner}.",
        "ru": "Не удалось зарегистрировать хоткей {hk} (ошибка Win32 {code}): возможно, занят {owner}."},
    "Windows 系统": {"en": "Windows", "ja": "Windows", "de": "Windows",
                     "ko": "Windows", "es": "Windows", "ru": "Windows"},
    "微信": {"en": "WeChat", "ja": "WeChat", "de": "WeChat", "ko": "WeChat",
             "es": "WeChat", "ru": "WeChat"},
    "钉钉": {"en": "DingTalk", "ja": "DingTalk", "de": "DingTalk",
             "ko": "DingTalk", "es": "DingTalk", "ru": "DingTalk"},
    "NVIDIA 游戏内覆盖": {"en": "NVIDIA overlay", "ja": "NVIDIA オーバーレイ",
                         "de": "NVIDIA-Overlay", "ko": "NVIDIA 오버레이",
                         "es": "Superposición de NVIDIA",
                         "ru": "Оверлей NVIDIA"},
    "Windows 截图工具": {"en": "Windows Snipping Tool",
                         "ja": "Windows 切り取りツール",
                         "de": "Windows Ausschneiden",
                         "ko": "Windows 캡처 도구",
                         "es": "Herramienta de recortes de Windows",
                         "ru": "Средство снимков Windows"},
    "输入法": {"en": "IME", "ja": "IME", "de": "Eingabemethode",
               "ko": "입력기", "es": "IME", "ru": "IME"},
    "其它程序": {"en": "another program", "ja": "他のアプリ",
                 "de": "ein anderes Programm", "ko": "다른 프로그램",
                 "es": "otro programa", "ru": "другая программа"},

    "⑥ 看看用了多少": {"en": "⑥ See your usage", "ja": "⑥ どれだけ使ったか",
                       "de": "⑥ Nutzung ansehen", "ko": "⑥ 사용량 보기",
                       "es": "⑥ Mira tu uso",
                       "ru": "⑥ Посмотрите статистику"},
    "统计页只记数字、不记文本：说了多少句、多少字、平均识别与翻译耗时、"
    "最近 14 天的用量和目标语言分布。全部存在本地数据目录的 stats.json "
    "里，随时能删掉重来。": {
        "en": "The stats page stores numbers only, never text: how many sentences and "
              "characters, average STT and translation time, the last 14 days and your "
              "target languages. Everything lives in stats.json in your local data "
              "folder and can be deleted any time.",
        "ja": "統計ページは数字だけを記録し、テキストは保存しません。文数・文字数・"
              "平均の認識／翻訳時間・直近14日間の使用量・目標言語の分布。すべて"
              "ローカルのデータフォルダの stats.json に入っていて、いつでも削除できます。",
        "de": "Die Statistik speichert nur Zahlen, keine Texte: Sätze, Zeichen, mittlere "
              "Erkennungs- und Übersetzungszeit, die letzten 14 Tage und die Zielsprachen. "
              "Alles liegt in stats.json im lokalen Datenordner und lässt sich jederzeit "
              "löschen.",
        "ko": "통계 페이지는 숫자만 기록하고 텍스트는 저장하지 않습니다. 문장 수, 글자 수, "
              "평균 인식·번역 시간, 최근 14일 사용량, 대상 언어 분포. 모두 로컬 데이터 "
              "폴더의 stats.json에 있으며 언제든 삭제할 수 있습니다.",
        "es": "La página de estadísticas solo guarda números, nunca texto: frases y "
              "caracteres, tiempo medio de reconocimiento y traducción, los últimos 14 "
              "días y los idiomas de destino. Todo está en stats.json, en tu carpeta de "
              "datos local, y puedes borrarlo cuando quieras.",
        "ru": "Страница статистики хранит только числа, без текста: сколько фраз и "
              "символов, среднее время распознавания и перевода, последние 14 дней и "
              "языки перевода. Всё лежит в stats.json в локальной папке данных и "
              "удаляется в любой момент."},
    "⑦ 调一调底部悬浮条": {"en": "⑦ Tune the bottom overlay",
                           "ja": "⑦ 下部オーバーレイを調整",
                           "de": "⑦ Untere Leiste einstellen",
                           "ko": "⑦ 하단 오버레이 조정",
                           "es": "⑦ Ajusta la barra inferior",
                           "ru": "⑦ Настройте нижнюю панель"},
    "输出页最下面是底部悬浮条：关掉「显示底部悬浮条」就完全不占屏幕；"
    "尺寸分小 / 中 / 大三档，主题可以跟随主界面也可以单独指定，"
    "透明度和离底距离也在这一组里。改完立刻生效，不用重启。": {
        "en": "At the bottom of the Output page sits the overlay: switch off Show bottom "
              "overlay and it takes no screen space at all. Size comes in small / medium "
              "/ large, the theme can follow the app or be set on its own, and opacity "
              "plus bottom gap live in the same group. Changes apply instantly, no restart.",
        "ja": "出力ページの一番下が下部オーバーレイです。「下部オーバーレイを表示」を切れば"
              "画面をまったく占有しません。サイズは小／中／大の3段階、テーマはアプリに"
              "追従させることも個別指定もでき、不透明度と下端の余白も同じ組にあります。"
              "変更はすぐ反映され、再起動は不要です。",
        "de": "Ganz unten auf der Ausgabeseite liegt die Overlay-Leiste: „Untere Leiste "
              "anzeigen“ aus, und sie belegt keinen Platz. Die Größe gibt es in klein / "
              "mittel / groß, das Design folgt der App oder wird eigens gesetzt, Deckkraft "
              "und Abstand nach unten stehen in derselben Gruppe. Änderungen greifen sofort, "
              "ohne Neustart.",
        "ko": "출력 페이지 맨 아래가 하단 오버레이입니다. '하단 오버레이 표시'를 끄면 화면을 "
              "전혀 차지하지 않습니다. 크기는 작게/보통/크게 세 단계, 테마는 앱을 따르거나 "
              "따로 지정할 수 있고, 불투명도와 하단 여백도 같은 그룹에 있습니다. 변경은 "
              "즉시 적용되며 재시작이 필요 없습니다.",
        "es": "Al final de la página Salida está la barra inferior: si desactivas Mostrar "
              "barra inferior no ocupa nada de pantalla. El tamaño va en pequeño / mediano "
              "/ grande, el tema puede seguir a la app o fijarse aparte, y la opacidad y el "
              "margen inferior están en el mismo grupo. Los cambios se aplican al instante, "
              "sin reiniciar.",
        "ru": "Внизу страницы «Вывод» находится нижняя панель: выключите «Показывать нижнюю "
              "панель», и она не занимает экран. Размер — малый / средний / большой, тема "
              "может следовать за приложением или задаваться отдельно, прозрачность и "
              "отступ снизу в той же группе. Изменения применяются сразу, без перезапуска."},

}

for _msgid, _per_lang in EXTRA25.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 控制页抬头的提示（只留「双击展开」，其余解释交给列头和问号气泡）。
EXTRA26: dict[str, dict[str, str]] = {
    "双击任意一行展开完整内容": {
        "en": "Double-click a row to see the full text",
        "ja": "行をダブルクリックすると全文が開きます",
        "de": "Doppelklick auf eine Zeile zeigt den ganzen Text",
        "ko": "행을 더블클릭하면 전체 내용이 열립니다",
        "es": "Doble clic en una fila para ver el texto completo",
        "ru": "Двойной щелчок по строке раскрывает полный текст"},
}

for _msgid, _per_lang in EXTRA26.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)

#: 向导第 8 步：热键（录制 + 按一下开关）。
EXTRA27: dict[str, dict[str, str]] = {
    "⑧ 换个顺手的键": {"en": "⑧ Pick a comfortable hotkey",
                       "ja": "⑧ 押しやすいキーに変える",
                       "de": "⑧ Eine bequeme Tastenkombination wählen",
                       "ko": "⑧ 편한 키로 바꾸기",
                       "es": "⑧ Elige un atajo cómodo",
                       "ru": "⑧ Выберите удобное сочетание"},
    "热键就是那个开关：按一次开始说话，再按一次结束；常开监听时就是"
    "开始 / 停止监听。点「录制」，按下想要的组合就改好了 —— 被别的程序占着时，"
    "下面这一行会直接写清被谁占用。": {
        "en": "The hotkey is the switch: press once to start talking, again to finish; "
              "in always-listening mode it starts and stops listening. Press Capture and "
              "hit the combination you want - if another program owns it, the line below "
              "says which one.",
        "ja": "ホットキーはスイッチです。1回押すと話し始め、もう1回で終了。常時監視では"
              "監視の開始／停止になります。「キャプチャ」を押して好きな組み合わせを押せば"
              "変更でき、他のアプリが使用中のときは下の行にどれが使っているか出ます。",
        "de": "Der Hotkey ist der Schalter: einmal drücken zum Sprechen, noch einmal zum "
              "Beenden; im Dauermodus startet und stoppt er das Zuhören. Auf Aufnehmen "
              "drücken und die Kombination tippen - gehört sie einem anderen Programm, "
              "steht in der Zeile darunter, welchem.",
        "ko": "핫키가 곧 스위치입니다. 한 번 누르면 말하기 시작, 다시 누르면 종료. 상시 청취 "
              "모드에서는 청취 시작/중지가 됩니다. '기록'을 누르고 원하는 조합을 누르면 "
              "바뀌고, 다른 프로그램이 쓰고 있으면 아랫줄에 어느 프로그램인지 표시됩니다.",
        "es": "El atajo es el interruptor: una pulsación empieza a hablar y otra termina; "
              "en modo de escucha continua inicia y detiene la escucha. Pulsa Capturar y "
              "elige la combinación: si la usa otro programa, la línea de abajo lo dice.",
        "ru": "Хоткей — это выключатель: нажали — говорите, нажали ещё раз — закончили; "
              "в режиме постоянного прослушивания он запускает и останавливает его. "
              "Нажмите «Записать» и введите сочетание; если его занял другой процесс, "
              "строка ниже скажет какой."},
}

for _msgid, _per_lang in EXTRA27.items():
    for _lang, _text in _per_lang.items():
        CATALOG.setdefault(_lang, {}).setdefault(_msgid, _text)


# ---- 新增文案（两路采集 / 本地模型 / 图像识别）----
# 英文先落地；其余语种暂时复用英文，避免界面上直接露出中文。
_FALLBACK_EN: dict[str, str] = {
    '（自动：跟随默认播放设备）': '(Auto: follow the default playback device)',
    '未找到可用设备（需要 WASAPI 回环或立体声混音）': 'No usable device (needs a WASAPI loopback or Stereo Mix)',
    '回环': 'loopback',
    '混音设备': 'mix device',
    '卸载': 'Unload',
    '注意：本地模型常驻显存，与语音识别同时使用约需 2.6 GB；': 'Note: the local model stays in VRAM - about 2.6 GB together with speech recognition;',
    '文件 {size} · 加载后约占用 {vram} 显存': 'File {size} · about {vram} VRAM once loaded',
    '需要先下载推理运行时（约 30 MB），再下载模型文件。': 'The inference runtime (~30 MB) has to be downloaded first, then the model file.',
    '加载需要已下载的模型与运行时；这一版先把界面与配置接好。': 'Loading needs the model and runtime downloaded; this build wires up the UI and settings first.',
    '当前没有已加载的本地模型。': 'No local model is loaded.',
    '图像识别需要下载检测与识别两个模型文件（约 29.6 MB）。': 'Image recognition needs both the detection and the recognition model (~29.6 MB).',
    '扬声器通道': 'System audio',
    '自动': 'Auto',
    'STT语音识别': 'STT speech',
    'OCR图像识别': 'OCR text',
    '关于': 'About',
    '共 {n} 句 · 识别 {stt} ms · 翻译 {tr} ms': '{n} lines · STT {stt} ms · translate {tr} ms',
    '麦克风（我说的话）': 'Microphone (what I say)',
    '屏幕文字': 'Screen text',
}
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in _FALLBACK_EN.items():
        _table.setdefault(_msgid, _en)

# ---- 图像识别（下载 / 框选 / 启停）----
_FALLBACK_EN.update({
    '模型已安装（{size}）': 'Model installed ({size})',
    '下载中/未完成（{have} / {total}）': 'Downloading / incomplete ({have} / {total})',
    '模型未安装（{size}，需下载）': 'Model not installed ({size}, download needed)',
    '运行中': 'Running',
    '未运行': 'Not running',
    '区域 {box}': 'Region {box}',
    '整屏': 'Whole screen',
    '已识别 {n} 次 · {ms} ms': 'Recognized {n} times · {ms} ms',
    '错误：{err}': 'Error: {err}',
    '停止识别': 'Stop recognition',
    '开始识别': 'Start recognition',
    '正在下载图像识别模型（约 29.6 MB）…': 'Downloading the OCR models (~29.6 MB)…',
    '图像识别模型已就绪（{n} 个字符，{s} 秒）': 'OCR models ready ({n} characters, {s} s)',
    '下载失败：{err}': 'Download failed: {err}',
    '识别区域已设为 {box}': 'Recognition region set to {box}',
    '拖动鼠标框住要识别的区域，Esc 取消': 'Drag to select the area to read; Esc cancels',
    '框选区域': 'Select region',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)

# ---- 本地翻译模型（下载 / 加载 / 卸载）----
_FALLBACK_EN.update({
    '模型已下载': 'Model downloaded',
    '模型未下载': 'Model not downloaded',
    '运行时已安装': 'Runtime installed',
    '运行时未安装': 'Runtime not installed',
    '服务运行中（端口 {port}）': 'Service running (port {port})',
    '服务未运行': 'Service not running',
    '正在下载推理运行时（约 30 MB）…': 'Downloading the inference runtime (~30 MB)…',
    '正在加载本地模型（首次约 3~8 秒）…': 'Loading the local model (3-8 s the first time)…',
    '已卸载本地模型': 'Local model unloaded',
    '正在下载模型文件（1.13~1.45 GB，取决于档位）…': 'Downloading the model file (1.13-1.45 GB depending on tier)…',
    '下载完成：运行时 {tag}，模型 {size}': 'Download complete: runtime {tag}, model {size}',
    '已安装': 'installed',
    '本地翻译服务已就绪（端口 {port}，{s} 秒）': 'Local translation service ready (port {port}, {s} s)',
    '加载失败：{err}': 'Load failed: {err}',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)

# ---- 第二路热键与识别模型分区 ----
_FALLBACK_EN.update({
    '扬声器热键 {hk} 注册失败：{why}': 'System-audio hotkey {hk} could not be registered: {why}',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)

# ---- 分页改名与设备/模型状态文案 ----
_FALLBACK_EN.update({
    '位置：{path}': 'Location: {path}',
    '下载到 {path}': 'Downloads to {path}',
    '默认输出：{name}': 'Default output: {name}',
    '扬声器设备已切换：{name}': 'System-audio device switched to {name}',
    '图像识别模型': 'Image text models',
    '下载源已核实（魔搭社区，Apache-2.0）：检测 9.4 MB + 识别 20.2 MB，': 'Sources verified on ModelScope (Apache-2.0): detection 9.4 MB + recognition 20.2 MB, about 29.6 MB in total; the character table (18,708 chars) is extracted after download.',
    '下载与加载在「语音识别」页。': 'Download and load on the Speech page.',
    '去那一页': 'Go there',
    '语音识别': 'Speech',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)

# ---- 页签名 ----
_FALLBACK_EN.update({'图像识别': 'Image text'})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    _table.setdefault('图像识别', 'Image text')

# ---- 图像识别窗口与快捷键 ----
_FALLBACK_EN.update({
    '先在「图像识别」页框选一块区域': 'Select an area on the Image text page first',
    '图像识别热键 {hk} 注册失败：{why}': 'Image-text hotkey {hk} could not be registered: {why}',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)

_FALLBACK_EN.update({
    '显示窗口（可拖到任意位置，下次打开回到原位）': 'Show the window (drag it anywhere; it reopens where you left it)',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    _table.setdefault('显示窗口（可拖到任意位置，下次打开回到原位）', 'Show the window (drag it anywhere; it reopens where you left it)')


# ---- 框选投递 / 固定窗口关闭按钮 ----
_FALLBACK_EN.update({
    '应用': 'Apply',
    '识别区域已设为 {box}，已开始识别': 'Region set to {box}; recognition started',
    '识别区域已设为 {box}；还没下载图像识别模型，到本页下面点「下载模型」。': 'Region set to {box}; the OCR models are not downloaded yet - click "Download model" lower on this page.',
    '图像识别窗口已关闭；按快捷键可以再框一次': 'Image-text window closed; press the hotkey to select an area again',
    '扬声器窗口已关闭，扬声器识别已停止': 'System-audio window closed; speaker recognition stopped',
    '0% · 已下载 0.0 / 29.6 MB': '0% · 0.0 / 29.6 MB downloaded',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- 热键集中配置 / 本地翻译开关 ----
_FALLBACK_EN.update({
    '三个热键各自独立。点「录制」按一次组合键，或者直接输；改完点「应用热键」。清空会回到默认值。':
        'The three hotkeys are independent. Click Record and press a combination (or type it), '
        'then Apply. Clearing a field restores its default.',
    '图像识别没启用：先在「图像识别」页打开开关': 'Image text is off - turn it on in the Image text page first',
    '已恢复默认热键': 'Default hotkeys restored',
    '快捷键在「关于」页配置': 'the hotkey is configured on the About page',
    '恢复默认': 'Restore defaults',
    '默认 {spec}': 'default {spec}',
    '说话热键（麦克风）': 'Speak hotkey (microphone)',
    '扬声器热键': 'System-audio hotkey',
    '图像识别框选热键': 'Image-text area hotkey',
    '使用本地翻译模型（关闭走云端端点）': 'Use the local translation model (off = cloud endpoint)',
    '本地模型': 'Local model',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- OCR 关窗 / 本地模型下载进度 ----
_FALLBACK_EN.update({
    '图像识别窗口已关闭': 'Image-text window closed',
    '图像识别窗口已关闭（识别还在跑，按快捷键可重新开窗）':
        'Image-text window closed (recognition keeps running; press the hotkey to reopen it)',
    '识别区域已设为 {box}，正在启动识别…': 'Region set to {box}; starting recognition…',
    '推理运行时': 'runtime',
    '模型文件': 'model file',
    '启用热词表': 'Enable the hotword list',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


_FALLBACK_EN.update({
    '本地翻译模型还没加载：到「翻译」页点「加载模型」；在那之前窗口里只显示识别到的原文':
        'The local translation model is not loaded: click Load model on the Translate page; '
        'until then the windows show the recognised source text only',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- 图像识别一次性 / 模型状态 ----
_FALLBACK_EN.update({
    '已加载': 'loaded',
    '未加载': 'not loaded',
    '已下载': 'downloaded',
    '未下载（{size}）': 'not downloaded ({size})',
    '还没有识别过': 'nothing recognised yet',
    '正在识别这一块…': 'recognising this area…',
    '正在识别选区…': 'recognising the selection…',
    '上次识别：{n} 行 · {ms} ms': 'last run: {n} lines · {ms} ms',
    '识别完成：{n} 行 · {ms} ms': 'done: {n} lines · {ms} ms',
    '上次识别失败：{err}': 'last run failed: {err}',
    '识别失败：{err}': 'recognition failed: {err}',
    '图像识别失败：{err}': 'image text failed: {err}',
    '上次识别：没认出文字 · {ms} ms': 'last run: no text found · {ms} ms',
    '这一块没认出文字（{ms} ms）': 'no text found in this area ({ms} ms)',
    '这一块没认出文字': 'no text found in this area',
    '正在加载图像识别模型…': 'loading the image-text models…',
    '框选并识别一次': 'Select an area and read it once',
    'ModelScope 魔搭（魔搭社区，已核实）': 'ModelScope (verified source)',
    '图像识别窗口已关闭；再按快捷键可以重新框一次':
        'Image-text window closed; press the hotkey to select an area again',
    '扬声器通道': 'Speaker channel',
    '⑨ 听懂扬声器里的声音（可选）': '⑨ Understand what the speakers play (optional)',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


_FALLBACK_EN.update({
    '图像识别模型已加载': 'image-text models loaded',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- 图像识别写剪贴板 ----
_FALLBACK_EN.update({
    '识别原文已写入剪贴板（{n} 字）': 'recognised source text copied to the clipboard ({n} chars)',
    '识别原文': 'recognised source text',
    '翻译后译文': 'translated text',
    '剪贴板内容': 'Clipboard content',
    '识别后写入剪贴板': 'Copy the result to the clipboard',
    '复制窗口内容': 'Copy the window content',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- 热键行内状态 ----
_FALLBACK_EN.update({
    '已生效': 'active',
    '被 {owner} 占用': 'taken by {owner}',
    '注册失败': 'registration failed',
    '热键注册异常：{err}': 'hotkey registration failed: {err}',
})
for _code, _table in CATALOG.items():
    if _code == "zh":
        continue
    for _msgid, _en in list(_FALLBACK_EN.items()):
        _table.setdefault(_msgid, _en)


# ---- 术语统一：扬声器通道 ----
# 以前这条通道叫「系统声音」，界面上到处都是「系统声音热键 / 系统声音窗口」。
# 上面的 _FALLBACK_EN 是 `setdefault`（先到先得），同一个词条改词只能在这里
# 直接赋值覆盖，否则改不动更早那一轮已经落下的英文。
_SPEAKER_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "扬声器通道": "Speaker channel",
        "扬声器热键": "Speaker hotkey",
        "扬声器热键 {hk} 注册失败：{why}":
            "Speaker hotkey {hk} could not be registered: {why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "Speaker window closed; speaker recognition stopped",
        "扬声器设备已切换：{name}": "Speaker device switched to {name}",
        "启用扬声器识别": "Enable speaker recognition",
        "扬声器启动失败": "Could not start the speaker channel",
        "扬声器切换失败：{exc}": "Could not toggle the speaker channel: {exc}",
    },
    "ja": {
        "扬声器通道": "スピーカーチャンネル",
        "扬声器热键": "スピーカーのホットキー",
        "扬声器热键 {hk} 注册失败：{why}":
            "スピーカーのホットキー {hk} を登録できません：{why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "スピーカーウィンドウを閉じました。スピーカー認識は停止しました",
        "扬声器设备已切换：{name}": "スピーカーデバイスを {name} に切り替えました",
        "启用扬声器识别": "スピーカー認識を有効にする",
        "扬声器启动失败": "スピーカーチャンネルを開始できませんでした",
        "扬声器切换失败：{exc}": "スピーカーチャンネルの切り替えに失敗しました：{exc}",
    },
    "de": {
        "扬声器通道": "Lautsprecher-Kanal",
        "扬声器热键": "Lautsprecher-Hotkey",
        "扬声器热键 {hk} 注册失败：{why}":
            "Lautsprecher-Hotkey {hk} konnte nicht registriert werden: {why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "Lautsprecher-Fenster geschlossen; Lautsprecher-Erkennung gestoppt",
        "扬声器设备已切换：{name}": "Lautsprecher-Gerät gewechselt zu {name}",
        "启用扬声器识别": "Lautsprecher-Erkennung aktivieren",
        "扬声器启动失败": "Lautsprecher-Kanal konnte nicht starten",
        "扬声器切换失败：{exc}": "Lautsprecher-Kanal konnte nicht umgeschaltet werden: {exc}",
    },
    "ko": {
        "扬声器通道": "스피커 채널",
        "扬声器热键": "스피커 단축키",
        "扬声器热键 {hk} 注册失败：{why}": "스피커 단축키 {hk} 등록 실패: {why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "스피커 창을 닫았습니다. 스피커 인식이 중지되었습니다",
        "扬声器设备已切换：{name}": "스피커 장치를 {name}(으)로 전환했습니다",
        "启用扬声器识别": "스피커 인식 사용",
        "扬声器启动失败": "스피커 채널을 시작하지 못했습니다",
        "扬声器切换失败：{exc}": "스피커 채널 전환 실패: {exc}",
    },
    "es": {
        "扬声器通道": "Canal de altavoz",
        "扬声器热键": "Atajo del altavoz",
        "扬声器热键 {hk} 注册失败：{why}":
            "No se pudo registrar el atajo del altavoz {hk}: {why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "Ventana del altavoz cerrada; reconocimiento del altavoz detenido",
        "扬声器设备已切换：{name}": "Dispositivo del altavoz cambiado a {name}",
        "启用扬声器识别": "Activar reconocimiento del altavoz",
        "扬声器启动失败": "No se pudo iniciar el canal del altavoz",
        "扬声器切换失败：{exc}": "No se pudo cambiar el canal del altavoz: {exc}",
    },
    "ru": {
        "扬声器通道": "Канал динамиков",
        "扬声器热键": "Горячая клавиша динамиков",
        "扬声器热键 {hk} 注册失败：{why}":
            "Не удалось зарегистрировать горячую клавишу динамиков {hk}: {why}",
        "扬声器窗口已关闭，扬声器识别已停止":
            "Окно динамиков закрыто; распознавание динамиков остановлено",
        "扬声器设备已切换：{name}": "Устройство вывода переключено на {name}",
        "启用扬声器识别": "Включить распознавание динамиков",
        "扬声器启动失败": "Не удалось запустить канал динамиков",
        "扬声器切换失败：{exc}": "Не удалось переключить канал динамиков: {exc}",
    },
}
for _code, _table in _SPEAKER_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)


# ---- 热键：应用 / 未应用 ----
# 文案里的按钮名用 {apply} 占位，取当前语言的「应用热键」，不把中文按钮名
# 硬塞进别的语种的句子里。
_HOTKEY_APPLY_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "The three hotkeys are independent. Click Record and press a combination, or "
            "type it; nothing takes effect until you click {apply} — while nothing has "
            "changed that button stays grey. An empty box falls back to the default.",
        "已填入 {hk}；点「{apply}」生效":
            "{hk} filled in; click {apply} to activate it",
        "已填入默认热键；点「{apply}」生效":
            "Default hotkeys filled in; click {apply} to activate them",
        "待应用": "Pending",
        "格式不对": "Bad format",
        "热键 {hk} 认不出来：{why}": "Cannot parse the hotkey {hk}: {why}",
        "热键已应用：{hk}": "Hotkeys applied: {hk}",
    },
    "ja": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "3つのホットキーはそれぞれ独立しています。「録画」を押して組み合わせを押すか、"
            "直接入力してください。録画／変更のあと {apply} を押すまで有効になりません"
            "（変更がないときはボタンが灰色です）。空欄は既定値になります。",
        "已填入 {hk}；点「{apply}」生效":
            "{hk} を入力しました。{apply} で有効になります",
        "已填入默认热键；点「{apply}」生效":
            "既定のホットキーを入力しました。{apply} で有効になります",
        "待应用": "未適用",
        "格式不对": "形式が不正",
        "热键 {hk} 认不出来：{why}": "ホットキー {hk} を解釈できません：{why}",
        "热键已应用：{hk}": "ホットキーを適用しました：{hk}",
    },
    "de": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "Die drei Hotkeys sind unabhängig. Auf „录制“ drücken und eine Kombination "
            "tippen oder sie direkt eingeben; wirksam wird sie erst mit {apply} — ohne "
            "Änderung bleibt der Knopf grau. Ein leeres Feld fällt auf den Standard zurück.",
        "已填入 {hk}；点「{apply}」生效":
            "{hk} eingetragen; mit {apply} aktivieren",
        "已填入默认热键；点「{apply}」生效":
            "Standard-Hotkeys eingetragen; mit {apply} aktivieren",
        "待应用": "Ausstehend",
        "格式不对": "Format falsch",
        "热键 {hk} 认不出来：{why}": "Hotkey {hk} nicht lesbar: {why}",
        "热键已应用：{hk}": "Hotkeys angewendet: {hk}",
    },
    "ko": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "세 단축키는 각각 독립적입니다. '录制'을 누르고 조합을 누르거나 직접 입력하세요. "
            "기록/수정 후 {apply}을(를) 눌러야 적용되며, 변경이 없으면 버튼이 회색입니다. "
            "비워 두면 기본값이 됩니다.",
        "已填入 {hk}；点「{apply}」生效":
            "{hk} 입력됨. {apply}을(를) 누르면 적용됩니다",
        "已填入默认热键；点「{apply}」生效":
            "기본 단축키를 입력했습니다. {apply}을(를) 누르세요",
        "待应用": "대기 중",
        "格式不对": "형식 오류",
        "热键 {hk} 认不出来：{why}": "단축키 {hk}을(를) 해석할 수 없습니다: {why}",
        "热键已应用：{hk}": "단축키 적용됨: {hk}",
    },
    "es": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "Los tres atajos son independientes. Pulsa «录制» y elige una combinación, o "
            "escríbela; nada se aplica hasta pulsar {apply}, y sin cambios ese botón queda "
            "gris. Un campo vacío vuelve al valor por defecto.",
        "已填入 {hk}；点「{apply}」生效":
            "Se escribió {hk}; pulsa {apply} para activarlo",
        "已填入默认热键；点「{apply}」生效":
            "Se escribieron los atajos por defecto; pulsa {apply}",
        "待应用": "Pendiente",
        "格式不对": "Formato incorrecto",
        "热键 {hk} 认不出来：{why}": "No se entiende el atajo {hk}: {why}",
        "热键已应用：{hk}": "Atajos aplicados: {hk}",
    },
    "ru": {
        "三个热键各自独立。点「录制」按一次组合键，或者直接输；录完／改完要点「{apply}」才生效，没改动时那个按钮是灰的。留空按默认值处理。":
            "Три горячие клавиши независимы. Нажмите «录制» и введите сочетание либо "
            "наберите его вручную; оно начнёт работать только после {apply}, а без "
            "изменений кнопка остаётся серой. Пустое поле — значение по умолчанию.",
        "已填入 {hk}；点「{apply}」生效":
            "Записано {hk}; нажмите {apply}",
        "已填入默认热键；点「{apply}」生效":
            "Подставлены клавиши по умолчанию; нажмите {apply}",
        "待应用": "Ожидает",
        "格式不对": "Неверный формат",
        "热键 {hk} 认不出来：{why}": "Не удалось разобрать клавишу {hk}: {why}",
        "热键已应用：{hk}": "Клавиши применены: {hk}",
    },
}
for _code, _table in _HOTKEY_APPLY_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)



# ---- 模型下载：中断 / 完成文案 ----
_DOWNLOAD_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "{msg}（{s}s）": "{msg} ({s}s)",
        "{msg}（{s}s，不会重复下载）": "{msg} ({s}s, nothing is downloaded twice)",
        "准备下载…": "Preparing…",
        "中断": "Cancel",
        "已中断": "Cancelled",
        "已中断图像识别模型的下载": "Image-text model download cancelled",
        "已中断本地模型的下载": "Local model download cancelled",
        "正在中断…（已下好的分片会保留，下次续传）":
            "Cancelling… (finished chunks are kept, the next run resumes)",
        "正在中断…（已下好的文件会保留）":
            "Cancelling… (files already downloaded are kept)",
        "正在中断…（已下好的部分会保留）":
            "Cancelling… (what is already downloaded is kept)",
        "已中断（下次会从断点继续）": "Cancelled (the next run resumes)",
        "已中断（下次从断点继续）": "Cancelled (the next run resumes)",
        "正在下载 · {size}": "Downloading · {size}",
        "下载完成，正在加载模型…": "Download complete, loading the model…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "Download complete · model loaded ({backend}) · {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "Download complete · model loaded ({backend}) · load {s}s · warm-up {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "Download complete · {size} · click Load model to start · {path}",
    },
    "ja": {
        "{msg}（{s}s）": "{msg}（{s}s）",
        "{msg}（{s}s，不会重复下载）": "{msg}（{s}s、二重にはダウンロードしません）",
        "准备下载…": "準備中…",
        "中断": "中断",
        "已中断": "中断しました",
        "已中断图像识别模型的下载": "画像認識モデルのダウンロードを中断しました",
        "已中断本地模型的下载": "ローカルモデルのダウンロードを中断しました",
        "正在中断…（已下好的分片会保留，下次续传）":
            "中断しています…（下済みの分片は残り、次回は続きから）",
        "正在中断…（已下好的文件会保留）":
            "中断しています…（下済みのファイルは残ります）",
        "正在中断…（已下好的部分会保留）":
            "中断しています…（下済みの部分は残ります）",
        "已中断（下次会从断点继续）": "中断しました（次回は続きから）",
        "已中断（下次从断点继续）": "中断しました（次回は続きから）",
        "正在下载 · {size}": "ダウンロード中 · {size}",
        "下载完成，正在加载模型…": "ダウンロード完了。モデルを読み込んでいます…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "ダウンロード完了 · モデル読み込み済み（{backend}）· {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "ダウンロード完了 · モデル読み込み済み（{backend}）· 読み込み {s}s · 予熱 {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "ダウンロード完了 · {size} · 「モデルを読み込む」で使えます · {path}",
    },
    "de": {
        "{msg}（{s}s）": "{msg} ({s}s)",
        "{msg}（{s}s，不会重复下载）": "{msg} ({s}s, nichts wird doppelt geladen)",
        "准备下载…": "Vorbereiten…",
        "中断": "Abbrechen",
        "已中断": "Abgebrochen",
        "已中断图像识别模型的下载": "Download des Bildtext-Modells abgebrochen",
        "已中断本地模型的下载": "Download des lokalen Modells abgebrochen",
        "正在中断…（已下好的分片会保留，下次续传）":
            "Wird abgebrochen … (fertige Teile bleiben, der nächste Lauf setzt fort)",
        "正在中断…（已下好的文件会保留）":
            "Wird abgebrochen … (bereits geladene Dateien bleiben)",
        "正在中断…（已下好的部分会保留）":
            "Wird abgebrochen … (das bereits Geladene bleibt)",
        "已中断（下次会从断点继续）": "Abgebrochen (der nächste Lauf setzt fort)",
        "已中断（下次从断点继续）": "Abgebrochen (der nächste Lauf setzt fort)",
        "正在下载 · {size}": "Wird geladen · {size}",
        "下载完成，正在加载模型…": "Download fertig, Modell wird geladen…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "Download fertig · Modell geladen ({backend}) · {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "Download fertig · Modell geladen ({backend}) · Laden {s}s · Aufwärmen {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "Download fertig · {size} · auf „Modell laden“ tippen · {path}",
    },
    "ko": {
        "{msg}（{s}s）": "{msg} ({s}s)",
        "{msg}（{s}s，不会重复下载）": "{msg} ({s}s, 같은 파일을 두 번 받지 않습니다)",
        "准备下载…": "준비 중…",
        "中断": "중단",
        "已中断": "중단됨",
        "已中断图像识别模型的下载": "이미지 인식 모델 다운로드가 중단되었습니다",
        "已中断本地模型的下载": "로컬 모델 다운로드가 중단되었습니다",
        "正在中断…（已下好的分片会保留，下次续传）":
            "중단 중… (받은 조각은 남고 다음에 이어서 받습니다)",
        "正在中断…（已下好的文件会保留）": "중단 중… (받은 파일은 남습니다)",
        "正在中断…（已下好的部分会保留）": "중단 중… (받은 부분은 남습니다)",
        "已中断（下次会从断点继续）": "중단됨 (다음에 이어서 받습니다)",
        "已中断（下次从断点继续）": "중단됨 (다음에 이어서 받습니다)",
        "正在下载 · {size}": "다운로드 중 · {size}",
        "下载完成，正在加载模型…": "다운로드 완료. 모델을 불러오는 중…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "다운로드 완료 · 모델 로드됨 ({backend}) · {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "다운로드 완료 · 모델 로드됨 ({backend}) · 로드 {s}s · 예열 {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "다운로드 완료 · {size} · '모델 로드'를 누르면 사용할 수 있습니다 · {path}",
    },
    "es": {
        "{msg}（{s}s）": "{msg} ({s}s)",
        "{msg}（{s}s，不会重复下载）": "{msg} ({s}s, no se descarga dos veces)",
        "准备下载…": "Preparando…",
        "中断": "Cancelar",
        "已中断": "Cancelado",
        "已中断图像识别模型的下载": "Descarga del modelo de imagen cancelada",
        "已中断本地模型的下载": "Descarga del modelo local cancelada",
        "正在中断…（已下好的分片会保留，下次续传）":
            "Cancelando… (las partes ya descargadas se conservan y se reanuda)",
        "正在中断…（已下好的文件会保留）":
            "Cancelando… (los archivos ya descargados se conservan)",
        "正在中断…（已下好的部分会保留）":
            "Cancelando… (lo ya descargado se conserva)",
        "已中断（下次会从断点继续）": "Cancelado (se reanuda la próxima vez)",
        "已中断（下次从断点继续）": "Cancelado (se reanuda la próxima vez)",
        "正在下载 · {size}": "Descargando · {size}",
        "下载完成，正在加载模型…": "Descarga completa, cargando el modelo…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "Descarga completa · modelo cargado ({backend}) · {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "Descarga completa · modelo cargado ({backend}) · carga {s}s · precalentado {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "Descarga completa · {size} · pulsa Cargar modelo para empezar · {path}",
    },
    "ru": {
        "{msg}（{s}s）": "{msg} ({s}s)",
        "{msg}（{s}s，不会重复下载）": "{msg} ({s}s, повторной загрузки нет)",
        "准备下载…": "Подготовка…",
        "中断": "Прервать",
        "已中断": "Прервано",
        "已中断图像识别模型的下载": "Загрузка модели распознавания прервана",
        "已中断本地模型的下载": "Загрузка локальной модели прервана",
        "正在中断…（已下好的分片会保留，下次续传）":
            "Прерывание… (готовые части сохраняются, следующий запуск продолжит)",
        "正在中断…（已下好的文件会保留）":
            "Прерывание… (уже загруженные файлы сохраняются)",
        "正在中断…（已下好的部分会保留）":
            "Прерывание… (загруженное сохраняется)",
        "已中断（下次会从断点继续）": "Прервано (следующий запуск продолжит)",
        "已中断（下次从断点继续）": "Прервано (следующий запуск продолжит)",
        "正在下载 · {size}": "Загрузка · {size}",
        "下载完成，正在加载模型…": "Загрузка завершена, модель загружается…",
        "下载完成 · 模型已加载（{backend}）· {size}":
            "Загрузка завершена · модель загружена ({backend}) · {size}",
        "下载完成 · 模型已加载（{backend}）· 加载 {s}s · 预热 {warm}s":
            "Загрузка завершена · модель загружена ({backend}) · загрузка {s}s · прогрев {warm}s",
        "下载完成 · {size} · 点「加载模型」开始用 · {path}":
            "Загрузка завершена · {size} · нажмите «Загрузить модель» · {path}",
    },
}
for _code, _table in _DOWNLOAD_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)


# ---- 扬声器热键：开关语义 ----
_SPEAKER_TOGGLE_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "扬声器切换失败": "Could not toggle the speaker channel",
        "识别中": "listening",
        "已暂停": "paused",
        "扬声器识别已开始（窗口已打开）":
            "Speaker recognition started (the window is open)",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "Speaker recognition paused — the window stays; press the hotkey again to resume",
    },
    "ja": {
        "扬声器切换失败": "スピーカーチャンネルの切り替えに失敗しました",
        "识别中": "認識中",
        "已暂停": "一時停止",
        "扬声器识别已开始（窗口已打开）":
            "スピーカー認識を開始しました（ウィンドウを開きました）",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "スピーカー認識を一時停止しました。ウィンドウはそのままです。もう一度押すと再開します",
    },
    "de": {
        "扬声器切换失败": "Lautsprecher-Kanal konnte nicht umgeschaltet werden",
        "识别中": "hört zu",
        "已暂停": "pausiert",
        "扬声器识别已开始（窗口已打开）":
            "Lautsprecher-Erkennung gestartet (Fenster ist offen)",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "Lautsprecher-Erkennung pausiert — das Fenster bleibt; erneut drücken setzt fort",
    },
    "ko": {
        "扬声器切换失败": "스피커 채널 전환 실패",
        "识别中": "인식 중",
        "已暂停": "일시 정지",
        "扬声器识别已开始（窗口已打开）":
            "스피커 인식을 시작했습니다 (창이 열렸습니다)",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "스피커 인식을 일시 정지했습니다. 창은 그대로이며 다시 누르면 재개됩니다",
    },
    "es": {
        "扬声器切换失败": "No se pudo cambiar el canal del altavoz",
        "识别中": "escuchando",
        "已暂停": "en pausa",
        "扬声器识别已开始（窗口已打开）":
            "Reconocimiento del altavoz iniciado (la ventana está abierta)",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "Reconocimiento del altavoz en pausa: la ventana sigue ahí; pulsa otra vez para reanudar",
    },
    "ru": {
        "扬声器切换失败": "Не удалось переключить канал динамиков",
        "识别中": "слушает",
        "已暂停": "пауза",
        "扬声器识别已开始（窗口已打开）":
            "Распознавание динамиков запущено (окно открыто)",
        "扬声器识别已暂停，窗口保留；再按一次继续":
            "Распознавание динамиков приостановлено — окно остаётся; нажмите ещё раз",
    },
}
for _code, _table in _SPEAKER_TOGGLE_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)

# ---- 扬声器窗口的显示设置（齿轮菜单 + 设置页共用同一批文案）----
_PIN_STYLE_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "窗口显示设置": "Window display settings",
        "字号": "Font size",
        "行高像素": "Line height (px)",
        "不透明度": "Opacity",
        "历史条数（0=无限）": "History lines (0 = unlimited)",
        "配色": "Colours",
        "显示时间戳": "Show timestamps",
        "显示滚动条": "Show scrollbar",
        "完成": "Done",
        "恢复默认": "Reset",
        "窗口字号": "Window font size",
        "窗口行高像素": "Window line height (px)",
        "窗口不透明度": "Window opacity",
        "窗口历史条数（0=无限）": "Window history lines (0 = unlimited)",
        "窗口配色": "Window colours",
        "窗口里显示时间戳": "Show timestamps in the window",
        "窗口里显示滚动条": "Show a scrollbar in the window",
        "恢复默认样式与尺寸": "Reset style and size",
        "扬声器窗口已恢复默认样式与尺寸":
            "Speaker window reset to its default style and size",
    },
    "ja": {
        "窗口显示设置": "ウィンドウ表示設定",
        "字号": "文字サイズ",
        "行高像素": "行の高さ (px)",
        "不透明度": "不透明度",
        "历史条数（0=无限）": "履歴件数（0=無制限）",
        "配色": "配色",
        "显示时间戳": "タイムスタンプを表示",
        "显示滚动条": "スクロールバーを表示",
        "完成": "完了",
        "恢复默认": "既定値に戻す",
        "窗口字号": "ウィンドウの文字サイズ",
        "窗口行高像素": "ウィンドウの行の高さ (px)",
        "窗口不透明度": "ウィンドウの不透明度",
        "窗口历史条数（0=无限）": "ウィンドウの履歴件数（0=無制限）",
        "窗口配色": "ウィンドウの配色",
        "窗口里显示时间戳": "ウィンドウにタイムスタンプを表示",
        "窗口里显示滚动条": "ウィンドウにスクロールバーを表示",
        "恢复默认样式与尺寸": "既定のスタイルとサイズに戻す",
        "扬声器窗口已恢复默认样式与尺寸":
            "スピーカーウィンドウを既定のスタイルとサイズに戻しました",
    },
    "de": {
        "窗口显示设置": "Fensterdarstellung",
        "字号": "Schriftgröße",
        "行高像素": "Zeilenhöhe (px)",
        "不透明度": "Deckkraft",
        "历史条数（0=无限）": "Verlaufszeilen (0 = unbegrenzt)",
        "配色": "Farbschema",
        "显示时间戳": "Zeitstempel anzeigen",
        "显示滚动条": "Bildlaufleiste anzeigen",
        "完成": "Fertig",
        "恢复默认": "Zurücksetzen",
        "窗口字号": "Fensterschriftgröße",
        "窗口行高像素": "Fensterzeilenhöhe (px)",
        "窗口不透明度": "Fensterdeckkraft",
        "窗口历史条数（0=无限）": "Fensterverlauf (0 = unbegrenzt)",
        "窗口配色": "Fensterfarbschema",
        "窗口里显示时间戳": "Zeitstempel im Fenster anzeigen",
        "窗口里显示滚动条": "Bildlaufleiste im Fenster anzeigen",
        "恢复默认样式与尺寸": "Stil und Größe zurücksetzen",
        "扬声器窗口已恢复默认样式与尺寸":
            "Lautsprecherfenster auf Standardstil und -größe zurückgesetzt",
    },
}
for _code, _table in _PIN_STYLE_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)

# ---- 字幕小窗重做后的齿轮浮层分组 + 空状态 ----
_PIN_PANEL_TERMS: dict[str, dict[str, str]] = {
    "en": {"文字": "Text", "窗口": "Window", "历史": "History",
           "保留条数": "Keep lines", "无限": "Unlimited",
           "等待声音…": "Waiting for audio…"},
    "ja": {"文字": "文字", "窗口": "ウィンドウ", "历史": "履歴",
           "保留条数": "保持する行数", "无限": "無制限",
           "等待声音…": "音声を待っています…"},
    "de": {"文字": "Text", "窗口": "Fenster", "历史": "Verlauf",
           "保留条数": "Zeilen behalten", "无限": "Unbegrenzt",
           "等待声音…": "Warte auf Ton…"},
    "ko": {"文字": "글자", "窗口": "창", "历史": "기록",
           "保留条数": "보관할 줄 수", "无限": "무제한",
           "等待声音…": "소리를 기다리는 중…"},
    "es": {"文字": "Texto", "窗口": "Ventana", "历史": "Historial",
           "保留条数": "Líneas a conservar", "无限": "Sin límite",
           "等待声音…": "Esperando audio…"},
    "ru": {"文字": "Текст", "窗口": "Окно", "历史": "История",
           "保留条数": "Хранить строк", "无限": "Без ограничений",
           "等待声音…": "Ожидание звука…"},
}
for _code, _table in _PIN_PANEL_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)

#: 韩 / 西 / 俄三语补齐（与上面同一批 msgid）
_PIN_STYLE_MORE: dict[str, dict[str, str]] = {
    "ko": {
        "窗口显示设置": "창 표시 설정",
        "字号": "글자 크기",
        "行高像素": "줄 높이 (px)",
        "不透明度": "불투명도",
        "历史条数（0=无限）": "기록 줄 수 (0=무제한)",
        "配色": "색상",
        "显示时间戳": "시간 표시",
        "显示滚动条": "스크롤바 표시",
        "完成": "완료",
        "恢复默认": "기본값",
        "窗口字号": "창 글자 크기",
        "窗口行高像素": "창 줄 높이 (px)",
        "窗口不透明度": "창 불투명도",
        "窗口历史条数（0=无限）": "창 기록 줄 수 (0=무제한)",
        "窗口配色": "창 색상",
        "窗口里显示时间戳": "창에 시간 표시",
        "窗口里显示滚动条": "창에 스크롤바 표시",
        "恢复默认样式与尺寸": "기본 스타일·크기로",
        "扬声器窗口已恢复默认样式与尺寸":
            "스피커 창을 기본 스타일·크기로 복원했습니다",
    },
    "es": {
        "窗口显示设置": "Ajustes de la ventana",
        "字号": "Tamaño de fuente",
        "行高像素": "Alto de línea (px)",
        "不透明度": "Opacidad",
        "历史条数（0=无限）": "Líneas de historial (0 = ilimitado)",
        "配色": "Colores",
        "显示时间戳": "Mostrar horas",
        "显示滚动条": "Mostrar barra",
        "完成": "Listo",
        "恢复默认": "Restablecer",
        "窗口字号": "Tamaño de letra de la ventana",
        "窗口行高像素": "Alto de línea de la ventana (px)",
        "窗口不透明度": "Opacidad de la ventana",
        "窗口历史条数（0=无限）": "Historial de la ventana (0 = ilimitado)",
        "窗口配色": "Colores de la ventana",
        "窗口里显示时间戳": "Mostrar horas en la ventana",
        "窗口里显示滚动条": "Mostrar barra en la ventana",
        "恢复默认样式与尺寸": "Restablecer estilo y tamaño",
        "扬声器窗口已恢复默认样式与尺寸":
            "Ventana del altavoz restablecida a su estilo y tamaño por defecto",
    },
    "ru": {
        "窗口显示设置": "Настройки окна",
        "字号": "Размер шрифта",
        "行高像素": "Высота строки (px)",
        "不透明度": "Непрозрачность",
        "历史条数（0=无限）": "Строк истории (0 = без ограничений)",
        "配色": "Цвета",
        "显示时间戳": "Показывать время",
        "显示滚动条": "Показывать полосу прокрутки",
        "完成": "Готово",
        "恢复默认": "Сбросить",
        "窗口字号": "Размер шрифта окна",
        "窗口行高像素": "Высота строки окна (px)",
        "窗口不透明度": "Непрозрачность окна",
        "窗口历史条数（0=无限）": "Строк истории окна (0 = без ограничений)",
        "窗口配色": "Цвета окна",
        "窗口里显示时间戳": "Показывать время в окне",
        "窗口里显示滚动条": "Показывать полосу прокрутки в окне",
        "恢复默认样式与尺寸": "Сбросить стиль и размер",
        "扬声器窗口已恢复默认样式与尺寸":
            "Окно динамиков вернулось к стилю и размеру по умолчанию",
    },
}
for _code, _table in _PIN_STYLE_MORE.items():
    CATALOG.setdefault(_code, {}).update(_table)


# ---- 更新提示：版本胶囊、更新内容对话框 ----
_UPDATE_NOTES_TERMS: dict[str, dict[str, str]] = {
    "en": {
        "发现新版本": "New version available",
        "查看更新内容 ›": "What's new ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · replaces itself and restarts",
        "更新内容": "What's new",
        "在网页查看": "Open in browser",
        "正在加载更新内容…": "Loading release notes…",
        "这个版本没有填写更新说明。": "This release has no notes.",
    },
    "ja": {
        "发现新版本": "新しいバージョンがあります",
        "查看更新内容 ›": "更新内容を見る ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · ダウンロード後に自動置換して再起動",
        "更新内容": "更新内容",
        "在网页查看": "ブラウザで開く",
        "正在加载更新内容…": "更新内容を読み込み中…",
        "这个版本没有填写更新说明。": "このバージョンには更新説明がありません。",
    },
    "de": {
        "发现新版本": "Neue Version verfügbar",
        "查看更新内容 ›": "Was ist neu ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · ersetzt sich selbst und startet neu",
        "更新内容": "Was ist neu",
        "在网页查看": "Im Browser öffnen",
        "正在加载更新内容…": "Versionshinweise werden geladen…",
        "这个版本没有填写更新说明。": "Für diese Version gibt es keine Hinweise.",
    },
    "ko": {
        "发现新版本": "새 버전이 있습니다",
        "查看更新内容 ›": "업데이트 내용 보기 ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · 다운로드 후 자동 교체·재시작",
        "更新内容": "업데이트 내용",
        "在网页查看": "브라우저에서 열기",
        "正在加载更新内容…": "업데이트 내용을 불러오는 중…",
        "这个版本没有填写更新说明。": "이 버전에는 업데이트 설명이 없습니다.",
    },
    "es": {
        "发现新版本": "Nueva versión disponible",
        "查看更新内容 ›": "Novedades ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · se reemplaza y reinicia",
        "更新内容": "Novedades",
        "在网页查看": "Abrir en el navegador",
        "正在加载更新内容…": "Cargando las novedades…",
        "这个版本没有填写更新说明。": "Esta versión no tiene notas.",
    },
    "ru": {
        "发现新版本": "Доступна новая версия",
        "查看更新内容 ›": "Что нового ›",
        "{size} MB · 下载后自动替换并重启": "{size} MB · заменит себя и перезапустится",
        "更新内容": "Что нового",
        "在网页查看": "Открыть в браузере",
        "正在加载更新内容…": "Загрузка списка изменений…",
        "这个版本没有填写更新说明。": "У этой версии нет описания.",
    },
}
for _code, _table in _UPDATE_NOTES_TERMS.items():
    CATALOG.setdefault(_code, {}).update(_table)
