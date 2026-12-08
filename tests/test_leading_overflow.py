"""段落中の数式のために行間を広げても、段落の最後の行を、広げない場合より下に出さない（次の段落に重ねない）。"""

import pytest

from spectra.core.fontbook import FontBook
from spectra.core.layout import ASCENT, Frame, _frame_capacity, layout
from spectra.core.markup import parse
from spectra.core.models import Align, InlinePiece, InlineRun, TextStyle

SIZE, PITCH = 10.0, 12.0
TEXT = "本研究では、大規模な言語モデルを用いて論文の翻訳精度を評価した。その結果、提案手法は既存手法よりも高い性能を示した。"


@pytest.fixture(scope="module")
def fonts():
    return FontBook()


def _style():
    return TextStyle(size=SIZE, color=0, bold=False, serif=True, line_pitch=PITCH, first_indent=0.0, align=Align.JUSTIFY)


def _low_run():
    """下に深く届く要素（分数の分母のようなもの）。行間を 3.6pt ほど広げれば足りる。"""
    return InlineRun((InlinePiece("2", 0.7, -0.4, False, False, 0, True, dx_ratio=0.0),), width_ratio=0.4)


def _tokens():
    return parse(TEXT + '<x id="0"/>' + TEXT, {0})


def _rows(result):
    return sorted({round(g.y, 3) for g in result.placed if g.run_id is None})


def _grid_bottom(frame: Frame, size: float, pitch: float) -> float:
    """行間を広げない場合に、最後の行のベースラインが来うるいちばん下の位置。"""
    return frame.rect[1] + ASCENT * size + (_frame_capacity(frame, size, pitch) - 1) * pitch


def test_spread_lines_stay_above_the_last_line_of_the_frame(fonts):
    roomy = layout(_tokens(), {0: _low_run()}, [Frame(0, (0.0, 0.0, 200.0, 500.0), _style())], fonts, text_scale=1.0)
    n = len(_rows(roomy))
    # 枠の容量はちょうど n 行。最後の行の下に、行間を広げる分（3.6pt ほど）より少し大きい 3.8pt の余りがある
    frame = Frame(0, (0.0, 0.0, 200.0, (n - 1) * PITCH + 0.75 * SIZE + 3.8), _style())
    assert _frame_capacity(frame, SIZE, PITCH) == n
    r = layout(_tokens(), {0: _low_run()}, [frame], fonts, text_scale=1.0)
    assert r.fits
    size = r.scale * SIZE
    pitch = PITCH * r.scale
    assert max(_rows(r)) <= _grid_bottom(frame, size, pitch) + 0.01


def test_ordinary_subscripts_do_not_spread_lines(fonts):
    """CH₄ のような普通の下付き文字・上付き文字では、行間を広げない。"""
    sub = InlineRun(
        (
            InlinePiece("CH", 1.0, 0.0, False, False, 0, False, dx_ratio=0.0),
            InlinePiece("4", 0.7, -0.15, False, False, 0, False, dx_ratio=1.4),
        ),
        width_ratio=1.8,
    )
    sup = InlineRun((InlinePiece("2", 0.7, 0.35, False, False, 0, True, dx_ratio=0.0),), width_ratio=0.4)
    tokens = parse(TEXT + '<x id="0"/>' + TEXT + '<x id="1"/>' + TEXT, {0, 1})
    r = layout(tokens, {0: sub, 1: sup}, [Frame(0, (0.0, 0.0, 200.0, 500.0), _style())], fonts, text_scale=1.0)
    rows = _rows(r)
    assert all(b - a == pytest.approx(PITCH) for a, b in zip(rows, rows[1:]))
