"""上下に重なる段落の枠の境目と、両端揃えの字の間の広げすぎ。

数式の記号の高い字形の枠で上の段落の矩形が下に伸び、下の段落と重なると、以前は両方の枠を削って、
どちらにも属さない帯ができていた（上の段落は縮み、下の段落は下にずれて、さらに下の段落に接した）。
"""

import pymupdf
import pytest

from spectra.core.fontbook import FontBook
from spectra.core.layout import Frame, layout
from spectra.core.markup import parse
from spectra.core.models import (
    Align,
    BlockKind,
    DocumentAnalysis,
    PageAnalysis,
    Region,
    Segment,
    TextStyle,
)
from spectra.core.options import RenderOptions
from spectra.core.render import Renderer

SIZE, PITCH = 10.0, 12.0


def _style():
    return TextStyle(
        size=SIZE, color=0, bold=False, serif=True, line_pitch=PITCH, first_indent=0.0, align=Align.JUSTIFY
    )


def _segment(sid, rect, index, first_baseline):
    region = Region(0, rect, [rect], _style(), 40, index, first_baseline=first_baseline)
    return Segment(sid, BlockKind.BODY, "x", {}, [region], translated="訳文")


def test_overlapping_paragraphs_share_one_boundary():
    # 上の段落の最終行（ベースライン 140）の矩形が、記号の字形の枠で 150 まで伸びている。下の段落は 144 から
    upper = _segment("p0-b0", (100.0, 100.0, 400.0, 150.0), 0, 108.0)
    lower = _segment("p0-b1", (100.0, 144.0, 400.0, 170.0), 1, 152.0)
    doc = pymupdf.open()
    doc.new_page(width=595, height=842)
    analysis = DocumentAnalysis(
        pages=[PageAnalysis(page=0, width=595, height=842, decisions=[])], segments=[upper, lower], body_size=SIZE
    )
    r = Renderer(doc, analysis, RenderOptions())
    top = r._frames(upper, expand=False)[0].rect
    bottom = r._frames(lower, expand=False)[0].rect
    assert top[3] <= bottom[1]  # 重ならない
    assert bottom[1] == 144.0  # 下の段落は原文の位置から始まる
    assert bottom[1] - top[3] <= 1.0  # 間に、どちらの段落にも属さない帯を作らない


@pytest.fixture(scope="module")
def fonts():
    return FontBook()


def test_a_short_line_before_a_long_formula_is_not_spread_out(fonts):
    """次の行が分けられない長い数式で始まり、行が短く終わるときは、字の間を大きく広げない。"""
    from spectra.core.models import InlinePiece, InlineRun

    formula = InlineRun((InlinePiece("x" * 30, 1.0, 0.0, False, False, 0, True, dx_ratio=0.0),), width_ratio=16.0)
    tokens = parse("ここで値は定数となる。" + '<x id="0"/>' + "が得られる。", {0})
    r = layout(tokens, {0: formula}, [Frame(0, (0.0, 0.0, 200.0, 500.0), _style())], fonts, text_scale=1.0)
    first = sorted((g for g in r.placed if g.run_id is None and g.text.strip()), key=lambda g: (g.y, g.x))
    row = [g for g in first if g.y == first[0].y]
    steps = [b.x - a.x for a, b in zip(row, row[1:])]
    assert max(steps) <= r.scale * SIZE * 1.2
