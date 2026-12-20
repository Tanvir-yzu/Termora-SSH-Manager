"""Unified terminal: local CMD / PowerShell and remote SSH sessions in tabs with split panes.

Everything runs inside the application — one rendering layer (TerminalWidget), one session manager,
ConPTY for every process. See :mod:`app.terminal.session_manager` for the layering.
"""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QWidget,
)

from app.terminal.paste_guard import has_controls
from app.terminal.profiles import (
    LOCAL_TITLES,
    TerminalProfile,
    available_local_profiles,
)
from app.terminal.session_manager import TerminalSessionManager
from app.ui.components import icons
from app.ui.components.ai_assistant import AIAssistant
from app.ui.components.dashboard_widgets import Chip
from app.ui.components.snippets import SnippetPanel
from app.ui.components.terminal_pane import ElidedLabel, PaneArea, TerminalSession
from app.ui.components.terminal_start import TerminalStart
from app.ui.components.terminal_tabs import TerminalTabBar, session_icon
from app.ui.components.theme_picker import ThemePicker
from app.ui.components.widgets import (
    IconLabel,
    SearchEdit,
    StatusDot,
    button,
    confirm,
    fmt_duration,
    fmt_pct,
    label,
    repolish,
    tool_button,
)
from app.ui.pages.base import Page
from app.ui.themes import theme

log = logging.getLogger(__name__)

TerminalTab = TerminalSession   # backwards-compatible name

SHORTCUTS = {
    "new_tab": "Ctrl+Shift+T",
    "new_cmd": "Ctrl+Shift+1",
    "new_powershell": "Ctrl+Shift+2",
    "new_pwsh": "Ctrl+Shift+3",
    "split_auto": "Alt+Shift+D",
    "split_right": "Alt+Shift+=",
    "split_right_alt": "Alt+Shift++",
    "split_down": "Alt+Shift+-",
    "close_pane": "Ctrl+Shift+W",
    "restart": "Ctrl+Shift+R",
    "next_tab": "Ctrl+Tab",
    "prev_tab": "Ctrl+Shift+Tab",
    "focus_left": "Alt+Left",
    "focus_right": "Alt+Right",
    "focus_up": "Alt+Up",
    "focus_down": "Alt+Down",
}


class TerminalPage(Page):
    key = "terminal"
    title = "Terminal"

    def __init__(self, shell):
        super().__init__(shell)
        self.manager = TerminalSessionManager(self, engines=getattr(self.ctx, "terminal_engines", None))
        self._shut_down = False
        self.root.setContentsMargins(20, 16, 20, 12)
        self.root.setSpacing(12)
        # Sizes below 9 pt are unreadable (older versions allowed 6 pt): move them to the new default once.
        if int(self.ctx.settings.get("terminal_font_size") or 13) < 9:
            self.ctx.settings.set("terminal_font_size", 13)

        self.new_menu = QMenu(self)
        self.new_menu.aboutToShow.connect(self._fill_new_menu)
        self.btn_new = button("New terminal", "plus", "primary", tooltip="Choose a shell or SSH server")
        self.btn_new.setMenu(self.new_menu)
        self.btn_snippets = button("Snippets", "braces", tooltip="Show or hide the snippets panel (Ctrl+Shift+S)")
        self.btn_snippets.setCheckable(True)
        self.btn_ai = button("AI", "sparkles", tooltip="Show or hide the AI assistant for the active terminal "
                                                         "(Ctrl+Shift+A)")
        self.btn_ai.setCheckable(True)
        self.btn_themes = button("Themes", "palette", tooltip="Terminal colour themes")
        self.btn_themes.setCheckable(True)
        top = self.top = QWidget()
        top.setObjectName("TerminalTopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(2, 0, 0, 0)
        tl.setSpacing(8)
        title = QLabel("Terminal")
        title.setObjectName("TerminalTitle")
        self.brand = Chip("terminal", "accent", 36, 20)
        self.heading = title
        tl.addWidget(self.brand)
        tl.addWidget(title)
        self.search = SearchEdit("Search servers…")
        self.search.setObjectName("TerminalSearch")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Find a saved server or an open tab by name or address")
        self.search.textChanged.connect(self._search_sessions)
        self.search.returnPressed.connect(self._focus_current)
        tl.addStretch(1)
        tl.addWidget(self.search, 2)
        group = QFrame()
        group.setObjectName("TerminalTools")
        tools = QHBoxLayout(group)
        tools.setContentsMargins(3, 3, 3, 3)
        tools.setSpacing(2)
        self.panel_buttons = (self.btn_themes, self.btn_ai, self.btn_snippets)
        for b in self.panel_buttons:
            b.setAccessibleName(b.text())
            tools.addWidget(b)
        tl.addWidget(group)
        tl.addWidget(self.btn_new)
        self.root.addWidget(top)

        self.stack = QStackedWidget()
        self.tabs = QTabWidget()
        self.tabs.setObjectName("TerminalTabs")
        self.tab_bar = TerminalTabBar()
        self.tabs.setTabBar(self.tab_bar)
        self.tab_bar.rename_committed.connect(self.rename_tab)
        self.tab_bar.color_changed.connect(self._tab_color_changed)
        self.tab_bar.duplicate_requested.connect(self._duplicate_at)
        self.tab_bar.close_others_requested.connect(self.close_other_tabs)
        self.tabs.setTabsClosable(False)      # own close buttons: they fit the pill-shaped tabs
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tab_bar.setDrawBase(False)
        self.tab_bar.setExpanding(False)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(lambda _i: self._focus_current())
        self.tabs.installEventFilter(self)
        self._tool_mode = None

        self.empty = TerminalStart(self, SHORTCUTS)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.tabs)
        self.stack.currentChanged.connect(self._workspace_changed)

        # Right-hand side panel: Snippets and the AI assistant bound to the active pane.
        self.snippets = SnippetPanel(self.ctx, self.use_snippet)
        self.assistant = AIAssistant(self.ctx, self.current_tab, compact=True, open_settings=self._open_ai_settings)
        self.assistant.setObjectName("SnippetPanel")
        self.side = QTabWidget()
        self.side.setObjectName("SideTabs")
        self.side.setDocumentMode(True)
        self.side.addTab(self.snippets, "Snippets")
        self.side.addTab(self.assistant, "✦ AI")
        self.themes = ThemePicker(lambda: self.ctx.settings.get("terminal_color_scheme"), self.set_color_scheme)
        self.themes.setObjectName("SnippetPanel")
        self.side.addTab(self.themes, "Themes")
        self.side.tabBar().hide()  # The tools in the page header already select these panels.
        self.side.setMinimumWidth(300)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.stack)
        self.splitter.addWidget(self.side)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([1000, 380])
        self.root.addWidget(self.splitter, 1)
        self._build_status_bar()
        visible = bool(self.ctx.settings.get("terminal_snippets_visible"))
        self.side.setCurrentWidget({"ai": self.assistant, "themes": self.themes}.get(
            self.ctx.settings.get("terminal_side_tab"), self.snippets))
        self.side.setVisible(visible)
        self._sync_side_buttons()
        self.btn_snippets.clicked.connect(lambda: self._toggle_side(self.snippets))
        self.btn_ai.clicked.connect(lambda: self._toggle_side(self.assistant))
        self.btn_themes.clicked.connect(lambda: self._toggle_side(self.themes))
        self.side.currentChanged.connect(lambda _i: self._side_changed())
        self.ctx.bus.open_terminal.connect(self.open_server)
        self.ctx.bus.snapshot.connect(lambda *_a: self._update_status_bar())
        self.ctx.bus.monitoring_changed.connect(lambda *_a: self._update_status_bar())
        self._install_shortcuts()
        self._arrange_tools()


    # -- shortcuts --------------------------------------------------------------------------------------
    def _install_shortcuts(self) -> None:
        handlers = {
            "new_tab": self.duplicate_tab,
            "new_cmd": lambda: self.open_local("cmd"),
            "new_powershell": lambda: self.open_local("powershell"),
            "new_pwsh": lambda: self.open_local("pwsh"),
            "split_auto": lambda: self.split_active(None),
            "split_right": lambda: self.split_active(Qt.Horizontal),
            "split_right_alt": lambda: self.split_active(Qt.Horizontal),
            "split_down": lambda: self.split_active(Qt.Vertical),
            "close_pane": self.close_active_pane,
            "restart": lambda: self.current_tab() and self.current_tab().restart(),
            "next_tab": lambda: self._cycle_tab(1),
            "prev_tab": lambda: self._cycle_tab(-1),
            "focus_left": lambda: self._focus_dir("left"),
            "focus_right": lambda: self._focus_dir("right"),
            "focus_up": lambda: self._focus_dir("up"),
            "focus_down": lambda: self._focus_dir("down"),
        }
        self._shortcuts = []
        for name, seq in SHORTCUTS.items():
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(handlers[name])
            self._shortcuts.append(sc)

    def _cycle_tab(self, step: int) -> None:
        n = self.tabs.count()
        if n:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + step) % n)

    def _focus_dir(self, direction: str) -> None:
        area = self.current_area()
        if area:
            area.focus_neighbour(direction)

    # -- menu ---------------------------------------------------------------------------------------------
    def _fill_new_menu(self) -> None:
        m = self.new_menu
        m.clear()
        muted = theme.current().muted
        keys = {"cmd": SHORTCUTS["new_cmd"], "powershell": SHORTCUTS["new_powershell"], "pwsh": SHORTCUTS["new_pwsh"]}
        for prof in available_local_profiles():
            a = m.addAction(icons.icon("terminal", muted, 16), prof.title, lambda k=prof.kind: self.open_local(k))
            if prof.kind in keys:
                a.setShortcut(QKeySequence(keys[prof.kind]))
        m.addSeparator()
        servers = self.ctx.servers.list()
        if servers:
            sec = m.addAction("SSH")
            sec.setEnabled(False)
            for s in servers:
                m.addAction(icons.icon("server", muted, 16), f"SSH: {s.name}   ({s.target})",
                            lambda sid=s.id: self.open_server(sid))
        else:
            m.addAction(icons.icon("server", muted, 16), "Add a server for SSH…",
                        lambda: self.ctx.bus.navigate.emit("servers"))

    # -- snippets -------------------------------------------------------------------------------------
    def _toggle_side(self, panel: QWidget) -> None:
        """Header buttons: show the panel; clicking the button of the panel already shown hides it."""
        if not self.side.isHidden() and self.side.currentWidget() is panel:
            self.show_side(None)
        else:
            self.show_side(panel)

    def show_side(self, panel: QWidget | None) -> None:
        if panel is None:
            self.side.hide()
            self._focus_current()
        else:
            self.side.setCurrentWidget(panel)
            self.side.show()
            if panel is self.snippets:
                self.snippets.search.setFocus()
            elif panel is self.assistant:
                self.assistant.refresh_context()
                self.assistant.input.setFocus()
            else:
                self.themes.setFocus()
        self.ctx.settings.set("terminal_snippets_visible", not self.side.isHidden())
        self._sync_side_buttons()

    def _side_changed(self) -> None:
        cur = self.side.currentWidget()
        self.ctx.settings.set("terminal_side_tab", "ai" if cur is self.assistant else
                              "themes" if cur is self.themes else "snippets")
        self._sync_side_buttons()

    def _sync_side_buttons(self) -> None:
        shown = not self.side.isHidden()
        self.btn_snippets.setChecked(shown and self.side.currentWidget() is self.snippets)
        self.btn_ai.setChecked(shown and self.side.currentWidget() is self.assistant)
        self.btn_themes.setChecked(shown and self.side.currentWidget() is self.themes)

    # kept for older callers/tests
    def _toggle_snippets(self, on: bool) -> None:
        self.show_side(self.snippets if on else None)

    # -- AI -----------------------------------------------------------------------------------------------
    def ask_ai(self, mode: str, text: str, display: str | None = None, terminal_output: bool = True) -> None:
        """Open the terminal's AI panel and ask about ``text`` (only on an explicit user action). Text from here
        is treated as terminal output unless a caller says otherwise, so the privacy setting always applies."""
        if terminal_output and not self.ctx.settings.get("ai_include_terminal_context"):
            self.assistant.ask(mode, text, display=display, terminal_output=True)    # refuses with a message
            return
        self.show_side(self.assistant)
        self.assistant.ask(mode, text, display=display, terminal_output=terminal_output)

    def _open_ai_settings(self) -> None:
        self.ctx.bus.navigate.emit("settings")
        settings = self.shell.pages.get("settings")
        if settings is not None and hasattr(settings, "tabs"):
            settings.tabs.setCurrentWidget(settings.ai_panel)

    def use_snippet(self, command: str, execute: bool) -> bool:
        """Type ``command`` into the active pane (as a paste); ``execute`` presses Enter afterwards."""
        tab = self.current_tab()
        if tab is None or not tab.running:
            self.toast("Open a running terminal first, then pick a snippet.", "warning")
            return False
        if has_controls(command):
            self.toast("This snippet contains control characters (for example ESC or Ctrl keys) and was not "
                       "sent. Edit the snippet to remove them.", "error")
            return False
        view = tab.term.view
        view.paste_text(command.rstrip("\r\n"))
        if execute:
            view.send_input("\r")
        tab.term.setFocus()
        return True

    def new_snippet(self, command: str = "") -> None:
        self.show_side(self.snippets)
        self.snippets.new_snippet(command.strip("\n"))

    # -- opening ----------------------------------------------------------------------------------------
    def open_server(self, server_id: int) -> TerminalSession | None:
        if not self.ctx.servers.get(server_id):
            return None
        return self.open_profile(TerminalProfile("ssh", server_id))

    def open_local(self, kind: str, cwd: str = "") -> TerminalSession | None:
        if kind not in LOCAL_TITLES:
            return None
        if not any(p.kind == kind for p in available_local_profiles()):
            self.toast(f"{LOCAL_TITLES[kind]} is not installed on this computer.", "warning")
            return None
        return self.open_profile(TerminalProfile(kind, title=LOCAL_TITLES[kind], cwd=cwd))

    def open_android(self, serial: str, name: str = "") -> TerminalSession:
        """An ``adb shell`` tab for an Android device (labelled "Android: …", phone icon)."""
        return self.open_profile(TerminalProfile("adb", title=name or serial, serial=serial))

    def open_profile(self, profile: TerminalProfile) -> TerminalSession:
        self.ctx.bus.navigate.emit(self.key)
        session = TerminalSession(self, profile)
        self.add_session_tab(session)
        session.connect_session()
        return session

    def duplicate_tab(self) -> None:
        cur = self.current_tab()
        if cur is not None:
            self.open_profile(cur.profile)
        else:
            self.open_local(self.ctx.settings.get("terminal_default_profile") or "powershell")

    def add_session_tab(self, session: TerminalSession) -> PaneArea:
        area = PaneArea(session)
        area.setObjectName("PaneArea")
        area.setAttribute(Qt.WA_StyledBackground, True)
        session.split_requested.connect(self.split_pane)
        session.close_requested.connect(self.close_pane)
        session.term.view.size_changed.connect(self._show_grid_size)
        area.changed.connect(self._update_tab)
        area.emptied.connect(self._remove_area)
        idx = self.tabs.addTab(area, session.title)
        close = tool_button("x", "Close tab (middle-click also works)",
                            lambda: self.close_tab(self.tabs.indexOf(area)))
        close.setObjectName("TabClose")
        close.setFixedSize(30, 24)
        self.tab_bar.setTabButton(idx, QTabBar.RightSide, close)
        self.tabs.setCurrentIndex(idx)
        self.stack.setCurrentWidget(self.tabs)
        self._update_tab(area)
        return area

    # -- tab names and colours ---------------------------------------------------------------------------
    def rename_tab(self, index: int, name: str) -> None:
        """Give a tab its own name ("" restores the automatic name, e.g. "SSH: bd")."""
        area = self.tabs.widget(index)
        if isinstance(area, PaneArea):
            area.custom_title = name.strip()[:60]
            self._update_tab(area)

    def set_tab_color(self, index: int, color: str) -> None:
        self.tab_bar.set_tab_color(index, color)
        self._tab_color_changed(index, color)

    def _tab_color_changed(self, index: int, color: str) -> None:
        area = self.tabs.widget(index)
        if isinstance(area, PaneArea):
            area.color = color

    def _duplicate_at(self, index: int) -> None:
        area = self.tabs.widget(index)
        if isinstance(area, PaneArea):
            new = self.open_profile(area.active.profile)
            new_index = self.tabs.indexOf(self._area_of(new))
            if getattr(area, "color", ""):
                self.set_tab_color(new_index, area.color)

    def close_other_tabs(self, keep_index: int) -> None:
        keep = self.tabs.widget(keep_index)
        others = [self.tabs.widget(i) for i in range(self.tabs.count()) if i != keep_index]
        running = sum(1 for a in others if isinstance(a, PaneArea) for p in a.sessions() if p.running)
        if running and self.ctx.settings.get("confirm_on_close_sessions") and not confirm(
                self, "Close other tabs", f"Close {len(others)} other tab(s)? {running} running process(es) will be "
                "terminated.", "Close", danger=True):
            return
        for area in others:
            if isinstance(area, PaneArea):
                for p in area.sessions():
                    p.shutdown()
                self.tabs.removeTab(self.tabs.indexOf(area))
                area.deleteLater()
        self.tabs.setCurrentWidget(keep)
        self.sessions_changed()

    # -- panes ------------------------------------------------------------------------------------------
    def _area_of(self, pane: TerminalSession) -> PaneArea | None:
        w = pane.parentWidget()
        while w is not None and not isinstance(w, PaneArea):
            w = w.parentWidget()
        return w

    def split_active(self, orientation) -> None:
        cur = self.current_tab()
        if cur is None:
            return
        if orientation is None:   # auto: split along the longer side
            orientation = Qt.Horizontal if cur.width() >= cur.height() * 1.6 else Qt.Vertical
        self.split_pane(cur, orientation)

    def split_pane(self, pane: TerminalSession, orientation) -> TerminalSession | None:
        area = self._area_of(pane)
        if area is None:
            return None
        if pane.is_ssh and not self.ctx.servers.get(pane.profile.server_id):
            self.toast("This server no longer exists.", "warning")
            return None
        new = TerminalSession(self, pane.profile)
        new.split_requested.connect(self.split_pane)
        new.close_requested.connect(self.close_pane)
        new.term.view.size_changed.connect(self._show_grid_size)
        area.split(pane, orientation, new)
        new.connect_session()
        new.term.setFocus()
        return new

    def close_active_pane(self) -> None:
        cur = self.current_tab()
        if cur is not None:
            self.close_pane(cur)

    def close_pane(self, pane: TerminalSession, ask: bool = True) -> None:
        area = self._area_of(pane)
        if ask and pane.running and self.ctx.settings.get("confirm_on_close_sessions"):
            what = f"the session to <b>{pane.server.name}</b>" if pane.is_ssh else f"this <b>{pane.title}</b>"
            if not confirm(self, "Close pane", f"Close {what}? The running process will be terminated.",
                           "Close", danger=True):
                return
        pane.shutdown()
        if area is not None:
            area.remove(pane)
        pane.deleteLater()
        self.sessions_changed()

    def _remove_area(self, area: PaneArea) -> None:
        i = self.tabs.indexOf(area)
        if i >= 0:
            self.tabs.removeTab(i)
        area.deleteLater()
        if self.tabs.count() == 0:
            self.stack.setCurrentWidget(self.empty)
        self.sessions_changed()

    def close_tab(self, index: int) -> None:
        area = self.tabs.widget(index)
        if not isinstance(area, PaneArea):
            return
        panes = area.sessions()
        running = [p for p in panes if p.running]
        if running and self.ctx.settings.get("confirm_on_close_sessions"):
            text = (f"Close <b>{running[0].title}</b>? The running process will be terminated."
                    if len(panes) == 1 else
                    f"Close this tab and its {len(panes)} panes? {len(running)} running process(es) will be terminated.")
            if not confirm(self, "Close tab", text, "Close", danger=True):
                return
        for p in panes:
            p.shutdown()
        self.tabs.removeTab(index)
        area.deleteLater()
        if self.tabs.count() == 0:
            self.stack.setCurrentWidget(self.empty)
        self.sessions_changed()

    def _update_tab(self, area: PaneArea) -> None:
        if area is self.current_area():
            self.assistant.refresh_context()
        i = self.tabs.indexOf(area)
        if i < 0:
            return
        tab = area.active
        state = {"connected": "online", "connecting": "connecting", "error": "offline"}.get(tab.state, "unknown")
        self.tabs.setTabIcon(i, session_icon(tab.profile.kind, state))
        n = len(area.sessions())
        name = getattr(area, "custom_title", "") or tab.title
        self.tabs.setTabText(i, name + (f"  ⧉{n}" if n > 1 else ""))
        screen_title = tab.term.view.screen.title.strip() if hasattr(tab.term.view.screen, "title") else ""
        if tab.is_ssh and tab.server:
            detail = tab.server.target
        elif tab.profile.kind == "adb":
            detail = f"Android device {tab.profile.serial} (adb shell)"
        else:
            detail = "Local terminal"
        tip = f"{detail}\n{screen_title}" if screen_title else detail
        self.tabs.setTabToolTip(i, tip + "\nDouble-click to rename · right-click for colour")
        self._update_status_bar()

    # -- queries ------------------------------------------------------------------------------------------
    def current_area(self) -> PaneArea | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, PaneArea) else None

    def current_tab(self) -> TerminalSession | None:
        """The focused pane of the current tab."""
        area = self.current_area()
        return area.active if area else None

    def _focus_current(self) -> None:
        self.assistant.refresh_context()
        self._update_status_bar()
        cur = self.current_tab()
        if cur is not None:
            cur.term.setFocus()

    def tabs_list(self) -> list[TerminalSession]:
        """Every terminal pane, in tab order."""
        out: list[TerminalSession] = []
        for i in range(self.tabs.count()):
            area = self.tabs.widget(i)
            if isinstance(area, PaneArea):
                out.extend(area.sessions())
        return out

    def active_count(self) -> int:
        return sum(1 for t in self.tabs_list() if t.running)

    def sessions_changed(self) -> None:
        n = self.active_count()
        self.ctx.bus.sessions_changed.emit(n)
        self._update_status_bar()

    def eventFilter(self, obj, event):
        if obj is self.tabs and event.type() == QEvent.Resize:
            self._arrange_tools()
        return super().eventFilter(obj, event)

    def _arrange_tools(self):
        """Use the space next to the tabs, keeping the whole toolbar above very narrow panes."""
        width = self.tabs.width()
        dock = self.tabs.count() > 0 and width >= 670
        compact = dock and width < 950
        if self._tool_mode == (dock, compact):
            return
        self._tool_mode = dock, compact
        self.brand.setVisible(not dock)
        self.heading.setVisible(not dock)
        for b in self.panel_buttons:
            b.setText("" if compact else b.accessibleName())
        # Changing the text also clears the shortcut assigned to a Qt button.
        self.btn_snippets.setShortcut("Ctrl+Shift+S")
        self.btn_ai.setShortcut("Ctrl+Shift+A")
        self.top.layout().setContentsMargins(8 if dock else 2, 0, 0, 10 if dock else 0)
        if dock and self.tabs.cornerWidget() is not self.top:
            self.tabs.setCornerWidget(self.top)
        elif not dock and self.tabs.cornerWidget() is self.top:
            self.tabs.setCornerWidget(None)
            self.root.insertWidget(0, self.top)
        self.top.show()
        self.top.updateGeometry()

    def _workspace_changed(self):
        launching = self.stack.currentWidget() is self.empty
        self._arrange_tools()
        self.search.clear()
        self.search.setPlaceholderText("Search servers…" if launching else "Find tab…")
        if launching:
            self.empty.refresh()
        self._update_status_bar()

    def _search_sessions(self, text: str) -> None:
        """Filter saved servers on launch, or jump to a matching session."""
        if not self.tabs.count():
            self.empty.filter_servers(text)
            return
        text = text.strip().casefold()
        if not text:
            return
        for i in range(self.tabs.count()):
            area = self.tabs.widget(i)
            if not isinstance(area, PaneArea):
                continue
            tab = area.active
            target = tab.server.target if tab.is_ssh and tab.server else ""
            if text in f"{self.tabs.tabText(i)} {tab.title} {target}".casefold():
                editing = self.search.hasFocus()
                self.tabs.setCurrentIndex(i)
                if editing:
                    self.search.setFocus()
                return

    def _build_status_bar(self) -> None:
        bar = self.status_bar = QFrame()
        bar.setObjectName("TerminalStatusBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 5, 12, 5)
        lay.setSpacing(12)
        self.sb_dot = StatusDot("unknown", 9)
        self.sb_server = ElidedLabel("", "mono")
        self.sb_server.setTextFormat(Qt.PlainText)
        self.sb_state = label("", "muted")
        self.sb_state.setObjectName("TerminalState")
        self.sb_cpu = label("", "muted")
        self.sb_mem = label("", "muted")
        self.sb_disk = label("", "muted")
        self.sb_size = label("", "mono")
        self.sb_size.setToolTip("Columns × rows in the focused pane")
        self.sb_clock = label("", "mono")
        self.sb_clock.setToolTip("Time connected in the focused pane")
        self.sb_clock_icon = IconLabel("clock", "muted", 14)
        self.sb_engine = label("", "badge")
        lay.addWidget(self.sb_dot)
        lay.addWidget(self.sb_state)
        lay.addWidget(self.sb_server, 1)
        lay.addWidget(self.sb_cpu)
        lay.addWidget(self.sb_mem)
        lay.addWidget(self.sb_disk)
        lay.addWidget(self.sb_clock_icon)
        lay.addWidget(self.sb_clock)
        lay.addWidget(IconLabel("grid", "muted", 14))
        lay.addWidget(self.sb_size)
        lay.addWidget(self.sb_engine)
        self._clock = QTimer(self, interval=1000, timeout=self._show_duration)
        self.root.addWidget(bar)
        self._update_status_bar()

    def _show_duration(self):
        cur = self.current_tab()
        since = cur.connected_since if cur else None
        self.sb_clock_icon.setVisible(since is not None)
        self.sb_clock.setVisible(since is not None)
        if since is not None:
            self.sb_clock.setText(fmt_duration(time.monotonic() - since))

    def _show_grid_size(self):
        cur = self.current_tab()
        if cur is not None:
            cols, rows = cur.term.view.grid_size
            self.sb_size.setText(f"{cols} × {rows}")

    def _update_status_bar(self) -> None:
        """Live metrics come from the existing monitoring API; they show real data when the server
        is monitored (or has a recent persisted snapshot) and "—" otherwise — never fake values."""
        if getattr(self, "_shut_down", False):
            return
        cur = self.current_tab()
        self.status_bar.setVisible(cur is not None)
        self._show_duration()
        timing = self.isVisible() and cur is not None and cur.connected_since is not None
        if timing and not self._clock.isActive():
            self._clock.start()
        elif not timing:
            self._clock.stop()
        if cur is None:
            return
        self.sb_engine.setText(cur.engine_label.text())
        self.sb_engine.setToolTip(cur.engine_label.toolTip())
        self.sb_engine.setVisible(cur.engine_label.isHidden())
        if self.sb_state.property("state") != cur.state:
            self.sb_state.setProperty("state", cur.state)
            repolish(self.sb_state)
        self._show_grid_size()
        if cur.is_ssh and cur.server:
            s = cur.server
            state = {"connected": "online", "connecting": "connecting",
                     "error": "offline"}.get(cur.state, "unknown")
            self.sb_dot.set_state(state)
            self.sb_server.setText(f"{s.name} · {s.username}@{s.host}")
            self.sb_state.setText({"connecting": "Connecting…", "connected": "Connected",
                                   "disconnected": "Disconnected", "error": "Error",
                                   "idle": ""}.get(cur.state, cur.state))
            try:
                snap = self.shell.monitors.last.get(s.id) or self.ctx.monitoring_repo.latest(s.id)
            except Exception:  # noqa: BLE001 - the database may already be closed during shutdown
                snap = None
            if snap and snap.ssh_ok:
                self.sb_cpu.setText(f"CPU {fmt_pct(snap.cpu_percent)}")
                self.sb_mem.setText(f"RAM {fmt_pct(snap.mem_percent)}")
                self.sb_disk.setText(f"Disk {fmt_pct(snap.disk_percent)}")
            else:
                self.sb_cpu.setText("CPU —")
                self.sb_mem.setText("RAM —")
                self.sb_disk.setText("Disk —")
        else:
            self.sb_dot.set_state(cur.state)
            self.sb_server.setText(cur.title if cur.is_adb else "Local session")
            self.sb_state.setText({"connecting": "Starting…", "connected": "Running", "disconnected": "Exited",
                                   "error": "Error", "idle": "Ready"}.get(cur.state, cur.state))
            self.sb_cpu.setText("")
            self.sb_mem.setText("")
            self.sb_disk.setText("")

    # -- page hooks -------------------------------------------------------------------------------------
    def on_show(self) -> None:
        self._focus_current()

    def hideEvent(self, event):
        self._clock.stop()
        super().hideEvent(event)

    def on_theme_changed(self) -> None:
        scheme = self.color_scheme()
        self.snippets.on_theme_changed()
        self.assistant.on_theme_changed()
        for t in self.tabs_list():
            t.term.view.set_scheme(scheme)
        for index in range(self.tabs.count()):
            self._update_tab(self.tabs.widget(index))

    def color_scheme(self) -> str:
        from app.terminal.color_schemes import resolve
        return resolve(self.ctx.settings.get("terminal_color_scheme"), self.ctx.settings.get("theme"))

    def set_color_scheme(self, scheme_id: str) -> None:
        """Apply a terminal colour scheme ("auto" or an id) to every open pane and remember it."""
        self.ctx.settings.set("terminal_color_scheme", scheme_id)
        self.ctx.bus.settings_changed.emit("terminal_color_scheme")
        scheme = self.color_scheme()
        for t in self.tabs_list():
            t.term.view.set_scheme(scheme)
        self.themes.refresh()

    def apply_terminal_settings(self) -> None:
        s = self.ctx.settings
        for t in self.tabs_list():
            t.term.view.set_scheme(self.color_scheme())
            t.term.view.set_font(s.get("terminal_font_family"), int(s.get("terminal_font_size")))
            t.term.view.copy_on_select = bool(s.get("terminal_copy_on_select"))
            t.term.view.suggestions_enabled = bool(s.get("terminal_suggestions"))

    def shutdown(self) -> None:
        self._shut_down = True
        self._clock.stop()
        self.assistant.shutdown()
        for t in self.tabs_list():
            try:
                t.shutdown()
            except Exception as e:  # noqa: BLE001 - keep cleaning up
                log.debug("Pane shutdown failed: %s", e)
        self.manager.shutdown_all()
