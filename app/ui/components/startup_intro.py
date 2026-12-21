"""One-shot launch animation, painted over the real window as its services start."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QWidget

import config
from app.ui.themes.theme import current


def _ease(t: float, start: float, end: float) -> float:
    x = min(1.0, max(0.0, (t - start) / (end - start)))
    return x * x * (3 - 2 * x)


class StartupIntro(QWidget):
    """A child of the main window so there is no extra taskbar entry or focus change."""

    def __init__(self, window: QWidget, logo: QPixmap):
        super().__init__(window)
        self._logo = logo
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(1500)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(self._advance)
        self._animation.finished.connect(self._dismiss)
        self.setAccessibleName("Termora intro. Click or press Escape to skip.")
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setGeometry(window.rect())

    def showEvent(self, event) -> None:
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        QApplication.instance().installEventFilter(self)
        self._animation.start()

    def _dismiss(self) -> None:
        QApplication.instance().removeEventFilter(self)
        self._animation.stop()
        self.hide()
        self.deleteLater()

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Resize and obj is self.parentWidget():
            self.setGeometry(obj.rect())
        elif kind == QEvent.Hide and obj is self.parentWidget():
            self._dismiss()
        elif kind == QEvent.KeyPress and isinstance(obj, QWidget) and obj.window() is self.window():
            # Allow the first typed character to reach an Explorer-launched terminal.
            self._dismiss()
            return event.key() == Qt.Key_Escape
        return False

    def mousePressEvent(self, event) -> None:
        event.accept()
        self._dismiss()

    def _advance(self, t: float) -> None:
        # Only repaint the dashboard underneath during the final crossfade.
        if t > 0.80 and self.testAttribute(Qt.WA_OpaquePaintEvent):
            self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.update()

    def paintEvent(self, event) -> None:
        t = self._animation.currentValue()
        backdrop = 1 - _ease(t, 0.80, 1.0)
        opacity = 1 - _ease(t, 0.70, 0.86)
        colors = current()
        w, h = self.width(), self.height()
        x, y = w / 2, h / 2
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            glow = QRadialGradient(x, y - 78, min(w, h) * 0.74)
            glow.setColorAt(0, QColor("#163769" if colors.name == "dark" else "#d6e8ff"))
            glow.setColorAt(1, QColor(colors.window))
            p.setOpacity(backdrop)
            p.fillRect(self.rect(), glow)
            self._waves(p, t, opacity)

            p.translate(x, y - 10 * (1 - opacity))
            reveal = _ease(t, 0, 0.32)
            size = 86 + 26 * reveal
            p.setOpacity(opacity * (0.35 + 0.65 * reveal))
            p.drawPixmap(QRectF(-size / 2, -20 - size, size, size), self._logo, QRectF(self._logo.rect()))

            for text, top, pixels, color, start in (
                (config.APP_NAME, -10, 48, colors.text, 0.10),
                (config.APP_TAGLINE, 57, 18, colors.muted, 0.21),
            ):
                show = _ease(t, start, start + 0.27)
                font = QFont("Segoe UI")
                font.setPixelSize(pixels)
                if text == config.APP_NAME:
                    font.setWeight(QFont.Bold)
                    font.setLetterSpacing(QFont.AbsoluteSpacing, -1.5)
                p.setFont(font)
                p.setPen(QColor(color))
                p.setOpacity(opacity * show)
                p.drawText(QRectF(-w / 2, top + 14 * (1 - show), w, pixels * 1.4), Qt.AlignCenter, text)

            length = 74 * _ease(t, 0.30, 0.69)
            if length > 0:
                stripe = QLinearGradient(-length, 0, length, 0)
                stripe.setColorAt(0, QColor(colors.cyan))
                stripe.setColorAt(0.5, QColor(colors.accent))
                stripe.setColorAt(1, QColor(colors.purple))
                p.setOpacity(opacity)
                p.setPen(Qt.NoPen)
                p.setBrush(stripe)
                p.drawRoundedRect(QRectF(-length, 116, length * 2, 3), 1.5, 1.5)

    def _waves(self, p: QPainter, t: float, opacity: float) -> None:
        """Sweep fine strands around the mark, leaving the wordmark clear."""
        w, h = self.width(), self.height()
        colors = current()
        ink = QLinearGradient(0, 0, w, 0)
        ink.setColorAt(0, QColor(colors.cyan))
        ink.setColorAt(0.38, Qt.transparent)
        ink.setColorAt(0.62, Qt.transparent)
        ink.setColorAt(1, QColor(colors.purple))
        p.setPen(QPen(ink, 1.25))
        for i in range(18):
            f = i / 17
            path = QPainterPath()
            path.moveTo(0, h * (0.33 + 0.31 * f + t * 0.12))
            path.cubicTo(w * 0.18, h * (0.96 - f * 0.29 - t * 0.21),
                         w * 0.24, h * (0.40 + f * 0.34), w / 2, h * 0.64)
            path.cubicTo(w * 0.76, h * (0.86 - f * 0.31),
                         w * 0.82, h * (0.12 + f * 0.35 + t * 0.22),
                         w, h * (0.58 - f * 0.32 + t * 0.08))
            p.setOpacity(opacity * (0.12 + 0.32 * (1 - f)))
            p.drawPath(path)
