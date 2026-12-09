"""書誌情報の題名・雑誌名に含まれる HTML の書式のタグ（"CO<sub>2</sub>"）を、取り込みでも表示でも除く。"""

import pytest
from pdf_factory import make_library_paper

from spectra.library import Library, Metadata, crossref
from spectra.library.bibtex import cite_key, to_bibtex
from spectra.library.markup import strip_markup
from spectra.library.metadata import extract_local


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CO<sub>2</sub> in the Atmosphere", "CO₂ in the Atmosphere"),
        ("Upper Limit of HC <sub>5</sub> N in Air", "Upper Limit of HC₅N in Air"),  # タグの前後の整形の空白
        ("HC\n<sub>5</sub>\nN Survey", "HC₅N Survey"),
        ("A 10<sup>6</sup> Year Survey", "A 10⁶ Year Survey"),
        ("Ca<sup>2+</sup> Ions in Cells", "Ca²⁺ Ions in Cells"),
        ("Growth of <i>E. coli</i> Cells", "Growth of E. coli Cells"),
        ("<b>Bold</b> and <scp>Small Caps</scp>", "Bold and Small Caps"),
        ("X<sub>eff</sub> Values", "Xeff Values"),  # 添字の字がない字を含むときは、タグだけを除く
        ("CO&lt;sub&gt;2&lt;/sub&gt; in the Atmosphere", "CO₂ in the Atmosphere"),  # エスケープされたタグ
        ("<mml:math><mml:msub><mml:mi>H</mml:mi><mml:mn>2</mml:mn></mml:msub></mml:math> Gas", "H2 Gas"),
        ("Bounds When a < b and c > d", "Bounds When a < b and c > d"),  # 不等号はタグではない
        ("Plain Title", "Plain Title"),
        ("H<sub>2</sub>O and CH<sub>4</sub>", "H₂O and CH₄"),  # 1 つの文字列に添字が 2 つ以上
        ("CO<sub>2</sub> and HC <sub>5</sub> N in <i>E. coli</i>", "CO₂ and HC₅N in E. coli"),
        ("x<sub><i>max</i></sub> and 10<sup>6</sup>", "xₘₐₓ and 10⁶"),
    ],
)
def test_strip_markup(raw, expected):
    assert strip_markup(raw) == expected


def test_crossref_title_and_venue_are_imported_without_tags():
    md = crossref.parse(
        {
            "title": ["CO<sub>2</sub> in the Atmosphere of <i>Venus</i>"],
            "container-title": ["The <i>Synthetic</i> Journal"],
            "author": [{"family": "Example", "given": "Alice"}],
        }
    )
    assert md.title == "CO₂ in the Atmosphere of Venus"
    assert md.venue == "The Synthetic Journal"


def test_embedded_title_is_imported_without_tags():
    doc = make_library_paper(info={"title": "CO<sub>2</sub> in the Atmosphere"})
    assert extract_local(doc, "x.pdf").title == "CO₂ in the Atmosphere"


def test_titles_already_stored_with_tags_are_shown_without_them(tmp_path):
    path = tmp_path / "paper.pdf"
    make_library_paper(str(path))
    lib = Library(tmp_path / "lib")
    try:
        paper, _ = lib.add(path, Metadata())
        stored = Metadata(title="CO<sub>2</sub> in the Atmosphere", venue="The <i>Synthetic</i> Journal", year=2025)
        paper = lib.update_metadata(paper.id, stored)
        assert paper.metadata.title == stored.title  # 保存した値は変えない（同期で書き換えが広がらないように）
        assert paper.display_title == "CO₂ in the Atmosphere"
        assert paper.display_venue == "The Synthetic Journal"
        bib = to_bibtex(paper)
        assert "<" not in bib and "title = {{CO2 in the Atmosphere}}" in bib
        assert cite_key(paper) == "2025co2"
    finally:
        lib.close()
