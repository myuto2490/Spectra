"""箇条書きの項目を 1 つずつ訳し、式に取り込んだ開き括弧が閉じ括弧と離れないようにする。

箇条書きの 1 つ目と 2 つ目が 1 つの段落にまとまり（"• underconstrained m < n • well-posed m = n"）、1 行だけ残った
3 つ目は数式と判定されて訳されなかった。"K [= G in this case]" の "[" は "=" と 1 つの式になり、"]" が本文に
残って、訳文で括弧の対応が崩れていた。
"""

from spectra.core.classify import BlockStats, DocumentClassifier
from spectra.core.extract import _merge_paragraph_lines
from spectra.core.markup import to_plain
from spectra.core.models import BlockDecision, BlockKind, Line, Span, TextBlock, rect_union
from spectra.core.options import AnalysisOptions
from spectra.core.segment import build_segments, build_unit

TR, TI, TB, SY, MI, RX = "Times-Roman", "Times-Italic", "Times-Bold", "txsy", "rtxmi", "rtxr"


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


def _item(word, sign, base, x1, index):
    return _block(
        _line(
            _span("•", SY, 153.7, 158.7, base),
            _span(" ", TR, 158.7, 161.0, base),
            _span(word, TR, 161.0, x1, base),
            _span(" m", TI, x1, x1 + 10, base),
            _span(f" {sign}", MI, x1 + 10, x1 + 20, base),
            _span(" n", TI, x1 + 20, x1 + 26, base),
        ),
        index=index,
    )


def _items():
    return [
        _item("underconstrained", "<", 656.1, 232.8, 0),
        _item("well-posed", "=", 675.8, 207.9, 1),
        _item("overconstrained", ">", 695.4, 227.5, 2),
    ]


def test_list_items_are_not_joined_into_one_paragraph():
    blocks = _merge_paragraph_lines(_items())
    assert [len(b.lines) for b in blocks] == [1, 1, 1]
    segments = build_segments([(595.0, [BlockDecision(b, BlockKind.BODY) for b in blocks])], body_font=TR)
    assert [to_plain(s.source).split() for s in segments] == [["underconstrained"], ["well-posed"], ["overconstrained"]]


def test_a_one_line_list_item_with_a_formula_is_translated():
    classifier = DocumentClassifier(AnalysisOptions(), 10.0, TR)
    for b in _items():
        assert classifier._skip(b, BlockStats(b, TR), BlockKind.BODY, [], [], False) is None


def test_a_formula_line_is_still_not_translated():
    """箇条書きの記号の無い 1 行の式（"x = y + 1"）は、これまでどおり訳さない。"""
    b = _block(_line(_span("x", TI, 100, 105, 100), _span(" =", RX, 105, 112, 100), _span(" y + 1", TI, 112, 130, 100)))
    classifier = DocumentClassifier(AnalysisOptions(), 10.0, TR)
    assert classifier._skip(b, BlockStats(b, TR), BlockKind.BODY, [], [], False) is not None


def _unit(*spans):
    return build_unit(BlockDecision(_block(_line(*spans)), BlockKind.BODY), 595.0, TR)


def test_an_open_bracket_closed_in_the_text_is_left_in_the_text():
    unit = _unit(
        _span("The inverse of", TR, 138.8, 196.0, 318.9),
        _span(" K", TB, 196.0, 206.0, 318.9),
        _span(" [", TR, 206.0, 212.0, 318.9),
        _span("=", RX, 212.0, 218.0, 318.9),
        _span(" G", TB, 218.0, 228.0, 318.9),
        _span(" in this case] is", TR, 228.0, 287.9, 318.9),
    )
    plain = to_plain(unit.markup)
    assert "[" in plain and "]" in plain
    assert all("[" not in r.text for r in unit.runs.values())


def test_brackets_closed_inside_the_formula_stay_in_it():
    """式の中で閉じる "(θ, φ)" の括弧は、これまでどおり式に含める。"""
    unit = _unit(
        _span("centred about", TR, 50, 110, 100),
        _span(" (", TR, 110, 116, 100),
        _span("θ", MI, 116, 120, 100),
        _span(",", TR, 120, 123, 100),
        _span(" ", MI, 123, 126, 100),
        _span("φ", MI, 126, 131, 100),
        _span("),", TR, 131, 137, 100),
        _span(" the direction (of the ray).", TR, 137, 250, 100),
    )
    assert [r.text for r in unit.runs.values()] == ["(θ, φ)"]
