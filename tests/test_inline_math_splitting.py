"""段落中の数式を、数の途中や項の手前で切らずに 1 つの数式として訳文に渡す。

数式の一部（"75"、"0"、"ln"、")"）が本文として訳文に渡ると、訳で語順が変わったときに数式から離れて置かれる。
"""

import re

from spectra.core.extract import _merge_visual_lines, _split_block
from spectra.core.markup import to_plain
from spectra.core.models import BlockDecision, BlockKind, Line, Span, TextBlock, rect_union
from spectra.core.segment import build_segments, build_unit

RM, MI, SY, BX, SUB = "CMR10", "CMMI10", "CMSY10", "CMBX10", "CMMI7"
TR, TI, TXR, TXMI, TXSY = "Times-Roman", "Times-Italic", "rtxr", "rtxmi", "txsy"


def _span(text, font, x0, x1, base, size=10.0):
    return Span(text, font, size, 0, 0, (x0, base - size * 0.75, x1, base + size * 0.25), (x0, base))


def _line(*spans):
    bbox = spans[0].bbox
    for s in spans[1:]:
        bbox = rect_union(bbox, s.bbox)
    return Line(list(spans), bbox)


def _block(*lines, index=0):
    bbox = lines[0].bbox
    for ln in lines[1:]:
        bbox = rect_union(bbox, ln.bbox)
    return TextBlock(0, index, bbox, list(lines))


def _unit(*spans):
    return build_unit(BlockDecision(_block(_line(*spans)), BlockKind.BODY), 595.0, TR)


def _runs(unit):
    return [" ".join(r.text.split()) for r in unit.runs.values()]


def test_a_decimal_number_is_not_cut_at_the_point():
    """ "g = −0.75" の "75" を本文として切り離さない（小数点だけ数式のフォントで組まれた PDF）。"""
    unit = _unit(
        _span("The phase functions for", TR, 50, 150, 100),
        _span(" g", TI, 150, 158, 100),
        _span(" ", TXR, 158, 161, 100),
        _span("=", TXR, 161, 168, 100),
        _span(" ", TXSY, 168, 171, 100),
        _span("−", TXSY, 171, 177, 100),
        _span("0", TR, 177, 182, 100),
        _span(".", TXMI, 182, 185, 100),
        _span("75, 0 and 0.75 are compared.", TR, 185, 300, 100),
    )
    assert not re.search(r"/>\s*75", unit.markup)
    assert any(r.replace(" ", "") == "g=−0.75" for r in _runs(unit))


def test_terms_after_an_arrow_stay_with_the_formula():
    """ "ωl → 0 as l → ∞" の "0" と "l" を、矢印と同じ数式に含める（"as" は訳す）。"""
    unit = _unit(
        _span("so", TR, 50, 60, 100),
        _span(" ", TR, 60, 63, 100),
        _span("that", TR, 63, 78, 100),
        _span(" ", TXMI, 78, 81, 100),
        _span("ω", TXMI, 81, 88, 100),
        _span("l", TI, 88, 90, 101.5, size=7.0),
        _span(" ", TXSY, 90, 94, 101.5),
        _span("→", TXSY, 94, 104, 100),
        _span("0", TR, 107, 112, 100),
        _span(" ", TR, 112, 115, 100),
        _span("as", TR, 115, 123, 100),
        _span(" ", TI, 123, 126, 100),
        _span("l", TI, 126, 129, 100),
        _span(" ", TXSY, 129, 133, 100),
        _span("→∞", TXSY, 133, 155, 100),
        _span(".", TR, 155, 158, 100),
        _span(" Similarly the terms decrease.", TR, 158, 280, 100),
    )
    plain = to_plain(unit.markup)
    assert " as " in plain and "0" not in plain
    runs = [r.replace(" ", "") for r in _runs(unit)]
    assert "ωl→0" in runs and "l→∞" in runs


def test_a_function_name_and_a_closing_paren_stay_in_the_formula():
    """ "l > −1/ ln g" の "ln" と、"(< 1)" の ")" を、本文として訳文に渡さない。"""
    unit = _unit(
        _span("For higher values of", TR, 50, 130, 100),
        _span(" g", TI, 130, 138, 100),
        _span(" (", TR, 138, 144, 100),
        _span("<", TXMI, 144, 150, 100),
        _span(" ", TR, 150, 154, 100),
        _span("1) the terms grow for", TR, 154, 230, 100),
        _span(" ", TI, 230, 233, 100),
        _span("l", TI, 233, 236, 100),
        _span(" ", TXMI, 236, 240, 100),
        _span(">", TXMI, 240, 246, 100),
        _span(" ", TXSY, 246, 250, 100),
        _span("−", TXSY, 250, 256, 100),
        _span("1", TR, 256, 261, 100),
        _span("/", TXMI, 261, 265, 100),
        _span(" ln", TR, 265, 275, 100),
        _span(" g", TI, 275, 282, 100),
        _span(" and then fall.", TR, 282, 340, 100),
    )
    plain = to_plain(unit.markup)
    assert " ln" not in plain and ")" not in plain
    assert "the terms grow for" in plain and "and then fall" in plain


def test_a_number_written_in_words_is_still_translated():
    """数式に接していない数や英単語（"for 3 days"）は、本文として訳す。"""
    unit = _unit(
        _span("The flux", TR, 50, 85, 100),
        _span(" F", TI, 85, 97, 100),
        _span(" was measured for 3 days.", TR, 97, 200, 100),
    )
    assert "for 3 days" in to_plain(unit.markup)


def test_the_next_line_start_is_not_pulled_into_the_line_above():
    """上の行の下付きの添字と次の行の行頭（"r²"）が 1 行として返されても、次の行の文字は次の行に置く。"""
    above = _line(
        _span("t", MI, 50, 54, 100),
        _span(" →", SY, 58, 70, 100),
        _span(" T and a sequence of balls such that", RM, 70, 300, 100),
    )
    # PDF が返す 1 行: 上の行の添字 "k" と、次の行の行頭の "r" と上付きの "2"
    mixed = _line(
        _span("k", SUB, 54, 58, 102, size=7.0),
        _span("r", MI, 50, 55, 114),
        _span("2", "CMR7", 55, 59, 110, size=7.0),
    )
    below = _line(_span("/t is bounded and the curvature is small.", RM, 60, 300, 114))
    lines = _merge_visual_lines([above, mixed, below])
    texts = [ln.text for ln in lines]
    assert texts[0] == "tk → T and a sequence of balls such that"
    assert texts[1] == "r2/t is bounded and the curvature is small."


def test_a_bold_run_in_heading_starts_a_new_paragraph():
    """前の段落の最終行が短く終わり、字下げされた太字の "Theorem." で始まる行は、別の段落にする。"""
    body = [
        _line(_span("Let the metric be a smooth solution of the flow on the whole interval and", RM, 50, 300, 100)),
        _line(_span("we say that it is locally collapsing at the time.", RM, 50, 240, 112)),
        _line(
            _span("Theorem.", BX, 62, 100, 124),
            _span(" If the manifold is closed and the time is finite,", RM, 100, 300, 124),
        ),
        _line(_span("then the metric is not locally collapsing.", RM, 50, 220, 136)),
    ]
    parts = _split_block(body)
    assert [len(p) for p in parts] == [2, 2]


def test_a_paragraph_below_a_tall_line_is_not_joined_to_it():
    """添字で高くなった最終行のため、次の段落と上下が少し重なっても、同じ段の次の段落は 1 つにまとめない。"""
    first = _block(
        _line(_span("Let the metric be a smooth solution of the flow on the whole interval and", RM, 50, 300, 100)),
        _line(
            _span("we say that the ratio ", RM, 50, 140, 112),
            _span("r", MI, 140, 145, 112),
            _span("2", "CMR7", 145, 149, 108, size=7.0),
        ),
        _line(_span("k", SUB, 145, 149, 118, size=7.0)),  # 下付きの添字で、ブロックの下端が次の行の上端より下になる
        index=0,
    )
    second = _block(
        _line(
            _span("M", MI, 62, 70, 124), _span(" is closed and the time is finite, then the flow is", RM, 70, 300, 124)
        ),
        _line(_span("not locally collapsing.", RM, 50, 150, 136)),
        index=1,
    )
    assert second.bbox[1] < first.bbox[3]
    decisions = [BlockDecision(first, BlockKind.BODY), BlockDecision(second, BlockKind.BODY)]
    segments = build_segments([(595.0, decisions)], body_font=RM)
    assert len(segments) == 2


def test_a_hanging_indent_item_is_still_joined_to_its_first_line():
    """項目の 1 行目（右端まで届く）と、字下げされた続きの行が別のブロックでも、1 つの段落として訳す。"""
    first = _block(
        _line(
            _span("Impact broadening:", "Times-Bold", 50, 140, 100),
            _span(" The collision of other particles with the par-", TR, 140, 300, 100),
        ),
        index=0,
    )
    second = _block(
        _line(_span("ticle interrupts the emission process for a short period of", TR, 75, 300, 108)),
        _line(_span("time.", TR, 75, 100, 120)),
        index=1,
    )
    assert second.bbox[1] < first.bbox[3]
    decisions = [BlockDecision(first, BlockKind.BODY), BlockDecision(second, BlockKind.BODY)]
    segments = build_segments([(595.0, decisions)], body_font=TR)
    assert len(segments) == 1
    assert "particle interrupts" in to_plain(segments[0].source)
