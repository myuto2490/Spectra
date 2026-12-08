"""式の添字の英単語と、括弧で囲んだ数式の組を、本文として訳文に渡さない。

式の行の下付きの英単語（"dG² normally aligned = dS₁"）が本文として訳されると、訳語が和文の大きさで式の中に
入り、式が崩れる。"(θ, φ)" が "(θ" と "φ" と ")" に分かれると、訳文で語順が変わったときに括弧が崩れる。
"""

from spectra.core.markup import to_plain
from spectra.core.models import BlockDecision, BlockKind, Line, Span, TextBlock, rect_union
from spectra.core.segment import build_unit

TR, TI, TXR, TXMI = "Times-Roman", "Times-Italic", "rtxr", "rtxmi"


def _span(text, font, x0, x1, base, size=10.0):
    return Span(text, font, size, 0, 0, (x0, base - size * 0.75, x1, base + size * 0.25), (x0, base))


def _unit(*spans):
    bbox = spans[0].bbox
    for s in spans[1:]:
        bbox = rect_union(bbox, s.bbox)
    block = TextBlock(0, 0, bbox, [Line(list(spans), bbox)])
    return build_unit(BlockDecision(block, BlockKind.BODY), 595.0, TR)


def _runs(unit):
    return [r.text for r in unit.runs.values()]


def test_an_english_subscript_in_an_equation_line_is_not_translated():
    """下付きの "normally aligned"（字数が多く、段落の字の大きさが添字の大きさになる）を式に含め、訳さない。"""
    unit = _unit(
        _span("normally aligned", TR, 242.7, 290.1, 435.4, size=7.0),
        _span(" ", TXR, 290.1, 293.4, 435.4),
        _span("=", TXR, 293.4, 299.7, 432.5),
        _span(" dS", TI, 299.7, 312.7, 432.5),
        _span(" 1", TR, 312.7, 317.7, 432.5, size=7.0),
    )
    assert unit is None  # 訳す文字が無い（原文のまま残す）


def test_a_variable_with_an_index_is_kept_as_a_formula():
    """ "dS₁"（添字が同じベースラインに小さく組まれた）や "A0" の変数名を、本文として訳文に渡さない。"""
    unit = _unit(
        _span("The two elemental areas", TR, 50, 150, 100),
        _span(" dS", TI, 150, 163, 100),
        _span(" 1", TR, 163, 168, 100, size=7.0),
        _span(" are aligned with the axis.", TR, 168, 280, 100),
    )
    assert to_plain(unit.markup).replace("  ", " ") == "The two elemental areas are aligned with the axis."
    assert [r.replace(" ", "") for r in _runs(unit)] == ["dS1"]


def test_a_parenthesised_pair_stays_one_formula():
    """ "(θ, φ)" の "," と ")" を式に含め、"(θ" と "φ" に分けない。"""
    unit = _unit(
        _span("the solid angle centred about", TR, 50, 180, 100),
        _span(" (", TR, 180, 186, 100),
        _span("θ", TXMI, 186, 190, 100),
        _span(",", TR, 190, 193, 100),
        _span(" ", TXMI, 193, 196, 100),
        _span("φ", TXMI, 196, 201, 100),
        _span("),", TR, 201, 207, 100),
        _span(" the direction of the ray.", TR, 207, 300, 100),
    )
    assert _runs(unit) == ["(θ, φ)"]
    assert to_plain(unit.markup).endswith(", the direction of the ray.")


def test_a_comma_after_a_formula_in_a_sentence_is_still_text():
    """括弧の中でも、閉じる前に英単語が来る "(x, which is …)" の "," は文の区切り（訳す）。"""
    unit = _unit(
        _span("the value", TR, 50, 90, 100),
        _span(" (", TR, 90, 96, 100),
        _span("x", TXMI, 96, 101, 100),
        _span(",", TR, 101, 104, 100),
        _span(" which is small)", TR, 104, 180, 100),
        _span(" is used.", TR, 180, 220, 100),
    )
    assert ", which is small) is used." in to_plain(unit.markup)


def test_small_text_without_math_is_still_translated():
    """数式の無い小さな字の段落（図の説明など）は、ベースラインが揃わなくても訳す。"""
    unit = _unit(
        _span("Measured values", TR, 50, 110, 100, size=7.0),
        _span(" at noon", TI, 110, 140, 101.5, size=7.0),
        _span(" are shown.", TR, 140, 180, 100, size=7.0),
    )
    assert to_plain(unit.markup) == "Measured values at noon are shown."
