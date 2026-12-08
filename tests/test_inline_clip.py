"""段落中の数式を移すとき、字形の枠が原文の隣の行まで伸びていても、隣の行の字を一緒に移さない。"""

import pymupdf

from spectra.core.extract import TEXT_FLAGS
from spectra.core.layout import PlacedRun
from spectra.core.models import InlinePiece, InlineRun
from spectra.core.render import Renderer

BASE = 10.0


def _source():
    """大きな括弧（字形の枠が下の行まで伸びる）と、その真下の次の行の語 "ear"（x の高さの字だけ）を置いたページ。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((100, 100), "(", fontsize=60, fontname="tiro")
    page.insert_text((100, 117), "ear", fontsize=BASE, fontname="tiro")
    return doc


def _paren_span(doc):
    for b in doc[0].get_text("dict", flags=TEXT_FLAGS)["blocks"]:
        for ln in b.get("lines", ()):
            for s in ln["spans"]:
                if s["text"].strip() == "(":
                    return s
    raise AssertionError("no paren")


def _renderer(source):
    r = Renderer.__new__(Renderer)
    r.source = source
    r.doc = pymupdf.open()
    r._extent = {}
    r._run_lines = {}
    r._source_glyphs = {}
    r._scanned = {0: False}
    return r


def _text(page, rect):
    """rect の中に字形の中心がある文字。"""
    r = pymupdf.Rect(rect)
    out = []
    for b in page.get_text("rawdict", flags=TEXT_FLAGS)["blocks"]:
        for ln in b.get("lines", ()):
            for s in ln["spans"]:
                for c in s["chars"]:
                    x0, y0, x1, y1 = c["bbox"]
                    if c["c"].strip() and r.contains(pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)):
                        out.append(c["c"])
    return "".join(out)


def test_the_glyph_box_of_the_formula_reaches_the_next_line():
    """前提: 括弧の字形の枠（文字の範囲）は、次の行の "ear" の字形まで含む。"""
    src = _source()
    span = _paren_span(src)
    assert "ear" in _text(src[0], span["bbox"])


def test_a_moved_formula_does_not_carry_the_next_line_with_it():
    src = _source()
    span = _paren_span(src)
    x0, _, _, _ = span["bbox"]
    run = InlineRun(
        (InlinePiece("(", 6.0, 0.0, False, False, 0, True, 0.0),),
        width_ratio=(span["bbox"][2] - x0) / BASE,
        page=0,
        bbox=tuple(span["bbox"]),
        origin=(x0, span["origin"][1]),
        base_size=BASE,
    )
    r = _renderer(src)
    out = r.doc.new_page(width=300, height=300)
    pr = PlacedRun(0, 0, 50.0, 200.0, 1.0)
    r._transplant(out, run, pr, {})
    moved = _text(out, out.rect)
    assert "(" in moved  # 数式そのものは移る
    assert not any(c in moved for c in "ear")  # 隣の行の字は移らない


def test_a_formula_is_not_cut_when_its_glyphs_cannot_be_matched():
    """要素と一致するスパンが見つからないときは、これまでどおり文字の範囲で切り抜く（数式を欠けさせない）。"""
    src = _source()
    span = _paren_span(src)
    run = InlineRun(
        (InlinePiece("[", 6.0, 0.0, False, False, 0, True, 0.0),),
        width_ratio=1.0,
        page=0,
        bbox=tuple(span["bbox"]),
        origin=(span["bbox"][0], span["origin"][1]),
        base_size=BASE,
    )
    assert _renderer(src)._clip_box(run) == tuple(span["bbox"])
