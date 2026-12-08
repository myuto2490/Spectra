"""原文フォントの判定を、合成 PDF と解析の入口で確かめる。"""

from io import BytesIO

import pymupdf
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from spectra.core.analysis import analyze_document
from spectra.core.models import SkipReason

_PROSE = (
    "The detector records faint signals from distant clouds.",
    "Independent measurements confirm a gradual change in temperature.",
    "These results explain why the measured brightness varies over time.",
)


def _font_data(name, chars="", *, fixed=False):
    """名前と送り幅を制御できる、OS に依存しない小さな TrueType フォント。"""
    chars = sorted(set(chars) | {chr(code) for code in range(32, 127)})
    cmap = {ord(char): f"uni{ord(char):04X}" for char in chars}
    glyph_order = [".notdef", *cmap.values()]
    glyphs = {}
    metrics = {}
    for index, name_in_font in enumerate(glyph_order):
        pen = TTGlyphPen(None)
        if name_in_font not in (".notdef", "uni0020"):
            pen.moveTo((30, 0))
            pen.lineTo((340, 0))
            pen.lineTo((340, 600))
            pen.lineTo((30, 600))
            pen.closePath()
        glyphs[name_in_font] = pen.glyph()
        metrics[name_in_font] = (600 if fixed else 420 + 50 * (index % 5), 30)

    font = FontBuilder(1000, isTTF=True)
    font.setupGlyphOrder(glyph_order)
    font.setupCharacterMap(cmap)
    font.setupGlyf(glyphs)
    font.setupHorizontalMetrics(metrics)
    font.setupHorizontalHeader(ascent=800, descent=-200)
    font.setupNameTable({"familyName": name, "styleName": "Regular", "psName": name})
    font.setupOS2()
    # 固定ピッチの名前やフラグを知らなくても、送り幅から判定できることを確かめる。
    font.setupPost(isFixedPitch=0)
    output = BytesIO()
    font.save(output)
    return output.getvalue()


def _insert_font(page, name, chars="", *, fixed=False, descriptor_flags=None):
    xref = page.insert_font(fontname=name, fontbuffer=_font_data(name, chars, fixed=fixed))
    if descriptor_flags is not None:
        doc = page.parent
        descendant = int(doc.xref_get_key(xref, "DescendantFonts")[1].strip("[] ").split()[0])
        descriptor = int(doc.xref_get_key(descendant, "FontDescriptor")[1].split()[0])
        doc.xref_set_key(descriptor, "Flags", str(descriptor_flags))


def _prose(page, fontname):
    for i, line in enumerate(_PROSE):
        page.insert_text((48, 96 + i * 14), line, fontname=fontname, fontsize=11)


def _inline(page, symbols, fontname):
    y = 250
    start = "The model compares the value "
    page.insert_text((48, y), start, fontname="tiro", fontsize=11)
    x = 48 + pymupdf.get_text_length(start, fontname="tiro", fontsize=11)
    page.insert_text((x, y), symbols, fontname=fontname, fontsize=11)
    page.insert_text((x + 26, y), "with an independent estimate from the detector.", fontname="tiro", fontsize=11)


def _assert_prose_is_translated(analysis):
    for line in _PROSE:
        assert any(line in segment.source for segment in analysis.segments), line


def _assert_original_inline_glyphs(analysis, symbols):
    segment = next(s for s in analysis.segments if "The model compares the value" in s.source)
    assert "with an independent estimate" in segment.source
    assert symbols not in segment.source
    assert symbols in "".join(run.text for run in segment.runs.values())


@pytest.mark.parametrize("name", ["Times-Roman", "CMR10", "Arial", "UnlistedPressSerif"])
def test_ordinary_prose_is_translated(name):
    """仕様 2。既知の本文書体も未知の書体も、英語の段落を訳す。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _insert_font(page, name)
        _prose(page, name)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            _assert_prose_is_translated(analyze_document(pdf))


@pytest.mark.parametrize("name", ["SymbolicPressText", "STIXPublisherMath"])
def test_prose_overrides_math_sounding_font_name(name):
    """仕様 2。数式に見える名前より、文書で本文を組んでいる証拠を優先する。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _insert_font(page, name)
        _prose(page, name)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert name in {span["font"] for span in _raw_spans(pdf[0])}
            _assert_prose_is_translated(analyze_document(pdf))


def _raw_spans(page):
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            yield from line["spans"]


@pytest.mark.parametrize("descriptor_flags", [32, 33], ids=["widths-only", "fixed-pitch-flag"])
def test_unknown_fixed_pitch_code_is_kept(descriptor_flags):
    """仕様 1。未知の等幅書体のコードを、送り幅または FixedPitch で保持する。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedTerminal"
        _insert_font(page, name, fixed=True, descriptor_flags=descriptor_flags)
        code = "sample_cache.append(channel.read_raw())"
        page.insert_text((48, 250), code, fontname=name, fontsize=11)
        page.insert_text((48, 264), "display_meter.update(sample_cache[-1])", fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            analysis = analyze_document(pdf)
            _assert_prose_is_translated(analysis)
            decision = next(d for d in analysis.pages[0].decisions if code in d.block.text)
            assert decision.skip == SkipReason.CODE


def test_unknown_symbolic_font_preserves_unmapped_and_encoded_symbols():
    """仕様 1。未知の Symbolic 書体の PUA・数式記号・英字化した記号を保持する。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "QvctDisplay"
        symbols = "\ue101\ue102\ue103∑α≤"
        _insert_font(page, name, symbols, descriptor_flags=4)
        _inline(page, "qvwx", name)
        for i, glyph in enumerate(symbols):
            page.insert_text((60 + i * 34, 350 + i * 15), glyph, fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            extracted = {span["text"].strip() for span in _raw_spans(pdf[0]) if span["font"] == name}
            assert set(symbols) <= extracted
            analysis = analyze_document(pdf)
            _assert_prose_is_translated(analysis)
            _assert_original_inline_glyphs(analysis, "qvwx")


def _make_type3(page):
    doc = page.parent
    xref = page.insert_font(fontname="cour")
    glyph = doc.get_new_xref()
    doc.update_object(glyph, "<<>>")
    doc.update_stream(glyph, b"600 0 0 0 550 650 d1 30 10 500 600 re f")
    doc.update_object(xref, f"""<<
        /Type /Font /Subtype /Type3 /Name /QuvDraw /BaseFont /QuvDraw
        /FontBBox [0 0 550 650] /FontMatrix [.001 0 0 .001 0 0]
        /CharProcs << /x {glyph} 0 R /y {glyph} 0 R /z {glyph} 0 R >>
        /Encoding << /Type /Encoding /Differences [120 /x /y /z] >>
        /FirstChar 120 /LastChar 122 /Widths [600 600 600] /Resources <<>>
    >>""")


def test_type3_glyphs_are_preserved_in_prose():
    """仕様 1。Type 3 の英字として取り出された字形を、周囲の本文と分けて保持する。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        _inline(page, "xyzx", "cour")
        for i, glyph in enumerate("xyz"):
            page.insert_text((60 + i * 34, 350 + i * 15), glyph, fontname="cour", fontsize=11)
        _make_type3(page)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert any(font[2] == "Type3" for font in pdf.get_page_fonts(0))
            assert any(span["text"].strip() == "xyzx" for span in _raw_spans(pdf[0]))
            analysis = analyze_document(pdf)
            _assert_prose_is_translated(analysis)
            _assert_original_inline_glyphs(analysis, "xyzx")


def test_weak_symbol_evidence_keeps_short_prose():
    """仕様 2・3。Symbolic と短い見出しだけでは、本文を数式と決めない。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedHeading"
        _insert_font(page, name, descriptor_flags=4)
        heading = "Results and discussion"
        page.insert_text((48, 245), heading, fontname=name, fontsize=14)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            analysis = analyze_document(pdf)
            assert any(heading in s.source for s in analysis.segments)


def test_symbolic_descriptor_does_not_hide_readable_prose():
    """仕様 2・3。Symbolic の属性が付いていても、用法が本文なら訳す。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        name = "UnlistedPublisherText"
        _insert_font(page, name, descriptor_flags=4)
        _prose(page, name)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            _assert_prose_is_translated(analyze_document(pdf))
