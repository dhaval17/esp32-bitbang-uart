#!/usr/bin/env python3
"""Draw the UART Kit icon and write it in every format the app needs.

    python3 tools/make_icon.py            # writes uartkit/assets/

The icon: a UART waveform (what the app reads) under a magnifying glass (what
it does: detect). The bits inside the lens are highlighted.

Everything is drawn from the geometry below on a 256x256 canvas. Small sizes
(32 px and under) use thicker lines and a simpler wave so they stay legible.
Outputs: icon-<size>.png for each size, icon.ico (Windows) and icon.svg.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pyqtgraph.Qt import QtCore, QtGui  # noqa: E402  (any Qt binding)

SIZES = [16, 24, 32, 48, 64, 128, 256, 512]
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "uartkit", "assets")

BG_TOP, BG_BOTTOM = "#17507a", "#0a1d2e"
WAVE_COLOR = "#3fe0c5"        # teal signal
HILITE = "#ffc24a"            # amber: highlighted bits and handle
LENS = "#ffffff"

TILE = (10, 10, 236, 236, 54)          # x, y, w, h, corner radius
HIGH, LOW = 90, 144                     # waveform levels (y)
# x positions where the line toggles, starting HIGH (idle) at x=26
WAVE_X = [26, 52, 76, 98, 120, 142, 186, 230]
WAVE_X_SMALL = [26, 70, 118, 166, 230]  # fewer, wider bits for tiny sizes
LENS_C, LENS_R = (156, 117), 50       # centered on the wave's midline
HANDLE = ((195, 156), (226, 187))


def wave_points(xs):
    pts, level = [], HIGH
    pts.append((xs[0], level))
    for x in xs[1:-1]:
        pts.append((x, level))
        level = LOW if level == HIGH else HIGH
        pts.append((x, level))
    pts.append((xs[-1], level))
    return pts


def draw(size: int) -> QtGui.QImage:
    small = size <= 32
    k = 1.7 if small else 1.0                        # stroke boost for small sizes
    img = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.scale(size / 256, size / 256)

    # Tile
    x, y, w, h, r = TILE
    grad = QtGui.QLinearGradient(0, y, 0, y + h)
    grad.setColorAt(0, QtGui.QColor(BG_TOP))
    grad.setColorAt(1, QtGui.QColor(BG_BOTTOM))
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QBrush(grad))
    p.drawRoundedRect(QtCore.QRectF(x, y, w, h), r, r)

    # Waveform
    path = QtGui.QPainterPath()
    pts = wave_points(WAVE_X_SMALL if small else WAVE_X)
    path.moveTo(*pts[0])
    for pt in pts[1:]:
        path.lineTo(*pt)

    def stroke(color, width):
        pen = QtGui.QPen(QtGui.QColor(color), width * k)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    stroke(WAVE_COLOR, 13)

    # Lens: tinted glass, the wave inside highlighted, then the rim
    cx, cy = LENS_C
    lens = QtGui.QPainterPath()
    lens.addEllipse(QtCore.QPointF(cx, cy), LENS_R, LENS_R)
    if not small:                                    # tint and highlight blur at tiny sizes
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(255, 255, 255, 40))
        p.drawPath(lens)
        p.save()
        p.setClipPath(lens)
        stroke(HILITE, 15)
        p.restore()

    # Handle (drawn before the rim so the rim sits on top)
    (hx1, hy1), (hx2, hy2) = HANDLE
    pen = QtGui.QPen(QtGui.QColor(HILITE), 22 * k)
    pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QtCore.QPointF(hx1, hy1), QtCore.QPointF(hx2, hy2))

    pen = QtGui.QPen(QtGui.QColor(LENS), 12 * k)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
    p.drawEllipse(QtCore.QPointF(cx, cy), LENS_R, LENS_R)
    p.end()
    return img


def svg() -> str:
    """The large-size drawing as SVG (same geometry)."""
    x, y, w, h, r = TILE
    pts = " ".join(f"{px},{py}" for px, py in wave_points(WAVE_X))
    cx, cy = LENS_C
    (hx1, hy1), (hx2, hy2) = HANDLE
    line = 'fill="none" stroke-linecap="round" stroke-linejoin="round"'
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <title>UART Kit</title>
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="{BG_TOP}"/><stop offset="1" stop-color="{BG_BOTTOM}"/>
    </linearGradient>
    <clipPath id="lens"><circle cx="{cx}" cy="{cy}" r="{LENS_R}"/></clipPath>
  </defs>
  <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="url(#bg)"/>
  <polyline points="{pts}" stroke="{WAVE_COLOR}" stroke-width="13" {line}/>
  <circle cx="{cx}" cy="{cy}" r="{LENS_R}" fill="#ffffff" fill-opacity="0.157"/>
  <polyline points="{pts}" stroke="{HILITE}" stroke-width="15" {line} clip-path="url(#lens)"/>
  <line x1="{hx1}" y1="{hy1}" x2="{hx2}" y2="{hy2}" stroke="{HILITE}" stroke-width="22" stroke-linecap="round"/>
  <circle cx="{cx}" cy="{cy}" r="{LENS_R}" fill="none" stroke="{LENS}" stroke-width="12"/>
</svg>
'''


def main():
    from pyqtgraph.Qt import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])  # noqa: F841
    os.makedirs(OUT, exist_ok=True)
    for s in SIZES:
        path = os.path.join(OUT, f"icon-{s}.png")
        if not draw(s).save(path):
            sys.exit(f"could not write {path}")
    with open(os.path.join(OUT, "icon.svg"), "w") as f:
        f.write(svg())
    try:                                            # Windows icon, if Pillow is available
        from PIL import Image
        imgs = [Image.open(os.path.join(OUT, f"icon-{s}.png")) for s in (16, 24, 32, 48, 64, 128, 256)]
        imgs[-1].save(os.path.join(OUT, "icon.ico"), sizes=[im.size for im in imgs],
                      append_images=imgs[:-1])
    except ImportError:
        print("Pillow not installed: skipped icon.ico")
    print("wrote", os.path.normpath(OUT))


if __name__ == "__main__":
    main()
