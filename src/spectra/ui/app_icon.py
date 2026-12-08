"""アプリアイコン（大きさ別の SVG から各サイズを生成）。"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ..assets import icon_name

# ウィンドウ・Dock・タスクバーのアイコンとして登録する大きさ（それぞれ、その大きさ用の SVG から描く）
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


@lru_cache(maxsize=4)
def _svg(name: str) -> bytes:
    return resources.files("spectra.assets").joinpath(name).read_bytes()


def app_pixmap(size: int, dpr: float = 2.0) -> QPixmap:
    pixels = int(size * dpr)
    renderer = QSvgRenderer(QByteArray(_svg(icon_name(pixels))))
    pm = QPixmap(pixels, pixels)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p, QRectF(0, 0, pixels, pixels))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon() -> QIcon:
    ic = QIcon()
    for s in ICON_SIZES:
        ic.addPixmap(app_pixmap(s, 1.0))
    return ic
