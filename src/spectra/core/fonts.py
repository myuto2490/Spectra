"""PDF 内フォント名の判定（数式・等幅・セリフ）。

フォント名には `ABCDEF+CMMI10` のようなサブセット接頭辞が付くため除去してから判定する。
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")

# 数式専用フォント。CMR（Computer Modern Roman）は本文にも使われるため含めない。
# Adv* は Elsevier の古い組版の記号フォント（"=" が "¼"、"−" が "\x03"、根号の上線が "ﬃ" として取り出される）。
# AdvEls-ent* は 1 字ずつの特殊文字のフォントで、"°" が "1"、"±" が "7"、"∼" が "X" のように、論文ごとに別の文字として
# 取り出される。正しい文字に対応づけられないので、数式と同じく元の字形のまま残す。
# RMTMI・RMTMIB・RBLMI・BLEX は MathTime（Y&Y）の数式の斜体・太字・拡張、TeX-matha・TeX-mathb は mathabx の記号。
# 大文字・小文字を区別し、後に小文字が続く名前（"RMTMillerText"）は別のフォントとする
# MarVoSym は電話・封筒などの絵記号（1 字ずつ英字として取り出される）。
# 番号だけの名前の AdvP4C4E74 などは、論文によって本文の Times のこともあるので、ここには含めず文書ごとに決める（_ADV_NUMBERED）
_MATH_FONT = re.compile(
    r"""^(
        CMMI | CMBSY | CMSY | CMEX | CMMIB | MSAM | MSBM | EUFM | EUFB | EUSM | EURM | RSFS |
        LMMathItalic | LMMathSymbols | LMMathExtension | LMMath |
        r?txmi | r?txbmi | r?txsy | r?txex | r?pxmi | r?pxbmi | r?pxsy | r?pxex | txsya | pxsya | ntxmi | ntxsy | ntxexx |
        stix.*math | xits.*math | cambria.?math | latinmodern.?math | asana.?math |
        tex.?gyre.*math | fira.?math | garamond.?math | libertinus.?math |
        MTSY | MTMI | MTEX | MT.?Extra | Euclid | esint | stmary | wasy | bbm | dsrom |
        Symbol(?-i:(?![a-z])) | MathematicalPi | Mathematica | MathJax | KaTeX_(?!Main) |
        Adv(PSMP | PSSym | PSMSAM | PSMSBM | MTSY | MTMI | MTEX | Pi\d | MacMthSy\w* | Els-ent\d+) |
        (?-i:(?:RMTMIB? | RBLMI | TeX-math[ab]\d* | MarVoSym)(?![a-z]) | BLEX\d*$)
    )""",
    re.IGNORECASE | re.VERBOSE,
)

# 名前が番号だけの Elsevier のフォント。記号フォント（AdvP4C4E74 など）のことも、本文の Times（AdvP4DF60E など）のこともある
_ADV_NUMBERED = re.compile(r"^AdvP[0-9A-F]{6}$")
# 文書の中で文章を組んでいるとわかった、番号だけの名前のフォント（find_text_fonts）。解析の間だけ設定する
_TEXT_FONTS: ContextVar[frozenset[str]] = ContextVar("text_fonts", default=frozenset())

# 等幅のフォントの名前。"code" だけでは当てない（ArialUnicodeMS・LucidaSansUnicode・Code2000・Encode Sans・
# Barcode39・Codex などは等幅ではなく、本文に使われることもある）。"code" を含む等幅のフォントは名前で並べる
_MONO_FONT = re.compile(
    r"(mono|courier|consol|menlo|monaco|inconsolata|cousine|iosevka|anonymous.?pro|^hack(?![a-z])|"
    r"source.?code|fira.?code|cascadia.?code|code.?new.?roman|jetbrains|"
    r"^cmtt|^sftt|^lmmono|^txtt|^t1xb?tt(?-i:(?![a-z]))|^pcrr|^nimbusmon[ol](?-i:(?![a-z]))|typewriter|^lmtt)",
    re.IGNORECASE,
)

_SANS_FONT = re.compile(
    r"(sans|helvet|arial|^cmss|^lmss|^sfss|verdana|tahoma|calibri|segoe|gothic|"
    r"roboto|inter\b|lato|open.?sans|source.?sans|fira.?sans|nimbussan|myriad|frutiger|avenir)",
    re.IGNORECASE,
)

_MATH_CHARS = set(
    "∑∏∫∮√∂∇∞≈≠≡≤≥≪≫∈∉∋⊂⊃⊆⊇∪∩∧∨¬∀∃∅→←↔⇒⇐⇔↦×÷±∓·∘⊗⊕⊙†‡′″ˆ˜⟨⟩‖∥⊤⊥"
    "αβγδεζηθικλμνξοπρστυφχψωϵϑϕϖϱςΓΔΘΛΞΠΣΥΦΨΩ"
)


@lru_cache(maxsize=1024)
def base_name(font: str) -> str:
    return _SUBSET_PREFIX.sub("", font or "")


@lru_cache(maxsize=1024)
def _name_info(font: str) -> tuple[str, bool, bool]:
    """フォント名から決まること（基本名、番号名の Adv か、名前で数式か）。解析の間に何度も引くので覚えておく。"""
    name = base_name(font)
    return name, bool(_ADV_NUMBERED.match(name)), _is_named_math_font(name)


def is_math_font(font: str) -> bool:
    """数式・記号のフォントか（名前、または文書の中での使われ方から）。"""
    name, adv, named = _name_info(font)
    if adv:
        return name not in _TEXT_FONTS.get()
    profile = _PROFILE.get()
    if profile is not None:
        if name in profile.math:
            return True
        if name in profile.text:
            return False
    return named


def is_named_math_font(font: str) -> bool:
    """名前で数式・記号のフォントとわかるか（文書の中での使われ方は見ない）。

    ブロックを「数式を含む」として、斜体の 1 文字や本文と別の系統の CMR まで数式とみなす判定（has_math）には、
    これを使う。中身から数式としたフォント（その文書で "±" "=" だけを組む本文用のフォントなど）は、
    そのフォントの文字だけを数式とし、同じブロックの本文の判定は変えない。
    """
    name = base_name(font)
    if _ADV_NUMBERED.match(name):
        return name not in _TEXT_FONTS.get()
    profile = _PROFILE.get()
    if profile is not None and name in profile.text:
        return False  # 名前は数式だが、この文書では英語の文章を組んでいる（STIX Two Math の本文など）
    return _is_named_math_font(name)


@lru_cache(maxsize=1024)
def _is_named_math_font(name: str) -> bool:
    return bool(_MATH_FONT.match(name))


_WORD = re.compile(r"[A-Za-z]{2,}")
_LIGATURES = re.compile(r"(ff|fi|ffi|fl|ffl)+")  # 根号の上線は "ffiffi…" として取り出される
_MIN_DISTINCT_WORDS = 5


def find_text_fonts(spans: Iterable[tuple[str, str]]) -> frozenset[str]:
    """番号だけの名前の Elsevier のフォントのうち、文章を組んでいるもの（異なる英単語が 5 つ以上）。

    spans は (フォント名, 文字列) の並び。記号フォントの文字は "¼" "\x03" "ﬃ" などで、英単語にならない。
    """
    words: dict[str, set[str]] = defaultdict(set)
    for font, text in spans:
        name = base_name(font)
        if _ADV_NUMBERED.match(name) and len(words[name]) < _MIN_DISTINCT_WORDS:
            words[name].update(w.lower() for w in _WORD.findall(text) if not _LIGATURES.fullmatch(w))
    return frozenset(name for name, ws in words.items() if len(ws) >= _MIN_DISTINCT_WORDS)


def has_numbered_adv_fonts(font_names: Iterable[str]) -> bool:
    return any(_ADV_NUMBERED.match(base_name(f)) for f in font_names)


@contextmanager
def text_fonts(names: frozenset[str]) -> Iterator[None]:
    """この中では、names のフォントを（名前が記号フォントに似ていても）本文のフォントとして扱う。"""
    token = _TEXT_FONTS.set(names)
    try:
        yield
    finally:
        _TEXT_FONTS.reset(token)


def is_named_mono_font(font: str) -> bool:
    """名前で等幅とわかるか（文書の中の送り幅は見ない）。"""
    return _is_named_mono_font(base_name(font))


def is_mono_font(font: str) -> bool:
    """等幅のフォントか（名前、または文書の中の送り幅から）。"""
    name = base_name(font)
    if _is_named_mono_font(name):
        return True
    profile = _PROFILE.get()
    return profile is not None and name in profile.mono


@lru_cache(maxsize=1024)
def _is_named_mono_font(name: str) -> bool:
    return bool(_MONO_FONT.search(name))


@lru_cache(maxsize=1024)
def is_sans_font(font: str) -> bool:
    return bool(_SANS_FONT.search(base_name(font)))


def has_math_chars(text: str) -> bool:
    return any(c in _MATH_CHARS for c in text)


def math_char_ratio(text: str) -> float:
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    return sum(c in _MATH_CHARS for c in chars) / len(chars)


_GARBLED = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ue000-\uf8ff]")

_CM_TEXT_FONT = re.compile(r"^(CMR|CMBX|CMB\d|CMSL|LMRoman|LMRomanSlant|CMU\s?Serif)", re.IGNORECASE)
# txfonts・pxfonts の数式の立体（"+" "=" "(" や数字）。本文の合字 "ff" "ffi" や "Keck/LWS" の "/" もこのフォントで
# 組まれるので、英字と単独の "/" は数式としない
_TX_MATH_ROMAN = re.compile(r"^r[tp]xr$", re.IGNORECASE)


def is_symbol_run(text: str) -> bool:
    """数式の記号（ギリシャ文字・∑ √ ∞ など）か、対応が壊れた文字（私用領域・制御文字）だけのスパンか。

    フォントによらず、長さによらない（"αβ∑√∞∫" のような記号の列を、訳文に文字として渡さない）。
    ASCII の "=" "+" や英字・数字・句読点を含むものと、ギリシャ語の語句（2 文字以上のギリシャ文字の語）は当たらない。
    """
    t = text.strip()
    if not t or (t[0] not in _MATH_CHARS and not _GARBLED.match(t[0])):
        return False  # ほとんどのスパン（英字で始まる）は、ここで決まる
    chars = [c for c in t if not c.isspace()]
    if not all(c in _MATH_CHARS or _GARBLED.match(c) for c in chars):
        return False
    if all(c.isalpha() for c in chars):
        # ギリシャ文字だけなら、1 文字ずつの変数（"α β γ"）のときだけ。"φως και γη" はギリシャ語の語句
        return all(len(w) == 1 for w in text.split())
    return True


def is_math_span(font: str, text: str, body_font: str) -> bool:
    """数式の一部とみなすスパンか。

    本文が Times 等の論文では、数式中の関数名（softmax 等）や数字は CMR で組まれる。
    本文フォント自体が CMR の論文（素の LaTeX）ではこの規則は適用しない。
    """
    if is_math_font(font):
        return True
    t = text.strip()
    if t and len(t) <= 4 and _GARBLED.search(t):
        return True  # 制御文字・私用領域の文字は、文字の対応が壊れた記号（訳文に出せないので元の字形のまま残す）
    if t and len(t) <= 4 and math_char_ratio(t) >= 0.5:
        return True
    name = base_name(font)
    if _TX_MATH_ROMAN.match(name):
        return bool(t) and t != "/" and not any(c.isalpha() for c in t) and not _same_family(name, body_font)
    return bool(_CM_TEXT_FONT.match(name)) and not _same_family(name, body_font)


def _same_family(a: str, b: str) -> bool:
    strip = re.compile(r"\d+(\.\d+)?$")
    return strip.sub("", a).lower()[:5] == strip.sub("", base_name(b)).lower()[:5]


# Adobe の Symbol フォント（Symbol・SymbolMT・Symbol-Bold・Symbol,Italic・SymbolPS・Symbol1 など）。
# "Symbolic…" のように小文字が続く名前は、別の（本文用の）フォント
_ADOBE_SYMBOL = re.compile(r"^(?i:symbol)(?![a-z])")

# Adobe Symbol エンコーディング（ToUnicode の無い Symbol フォントは英字として取り出される）
_SYMBOL_MAP = str.maketrans(
    "abgdezhqiklmnxoprstufcywjvJVABGDEZHQIKLMNXOPRSTUFCYW",
    "αβγδεζηθικλμνξοπρστυφχψωϕϖϑςΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ",
)


def decode_symbol_font(font: str, text: str) -> str:
    """Symbol フォントのスパンで英字になってしまった文字をギリシャ文字に戻す。"""
    if not _ADOBE_SYMBOL.match(base_name(font)) or not text.isascii():
        return text
    return text.translate(_SYMBOL_MAP)


# ---- 文書の中での使われ方による判定 ------------------------------------------------
# 名前の一覧に無いフォントも、文書全体で組んでいる文字から判定する。根拠が強いときだけ名前の判定を変え、
# 迷うときは名前の判定のまま（本文を誤って訳さなくしない）。判定は文書ごとで、解析の間だけ ContextVar に置く。


@dataclass(frozen=True)
class FontProfile:
    """1 つの文書の、名前によらないフォントの判定。名前はサブセット接頭辞を除いたもの。"""

    math: frozenset[str] = frozenset()  # 中身から数式・記号のフォントとしたもの
    mono: frozenset[str] = frozenset()  # 送り幅から等幅としたもの
    text: frozenset[str] = frozenset()  # 名前は数式だが、英語の文章を組むので本文としたもの
    reasons: Mapping[str, str] = field(default_factory=dict)  # 判定の理由（フォント名と数だけ。本文は含めない）


_PROFILE: ContextVar[FontProfile | None] = ContextVar("font_profile", default=None)


@contextmanager
def font_profile(profile: FontProfile | None) -> Iterator[None]:
    """この中では、profile の判定を名前の判定に加える。None なら名前だけで判定する（外側の文書の判定を使わない）。"""
    token = _PROFILE.set(profile)
    try:
        yield
    finally:
        _PROFILE.reset(token)


# 文字が 2 つ続くスパン（英単語、合字の "ff" "fi"、下付きの "tr"、アクセント字の "été" "ça"、ギリシャ語の "λογος"）を
# 組むフォントは、語（の一部）を組むので数式としない。英字に限らず、どの文字の続きも数える。ただし数式用英数字
# （"𝑥𝑦"）は続きに数えず、基本のギリシャ文字だけの 2 字（"αβ" は数式の積のことがある）は語としない
_LETTER_RUN = re.compile(r"[^\W\d_\U0001D400-\U0001D7FF]{2,}")


def _is_greek(c: str) -> bool:
    return 0x370 <= ord(c) <= 0x3FF


def _sets_word(t: str) -> bool:
    """t が語（の一部）を含むか。英字・アクセント字を含む 2 字以上の続きか、ギリシャ文字だけなら 3 字以上の続き。"""
    return any(
        len(run) >= 3 or not all(_is_greek(c) for c in run) for run in _LETTER_RUN.findall(t)
    )
# 中身から数式とする条件（文書全体の、そのフォントのスパンについて）
_MIN_SPANS = 5  # これより少ないフォントは、根拠が弱いので名前の判定のまま
_MIN_SINGLE = 0.6  # 1 文字のスパンの割合
_MIN_SYMBOLS = 5  # 数式の記号（ギリシャ文字・数学記号）の字数
_MIN_SYMBOL_SHARE = 0.6  # 文字（空白を除く。句読点を含む）のうち、数式の記号の割合


def _is_math_symbol(c: str) -> bool:
    """数式の記号とみなす文字。ギリシャ文字（数式用を含む）・数学記号（Unicode の Sm）・数式用英数字。

    私用領域（合字の ﬁ を割り当てるフォントがある）・制御文字・その他の記号（Zapf Dingbats の印・©・°）・
    英字（語頭の飾り文字・スモールキャップ）・アクセント付きの字・数字（脚注の番号）・句読点は数えない。
    """
    o = ord(c)
    return (
        0x370 <= o <= 0x3FF
        or 0x1D400 <= o <= 0x1D7FF
        or c in _MATH_CHARS
        or unicodedata.category(c) == "Sm"
    )


@dataclass
class _Usage:
    spans: int = 0
    single: int = 0
    symbols: int = 0
    chars: int = 0
    letters: int = 0
    words: int = 0  # 3 文字以上の英字の続きの数（等幅の候補にだけ使う。数えるのは打ち切る）
    has_word: bool = False
    in_word: int = 0  # 前後とも空白なしで英字 2 字以上に挟まれたスパン（"non" "−" "linear"）
    article: int = 0  # 英語の文の中の 1 文字の語（"a" "A" "I"）だけのスパン


# 送り幅から等幅とする条件
_MIN_MONO_GLYPHS = 15  # 幅を持つグリフの数（少ないサブセットは、たまたま同じ幅になる）
_MIN_MONO_LETTERS = 0.5  # 英字の割合（記号・印のフォントは送り幅が揃っていても等幅の文章ではない）
_MIN_MONO_WORDS = 2
_WORD3 = re.compile(r"[A-Za-z]{3,}")
# CJK のフォントは、半角の英字の送り幅がすべて同じ（MS 明朝の 500 など）だが、等幅の文章ではない
# （日本の著者の英語の論文で、見出し・要旨だけを MS 明朝で組むことがある）
_CJK_FONT = re.compile(
    r"(mincho|gothic|simsun|simhei|nsimsun|mingliu|batang|gulim|dotum|gungsuh|ryumin|heisei|kozmin|kozgo|"
    r"hiragino|meiryo|yu.?(mincho|gothic)|msung|mhei|stsong|stheiti|kaiti|fangsong|songti|heiti|"
    r"noto.?(sans|serif).?(cjk|jp|sc|tc|kr)|source.?han|ipa.?(ex)?(mincho|gothic|p?mincho|p?gothic))",
    re.IGNORECASE,
)

# 送り幅を調べる関数。フォント名を受け取り、幅を持つグリフがすべて同じ幅で、その数が十分なら True
UniformWidths = Callable[[str], bool]

# 名前は数式でも、本文として使われることがある Unicode の数式フォントの系統。CM・LM・tx・px・Symbol・Adv・MT* の
# 数式フォントは、英字を組んでいても数式の変数（斜体の 1 文字や関数名）なので対象にしない
_UNICODE_MATH = re.compile(
    r"(stix.*math|xits.*math|cambria.?math|libertinus.?math|garamond.?math|fira.?math|asana.?math|tex.?gyre.*math)",
    re.IGNORECASE,
)
# 本文に戻す条件（保守的に。迷えば名前の判定のまま）
_MIN_TEXT_WORDS = 20  # 異なる英単語（3 文字以上）
_MIN_TEXT_SENTENCES = 0.5  # 文らしいスパン（英単語 3 つ以上で、数式の記号を含まない）の割合
_MAX_TEXT_SYMBOLS = 0.02  # 数式の記号（"=" "+" "−" "×" など）の割合。言葉で書いた式（"Total cost = fixed cost + …"）を除く
_MAX_TEXT_SINGLE = 0.3  # 1 文字のスパンの割合
_MIN_TEXT_LETTERS = 0.7  # 英字の割合

_ENDS_WITH_LETTERS = re.compile(r"[A-Za-z]{2}$")


@dataclass
class _Prose:
    spans: int = 0
    single: int = 0
    chars: int = 0
    letters: int = 0
    symbols: int = 0
    sentences: int = 0
    words: set[str] = field(default_factory=set)  # _MIN_TEXT_WORDS で数えるのを打ち切る

    def add(self, t: str) -> None:
        self.spans += 1
        self.single += len(t) == 1
        n = sum(not c.isspace() for c in t)
        self.chars += n
        self.letters += sum(c.isascii() and c.isalpha() for c in t)
        symbols = sum(_is_math_symbol(c) for c in t)
        self.symbols += symbols
        words = _WORD3.findall(t)
        self.sentences += len(words) >= 3 and not symbols
        if len(self.words) < _MIN_TEXT_WORDS:
            self.words.update(w.lower() for w in words)
_STARTS_WITH_LETTERS = re.compile(r"^[A-Za-z]{2}")


def build_font_profile(
    lines: Iterable[Iterable[tuple[str, str]]],
    body_font: str = "",
    uniform_widths: UniformWidths | None = None,
) -> FontProfile:
    """行ごとのスパン（フォント名, 文字列）の並びから、文書のフォントの判定を作る。

    数式とするのは、名前で数式でも番号名の Elsevier のフォントでもなく、本文のフォント（body_font）でもなく、
    文書全体で英字の続き（英単語・合字の "ff"）を 1 つも組まず、1 文字のスパンが多く、組む文字（句読点を含む）の
    多くが数式の記号のもの。句読点（"/" など）が多いフォントは、本文の URL などを組むことがあるので数式としない。
    語の途中の字（"non−linear" の "−"、代替フォントの "é"）や、英語の文の中の冠詞（"chose a stable …" の "a"）を
    1 つでも組むフォント（演算子にも使う代替のフォント）は、数式とすると文の一部を保護するので、数式としない。
    本文用の名前のフォントでも、その文書で "=" "+" などの演算子だけを組んでいれば数式とする。
    """
    usage: dict[str, _Usage] = defaultdict(_Usage)
    prose: dict[str, _Prose] = defaultdict(_Prose)  # 名前が Unicode の数式フォントのもの
    body = base_name(body_font)
    for line in lines:
        spans = list(line)
        for i, (font, text) in enumerate(spans):
            name = base_name(font)
            t = text.strip()
            if not t or name == body or _ADV_NUMBERED.match(name):
                continue
            if _is_named_math_font(name):
                if _UNICODE_MATH.search(name):
                    prose[name].add(t)
                continue
            u = usage[name]
            u.spans += 1
            u.single += len(t) == 1
            if not u.has_word and _sets_word(t):
                u.has_word = True
            if u.words < _MIN_MONO_WORDS:
                u.words += len(_WORD3.findall(t))
            if t in ("a", "A", "I") and len(_WORD3.findall(" ".join(x for _, x in spans))) >= 2:
                u.article += 1
            if (
                t == text
                and 0 < i < len(spans) - 1
                and _ENDS_WITH_LETTERS.search(spans[i - 1][1])
                and _STARTS_WITH_LETTERS.match(spans[i + 1][1])
            ):
                u.in_word += 1
            for c in t:
                if not c.isspace():
                    u.chars += 1
                    u.symbols += _is_math_symbol(c)
                    u.letters += c.isascii() and c.isalpha()
    math: set[str] = set()
    mono: set[str] = set()
    reasons: dict[str, str] = {}
    text: set[str] = set()
    for name, p in prose.items():
        if (
            len(p.words) >= _MIN_TEXT_WORDS
            and p.sentences >= p.spans * _MIN_TEXT_SENTENCES
            and p.symbols <= p.chars * _MAX_TEXT_SYMBOLS
            and p.single < p.spans * _MAX_TEXT_SINGLE
            and p.letters >= p.chars * _MIN_TEXT_LETTERS
        ):
            text.add(name)
            reasons[name] = (
                f"content-text spans={p.spans} sentences={p.sentences} single={p.single} words>={len(p.words)} "
                f"letters={p.letters}/{p.chars}"
            )
    for name, u in usage.items():
        # 等幅: 英字の文章を組み、送り幅がすべて同じもの。スキャンの OCR の透明な文字（GlyphLessFont）は、
        # 送り幅が揃っていても本文なので除く。送り幅は、ここまでの条件を満たす候補だけ調べる
        if (
            uniform_widths is not None
            and not _is_named_mono_font(name)
            and "glyphless" not in name.lower()
            and not _CJK_FONT.search(name)
            and u.words >= _MIN_MONO_WORDS
            and u.letters >= u.chars * _MIN_MONO_LETTERS
            and uniform_widths(name)
        ):
            mono.add(name)
            reasons[name] = f"content-mono spans={u.spans} letters={u.letters}/{u.chars} uniform-widths"
            continue
        if (
            u.spans >= _MIN_SPANS
            and not u.has_word
            and not u.in_word
            and not u.article
            and u.single >= u.spans * _MIN_SINGLE
            and u.symbols >= _MIN_SYMBOLS
            and u.symbols >= u.chars * _MIN_SYMBOL_SHARE
        ):
            math.add(name)
            reasons[name] = (
                f"content-math spans={u.spans} single={u.single} words=0 symbols={u.symbols}/{u.chars}"
            )
    return FontProfile(math=frozenset(math), mono=frozenset(mono), text=frozenset(text), reasons=reasons)


_NUMBER = re.compile(rb"-?(?:\d+\.?\d*|\.\d+)|\[|\]")


@dataclass(frozen=True)
class WidthSummary:
    """0 でない送り幅の、グリフの数と最小・最大（/W の範囲は展開せずに数える）。"""

    count: int = 0
    low: float = 0.0
    high: float = 0.0

    def add(self, w: float, n: int = 1) -> WidthSummary:
        if w <= 0 or n <= 0:
            return self
        if not self.count:
            return WidthSummary(n, w, w)
        return WidthSummary(self.count + n, min(self.low, w), max(self.high, w))


def advance_widths(widths: bytes, cid: bool) -> WidthSummary:
    """フォント辞書の /Widths（単純フォント）または /W（CID フォント）の配列の、0 でない送り幅のまとめ。

    /W は "c [w1 w2 …]"（c から順に）と "c_first c_last w"（範囲を同じ幅で）の並び。範囲は展開しない。
    """
    tokens = _NUMBER.findall(widths)
    if tokens[:1] == [b"["] and tokens[-1:] == [b"]"]:  # 配列そのものの括弧
        tokens = tokens[1:-1]
    out = WidthSummary()
    if not cid:
        for t in tokens:
            if t not in (b"[", b"]"):
                out = out.add(float(t))
        return out
    nums: list[float] = []
    inner = False
    for t in tokens:
        if t == b"[":
            inner = True
        elif t == b"]":
            inner, nums = False, []
        elif inner:
            out = out.add(float(t))
        else:
            nums.append(float(t))
            if len(nums) == 3:  # c_first c_last w
                first, last, w = nums
                out = out.add(w, int(last - first + 1))
                nums = []
    return out


def widths_are_uniform(widths: WidthSummary, default_width: float | None = None) -> bool:
    """幅を持つグリフが十分にあり、すべて同じ幅か。Type3 の幅は FontMatrix の単位で小さいことがあるので、比で比べる。

    default_width は CID フォントの /DW（/W に無いグリフの幅）。明示されていて幅が違えば、揃っているとしない。
    """
    if widths.count < _MIN_MONO_GLYPHS:
        return False
    if default_width is not None and default_width > 0:
        widths = widths.add(default_width)
    return widths.high - widths.low <= widths.high * 0.001
