"""フォントの判定（名前の一覧と、文書の中での使われ方）を、作り物の PDF で確かめる。"""

import pymupdf
import pytest
from pdf_factory import BODY, LOREM, write_paragraph, write_runs

from spectra.core.analysis import analyze_document


def _find(analysis, needle):
    for pa in analysis.pages:
        for d in pa.decisions:
            if needle in d.block.text:
                return d
    raise AssertionError(f"block containing {needle!r} not found")


def _body_page(doc: pymupdf.Document) -> pymupdf.Page:
    page = doc.new_page(width=595, height=842)
    y = 80.0
    for _ in range(4):
        y = write_paragraph(page, (56.0, 539.0), y, LOREM, 5) + 12.0
    return page


def test_mail_addresses_in_typewriter_do_not_make_a_footnote_code():
    """等幅で組んだメールアドレスが文字数の半分を超えても、コード扱いで訳さなくしない。"""
    doc = pymupdf.open()
    page = _body_page(doc)
    write_runs(page, 56.0, 800.0, [
        ("Corresponding author: ", BODY, 8.0),
        ("first.author@example.org; first.author.second@example.com", "cour", 8.0),
    ])
    d = _find(analyze_document(doc), "Corresponding author")
    assert d.translate, d.skip


def test_url_only_footnote_in_typewriter_stays_code():
    """URL だけの脚注は（URL が 2 つのスパンに分かれていても）これまでどおりコードとして訳さない。"""
    from spectra.core.models import SkipReason

    doc = pymupdf.open()
    page = _body_page(doc)
    x = write_runs(page, 56.0, 420.0, [("8 ", BODY, 6.0), ("http://example.org/data/flux_index.", "cour", 8.0)])
    write_runs(page, x, 420.0, [("htm", "cobo", 8.0)])
    d = _find(analyze_document(doc), "example.org")
    assert d.skip == SkipReason.CODE


def test_prose_between_a_url_and_code_does_not_extend_the_url():
    """URL と等幅のコードの間に文言があっても、URL の範囲をコードまで広げない（コードのブロックは訳さない）。"""
    from spectra.core.models import SkipReason

    doc = pymupdf.open()
    page = _body_page(doc)
    x = write_runs(page, 56.0, 420.0, [("https://example.org/run", "cour", 8.0)])
    x = write_runs(page, x, 420.0, [(" then call ", BODY, 8.0)])
    write_runs(page, x, 420.0, [("flux=compute_flux(alpha,beta,gamma)+offset*scale-bias/norm**2", "cour", 8.0)])
    d = _find(analyze_document(doc), "then call")
    assert d.skip == SkipReason.CODE


# ---- 文書の中での使われ方による数式の判定（FontProfile） -----------------------------------

_OPS = ["=", "+", "<", "×", "±", "−", "≤", "=", "+", "α", "β", "="]


def _profile(spans, body="Times-Roman"):
    from spectra.core.fonts import build_font_profile

    return build_font_profile([[s] for s in spans], body)


def _prose(font="Times-Roman"):
    return [(font, w) for w in ("The", "model", "fits", "the", "observed", "spectrum", "well")]


def test_unknown_font_that_sets_only_operators_is_math_in_that_document():
    from spectra.core.fonts import font_profile, is_math_font

    profile = _profile(_prose() + [("ABCDEF+Qzqop", c) for c in _OPS])
    assert profile.math == {"Qzqop"}
    assert not any(c in profile.reasons["Qzqop"] for c in "<×±−≤αβ")  # 理由は数だけ（文字を含めない）
    assert not is_math_font("Qzqop")  # 文書の外（解析の外）では名前だけで判定する
    with font_profile(profile):
        assert is_math_font("XYZABC+Qzqop")
    assert not is_math_font("Qzqop")


def test_text_font_name_that_sets_only_operators_is_math_in_that_document():
    """本文用の名前（TimesNewRoman,Bold）でも、その文書で演算子だけを組んでいれば数式。"""
    profile = _profile(_prose() + [("TimesNewRoman,Bold", c) for c in _OPS])
    assert profile.math == {"TimesNewRoman,Bold"}


def test_body_font_is_never_math_by_content():
    profile = _profile([("Qzqbody", c) for c in _OPS], body="Qzqbody")
    assert not profile.math





@pytest.mark.parametrize(
    "texts",
    [
        pytest.param(["ff", "fi", "ffi", "fl", "ff", "fi"], id="ligatures"),  # 語の途中の合字
        pytest.param(["", "", "", "", "", ""], id="pua-ligatures"),
        pytest.param(["é", "ü", "ç", "é", "ñ", "à"], id="accented-letters"),
        pytest.param([",", ".", "/", ";", ":", "/", "(", ")"], id="punctuation"),
        pytest.param(["/", "/", "∼", "/", "°", "/", "∼", "/"], id="mostly-slashes"),  # 本文の URL の "/"
        pytest.param(["T", "A", "W", "I", "O", "S"], id="drop-caps-small-caps"),
        pytest.param(["1", "2", "3", "4", "5", "6"], id="footnote-numbers"),
        pytest.param(["●", "✓", "■", "◆", "●", "✓"], id="dingbats"),
        pytest.param(["\x03", "\x01", "\x03", "\x02", "\x01", "\x03"], id="control-chars"),
        pytest.param(["=", "+", "α", "≤"], id="too-few-spans"),
        pytest.param(["=", "+", "α", "≤", "−", "word"], id="sets-a-word"),
        pytest.param(["CO", "=", "+", "α", "≤", "−"], id="two-letter-run"),
        pytest.param(["λογος", "=", "+", "=", "≤", "−"], id="greek-word"),
        pytest.param(["été", "=", "+", "=", "≤", "−"], id="accented-word"),
        pytest.param(["ça", "=", "+", "=", "≤", "−"], id="two-letter-accented-word"),
        pytest.param(["= x + y", "≤ z w", "α β", "+ − ×", "= a", "≤ b"], id="few-single-spans"),
    ],
)
def test_fonts_that_are_not_math_by_content(texts):
    """語の一部・句読点・飾り文字・数字・印だけのフォントや、根拠が弱いフォントは、名前の判定のまま。"""
    profile = _profile(_prose() + [("Qzqaux", t) for t in texts])
    assert not profile.math


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param("αβ", id="greek-product"),
        pytest.param("𝑥𝑦", id="math-italic-product"),
    ],
)
def test_math_letter_pairs_do_not_count_as_words(extra):
    """数式の積（"αβ" "𝑥𝑦"）は語としない。演算子だけのフォントは、これがあっても数式のまま。"""
    profile = _profile(_prose() + [("Qzqaux", t) for t in [*_OPS, extra]])
    assert "Qzqaux" in profile.math


def test_named_math_fonts_are_unchanged_by_content():
    """名前で数式のフォントは、英単語を組んでいても、この判定では本文に戻さない。番号名の Adv も対象外。"""
    from spectra.core.fonts import font_profile, is_math_font

    profile = _profile(_prose("CMMI10") + [("AdvP4C4E74", c) for c in _OPS])
    assert not profile.math
    with font_profile(profile):
        assert is_math_font("CMMI10")


def test_math_by_content_does_not_turn_the_block_into_math():
    """中身から数式としたフォントの文字だけを数式とし、同じブロックの本文（CMR など）の判定は変えない。"""
    from spectra.core.classify import BlockStats
    from spectra.core.fonts import font_profile, is_named_math_font

    line = _line(
        *[_span(w, "CMR12", 12.0, 50 + 40 * i, 85 + 40 * i, 100) for i, w in enumerate(["Contour", "levels", "are", "0,"])],
        _span("±", "SFRM1200", 12.0, 210, 218, 100),
        _span("0.5,", "CMR12", 12.0, 220, 240, 100),
        _span("and", "CMR12", 12.0, 245, 265, 100),
    )
    block = _block(line)
    profile = _profile([("SFRM1200", c) for c in ["±"] * 9] + _prose("NotoSansJP"), body="NotoSansJP")
    assert profile.math == {"SFRM1200"}
    assert not is_named_math_font("SFRM1200")
    with font_profile(profile):
        st = BlockStats(block, "NotoSansJP")
    assert not st.has_math
    assert st.math_chars == 1
    assert st.words >= 3


def _span(text, font, size, x0, x1, base):
    from spectra.core.models import Span

    return Span(text, font, size, 0, 0, (x0, base - size * 0.75, x1, base + size * 0.25), (x0, base))


def _line(*spans):
    from spectra.core.models import Line, rect_union

    bbox = spans[0].bbox
    for s in spans[1:]:
        bbox = rect_union(bbox, s.bbox)
    return Line(list(spans), bbox)


def _block(*lines):
    from spectra.core.models import TextBlock, rect_union

    bbox = lines[0].bbox
    for ln in lines[1:]:
        bbox = rect_union(bbox, ln.bbox)
    return TextBlock(0, 0, bbox, list(lines))


def _rename_font(doc: pymupdf.Document, page_no: int, fontname: str, new_name: str) -> pymupdf.Document:
    for xref, _ext, _type, _base, name, _enc in doc.get_page_fonts(page_no):
        if name == fontname:
            doc.xref_set_key(xref, "BaseFont", "/" + new_name)
    return pymupdf.open("pdf", doc.tobytes())


def test_operators_in_an_unknown_font_are_protected_in_the_paragraph():
    """名前の一覧に無いフォントで組んだ演算子は、訳文に文字として渡さず、元の字形のまま残す（本文は訳す）。"""
    from pdf_factory import SIZE

    doc = pymupdf.open()
    page = _body_page(doc)
    y = 500.0
    for k in range(6):
        x = write_runs(page, 56.0, y, [(f"the ratio of flux {k} ", BODY, SIZE)])
        x = write_runs(page, x, y, [("<", "hebo", SIZE)])
        x = write_runs(page, x, y, [(" the limit and ", BODY, SIZE)])
        x = write_runs(page, x, y, [("=", "hebo", SIZE)])
        write_runs(page, x, y, [(" the noise in each channel of the receiver", BODY, SIZE)])
        y += 12.0
    doc = _rename_font(doc, 0, "hebo", "Qzqop-Bold")
    analysis = analyze_document(doc)
    d = _find(analysis, "the ratio of flux 0")
    assert d.translate
    # 関係の記号の前の数（"0 <"）は式の項として記号とまとめる
    source = next(s.source for s in analysis.segments if "the ratio of flux" in s.source)
    assert "&lt;" not in source and "=" not in source.replace('id="', "")
    assert "<x id=" in source


def test_math_by_content_does_not_start_glossary_entries_or_subscripts():
    """中身から数式としたフォントの記号（"→" の箇条書き）は、記号表の項目の先頭や添字の基準にしない。"""
    from spectra.core.classify import _glossary_entry_start, _subscripts
    from spectra.core.fonts import font_profile

    profile = _profile(_prose() + [("Qzqarrow", c) for c in ["→", "⇒", "→", "→", "⇒", "→"]])
    assert profile.math == {"Qzqarrow"}
    entry = _line(_span("→", "Qzqarrow", 10.0, 50, 60, 100), _span(" the first item of the list", "Times-Roman", 10.0, 62, 200, 100))
    sub = _block(_line(_span("→", "Qzqarrow", 10.0, 50, 60, 100), _span("in", "Times-Roman", 6.0, 60, 66, 103)))
    with font_profile(profile):
        assert not _glossary_entry_start(entry, 10.0)
        assert not _subscripts(sub)


@pytest.mark.parametrize(
    "words",
    [
        pytest.param([("non", "−", "linear"), ("there", "−", "fore"), ("app", "−", "roximately")], id="minus-as-hyphen"),
        pytest.param([("me", "é", "surement"), ("caf", "é", "teria")], id="accent-inside-word"),
    ],
)
def test_font_that_sets_a_character_inside_a_word_is_not_math(words):
    """語の途中の字を組むフォントは、ほかに "μ" "−" を単独で組んでいても数式としない（語の途中を保護しない）。"""
    from spectra.core.fonts import build_font_profile

    lines = [[("Times-Roman", a), ("Qzqalt", m), ("Times-Roman", b)] for a, m, b in words]
    lines += [[("Times-Roman", "a value of 5 "), ("Qzqalt", c), ("Times-Roman", " 2 is used")] for c in "μ−±μ−±"]
    assert not build_font_profile(lines, "Times-Roman").math
    # 語の途中に無ければ（単独の記号だけなら）数式
    assert build_font_profile(lines[len(words):], "Times-Roman").math == {"Qzqalt"}


# ---- 送り幅による等幅の判定 ---------------------------------------------------------------


def test_advance_widths_reads_simple_and_cid_arrays():
    from spectra.core.fonts import WidthSummary, advance_widths, widths_are_uniform

    assert advance_widths(b"[600 600 0 600]", cid=False) == WidthSummary(3, 600.0, 600.0)
    assert advance_widths(b"[ 0 95 600 ]", cid=True) == WidthSummary(96, 600.0, 600.0)
    assert advance_widths(b"[3 [500 600] 10 12 250]", cid=True) == WidthSummary(5, 250.0, 600.0)
    # 大きな範囲も展開しない（グリフの数だけ数える）
    assert advance_widths(b"[0 4000000 600]", cid=True) == WidthSummary(4000001, 600.0, 600.0)
    assert widths_are_uniform(WidthSummary(20, 600.0, 600.0))
    assert not widths_are_uniform(WidthSummary(10, 600.0, 600.0))  # グリフが少ないサブセットは、たまたま揃う
    assert not widths_are_uniform(WidthSummary(20, 500.0, 600.0))
    # /DW が明示されていて幅が違えば（/W に無いグリフは別の幅）、揃っているとしない
    assert widths_are_uniform(WidthSummary(20, 600.0, 600.0), default_width=600.0)
    assert not widths_are_uniform(WidthSummary(20, 600.0, 600.0), default_width=1000.0)


def _mono_profile(font, texts, uniform=True, body="Times-Roman"):
    from spectra.core.fonts import build_font_profile

    return build_font_profile(
        [[("Times-Roman", "the model fits")]] + [[(font, t)] for t in texts], body, lambda n: uniform and n == font
    )


_CODE = ["sample_cache.append(channel.read_raw())", "display_meter.update(sample_cache[-1])"]


def test_unknown_font_with_uniform_widths_that_sets_text_is_mono():
    from spectra.core.fonts import font_profile, is_mono_font

    profile = _mono_profile("Qzqterm", _CODE)
    assert profile.mono == {"Qzqterm"}
    assert not is_mono_font("Qzqterm")
    with font_profile(profile):
        assert is_mono_font("Qzqterm")


@pytest.mark.parametrize(
    ("font", "texts", "uniform", "body"),
    [
        pytest.param("Qzqterm", _CODE, False, "Times-Roman", id="proportional"),
        pytest.param("GlyphLessFont", _CODE, True, "Times-Roman", id="ocr-glyphless"),  # スキャンの OCR の文字
        pytest.param("Qzqterm", _CODE, True, "Qzqterm", id="body-font"),
        pytest.param("Qzqdings", ["●", "■", "◆", "✓", "★"], True, "Times-Roman", id="dingbats"),
        pytest.param("Qzqterm", ["x", "y"], True, "Times-Roman", id="no-words"),
    ],
)
def test_fonts_that_are_not_mono_by_widths(font, texts, uniform, body):
    assert not _mono_profile(font, texts, uniform, body).mono


def test_code_in_an_unknown_font_with_uniform_widths_is_not_translated():
    """名前の一覧に無い等幅のフォント（送り幅がすべて同じ）で組んだコードは訳さない。本文は訳す。"""
    from spectra.core.models import SkipReason

    doc = pymupdf.open()
    page = _body_page(doc)
    for i, line in enumerate(_CODE):
        write_runs(page, 56.0, 420.0 + 12.0 * i, [(line, "cour", 9.0)])
    for xref, _ext, _type, _base, name, _enc in doc.get_page_fonts(0):
        if name == "cour":
            doc.xref_set_key(xref, "BaseFont", "/Qzqterm-Regular")
            doc.xref_set_key(xref, "FirstChar", "32")
            doc.xref_set_key(xref, "LastChar", "126")
            doc.xref_set_key(xref, "Widths", "[" + " ".join(["600"] * 95) + "]")
    analysis = analyze_document(pymupdf.open("pdf", doc.tobytes()))
    assert _find(analysis, "sample_cache").skip == SkipReason.CODE
    assert _find(analysis, LOREM[0]).translate


def test_analysis_inside_another_documents_analysis_uses_its_own_fonts():
    """外側の文書の判定（そこでは数式のフォント）を、別の文書の解析（そこでは本文のフォント）に持ち込まない。"""
    from spectra.core.fonts import FontProfile, font_profile

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for i in range(12):
        page.insert_text((56.0, 80.0 + 14.0 * i), " ".join(LOREM[i : i + 9]), fontname=BODY, fontsize=11.0)
    doc = _rename_font(doc, 0, BODY, "Qzqshared-Regular")
    standalone = analyze_document(doc)
    with font_profile(FontProfile(math=frozenset({"Qzqshared-Regular"}))):
        analysis = analyze_document(doc)
    assert analysis.body_size == standalone.body_size == 11.0  # 本文の推定は名前だけで（外側の判定を使わない）
    assert _find(analysis, LOREM[0]).translate


# ---- 名前は数式だが、英語の文章を組むフォント（本文に戻す） ---------------------------------

_SENTENCES = [
    "The detector records faint signals from distant clouds",
    "Each observation was calibrated against a reference source",
    "We repeated the measurement on three consecutive nights",
    "The resulting spectra show a clear absorption feature near",
    "Our model reproduces the observed line shape quite well",
]


def test_unicode_math_font_that_sets_sentences_is_text():
    from spectra.core.fonts import font_profile, is_math_font, is_named_math_font

    profile = _profile([("ABCDEF+STIXTwoMath-Regular", t) for t in _SENTENCES])
    assert profile.text == {"STIXTwoMath-Regular"}
    assert is_math_font("STIXTwoMath-Regular")  # 文書の外では名前どおり
    with font_profile(profile):
        assert not is_math_font("STIXTwoMath-Regular")
        assert not is_named_math_font("STIXTwoMath-Regular")


@pytest.mark.parametrize(
    "name", ["CMMI10", "LMMathItalic10-Regular", "rtxmi", "Symbol", "SymbolicPressText", "AdvPSMP10", "MTMI"]
)
def test_legacy_math_fonts_are_not_returned_to_text(name):
    """CM・LM・tx・Symbol・Adv・MT* の数式フォントは、英字を組んでいても本文に戻さない（数式の変数・関数名）。"""
    assert not _profile([(name, t) for t in _SENTENCES]).text


@pytest.mark.parametrize(
    "texts",
    [
        pytest.param(["E = mc2", "x", "y", "α + β", "sin θ", "max", "exp(−x)", "log n"], id="equations"),
        pytest.param([w for s in _SENTENCES for w in s.split()], id="words-one-by-one"),  # 文になっていない
        pytest.param(_SENTENCES[:2], id="too-few-words"),
    ],
)
def test_unicode_math_font_without_strong_prose_evidence_stays_math(texts):
    assert not _profile([("STIXTwoMath-Regular", t) for t in texts]).text


def test_paragraph_in_a_unicode_math_font_is_translated():
    """本文を名前が数式のフォント（STIX Two Math）で組んだ文書でも、英語の段落は訳す。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for i, line in enumerate(_SENTENCES * 2):
        page.insert_text((56.0, 80.0 + 14.0 * i), line, fontname=BODY, fontsize=11.0)
    doc = _rename_font(doc, 0, BODY, "STIXTwoMath-Regular")
    assert _find(analyze_document(doc), "detector records").translate


def _equal_width_doc(lines, font_name="Qzqterm-Regular"):
    doc = pymupdf.open()
    page = _body_page(doc)
    for i, line in enumerate(lines):
        write_runs(page, 56.0, 420.0 + 12.0 * i, [(line, "cour", 9.0)])
    for xref, _ext, _type, _base, name, _enc in doc.get_page_fonts(0):
        if name == "cour":
            doc.xref_set_key(xref, "BaseFont", "/" + font_name)
            doc.xref_set_key(xref, "FirstChar", "32")
            doc.xref_set_key(xref, "LastChar", "126")
            doc.xref_set_key(xref, "Widths", "[" + " ".join(["600"] * 95) + "]")
    return analyze_document(pymupdf.open("pdf", doc.tobytes()))


def test_english_prose_in_an_equal_width_font_is_translated():
    """送り幅がすべて同じフォント（名前は不明）で組んだ英語の段落は、コードらしい書き方が無ければ訳す。"""
    lines = [
        "Abstract. We report observations of the outer planets taken",
        "with a new receiver and compare them with earlier results",
        "obtained by other instruments over the last two decades.",
    ]
    assert _find(_equal_width_doc(lines), "Abstract.").translate


def test_cjk_font_with_equal_width_latin_letters_is_not_mono():
    """MS 明朝などは半角の英字の送り幅がすべて同じだが、等幅の文章ではない（コードとして訳さなくしない）。"""
    assert not _mono_profile("MS-Mincho", _CODE).mono
    assert not _mono_profile("SimSun", _CODE).mono


def test_widths_of_type3_fonts_are_compared_by_ratio():
    """Type3 の /Widths は FontMatrix の単位で 1 より小さいことがある。差 0.5 以下でも揃っているとはしない。"""
    from spectra.core.fonts import advance_widths, widths_are_uniform

    assert not widths_are_uniform(advance_widths(b"[" + b" ".join([b".25", b".5", b".6", b".3"] * 5) + b"]", cid=False))
    assert widths_are_uniform(advance_widths(b"[" + b" ".join([b".6"] * 20) + b"]", cid=False))
    assert advance_widths(b"[.5 .5 0.5]", cid=False).count == 3


def test_equations_written_in_words_keep_a_unicode_math_font_math():
    """Word の式エディタで言葉で書いた式（"Total cost = fixed cost + …"）を並べても、本文には戻さない。"""
    eqs = [
        "Total cost = fixed cost + variable cost per unit",
        "Error rate = failed requests / total requests",
        "Net profit = gross revenue − operating expenses",
        "Mean delay = total waiting time / number of customers",
        "Throughput = completed jobs / elapsed time",
        "Utilization = busy time / available time",
        "Return rate = returned items / shipped items",
        "Average load = total demand / server count",
        "x",
        "y",
    ]
    assert not _profile([("CambriaMath", t) for t in eqs]).text


@pytest.mark.parametrize(
    ("texts", "code"),
    [
        (["We use three settings; the first is fast; the second is slow"], False),
        (["as shown by Smith(2020) and Lee(2021) in earlier work"], False),
        (["sample_cache.append(channel.read_raw())"], True),
        (["int main() {", "  return 0;"], True),
        (["The study compares std::vector with std::deque under a steady workload."], False),
        (["for (int i = 0; i < n; i++) {", "    total += values[i];", "}"], True),
        (["Figure 2. Comparing std::vector and std::deque allocation costs."], False),
        (["self.cache.update(key, value)", "return self.cache.get(key)"], True),
        # 機能語が 2 つある Python（"from … import … as" "for … in" "with … as"）はコード
        (["from torch.nn import functional as F", "x = F.relu(self.fc(x))"], True),
        (["for i in range(n):", "    out[i] = f(x[i])"], True),
        (["with open(path) as fh:", "    data = json.load(fh)"], True),
        # 行が "." で終わる Prolog・Erlang は、文の終わりで終わっても、識別子でない語が半分以下ならコード
        (["ancestor(X, Y) :- parent(X, Z), ancestor(Z, Y)."], True),
        (["loop(State) -> receive stop -> ok end."], True),
    ],
)
def test_code_like_writing(texts, code):
    from spectra.core.classify import _looks_like_code

    assert _looks_like_code(texts) == code


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("αβ∑√∞∫", True),
        ("", True),
        ("α β ∑", True),
        ("α β γ", True),
        ("φως και γη", False),  # ギリシャ語の語句は訳文に残す
        ("λόγος", False),
        ("x = 5", False),
        ("ﬁrst", False),
        ("The value", False),
        ("12.5", False),
        ("", False),
    ],
)
def test_symbol_runs(text, expected):
    from spectra.core.fonts import is_symbol_run

    assert is_symbol_run(text) == expected


@pytest.mark.parametrize("glyphs", ["αβ∑√∞∫", ""])
def test_long_symbol_run_in_prose_is_not_passed_as_text(glyphs):
    """記号だけの長いスパンは（フォントの名前によらず）元の字形のまま残し、前後の英語は訳す。"""
    from spectra.core.models import BlockDecision, BlockKind
    from spectra.core.segment import build_unit

    line = _line(
        _span("the coefficients ", "Times-Roman", 10.0, 50, 130, 100),
        _span(glyphs, "Qzqveyra", 10.0, 130, 170, 100),
        _span(" are listed in the table below", "Times-Roman", 10.0, 170, 300, 100),
    )
    unit = build_unit(BlockDecision(_block(line), BlockKind.BODY), 595.0, "Times-Roman")
    assert glyphs not in unit.markup
    assert "<x id=" in unit.markup and "coefficients" in unit.markup


def test_fallback_font_that_sets_an_english_article_is_not_math():
    """演算子にも使う代替のフォントが、英語の文の中の "a" も組んでいれば、数式としない（冠詞を保護しない）。"""
    from spectra.core.fonts import build_font_profile

    ops = [[("Qzqfall", c)] for c in "+=+=="]
    article = [[("Times-Roman", "The technician chose "), ("Qzqfall", "a"), ("Times-Roman", " stable reading")]]
    assert build_font_profile(ops + article, "Times-Roman").math == frozenset()
    assert build_font_profile(ops + [[("Qzqfall", "+")]], "Times-Roman").math == {"Qzqfall"}


def test_page_range_uses_the_whole_document_as_evidence():
    """範囲を指定して解析しても、範囲の外で同じフォントが本文を組んでいれば、範囲の中でも数式にしない。"""
    from spectra.core.options import AnalysisOptions

    doc = pymupdf.open()
    page = _body_page(doc)
    for k in range(6):
        x = write_runs(page, 56.0, 500.0 + 12.0 * k, [(f"the ratio of flux {k} ", BODY, 10.0)])
        x = write_runs(page, x, 500.0 + 12.0 * k, [("=", "hebo", 10.0)])
        write_runs(page, x, 500.0 + 12.0 * k, [(" the noise in each channel of the receiver", BODY, 10.0)])
    second = doc.new_page(width=595, height=842)
    for i in range(6):
        second.insert_text((56.0, 80.0 + 14.0 * i), " ".join(LOREM[i : i + 8]), fontname="hebo", fontsize=10.0)
    doc = _rename_font(doc, 0, "hebo", "Qzqmixed-Bold")
    for xref, _ext, _type, _base, name, _enc in doc.get_page_fonts(1):
        if name == "hebo":
            doc.xref_set_key(xref, "BaseFont", "/Qzqmixed-Bold")
    doc = pymupdf.open("pdf", doc.tobytes())
    whole = analyze_document(doc)
    first_only = analyze_document(doc, AnalysisOptions(first_page=0, last_page=0))
    src = [s.source for s in whole.segments if "ratio of flux 0" in s.source]
    assert src == [s.source for s in first_only.segments if "ratio of flux 0" in s.source]
    assert "=" in src[0].replace('id="', "")  # 文書全体では本文のフォントなので、"=" は文字のまま


def test_url_at_the_end_of_a_line_does_not_extend_into_code_on_the_next_line():
    """行末の URL の一致を、次の行の等幅のコードまで広げない（コードのブロックは訳さない）。"""
    from spectra.core.classify import BlockStats

    block = _block(
        _line(
            _span("See the repository at", "Times-Roman", 9.0, 50, 140, 100),
            _span("https://example.org/tool", "Courier", 9.0, 142, 260, 100),
        ),
        _line(_span("result=compute_flux(alpha,beta,gamma)+offset*scale-bias/norm**2", "Courier", 9.0, 50, 360, 111)),
    )
    st = BlockStats(block)
    assert st.code_chars / st.chars > 0.5  # 次の行のコードは、コードとして数える
