"""BibTeX の書き出し: 引用キーの重複を区別し、.bib ファイルに UTF-8 で書く。"""

import os
import re

import pytest
from pdf_factory import make_library_paper

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from spectra.library import Author, Library, Metadata  # noqa: E402
from spectra.library.bibtex import _suffix, to_bibtex, to_bibtex_many  # noqa: E402


@pytest.fixture()
def library(tmp_path):
    lib = Library(tmp_path / "lib")
    yield lib
    lib.close()


def _add(library, tmp_path, seed, **md):
    path = tmp_path / f"p{seed}.pdf"
    make_library_paper(str(path), seed=seed)
    paper, _ = library.add(path, Metadata())
    return library.update_metadata(paper.id, Metadata(**md))


def test_suffix_letters():
    assert [_suffix(n) for n in (1, 2, 26, 27, 28, 52, 53)] == ["a", "b", "z", "aa", "ab", "az", "ba"]


def test_duplicate_cite_keys_are_made_distinct(library, tmp_path):
    same = dict(title="Attention is all", authors=[Author("Vaswani", "A")], year=2017, venue="NeurIPS", volume="30")
    papers = [_add(library, tmp_path, i, **same) for i in range(3)]
    text = to_bibtex_many(papers)
    keys = re.findall(r"^@\w+\{([^,]+),", text, re.M)
    assert keys == ["vaswani2017attention", "vaswani2017attentiona", "vaswani2017attentionb"]
    assert len({k.lower() for k in keys}) == 3


def test_single_paper_keeps_its_key_and_entries_are_separated(library, tmp_path):
    a = _add(library, tmp_path, 1, title="Alpha beta", authors=[Author("Kim", "J")], year=2020)
    b = _add(library, tmp_path, 2, title="Gamma delta", authors=[Author("Lee", "S")], year=2021)
    assert to_bibtex_many([a]) == to_bibtex(a)
    text = to_bibtex_many([a, b])
    assert text.count("@misc{") == 2 and "}\n\n@misc{" in text
    assert text.endswith("}\n")


def test_export_writes_utf8_bib_file(window_with_papers, monkeypatch, tmp_path):
    app, w, ids = window_with_papers
    target = tmp_path / "out" / "refs"
    target.parent.mkdir()
    monkeypatch.setattr("spectra.ui.main_window.QFileDialog.getSaveFileName", lambda *a, **k: (str(target), ""))
    w.export_bibtex(ids)
    out = target.with_suffix(".bib")
    text = out.read_text(encoding="utf-8")
    assert text.count("@") == len(ids)
    assert "Müller" in text  # 非 ASCII の著者名も UTF-8 で残る
    assert w.settings.last_save_dir == str(out.parent)


def test_export_without_selection_uses_visible_papers(window_with_papers, monkeypatch, tmp_path):
    app, w, ids = window_with_papers
    target = tmp_path / "all.bib"
    monkeypatch.setattr("spectra.ui.main_window.QFileDialog.getSaveFileName", lambda *a, **k: (str(target), ""))
    w.library_view.table.clearSelection()
    w.export_bibtex()
    assert target.read_text(encoding="utf-8").count("@") == len(ids)


def test_ris_record(library, tmp_path):
    from spectra.library.ris import to_ris, to_ris_many

    p = _add(
        library, tmp_path, 3, title="Deep\nlearning", authors=[Author("Müller", "A"), Author("Lee", "")], year=2019,
        venue="Nature", volume="5", issue="2", pages="10-20", doi="10.1/x", arxiv_id="1706.03762", abstract="Line1\nLine2",
    )
    ris = to_ris(p)
    assert ris.splitlines()[0] == "TY  - JOUR"
    for line in ("TI  - Deep learning", "AU  - Müller, A", "AU  - Lee", "PY  - 2019", "JO  - Nature", "VL  - 5",
                 "IS  - 2", "SP  - 10", "EP  - 20", "DO  - 10.1/x", "UR  - https://arxiv.org/abs/1706.03762",
                 "AB  - Line1 Line2", "N1  - arXiv:1706.03762"):
        assert line in ris.splitlines()
    assert ris.splitlines()[-1].strip() == "ER  -" and ris.count("ER  -") == 1
    assert to_ris_many([p, p]).count("TY  - ") == 2


def test_export_chooses_ris_by_suffix_and_filter(window_with_papers, monkeypatch, tmp_path):
    app, w, ids = window_with_papers
    monkeypatch.setattr("spectra.ui.main_window.QFileDialog.getSaveFileName", lambda *a, **k: (str(tmp_path / "x.ris"), ""))
    w.export_bibtex(ids)
    assert (tmp_path / "x.ris").read_text(encoding="utf-8").count("TY  - ") == len(ids)
    monkeypatch.setattr("spectra.ui.main_window.QFileDialog.getSaveFileName", lambda *a, **k: (str(tmp_path / "y"), "RIS (*.ris)"))
    w.export_bibtex(ids)
    assert (tmp_path / "y.ris").exists()


def test_export_cancel_writes_nothing(window_with_papers, monkeypatch, tmp_path):
    app, w, ids = window_with_papers
    monkeypatch.setattr("spectra.ui.main_window.QFileDialog.getSaveFileName", lambda *a, **k: ("", ""))
    w.export_bibtex(ids)
    assert not list(tmp_path.glob("*.bib"))


@pytest.fixture()
def window_with_papers(tmp_path, monkeypatch):
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path / "home"))
    from spectra.config.secrets import SecretStore
    from spectra.config.settings import Settings
    from spectra.ui.app import create_app
    from spectra.ui.main_window import MainWindow

    app = create_app([])
    w = MainWindow(settings=Settings(engine="dummy", metadata_lookup=False), secrets=SecretStore(use_keyring=False))
    ids = []
    for i, (title, family) in enumerate([("Alpha beta", "Müller"), ("Gamma delta", "Lee")]):
        path = tmp_path / f"q{i}.pdf"
        make_library_paper(str(path), seed=10 + i)
        paper, _ = w.library.add(path, Metadata())
        w.library.update_metadata(paper.id, Metadata(title=title, authors=[Author(family, "A")], year=2020 + i))
        ids.append(paper.id)
    w.library_view.reload()
    w.show()
    app.processEvents()
    yield app, w, ids
    w.close()
    w.library.close()
