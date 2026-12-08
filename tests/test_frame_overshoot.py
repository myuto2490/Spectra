"""段落の最後の行を、枠の下端より下の空きの分しかはみ出させない（すぐ下の段落の 1 行目に重ねない）。

枠は原文の行の矩形で、和文の字（高さ 1 em）を同じ行送りで並べると最後の行が少し下にはみ出す。以前は
下に何があっても 0.25 em まではみ出してよいとしていたため、すぐ下に次の段落がある 1 行の段落を 2 行に
縮めて組むと、2 行目が次の段落の 1 行目に重なっていた。
"""

import pymupdf
import pytest

from spectra.core.fontbook import FontBook
from spectra.core.layout import Frame, _frame_capacity, layout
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
TEXT = "ここで、事前の値は観測より前に分かっている状態の推定値であり、その誤差の共分散を用いて重みを決める。"


@pytest.fixture(scope="module")
def fonts():
    return FontBook()


def _style():
    return TextStyle(
        size=SIZE, color=0, bold=False, serif=True, line_pitch=PITCH, first_indent=0.0, align=Align.JUSTIFY
    )


def test_capacity_counts_the_overshoot_only_into_free_room():
    # 2 行目の字の下端は 1 行目の上端から 22pt。枠の高さ 20pt なら 2pt（0.2 em）はみ出す
    rect = (0.0, 0.0, 200.0, 20.0)
    assert _frame_capacity(Frame(0, rect, _style()), SIZE, PITCH) == 2
    assert _frame_capacity(Frame(0, rect, _style(), room_below=2.5), SIZE, PITCH) == 2
    assert _frame_capacity(Frame(0, rect, _style(), room_below=0.0), SIZE, PITCH) == 1


def test_last_line_stays_inside_a_frame_with_nothing_free_below(fonts):
    frame = Frame(0, (0.0, 0.0, 300.0, 20.0), _style(), room_below=0.0)
    r = layout(parse(TEXT, set()), {}, [frame], fonts, text_scale=1.0)
    assert r.fits
    assert r.used[0][1][3] <= frame.rect[3] + 1e-6


def _region(rect, block_index, n_lines):
    lines = [(rect[0], rect[1] + k * PITCH, rect[2], rect[1] + k * PITCH + SIZE) for k in range(n_lines)]
    return Region(0, rect, lines, _style(), 40, block_index, first_baseline=rect[1] + 8.0)


def test_a_one_line_paragraph_does_not_run_into_the_next_paragraph():
    """1 行の段落（下端 111.6）のすぐ下（111.9）から次の段落が始まる。訳文を 2 行に組んでも、次の段落に重ねない。"""
    doc = pymupdf.open()
    doc.new_page(width=595, height=842)
    upper = Segment(
        "p0-b0", BlockKind.BODY, "x", {}, [_region((100.0, 100.0, 400.0, 111.6), 0, 1)], translated=TEXT * 2
    )
    lower = Segment(
        "p0-b1", BlockKind.BODY, "y", {}, [_region((100.0, 111.9, 400.0, 146.0), 1, 3)], translated=TEXT * 3
    )
    analysis = DocumentAnalysis(
        pages=[PageAnalysis(page=0, width=595, height=842, decisions=[])], segments=[upper, lower], body_size=SIZE
    )
    r = Renderer(doc, analysis, RenderOptions()).layout_segment(upper)
    assert r.fits and r.line_count == 2
    assert r.used[0][1][3] <= lower.regions[0].rect[1] + 1e-6
