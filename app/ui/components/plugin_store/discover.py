"""Discover (catalog browsing) and plugin details."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import config
from app.plugins import manifest as mf
from app.services.plugin_store import catalog_schema as cs
from app.ui.components.plugin_store.common import (
    CardGrid,
    IconTile,
    ImageLoader,
    clear_layout,
    fmt_size,
    permission_detail_lines,
    permission_sentence,
    safe_link,
    trust_badges,
)
from app.ui.components.skeleton import SkeletonCard
from app.ui.components.widgets import EmptyState, SearchEdit, button, hbox, label

FILTERS = [("all", "All"), ("featured", "Featured"), ("official", "Official"), ("community", "Community"),
           ("recent", "Recently updated")]


def item_action(item) -> tuple[str, str | None, bool]:
    """(button text, variant, enabled) for a catalog item."""
    e = item.entry
    if e.blocked:
        return "Blocked", "danger", False
    if item.installed and item.update_available and not item.replace_block:
        return "Update", "primary", True
    if item.installed:
        return "Installed", None, True
    if not item.installable:
        return "Details", None, True
    return "Install", "primary", True


class PluginCard(QFrame):
    clicked = Signal(object)
    action = Signal(object)

    def __init__(self, item, images: ImageLoader):
        super().__init__()
        self.item = item
        e = item.entry
        self.setObjectName("GlassCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(200)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        tile = IconTile(e.name, 46)
        images.load(e.icon, tile.set_image)
        top.addWidget(tile, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        name = QLabel(e.name)
        name.setObjectName("DeviceName")
        col.addWidget(name)
        col.addWidget(label(f"{e.publisher_name} · v{e.version}", "muted"))
        badges = QHBoxLayout()
        badges.setSpacing(4)
        for b in trust_badges(e):
            badges.addWidget(b)
        badges.addStretch(1)
        col.addLayout(badges)
        top.addLayout(col, 1)
        v.addLayout(top)
        desc = label(e.description, "muted", wrap=True)
        desc.setMaximumHeight(desc.fontMetrics().lineSpacing() * 3 + 4)
        v.addWidget(desc)
        v.addStretch(1)
        bottom = QHBoxLayout()
        bottom.addWidget(label(e.category.capitalize(), "badge"))
        if item.installed:
            bottom.addWidget(label(f"Installed {item.installed.version}", "badge-success"))
        bottom.addStretch(1)
        text, variant, enabled = item_action(item)
        self.btn = button(text, "download" if text in ("Install", "Update") else None, variant)
        self.btn.setEnabled(enabled)
        reason = item.policy_block or item.replace_block or "; ".join(item.compat_problems)
        if reason:
            self.btn.setToolTip(reason)
        self.btn.clicked.connect(lambda: self.action.emit(self.item))
        bottom.addWidget(self.btn)
        v.addLayout(bottom)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self.item)
        super().mouseReleaseEvent(e)

    def enterEvent(self, e) -> None:
        self.setProperty("hover", True)
        self.style().polish(self)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.setProperty("hover", False)
        self.style().polish(self)
        super().leaveEvent(e)


class DiscoverView(QWidget):
    open_details = Signal(object)
    install = Signal(object)
    retry = Signal()

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.images = ImageLoader(store, self)
        self.items: list = []
        self.filter = "all"
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = SearchEdit("Search plugins, publishers, tags…")
        self.search.textChanged.connect(self.apply)
        bar.addWidget(self.search, 2)
        seg = QFrame()
        seg.setObjectName("Segment")
        sg = QHBoxLayout(seg)
        sg.setContentsMargins(3, 3, 3, 3)
        sg.setSpacing(2)
        self.group = QButtonGroup(self)
        for key, text in FILTERS:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            self.group.addButton(b)
            sg.addWidget(b)
        bar.addWidget(seg)
        self.category = QComboBox()
        self.category.addItem("All categories", "")
        for c in cs.CATEGORIES:
            self.category.addItem(c.capitalize(), c)
        self.category.currentIndexChanged.connect(self.apply)
        bar.addWidget(self.category)
        v.addLayout(bar)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        # loading skeletons
        sk = QWidget()
        skl = CardGrid(320)
        skl.set_cards([SkeletonCard() for _ in range(6)])
        sv = QVBoxLayout(sk)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.addWidget(skl)
        sv.addStretch(1)
        self.stack.addWidget(sk)
        # results
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 6, 0)
        self.grid = CardGrid(320)
        bv.addWidget(self.grid)
        bv.addStretch(1)
        scroll.setWidget(body)
        self.stack.addWidget(scroll)
        # empty / error
        self.empty_host = QWidget()
        self.empty_lay = QVBoxLayout(self.empty_host)
        self.stack.addWidget(self.empty_host)

    def _set_filter(self, key: str) -> None:
        self.filter = key
        self.apply()

    def show_loading(self) -> None:
        self.stack.setCurrentIndex(0)

    def show_error(self, title: str, text: str) -> None:
        clear_layout(self.empty_lay)
        self.empty_lay.addWidget(EmptyState("wifi-off", title, text,
                                            button("Retry", "refresh", "primary", on_click=self.retry.emit)))
        self.stack.setCurrentWidget(self.empty_host)

    def set_items(self, items: list) -> None:
        self.items = items
        self.apply()

    def visible_items(self) -> list:
        q = self.search.text().strip().lower()
        cat = self.category.currentData()
        show_unreviewed = bool(self.store.ctx.settings.get("plugin_store_show_unreviewed", True))
        out = []
        for it in self.items:
            e = it.entry
            if q and not all(w in e.search_text() for w in q.split()):
                continue
            if cat and e.category != cat:
                continue
            if not show_unreviewed and not e.reviewed and not it.installed:
                continue
            if self.filter == "featured" and not e.featured:
                continue
            if self.filter in ("official", "community") and e.channel != self.filter:
                continue
            out.append(it)
        if self.filter == "recent":
            out = sorted(out, key=lambda i: i.entry.updated_at, reverse=True)[:24]
        else:
            out.sort(key=lambda i: (i.entry.blocked, not i.entry.featured, not i.entry.official,
                                    i.entry.name.lower()))
        return out

    def apply(self) -> None:
        items = self.visible_items()
        if not items:
            clear_layout(self.empty_lay)
            if not self.items:
                self.empty_lay.addWidget(EmptyState("package", "No plugins yet",
                                                    "The registry has no plugins for Termora yet. Publish the first "
                                                    "one from the Developer tab."))
            else:
                self.empty_lay.addWidget(EmptyState("search", "No matching plugins",
                                                    "Try other words or another filter."))
            self.stack.setCurrentWidget(self.empty_host)
            return
        cards = []
        for it in items:
            c = PluginCard(it, self.images)
            c.clicked.connect(self.open_details.emit)
            c.action.connect(self._card_action)
            cards.append(c)
        self.grid.set_cards(cards)
        self.stack.setCurrentIndex(1)

    def _card_action(self, item) -> None:
        text, _v, _en = item_action(item)
        if text in ("Install", "Update"):
            self.install.emit(item)
        else:
            self.open_details.emit(item)


class DetailsView(QWidget):
    back = Signal()
    install = Signal(object)
    manage = Signal(str)

    def __init__(self, store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.images = ImageLoader(store, self)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addLayout(hbox(button("Back", "arrow-left", "ghost", on_click=self.back.emit), None))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self.body = QWidget()
        self.body.setObjectName("ScrollContent")
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(0, 0, 8, 0)
        self.lay.setSpacing(14)
        scroll.setWidget(self.body)
        v.addWidget(scroll, 1)

    def show_item(self, item) -> None:
        clear_layout(self.lay)
        e = item.entry
        head = QFrame()
        head.setObjectName("GlassCard")
        hv = QHBoxLayout(head)
        hv.setContentsMargins(20, 18, 20, 18)
        hv.setSpacing(16)
        tile = IconTile(e.name, 72)
        self.images.load(e.icon, tile.set_image)
        hv.addWidget(tile, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        t = label(e.name, "h1")
        col.addWidget(t)
        pub = label(f"by {escape(e.publisher_name)} · {safe_link(e.repository, e.repo_owner + '/' + e.repo_name)}",
                    "muted")
        pub.setTextFormat(Qt.RichText)
        pub.setOpenExternalLinks(True)
        col.addWidget(pub)
        badges = QHBoxLayout()
        for b in trust_badges(e):
            badges.addWidget(b)
        badges.addWidget(label(e.category.capitalize(), "badge"))
        badges.addStretch(1)
        col.addLayout(badges)
        col.addWidget(label(e.description, wrap=True))
        hv.addLayout(col, 1)
        actions = QVBoxLayout()
        text, variant, enabled = item_action(item)
        if text == "Details":
            text, variant, enabled = "Install", "primary", False
        if text == "Installed":
            btn = button("Reinstall", "refresh", on_click=lambda: self.install.emit(item))
            actions.addWidget(button("Manage", "settings", "primary", on_click=lambda: self.manage.emit(e.id)))
            prov = item.provenance
            btn.setEnabled(prov is not None and prov.version == e.version)
            btn.setToolTip("" if btn.isEnabled() else "Only plugins installed from the store, at the catalog version")
        else:
            btn = button(text, "download", variant, on_click=lambda: self.install.emit(item))
            btn.setEnabled(enabled)
        actions.addWidget(btn)
        actions.addStretch(1)
        hv.addLayout(actions)
        self.lay.addWidget(head)

        blockers = ([e.status_message or "Blocked by the registry."] if e.blocked else []) + \
            ([item.policy_block] if item.policy_block else []) + ([item.replace_block] if item.replace_block else []) + \
            [f"This plugin {p}." for p in item.compat_problems]
        if e.deprecated:
            blockers.append(f"Deprecated: {e.status_message or 'no longer maintained'}.")
        if not e.reviewed:
            blockers.append("Unreviewed: nobody has checked this plugin's code. Install it only if you trust "
                            f"{e.publisher_name}.")
        for b in blockers:
            self.lay.addWidget(label("⚠ " + b, "warning", wrap=True))

        grid = QHBoxLayout()
        grid.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        left.addWidget(self._card("Release notes", label(e.changelog or "No release notes.", wrap=True,
                                                         selectable=True)))
        perms = QWidget()
        pv = QVBoxLayout(perms)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(6)
        if not e.permissions:
            pv.addWidget(label("No permissions requested.", "subtle"))
        sandbox_on = self.store.sandbox_active()
        for perm in e.permissions:
            row = QHBoxLayout()
            row.addWidget(label(permission_sentence(e.name, perm), wrap=True), 1)
            if perm in mf.SENSITIVE_PERMISSIONS:
                row.addWidget(label("Sensitive", "badge-danger"))
            pv.addLayout(row)
            for line in permission_detail_lines(perm, e.permission_details, sandbox_on):
                d = label(line, "subtle", wrap=True)
                d.setIndent(14)
                pv.addWidget(d)
        left.addWidget(self._card("Required permissions", perms))
        if e.screenshots:
            shots = QWidget()
            sh = QHBoxLayout(shots)
            sh.setContentsMargins(0, 0, 0, 0)
            for url in e.screenshots[:4]:
                img = QLabel()
                img.setFixedSize(220, 138)
                img.setObjectName("CardFlat")
                img.setAlignment(Qt.AlignCenter)
                img.setText("…")

                def set_img(data: bytes, w=img) -> None:
                    from PySide6.QtGui import QPixmap
                    px = QPixmap()
                    if px.loadFromData(data):
                        w.setPixmap(px.scaled(w.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.images.load(url, set_img)
                sh.addWidget(img)
            sh.addStretch(1)
            left.addWidget(self._card("Screenshots", shots))
        left.addStretch(1)
        facts = [("Version", e.version), ("Installed", item.installed_version or "—"),
                 ("Publisher", f"{e.publisher_name} (@{e.publisher_github})"), ("Author", e.author),
                 ("License", e.license), ("Release", f"{e.release_tag} · {e.asset_name}"
                                                     + (f" · {fmt_size(e.size)}" if e.size else "")),
                 ("SHA-256", e.sha256[:16] + "…"), ("Updated", e.updated_at or "—"),
                 ("Plugin API", str(e.api_version)), ("Min. Termora", e.min_termora_version),
                 ("Platforms", ", ".join(p.capitalize() for p in e.platforms)),
                 ("Plugin ID", e.id)]
        if e.dependencies:
            facts.append(("Depends on", ", ".join(f"{d['id']} ≥ {d['min_version']}" for d in e.dependencies)))
        right.addWidget(self._card("Information", self._facts(facts)))
        compat = cs.compatibility_problems(e, config.APP_VERSION, cs.current_platform())
        right.addWidget(self._card("Compatibility", label(
            "✓ Compatible with this Termora " + config.APP_VERSION if not compat else "✗ " + "; ".join(compat),
            "success" if not compat else "danger", wrap=True)))
        verification = {
            ("official", "reviewed"): "Official plugin, published by Termora maintainers from an approved repository.",
            ("community", "reviewed"): "Community plugin. A registry maintainer reviewed the code of this version.",
            ("community", "unreviewed"): "Community plugin. Not reviewed: install only if you trust the publisher.",
        }.get((e.channel, e.verification), e.verification)
        right.addWidget(self._card("Verification", label(
            verification + " Automated checks (schema, SHA-256, package structure) are not a security review.",
            "subtle", wrap=True)))
        cap = self.store.sandbox()
        right.addWidget(self._card("Sandbox", label(cap.summary + ".\n" + "\n".join(cap.details), "subtle",
                                                    wrap=True)))
        right.addStretch(1)
        grid.addLayout(left, 3)
        grid.addLayout(right, 2)
        self.lay.addLayout(grid)
        self.lay.addStretch(1)

    @staticmethod
    def _card(title: str, content: QWidget) -> QFrame:
        f = QFrame()
        f.setObjectName("GlassCard")
        v = QVBoxLayout(f)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(8)
        v.addWidget(label(title, "h3"))
        v.addWidget(content)
        return f

    @staticmethod
    def _facts(rows: list[tuple[str, str]]) -> QWidget:
        from PySide6.QtWidgets import QFormLayout
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(5)
        for k, val in rows:
            f.addRow(label(k, "muted"), label(val, wrap=True, selectable=True))
        return w
