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
BRAND = ROOT / "resources" / "brand"
LOGO = BRAND / "termora_logo.png"          # full artwork (1254 x 1254): emblem + wordmark + tagline

# Regions of the artwork (in source pixels): the emblem (window, ring, SSH shield) for normal icon
# sizes, and only the "T" terminal window for tiny sizes where details would turn into noise.
EMBLEM = (128, 150, 872, 572)
EMBLEM_SMALL = (262, 160, 606, 545)
AI_CHIP_LEFT, AI_CHIP_BOTTOM = 872, 420     # the "AI" chip at the top right of the artwork


def brand_icon(size: int) -> QImage:
    """Square app icon: rounded dark tile with the Termora emblem."""
    from PySide6.QtCore import QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath

    src = QImage(str(LOGO)).convertToFormat(QImage.Format_ARGB32)
    x, y, w, h = EMBLEM_SMALL if size <= 32 else EMBLEM
    art = src.copy(QRect(x, y, w, h))
    # Cover the "AI" chip that pokes into the emblem crop with the artwork's own background colour.
    ai_left, ai_bottom = AI_CHIP_LEFT - x, AI_CHIP_BOTTOM - y
    if 0 < ai_left < w and ai_bottom > 0:
        cover = QPainter(art)
        bg = src.pixelColor(x + 4, y + 4)            # plain background (top-left of the crop)
        cover.fillRect(QRect(ai_left, 0, w - ai_left, min(h, ai_bottom)), bg)
        cover.end()
    # The tile uses the artwork's background colours at its top and bottom edge, so no box shows.
    top, bottom = art.pixelColor(w // 2, 2), art.pixelColor(4, h - 3)
    # Feather the crop's edges so it blends into the tile instead of showing as a box.
    fade = QPainter(art)
    fade.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    band_x, band_y = int(w * 0.07), int(h * 0.07)
    for x0, y0, x1, y1, rect in ((0, 0, band_x, 0, QRect(0, 0, band_x, h)),
                                 (w, 0, w - band_x, 0, QRect(w - band_x, 0, band_x, h)),
                                 (0, 0, 0, band_y, QRect(0, 0, w, band_y)),
                                 (0, h, 0, h - band_y, QRect(0, h - band_y, w, band_y))):
        g = QLinearGradient(x0, y0, x1, y1)
        g.setColorAt(0, QColor(0, 0, 0, 0))
        g.setColorAt(1, QColor(0, 0, 0, 255))
        fade.fillRect(rect, g)
    fade.end()
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    tile = QPainterPath()
    radius = size * 0.22
    tile.addRoundedRect(QRectF(0, 0, size, size), radius, radius)
    grad = QLinearGradient(0, 0, 0, size)
    grad.setColorAt(0, top)
    grad.setColorAt(1, bottom)
    p.fillPath(tile, grad)
    p.setClipPath(tile)
    margin = size * (0.04 if size <= 32 else 0.07)
    box = size - 2 * margin
    scale = min(box / w, box / h)
    dw, dh = w * scale, h * scale
    p.drawImage(QRectF((size - dw) / 2, (size - dh) / 2, dw, dh), art)
    p.end()
    return img


def installer_images() -> None:
    """Wizard images for the Inno Setup installer (24-bit BMP, sizes for 100 % and 200 % scaling)."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QPainter

    src = QImage(str(LOGO))
    for scale in (1, 2):
        # Large image (welcome / finish pages): full logo on the artwork's background.
        w, h = 164 * scale, 314 * scale
        img = QImage(w, h, QImage.Format_RGB32)
        p = QPainter(img)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        side = w
        top_y = (h - side) / 2
        # Extend the artwork's own top / bottom rows so there is no visible seam.
        top_row = src.copy(0, 0, src.width(), 1)
        bottom_row = src.copy(0, src.height() - 1, src.width(), 1)
        p.drawImage(QRectF(0, 0, w, top_y + 1), top_row)
        p.drawImage(QRectF(0, top_y + side - 1, w, h - top_y - side + 1), bottom_row)
        p.drawImage(QRectF(0, top_y, side, side), src)
        p.end()
        img.save(str(BRAND / f"installer_large{'' if scale == 1 else '@2x'}.bmp"), "BMP")
        # Small image (top right of the other pages): the icon on white.
        s = 55 * scale
        small = QImage(s, s, QImage.Format_RGB32)
        small.fill(QColor("white"))
        p = QPainter(small)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0, 0, s, s), brand_icon(s))
        p.end()
        small.save(str(BRAND / f"installer_small{'' if scale == 1 else '@2x'}.bmp"), "BMP")



def main() -> None:
    app = QGuiApplication(sys.argv)  # noqa: F841 - needed for QPixmap
    from app.ui.main_window import draw_logo

    ICONS.mkdir(parents=True, exist_ok=True)
    use_brand = LOGO.is_file()
    render = brand_icon if use_brand else (lambda s: draw_logo(s).toImage().scaled(s, s))
    big = render(256)
    big.setDevicePixelRatio(1)
    big.save(str(ICONS / "app.png"))
    if use_brand:   # high-resolution icon for the sidebar / About page on HiDPI screens
        render(512).save(str(ICONS / "app@2x.png"))
        installer_images()
    # Multi-resolution ICO: Qt's ICO writer stores one image; PyInstaller/Windows also
    # accept PNG-compressed ICO entries, so write the entries manually.
    import struct
    entries, blobs = [], []
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = render(size)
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
