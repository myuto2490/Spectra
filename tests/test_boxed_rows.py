"""枠で囲んだ表の行（"Set 1: …" のように太字のラベルで始まる行）を、行ごとに枠の中へ訳す（1503.02531 の 6 ページの表 2 など）。

dvips で作った PDF は、枠の線を 1×1 の画像を引き伸ばして描くので、get_drawings には現れない。
"""

import pymupdf
from pdf_factory import BODY, BOLD

from spectra.core.pipeline import TranslationJob
from spectra.translate.dummy import DummyTranslator

ROWS = [
    ("Set 1:", "tea party; easter; bridal shower; baby shower; easter bunny; ..."),
    ("Set 2:", "bridge; cable stayed bridge; suspension bridge; viaduct; chimney; ..."),
    ("Set 3:", "toyota corolla; opel signum; opel astra; mazda familia; ..."),
]
BOX = (150.0, 92.0, 462.0, 130.0)  # 枠の線の外側（左, 上, 右, 下）
PITCH = 12.0
ROW_BOTTOM = 105.3  # 1 行だけの枠の下端（線は 104.9〜105.3。行の文字の範囲の下端 105.07 をまたぐ）


def _rule(page: pymupdf.Page, rect: tuple[float, float, float, float]) -> None:
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 1, 1), False)
    pix.clear_with(0)
    page.insert_image(pymupdf.Rect(rect), pixmap=pix, keep_proportion=False)


def _page() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    x0, y0, x1, y1 = BOX
    for rect in [(x0, y0, x1, y0 + 0.4), (x0, y1 - 0.4, x1, y1), (x0, y0, x0 + 0.4, y1), (x1 - 0.4, y0, x1, y1)]:
        _rule(page, rect)
    for i, (label, text) in enumerate(ROWS):
        y = y0 + 10 + i * PITCH
        page.insert_text((x0 + 6, y), label, fontname=BOLD, fontsize=9)
        width = pymupdf.get_text_length(label + " ", "Times-Bold", 9)
        page.insert_text((x0 + 6 + width, y), text, fontname=BODY, fontsize=9)
    page.insert_text((200, y1 + 14), "Table 2: Example classes from clusters computed by our algorithm.", fontname=BODY, fontsize=10)
    return doc.tobytes()


def _row_rects():
    job = TranslationJob(_page(), DummyTranslator(), None, verify=False)
    result = job.run()
    segs = job.analyze().segments
    rows = {}
    for label, _ in ROWS:
        matched = [s for s in segs if label in s.source]
        assert len(matched) == 1, f"{label} は 1 つの段落に入る"
        rows[label] = matched[0]
    return rows, {label: [r for sid, _, r, _ in result.render.drawn[0] if sid == s.id] for label, s in rows.items()}


def test_rows_starting_with_bold_labels_are_translated_one_by_one():
    rows, _ = _row_rects()
    assert len({s.id for s in rows.values()}) == len(ROWS)  # 行がつながって 1 つの訳にならない


def test_boxed_rows_are_left_aligned_and_stay_inside_the_image_drawn_box():
    _, rects = _row_rects()
    x0, y0, x1, y1 = BOX
    lefts = []
    for label, rs in rects.items():
        assert rs, label
        lefts.append(min(r[0] for r in rs))
        assert min(r[0] for r in rs) >= x0 and max(r[2] for r in rs) <= x1, label  # 左右の線をまたがない
        assert max(r[3] for r in rs) <= y1 + 0.5, label  # 下の線をまたがない
    assert max(lefts) - min(lefts) < 1.0  # 行頭が揃う（中央揃えにしない）


def _one_row_page(text: str) -> bytes:
    """枠の中に、ページの中央に置いた 1 行だけ。枠の下（表の見出しの上）は空いている。

    枠の下の線は、行の文字の範囲（下端は字の降りる部分まで）の下端に重なる（原文の表と同じ）。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    label = "Set 1:"
    width = pymupdf.get_text_length(label + " ", "Times-Bold", 9) + pymupdf.get_text_length(text, "Times-Roman", 9)
    left = (612 - width) / 2
    x0, y0, x1, y1 = left - 6, 92.0, left + width + 6, ROW_BOTTOM
    for rect in [(x0, y0, x1, y0 + 0.4), (x0, y1 - 0.4, x1, y1), (x0, y0, x0 + 0.4, y1), (x1 - 0.4, y0, x1, y1)]:
        _rule(page, rect)
    page.insert_text((left, y0 + 10), label, fontname=BOLD, fontsize=9)
    page.insert_text((left + pymupdf.get_text_length(label + " ", "Times-Bold", 9), y0 + 10), text, fontname=BODY, fontsize=9)
    page.insert_text((200, y1 + 24), "Table 2: Example classes from clusters computed by our algorithm.", fontname=BODY, fontsize=10)
    return doc.tobytes()


def _one_row(text: str):
    job = TranslationJob(_one_row_page(text), DummyTranslator(), None, verify=False)
    result = job.run()
    seg = next(s for s in job.analyze().segments if "Set 1:" in s.source)
    rects = [r for sid, _, r, _ in result.render.drawn[0] if sid == seg.id]
    assert rects
    return seg.regions[0].rect, rects


def test_centered_row_starting_with_a_bold_label_keeps_its_left_edge():
    source, rects = _one_row("bridge; viaduct; chimney; ...")
    assert min(r[0] for r in rects) >= source[0] - 0.5  # 中央揃えにして左へずらさない


def test_long_boxed_row_does_not_cross_the_bottom_line_of_the_box():
    _, rects = _one_row("toyota corolla; opel signum; opel astra; mazda familia; nissan; honda; ...")
    assert max(r[3] for r in rects) <= ROW_BOTTOM + 0.5  # 枠の下の線より下に行を足さない
