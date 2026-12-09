"""配布物に同梱するライセンスの文書を作る（PyInstaller の spec から呼ぶ。単独でも実行できる）。

    python packaging/third_party_licenses.py [出力先のフォルダ]   # 既定は packaging/build/licenses

作るもの:
- LICENSE.txt: Spectra 自身のライセンス（GNU AGPL v3）。リポジトリの LICENSE の写し。
- THIRD_PARTY_LICENSES.txt: 同梱する他のソフトウェアのライセンスの全文。
  - Python のパッケージ: spectra-pdf の実行時の依存をたどり、各パッケージの dist-info にあるライセンスのファイルを
    そのまま載せる（ビルドに使った版のもの）。ライセンスのファイルを持たない PySide6・shiboken6 には、LGPL v3 を付ける。
  - Python 本体: ビルドに使った Python の LICENSE.txt（PSF）。
  - C のライブラリ（MuPDF や Python に組み込まれたもの）: packaging/licenses/ の写し（出どころは同じフォルダの README.md）。

ライセンスのファイルが見つからないパッケージ・Python があれば、不完全な文書で配布しないよう、エラーで止める。
"""

from __future__ import annotations

import importlib.metadata as md
import re
import shutil
import sys
import sysconfig
from pathlib import Path

from packaging.requirements import Requirement

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
VENDORED = HERE / "licenses"
DIST = "spectra-pdf"
_LICENSE_FILE = re.compile(r"(LICEN[CS]E|COPYING|NOTICE)", re.IGNORECASE)
RULE = "=" * 78

# ライセンスのファイルを dist-info に持たないパッケージに付けるもの（PyPI の License-Expression に合わせる）
LGPL = ("LGPL-3.0.txt", "GPL-3.0.txt")  # LGPL v3 は GPL v3 の条項を参照するので、両方を載せる
QT_THIRD_PARTY = "https://doc.qt.io/qt-6/licenses-used-in-qt.html"

# 同梱する C のライブラリ（名前, 使っているもの, packaging/licenses/ のファイル）。ファイルが None なら note だけを載せる
NATIVE: tuple[tuple[str, str, str | None, str], ...] = (
    ("FreeType", "MuPDF (PyMuPDF)", "FreeType.txt", ""),
    ("HarfBuzz", "MuPDF (PyMuPDF)", "HarfBuzz.txt", ""),
    ("libjpeg-turbo / Independent JPEG Group", "MuPDF (PyMuPDF)", "libjpeg-turbo.txt", ""),
    ("Little CMS", "MuPDF (PyMuPDF)", "LittleCMS.txt", ""),
    ("OpenJPEG", "MuPDF (PyMuPDF)", "OpenJPEG.txt", ""),
    ("Brotli", "MuPDF (PyMuPDF)", "Brotli.txt", ""),
    ("Tesseract OCR", "MuPDF (PyMuPDF)", "Tesseract.txt", ""),
    ("Leptonica", "MuPDF (PyMuPDF)", None, "BSD 2-Clause style license: http://www.leptonica.org/about-the-license.html"),
    ("jbig2dec", "MuPDF (PyMuPDF)", None, "GNU AGPL v3 (the same license as Spectra, see LICENSE.txt)"),
    ("zlib", "MuPDF (PyMuPDF), Python", "zlib.txt", ""),
    ("OpenSSL", "Python (ssl, hashlib)", "OpenSSL.txt", ""),
    ("mpdecimal (libmpdec)", "Python (decimal)", "mpdecimal.txt", ""),
    ("XZ Utils (liblzma)", "Python (lzma)", "XZ.txt", ""),
)


# FreeType License（FTL）が求める、文書での謝辞（年は同梱する FreeType の版の年）。「Spectra について」にも同じ文を出す
FREETYPE_CREDIT = "Portions of this software are copyright © 2026 The FreeType Project (www.freetype.org). All rights reserved."


def runtime_distributions(root: str = DIST) -> list[md.Distribution]:
    """root の実行時の依存（extra を除く。この OS で入るもの）をたどった、root 以外のパッケージ。名前の順。"""
    seen: dict[str, md.Distribution] = {}
    todo = [root]
    while todo:
        name = todo.pop()
        key = _normalize(name)
        if key in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError as e:
            raise SystemExit(f"依存のパッケージ {name} が入っていません（pip install -e . のあとで実行してください）") from e
        seen[key] = dist
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    seen.pop(_normalize(root), None)
    return sorted(seen.values(), key=lambda d: _normalize(d.metadata["Name"]))


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def license_files(dist: md.Distribution) -> list[Path]:
    """dist-info にあるライセンスのファイル。"""
    out = []
    for f in dist.files or []:
        parts = Path(str(f)).parts
        if parts and parts[0].endswith(".dist-info") and _LICENSE_FILE.search(f.name):
            path = Path(str(dist.locate_file(f)))
            if path.is_file():
                out.append(path)
    return sorted(out)


def python_license() -> Path:
    """ビルドに使った Python の LICENSE.txt。"""
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    base = Path(sys.base_prefix)
    candidates = [
        Path(sysconfig.get_paths()["stdlib"]) / "LICENSE.txt",
        base / "LICENSE.txt",
        base / "lib" / f"python{version}" / "LICENSE.txt",
        base / "Lib" / "LICENSE.txt",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise SystemExit(f"Python の LICENSE.txt が見つかりません（{', '.join(str(p) for p in candidates)}）")


def _section(title: str, *lines: str) -> str:
    return "\n".join([RULE, title, *lines, RULE, ""])


def build_text() -> str:
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    parts = [
        "Spectra — third-party software licenses / 同梱している他のソフトウェアのライセンス",
        "",
        "Spectra itself is licensed under the GNU Affero General Public License v3 or later (see LICENSE.txt).",
        "This file lists the software bundled with this build of Spectra and reproduces their licenses.",
        "",
        FREETYPE_CREDIT,
        "",
    ]
    lgpl_needed = False
    for dist in runtime_distributions():
        name, ver = dist.metadata["Name"], dist.version
        expr = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        files = license_files(dist)
        head = [f"License: {expr.splitlines()[0]}" if expr else "License: see below"]
        lgpl = "LGPL-3.0" in expr
        if not files and not lgpl:
            raise SystemExit(f"{name} のライセンスのファイルが見つかりません。packaging/third_party_licenses.py に追加してください")
        note = []
        if lgpl:
            # LGPL v3 で使う。全文は dist-info に無いことがある（PySide6 は持たず、Windows の shiboken6 は
            # Qt の商用ライセンスの案内だけを持つ）ので、持っているファイルにかかわらず、末尾に全文を載せる
            lgpl_needed = True
            note.append("Used under the GNU Lesser General Public License v3 (the full text is at the end of this file).")
            if _normalize(name).startswith(("pyside6", "shiboken6")):
                note.append(f"Qt includes third-party components; their licenses are listed at {QT_THIRD_PARTY}")
        parts.append(_section(f"{name} {ver}", *head, *note))
        for path in files:
            parts += [f"--- {path.name} ---", path.read_text(encoding="utf-8", errors="replace").rstrip("\n"), ""]
    parts.append(_section(f"Python {version}", "License: PSF License Agreement and others (below)",
                          f"Software incorporated in Python: https://docs.python.org/{version.rsplit('.', 1)[0]}/license.html"))
    parts += [python_license().read_text(encoding="utf-8", errors="replace").rstrip("\n"), ""]
    for name, used_by, file, note in NATIVE:
        parts.append(_section(name, f"Used by: {used_by}", *([note] if note else [])))
        if file:
            parts += [(VENDORED / file).read_text(encoding="utf-8").rstrip("\n"), ""]
    if lgpl_needed:
        for file in LGPL:
            parts.append(_section(file.removesuffix(".txt")))
            parts += [(VENDORED / file).read_text(encoding="utf-8").rstrip("\n"), ""]
    return "\n".join(parts).rstrip("\n") + "\n"


def write(out: Path) -> Path:
    """out に LICENSE.txt と THIRD_PARTY_LICENSES.txt を書き、out を返す。"""
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "LICENSE", out / "LICENSE.txt")
    (out / "THIRD_PARTY_LICENSES.txt").write_text(build_text(), encoding="utf-8")
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "build" / "licenses"
    print(f"licenses written to {write(target)}")
