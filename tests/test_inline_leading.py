"""段落中の分数のように上下にはみ出す数式がある行は、前後の行との間を広げて、訳文の字に重ねない。"""

import pytest

from spectra.core.fontbook import FontBook
from spectra.core.layout import ASCENT, DESCENT, Frame, layout
from spectra.core.markup import parse
from spectra.core.models import Align, InlinePiece, InlineRun, TextStyle

SIZE, PITCH = 10.0, 12.0
TEXT = "本研究では、大規模な言語モデルを用いて論文の翻訳精度を評価した。その結果、提案手法は既存手法よりも高い性能を示した。"


@pytest.fixture(scope="module")
def fonts():
    return FontBook()


def _style():
    return TextStyle(size=SIZE, color=0, bold=False, serif=True, line_pitch=PITCH, first_indent=0.0, align=Align.JUSTIFY)


def _fraction():
    """分子 "1" と分母 "2"（横線は字形を持たない）。"""
    return InlineRun(
        (
            InlinePiece("1", 0.7, 0.55, False, False, 0, True, dx_ratio=0.0),
            InlinePiece("2", 0.7, -0.45, False, False, 0, True, dx_ratio=0.0),
        ),
        width_ratio=0.5,
    )


def _layout(fonts, height=500.0):
    tokens = parse(TEXT + '<x id="0"/>' + TEXT * 2, {0})
    frame = Frame(page=0, rect=(0.0, 0.0, 200.0, height), style=_style())
    return layout(tokens, {0: _fraction()}, [frame], fonts, text_scale=1.0)


def _baselines(result):
    return sorted({round(g.y, 2) for g in result.placed if g.run_id is None})


def test_lines_around_a_fraction_do_not_touch_it(fonts):
    r = _layout(fonts)
    assert r.fits and r.scale == pytest.approx(1.0)
    num = next(g for g in r.placed if g.text == "1")
    den = next(g for g in r.placed if g.text == "2")
    rows = _baselines(r)
    own = min(rows, key=lambda y: abs(y - (num.y + den.y) / 2))
    i = rows.index(own)
    above, below = rows[i - 1], rows[i + 1]
    size = r.scale * SIZE
    # 前の行の字の下端と分子の上端、分母の下端と次の行の字の上端の間に、字の 1 割の空きがある
    assert (num.y - num.size * 0.8) - (above + DESCENT * size) >= size * 0.1 - 0.01
    assert (below - ASCENT * size) - (den.y + den.size * 0.25) >= size * 0.1 - 0.01


def test_only_the_lines_next_to_the_fraction_are_spread(fonts):
    r = _layout(fonts)
    rows = _baselines(r)
    steps = [round(b - a, 2) for a, b in zip(rows, rows[1:])]
    assert sum(1 for s in steps if s > PITCH + 0.01) >= 1  # 分数の行の前後だけ広がる
    assert sum(1 for s in steps if s == pytest.approx(PITCH)) >= len(steps) - 2  # ほかの行は元の行送りのまま


def test_spread_lines_never_leave_the_frame(fonts):
    """広げた分で枠に収まらなければ、段落全体を縮めて枠の中に収める（はみ出して次の段落に重ねない）。

    枠の容量の基準（_frame_capacity）は、最後の行のベースラインが枠の下端を字の 0.13 まで越えることを許す。
    """
    plain = layout(parse(TEXT * 3, set()), {}, [Frame(0, (0.0, 0.0, 200.0, 500.0), _style())], fonts, text_scale=1.0)
    rows = len(_baselines(plain))
    height = ASCENT * SIZE + (rows - 1) * PITCH + DESCENT * SIZE  # 行間を広げなければちょうど収まる高さ
    r = _layout(fonts, height)
    assert r.fits
    for g in r.placed:
        assert g.y <= height + (ASCENT - 0.75) * SIZE + 0.01


def test_a_small_fraction_keeps_its_size(fonts):
    """前後の行との間は行間で空けるので、少し背の高い分数（上 1.1 字・下 0.55 字に届く）を縮めない。"""
    run = InlineRun(
        (
            InlinePiece("1", 0.75, 0.55, False, False, 0, True, dx_ratio=0.0),
            InlinePiece("2", 0.75, -0.4, False, False, 0, True, dx_ratio=0.0),
        ),
        width_ratio=0.5,
    )
    tokens = parse(TEXT + '<x id="0"/>' + TEXT, {0})
    r = layout(tokens, {0: run}, [Frame(0, (0.0, 0.0, 200.0, 500.0), _style())], fonts, text_scale=1.0)
    num = next(g for g in r.placed if g.text == "1")
    assert num.size == pytest.approx(0.75 * SIZE)
