"""フォントの判定（名前の一覧と、文書の中での使われ方）を、作り物の PDF で確かめる。"""

import pymupdf
from pdf_factory import BODY, LOREM, write_paragraph, write_runs

from spectra.core.analysis import analyze_document


def _find(analysis, needle):
    for pa in analysis.pages:
        for d in pa.decisions:
            if needle in d.block.text:
                return d
    raise AssertionError(f"block containing {needle!r} not found")


def _body_page(doc: pymupdf.Document) -> pymupdf.Page:
    page = doc.new_page(width=595, height=842)
    y = 80.0
    for _ in range(4):
        y = write_paragraph(page, (56.0, 539.0), y, LOREM, 5) + 12.0
    return page


def test_mail_addresses_in_typewriter_do_not_make_a_footnote_code():
    """等幅で組んだメールアドレスが文字数の半分を超えても、コード扱いで訳さなくしない。"""
    doc = pymupdf.open()
    page = _body_page(doc)
    write_runs(page, 56.0, 800.0, [
        ("Corresponding author: ", BODY, 8.0),
        ("first.author@example.org; first.author.second@example.com", "cour", 8.0),
    ])
    d = _find(analyze_document(doc), "Corresponding author")
    assert d.translate, d.skip


def test_url_only_footnote_in_typewriter_stays_code():
    """URL だけの脚注は（URL が 2 つのスパンに分かれていても）これまでどおり訳さない。"""
    doc = pymupdf.open()
    page = _body_page(doc)
    x = write_runs(page, 56.0, 800.0, [("8 ", BODY, 6.0), ("http://example.org/data/flux_index.", "cour", 8.0)])
    write_runs(page, x, 800.0, [("htm", "cobo", 8.0)])
    d = _find(analyze_document(doc), "example.org")
    assert not d.translate
