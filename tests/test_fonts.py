import pytest

from spectra.core.fonts import (
    base_name,
    decode_symbol_font,
    is_math_font,
    is_math_span,
    is_mono_font,
    is_sans_font,
)


@pytest.mark.parametrize("name", ["CMMI10", "ABCDEF+CMSY7", "CMEX10", "MSBM10", "Symbol", "STIXTwoMath-Regular", "CambriaMath", "LMMathItalic10-Regular"])
def test_math_fonts(name):
    assert is_math_font(name)


@pytest.mark.parametrize("name", ["CMR10", "NimbusRomNo9L-Regu", "Times-Roman", "Helvetica", "CMTI10", "LinLibertineT"])
def test_text_fonts_are_not_math(name):
    assert not is_math_font(name)


def test_subset_prefix_removed():
    assert base_name("QWERTY+CMMI10") == "CMMI10"


@pytest.mark.parametrize("name", ["rtxmi", "ABCDEF+rtxmi", "rtxbmi", "rtxsy", "rpxmi", "txsy"])
def test_txfonts_raw_math_fonts(name):
    assert is_math_font(name)


def test_txfonts_math_roman_is_math_only_for_symbols():
    """rtxr は数式の "+" "=" や数字を組むが、本文の合字 "ff" "ffi" も組むので、英字は数式としない。"""
    assert not is_math_font("rtxr")
    for text in ("+", "=", "(2)"):
        assert is_math_span("rtxr", text, body_font="Times-Roman"), text
    for text in ("ff", "ffi", "fl", "/"):  # "/" は本文の "Keck/LWS" にも使われる
        assert not is_math_span("rtxr", text, body_font="Times-Roman"), text


def test_cmr_is_math_only_when_body_is_not_cm():
    assert is_math_span("CMR10", "softmax", body_font="NimbusRomNo9L-Regu")
    assert not is_math_span("CMR10", "softmax", body_font="CMR10")


def test_mono_and_sans():
    assert is_mono_font("SFTT1000") and is_mono_font("Courier")
    assert is_sans_font("Helvetica-Bold") and not is_sans_font("Times-Roman")


@pytest.mark.parametrize(
    "font",
    [
        "SourceCodePro-Regular", "FiraCode-Retina", "CMTT10", "Courier", "CodeNewRoman", "ABCDEF+SourceCodePro",
        "CascadiaCode-Regular", "JetBrainsMono-Regular", "Monaco", "Hack-Regular", "Menlo-Regular", "Consolas",
        "Inconsolata", "DejaVuSansMono", "LiberationMono", "SFTT1000", "LMMono10-Regular",
        "Cousine", "Iosevka", "AnonymousPro", "LucidaConsole", "PTMono-Regular", "CourierNewPSMT",
    ],
)
def test_code_fonts_are_mono(font):
    assert is_mono_font(font)


@pytest.mark.parametrize(
    "font",
    [
        "ArialUnicodeMS", "APZZPJ+ArialUnicodeMS", "LucidaSansUnicode", "Lucida Sans Unicode",
        "Code2000", "EncodeSans-Regular", "Barcode39", "QRCode", "Codex", "Decoder", "Hackney", "Times-Roman",
    ],
)
def test_unicode_fonts_are_not_mono(font):
    # "Unicode" の "code" で等幅と判定すると、これらのフォントで組んだ本文が「コード」として訳されない
    assert not is_mono_font(font)


def test_symbol_font_decoding():
    assert decode_symbol_font("Symbol", "a + b") == "α + β"
    assert decode_symbol_font("ABCDEF+SymbolMT", "W") == "Ω"
    assert decode_symbol_font("CMMI10", "a") == "a"
    assert decode_symbol_font("Symbol", "∑") == "∑"


@pytest.mark.parametrize(
    "name", ["RMTMI", "ABCDEF+RMTMIB", "RBLMI", "BLEX", "BLEX10", "TeX-matha10", "TeX-mathb9", "MarVoSym"]
)
def test_more_math_and_symbol_fonts_by_name(name):
    """MathTime（RMTMI・RBLMI・BLEX）、mathabx（TeX-matha・TeX-mathb）、絵記号の MarVoSym。"""
    assert is_math_font(name)


@pytest.mark.parametrize("name", ["BLEXSans", "rtxi", "rtxb", "rtxsc", "RMTMediumText"])
def test_names_near_the_new_math_fonts_are_text(name):
    """txfonts の本文の斜体・太字・スモールキャップ（rtxi・rtxb・rtxsc）は本文を組む。"""
    assert not is_math_font(name)


@pytest.mark.parametrize("name", ["NimbusMonL-Regu", "ABCDEF+NimbusMonL-Bold", "t1xtt", "t1xbtt"])
def test_more_mono_fonts_by_name(name):
    assert is_mono_font(name)


@pytest.mark.parametrize(
    "name", ["Symbol", "ABCDEF+Symbol", "SymbolMT", "Symbol-Bold", "Symbol,Italic", "SymbolPS", "Symbol1", "SYMBOL"]
)
def test_adobe_symbol_fonts_stay_math(name):
    assert is_math_font(name)
    assert decode_symbol_font(name, "a") == "α"


@pytest.mark.parametrize("name", ["SymbolicPressText", "Symbology-Regular", "ABCDEF+SymbolicSans"])
def test_names_that_only_start_with_symbol_are_text(name):
    """"Symbolic…" のように小文字が続く名前は Adobe の Symbol ではない（英字をギリシャ文字に変えない）。"""
    assert not is_math_font(name)
    assert decode_symbol_font(name, "alpha") == "alpha"


@pytest.mark.parametrize("name", ["NimbusMonetaSerif", "NimbusMonarch-Regular"])
def test_names_that_only_start_like_nimbus_mono_are_not_mono(name):
    assert not is_mono_font(name)


@pytest.mark.parametrize(
    "name", ["RMTMillerText", "RBLMIght", "BLEXSans", "Blex", "TeX-mathalpha", "MarVoSymbols", "rmtmi"]
)
def test_names_that_only_share_a_prefix_with_new_math_fonts_are_text(name):
    """名前を足した数式フォントと前の部分だけが同じ名前（"RMTMillerText"）は、本文用の別のフォント。"""
    assert not is_math_font(name)


@pytest.mark.parametrize("name", ["T1XTTutorialSerif", "t1xttutorial", "NimbusMonetaSerif"])
def test_names_that_only_share_a_prefix_with_new_mono_fonts_are_not_mono(name):
    assert not is_mono_font(name)


@pytest.mark.parametrize("name", ["T1XTT", "t1xtt", "NimbusMonL-Regu", "NimbusMonoPS-Regular"])
def test_new_mono_font_names_still_match(name):
    assert is_mono_font(name)
