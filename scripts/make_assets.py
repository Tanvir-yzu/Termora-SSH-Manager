r"""Generate static resources: application icon (PNG + multi-size ICO) and
small SVG glyphs referenced from the Qt stylesheet.

    venv\Scripts\python.exe scripts\make_assets.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtGui import QGuiApplication, QImage  # noqa: E402

from app.ui.components.icons import _svg  # noqa: E402

ICONS = ROOT / "resources" / "icons"


def main() -> None:
    app = QGuiApplication(sys.argv)  # noqa: F841 - needed for QPixmap
    from app.ui.main_window import draw_logo

    ICONS.mkdir(parents=True, exist_ok=True)
    big = draw_logo(256).toImage()
    big.setDevicePixelRatio(1)
    big.save(str(ICONS / "app.png"))
    # Multi-resolution ICO: Qt's ICO writer stores one image; PyInstaller/Windows also
    # accept PNG-compressed ICO entries, so write the entries manually.
    import struct
    entries, blobs = [], []
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = draw_logo(size).toImage().scaled(size, size)
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.WriteOnly)
        img.convertToFormat(QImage.Format_ARGB32).save(buf, "PNG")
        blobs.append(bytes(ba))
        entries.append(size)
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    table = b""
    for size, blob in zip(entries, blobs):
        dim = 0 if size >= 256 else size
        table += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    (ICONS / "app.ico").write_bytes(header + table + b"".join(blobs))

    glyphs = {"chevron-down": '<path d="m6 9 6 6 6-6"/>', "x": None}
    for theme_name, color in (("dark", "#8b97a8"), ("light", "#5b6778")):
        (ICONS / f"chevron-down-{theme_name}.svg").write_bytes(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
            f'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">{glyphs["chevron-down"]}</svg>'.encode())
        (ICONS / f"close-{theme_name}.svg").write_bytes(_svg("x", color, 2.4))
    (ICONS / "close-hover.svg").write_bytes(_svg("x", "#f05d5e", 2.6))
    print("assets written to", ICONS)


if __name__ == "__main__":
    main()
