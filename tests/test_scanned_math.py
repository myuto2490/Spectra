"""スキャンした論文で、本文とひと続きに OCR された独立数式を保護する。"""

import pymupdf

from spectra.core.pipeline import TranslationJob
from spectra.translate.dummy import DummyTranslator


def test_scanned_equation_with_large_space_and_fraction():
    src = pymupdf.open()
    original = src.new_page(width=320, height=240)
    before = "We compute the velocity using the following formula."
    after = "where the speed is measured in the local frame."
    x = 36
    formula = "v(x) = sin(x) + cos(x)"
    gap = x + pymupdf.get_text_length(formula, fontname="tiro", fontsize=10)
    lines = [
        (x, 74, before, 10),
        (x, 92, formula, 10),
        (gap, 92, " " * 8, 70),  # 式番号の前の空白だけが数行分の高さを持つ
        (gap + 140, 92, "( 12 )", 10),
        (87, 103, "L n dxdy", 10),  # 分母は別の行
        (x, 122, after, 10),
        (x, 134, "This result is consistent with Eq. (12).", 10),
    ]
    doc = pymupdf.open()
    page = doc.new_page(width=320, height=240)
    for p, mode in ((original, 0), (page, 3)):
        for left, y, text, size in lines:
            p.insert_text((left, y), text, fontname="tiro", fontsize=size, render_mode=mode)
    original.draw_line((83, 94), (129, 94))
    page.insert_image(page.rect, pixmap=original.get_pixmap(dpi=144), overlay=False)

    job = TranslationJob(doc.tobytes(), DummyTranslator())
    analysis = job.analyze()
    texts = " ".join(s.source for s in analysis.segments)
    assert before in texts and after in texts
    assert "consistent" in texts
    assert "sin(x)" not in texts and "dxdy" not in texts
    result = job.run()
    assert result.qa.ok
    translated = pymupdf.open(stream=result.pdf, filetype="pdf")
    assert "擬似" in translated[0].get_text()
    clip = pymupdf.Rect(34, 82, 290, 105)
    assert translated[0].get_pixmap(clip=clip, dpi=144).samples == page.get_pixmap(clip=clip, dpi=144).samples
