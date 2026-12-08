"""2 段組のページで、1 行の訳文の枠を段の間の余白まで広げない（paper.pdf の 11 ページの表の見出しなど）。"""

import pymupdf
from pdf_factory import BODY, LOREM, write_paragraph

from spectra.core.pipeline import TranslationJob
from spectra.translate.dummy import DummyTranslator

LABEL = "Protosolar Enhancement"


def _page(two_columns: bool) -> bytes:
    """左の段の右端に寄せた 1 行（表の列の見出し）。その高さの右側は空いている。"""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    right = 294 if two_columns else 560
    write_paragraph(page, (43, right), 90, LOREM, 8)
    width = pymupdf.get_text_length(LABEL, BODY, 8)
    page.insert_text((right - width, 220), LABEL, fontname=BODY, fontsize=8)
    write_paragraph(page, (43, right), 260, LOREM, 8)
    if two_columns:
        write_paragraph(page, (318, 567), 300, LOREM, 8)  # 右の段は、見出しの高さより下から
        write_paragraph(page, (318, 567), 450, LOREM, 8)
    return doc.tobytes()


def _label_extent(two_columns: bool) -> float:
    job = TranslationJob(_page(two_columns), DummyTranslator(), None, verify=False)
    result = job.run()
    seg = next(s for s in job.analyze().segments if s.source.strip() == LABEL)
    rects = [r for sid, _, r, _ in result.render.drawn[0] if sid == seg.id]
    assert rects
    return max(r[2] for r in rects)


def test_one_line_translation_in_the_left_column_does_not_spread_into_the_gutter():
    assert _label_extent(two_columns=True) <= 294 + 0.5


def test_one_line_translation_on_a_single_column_page_still_widens():
    assert _label_extent(two_columns=False) > 294 + 0.5  # 1 段組のページでは、これまでどおり右に広げる
