"""Design tokens and Qt stylesheet generation for dark and light themes."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Palette:
    name: str
    window: str
    sidebar: str
    surface: str
    surface2: str
    hover: str
    border: str
    border_strong: str
    text: str
    muted: str
    subtle: str
    accent: str
    accent_hover: str
    accent_text: str
    accent_soft: str
    cyan: str
    purple: str
    success: str
    warning: str
    danger: str
    danger_soft: str
    selection: str


DARK = Palette(
    name="dark", window="#080D18", sidebar="#0B1120", surface="#111A2B", surface2="#172238",
    hover="#1E293B", border="#263449", border_strong="#334155", text="#F1F5F9", muted="#94A3B8",
    subtle="#64748B", accent="#3B82F6", accent_hover="#60A5FA", accent_text="#FFFFFF",
    accent_soft="rgba(59,130,246,0.16)", cyan="#22D3EE", purple="#8B5CF6",
    success="#22C55E", warning="#F59E0B", danger="#EF4444",
    danger_soft="rgba(239,68,68,0.14)", selection="rgba(59,130,246,0.30)",
)

LIGHT = Palette(
    name="light", window="#f3f5f9", sidebar="#e9edf4", surface="#ffffff", surface2="#f5f7fb",
    hover="#e6ebf4", border="#dfe4ee", border_strong="#c6cfdf", text="#17202e", muted="#5a6678",
    subtle="#8b96a8", accent="#2f6bff", accent_hover="#1f5af0", accent_text="#ffffff",
    accent_soft="rgba(47,107,255,0.10)", cyan="#0891b2", purple="#7c3aed",
    success="#16a34a", warning="#b7791f", danger="#dc2626",
    danger_soft="rgba(220,38,38,0.10)", selection="rgba(47,107,255,0.16)",
)

PALETTES = {"dark": DARK, "light": LIGHT}
_current = DARK


def current() -> Palette:
    return _current


def _soft(color: str, alpha: float) -> str:
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"


def stylesheet(p: Palette) -> str:
    from config import resource_dir
    icons = (resource_dir() / "icons").as_posix()
    success_soft = _soft(p.success, 0.14)
    warning_soft = _soft(p.warning, 0.14)
    return f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 10pt; }}
QWidget {{ color: {p.text}; background: transparent; }}
QMainWindow, #AppRoot {{ background: {p.window}; }}
QToolTip {{ background: {p.surface2}; color: {p.text}; border: 1px solid {p.border_strong}; padding: 7px 10px; border-radius: 8px; }}

/* ---------- sidebar ---------- */
#Sidebar {{ background: {p.sidebar}; border-right: 1px solid {p.border}; }}
#BrandTitle {{ font-size: 12pt; font-weight: 700; }}
#BrandSub {{ color: {p.subtle}; font-size: 8.5pt; }}
#NavButton {{ text-align: left; padding: 10px 12px; border: none; background: transparent; border-radius: 9px; color: {p.muted}; font-weight: 500; }}
#NavButton:hover {{ background: {p.hover}; color: {p.text}; }}
#NavButton:checked {{ background: {p.accent_soft}; color: {p.accent}; font-weight: 600; }}
#NavDropRow {{ background: transparent; }}
#NavDrop {{ background: transparent; border: none; border-radius: 7px; padding: 0; }}
#NavDrop:hover {{ background: {p.hover}; }}
#NavSection {{ color: {p.subtle}; font-size: 8pt; font-weight: 700; letter-spacing: 1px; padding: 12px 12px 4px 12px; }}
#SidebarFooter {{ color: {p.subtle}; font-size: 8.5pt; }}

/* ---------- page chrome ---------- */
#PageTitle {{ font-size: 17pt; font-weight: 700; }}
#PageSubtitle {{ color: {p.muted}; }}
QLabel[role="muted"] {{ color: {p.muted}; }}
QLabel[role="subtle"] {{ color: {p.subtle}; font-size: 9pt; }}
QLabel[role="h2"] {{ font-size: 11.5pt; font-weight: 650; }}
QLabel[role="h1"] {{ font-size: 16pt; font-weight: 700; }}
QLabel[role="h3"] {{ font-size: 10pt; font-weight: 650; color: {p.text}; }}
#StoreBanner {{ background: {_soft(p.accent, 0.08)}; border: 1px solid {_soft(p.accent, 0.30)}; border-radius: 12px; }}
#StoreBanner[level="warning"] {{ background: {_soft(p.warning, 0.10)}; border-color: {_soft(p.warning, 0.35)}; }}
#StoreBanner[level="danger"] {{ background: {p.danger_soft}; border-color: {_soft(p.danger, 0.35)}; }}
QLabel[role="mono"] {{ font-family: "Cascadia Mono", Consolas, monospace; }}
QLabel[role="badge"] {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 9px; padding: 2px 9px; color: {p.muted}; font-size: 8.5pt; }}
QLabel[role="badge-success"] {{ background: {success_soft}; border-radius: 9px; padding: 2px 9px; color: {p.success}; font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-danger"] {{ background: {p.danger_soft}; border-radius: 9px; padding: 2px 9px; color: {p.danger}; font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-warning"] {{ background: {warning_soft}; border-radius: 9px; padding: 2px 9px; color: {p.warning}; font-size: 8.5pt; font-weight: 600; }}
QLabel[role="badge-accent"] {{ background: {p.accent_soft}; border-radius: 9px; padding: 2px 9px; color: {p.accent}; font-size: 8.5pt; font-weight: 600; }}

#Card {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; }}
#Card[hover="true"] {{ border-color: {p.border_strong}; background: {p.surface2}; }}
#CardFlat {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 12px; }}
QListWidget#DashList {{ background: transparent; border: none; }}
QListWidget#DashList::item {{ border-radius: 8px; padding: 2px; }}
QListWidget#DashList::item:hover {{ background: {p.hover}; }}
QListWidget#DashList::item:selected {{ background: {p.selection}; }}
#StatValue {{ font-size: 22pt; font-weight: 700; }}
/* ---------- internet sharing setup ---------- */
#StepBadge {{ background: {p.accent_soft}; color: {p.accent}; border-radius: 14px; font-weight: 800; }}
#StepBadge[done="true"] {{ background: {_soft(p.success, 0.18)}; color: {p.success}; }}
#StepTitle {{ font-size: 10.5pt; font-weight: 700; }}
#CmdBox {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 10px; }}
#SetupPill {{ border-radius: 11px; padding: 4px 12px; font-weight: 700; font-size: 9pt;
    background: {p.surface2}; color: {p.muted}; }}
#SetupPill[state="ok"] {{ background: {_soft(p.success, 0.16)}; color: {p.success}; }}
#SetupPill[state="warn"] {{ background: {_soft(p.warning, 0.16)}; color: {p.warning}; }}
#SetupPill[state="todo"] {{ background: {p.accent_soft}; color: {p.accent}; }}
/* ---------- home dashboard ---------- */
#HeroDate {{ color: #9dcaff; font-size: 8.5pt; font-weight: 700; letter-spacing: 1px; }}
#HeroTitle {{ color: #ffffff; font-size: 21pt; font-weight: 700; }}
#HeroText {{ color: #c2d7f5; font-size: 10pt; }}
QPushButton#HeroBtn {{ background: rgba(255,255,255,0.09); color: #ffffff; border: 1px solid rgba(191,215,255,0.32);
    border-radius: 10px; padding: 8px 14px; font-weight: 600; }}
QPushButton#HeroBtn:hover {{ background: rgba(255,255,255,0.24); }}
QPushButton#HeroBtnPrimary {{ background: #2563eb; color: #ffffff; border: 1px solid #538eff; border-radius: 10px; padding: 8px 16px;
    font-weight: 700; }}
QPushButton#HeroBtnPrimary:hover {{ background: #3579f8; }}
#DashTile, #ServerTile, #PcTile {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; }}
#DashTile:hover, #DashTile:focus, #ServerTile:hover {{ border-color: {p.accent}; background: {p.surface2}; }}
#TileValue {{ font-size: 18pt; font-weight: 700; }}
#PcValue {{ font-size: 16pt; font-weight: 700; }}
QLineEdit#PaneSearch {{ border-radius: 10px; padding: 6px 8px; background: {p.surface}; }}
#TileLabel {{ color: {p.text}; font-size: 10pt; font-weight: 600; }}
#TileCaption {{ color: {p.muted}; font-size: 8.5pt; }}
#SectionTitle {{ font-size: 13.5pt; font-weight: 700; }}
#ActionTitle {{ font-size: 10pt; font-weight: 600; }}
#ServerName {{ font-size: 11pt; font-weight: 700; }}
#ServerTarget {{ color: {p.muted}; font-size: 9pt; }}
#RowTitle {{ font-weight: 600; }}
#StatusPill {{ color: {p.muted}; font-size: 8.5pt; font-weight: 600; }}
#StatusPill[state="online"] {{ color: {p.success}; }}
#StatusPill[state="offline"] {{ color: {p.danger}; }}
#StatLabel {{ color: {p.muted}; font-size: 9pt; font-weight: 600; }}
#Banner {{ background: {p.accent_soft}; border: 1px solid {p.accent}; border-radius: 12px; }}
#BannerWarn {{ background: {_soft(p.warning, 0.10)}; border: 1px solid {p.warning}; border-radius: 12px; }}
#BannerDanger {{ background: {p.danger_soft}; border: 1px solid {p.danger}; border-radius: 12px; }}

/* ---------- buttons ---------- */
QPushButton, QToolButton {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 9px; padding: 7px 14px; color: {p.text}; }}
QPushButton:hover, QToolButton:hover {{ background: {p.hover}; border-color: {p.border_strong}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {p.border}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {p.subtle}; background: {p.surface}; border-color: {p.border}; }}
QPushButton[variant="primary"] {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p.accent_hover}, stop:1 {p.accent}); border: 1px solid {p.accent}; color: {p.accent_text}; font-weight: 600; }}
QPushButton[variant="primary"]:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}
QPushButton[variant="primary"]:pressed {{ background: {p.accent}; }}
QPushButton[variant="primary"]:disabled {{ background: {p.border}; border-color: {p.border}; color: {p.subtle}; }}
QPushButton[variant="danger"] {{ background: {p.danger_soft}; border-color: transparent; color: {p.danger}; font-weight: 600; }}
QPushButton[variant="danger"]:hover {{ background: {p.danger}; color: white; }}
QPushButton[variant="ghost"], QToolButton[variant="ghost"] {{ background: transparent; border-color: transparent; }}
QPushButton[variant="ghost"]:hover, QToolButton[variant="ghost"]:hover {{ background: {p.hover}; }}
QToolButton::menu-indicator {{ image: none; }}

/* ---------- inputs ---------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit {{
    background: {p.surface2}; border: 1px solid {p.border}; border-radius: 9px; padding: 7px 10px;
    selection-background-color: {p.accent}; selection-color: white; }}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {p.border_strong}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {p.accent}; background: {p.surface}; }}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{ color: {p.subtle}; }}
QLineEdit[role="search"] {{ padding-left: 30px; }}
QComboBox[invalid="true"], QLineEdit[invalid="true"] {{ border: 1px solid {p.danger}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url({icons}/chevron-down-{p.name}.svg); width: 12px; height: 12px; margin-right: 8px; }}
QTabBar::close-button {{ image: url({icons}/close-{p.name}.svg); subcontrol-position: right; margin: 2px; padding: 2px; border-radius: 4px; }}
QTabBar::close-button:hover {{ image: url({icons}/close-hover.svg); background: {p.hover}; }}
QComboBox QAbstractItemView {{ background: {p.surface}; border: 1px solid {p.border_strong}; selection-background-color: {p.accent_soft}; selection-color: {p.text}; outline: none; padding: 4px; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 16px; border: none; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 17px; height: 17px; border: 1px solid {p.border_strong}; background: {p.surface2}; border-radius: 5px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {p.accent}; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({icons}/check-on.svg); }}
QRadioButton::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({icons}/radio-dot.svg); }}
QListWidget#PluginChecklist::indicator {{ width: 17px; height: 17px; border: 1px solid {p.border_strong}; background: {p.surface2}; border-radius: 5px; }}
QListWidget#PluginChecklist::indicator:hover {{ border-color: {p.accent}; }}
QListWidget#PluginChecklist::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; image: url({icons}/check-on.svg); }}
QListWidget#PluginChecklist::item {{ padding: 6px 4px; }}

/* ---------- item views ---------- */
QTableView, QTreeView, QListView, QListWidget, QTreeWidget, QTableWidget {{
    background: {p.surface}; border: 1px solid {p.border}; border-radius: 12px; gridline-color: transparent;
    selection-background-color: {p.selection}; selection-color: {p.text}; alternate-background-color: {p.surface2}; outline: none; }}
QTableView::item, QTreeView::item, QListView::item {{ padding: 6px 6px; border: none; }}
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {{ background: {p.hover}; }}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{ background: {p.selection}; color: {p.text}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {p.surface}; color: {p.muted}; border: none; border-bottom: 1px solid {p.border}; padding: 8px 8px; font-weight: 700; font-size: 8.5pt; }}
QTableCornerButton::section {{ background: {p.surface}; border: none; }}

/* ---------- tabs ---------- */
QTabWidget::pane {{ border: 1px solid {p.border}; border-radius: 10px; background: {p.surface}; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {p.muted}; padding: 9px 16px; border: none; border-bottom: 2px solid transparent; margin-right: 2px; }}
QTabBar::tab:hover {{ color: {p.text}; }}
QTabBar::tab:selected {{ color: {p.text}; border-bottom: 2px solid {p.accent}; font-weight: 600; }}
/* ---------- SSH servers ---------- */
QPushButton#ServerFilter {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; padding: 0; }}
QPushButton#ServerFilter:hover {{ background: {p.surface2}; border-color: {p.border_strong}; }}
QPushButton#ServerFilter:checked {{ background: {p.accent_soft}; border-color: {p.accent}; }}
#FilterTitle {{ font-size: 9.5pt; font-weight: 600; }}
#FilterCount {{ font-size: 16pt; font-weight: 700; }}
#ServerTable {{ background: {p.surface}; border: none; border-radius: 0; padding: 0; }}
#ServerTable QHeaderView::section {{ background: {p.surface2}; padding: 9px 10px; color: {p.muted}; }}
#ServerSort {{ background: {p.surface2}; border: 1px solid {p.border}; padding: 8px; border-radius: 10px; }}
#ServerSort:hover {{ background: {p.hover}; }}
#ServerSort::menu-indicator {{ image: none; }}
#ServerHeading {{ color: #ffffff; font-size: 16pt; font-weight: 700; }}
#ServerHealth {{ color: #e2efff; font-weight: 600; }}
#ServerCommand {{ background: rgba(5, 16, 44, 0.58); border: 1px solid rgba(197, 217, 255, 0.22); border-radius: 10px; }}
#ServerCommand QLabel {{ color: #e2efff; font-size: 9pt; }}
#Hero QToolButton {{ border: none; background: rgba(255,255,255,0.11); padding: 6px; border-radius: 8px; }}
#Hero QToolButton:hover {{ background: rgba(255,255,255,0.26); }}
QPushButton#ServerAction {{ padding: 8px 7px; font-size: 9.5pt; }}
#ServerNotes {{ background: {p.surface2}; border-radius: 9px; padding: 10px; }}
/* ---------- terminal page (modern) ---------- */
QListWidget#QuickAccess {{ background: transparent; border: none; border-right: 1px solid {p.border}; padding: 4px 6px 4px 0; }}
QListWidget#QuickAccess::item {{ padding: 5px 8px; border-radius: 6px; }}
QListWidget#QuickAccess::item:hover {{ background: {p.hover}; }}
QListWidget#QuickAccess::item:selected {{ background: {p.accent_soft}; color: {p.text}; }}
QListWidget#QuickAccess::item:disabled {{ color: {p.subtle}; padding: 10px 8px 3px 8px; }}
QToolButton#IconGroupHeader {{ background: transparent; border: none; border-bottom: 1px solid {p.border}; border-radius: 0; color: {p.text}; font-weight: 600; padding: 8px 4px 5px 2px; text-align: left; }}
QToolButton#IconGroupHeader:hover {{ color: {p.accent}; }}
QListWidget#IconGrid {{ background: transparent; border: none; }}
QListWidget#IconGrid::item {{ border-radius: 6px; padding: 4px; color: {p.text}; }}
QListWidget#IconGrid::item:hover {{ background: {p.hover}; }}
QListWidget#IconGrid::item:selected {{ background: {p.accent_soft}; border: 1px solid {p.accent}; }}
#TerminalTitle {{ font-size: 16pt; font-weight: 700; }}
#TerminalTools {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 12px; }}
#TerminalTools QPushButton {{ background: transparent; border: none; border-radius: 8px;
    padding: 6px 10px; color: {p.muted}; font-size: 9.5pt; font-weight: 600; }}
#TerminalTools QPushButton:hover {{ background: {p.hover}; color: {p.text}; }}
#TerminalTools QPushButton:checked {{ background: {p.accent_soft}; color: {p.accent}; }}
#TerminalTabs::pane {{ border: none; background: transparent; }}
#TerminalTabs QTabBar::tab {{ background: {p.surface}; color: {p.muted}; border: 1px solid {p.border};
    border-radius: 11px; padding: 7px 8px 7px 14px; margin: 0 6px 10px 0; min-width: 116px; }}
QToolButton#TabClose {{ padding: 0; margin: 0 12px 10px 0; border-radius: 5px; background: transparent; border: none; }}
QToolButton#TabClose:hover {{ background: {p.danger_soft}; }}
#TerminalTabs QTabBar::tab:hover {{ background: {p.hover}; color: {p.text}; }}
#TerminalTabs QTabBar::tab:selected {{ background: {p.accent_soft}; color: {p.text}; border-color: {p.accent}; font-weight: 700; }}
#PaneArea {{ background: {p.surface}; border: 1px solid {p.border_strong}; border-radius: 14px; }}
#TerminalHeader {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {p.surface2},stop:0.7 {p.surface});
    border: none; border-bottom: 1px solid {p.border}; border-top-left-radius: 13px; border-top-right-radius: 13px; }}
#TerminalHeader[active="true"] {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
    stop:0 {"#193663" if p.name == "dark" else "#dbeafe"}, stop:1 {p.surface}); border-bottom: 2px solid {p.accent}; }}
#TerminalHeader QLabel[role="mono"] {{ font-size: 9.5pt; font-weight: 600; }}
#TerminalHeader QLabel[role="muted"] {{ font-size: 9pt; }}
#PaneTools {{ background: {p.window}; border: 1px solid {p.border}; border-radius: 10px; }}
#TerminalHeader QToolButton {{ padding: 2px; border: none; border-radius: 7px; background: transparent; }}
#TerminalHeader #TerminalZoom {{ font-size: 9pt; color: {p.muted}; font-weight: 600; }}
#TerminalHeader QToolButton:hover {{ background: {p.accent_soft}; }}
#TerminalHeader QToolButton#TerminalStop:hover {{ background: {p.danger_soft}; }}
#TerminalEngineBadge {{ background: {p.surface2}; border-radius: 6px; padding: 3px 7px; }}
QSplitter#PaneSplitter::handle {{ background: {p.border}; }}
QSplitter#PaneSplitter::handle:hover {{ background: {p.accent}; }}
QSplitter#PaneSplitter::handle:horizontal {{ width: 1px; margin: 0 2px; }}
QSplitter#PaneSplitter::handle:vertical {{ height: 1px; margin: 2px 0; }}
QPushButton#StartCard {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 14px; text-align: left; padding: 0; }}
QPushButton#TerminalServer {{ background: {p.surface2}; border: 1px solid transparent; border-radius: 10px; padding: 0; }}
QPushButton#StartCard:hover, QPushButton#StartCard:focus, QPushButton#TerminalServer:hover,
QPushButton#TerminalServer:focus {{ background: {p.hover}; border-color: {p.accent}; }}
QPushButton#StartCard:pressed, QPushButton#TerminalServer:pressed {{ background: {p.accent_soft}; }}
#StartCardTitle {{ font-size: 11pt; font-weight: 700; }}
#TerminalKey {{ background: {p.surface2}; border: 1px solid {p.border_strong}; border-radius: 6px;
    padding: 3px 7px; color: {p.muted}; font-size: 8.5pt; font-weight: 600; }}
#TabRenameEditor {{ padding: 1px 6px; border-radius: 6px; border: 1px solid {p.accent}; }}

/* ---------- misc ---------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.border_strong}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {p.accent}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.border_strong}; border-radius: 4px; min-width: 30px; }}
QScrollBar::handle:horizontal:hover {{ background: {p.accent}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{ background: {p.surface}; border: 1px solid {p.border_strong}; border-radius: 10px; padding: 6px; }}
QMenu::item {{ padding: 7px 24px 7px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p.accent_soft}; }}
QMenu::item:disabled {{ color: {p.subtle}; }}
QMenu::separator {{ height: 1px; background: {p.border}; margin: 4px 6px; }}
QProgressBar {{ background: {p.surface2}; border: none; border-radius: 4px; height: 8px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 4px; }}
QProgressBar[level="warn"]::chunk {{ background: {p.warning}; }}
QProgressBar[level="crit"]::chunk {{ background: {p.danger}; }}
QProgressBar[level="ok"]::chunk {{ background: {p.success}; }}
QGroupBox {{ border: 1px solid {p.border}; border-radius: 12px; margin-top: 14px; padding: 14px 12px 12px 12px; background: {p.surface}; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {p.muted}; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 6px; }}
QSplitter::handle:vertical {{ height: 6px; }}
QDialog {{ background: {p.window}; }}
QScrollArea {{ border: none; background: transparent; }}
#ScrollContent {{ background: transparent; }}
#Toast {{ background: {p.surface2}; border: 1px solid {p.border_strong}; border-radius: 12px; }}
#StatusBar {{ background: {p.sidebar}; border-top: 1px solid {p.border}; }}
#StatusBar QLabel {{ color: {p.subtle}; font-size: 8.5pt; }}
#SnippetPanel {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; }}
QListWidget#SnippetList {{ background: transparent; border: none; }}
QListWidget#SnippetList::item, QListWidget#SnippetList::item:hover, QListWidget#SnippetList::item:selected {{ background: transparent; border: none; padding: 0; }}
QPushButton:checked {{ background: {p.accent_soft}; border-color: {p.accent}; }}
#SchemeCard {{ background: transparent; border: 1px solid transparent; border-radius: 10px; }}
#SchemeCard:hover {{ border-color: {p.border_strong}; }}
#SchemeCard[selected="true"] {{ background: {p.accent_soft}; border-color: {p.accent}; }}
#SchemeCard[selected="true"] #SchemeTitle {{ color: {p.accent}; font-weight: 600; }}
#EngineCard {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 12px; }}
#EngineCard:hover {{ border-color: {p.border_strong}; }}
#EngineCard[selected="true"] {{ background: {p.accent_soft}; border: 2px solid {p.accent}; }}
#EngineCard[selected="true"] #EngineTitle {{ color: {p.accent}; }}
#EngineCard[disabled="true"] {{ background: {p.surface2}; }}
#EngineTitle {{ font-size: 10.5pt; font-weight: 700; }}
#SetupPill[state="bad"] {{ background: {_soft(p.danger, 0.16)}; color: {p.danger}; }}
#PaneHeader {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 10px; }}
/* ---------- Server monitoring ---------- */
#MonitorStatus {{ color: #deecff; font-size: 9pt; font-weight: 600; }}
#MonitorName {{ color: #ffffff; font-size: 15pt; font-weight: 700; }}
#MonitorCaption {{ color: #cbe1ff; font-size: 9pt; }}
#MonitorValue {{ color: #ffffff; font-size: 13pt; font-weight: 700; }}
#MonitorDivider {{ background: rgba(201, 224, 255, 0.23); }}
#UsageValue {{ color: {p.text}; font-size: 18pt; font-weight: 700; }}
#MonitorRanges {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 11px; }}
#MonitorRanges QPushButton {{ border: none; padding: 5px 12px; border-radius: 8px; background: transparent;
    color: {p.muted}; font-size: 9.5pt; font-weight: 600; }}
#MonitorRanges QPushButton:hover {{ background: {p.hover}; }}
#MonitorRanges QPushButton:checked {{ background: {p.accent_soft}; color: {p.accent}; }}
#MonitorMounts {{ background: transparent; border: none; padding: 0; }}
#MonitorMounts QHeaderView::section {{ padding: 7px 4px; color: {p.muted}; }}
#MonitorMounts::item {{ padding: 4px 3px; }}
/* ---------- LAN Share ---------- */
#ShareList, #ShareActivity {{ background: transparent; border: none; padding: 0; outline: none; }}
#ShareDrop {{ background: {_soft(p.accent, 0.045)}; border: 1px dashed {p.border_strong}; border-radius: 14px; }}
#ShareLinkTitle {{ color: #ffffff; font-size: 14pt; font-weight: 700; }}
#ShareQR {{ background: #ffffff; border-radius: 14px; }}
#ShareURL {{ background: rgba(5, 16, 44, 0.62); border: 1px solid rgba(197, 217, 255, 0.22);
    color: #e2efff; font-size: 9.5pt; border-radius: 10px; }}
#ShareLinks QPushButton {{ padding: 7px 6px; font-size: 9.5pt; }}
QPushButton#ShareOptions {{ font-size: 11pt; font-weight: 600; padding: 6px 4px; text-align: left; }}
/* ---------- SFTP file manager ---------- */
#ExplorerPane {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 16px; }}
#ExplorerPane #PaneTitle {{ font-size: 11pt; }}
#SftpIdleTitle {{ font-size: 15pt; font-weight: 700; }}
#SftpServer:disabled {{ color: {p.text}; background: {p.surface}; }}
#ExplorerPane QToolButton[variant="ghost"] {{ padding: 6px; border-radius: 8px; }}
#ExplorerPane #FolderTerminal::menu-button {{ border: none; width: 14px; }}
#TransferJob {{ border-radius: 10px; background: {p.surface2}; }}
#TransferJob QLabel[role="h3"] {{ color: {p.text}; font-weight: 600; }}
#ExplorerPane QToolButton[variant="ghost"]:checked {{ background: {p.accent_soft}; }}
#ExplorerPane QPushButton#FileTransfer:disabled {{ background: {p.surface2}; border: 1px solid {p.border}; color: {p.muted}; }}
#PaneTitle {{ font-weight: 700; color: {p.text}; margin-right: 4px; }}
QTabBar#FolderTabs {{ background: transparent; }}
QTabBar#FolderTabs::tab {{ background: transparent; color: {p.muted}; border: 1px solid transparent;
    border-radius: 9px; padding: 6px 4px 6px 9px; margin: 0 3px 0 0; min-width: 60px; max-width: 166px; }}
QTabBar#FolderTabs::tab:hover {{ background: {p.hover}; color: {p.text}; }}
QTabBar#FolderTabs::tab:selected {{ background: {p.accent_soft}; color: {p.text}; border-color: {p.border_strong}; font-weight: 600; }}
QTabBar#FolderTabs QToolButton {{ background: {p.surface}; border: none; border-radius: 6px; padding: 2px; }}
QToolButton#NewTab {{ background: transparent; border: none; border-radius: 7px; padding: 5px; }}
QToolButton#NewTab:hover {{ background: {p.hover}; }}
#ExplorerChrome {{ background: {p.surface}; border: none; }}
QToolButton#NavButton {{ background: transparent; border: none; border-radius: 7px; padding: 6px; }}
QToolButton#NavButton:hover {{ background: {p.hover}; }}
QToolButton#NavButton:disabled {{ background: transparent; }}
#Breadcrumb, #ExplorerPane #PaneSearch {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 9px; }}
#Breadcrumb {{ min-height: 30px; }}
#ExplorerPane #PaneSearch:focus {{ border-color: {p.accent}; }}
#Breadcrumb:hover {{ border-color: {p.border_strong}; }}
QToolButton#Crumb {{ background: transparent; border: none; border-radius: 6px; padding: 4px 7px; color: {p.text}; }}
QToolButton#Crumb:hover {{ background: {p.hover}; }}
QToolButton#CrumbChevron {{ background: transparent; border: none; border-radius: 5px; padding: 4px 2px; color: {p.muted}; }}
QToolButton#CrumbChevron:hover {{ background: {p.hover}; }}
QLineEdit#BreadcrumbEdit {{ background: transparent; border: none; padding: 4px 6px; }}
#CommandBar {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 10px; }}
#CommandBar QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 7px; padding: 5px 4px; }}
#CommandBar QToolButton:hover {{ background: {p.hover}; }}
#CommandBar QToolButton:pressed {{ background: {p.border}; }}
#CommandBar QToolButton:disabled {{ background: transparent; color: {p.subtle}; }}
#CommandBar QToolButton#CmdMenu {{ padding-right: 13px; }}
#CommandBar QToolButton#CmdMenu::menu-indicator {{ image: url({icons}/chevron-down-{p.name}.svg); width: 10px; height: 10px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 3px; }}
#CmdSep {{ background: {p.border}; margin: 0 4px; }}
#ExplorerPane QTreeView, #ExplorerPane QTableView, #ExplorerPane #IconView, #ExplorerPane QListWidget#QuickAccess,
#ExplorerPane QTreeWidget#SearchResults {{ background: {p.surface}; }}
#ExplorerPane QTreeView, #ExplorerPane QTableView {{ border: none; padding: 0; }}
#ExplorerPane QTreeView::item, #ExplorerPane QTableView::item {{ padding: 8px 5px; }}
#ExplorerPane QHeaderView::section {{ background: {p.surface}; padding: 8px 6px; color: {p.muted}; }}
#ExplorerPane QListWidget#QuickAccess {{ background: {p.surface2}; border: none; border-radius: 11px; padding: 4px; }}

/* ---------- terminal page status bar, find bar & header search ---------- */
#TerminalStatusBar {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 11px; }}
#TerminalStatusBar QLabel {{ color: {p.muted}; font-size: 8.5pt; }}
#TerminalStatusBar #TerminalState {{ font-weight: 600; }}
#TerminalStatusBar #TerminalState[state="connected"] {{ color: {p.success}; }}
#TerminalStatusBar #TerminalState[state="error"] {{ color: {p.danger}; }}
#TerminalStatusBar QLabel[role="mono"] {{ font-family: "Cascadia Mono", Consolas, monospace; }}
#TerminalStatusBar QLabel[role="badge"] {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 9px;
    padding: 1px 8px; color: {p.muted}; font-size: 8.5pt; }}
#TerminalFindBar {{ background: {p.surface2}; border: 1px solid {p.border_strong}; border-radius: 8px; }}
#TerminalFindBar QLineEdit {{ background: {p.surface}; border: none; padding: 3px 6px; }}
#TerminalFindBar QToolButton {{ background: transparent; border: none; padding: 2px 4px; }}
#TerminalSearch {{ background: {p.surface2}; }}
#TerminalTopBar QLineEdit#TerminalSearch {{ min-width: 120px; max-width: 240px; background: {p.surface};
    border-radius: 10px; padding: 7px 8px; }}

/* ---------- Remote Devices (glass cards: translucent surface + soft top highlight) ---------- */
#NavScroll, #NavScroll > QWidget > QWidget {{ background: transparent; }}
#NavSubButton {{ text-align: left; padding: 6px 12px 6px 40px; border: none; background: transparent; border-radius: 8px;
    color: {p.subtle}; font-size: 9pt; }}
#NavSubButton:hover {{ background: {p.hover}; color: {p.text}; }}
#NavSubButton:checked {{ color: {p.accent}; font-weight: 600; }}
#GlassCard {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {_soft(p.surface2, 0.92)}, stop:1 {_soft(p.surface, 0.78)});
    border: 1px solid {_soft(p.border_strong, 0.7)}; border-radius: 16px; }}
#GlassCard[hover="true"] {{ border-color: {_soft(p.accent, 0.55)}; }}
#GlassCard[active="true"] {{ border-color: {_soft(p.cyan, 0.6)}; }}
#GlassCard[dim="true"] {{ background: {_soft(p.surface, 0.55)}; }}
#DeviceIconTile {{ border-radius: 12px; background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {_soft(p.purple, 0.28)}, stop:1 {_soft(p.cyan, 0.20)}); }}
#Card[compact="true"] #StatValue {{ font-size: 16pt; }}
#DeviceOverview #Segment QPushButton {{ padding: 6px 11px; }}
#DeviceWorkspace > QPushButton {{ padding: 7px 10px; }}
#DeviceTabs::tab {{ padding: 8px 16px; margin-right: 5px; border: 1px solid transparent;
    background: transparent; border-radius: 10px; color: {p.muted}; }}
#DeviceTabs::tab:hover {{ background: {p.hover}; color: {p.text}; }}
#DeviceTabs::tab:selected {{ background: {p.accent_soft}; color: {p.accent}; border-color: {_soft(p.accent, 0.32)}; }}
#AndroidFilePane, #AndroidQueue {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 16px; }}
#AndroidFilePane #PaneTitle {{ font-size: 11pt; }}
#FileOrigin {{ background: {p.accent_soft}; border-radius: 11px; }}
#FileOrigin[device="true"] {{ background: {_soft(p.success, 0.14)}; }}
#AndroidFilePane QToolButton {{ padding: 5px; border-radius: 8px; }}
#AndroidFilePane QLineEdit {{ padding: 6px 9px; }}
#AndroidFileSplit::handle:horizontal {{ background: transparent; width: 12px; }}
#AndroidFileSplit::handle:horizontal:hover {{ background: {p.accent_soft}; border-radius: 6px; }}
#AndroidFileList {{ background: {p.surface}; border: none; }}
#AndroidFileList QHeaderView::section {{ background: {p.surface2}; border: none; padding: 7px 8px; }}
#AndroidFileList QHeaderView::section:first {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px; }}
#AndroidFileList QHeaderView::section:last {{ border-top-right-radius: 8px; border-bottom-right-radius: 8px; }}
#AndroidFileList::item {{ padding: 7px 6px; }}
#AndroidFileList::item:hover {{ background: {p.hover}; }}
#AndroidFileList::item:selected {{ background: {p.selection}; }}
#DownloadToPC {{ background: {_soft(p.success, 0.13)}; color: {p.text}; font-weight: 600;
    border: 1px solid {_soft(p.success, 0.38)}; }}
#DownloadToPC:hover {{ background: {_soft(p.success, 0.24)}; }}
#DownloadToPC:disabled {{ color: {p.subtle}; background: {p.surface}; border-color: {p.border}; }}
#AndroidQueue QPushButton {{ padding: 6px 8px; }}
#DeviceRow {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {p.surface2},stop:1 {p.surface});
    border: 1px solid {p.border_strong}; border-radius: 18px; }}
#DeviceRow[dim="true"] {{ background: {p.surface}; border-color: {p.border}; }}
#DeviceRow[active="true"] {{ border-color: {_soft(p.cyan, 0.52)}; }}
#DeviceRow[hover="true"] {{ border-color: {p.accent}; }}
#DeviceMetric {{ background: {_soft(p.window, 0.58)}; border-radius: 11px; }}
#DeviceMetric QProgressBar {{ background: {p.border}; border-radius: 2px; }}
#DeviceMetric QProgressBar::chunk {{ border-radius: 2px; }}
#DeviceName {{ font-size: 13pt; font-weight: 650; }}
#DeviceMeta {{ color: {p.muted}; font-size: 9pt; }}
#DeviceSerial {{ color: {p.subtle}; font-family: "Cascadia Mono", Consolas, monospace; font-size: 8.5pt; }}
#DeviceFact {{ color: {p.text}; font-size: 9.2pt; font-weight: 550; }}
#Segment {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; }}
#Segment QPushButton {{ background: transparent; border: none; border-radius: 8px; padding: 6px 14px; color: {p.muted}; font-weight: 500; }}
#Segment QPushButton:hover {{ color: {p.text}; }}
#Segment QPushButton:checked {{ background: {p.accent_soft}; color: {p.accent}; font-weight: 600; }}
#SetupBanner {{ background: {_soft(p.warning, 0.10)}; border: 1px solid {_soft(p.warning, 0.35)}; border-radius: 12px; }}
#ScreenToolbar {{ background: transparent; border: none; }}
#MirrorHoverLabel {{ background: {p.surface}; color: {p.text}; border: 1px solid {p.border_strong};
    border-radius: 10px; padding: 7px 12px; font-weight: 600; }}
#MirrorGroup {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {p.surface2},stop:1 {p.surface});
    border: 1px solid {p.border_strong}; border-radius: 19px; }}
#ToolbarButton {{ background: transparent; border: 1px solid transparent; border-radius: 13px; padding: 0; }}
#ToolbarButton[action="menu"] {{ background: {_soft(p.success, 0.14)}; }}
#ToolbarButton[action="home"] {{ background: {p.accent_soft}; }}
#ToolbarButton[active="true"] {{ background: {_soft(p.cyan, 0.15)}; border-color: {_soft(p.cyan, 0.4)}; }}
#ToolbarButton[action="record"][active="true"] {{ background: {p.danger_soft}; border-color: {p.danger}; }}
#ToolbarButton:hover {{ background: {p.hover}; border-color: {_soft(p.accent, 0.6)}; }}
#ToolbarButton:pressed {{ background: {p.selection}; }}
#BellButton {{ background: transparent; border: none; border-radius: 8px; padding: 4px 6px; color: {p.accent};
    font-weight: 700; }}
#BellButton:hover {{ background: {p.hover}; }}
#GroupHeader {{ color: {p.muted}; font-size: 8.5pt; font-weight: 700; letter-spacing: 0.6px; padding: 6px 2px 0 2px; }}
#BatchBar {{ background: {_soft(p.accent, 0.10)}; border: 1px solid {_soft(p.accent, 0.40)}; border-radius: 12px; }}
#SessionsBar {{ background: {_soft(p.cyan, 0.07)}; border: 1px solid {_soft(p.cyan, 0.30)}; border-radius: 12px; }}
#SessionChip {{ background: {_soft(p.surface2, 0.9)}; border: 1px solid {p.border}; border-radius: 10px; }}
#PaneHeader {{ background: transparent; }}
#PaneTitle {{ font-weight: 650; }}
#DropHint {{ border: 2px dashed {_soft(p.accent, 0.6)}; border-radius: 12px; background: {_soft(p.accent, 0.06)}; }}
QLabel[role="success"] {{ color: {p.success}; }}
QLabel[role="danger"] {{ color: {p.danger}; }}
QLabel[role="warning"] {{ color: {p.warning}; }}
#LogcatView {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 9pt; background: {p.surface}; }}
"""


def apply_theme(app: QApplication, name: str) -> Palette:
    global _current
    p = PALETTES.get(name, DARK)
    _current = p
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(p.window))
    pal.setColor(QPalette.WindowText, QColor(p.text))
    pal.setColor(QPalette.Base, QColor(p.surface))
    pal.setColor(QPalette.AlternateBase, QColor(p.surface2))
    pal.setColor(QPalette.Text, QColor(p.text))
    pal.setColor(QPalette.Button, QColor(p.surface2))
    pal.setColor(QPalette.ButtonText, QColor(p.text))
    pal.setColor(QPalette.Highlight, QColor(p.accent))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ToolTipBase, QColor(p.surface2))
    pal.setColor(QPalette.ToolTipText, QColor(p.text))
    pal.setColor(QPalette.PlaceholderText, QColor(p.subtle))
    pal.setColor(QPalette.Link, QColor(p.accent))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(p))
    return p
