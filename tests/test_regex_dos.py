"""細工した入力（PDF のメタデータ・XMP・Crossref の応答・段落の文字列）で、正規表現が長い時間を使わない。

修正前は、どれも入力の長さの 2 乗（XMP の DOI は 3 乗）の時間がかかり、画面が固まった。
時間の上限は、修正前の値（数百 ms〜数秒）より十分に小さく、修正後の値（1 ms 前後）より十分に大きくしてある。
"""

import time
from pathlib import Path

import pymupdf
import pytest

from spectra.core import textnorm
from spectra.library import Metadata, crossref
from spectra.library.markup import MAX_CHARS, strip_markup
from spectra.library.metadata import extract_local
from spectra.library.models import Paper

LIMIT = 0.010  # 秒


def _best(f, *args, repeat=3) -> float:
    """repeat 回の最短の時間（CI の揺れを避ける）。"""
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        f(*args)
        best = min(best, time.perf_counter() - start)
    return best


def _paper(md: Metadata) -> Paper:
    return Paper(
        id=1, sha256="x", file_name="a.pdf", source_path="", page_count=1, added_at=0, updated_at=0,
        last_opened_at=None, favorite=False, meta_status="local", metadata=md, edited=frozenset(),
        collection_ids=frozenset(), translation=None, root=Path("."),
    )


@pytest.mark.parametrize("unit", ["<sub>", "&lt;sub&gt;", "<sub> ", "<span "], ids=["sub", "escaped", "spaced", "span"])
def test_strip_markup_of_many_unclosed_tags_is_fast(unit):
    text = "A Study of " + unit * 6000
    assert _best(lambda: strip_markup.__wrapped__(text)) < LIMIT


def test_title_with_many_escaped_tags_is_cut_on_import_and_shown_quickly():
    doc = pymupdf.open()
    doc.new_page()
    doc.set_metadata({"title": "A Study of " + "&amp;lt;sub&amp;gt;" * 6000})
    md = extract_local(pymupdf.open(stream=doc.tobytes()), "a.pdf")
    assert len(md.title) <= MAX_CHARS
    # 以前の版で、切らずに保存された長い題名も、表示のたびに長く調べない
    stored = _paper(Metadata(title="A Study of " + "&lt;sub&gt;" * 6000, venue="&lt;sub&gt;" * 6000))
    assert _best(lambda: (strip_markup.cache_clear(), stored.display_title, stored.display_venue)) < LIMIT


def test_xmp_with_long_whitespace_is_read_quickly():
    xmp = "<x:xmpmeta><prism:doi>" + " " * 3000 + "x" + "<dc:title>" * 3000 + "</x:xmpmeta>"
    doc = pymupdf.open()
    doc.new_page()
    doc.set_xml_metadata(xmp)
    src = pymupdf.open(stream=doc.tobytes())
    assert _best(lambda: extract_local(src, "a.pdf"), repeat=1) < 0.1  # 1 ページの本文の読み取りを含む


def test_crossref_response_with_many_unclosed_tags_is_parsed_quickly():
    msg = {"title": ["<sub>" * 6000], "container-title": ["<i " * 6000], "abstract": "<title" * 6000 + "<" * 30000}
    assert _best(lambda: crossref.parse(msg)) < LIMIT * 3


@pytest.mark.parametrize("text", ["https:<" * 6000, "<" * 32000, "a@<b" * 8000], ids=["url", "lt", "email"])
def test_word_count_of_text_with_unclosed_angle_brackets_is_fast(text):
    assert _best(lambda: textnorm.needs_translation(text)) < LIMIT * 3


def test_long_spaces_without_closing_paren_are_normalized_quickly():
    assert _best(lambda: textnorm.normalize_translation("x" + " " * 32000 + "y")) < LIMIT


def test_xmp_values_still_read_with_surrounding_spaces():
    xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">'
        '<dc:title>\n  <rdf:Alt>\n   <rdf:li xml:lang="x-default">  Spaced XMP Title Here  </rdf:li></rdf:Alt></dc:title>'
        "<prism:doi>   </prism:doi><prism:doi> 10.9999/XMP.2 </prism:doi>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    doc = pymupdf.open()
    doc.new_page()
    doc.set_xml_metadata(xmp)
    md = extract_local(pymupdf.open(stream=doc.tobytes()), "a.pdf")
    assert md.title == "Spaced XMP Title Here"
    assert md.doi == "10.9999/xmp.2"  # 空白だけの値は飛ばす
