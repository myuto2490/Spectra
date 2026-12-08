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
_INLINE_LEAD = "The model compares the value "
_INLINE_TAIL = " with an independent estimate from the detector."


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
    data = _font_data(name, chars, fixed=fixed)
    xref = page.insert_font(fontname=name, fontbuffer=data)
    if descriptor_flags is not None:
        doc = page.parent
        descendant = int(doc.xref_get_key(xref, "DescendantFonts")[1].strip("[] ").split()[0])
        descriptor = int(doc.xref_get_key(descendant, "FontDescriptor")[1].split()[0])
        doc.xref_set_key(descriptor, "Flags", str(descriptor_flags))
    return data


def _prose(page, fontname, lines=_PROSE):
    for i, line in enumerate(lines):
        page.insert_text((48, 96 + i * 14), line, fontname=fontname, fontsize=11)


def _inline(page, symbols, fontname, font_data=None, *, lead=_INLINE_LEAD, tail=_INLINE_TAIL):
    y = 250
    page.insert_text((48, y), lead, fontname="tiro", fontsize=11)
    x = 48 + pymupdf.get_text_length(lead, fontname="tiro", fontsize=11)
    page.insert_text((x, y), symbols, fontname=fontname, fontsize=11)
    width = 26
    if font_data is None:
        tail = tail.lstrip()
    else:
        width = pymupdf.Font(fontbuffer=font_data).text_length(symbols, fontsize=11)
    page.insert_text((x + width, y), tail, fontname="tiro", fontsize=11)


def _assert_prose_is_translated(analysis):
    for line in _PROSE:
        assert any(line in segment.source for segment in analysis.segments), line


def _assert_original_inline_glyphs(analysis, symbols):
    segment = _inline_segment(analysis)
    assert symbols not in segment.source
    assert symbols in "".join(run.text for run in segment.runs.values())


def _inline_segment(analysis):
    segment = next(s for s in analysis.segments if _INLINE_LEAD in s.source)
    assert _INLINE_TAIL.strip() in segment.source
    return segment


@pytest.mark.parametrize(
    "name",
    ["Times-Roman", "CMR10", "Arial", "UnlistedPressSerif", "AtlasMath-Regular", "AtlasSymbol-Regular"],
)
def test_ordinary_prose_is_translated(name):
    """仕様 2。既知・未知の本文書体や名前に Math/Symbol がある本文書体で段落を訳す。"""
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


@pytest.mark.xfail(strict=False, reason="pdfTeX の本文書体にも Symbolic が立つ。本文の誤除外を避けるため、Symbolic フラグだけでは英字に写像された字形を数式として保持しない。")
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


@pytest.mark.xfail(strict=False, reason="古い arXiv の論文では本文全体が Type 3 の場合がある。本文の誤除外を避けるため、Type 3 だけでは英字に写像された字形を数式として保持しない。")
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


@pytest.mark.parametrize(
    "glyphs",
    [
        pytest.param("αβ∑√∞∫", id="greek-and-operators"),
        pytest.param("\ue101\ue102\ue103\ue104\ue105\ue106", id="private-use"),
    ],
)
def test_long_symbol_spans_are_protected(glyphs):
    """仕様 1。未知名の長い記号列を保持し、前後の英語を訳す。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "VeyraRegular"
        data = _insert_font(page, name, glyphs)
        _inline(page, glyphs, name, data)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == [glyphs]
            _assert_original_inline_glyphs(analyze_document(pdf), glyphs)


def test_prose_on_another_page_overrides_legacy_math_name():
    """仕様 2。別ページの本文が同じ書体だと分かれば、インラインの単語も訳す。"""
    name = "STIXPublisherMath"
    word = "temperature"
    later_prose = (
        "The second experiment followed the same preparation procedure.",
        "Every sample remained sealed until the chamber reached equilibrium.",
        "We compared the resulting measurements against the reference values.",
    )
    with pymupdf.open() as doc:
        first = doc.new_page()
        _prose(first, "tiro")
        data = _insert_font(first, name)
        _inline(first, word, name, data)
        second = doc.new_page()
        second.insert_font(fontname=name, fontbuffer=data)
        _prose(second, name, later_prose)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            (first_font,) = [f[0] for f in pdf[0].get_fonts() if f[4] == name]
            (second_font,) = [f[0] for f in pdf[1].get_fonts() if f[4] == name]
            assert first_font == second_font
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == [word]
            analysis = analyze_document(pdf)
            assert word in _inline_segment(analysis).source
            for line in later_prose:
                assert any(line in s.source for s in analysis.segments), line


@pytest.mark.parametrize(
    ("name", "keep_original"),
    [
        pytest.param("VeyraReading", False, id="ordinary"),
        pytest.param("STIXPublisherMath", True, id="named-math"),
    ],
)
def test_weak_evidence_keeps_legacy_inline_decision(name, keep_original):
    """仕様 3。インラインに英単語が一つだけなら、既存の本文・数式判定を保つ。"""
    word = "temperature"
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        data = _insert_font(page, name)
        _inline(page, word, name, data)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == [word]
            analysis = analyze_document(pdf)
            if keep_original:
                _assert_original_inline_glyphs(analysis, word)
            else:
                assert word in _inline_segment(analysis).source


def test_progress_callback_analysis_uses_the_inner_documents_font():
    """仕様 2。進捗通知中に別の PDF を解析しても、その本文書体を独立に判定する。"""
    name = "UnlistedSharedName"
    glyphs = "αβ∑√∞∫"
    with pymupdf.open() as outer, pymupdf.open() as inner:
        outer_page = outer.new_page()
        _prose(outer_page, "tiro")
        _insert_font(outer_page, name, glyphs)
        for index, glyph in enumerate(glyphs):
            outer_page.insert_text(
                (62 + 23 * index, 350 + 15 * index), glyph, fontname=name, fontsize=11
            )
        inner_page = inner.new_page()
        _insert_font(inner_page, name)
        _prose(inner_page, name)

        with (
            pymupdf.open("pdf", outer.tobytes()) as outer_pdf,
            pymupdf.open("pdf", inner.tobytes()) as inner_pdf,
        ):
            standalone = analyze_document(inner_pdf)
            nested = []

            def record_inner_analysis(_done, _total):
                nested.append(analyze_document(inner_pdf))

            analyze_document(outer_pdf, progress=record_inner_analysis)
            (inner_analysis,) = nested
            assert inner_analysis.body_size == standalone.body_size == 11
            _assert_prose_is_translated(inner_analysis)


def test_prose_between_url_and_code_does_not_extend_the_url():
    """仕様 2・3。通常書体を挟んだ URL と等幅コードを別々の文字列として扱う。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        code = "sensor.schedule.fetch_temperature(sample_count,index)"
        x = 40
        for text, font in (
            ("Data source ", "tiro"),
            ("https://example.org/x", "cour"),
            (" and code ", "tiro"),
            (code, "cour"),
        ):
            page.insert_text((x, 260), text, fontname=font, fontsize=10)
            x += pymupdf.get_text_length(text, fontname=font, fontsize=10)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            analysis = analyze_document(pdf)
            _assert_prose_is_translated(analysis)
            decision = next(d for d in analysis.pages[0].decisions if code in d.block.text)
            assert decision.skip == SkipReason.CODE


def test_prose_in_proportional_font_with_mono_prefix_is_translated():
    """仕様 2・3。名前が等幅書体に似ていても、比例幅の英文は訳す。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        name = "NimbusMonetaSerif"
        data = _insert_font(page, name)
        font = pymupdf.Font(fontbuffer=data)
        assert font.glyph_advance(ord("a")) != font.glyph_advance(ord("b"))
        _prose(page, name)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert {s["font"] for s in _raw_spans(pdf[0])} == {name}
            _assert_prose_is_translated(analyze_document(pdf))


def test_fixed_width_prose_with_cpp_names_is_translated():
    """仕様 2・3。等幅書体の英文に識別子が出ても、説明文を翻訳対象にする。"""
    sentence = "The study compares std::vector with std::deque under a steady workload."
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedTechnicalText"
        _insert_font(page, name, fixed=True)
        page.insert_text((48, 245), sentence, fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            analysis = analyze_document(pdf)
            _assert_prose_is_translated(analysis)
            decision = next(d for d in analysis.pages[0].decisions if sentence in d.block.text)
            assert decision.skip is None
            assert any("under a steady workload" in s.source for s in analysis.segments)


def test_greek_phrase_in_bilingual_prose_remains_in_translation_source():
    """仕様 2。ギリシャ語の語句を含む英文で、語句を数式の原字形に置き換えない。"""
    phrase = "φως και γη"
    lead = "The glossary defines the phrase "
    tail = " in the section on early cosmology."
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedGreekText"
        data = _insert_font(page, name, phrase)
        _inline(page, phrase, name, data, lead=lead, tail=tail)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == [phrase]
            assert any(f"{lead}{phrase}{tail}" in s.source for s in analyze_document(pdf).segments)


def test_symbol_fallback_font_does_not_protect_english_article():
    """仕様 2・3。演算子にも使う代替書体の冠詞を、本文から取り除かない。"""
    lead = "The technician chose "
    tail = " stable reading for the comparison."
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedFallback"
        data = _insert_font(page, name)
        _inline(page, "a", name, data, lead=lead, tail=tail)
        for i, symbol in enumerate("+=+=="):
            page.insert_text((60, 350 + 25 * i), symbol, fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == list("a+=+==")
            analysis = analyze_document(pdf)
            segment = next(s for s in analysis.segments if lead in s.source)
            assert f"{lead}a{tail}" in segment.source

@pytest.mark.parametrize("name", ["RMTMillerText", "T1XTTutorialSerif"])
def test_prose_in_proportional_font_sharing_a_new_legacy_prefix_is_translated(name):
    """既知の数式・等幅書体と接頭辞が重なっても、比例幅の文章を訳す。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        data = _insert_font(page, name)
        font = pymupdf.Font(fontbuffer=data)
        assert font.glyph_advance(ord("a")) != font.glyph_advance(ord("b"))
        _prose(page, name)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert {s["font"] for s in _raw_spans(pdf[0])} == {name}
            _assert_prose_is_translated(analyze_document(pdf))


def test_fixed_width_caption_with_cpp_names_is_translated():
    """機能語が少ないキャプションでも、C++ の識別子の列挙だけではコードにしない。"""
    caption = "Figure 2. Comparing std::vector and std::deque allocation costs."
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedCaptionText"
        _insert_font(page, name, fixed=True)
        page.insert_text((48, 245), caption, fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            analysis = analyze_document(pdf)
            decision = next(d for d in analysis.pages[0].decisions if caption in d.block.text)
            assert decision.skip is None
            assert any(caption in segment.source for segment in analysis.segments)



@pytest.mark.parametrize("word", ["λογος", "été"], ids=["greek", "accented-latin"])
def test_word_in_fallback_font_used_for_operators_stays_in_translation_source(word):
    """演算子にも使う代替書体で組んだ語を、原字形への置換で落とさない。"""
    operators = "+=+==+="
    with pymupdf.open() as doc:
        page = doc.new_page()
        _prose(page, "tiro")
        name = "UnlistedGlossaryFallback"
        data = _insert_font(page, name, word)
        _inline(page, word, name, data)
        for i, symbol in enumerate(operators):
            page.insert_text((60, 350 + 25 * i), symbol, fontname=name, fontsize=11)
        with pymupdf.open("pdf", doc.tobytes()) as pdf:
            assert [s["text"].strip() for s in _raw_spans(pdf[0]) if s["font"] == name] == [word, *operators]
            assert f"{_INLINE_LEAD}{word}{_INLINE_TAIL}" in _inline_segment(analyze_document(pdf)).source
