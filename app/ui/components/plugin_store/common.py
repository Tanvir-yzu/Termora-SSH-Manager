"""Shared Plugin Store widgets: trust badges, icon tiles, the image loader, a responsive card grid, and the
plain-language permission texts used by the review dialogs."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import QGridLayout, QLabel, QLayout, QWidget

from app.plugins import manifest as mf
from app.plugins import sandbox as sb
from app.ui.components.widgets import label
from app.ui.themes import theme
from app.workers.tasks import run_task

# "{name} wants permission to …" — what the review dialog says for each permission.
PERMISSION_SENTENCES = {
    "read_servers": "see your saved servers (name, host, port, user name and group; never passwords or keys)",
    "execute_command": "execute commands on selected servers (Termora shows you every command and the servers "
                       "first)",
    "read_terminal_output": "see the commands you type in terminals",
    "read_terminal_screen": "see everything shown in terminals you choose to share, live",
    "send_terminal_input": "type into terminals you approve",
    "open_public_tunnel": "put something it serves on the internet through your tunnel program (you confirm each "
                          "time)",
    "access_sftp": "list files on your servers through SFTP",
    "access_network": "connect to the internet or your network",
    "access_filesystem": "use these folders on this computer",
    "show_notifications": "show notifications in Termora",
    "register_menu": "add menu items and commands",
    "register_sidebar": "add a panel to the sidebar",
    "register_settings": "add a settings page",
}
LOW_RISK = {"show_notifications", "register_menu", "register_sidebar", "register_settings"}


def permission_sentence(name: str, perm: str) -> str:
    return f"{name} wants permission to {PERMISSION_SENTENCES.get(perm, mf.PERMISSIONS.get(perm, perm))}."


def permission_detail_lines(perm: str, details: dict, sandbox_active: bool) -> list[str]:
    d = details.get(perm) or {}
    out = []
    if d.get("reason"):
        out.append(f"Why: {d['reason']}")
    if perm == "access_filesystem":
        out += ["• " + x for x in sb.describe_paths(d.get("paths") or [])]
        out.append("Enforced by the OS sandbox: only these folders are visible." if sandbox_active else
                   "Not enforced on this computer (no OS sandbox): the plugin could read other files your account "
                   "can read.")
    if perm == "access_network":
        if d.get("hosts"):
            out.append("Declared hosts: " + ", ".join(d["hosts"]))
        out.append("All-or-nothing: with this permission the plugin can reach any host.")
    return out


def trust_badges(entry) -> list[QLabel]:
    out = []
    if entry.official:
        out.append(label("Official", "badge-accent"))
    else:
        out.append(label("Community", "badge"))
    out.append(label("Reviewed", "badge-success") if entry.reviewed else label("Unreviewed", "badge-warning"))
    if entry.deprecated:
        out.append(label("Deprecated", "badge-warning"))
    if entry.blocked:
        out.append(label("Blocked", "badge-danger"))
    return out


class IconTile(QLabel):
    """Plugin logo: the downloaded icon, or a gradient tile with the plugin's initial."""

    def __init__(self, text: str, size: int = 48, parent: QWidget | None = None):
        super().__init__(parent)
        self._text, self._size = (text or "?")[:1].upper(), size
        self.setFixedSize(size, size)
        self._image: QPixmap | None = None
        self.refresh()

    def set_image(self, data: bytes) -> None:
        px = QPixmap()
        if px.loadFromData(data) and not px.isNull():
            self._image = px
            self.refresh()

    def refresh(self) -> None:
        s, ratio = self._size, 2
        px = QPixmap(s * ratio, s * ratio)
        px.fill(Qt.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, s * ratio, s * ratio), s * ratio * 0.24, s * ratio * 0.24)
        p.setClipPath(path)
        if self._image is not None:
            p.drawPixmap(px.rect(), self._image.scaled(px.size(), Qt.KeepAspectRatioByExpanding,
                                                       Qt.SmoothTransformation))
        else:
            pal = theme.current()
            g = QLinearGradient(0, 0, s * ratio, s * ratio)
            g.setColorAt(0, QColor(pal.purple))
            g.setColorAt(1, QColor(pal.cyan))
            p.fillPath(path, g)
            p.setPen(QColor("white"))
            f = QFont()
            f.setPixelSize(int(s * ratio * 0.45))
            f.setBold(True)
            p.setFont(f)
            p.drawText(px.rect(), Qt.AlignCenter, self._text)
        p.end()
        px.setDevicePixelRatio(ratio)
        self.setPixmap(px)


class ImageLoader:
    """Loads icons / screenshots in the background (allow-listed GitHub hosts, ≤ 1 MB, disk cache)."""

    def __init__(self, store, context: QWidget):
        self.store = store
        self.context = context
        self._failed: set[str] = set()

    def load(self, url: str, on_image) -> None:
        if not url or url in self._failed:
            return
        cached = self.store.cache.cached_image(url)
        if cached is not None:
            on_image(cached)
            return

        def failed(_e) -> None:
            self._failed.add(url)
        run_task(self.store.cache.fetch_image, self.store.client, url, on_done=on_image, on_error=failed,
                 context=self.context)


class CardGrid(QWidget):
    """Lays cards out in as many columns as fit (min card width), re-flowing on resize."""

    def __init__(self, min_width: int = 300, parent: QWidget | None = None):
        super().__init__(parent)
        self.min_width = min_width
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(14)
        self.grid.setSizeConstraint(QLayout.SetMinimumSize)
        self.cards: list[QWidget] = []
        self._cols = 0

    def set_cards(self, cards: list[QWidget]) -> None:
        for c in self.cards:
            self.grid.removeWidget(c)
            c.hide()          # deleteLater runs later; never let an old card show through
            c.deleteLater()
        self.cards = list(cards)
        self._cols = 0
        self._reflow()

    def _reflow(self) -> None:
        cols = max(1, (self.width() + self.grid.spacing()) // (self.min_width + self.grid.spacing()))
        if cols == self._cols and all(self.grid.indexOf(c) >= 0 for c in self.cards):
            return
        self._cols = cols
        for c in self.cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for col in range(max(cols, self.grid.columnCount())):
            self.grid.setColumnStretch(col, 1 if col < cols else 0)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._reflow()


def clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def fmt_size(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def safe_link(url: str, text: str | None = None) -> str:
    """Rich-text link only for https URLs (other schemes are shown as plain text)."""
    from html import escape
    if not url.startswith("https://"):
        return escape(text or url)
    return f"<a href='{escape(url, quote=True)}'>{escape(text or url)}</a>"
