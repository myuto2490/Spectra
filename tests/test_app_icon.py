"""アプリアイコン: 大きさ別の SVG が読めること、各サイズがその大きさ用の SVG から描かれること、各 OS 用のファイルが作れること。"""

import importlib.util
import os
import re
from importlib import resources
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image, ImageChops  # noqa: E402
from PySide6.QtCore import QByteArray  # noqa: E402
from PySide6.QtSvg import QSvgRenderer, QtSvg  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from spectra.assets import ICON_NAMES, icon_name  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def make_icons(app):
    spec = importlib.util.spec_from_file_location("make_icons", ROOT / "packaging" / "make_icons.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _svg(name: str) -> bytes:
    return resources.files("spectra.assets").joinpath(name).read_bytes()


def _diff(a: Image.Image, b: Image.Image) -> int:
    return max(hi for _lo, hi in ImageChops.difference(a.convert("RGBA"), b.convert("RGBA")).getextrema())


def _same(a: Image.Image, b: Image.Image) -> bool:
    return _diff(a, b) == 0


@pytest.mark.parametrize("name", ICON_NAMES)
def test_icon_svgs_are_svg_tiny_without_external_content(app, name):
    """QSvgRenderer が SVG Tiny 1.2 の機能だけで読める。スクリプト・外部参照・画像を含まない。"""
    data = _svg(name)
    renderer = QSvgRenderer()
    renderer.setOptions(QtSvg.Option.Tiny12FeaturesOnly)
    assert renderer.load(QByteArray(data)) and renderer.isValid()
    assert renderer.viewBoxF().width() == renderer.viewBoxF().height() == 1024
    text = data.decode("utf-8")
    assert set(re.findall(r"<([a-zA-Z]+)", text)) <= {"svg", "path", "circle", "defs", "radialGradient", "linearGradient", "stop"}
    assert not re.search(r"script|href|<image|<style|foreignObject", text)


@pytest.mark.parametrize(
    ("pixels", "name"),
    [(16, "icon_small.svg"), (32, "icon_small.svg"), (48, "icon_small.svg"), (64, "icon_medium.svg"),
     (128, "icon_medium.svg"), (192, "icon_medium.svg"), (256, "icon_medium.svg"), (511, "icon_medium.svg"),
     (512, "icon.svg"), (1024, "icon.svg")],
)
def test_icon_name_by_size(pixels, name):
    assert icon_name(pixels) == name


def test_window_icon_uses_the_svg_for_each_size(app, make_icons):
    from spectra.ui.app_icon import ICON_SIZES, app_icon, app_pixmap

    icon = app_icon()
    assert sorted(s.width() for s in icon.availableSizes()) == sorted(ICON_SIZES)
    for size in (16, 64, 512):
        img = app_pixmap(size, 1.0).toImage()
        img = img.convertToFormat(img.Format.Format_RGBA8888)  # 変換した画像を持っておく（一時の画像のバッファは消える）
        got = Image.frombuffer("RGBA", (size, size), bytes(img.constBits()), "raw", "RGBA", 0, 1)
        own = _diff(got, make_icons.render(size, make_icons.ASSETS / icon_name(size)))
        others = [_diff(got, make_icons.render(size, make_icons.ASSETS / n)) for n in ICON_NAMES if n != icon_name(size)]
        assert own <= 24 < min(others), (size, own, others)  # QPixmap の乗算済みアルファの丸め（グラデーションで大きくなる）の分だけ許す
    # Retina では物理ピクセルで選ぶ（96 px × 2 = 192 px は中間版）
    assert app_pixmap(96, 2.0).width() == 192


def test_make_icons_writes_each_size_from_its_svg(make_icons, tmp_path):
    paths = make_icons.write_icons(tmp_path)
    png = Image.open(paths["png"])
    assert png.size == (1024, 1024) and png.mode == "RGBA"
    assert png.getpixel((0, 0))[3] == 0  # 角は透明（角丸のスクエア）
    ico = Image.open(paths["ico"])
    assert set(ico.info["sizes"]) == {(s, s) for s in make_icons.ICO_SIZES}
    for size in (16, 32, 48, 128, 256):
        ico.size = (size, size)
        assert _same(ico, make_icons.render(size)), size
    ico.size = (16, 16)
    assert not _same(ico, make_icons.render(16, make_icons.ASSETS / "icon.svg"))  # 縮小ではなく小サイズ版
    for size, scale in ((16, 2), (128, 1), (512, 2)):
        icns = Image.open(paths["icns"])
        icns.size = (size, size)
        icns.load(scale=scale)
        assert _same(icns, make_icons.render(size * scale)), (size, scale)


def test_docs_icon_is_drawn_from_the_medium_svg(make_icons, tmp_path):
    path = make_icons.write_docs_icon(tmp_path / "icon.png")
    assert _same(Image.open(path), make_icons.render(256, make_icons.ASSETS / "icon_medium.svg"))
