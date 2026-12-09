"""数式に続く引用番号（"α = 0.6 [38]."）を、数式に取り込まない。

引用番号が " [" "38" "]." と別のスパンに分かれていると、"[" と番号が数式に取り込まれ、訳文で "]" だけが
数式の外に残って括弧が崩れていた。
"""

import pytest

from spectra.core.markup import to_plain
from spectra.core.models import BlockDecision, BlockKind, Line, Span, TextBlock, rect_union
from spectra.core.segment import build_unit

TR, MI, RM = "NimbusRomNo9L-Regu", "CMMI10", "CMR10"


def _span(text, font, x0, x1, base=100.0, size=10.0):
    return Span(text, font, size, 0, 0, (x0, base - size * 0.75, x1, base + size * 0.25), (x0, base))


def _unit(*spans):
    bbox = spans[0].bbox
    for s in spans[1:]:
        bbox = rect_union(bbox, s.bbox)
    block = TextBlock(0, 0, bbox, [Line(list(spans), bbox)])
    return build_unit(BlockDecision(block, BlockKind.BODY), 595.0, TR)


@pytest.mark.parametrize("number", ["38", "3, 7", "3–7"])
def test_a_citation_after_a_formula_stays_outside_it(number):
    unit = _unit(
        _span("and length penalty", TR, 50, 130),
        _span(" α", MI, 130, 138),
        _span(" ", RM, 138, 141),
        _span("=", RM, 141, 149),
        _span(" ", RM, 149, 152),
        _span("0", RM, 152, 157),
        _span(".", MI, 157, 160),
        _span("6", RM, 160, 165),
        _span(" [", TR, 165, 171),
        _span(number, TR, 171, 181),
        _span("]. These were chosen.", TR, 181, 280),
    )
    assert f"[{number}]." in to_plain(unit.markup)
    assert [r.text.replace(" ", "") for r in unit.runs.values()] == ["α=0.6"]
