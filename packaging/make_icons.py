"""アプリアイコン（大きさ別の SVG）から各 OS 用のアイコンファイルを生成する。

使い方: python packaging/make_icons.py         → packaging/build/ に icon.png / icon.ico / icon.icns
        python packaging/make_icons.py --docs  → README のアイコン docs/images/icon.png も作り直す
.ico・.icns の各サイズは、その大きさ用の SVG（spectra.assets.icon_name）から描く（縮小では作らない）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402
from PySide6.QtCore import QByteArray, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "src" / "spectra" / "assets"
OUT = Path(__file__).resolve().parent / "build"
DOCS_ICON = ROOT / "docs" / "images" / "icon.png"
sys.path.insert(0, str(ROOT / "src"))

from spectra.assets import icon_name  # noqa: E402

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_SIZES = (16, 32, 64, 128, 256, 512, 1024)  # Retina の @2x は、倍の大きさの画像が使われる


def render(size: int, svg: Path | None = None) -> Image.Image:
    """svg（省略時はその大きさ用の SVG）を size × size で描く。"""
    svg = svg or ASSETS / icon_name(size)
    renderer = QSvgRenderer(QByteArray(svg.read_bytes()))
    if not renderer.isValid():
        raise ValueError(f"SVG を読めません: {svg}")
    img = QImage(size, size, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    ptr = img.constBits()
    return Image.frombuffer("RGBA", (size, size), bytes(ptr), "raw", "RGBA", 0, 1).copy()


def write_icons(out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    images = {s: render(s) for s in sorted(set(ICO_SIZES) | set(ICNS_SIZES))}
    paths = {"png": out / "icon.png", "ico": out / "icon.ico", "icns": out / "icon.icns"}
    images[1024].save(paths["png"])
    # 先頭の画像と append_images のうち、各サイズにちょうど合うものがそのまま使われる
    ico = [images[s] for s in ICO_SIZES]
    ico[-1].save(paths["ico"], sizes=[(s, s) for s in ICO_SIZES], append_images=ico[:-1])
    icns = [images[s] for s in ICNS_SIZES]
    icns[-1].save(paths["icns"], append_images=icns[:-1])
    return paths


def write_docs_icon(path: Path = DOCS_ICON) -> Path:
    """README のアイコン（256 px。README では幅 128 で表示する）。縮小されても線が薄くならないよう、中間版から描く。"""
    render(256, ASSETS / "icon_medium.svg").save(path, optimize=True)
    return path


def main() -> int:
    _app = QGuiApplication(sys.argv)
    write_icons(OUT)
    print(f"icons written to {OUT}")
    if "--docs" in sys.argv[1:]:
        print(f"docs icon written to {write_docs_icon()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
