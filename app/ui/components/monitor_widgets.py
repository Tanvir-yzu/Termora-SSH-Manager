"""Resource gauges and time-series cards for SSH monitoring."""
from __future__ import annotations

import math
from bisect import bisect_left
from datetime import datetime

import pyqtgraph as pg
from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QToolTip, QVBoxLayout, QWidget

from app.ui.components import icons
from app.ui.components.widgets import Card, ShortLabel, fmt_bytes, fmt_pct, hbox, label
from app.ui.themes import theme


class UsageRing(QWidget):
    def __init__(self, glyph, role):
        super().__init__()
        self.setFixedSize(50, 50)
        self.glyph = glyph
        self.role = role
        self.percent = None

    def paintEvent(self, event):
        pal = theme.current()
        color = getattr(pal, self.role)
        if self.percent is not None and self.percent >= 75:
            color = pal.danger if self.percent >= 90 else pal.warning
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(3, 3, -3, -3)
        p.setPen(QPen(QColor(pal.border), 5))
        p.drawEllipse(rect)
        if self.percent is not None:
            pen = QPen(QColor(color), 5)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(rect, 90 * 16, -round(min(100, max(0, self.percent)) * 57.6))
        p.drawPixmap(15, 15, icons.pixmap(self.glyph, color, 20))
        p.end()


class ResourceCard(Card):
    def __init__(self, title, glyph, role):
        super().__init__(margins=14, spacing=6)
        text = QVBoxLayout()
        text.setSpacing(1)
        text.addWidget(label(title, "muted"))
        self.value = label("—")
        self.value.setObjectName("UsageValue")
        text.addWidget(self.value)
        top = QHBoxLayout()
        top.addLayout(text, 1)
        self.ring = UsageRing(glyph, role)
        top.addWidget(self.ring)
        self.lay.addLayout(top)
        self.detail = ShortLabel()
        self.lay.addWidget(self.detail)

    def set(self, percent, detail=""):
        self.value.setText(fmt_pct(percent))
        self.detail.setText(detail or "No reading")
        self.ring.percent = percent
        self.ring.update()


class SummaryValue(QWidget):
    def __init__(self, title):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        heading = label(title)
        heading.setObjectName("MonitorCaption")
        self.value = ShortLabel()
        self.value.setObjectName("MonitorValue")
        self.sub = ShortLabel()
        self.sub.setObjectName("MonitorCaption")
        for field in (heading, self.value, self.sub):
            layout.addWidget(field)

    def set(self, value, sub=""):
        self.value.setText(value)
        self.sub.setText(sub)


class HistoryChart(Card):
    """Two history series sharing a time axis. Missing samples break the lines."""

    def __init__(self, title, series, *, percent=False, placeholder="No readings in this period"):
        super().__init__(margins=14, spacing=8)
        self.series = series
        self.times = []
        self.values = []
        self.percent = percent
        self.legend = []
        head = hbox(label(title, "h2"), None, spacing=10)
        for name, _attr, _role, _factor in series:
            point = label("")
            point.setFixedSize(8, 8)
            self.legend.append(point)
            head.addLayout(hbox(point, label(name, "muted"), spacing=5))
        self.lay.addLayout(head)

        self.plot = plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        plot.setBackground(None)
        plot.setMinimumHeight(136)
        plot.setMinimumWidth(140)
        plot.showGrid(x=False, y=True, alpha=0.17)
        plot.setMenuEnabled(False)
        plot.setMouseEnabled(x=False, y=False)
        plot.hideButtons()
        plot.getAxis("left").setWidth(42)
        if percent:
            plot.setYRange(0, 100, padding=0.02)
        self.curves = [plot.plot([], [], antialias=True, connect="finite") for _ in series]
        self.guide = pg.InfiniteLine(angle=90, movable=False)
        plot.addItem(self.guide, ignoreBounds=True)
        self.guide.hide()
        plot.scene().sigMouseMoved.connect(self._hover)
        plot.viewport().installEventFilter(self)
        self.lay.addWidget(plot, 1)
        self.empty = label(placeholder, "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(136)
        self.lay.addWidget(self.empty, 1)
        self.style_plot()

    def style_plot(self):
        pal = theme.current()
        for axis in ("left", "bottom"):
            ax = self.plot.getAxis(axis)
            ax.setPen(pg.mkPen(pal.border))
            ax.setTextPen(pg.mkPen(pal.muted))
            ax.setTickPen(pg.mkPen(pal.muted))
        self.guide.setPen(pg.mkPen(pal.muted, style=Qt.DashLine))
        for i, (_, _, role, _) in enumerate(self.series):
            color = getattr(pal, role)
            self.legend[i].setStyleSheet(f"background: {color}; border-radius: 4px;")
            self.curves[i].setPen(pg.mkPen(color, width=2))
            self.curves[i].setSymbolBrush(color)
            tint = QColor(color)
            tint.setAlpha(21)
            self.curves[i].setFillBrush(tint)

    def display(self, times, snapshots, start, end):
        self.times = times
        self.values = []
        self.guide.hide()
        peak = 0.0
        has_values = False
        for curve, (_, attr, _, factor) in zip(self.curves, self.series):
            values = [getattr(s, attr) if s.ssh_ok else None for s in snapshots]
            self.values.append(values)
            scaled = [v * factor if v is not None else math.nan for v in values]
            valid = [v for v in scaled if math.isfinite(v)]
            if not valid:
                curve.clear()
                continue
            has_values = True
            peak = max(peak, max(valid))
            curve.setData(times, scaled, connect="finite", fillLevel=0 if len(valid) == len(times) else None,
                          symbol="o" if len(valid) < 3 else None, symbolSize=6, symbolPen=None)
        self.empty.setVisible(not has_values)
        self.plot.setVisible(has_values)
        self.plot.setXRange(start, end, padding=0.01)
        if not self.percent:
            self.plot.setYRange(0, max(1, peak * 1.12), padding=0.02)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Leave:
            self.guide.hide()
            QToolTip.hideText()
        return super().eventFilter(obj, event)

    def _hover(self, pos):
        view = self.plot.getViewBox()
        if not self.times or not view.sceneBoundingRect().contains(pos):
            self.guide.hide()
            return
        stamp = view.mapSceneToView(pos).x()
        i = min(bisect_left(self.times, stamp), len(self.times) - 1)
        if i and stamp - self.times[i - 1] < self.times[i] - stamp:
            i -= 1
        self.guide.setValue(self.times[i])
        self.guide.show()
        lines = [datetime.fromtimestamp(self.times[i]).strftime("%d %b  %H:%M:%S")]
        for values, (name, attr, _, _) in zip(self.values, self.series):
            v = values[i]
            if attr.startswith("net_"):
                text = fmt_bytes(v, "/s")
            elif attr == "load1":
                name = "Load"
                text = f"{v:.2f}" if v is not None else "—"
            else:
                text = fmt_pct(v)
            lines.append(f"{name}   {text}")
        point = self.plot.viewport().mapToGlobal(self.plot.mapFromScene(pos))
        QToolTip.showText(point, "\n".join(lines), self.plot)
