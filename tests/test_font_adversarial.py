"""フォントの判定の敵対的テスト（作り物の PDF。tests/font_synth.py で、フォント名・Flags・Widths・Type3 などを決めて書く）。

- 退行の検出（REGRESSION）: 本文のフォントは、名前・属性が数式や記号に似ていても訳す。数式の断片を含む段落も訳す。
  実際の論文では、本文のフォントの多くに FontDescriptor の Symbolic フラグが立っている。また、合字・句読点・
  アクセント付きの字・語頭の 1 字だけを組む補助のフォント（英単語を作らない、1 字のスパンばかり）も本文の一部。
- 目標（TARGET）: 見たことのない名前の数式・記号・等幅のフォントを、名前に頼らず見分ける。まだ満たさないものは
  xfail（strict でない）にして、実装が満たしたら XPASS で分かるようにする（満たしたものは _targets でふつうのテストに）。
"""

from __future__ import annotations

import random
import re

import pymupdf
import pytest
from font_synth import WORDS, Font, Para, build_pdf, prose

from spectra.core.analysis import analyze_document
from spectra.core.fonts import base_name
from spectra.core.markup import to_plain

BODY = {"B": Font(b"Times-Roman")}
LETTERS = list("xyzabcnkt")
MATHSYM = list("∑∫≤≥∂∇∞≈±×")
GREEK = list("αβγδεθλμνπρστφψω")
PUA = [chr(0xE000 + i) for i in range(0, 40, 3)]
CODE = ["foo_bar()", "x = 1;", "--verbose", "self.run"]


# ---- 文書の組み立て ---------------------------------------------------------------


def inline_doc(rng, key, tokens, display=True):
    """Times の本文の段落に、試すフォントの短い断片を空白で区切って埋め込む（display なら独立数式の行も置く）。"""
    pages = []
    for _ in range(2):
        paras = [Para([("B", "1 Introduction")], size=12)]
        for i in range(5):
            runs = []
            for _j in range(4):
                runs += [("B", prose(rng, rng.randint(8, 14)) + " where "), (key, rng.choice(tokens)),
                         ("B", " is " + prose(rng, rng.randint(3, 6))[:-1] + " ")]
            paras.append(Para(runs))
            if display and i % 2 == 0:
                paras.append(Para([(key, " ".join(rng.choice(tokens) for _ in range(6)))], center=True))
        pages.append(paras)
    return pages


def prose_doc(rng, key, heading=None):
    """試すフォントで本文の段落を組む。"""
    return [
        [Para([(heading or key, f"{p + 1} Section Title Of The Part")], size=12)]
        + [Para([(key, prose(rng, rng.randint(45, 60)))]) for _ in range(5)]
        for p in range(2)
    ]


def mixed_doc(rng, key):
    """Times の本文の中に、試すフォントの段落と、語単位の強調が混じる。"""
    pages = []
    for _ in range(2):
        paras = []
        for i in range(6):
            if i % 2:
                paras.append(Para([(key, prose(rng, 50))]))
            else:
                words = " ".join(rng.choice(WORDS) for _ in range(3))
                paras.append(Para([("B", prose(rng, 20) + " "), (key, words), ("B", " " + prose(rng, 20))]))
        pages.append(paras)
    return pages


def split_doc(rng, key, pick):
    """語の一部（合字・句読点・アクセント付きの字・語頭の字）だけを、空白なしに別のフォントで組む。"""
    pages = []
    for _ in range(2):
        paras = []
        for _i in range(5):
            runs = []
            for w in prose(rng, 55).split(" "):
                runs += pick(key, w) or [("B", w)]
                runs.append(("B", " "))
            paras.append(Para(runs))
        pages.append(paras)
    return pages


def lig(key, w, table=None):
    for g in ("ffi", "fi", "fl", "ff"):
        i = w.find(g)
        if i >= 0:
            out = [("B", w[:i])] if i else []
            out.append((key, (table or {}).get(g, g)))
            return out + ([("B", w[i + len(g):])] if w[i + len(g):] else [])
    return None


def punct(key, w):
    if w.endswith("."):
        return [("B", w[:-1]), (key, "’"), ("B", "s"), (key, ".")]
    if len(w) > 6:
        return [(key, "“"), ("B", w), (key, "”"), (key, "—")]
    return None


def accent(key, w):
    acc = {"e": "é", "u": "ü", "c": "ç", "a": "à", "o": "ö"}
    for i, ch in enumerate(w):
        if ch in acc and 0 < i < len(w) - 1:
            return [("B", w[:i]), (key, acc[ch]), ("B", w[i + 1:])]
    return None


def initial(key, w):
    return [(key, w[0].upper()), ("B", w[1:].upper())] if len(w) > 3 else None


# ---- 計測 -------------------------------------------------------------------------


def measure(fonts: dict[str, Font], build, seed: str, tmp_path) -> tuple[float, float]:
    """(試すフォントの文字のうち訳文へ回る割合, Times の本文の文字のうち訳す段落にある割合)。

    訳文へ回る = 訳す段落にあり、保護（数式などのプレースホルダ）に入らない。
    """
    all_fonts = dict(BODY)
    all_fonts.update(fonts)
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf(all_fonts, build(random.Random(seed))))
    doc = pymupdf.open(path)
    res = analyze_document(doc)
    # ブロック（page, bbox）→ そのブロックの保護された文字列
    protected: dict[tuple, str] = {}
    for seg in res.segments:
        runs = "\x00".join(r.text for r in seg.runs.values())
        for reg in seg.regions:
            protected[(reg.page, tuple(reg.rect))] = runs
        assert to_plain(seg.source) is not None
    test_total = test_free = body_total = body_tr = 0
    for pa in res.pages:
        for d in pa.decisions:
            runs = protected.get((d.block.page, tuple(d.block.bbox)), "")
            for s in d.block.spans:
                t = s.text.strip()
                if not t:
                    continue
                if base_name(s.font).startswith("Times"):
                    body_total += len(t)
                    body_tr += len(t) * d.translate
                else:
                    test_total += len(t)
                    if d.translate and t not in runs:
                        test_free += len(t)
    assert test_total and body_total
    return test_free / test_total, body_tr / body_total


# ---- 退行の検出：訳されるべきもの ----------------------------------------------------

PROSE_FONTS = {
    "unknown-name": Font(b"Qwerty-Regular"),
    "stix-two-text": Font(b"STIXTwoText"),
    "noto-sans-math-prose": Font(b"NotoSansMath-Regular"),
    "math-in-name-prose": Font(b"MathBodyText"),
    "symbolic-flag-truetype": Font(b"Calibri", flags=4, kind="TrueType"),
    "symbolic-flag-subset": Font(b"ABCDEF+Garamond", flags=4, kind="TrueType"),
    "no-widths": Font(b"NoWidthsSerif", widths="none"),
    "all-widths-equal": Font(b"ConstWidths", widths="const500"),
    "no-descriptor": Font(b"NoDescriptor", flags=None),
    "cid-identity-h": Font(b"BodyCID", kind="Type0", flags=4),
    "type3-bitmap": Font(b"BodyType3Img", kind="Type3", flags=None, type3_image=True),
    "monospaced-widths-no-flag": Font(b"PlainBodyW", flags=32, widths="mono"),
    "fixedpitch-flag-prose": Font(b"PlainBodyTT", flags=1 | 32, widths="mono"),
    "rtxi": Font(b"rtxi", flags=98, italic_angle=-15),
    "rtxb": Font(b"rtxb"),
    "pua-ligatures": Font(b"LigSerif", flags=4, kind="TrueType"),
}


@pytest.mark.parametrize("case", sorted(PROSE_FONTS))
def test_body_font_is_translated(case, tmp_path):
    """本文を組むフォントは、名前・Flags・Widths・種類が何であれ訳す（判定の変更で本文を落とさない）。"""
    font = PROSE_FONTS[case]

    def build(rng):
        pages = prose_doc(rng, "P")
        if case == "pua-ligatures":
            for paras in pages:
                for p in paras:
                    p.runs = [(k, t.replace("fi", "").replace("fl", "")) for k, t in p.runs]
        return pages

    # 本文がすべて試すフォントなので、見出しだけ Times にして「本文の割合」を測れるようにする
    def build_with_times_heading(rng):
        pages = build(rng)
        for paras in pages:
            paras.insert(0, Para([("B", prose(rng, 30))]))
        return pages

    free, body = measure({"P": font}, build_with_times_heading, case, tmp_path)
    assert free >= 0.9, f"{case}: 本文の {1 - free:.0%} が訳されない"
    assert body >= 0.8


MIXED = {
    "symbolic-flag-unknown": Font(b"XyzSans", flags=4, kind="TrueType"),
    "equal-widths": Font(b"EvenSerif", widths="const500"),
}


@pytest.mark.parametrize("case", sorted(MIXED))
def test_secondary_text_font_is_translated(case, tmp_path):
    free, body = measure({"P": MIXED[case]}, lambda r: mixed_doc(r, "P"), case, tmp_path)
    assert free >= 0.9 and body >= 0.8


WORD_PARTS = {
    "ligature-font": (Font(b"ABCDEF+Unk7a2f+fb", flags=4), lig),
    "punctuation-font": (Font(b"ABCDEF+Unk7a2f+20", flags=4), punct),
    "accented-letter-font": (Font(b"ABCDEF+Unk7a2f+02", flags=4), accent),
    "initial-letter-font": (Font(b"ABCDEF+UnkSerif-F"), initial),
    "type3-ligature-font": (Font(b"T3Lig", kind="Type3", flags=None, type3_image=True), lig),
}


@pytest.mark.parametrize("case", sorted(WORD_PARTS))
def test_word_part_font_is_not_protected(case, tmp_path):
    """語の一部だけを組む補助のフォント（英単語を作らず、1〜2 字のスパンばかり）を、数式・記号として保護しない。

    実際の論文の "…+fb"（合字）・"…+20"（句読点）・"…+02"（アクセント付きの字）・"…-F"（語頭の字）に似せたもの。
    保護すると、語の途中にプレースホルダが入り、訳文が壊れる。
    """
    font, pick = WORD_PARTS[case]
    free, body = measure({"T": font}, lambda r: split_doc(r, "T", pick), case, tmp_path)
    assert free >= 0.9, f"{case}: 語の一部の {1 - free:.0%} が保護された"
    assert body >= 0.8


INLINE_TRANSLATE = {
    "italic-emphasis-unknown": (Font(b"WxItal", flags=98, italic_angle=-15),
                                ["i.e.", "et al.", "in situ", "a priori", "vice versa"]),
    "single-letter-words": (Font(b"UnkSerif"), ["a", "I", "A"]),
}


@pytest.mark.parametrize("case", sorted(INLINE_TRANSLATE))
def test_inline_words_in_unknown_font_are_translated(case, tmp_path):
    font, tokens = INLINE_TRANSLATE[case]
    free, body = measure({"P": font}, lambda r: inline_doc(r, "P", tokens, display=False), case, tmp_path)
    assert free >= 0.9 and body >= 0.8


# ---- 退行の検出：v0.5.1 でも保護されているもの -------------------------------------------

PROTECTED_NOW = {
    "math-symbols-unknown-name": (Font(b"ZqMy-Regular"), MATHSYM),
    "greek-unknown-name": (Font(b"GrkVar10", flags=98), GREEK),
    "pua-symbolic": (Font(b"MarVoSym", flags=4, kind="TrueType"), PUA),
    "pua-nonsymbolic": (Font(b"IconGlyphs"), PUA),
    "type3-vector-symbols": (Font(b"T3Sym", kind="Type3", flags=4), MATHSYM),
}


@pytest.mark.parametrize("case", sorted(PROTECTED_NOW))
def test_symbols_stay_protected_and_paragraph_translated(case, tmp_path):
    font, tokens = PROTECTED_NOW[case]
    free, body = measure({"T": font}, lambda r: inline_doc(r, "T", tokens), case, tmp_path)
    assert free <= 0.05
    assert body >= 0.8, "記号を含む本文の段落ごと訳さなくなった"


# ---- 壊れた名前でも落ちない --------------------------------------------------------------

ODD_NAMES = [b"", b"ABCDEF+", b"X" * 20000, b"Odd(Name)<x>[y]{z}/%#", "FöntéMath".encode("latin-1"),
             "数式フォント".encode(), b"My Math Font Regular", b"(.*)+[^a]Math\\"]


@pytest.mark.parametrize("name", ODD_NAMES, ids=range(len(ODD_NAMES)))
def test_odd_font_names_do_not_break_analysis(name, tmp_path):
    free, body = measure({"T": Font(name, flags=4)}, lambda r: inline_doc(r, "T", MATHSYM), "odd", tmp_path)
    assert body >= 0.8


# ---- 目標（仕様）：名前に頼らず見分ける -------------------------------------------------

TARGET_PROTECT = {
    "rmtmi-letters": (Font(b"RMTMI", flags=98, italic_angle=-15), LETTERS),
    "tex-matha-letters": (Font(b"TeX-matha-Italic", flags=98, italic_angle=-15), LETTERS),
    "unknown-italic-variables": (Font(b"QzvRegular", flags=98, italic_angle=-15), LETTERS),
    "type3-variables": (Font(b"T3Var", kind="Type3", flags=None), LETTERS),
    "type3-bitmap-variables": (Font(b"T3ImgVar", kind="Type3", flags=None, type3_image=True), LETTERS),
    "identity-h-without-tounicode": (Font(b"CIDMathX", kind="Type0", tounicode=False, flags=4), list("abcxyz")),
    "formulas-in-unknown-font": (Font(b"Ykq7", flags=4), ["x+y", "a=b", "f(x)", "n−1", "2k+1"]),
    "fixedpitch-flag-code": (Font(b"PlainType10", flags=1 | 32, widths="mono"), CODE),
    "monospaced-widths-code": (Font(b"NimbusMonL-Regu", flags=32, widths="mono"), CODE),
}


def _targets(cases: dict, achieved: set[str], reason: str) -> list:
    """実装が満たした目標はふつうのテストに、まだのものは xfail（strict でない）にする。"""
    mark = pytest.mark.xfail(strict=False, reason=reason)
    return [pytest.param(c, marks=() if c in achieved else (mark,)) for c in sorted(cases)]


@pytest.mark.parametrize(
    "case",
    _targets(TARGET_PROTECT, {"rmtmi-letters", "tex-matha-letters"}, "目標: 名前の手がかりの無い数式・コードのフォント"),
)
def test_target_unknown_math_or_code_font_is_protected(case, tmp_path):
    font, tokens = TARGET_PROTECT[case]
    free, body = measure({"T": font}, lambda r: inline_doc(r, "T", tokens), case, tmp_path)
    assert body >= 0.8, "数式の断片を含む本文の段落ごと訳さなくなった"
    assert free <= 0.05


TARGET_TRANSLATE = {
    "stix-two-math-prose": Font(b"STIXTwoMath-Regular"),
    "symbola-prose": Font(b"SymbolaBook"),
    "symbol-text-prose": Font(b"Symbol-Text"),
    "type3-vector-prose": Font(b"BodyType3", kind="Type3", flags=None),
}


@pytest.mark.parametrize(
    "case",
    _targets(TARGET_TRANSLATE, {"stix-two-math-prose", "symbola-prose"}, "目標: 名前（Symbol）や Type3 の描画で本文を落とす"),
)
def test_target_prose_in_misleading_font_is_translated(case, tmp_path):
    def build(rng):
        pages = prose_doc(rng, "P")
        for paras in pages:
            paras.insert(0, Para([("B", prose(rng, 30))]))
        return pages

    free, body = measure({"P": TARGET_TRANSLATE[case]}, build, case, tmp_path)
    assert free >= 0.9 and body >= 0.8


# ---- 語の途中に記号を組むフォント（中身で数式とする規則に対する境界の例） ----------------------------

_PLACEHOLDER_IN_WORD = re.compile(r"[A-Za-z]<x id=\"\d+\"/>[A-Za-z]")


def minus_hyphen(key, w):
    """複合語のハイフンを U+2212（Sm）で組む（"non−linear" のように、語の途中で空白なし）。"""
    return [("B", w[:3]), (key, "−"), ("B", w[3:])] if len(w) > 5 and not w.endswith(".") else None


def greek_and_accent():
    """単独の μ・− と、語の途中の é を同じフォントで組む（記号の多い代替フォント）。"""
    n = [0]

    def pick(key, w):
        n[0] += 1
        if n[0] % 5 == 0 and len(w) > 4:
            return [("B", w[:2]), (key, "é"), ("B", w[3:])]
        if n[0] % 5 in (1, 2):
            return [("B", w + " "), (key, "μ" if n[0] % 2 else "\u2212"), ("B", "m")]
        return None

    return pick


@pytest.mark.parametrize("make", [lambda: minus_hyphen, greek_and_accent], ids=["minus-hyphen", "greek-and-accent"])
def test_symbol_font_inside_words_does_not_split_words(make, tmp_path):
    """記号・ギリシャ文字が多いフォントでも、語の途中（前後に英字が空白なしで続く）の字を保護しない。

    保護すると、訳文に渡す文が "the<x id="0"/>refore" のように語の途中で切れる。
    """
    fonts = dict(BODY)
    fonts["T"] = Font(b"ABCDEF+UnkSym", flags=4)
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf(fonts, split_doc(random.Random("w"), "T", make())))
    res = analyze_document(pymupdf.open(path))
    split = [m for seg in res.segments for m in _PLACEHOLDER_IN_WORD.findall(seg.source)]
    assert not split, f"語の途中のプレースホルダ {len(split)} 個"


# ---- 送り幅がすべて同じフォントで組んだ英文（送り幅で等幅とする規則に対する境界の例） ----------------------


def _abstract_doc(rng, key):
    first = [Para([(key, prose(rng, 70))], size=9)] + [Para([("B", prose(rng, 55))]) for _ in range(4)]
    return [first, [Para([("B", prose(rng, 55))]) for _ in range(5)]]


def _caption_doc(rng, key):
    first = [Para([("B", prose(rng, 55))]) for _ in range(3)]
    first += [Para([(key, "Figure 1. " + prose(rng, 25))]), Para([("B", prose(rng, 55))])]
    return [first, [Para([("B", prose(rng, 55))]) for _ in range(5)]]


EQUAL_WIDTH_PROSE = {
    # 比例のフォントだが /Widths がすべて同じ値（作りの雑な PDF）で組んだ概要
    "abstract-constant-widths": (Font(b"AbsSerif", widths="const500"), _abstract_doc),
    # 等幅のフォント（名前は手がかりにならない）で組んだ概要
    "abstract-monospaced": (Font(b"AbsPlain", widths="mono"), _abstract_doc),
    "headings-monospaced": (Font(b"HeadPlain", widths="mono"), lambda r, k: prose_doc(r, "B", heading=k)),
    "caption-monospaced": (Font(b"CapPlain", widths="mono"), _caption_doc),
}


@pytest.mark.parametrize("case", sorted(EQUAL_WIDTH_PROSE))
def test_english_prose_in_equal_width_font_is_translated(case, tmp_path):
    """送り幅がすべて同じフォントでも、英文の段落・見出し・キャプションはコードとして落とさない（v0.5.1 は訳す）。"""
    font, build = EQUAL_WIDTH_PROSE[case]
    free, body = measure({"P": font}, lambda r: build(r, "P"), case, tmp_path)
    assert free >= 0.9, f"{case}: 英文の {1 - free:.0%} が訳されない"
    assert body >= 0.8
