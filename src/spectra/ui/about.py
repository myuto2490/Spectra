"""「Spectra について」ダイアログ。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

import spectra

from .. import APP_NAME, __version__
from .app_icon import app_pixmap
from .widgets import button, label, link_button

REPO_URL = "https://github.com/myuto2490/Spectra"

NOTICES = (
    "PyMuPDF / MuPDF — GNU AGPL v3（Artifex Software）",
    "Qt / PySide6 — GNU LGPL v3（The Qt Company）",
    "Python — PSF License / OpenSSL — Apache License 2.0",
    "fontTools・keyring・platformdirs ほか — MIT License / httpx・idna ほか — BSD License / certifi — MPL 2.0",
    "FreeType・HarfBuzz・libjpeg・Little CMS・OpenJPEG・zlib・Tesseract ほか（MuPDF に含まれる）",
    "Portions of this software are copyright © 2026 The FreeType Project (www.freetype.org). All rights reserved.",
    "Noto Sans JP — SIL Open Font License 1.1（同梱）",
    "Noto Serif JP — SIL Open Font License 1.1（任意でダウンロード）",
)
# 配布版に同梱するライセンスの文書（packaging/third_party_licenses.py が作る）。ソースから動かしているときは無い
LICENSES_DIR = Path(spectra.__file__).resolve().parent / "licenses"


def bundled_license(name: str) -> Path | None:
    """同梱したライセンスの文書（LICENSE.txt・THIRD_PARTY_LICENSES.txt）。無ければ None。"""
    path = LICENSES_DIR / name
    return path if path.is_file() else None


def license_links() -> list[tuple[str, QUrl]]:
    """「Spectra について」に出す、ライセンスの文書へのリンク。同梱していれば手元のファイル、無ければ GitHub。"""
    own = bundled_license("LICENSE.txt")
    links = [("ライセンス", QUrl.fromLocalFile(str(own)) if own else QUrl(f"{REPO_URL}/blob/main/LICENSE"))]
    others = bundled_license("THIRD_PARTY_LICENSES.txt")
    if others:
        links.append(("他のソフトウェアのライセンス", QUrl.fromLocalFile(str(others))))
    return links


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} について")
        self.setFixedWidth(440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 28, 28, 20)
        lay.setSpacing(6)
        icon = QLabel()
        icon.setPixmap(app_pixmap(96))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(icon)
        lay.addSpacing(6)
        for text, role in ((APP_NAME, "largeTitle"), (f"バージョン {__version__}", "secondary")):
            lb = label(text, role)
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(lb)
        desc = label("論文 PDF を、図表・数式・レイアウトを保ったまま日本語に翻訳します。", "secondary", wrap=True)
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addSpacing(8)
        lay.addWidget(desc)
        links = QHBoxLayout()
        links.addStretch(1)
        pages = [("GitHub", QUrl(REPO_URL)), ("変更履歴", QUrl(f"{REPO_URL}/blob/main/CHANGELOG.md")), *license_links()]
        for text, url in pages:
            b = link_button(text)
            b.clicked.connect(lambda _c=False, u=url: QDesktopServices.openUrl(u))
            links.addWidget(b)
            links.addSpacing(10)
        links.addStretch(1)
        lay.addLayout(links)
        lay.addSpacing(10)
        lic = label("このソフトウェアはフリーソフトウェアです。GNU AGPL v3 以降の条件のもとで再配布・改変できます。", "caption", wrap=True)
        lic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lic)
        lay.addSpacing(8)
        lay.addWidget(label("使用しているソフトウェア", "section"))
        lay.addWidget(label("\n".join(NOTICES), "caption", wrap=True))
        lay.addSpacing(12)
        row = QHBoxLayout()
        row.addStretch(1)
        ok = button("閉じる", primary=True)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)
        self.resize(QSize(440, self.sizeHint().height()))
