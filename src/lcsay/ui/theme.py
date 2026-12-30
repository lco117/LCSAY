"""Qt 界面的配色与 QSS。

基础颜色仍来自 `lcsay.palette`（深 / 浅两套）；设计稿在它上面多加了几个
派生色（侧边栏底色、分隔线、选中态的淡底……），统一在 `Tokens` 里算出来，
QSS 与自绘控件都只从这里取色，不在各处硬编码。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from .. import fonts
from ..palette import Palette, blend, palette_for
from .widgets import bubble

#: 界面里的「粗体」。系统中文字体只有常规与粗体两档，600 会落到真正的粗体字形上
BOLD = 600


@dataclass(frozen=True)
class Tokens:
    """一套主题的全部颜色（#rrggbb，或带透明度的 rgba(...) 字符串只给 QSS 用）。"""

    name: str
    label: str
    bg: str
    side: str
    surface: str
    alt: str
    border: str
    line: str
    text: str
    dim: str
    accent: str
    accent_text: str
    accent_fg: str
    accent_soft: str          # rgba：侧边栏选中项、下拉与菜单选中项
    ok: str
    ok_soft: str              # rgba：状态胶囊底色
    danger: str
    off: str                  # 开关关闭时的轨道
    warn: str
    hover: str
    track: str

    @property
    def is_dark(self) -> bool:
        return self.name != "light"


_EXTRA = {
    "dark": {"side": "#0a0f14", "line": "#202b36", "accent_text": "#6cb4ff",
             "accent_soft": "rgba(77,163,255,0.14)", "ok_soft": "rgba(77,212,168,0.13)",
             "danger": "#e5484d", "off": "#3a4855", "warn": "#e0bd6a"},
    "light": {"side": "#e8edf2", "line": "#e6ecf2", "accent_text": "#1d66c2",
              "accent_soft": "rgba(47,127,224,0.12)", "ok_soft": "rgba(18,135,106,0.12)",
              "danger": "#d23b40", "off": "#b8c4d0", "warn": "#8a5b00", "ok": "#0f7a5f",
              "alt": "#eef2f6"},
}


_accent = ""


def set_accent(color: str) -> None:
    """换强调色；"" = 主题自带的蓝。之后取的 Tokens 都跟着变。"""
    global _accent
    _accent = color or ""


def _accent_tokens(dark: bool, color: str) -> dict[str, str]:
    """从一个色板颜色派生一组：浅色主题要压深，白底上才看得清。"""
    accent = color if dark else blend(color, "#000000", 0.3)
    r, g, b = (int(accent[i:i + 2], 16) for i in (1, 3, 5))
    bright = 0.299 * r + 0.587 * g + 0.114 * b > 140
    return {
        "accent": accent,
        "accent_fg": "#08121b" if bright else "#ffffff",
        "accent_text": blend(color, "#ffffff", 0.2) if dark else blend(color, "#000000", 0.42),
        "accent_soft": f"rgba({r},{g},{b},{0.14 if dark else 0.12})",
    }


def tokens_for(name: str | None, accent: str | None = None) -> Tokens:
    """一套主题的颜色。`accent`：指定强调色（"" = 主题自带的蓝）；不给就用 `set_accent` 设的。"""
    p: Palette = palette_for(name)
    extra = _EXTRA.get(p.name, _EXTRA["dark"])
    tokens = Tokens(
        name=p.name, label=p.label, bg=p.bg, side=extra["side"], surface=p.surface,
        alt=extra.get("alt", p.surface_alt), border=p.border, line=extra["line"],
        text=p.text, dim=p.text_dim, accent=p.accent, accent_text=extra["accent_text"],
        accent_fg=p.accent_fg, accent_soft=extra["accent_soft"],
        ok=extra.get("ok", p.ok), ok_soft=extra["ok_soft"], danger=extra["danger"],
        off=extra["off"], warn=extra["warn"], hover=p.hover, track=p.track,
    )
    color = _accent if accent is None else accent
    return replace(tokens, **_accent_tokens(tokens.is_dark, color)) if color else tokens


_current: Tokens | None = None


def current_tokens() -> Tokens:
    """自绘控件取色用：当前主题（AppContext 换主题时会更新）。"""
    global _current
    if _current is None:
        _current = tokens_for("dark")
    return _current


def set_current_tokens(tokens: Tokens) -> None:
    global _current
    _current = tokens


def apply_stylesheet(app: QApplication, tokens: Tokens) -> None:
    """给整个应用换样式表。

    在已有的样式表上直接换，Qt 要逐个控件撤掉旧的再套新的，页面都建过时要十秒上下；
    先清空再设快好几倍。两步之间不回事件循环，屏幕上看不到没样式的一帧。
    """
    qss = build_qss(tokens)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        with bubble.paused():
            if app.styleSheet():
                app.setStyleSheet("")
            app.setStyleSheet(qss)
    finally:
        QApplication.restoreOverrideCursor()


_SCROLL_CHAIN = "QWidget#Page > QWidget > QScrollArea"
_scroll_clear = (f"{_SCROLL_CHAIN}, {_SCROLL_CHAIN} > QWidget, {_SCROLL_CHAIN} > QWidget > QWidget "
                 "{ background: transparent; }")
_wallpaper = False
_wallpaper_all = False          # 背景图铺满整个窗口：侧边栏、标题栏、状态条的底色要让出来
_side_alpha = 0.6               # 上面那三处底色的不透明度
_card_alpha = 1.0               # 有背景图时卡片底色的不透明度


def set_wallpaper(on: bool, cover_all: bool = False, side: int = 60, card: int = 100) -> None:
    """有背景图时，内容区的底色让位给 WallpaperContent 自己画。`cover_all`：图铺满整个窗口；
    `side` / `card`：侧边栏标题栏、卡片底色的不透明度（%），小了图就透得多。"""
    global _wallpaper, _wallpaper_all, _side_alpha, _card_alpha
    _wallpaper = bool(on)
    _wallpaper_all = bool(on) and bool(cover_all)
    _side_alpha = max(0, min(100, int(side))) / 100
    _card_alpha = max(0, min(100, int(card))) / 100


def _veil(color: str, alpha: float) -> str:
    """#rrggbb 加透明度，给 QSS 用。"""
    if len(color) == 7 and color.startswith("#"):
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        return f"rgba({r},{g},{b},{alpha})"
    return color


def build_qss(t: Tokens) -> str:
    """整个应用的样式表。控件用 objectName / 动态属性挂样式，不在代码里 setStyleSheet。"""
    stack = ", ".join(f'"{name}"' for name in fonts.families())
    # 背景图铺满整个窗口时，侧边栏、标题栏、状态条的底色半透明，图从后面透出来
    side_bg = _veil(t.side, _side_alpha) if _wallpaper_all else t.side
    card_bg = _veil(t.surface, _card_alpha) if _wallpaper else t.surface   # 卡片、表格、会话卡
    return f"""
* {{
    font-family: {stack};
    font-size: 14px;
    color: {t.text};
    outline: 0;
}}
QWidget#Root {{ background: {t.bg}; }}
QWidget#Content, QStackedWidget#Pages, QWidget#Page {{
    background: {"transparent" if _wallpaper else t.bg};
}}
{_scroll_clear if _wallpaper else ""}
QMenu {{
    background: {t.surface}; border: 1px solid {t.border}; padding: 4px;
}}
QMenu::item {{ padding: 6px 24px; border-radius: 6px; background: transparent; }}
QMenu::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 4px 8px; }}
QToolTip {{
    background: #262c33; color: #e8edf2; border: 1px solid #3b444e;
    padding: 3px 7px; border-radius: 6px; font-size: 12px;
}}

/* ---- 标题栏 ---- */
QWidget#TitleBar {{
    background: {side_bg}; border-bottom: 1px solid {t.border};
}}
QLabel#TitleText {{ color: {t.dim}; font-size: 14px; }}
QPushButton#SidebarButton {{
    min-height: 0; padding: 0; border: 0; border-radius: 7px; background: transparent;
}}
QPushButton#SidebarButton:hover {{ background: {t.hover}; }}
QPushButton#ThemeButton {{
    width: 32px; height: 28px; padding: 0; border: 0; border-radius: 7px;
    background: transparent;
}}
QPushButton#ThemeButton:hover {{ background: {t.hover}; }}
QPushButton#SearchButton {{
    min-height: 0; padding: 0 12px; border: 1px solid {t.border}; border-radius: 7px;
    background: {t.alt}; color: {t.dim}; font-size: 13px; text-align: left;
}}
QPushButton#SearchButton:hover {{ border-color: {t.off}; color: {t.text}; }}
QPushButton#WinButton {{
    width: 40px; height: 32px; border: 0; background: transparent; border-radius: 0;
}}
QPushButton#WinButton:hover {{ background: {t.hover}; }}
QPushButton#WinClose {{
    width: 40px; height: 32px; border: 0; background: transparent; border-radius: 0;
}}
QPushButton#WinClose:hover {{ background: #e81123; }}

/* ---- 插件详情页里的小导航 ---- */
QPushButton#PluginNavTab {{
    height: 30px; border: 0; border-radius: 8px; text-align: left;
    padding-left: 13px; background: transparent; color: {t.dim}; font-size: 14px;
}}
QPushButton#PluginNavTab:hover {{ background: {t.hover}; color: {t.text}; }}
QPushButton#PluginNavTab[active="true"] {{
    background: {t.accent_soft}; color: {t.text}; font-weight: {BOLD};
}}
/* ---- 侧边栏 ---- */
QWidget#Sidebar {{
    background: {side_bg}; border-right: 1px solid {t.border};
}}
QPushButton#NavItem {{
    height: 30px; border: 0; border-radius: 8px; text-align: left;
    padding-left: 13px; background: transparent; color: {t.dim}; font-size: 14px;
}}
QPushButton#NavItem:hover {{ background: {t.hover}; color: {t.text}; }}
QPushButton#NavItem[active="true"] {{
    background: {t.accent_soft}; color: {t.text}; font-weight: {BOLD};
}}

QScrollArea#NavScroll, QScrollArea#NavScroll > QWidget,
QScrollArea#NavScroll > QWidget > QWidget {{ background: transparent; }}
QScrollArea#NavScroll QScrollBar:vertical {{ width: 4px; margin: 0; background: transparent; }}
QScrollArea#NavScroll QScrollBar::handle:vertical {{
    background: transparent; border-radius: 2px; min-height: 30px;
}}
QScrollArea#NavScroll QScrollBar[shown="true"]::handle:vertical {{ background: {t.off}; }}
QLabel#NavGroup {{ color: {t.dim}; font-size: 13px; padding: 0 0 0 4px; }}

QFrame#ChatHead {{
    background: {t.surface}; border: 0; border-bottom: 1px solid {t.border}; border-radius: 0;
}}
QScrollArea#ChatChips {{ background: {t.surface}; border: 0; border-bottom: 1px solid {t.border}; }}
QScrollArea#ChatChips > QWidget#qt_scrollarea_viewport, QWidget#ChatChipsBody {{
    background: transparent;
}}
QScrollArea#ChatArea {{ background: {t.side}; border: 0; }}
QScrollArea#ChatArea > QWidget#qt_scrollarea_viewport, QWidget#ChatAreaBody {{
    background: transparent;
}}

/* ---- 通用 ---- */
QLabel[role="h1"] {{ font-size: 22px; font-weight: {BOLD}; }}
QLabel[role="h2"] {{ font-size: 15px; font-weight: {BOLD}; }}
QLabel[role="h3"] {{ font-size: 14px; font-weight: {BOLD}; }}
QLabel[role="stat"] {{ font-size: 22px; font-weight: {BOLD}; }}
QPlainTextEdit[role="log"] {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 10px; padding: 6px 4px;
}}
QLabel[role="chip"], QFrame[role="card"] QLabel[role="chip"],
QFrame[role="dialog"] QLabel[role="chip"] {{
    background: {t.accent_soft}; border-radius: 10px;
}}
QLabel[role="recordDot"] {{ color: {t.danger}; font-size: 8px; }}
QFrame[role="detail"] {{
    background: {t.alt}; border: 1px solid {t.border}; border-radius: 10px;
}}
QPlainTextEdit[role="detail"] {{ background: transparent; border: 0; padding: 4px 8px; }}
QTableView[role="live"] {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 10px; outline: 0;
    selection-color: {t.text};
}}
QTableView[role="live"]::item {{ padding: 0 8px; border: 0; }}
QTableView[role="live"] QHeaderView {{ background: transparent; }}
QTableView[role="live"] QHeaderView::section:first {{ border-top-left-radius: 9px; }}
QTableView[role="live"] QHeaderView::section:last {{ border-top-right-radius: 9px; }}
QTableView[role="live"] QHeaderView::section {{
    background: {t.surface}; color: {t.dim}; border: 0;
    border-bottom: 1px solid {t.line}; padding: 8px 8px; font-size: 13px; font-weight: {BOLD};
}}
QPushButton[size="hero"] {{ font-size: 15px; border-radius: 12px; padding: 0 22px; }}
QLabel[role="dim"] {{ color: {t.dim}; font-size: 13px; }}
QLabel[role="warning"] {{ color: {t.danger}; font-size: 13px; }}
QLabel[role="hint"] {{ color: {t.dim}; font-size: 13px; }}
QLabel[role="hit"] {{ color: {t.accent_text}; font-size: 13px; }}
QFrame[role="dialog"] {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 14px;
}}
QFrame[role="dialog"] QLabel {{ background: transparent; }}
QLabel[role="body"] {{ color: {t.text}; font-size: 14px; }}
QLabel[role="kicker"], QFrame[role="dialog"] QLabel[role="kicker"] {{
    color: {t.accent_text}; font-size: 13px; font-weight: {BOLD};
}}
QLabel[role="badge"], QFrame[role="dialog"] QLabel[role="badge"] {{
    background: {t.accent}; color: {t.accent_fg}; border-radius: 11px;
    font-size: 12px; font-weight: {BOLD};
}}
QLabel[role="missing"], QFrame[role="dialog"] QLabel[role="missing"] {{
    background: {t.alt}; border: 1px solid {t.border}; color: {t.dim};
}}
QLabel[role="ok"] {{ color: {t.ok}; font-size: 13px; }}
QLabel[role="danger"] {{ color: {t.danger}; font-size: 13px; }}
QLabel[role="placeholder"] {{ color: {t.dim}; font-size: 14px; }}
QFrame[role="card"] {{
    background: {card_bg}; border: 1px solid {t.border}; border-radius: 12px;
}}
QFrame[role="card"] QLabel {{ background: transparent; }}
QFrame[role="dashed"] {{
    background: {card_bg}; border: 1px dashed {t.border}; border-radius: 12px;
}}

QPushButton {{
    min-height: 30px; padding: 0 12px; border: 1px solid {t.border};
    border-radius: 8px; background: transparent; color: {t.text};
}}
QPushButton:hover {{ background: {t.hover}; }}
QPushButton:disabled {{ color: {t.dim}; border-color: {t.line}; }}
QPushButton[kind="primary"] {{
    background: {t.accent}; color: {t.accent_fg}; border: 0; font-weight: {BOLD};
}}
QPushButton[kind="primary"]:hover {{ background: {t.accent_text}; }}
QPushButton[kind="danger"] {{
    background: {t.danger}; color: #ffffff; border: 0; font-weight: {BOLD};
}}
QPushButton[kind="primary"]:disabled, QPushButton[kind="danger"]:disabled {{
    background: {t.track}; color: {t.dim};
}}
QPushButton[kind="link"] {{
    border: 0; padding: 0; min-height: 18px; text-align: left; color: {t.accent_text};
}}
QPushButton[kind="link"]:hover {{ background: transparent; text-decoration: underline; }}
QPushButton[kind="alert"] {{ border: 0; background: transparent; padding: 0 4px;
    min-height: 0; font-size: 13px; color: {"#ff7a45" if t.is_dark else "#c2410c"}; }}
QPushButton[kind="alert"]:hover {{ text-decoration: underline; }}
QFrame[role="segment"] {{
    background: {t.alt}; border: 1px solid {t.border}; border-radius: 9px;
}}
QFrame[role="segment-line"] {{ background: {t.border}; border: 0; }}
QPushButton[kind="segment"] {{
    min-height: 26px; padding: 0 6px; border: 0; border-radius: 6px; font-size: 13px;
}}
QPushButton[kind="segment"]:checked {{ background: {t.accent}; color: {t.accent_fg}; }}
QPushButton[kind="segment"]:disabled:checked {{ background: {t.track}; color: {t.dim}; }}
QFrame[role="popover"] {{
    background: {t.surface}; border: 1px solid {t.accent}; border-radius: 12px;
}}
QFrame[role="popover"] QLabel {{ background: transparent; }}
QPushButton[kind="ghost"] {{ border: 0; color: {t.dim}; }}
QPushButton[kind="ghost"]:hover {{ color: {t.text}; }}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {t.alt}; border: 1px solid {t.border}; border-radius: 8px;
    padding: 4px 8px; min-height: 22px; selection-background-color: {t.accent};
    selection-color: {t.accent_fg};
}}
/* 密码框：内置字体的 ● 又大又挤，换成 Segoe UI 的小圆点。
   圆点字符要写在不带属性条件的规则上：输入框只在构造时读它 */
QLineEdit {{ lineedit-password-character: 8226; }}
QLineEdit[role="secret"] {{ font-family: "Segoe UI"; font-size: 15px; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {t.accent}; }}
QComboBox {{ padding-right: 26px; }}
QComboBox:hover {{ background: {t.hover}; border-color: {t.off}; }}
QComboBox:focus:hover {{ border-color: {t.accent}; }}
QComboBox[tight="true"] {{ padding-top: 0; padding-bottom: 0; min-height: 0; }}
QComboBox::drop-down {{ border: 0; width: 24px; }}
QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
QComboBox QAbstractItemView {{
    background: {t.surface}; border: 1px solid {t.border}; padding: 4px;
    selection-background-color: {t.accent_soft}; selection-color: {t.text};
}}
QFrame#SearchPopup {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 10px; }}
QFrame#SearchPopup QListWidget {{ background: {t.surface}; border: 0; outline: 0; }}
QFrame#SearchPopup QListWidget::item {{ padding: 4px 8px; border-radius: 6px; }}
QFrame#SearchPopup QListWidget::item:hover {{ background: {t.hover}; }}
QFrame#SearchPopup QListWidget::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
QFrame#Finder {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 14px; }}
QFrame#Finder QLabel {{ background: transparent; }}
QLineEdit#FinderEdit {{ font-size: 15px; padding: 7px 12px; border-radius: 10px; }}
QFrame#QuickBar {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 14px;
}}
QFrame#QuickBar QLabel {{ background: transparent; }}
QLineEdit#QuickEdit, QLineEdit#QuickEdit:focus {{
    background: transparent; border: 0; padding: 4px 0; font-size: 15px;
}}
QFrame#Suggest {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 10px;
}}
QFrame#Suggest QLabel {{ background: transparent; font-size: 12px; }}
QListWidget#SuggestList {{ background: transparent; border: 0; outline: 0; }}
QListWidget#SuggestList::item {{ padding: 5px 7px; border-radius: 6px; color: {t.text}; }}
QListWidget#SuggestList::item:hover {{ background: {t.hover}; }}
QListWidget#SuggestList::item:selected {{ background: {t.accent_soft}; color: {t.text}; }}
QToolButton#RawToggle {{
    background: transparent; border: 0; border-radius: 8px; padding: 0 7px;
}}
QToolButton#RawToggle:hover {{ background: {t.hover}; }}
QToolButton#RawToggle:checked {{ background: {t.accent_soft}; color: {t.accent}; }}
QListWidget#FinderList {{ background: transparent; border: 0; outline: 0; }}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: 0; }}

QScrollArea {{ background: transparent; border: 0; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.border}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {t.off}; }}
QScrollBar:vertical[idle="true"]::handle {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.border}; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{
    background: {t.track}; border: 0; border-radius: 3px; height: 6px;
    text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}

QSlider[role="setting"]::groove:horizontal {{
    height: 4px; background: {t.track}; border-radius: 2px;
}}
QSlider[role="setting"]::sub-page:horizontal {{ background: {t.accent}; border-radius: 2px; }}
QSlider[role="setting"]::handle:horizontal {{
    width: 14px; margin: -5px 0; border-radius: 7px; background: {t.accent};
}}

/* ---- 会话历史 ---- */
QFrame[role="session"] {{
    background: {card_bg}; border: 1px solid {t.border}; border-radius: 12px;
}}
QFrame[role="session"]:hover {{ border-color: {t.accent}; }}
QFrame[role="session"][picked="true"] {{
    border: 2px solid {t.accent}; background: {t.accent_soft};
}}
QFrame[role="session"] QLabel {{ background: transparent; }}
QFrame[role="session"] QLabel[role="chip"] {{
    background: {t.accent_soft}; font-size: 13px; padding: 2px 4px; border-radius: 8px;
}}
QFrame[role="bubble"] {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 10px;
}}
QFrame[role="bubbleMe"] {{
    background: {t.accent_soft}; border: 1px solid {t.border}; border-radius: 10px;
}}
QFrame[role="bubbleUnknown"] {{
    background: transparent; border: 1px dashed {t.border}; border-radius: 10px;
}}
QFrame[role="bubble"]:hover, QFrame[role="bubbleMe"]:hover,
QFrame[role="bubbleUnknown"]:hover {{ border-color: {t.accent}; }}
QFrame[role="bubbleUnknown"]:hover {{ border-style: solid; background: {t.hover}; }}
QFrame[role="bubble"][copied="menu"], QFrame[role="bubbleMe"][copied="menu"],
QFrame[role="bubbleUnknown"][copied="menu"] {{ border: 1px solid {t.accent}; }}
QFrame[role="bubble"][copied="done"], QFrame[role="bubbleMe"][copied="done"],
QFrame[role="bubbleUnknown"][copied="done"] {{
    background: {t.accent_soft}; border: 2px solid {t.accent};
}}
QFrame[role="bubble"][playing="true"], QFrame[role="bubbleMe"][playing="true"],
QFrame[role="bubbleUnknown"][playing="true"] {{ border: 2px solid {t.accent}; }}
QFrame[role="bubble"] QLabel, QFrame[role="bubbleMe"] QLabel,
QFrame[role="bubbleUnknown"] QLabel {{ background: transparent; }}
QFrame[role="person"] {{ border: 0; border-radius: 8px; background: transparent; }}
QFrame[role="person"]:hover {{ background: {t.hover}; }}
QFrame[role="person"][active="true"] {{ background: {t.accent_soft}; }}
QFrame[role="person"] QLabel {{ background: transparent; }}
QScrollArea#SidePanel {{
    background: {t.surface}; border: 0; border-left: 1px solid {t.border}; border-radius: 0;
}}
QScrollArea#SidePanel > QWidget#qt_scrollarea_viewport, QWidget#SidePanelBody,
QWidget#SidePanelBody QLabel {{ background: transparent; }}
QPushButton[kind="section"] {{
    background: transparent; border: 0; border-radius: 6px; padding: 6px 4px;
    text-align: left; color: {t.text}; font-size: 13px; font-weight: 600;
}}
QPushButton[kind="section"]:hover {{ background: {t.hover}; }}
QToolButton#Star:checked {{ background: transparent; border: 0; }}
QFrame[role="seg"] {{ background: transparent; border: 1px solid {t.border}; border-radius: 7px; }}
QFrame[role="seg"] QToolButton {{ background: transparent; border: 0; border-radius: 0; }}
QFrame[role="seg"] QToolButton:hover {{ background: {t.hover}; }}
QFrame[role="seg"] QToolButton:checked {{ background: {t.accent_soft}; }}
QToolButton#Star:hover {{ background: {t.hover}; }}
QFrame[role="table"] {{
    background: {card_bg}; border: 1px solid {t.border}; border-radius: 12px;
}}
QFrame[role="tablehead"] {{ background: transparent; border: 0; }}
QFrame[role="row"] {{ background: transparent; border: 0; border-top: 1px solid {t.line}; }}
QFrame[role="row"]:hover {{ background: {t.hover}; }}
QFrame[role="row"][picked="true"] {{ background: {t.accent_soft}; }}
QFrame[role="table"] QLabel, QFrame[role="row"] QLabel {{ background: transparent; }}
QFrame[role="row"] QLabel[role="chip"] {{
    background: {t.accent_soft}; font-size: 13px; padding: 2px 4px; border-radius: 8px;
}}
QFrame[role="plug"], QFrame[role="plugcard"] {{
    background: {t.alt}; border: 1px solid {t.border}; border-radius: 14px;
}}
QFrame[role="plugcard"] {{ border-radius: 18px; }}
QFrame[role="plug"]:hover {{ background: {t.hover}; }}
QFrame[role="plugcard"]:hover {{ border-color: {t.accent}; }}
QFrame[role="plug"] QLabel, QFrame[role="plugcard"] QLabel {{ background: transparent; }}
QLabel[role="plugpill"] {{
    background: transparent; border: 1px solid {t.border}; border-radius: 9px;
    padding: 1px 8px; font-size: 12px; color: {t.dim};
}}
QLabel[role="plugpill"][state="on"] {{ color: {t.ok}; border-color: {t.ok}; }}
QLabel[role="plugpill"][state="up"] {{ color: {t.warn}; border-color: {t.warn}; }}
QFrame[role="player"] {{
    background: {t.side}; border: 1px solid {t.border}; border-radius: 10px;
}}
QFrame[role="player"] QLabel {{ background: transparent; }}
QFrame[role="word"] {{
    background: {t.accent_soft}; border: 1px solid {t.border}; border-radius: 12px;
}}
QFrame[role="word"] QLabel {{ background: transparent; }}
QPushButton[kind="drop"] {{
    min-height: 18px; min-width: 18px; padding: 0; border: 0; border-radius: 9px;
    font-size: 12px; color: {t.dim};
}}
QPushButton[kind="drop"]:hover {{ background: {t.hover}; color: {t.danger}; }}
QPushButton[kind="chip"] {{
    min-height: 24px; padding: 0 10px; border-radius: 12px; font-size: 13px;
}}
QPushButton[kind="chip"]:checked {{ background: {t.accent_soft}; border-color: {t.accent}; }}
QFrame#dropMarker {{ background: {t.accent}; border: 0; }}
QFrame#shortcutEditor {{ background: {t.bg}; }}

QWidget#StatusStrip {{ background: {side_bg}; border-top: 1px solid {t.border}; }}
QFrame#Toast {{
    background: {t.alt}; border: 1px solid {t.border}; border-radius: 10px;
}}
QFrame#Toast QLabel {{ background: transparent; font-size: 14px; color: {t.text}; }}
QFrame#Toast[level="warn"] {{ border-color: {t.warn}; }}
QFrame#Toast[level="warn"] QLabel {{ color: {t.warn}; }}
QFrame#Toast[level="error"] {{ border-color: {t.danger}; }}
QFrame#Toast[level="error"] QLabel {{ color: {t.danger}; }}
"""
