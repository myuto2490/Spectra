"""配布物に同梱するライセンスの文書と、「Spectra について」のライセンスの表示。"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"


@pytest.fixture(scope="module")
def tpl():
    spec = importlib.util.spec_from_file_location("third_party_licenses", PACKAGING / "third_party_licenses.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_vendored_license_text_exists(tpl):
    files = {f for _, _, f, _ in tpl.NATIVE if f} | set(tpl.LGPL)
    for name in files:
        assert (tpl.VENDORED / name).stat().st_size > 200, name


def test_third_party_licenses_cover_what_is_bundled(tpl, tmp_path):
    out = tpl.write(tmp_path)
    text = (out / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
    assert (out / "LICENSE.txt").read_text(encoding="utf-8") == (ROOT / "LICENSE").read_text(encoding="utf-8")
    titles = set(re.findall(rf"^{tpl.RULE}\n(.+)$", text, re.MULTILINE))
    names = {t.split(" ")[0].lower() for t in titles}
    # 実行時の依存（Python のパッケージ）は、すべて載っている
    for dist in tpl.runtime_distributions():
        assert dist.metadata["Name"].lower() in names, dist.metadata["Name"]
    for expected in ("pymupdf", "pyside6", "shiboken6", "certifi", "httpx", "keyring", "python", "openssl", "freetype"):
        assert expected in names, expected
    assert "spectra-pdf" not in names  # 自分自身は LICENSE.txt
    # LGPL v3 の全文（PySide6 はライセンスのファイルを持たない）と、FreeType の謝辞
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in text and "GNU GENERAL PUBLIC LICENSE" in text
    assert tpl.FREETYPE_CREDIT in text
    assert "Python Software Foundation" in text


def test_lgpl_text_is_added_even_when_the_package_has_other_license_files(tpl, tmp_path, monkeypatch):
    """Windows の shiboken6 は、dist-info に Qt の商用ライセンスの案内（LicenseRef-Qt-Commercial.txt）だけを持つ。
    それでも LGPL v3 で使うので、LGPL と GPL の全文を載せる（macOS の wheel はファイルを持たないので、違いに気づきにくい）。"""

    class Dist:
        version = "6.0.0"
        metadata = {"Name": "shiboken6", "License-Expression": "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only"}

    commercial = tmp_path / "LicenseRef-Qt-Commercial.txt"
    commercial.write_text("Qt commercial license notice", encoding="utf-8")
    monkeypatch.setattr(tpl, "runtime_distributions", lambda: [Dist()])
    monkeypatch.setattr(tpl, "license_files", lambda dist: [commercial])
    text = tpl.build_text()
    assert "Qt commercial license notice" in text
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in text and "GNU GENERAL PUBLIC LICENSE" in text
    assert "Used under the GNU Lesser General Public License v3" in text


def test_a_package_without_any_license_is_refused(tpl, monkeypatch):
    class Dist:
        version = "1.0"
        metadata = {"Name": "mystery", "License-Expression": "MIT"}

    monkeypatch.setattr(tpl, "runtime_distributions", lambda: [Dist()])
    monkeypatch.setattr(tpl, "license_files", lambda dist: [])
    with pytest.raises(SystemExit):
        tpl.build_text()


def test_about_shows_the_same_freetype_credit(tpl):
    from spectra.ui.about import NOTICES

    assert tpl.FREETYPE_CREDIT in NOTICES


def test_about_opens_the_bundled_licenses_and_falls_back_to_github(monkeypatch, tmp_path):
    from spectra.ui import about

    monkeypatch.setattr(about, "LICENSES_DIR", tmp_path)
    links = dict(about.license_links())
    assert links["ライセンス"].toString().startswith("https://github.com/")
    assert "他のソフトウェアのライセンス" not in links  # ソースから動かしているとき

    (tmp_path / "LICENSE.txt").write_text("AGPL", encoding="utf-8")
    (tmp_path / "THIRD_PARTY_LICENSES.txt").write_text("...", encoding="utf-8")
    links = dict(about.license_links())
    assert Path(links["ライセンス"].toLocalFile()) == tmp_path / "LICENSE.txt"  # Windows では区切りが / になる
    assert Path(links["他のソフトウェアのライセンス"].toLocalFile()) == tmp_path / "THIRD_PARTY_LICENSES.txt"


def test_the_app_does_not_use_pillow():
    """Pillow はアイコンを作るときだけに使う（配布物から外している。アプリで使うなら spec の EXCLUDES を見直す）。"""
    users = [p for p in (ROOT / "src").rglob("*.py") if re.search(r"^\s*(from|import)\s+PIL\b", p.read_text(encoding="utf-8"), re.M)]
    assert users == []
    assert '"PIL"' in (PACKAGING / "spectra.spec").read_text(encoding="utf-8")


def test_the_spec_bundles_only_the_files_the_app_reads():
    """素材のフォルダを丸ごと入れない（テストで作られた __pycache__ と、その中のビルドした機械のパスが入る）。"""
    spec = (PACKAGING / "spectra.spec").read_text(encoding="utf-8")
    assert '(str(ROOT / "src/spectra/assets"), "spectra/assets")' not in spec
    assert '"spectra/licenses"' in spec
    assets = ROOT / "src" / "spectra" / "assets"
    assert list(assets.glob("*.svg")) and list((assets / "fonts").glob("*.otf")) and (assets / "fonts" / "OFL.txt").is_file()
