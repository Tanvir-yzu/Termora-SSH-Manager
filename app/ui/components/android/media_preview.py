"""Preview a local photo or video, including completed Android downloads."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QUrl
from PySide6.QtGui import QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QSlider,
    QVBoxLayout,
)

from app.core import file_open
from app.ui.components.widgets import button, label, set_icon
from app.workers.tasks import run_task

PHOTOS = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".gif", ".heic", ".heif", ".avif", ".tif", ".tiff"}
VIDEOS = {".mp4", ".m4v", ".mkv", ".mov", ".webm", ".avi", ".3gp", ".mpeg", ".mpg", ".wmv", ".mts", ".m2ts"}
MEDIA = PHOTOS | VIDEOS


def is_media(path: str | Path) -> bool:
    return Path(path).suffix.lower() in MEDIA


def _read_photo(path: str) -> QImage:
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > 4096:
        reader.setScaledSize(size.scaled(QSize(4096, 4096), Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    return image


def _time(ms: int) -> str:
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


class MediaPreview(QDialog):
    def __init__(self, path: Path, parent):
        super().__init__(parent)
        self.path = path
        self.player = None
        self.photo = None
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f"{path.name} — Termora")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        self.resize(880, 620)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(14, 14, 14, 14)
        self.status = label("Loading…", "muted", wrap=True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setAlignment(Qt.AlignCenter)
        self.body.addWidget(self.status)
        self.controls = QHBoxLayout()
        self.body.addLayout(self.controls)
        if path.suffix.lower() in PHOTOS:
            self._load_photo()
        else:
            self._load_video()
        self.controls.addWidget(button("Open in default app", "link", on_click=self._external))
        self.controls.addWidget(button("Close", on_click=self.close))

    def _external(self):
        if self.player:
            self.player.pause()
        if not file_open.open_with_default_app(self.path):
            self._error("No application could open this file.")

    def _error(self, message):
        self.status.setText(f"Couldn’t preview {self.path.name}. {message}")
        self.status.show()

    def _load_photo(self):
        self.photo = QGraphicsView(self)
        self.photo.setScene(QGraphicsScene(self.photo))
        self.photo.setRenderHint(QPainter.SmoothPixmapTransform)
        self.photo.setDragMode(QGraphicsView.ScrollHandDrag)
        self.body.insertWidget(1, self.photo, 1)
        self.controls.addWidget(button("Fit", on_click=self._fit))
        self.controls.addWidget(button("100%", on_click=self.photo.resetTransform))
        self.controls.addStretch()
        run_task(_read_photo, str(self.path), on_done=self._show_image,
                 on_error=lambda e: self._error(str(e)), context=self)

    def _show_image(self, image: QImage):
        self.status.hide()
        self.photo.scene().addPixmap(QPixmap.fromImage(image))
        self._fit()

    def _fit(self):
        self.photo.fitInView(self.photo.sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.photo is not None:
            self._fit()

    def _load_video(self):
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
        except ImportError:
            self._error("Use your default video player.")
            return
        video = QVideoWidget(self)
        self.body.insertWidget(1, video, 1)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(video)
        self.play = button("", "play", None, "Play or pause", self._toggle)
        self.play.setShortcut(Qt.Key_Space)
        self.play.setAccessibleName("Play or pause")
        self.controls.addWidget(self.play)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setAccessibleName("Playback position")
        self.seek.setRange(0, 0)
        self.seek.valueChanged.connect(self.player.setPosition)
        self.controls.addWidget(self.seek, 1)
        self.clock = label("0:00 / 0:00", "muted")
        self.controls.addWidget(self.clock)
        self.mute = button("Mute", on_click=self._mute)
        self.controls.addWidget(self.mute)
        self.player.durationChanged.connect(self.seek.setMaximum)
        self.player.positionChanged.connect(self._position)
        self.player.playbackStateChanged.connect(self._state)
        self.player.errorOccurred.connect(lambda _, text: self._error(text or "Use your default video player."))
        self.player.setSource(QUrl.fromLocalFile(str(self.path)))
        self.player.play()

    def _state(self):
        if self.player.isPlaying():
            self.status.hide()
        set_icon(self.play, "pause" if self.player.isPlaying() else "play")

    def _position(self, position):
        if not self.seek.isSliderDown():
            with QSignalBlocker(self.seek):
                self.seek.setValue(position)
        self.clock.setText(f"{_time(position)} / {_time(self.player.duration())}")

    def _toggle(self):
        if self.player.isPlaying():
            self.player.pause()
        else:
            self.player.play()

    def _mute(self):
        self.audio.setMuted(not self.audio.isMuted())
        self.mute.setText("Unmute" if self.audio.isMuted() else "Mute")

    def done(self, result):
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        super().done(result)
