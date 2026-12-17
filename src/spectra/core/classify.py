"""テキストブロックごとに「翻訳するか」「どの種類か」を判定する。

基本方針は「迷ったら訳さない」。翻訳しないブロックは PDF 上で一切変更されないため、
誤って訳さないことによる損失は、誤って図や数式を壊すことよりずっと小さい。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable

import pymupdf

from .extract import (
    SECTION_NAME,
    _line_size,
    extract_blocks,
    find_figure_rects,
    find_table_rects,
    read_drawings,
    starts_with_bullet,
)
from .fonts import (
    base_name,
    is_math_font,
    is_math_span,
    is_mono_font,
    is_named_math_font,
    is_named_mono_font,
    is_symbol_run,
    math_char_ratio,
)
from .models import (
    BlockDecision,
    BlockKind,
    Line,
    PageAnalysis,
    SkipReason,
    Span,
    TextBlock,
    inflate,
    overlap_ratio,
    rect_area,
    rect_intersect,
)
from .options import AnalysisOptions
from .textnorm import looks_like_references, reference_author_line

_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]*[A-Za-z]")
# 数式中の関数名は単語として数えない（"cos φ (3)" のような数式の断片を文章と誤認しないため）
_MATH_FUNCTIONS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "arcsin", "arccos", "arctan",
    "exp", "log", "ln", "lg", "max", "min", "sup", "inf", "lim", "det", "arg", "tr", "diag", "erf", "sgn", "mod",
}
_LETTER_SPACED = re.compile(r"\b([A-Za-z])((?: [A-Za-z]){2,})\b")


def squeeze_letter_spacing(text: str) -> str:
    """字間を空けた見出し（"A B S T R A C T"）を詰める。"""
    return _LETTER_SPACED.sub(lambda m: m.group(1) + m.group(2).replace(" ", ""), text)
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]")
_URL_OR_MAIL = re.compile(r"(https?://\S+|www\.\S+|\S+@\S+\.\w+)")
# 番号の後に区切り記号が続くものだけをキャプションとみなす（"Figure 1 shows ..." は本文）
_CAPTION = re.compile(
    r"^\s*(figure|fig\.|table|tab\.|algorithm|listing|scheme|chart|plate|exhibit)\s*"
    r"(s\d+|[a-z]?\d+|[ivxlc]+)[a-z]?\s*[:.|\-–—]",
    re.IGNORECASE,
)
# 区切り記号のないキャプション（Springer などの "Fig. 1 Schematic of …"）の番号まで。本文の "Figure 1 shows …" と
# 見分けるため、これだけではキャプションとせず、番号までが太字で続きが太字でないことも確かめる（_bold_label_caption）
_CAPTION_LABEL = re.compile(
    r"^\s*(figure|fig\.|table|tab\.|algorithm|listing|scheme|chart|plate|exhibit)\s*"
    r"(s\d+|[a-z]?\d+|[ivxlc]+)[a-z]?(?=\s)",
    re.IGNORECASE,
)
# ページ上端の柱に入るページ番号（"Page 5 of 41"）。左右に離れた語が空白なしでつながるので、語の境界は見ない
_PAGE_OF = re.compile(r"page\s+\d+\s+of\s+\d+", re.IGNORECASE)
# 擬似コード（アルゴリズムの枠）の行： "1:" "12:" や "Input:" "Require:" で始まる
_PSEUDOCODE = re.compile(r"^\s*(\d{1,2}:|(input|output|require|ensure|return)\s*:)", re.IGNORECASE)
_EQUATION_SIGN = re.compile(r"[=≈≤≥<>∝≡]")
_EQUATION_NUMBER = re.compile(r"\S\s*\(\d{1,3}(\.\d{1,3}){0,2}[a-z]?\)\s*$")  # "(7)" "(6.4)" "(2.10b)"
_LONG_WORD = re.compile(r"[A-Za-z]{4,}")
# 式・図・節などの番号を引用する語（"See Eq. (3.4)" "cf. Fig. (2)"）
_CITATION = re.compile(r"\b(see|cf|eqs?|equations?|figs?|figures?|sec|sections?|appendix|table|chapter)\b", re.IGNORECASE)
_ABSTRACT = re.compile(r"^\s*(abstract|summary)\b", re.IGNORECASE)
_ABSTRACT_HEADING = re.compile(r"^\s*(abstract|summary)\s*[.:—-]?\s*$", re.IGNORECASE)
_SENTENCE = re.compile(r"[a-z]{2,}[,;]?\s+[a-z]{2,}\s+[a-z]{2,}.*[.]\s*$")
# 番号付きの節見出し（"6.1 Microphysical ..." "2. Methods"）。1 ページ目でこれが出たら、題名・著者の並びは終わり
_NUMBERED_SECTION = re.compile(r"^\s*\d{1,2}(\.\d{1,2}){0,3}\.?\s*[A-Z][a-z]")
# 機関リポジトリの表紙などの、セミコロンで区切った「姓, 名」の著者の並び（3 人以上）：
# "Smith, John; De Pater, Imke; Luszcz-Cook, Statia"。本文の引用 "(Moses, 1992; …)" は年があるので当たらない
_PARTICLE = r"(?:van|von|der|den|de|del|della|da|di|du|la|le|ter|ten|dos|das)\s+"
_CAP_WORD = r"[A-Z\u00c0-\u00de][A-Za-z\u00c0-\u00ff'\u2019\u02bc-]+"
_NAME = rf"(?:{_PARTICLE})*{_CAP_WORD}(?:\s+(?:{_PARTICLE})*{_CAP_WORD})*"  # "De Pater" "van der Berg" "Luszcz-Cook"
# 名は綴った語で始まる（"Joshua" "Edward M."）。本文の引用は頭文字（"Smith, J.; Doe, K."）なので当たらない
_GIVEN = (
    r"[A-Z\u00c0-\u00de][a-z\u00df-\u00ff'\u2019\u02bc-]+(?![.\w])"
    r"(?:\s+[A-Z\u00c0-\u00de][A-Za-z\u00c0-\u00ff'\u2019\u02bc.-]*)*"
)
# 小文字の語が 3 つ続く（文の一部）。段・ページをまたいで末尾にピリオドの無い段落も、文として見分ける
_PROSE_RUN = re.compile(r"\b[a-z]{2,}\s+[a-z]{2,}\s+[a-z]{2,}\b")
# 表紙の引用の書式の見出し（"Citation (APA) Smith, J., …"）。本文の文が参考文献の形に見えても、この見出しが無ければ当てない
_CITATION_LABEL = re.compile(r"^\s*(?:citation|cite\s+(?:this|as)|how\s+to\s+cite|to\s+cite\s+this\s+\w+)\b", re.IGNORECASE)
_AUTHOR_LIST = re.compile(rf"^\s*(?:{_NAME},\s+{_GIVEN}\s*;\s*){{2,}}{_NAME},\s+{_GIVEN}(?:\s|;|$)")
_REFERENCES = re.compile(
    r"^\s*(\d+\.?|[ivx]+\.)?\s*(references|bibliography|literature\s+cited|works\s+cited|参考文献)\s*$",
    re.IGNORECASE,
)


def _bold_label_caption(block: TextBlock) -> bool:
    """区切り記号のないキャプションか: 1 行目が "Fig. 1" などで始まり、番号までが太字で、続きが太字でない大文字か括弧で始まる。"""
    line = block.lines[0]
    text = line.text
    m = _CAPTION_LABEL.match(text)
    if not m:
        return False
    rest = text[m.end():].lstrip()
    if not rest or not (rest[0].isupper() or rest[0] in "(["):
        return False
    pos = 0
    for span in line.spans:
        for ch in span.text:
            if ch.strip():
                if pos < m.end():
                    if not span.is_bold:
                        return False  # ラベルが太字でない: 本文の "Figure 1 Shows …" かもしれないので、キャプションとしない
                else:
                    return not span.is_bold  # ラベルの次の文字が太字でない（行全体が太字の見出しではない）
            pos += 1
    return False


def _label_caption_by_graphic(block: TextBlock, body_size: float, rects: list) -> bool:
    """区切り記号がなく、ラベルが太字と判定されないキャプション（Elsevier の "Table 1" の行の下に "Titan wind speed: …"）。

    1〜3 行で、1 行目が "Table 1" などで始まり、番号までのフォントが続きと違う（名前に Bold の無い太字など）か
    太字で、続きが大文字か括弧で始まり、文字が本文より小さいか番号までが太字で、すぐ上か下に図・表がある。
    本文の "Table 1 shows …" は、続きが小文字で、ラベルが続きと同じフォントなので当てはまらない。
    """
    if len(block.lines) > 3:
        return False
    first = block.lines[0]
    m = _CAPTION_LABEL.match(first.text + " ")  # ラベルだけの行（番号の後で改行）も認める
    if not m:
        return False
    label: list[Span] = []
    rest: Span | None = None
    pos = 0
    for span in first.spans:
        for ch in span.text:
            if ch.strip() and pos < m.end():
                label.append(span)
            elif ch.strip() and rest is None:
                rest = span
            pos += 1
    if rest is None:  # 続きが 2 行目から始まる
        rest = next((s for ln in block.lines[1:] for s in ln.spans if s.text.strip()), None)
    if not label or rest is None:
        return False
    head = rest.text.lstrip()[:1]
    if not (head.isupper() or head in "(["):
        return False
    bold_label = all(s.is_bold for s in label) and not rest.is_bold
    other_font = base_name(rest.font) not in {base_name(s.font) for s in label}
    if not (bold_label or other_font):
        return False
    if not bold_label and max(s.size for s in label) >= body_size * 0.95:
        return False
    x0, y0, x1, y1 = block.bbox
    reach = body_size * 2
    # 左右に重なり、上下の隙間が本文の文字 2 つ分以内
    return any(min(x1, r[2]) - max(x0, r[0]) > 0 and max(r[1] - y1, y0 - r[3]) <= reach for r in rects)


def _split_header(block: TextBlock, size: float) -> bool:
    """1 行の中で、語のまとまりが大きく離れている（左に題名、右にページ番号、のような柱の並び）。"""
    spans = [s for s in block.lines[0].spans if s.text.strip()]
    return any(b.bbox[0] - a.bbox[2] > size * 4 for a, b in zip(spans, spans[1:]))


class BlockStats:
    """判定に使うブロックの統計量。"""

    __slots__ = (
        "chars", "math_chars", "mono_chars", "code_chars", "letters", "digits", "cjk",
        "words", "size", "all_bold", "rotated", "text", "has_math", "italic_only",
    )

    def __init__(self, block: TextBlock, body_font: str = ""):
        self.chars = self.math_chars = self.mono_chars = 0
        self.letters = self.digits = self.cjk = 0
        size_weight: dict[float, int] = defaultdict(int)
        plain_parts: list[str] = []
        ordered: list[tuple[str, bool | None]] = []  # 数式でないスパンの (文字列, 等幅か)。元の順に。None は送り幅で等幅
        width_mono = 0  # 送り幅だけで等幅としたフォントの文字数
        bold_chars = 0
        has_math = self.has_math = any(is_named_math_font(s.font) for s in block.spans)
        upright = 0  # 立体（斜体でない）の英字の数
        main_size = _main_size(block) if has_math else 0.0
        subscripts = _subscripts(block)
        line_starts = {id(ln.spans[0]) for ln in block.lines[1:] if ln.spans}
        for span in block.spans:
            t = span.text.strip()
            n = len(t)
            if not n:
                continue
            self.chars += n
            if id(span) in subscripts or is_math_font(span.font) or is_symbol_run(span.text) or (
                has_math and (is_math_span(span.font, span.text, body_font) or _variable_like(span, main_size))
            ):
                self.math_chars += n
                continue
            if id(span) in line_starts and ordered:
                ordered.append(("\n", False))  # URL は行の境目で切る（次の行のコードまで URL にしない）
            if is_named_mono_font(span.font):
                self.mono_chars += n
                ordered.append((span.text, True))
            elif is_mono_font(span.font):
                width_mono += n
                ordered.append((span.text, None))
            else:
                ordered.append((span.text, False))
            if span.is_bold:
                bold_chars += n
            if not span.is_italic:
                upright += sum(c.isalpha() for c in t)
            size_weight[round(span.size, 1)] += n
            plain_parts.append(span.text)
        plain = squeeze_letter_spacing(" ".join(plain_parts))
        self.math_chars += int(math_char_ratio(plain) * len(plain.replace(" ", "")))
        self.text = squeeze_letter_spacing(block.text.strip())
        no_links = _URL_OR_MAIL.sub(" ", plain)
        self.words = sum(1 for w in _WORD.findall(no_links) if w.lower() not in _MATH_FUNCTIONS)
        self.letters = sum(c.isascii() and c.isalpha() for c in no_links)
        self.digits = sum(c.isdigit() for c in no_links)
        self.cjk = len(_CJK.findall(plain))
        # 送り幅だけで等幅としたフォント（名前は不明）は、その文字がコードらしいときだけ等幅として数える。
        # 送り幅が揃っていても英語の文章（作りの雑な PDF の /Widths、等幅の書体で組んだ要旨・見出し）は訳す
        width_mono_is_code = bool(width_mono) and _looks_like_code([t for t, m in ordered if m is None])
        if width_mono_is_code:
            self.mono_chars += width_mono
        resolved = [(t, width_mono_is_code if m is None else m) for t, m in ordered]
        self.code_chars = _code_chars(resolved, self.mono_chars)
        self.size = max(size_weight, key=size_weight.get) if size_weight else block.spans[0].size
        non_math = self.chars - self.math_chars
        self.all_bold = non_math > 0 and bold_chars >= non_math * 0.9
        self.rotated = any(abs(ln.direction[1]) > 1e-3 or ln.direction[0] < 0 for ln in block.lines)
        self.italic_only = self.letters > 0 and upright == 0


# 英語の文にも出る書き方は除く: 文の中の ";"（行末の ";" だけ数える）、引用の "Smith(2020)"（"(" の後が数字）
_CODE_TOKEN = re.compile(r"\w\((?!\d)|\w_\w|[{}]|;\s*$|[=!<>]=|->|::|\w\[")


# 英語の文の機能語（コードらしさの判定で、識別子を含む英語の文を見分ける）
_CODE_PROSE_WORDS = frozenset(
    "the a an of with under and or to in on for from by is are was were that this these which as at into".split()  # noqa: SIM905
)


def _looks_like_code(texts: list[str]) -> bool:
    """コードらしい書き方（"f(" "a_b" "{" 行末の ";" "==" "->" "x["）が 2 つ以上あり、英語の文ではないもの。

    "The study compares std::vector with std::deque under …" のように、識別子を含む英語の文（機能語が 3 つ以上、
    または文の終わりで終わり、識別子でない語が 3 つ以上で語の半分を超える）はコードとしない。
    機能語を 2 つにすると、Python の "from … import … as" "for … in" "with … as" がすぐ文になるので 3 つとする。
    """
    if sum(len(_CODE_TOKEN.findall(t)) for t in texts) < 2:
        return False
    text = " ".join(texts)
    words = re.findall(r"[A-Za-z]+", text)
    if sum(w.lower() in _CODE_PROSE_WORDS for w in words) >= 3:
        return False
    # 文の終わり（"." "?" "!"）で終わり、識別子でない語（英字だけの 3 文字以上）が 3 つ以上で、空白で区切った語の
    # 半分を超えれば、図の説明などの文（"Figure 2. Comparing std::vector and std::deque allocation costs."）。
    # 半分を超えることで、行が "." で終わる Prolog・Erlang（"loop(S) -> receive stop -> ok end."）を文としない
    tokens = text.split()
    plain = [w for w in tokens if re.fullmatch(r"[A-Za-z][a-z]{2,}[.,;:]?", w)]
    return not (text.rstrip().endswith((".", "?", "!")) and len(plain) >= 3 and 2 * len(plain) > len(tokens))


def _code_chars(ordered: list[tuple[str, bool]], mono_chars: int) -> int:
    """コードとして数える等幅の文字数。

    等幅で組んだメールアドレス・URL（"Corresponding author: name@example.org"）は、等幅でない文章（英単語 2 つ以上）が
    横にあればコードではない。URL だけの脚注（"8 http://…"）は、これまでどおりコードとして残す。
    URL は複数のスパンに分かれることがあるので、スパンを元の順に（行の境目には改行を入れて）つないで探し、見つかったリンクの範囲にある
    等幅の文字だけを引く（等幅でない文言の空白で URL は切れるので、その先のコードまでは引かない）
    """
    if not mono_chars:
        return 0
    prose = " ".join(t for t, mono in ordered if not mono)
    if len(_WORD.findall(_URL_OR_MAIL.sub(" ", prose))) < 2:
        return mono_chars
    text = "".join(t for t, _ in ordered)
    is_mono = [mono for t, mono in ordered for _ in t]
    links = sum(
        1
        for m in _URL_OR_MAIL.finditer(text)
        for i in range(m.start(), m.end())
        if is_mono[i] and not text[i].isspace()
    )
    return max(0, mono_chars - links)


def _main_size(block: TextBlock) -> float:
    weight: dict[float, int] = defaultdict(int)
    for s in block.spans:
        if not is_math_font(s.font):
            weight[round(s.size, 1)] += len(s.text.strip())
    return max(weight, key=weight.get) if weight else 0.0


def _variable_like(span: Span, main_size: float) -> bool:
    """数式の中の変数・添字らしいスパン（斜体の 1 文字、斜体の微分 "dx"、本文より小さい文字）。

    数式フォントの記号を除くと、"y j F j" のような変数の並びが字間を空けた単語に見えるため。
    """
    t = span.text.strip()
    return (span.is_italic and _VARIABLE.fullmatch(t) is not None) or span.size < main_size * 0.8


# 斜体の変数 1 文字と、微分の "dx" "dL"（"do" "de" のような英単語にならないよう、d の後の小文字の母音は除く）
_VARIABLE = re.compile(r"[^\W\d_]|d[^\W\d_aeiou]")


def _subscripts(block: TextBlock) -> set[int]:
    """変数（斜体の 1 文字・微分）や数式フォントの記号のすぐ後に続く、小さな文字のスパン（の id）。

    "E" + "Sun"、"J" + "thermal"、"β" + "sca" のような添字は立体の英字なので、そのままでは単語に数えられ、
    数式の断片（分数の分子など）が本文と判定されてしまう。
    """
    result: set[int] = set()
    base: Span | None = None  # 添字が付く変数・記号
    prev: Span | None = None
    prev_line: Line | None = None
    for ln in block.lines:
        # 上付きと下付きが重なる位置で、同じ高さの並びが別の行に分けられることがある（"β" + "ext" の次の行が
        # 下付きの "particle" から始まる）。前の行の右端から続く行なら、添字の判定を引き継ぐ
        continues = (
            prev_line is not None
            and prev is not None
            and min(ln.bbox[3], prev_line.bbox[3]) - max(ln.bbox[1], prev_line.bbox[1]) > 0
            and prev_line.bbox[0] < ln.bbox[0] <= prev.bbox[2] + prev.size * 0.5
        )
        if not continues:
            base = prev = None
        prev_line = ln
        for span in ln.spans:
            t = span.text.strip()
            if not t:
                continue
            attached = prev is not None and span.bbox[0] - prev.bbox[2] < span.size * 0.5
            # 添字は上下にずれていて、空白を含まない短い文字（"oversampling" ほどまで）。同じ高さの小さな文字は
            # スモールキャップスや脚注の本文
            shifted = base is not None and abs(span.origin[1] - base.origin[1]) > base.size * 0.1
            if base is not None and attached and shifted and span.size < base.size * 0.8 and " " not in t and len(t) <= 15:
                result.add(id(span))
            elif is_named_math_font(span.font) or (span.is_italic and _VARIABLE.fullmatch(t)):
                base = span
            elif t not in _ACCENTS:  # 変数の上のアクセント（ω˜ の "˜"）は変数の一部なので、添字の判定を続ける
                base = None
            prev = span
    return result


# 変数の上に別のスパンとして置かれるアクセント記号
_ACCENTS = frozenset("˜ˆ¯˙¨´`˘ˇ~^\u0303\u0302\u0304\u0307\u0308\u20d7")


def estimate_body_size(blocks: Iterable[TextBlock]) -> float:
    """文字数で重み付けした最頻の文字サイズ＝本文サイズ。"""
    weight: dict[float, int] = defaultdict(int)
    for b in blocks:
        for s in b.spans:
            if not is_math_font(s.font):
                weight[round(s.size * 2) / 2] += len(s.text.strip())
    return max(weight, key=weight.get) if weight else 10.0


def estimate_body_font(blocks: Iterable[TextBlock]) -> str:
    weight: dict[str, int] = defaultdict(int)
    for b in blocks:
        for s in b.spans:
            if not is_math_font(s.font):
                weight[base_name(s.font)] += len(s.text.strip())
    return max(weight, key=weight.get) if weight else ""


def _vertically_adjacent(a: TextBlock, b: TextBlock, size: float) -> bool:
    gap = max(a.bbox[1] - b.bbox[3], b.bbox[1] - a.bbox[3])
    h_overlap = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
    return gap <= size * 1.5 and h_overlap > 0


def _tabular_blocks(blocks: list[TextBlock], stats: dict[int, BlockStats]) -> set[int]:
    """同じベースラインに 3 つ以上の短い 1 行ブロックが並んでいる＝表の行や図のラベル。"""
    rows: dict[int, list[TextBlock]] = defaultdict(list)
    for b in blocks:
        if len(b.lines) == 1 and stats[b.index].words <= 6:
            rows[round(b.lines[0].baseline / 1.5)].append(b)
    result: set[int] = set()
    for members in rows.values():
        if len(members) >= 3:
            result.update(b.index for b in members)
    return result


def has_column_gaps(block: TextBlock, size: float) -> bool:
    """行の大半に大きな列間隔がある＝罫線の無い表。1 行だけなら 3 列以上（表の見出し行）。"""
    gapped = 0
    for ln in block.lines:
        spans = [s for s in ln.spans if s.text.strip()]
        gaps = sum(1 for a, b in zip(spans, spans[1:]) if b.bbox[0] - a.bbox[2] > size * 1.5)
        if len(block.lines) == 1:
            return gaps >= 2
        if gaps >= 1:
            gapped += 1
    return gapped >= len(block.lines) * 0.6


def _looks_like_equation(block: TextBlock, st: BlockStats) -> bool:
    """数式フォントを使わずに組まれた独立数式（Word の論文に多い）。

    1 行で、等号などを含み、長い英単語がほとんど無いもの。例: "s = min(1, w / w0)   (1)"
    """
    if len(block.lines) != 1:
        return False
    # 数式フォントの記号と斜体の変数名だけの 1 行（総和の上限 "nspectral" などを含む独立数式の断片）
    if st.has_math and st.italic_only and st.words <= 2:
        return True
    # 式番号で終わる、長い単語の無い 1 行（独立数式の右端の断片。例: "s′ exp(−τ s′) ds′ (7)"）
    # ただし "See Eq. (3.4)" のような式番号の引用は本文
    if _EQUATION_NUMBER.search(st.text) and not _LONG_WORD.search(st.text) and st.words <= 2 and not _CITATION.search(st.text):
        return True
    # OCR で偏微分の分子が短い英単語に見えることがある。等号や式番号は別ブロックにある。
    if (
        st.letters <= st.chars * 0.55
        and len(re.findall(r"\bd[a-z]{1,2}\b", st.text)) >= 3
        and not re.search(r"[A-Za-z]{4,}", st.text)
    ):
        return True
    if not _EQUATION_SIGN.search(st.text):
        return False
    if st.words > 4:
        return False
    # 記号が大半の行（OCR の読み取りで崩れた数式の "p ( y ) = (2,)n/»|LALT|i/a e x p < - ^ …" など）は、
    # 字間を詰めて長い単語ができても数式とする
    return len(_LONG_WORD.findall(st.text)) <= 1 or st.letters < st.chars * 0.45


# 目次の行の終わり：リーダー（". . . ."）とページ番号（算用数字かローマ数字）
_CONTENTS_LINE = re.compile(r"(?:\.\s?){4,}\s*(?:\d{1,4}|[ivxlc]{1,6})\s*$")
# 題名とページ番号で終わる行（抽出で "Atmosphere1" のように数字がつながることがある。ローマ数字は独立した語に限る）
_ROMAN = r"(?<![A-Za-z])(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})(?![A-Za-z])"
_ENDS_WITH_PAGE = re.compile(rf"[A-Za-z].*?(?:\d{{1,4}}|{_ROMAN})\s*$")


def _contents_title_line(text: str) -> bool:
    """リーダーの無い目次の行: 番号（"1 " "3.2" "A."）の後に大文字で始まる題名か、大文字で始まる短い題名で、ページ番号で終わる。

    本文の "…converges to the value 2" のような、数で終わる普通の行は当てはまらない。
    """
    t = text.strip()
    if not _ENDS_WITH_PAGE.search(t):
        return False
    numbered = re.match(r"(?:\d{1,2}(?:\.\d{1,2})*|[A-Z])\.?\s*[A-Z]", t)
    return bool(numbered) or (t[:1].isupper() and len(t.split()) <= 8)


def _is_contents(block: TextBlock) -> bool:
    """目次（行の多くがリーダーとページ番号で終わる）。訳すと項目番号・リーダー・ページ番号が失われるので表として残す。"""
    lines = [ln for ln in block.lines if ln.text.strip()]
    hits = sum(1 for ln in lines if _CONTENTS_LINE.search(ln.text))
    if hits == 0:
        return False
    # 2 行以上のブロックでは 2 行以上（本文の 1 行がたまたま ". . . . 3" で終わることがある）。ただし残りの行が
    # すべてページ番号で終わる（リーダーの無い章の行 "1 The Earth’s Atmosphere 1"）なら 1 行でもよい
    if hits < 2 and not all(_CONTENTS_LINE.search(ln.text) or _contents_title_line(ln.text) for ln in lines):
        return False
    return hits >= len(lines) * 0.4


_INDEX = re.compile(r"^\s*(?:subject\s+|author\s+)?index\s*$", re.IGNORECASE)
# 索引の項目の行の終わり：", 13" ", 13–15" ", 22, 87"
_INDEX_ENTRY = re.compile(r",\s*\d{1,4}(?:\s*[–-]\s*\d{1,4})?(?:\s*,\s*\d{1,4}(?:\s*[–-]\s*\d{1,4})?)*\s*$")


def _index_entries(block: TextBlock) -> tuple[bool, bool]:
    """索引の項目のブロックか: (行の 3 割以上が ", ページ番号" で終わる, 項目の折り返し・親項目らしい短い 1〜2 行)。"""
    lines = [ln for ln in block.lines if ln.text.strip()]
    if not lines:
        return False, False
    hits = sum(1 for ln in lines if _INDEX_ENTRY.search(ln.text))
    return hits >= len(lines) * 0.3, len(lines) <= 2 and len(block.text.split()) <= 6


# 式番号（"(3.90)" "(B.22)" "(2.10b)"）。行のどこにあってもよい（右端の式番号が行の先頭に取り出されることがある）
_EQUATION_NUMBER_ANYWHERE = re.compile(r"\((?:[A-Z]|[1-9]\d{0,2})\.\d{1,3}(?:\.\d{1,3})?[a-z]?\)")


def _numbered_equation_fragment(b: TextBlock, st: BlockStats) -> bool:
    """章番号付きの式番号を含み、語が 3 つ以下で、文として終わらない 1〜2 行（"M or E = ∂Φ/∂A (3.11)" "(B.22) dx"）。

    独立数式の右端の断片で、式の記号が立体の英字なので数式と判定されなかったもの。数式のブロックと
    同じ高さに並ぶときだけ数式とする（_absorb_equation_fragments）。本文の "See Eq. (3.4)" "Appendix (A.1)" は
    数式と並ばないので訳す。"(1)" のような番号だけの式番号は箇条書きの番号と、"(0.77)" は小数と区別できないので対象にしない。
    """
    if len(b.lines) > 2:
        return False
    return bool(_EQUATION_NUMBER_ANYWHERE.search(st.text)) and st.words <= 3 and not _SENTENCE_END.search(st.text)


_SKIPPED_AS_MATH = (SkipReason.MATH, SkipReason.NO_WORDS, SkipReason.NUMERIC)
# 文の終わり（ピリオド・コロン）。数式の断片ではなく、短い文や見出し
_SENTENCE_END = re.compile(r"[A-Za-z]{2,}\s*[.:]\s*$")


_PROSE_WORD = re.compile(r"(?<![A-Za-z])(?:[a-z]{4,}|[A-Z][a-z]{3,})(?![A-Za-z])")
_FUNCTION_WORDS = {
    "if", "so", "or", "and", "as", "at", "is", "of", "to", "in", "on", "by", "the", "for", "with", "then",
    "thus", "hence", "where", "since", "but", "also", "now", "let",
}


def _has_prose_word(text: str) -> bool:
    """英単語（4 文字以上の小文字の語・大文字で始まる語か、"if" "so" "Thus" などの機能語）を含む。

    数式の横の "where"、式の下の "Hence" "Thus"、箇条書きの "well-posed m = n" など。
    角括弧の中の単位・条件（"[isotropic]" "[dimensionless]"）は式の一部なので数えない。
    """
    outside = re.sub(r"\[[^\]]*\]", " ", text)
    if _PROSE_WORD.search(outside):
        return True
    return any(w.lower() in _FUNCTION_WORDS for w in re.findall(r"(?<![A-Za-z])[A-Za-z][a-z]*(?![A-Za-z])", outside))


def _has_lowercase_prose(text: str) -> bool:
    """小文字の英単語（4 文字以上）か機能語（大文字始まりを含む）を含む。大文字で始まる名詞だけのラベルは含まない。"""
    outside = re.sub(r"\[[^\]]*\]", " ", text)
    words = re.findall(r"(?<![A-Za-z])[A-Za-z][a-z]*(?![A-Za-z])", outside)
    return any((w.islower() and len(w) >= 4) or w.lower() in _FUNCTION_WORDS for w in words)


def _short_sentence(b: TextBlock, st: BlockStats) -> bool:
    """数式の記号を含む、短い本物の文（"If ω̃ = 1 then" "where E is the flux"）。数式と判定しない。

    1〜2 行で、英単語（機能語か 4 文字以上の語）から始まり、そのような語を 2 つ以上含むもの。
    式の断片は記号・変数から始まるか（"M or E = ∂Φ/∂A"）、語が 1 つだけ（"Directional ε(∆λ) = …"）。
    """
    if len(b.lines) > 2:
        return False
    words = [w for w in re.findall(r"(?<![A-Za-z])[A-Za-z][a-z]*(?![A-Za-z])", st.text) if w.lower() not in _MATH_FUNCTIONS]

    def prose(w: str) -> bool:
        return w.lower() in _FUNCTION_WORDS or (len(w) >= 4 and w[1:].islower())

    first = re.match(r"\s*([A-Za-z][a-z]*)(?![A-Za-z0-9])", st.text)
    # 文には小文字の語か機能語がある。大文字で始まる名詞だけの "Loss Rate = d[A]/dt" は式のラベル
    return bool(first) and prose(first.group(1)) and sum(map(prose, words)) >= 2 and _has_lowercase_prose(st.text)


def _keep_contents_page_lines(decisions: list[BlockDecision]) -> None:
    """目次のページで、題名とページ番号の 1 行（リーダーの無い章の行 "3 Radiometric Basics 41"、
    柱 "Table of Contents ix"）を、目次の一部として訳さない。

    目次のブロック（リーダーとページ番号で終わる行が続くもの）があるページに限る。
    """
    if not any(d.skip == SkipReason.TABLE and _is_contents(d.block) for d in decisions):
        return
    for d in decisions:
        if d.translate and d.kind != BlockKind.TITLE and len(d.block.lines) == 1 and _ends_with_page_number(d.block.text):
            d.skip = SkipReason.TABLE


_ROMAN_NUMBER = re.compile(r"c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})")


def _ends_with_page_number(text: str) -> bool:
    """算用数字か、ローマ数字（抽出で前の語とつながった "Contentsix" も含む）のページ番号で終わる。目次のページでだけ使う。"""
    t = text.strip()
    if re.search(r"\d{1,4}$", t):
        return True
    m = re.search(r"[ivxlc]{1,6}$", t)
    # 末尾のローマ数字の候補を短くしながら、正しい形のローマ数字が取れるか（"Contentsix" → "ix"）
    return bool(m) and any(_ROMAN_NUMBER.fullmatch(t[k:]) for k in range(m.start(), len(t)))


def _absorb_equation_fragments(decisions: list[BlockDecision], stats: dict[int, BlockStats], body_size: float) -> None:
    """独立数式の中に置かれた、語の少ない小さなブロック（分数の分子 "hc"、式の右端の "dx (B.22)" など）を数式とする。

    独立数式は、分子・分母・指数・式番号などが別々のブロックに分かれる。そのうち立体の英字だけのもの
    （"hc" "2hc" "dL" "kB T"）は単語に数えられ、本文として訳されて式が崩れる。
    数式と判定したブロックと同じ高さに並ぶか、数式のブロックのすぐ上下で左右に重なるものは、数式の一部とする。
    数式の間の "giving" "where" のような左端の短い文は、数式と左右に重ならないので訳す。
    """
    math = [d.block.bbox for d in decisions if d.skip in _SKIPPED_AS_MATH]
    if not math:
        return
    for d in decisions:
        if not d.translate or d.kind not in (BlockKind.BODY, BlockKind.FOOTNOTE):
            continue
        b, st = d.block, stats[d.block.index]
        numbered = _numbered_equation_fragment(b, st)
        small = not (len(b.lines) > 2 or st.words > 3 or _SENTENCE_END.search(st.text) or _has_prose_word(st.text))
        if not (small or numbered):
            continue
        x0, y0, x1, y1 = b.bbox
        height = max(y1 - y0, 1.0)
        for m in math:
            v_overlap = min(y1, m[3]) - max(y0, m[1])
            h_overlap = min(x1, m[2]) - max(x0, m[0])
            h_gap = max(m[0] - x1, x0 - m[2])
            v_gap = max(m[1] - y1, y0 - m[3])
            same_row = v_overlap >= height * 0.5 and h_gap <= body_size * 3
            stacked = h_overlap >= (x1 - x0) * 0.5 and v_gap <= body_size * 0.6
            # 語を含む式番号付きの断片（"M or E (3.11)"）は、数式と同じ高さに並ぶときだけ
            if same_row or (stacked and small):
                d.skip = SkipReason.MATH
                break


def _is_background_fill(d: dict) -> bool:
    """枠線のない白（紙の色）の塗りつぶし。図の背景に敷かれるもので、図の中身ではない。"""
    if d.get("type") != "f" or d.get("color") is not None:
        return False
    fill = d.get("fill")
    return bool(fill) and all(c >= 0.97 for c in fill)


def graphic_rects(page: pymupdf.Page, drawings: list[dict]) -> list:
    """図の中身の領域：背景の白い塗りつぶしを除くベクター描画と、画像。"""
    rects = [tuple(d["rect"]) for d in drawings if not _is_background_fill(d)]
    for info in page.get_image_info():
        rects.append(tuple(info["bbox"]))
    return rects


def _header_key(text: str) -> str:
    """柱の比較用の文字列（ページ番号などの数字と空白を除き、小文字にする）。"""
    return re.sub(r"[\d\s]+", "", text).lower()


def _line_header_key(line) -> str:
    """行の柱の比較用の文字列。前付けの柱のローマ数字のページ番号（"viii      An Atmospheric …"
    "Table of Contents      ix"）は、行の端の独立したスパンで、題名から大きく離れているときだけ除く。

    行頭・行末の 1 文字の変数（"c Speed of light" の "c"）や語（"li Wang notes"）は、題名と離れていないので除かない。
    """
    spans = [s for s in line.spans if s.text.strip()]
    if len(spans) >= 2:
        size = _line_size(line)
        first, second = spans[0], spans[1]
        if _ROMAN_NUMBER.fullmatch(first.text.strip()) and second.bbox[0] - first.bbox[2] >= size * 2:
            spans = spans[1:]
    if len(spans) >= 2:
        size = _line_size(line)
        last, before = spans[-1], spans[-2]
        if _ROMAN_NUMBER.fullmatch(last.text.strip()) and last.bbox[0] - before.bbox[2] >= size * 2:
            spans = spans[:-1]
    return _header_key("".join(s.text for s in spans))


def find_running_headers(
    blocks_by_page: dict[int, list[TextBlock]], context: dict[int, list[TextBlock]] | None = None
) -> set[tuple[int, int]]:
    """ページの最上部・最下部にある 1 行のうち、同じ文言（数字を除く）が何ページにも繰り返されるもの（柱）。

    余白の広い本のページでは、柱がページの上端から離れていて位置だけでは見分けられないため、繰り返しで判定する。
    奇数・偶数ページで柱が違うことが多いので、3 ページ以上かつ全体の 2 割以上に現れれば柱とする。
    柱が下の段落と 1 つのブロックにまとめられていたら、柱の行を別のブロックに分ける（blocks_by_page を書き換える）。
    返り値は柱のブロックの (ページ, ブロック番号)。
    context は解析しない（訳さない）ページのブロックで、繰り返しの根拠にだけ使う（ページの範囲を指定して訳すときも、
    文書全体を訳すときと同じに判定する）。返り値・書き換えは blocks_by_page のページだけ。
    """
    context = context or {}
    found: dict[str, list[tuple[int, TextBlock, int]]] = {}  # 文言 → (ページ, ブロック, 行の位置 0 / -1)
    for pno, blocks in [*blocks_by_page.items(), *context.items()]:
        flat = [b for b in blocks if b.lines and (b.bbox[2] - b.bbox[0]) > 0]
        if not flat:
            continue
        first = min(flat, key=lambda b: b.lines[0].bbox[1])
        last = max(flat, key=lambda b: b.lines[-1].bbox[3])
        for b, at in ((first, 0), (last, -1)):
            key = _line_header_key(b.lines[at])
            if len(key) >= 4:
                found.setdefault(key, []).append((pno, b, at))
    need = max(3, (len(blocks_by_page) + len(context)) * 0.2)
    result: set[tuple[int, int]] = set()
    for locs in found.values():
        if len({pno for pno, _, _ in locs}) < need:
            continue
        # 1 ページ目の大きな題名が他のページの柱と同じ文言でも、柱より大きな文字のものは柱としない
        sizes = sorted(_line_size(b.lines[at]) for _, b, at in locs)
        usual = sizes[len(sizes) // 2]
        for pno, b, at in locs:
            if pno not in blocks_by_page or _line_size(b.lines[at]) > usual + 1.0:
                continue
            if len(b.lines) > 1:
                # 柱は本文から離れて置かれる（0.45 文字分以上）か、ページ番号と題名が左右に大きく離れている。
                # 普通の行間で段落に続く 1 行目（各ページの先頭の "Problem 1" "Problem 2" …）は、
                # 文言が繰り返されても柱ではない
                line, nxt = (b.lines[0], b.lines[1]) if at == 0 else (b.lines[-1], b.lines[-2])
                gap = nxt.bbox[1] - line.bbox[3] if at == 0 else line.bbox[1] - nxt.bbox[3]
                size = _line_size(line)
                spans = [s for s in line.spans if s.text.strip()]
                spread = any(q.bbox[0] - p.bbox[2] > size * 4 for p, q in zip(spans, spans[1:]))
                if gap < size * 0.45 and not spread:
                    continue
                b = _split_off_line(blocks_by_page[pno], b, at)
            result.add((pno, b.index))
    return result


def _split_off_line(blocks: list[TextBlock], block: TextBlock, at: int) -> TextBlock:
    """block の先頭（at=0）または末尾（at=-1）の行を、新しい番号の別ブロックに分けて返す。"""
    line = block.lines.pop(at)
    block.bbox = _lines_bbox(block.lines)
    head = TextBlock(page=block.page, index=max(b.index for b in blocks) + 1, bbox=line.bbox, lines=[line])
    pos = blocks.index(block)
    blocks.insert(pos if at == 0 else pos + 1, head)
    return head


def _glossary_entry_start(line, size: float) -> bool:
    """記号表の項目の先頭行か: 記号（1 文字の英字・ギリシャ文字か数式フォントの記号と、その添字）の後に
    空白があり、説明の英字が続く（"σ Stephan-Boltzmann constant" "kB Boltzmann’s constant"）。

    箇条書きの "•"、番号付きの "1."、所属の "1 LESIA"、本文の "is the …" は記号とみなさない。
    """
    spans = [s for s in line.spans if s.text.strip()]
    if not spans:
        return False
    first = spans[0]
    t = first.text.strip()
    sym, _, rest = t.partition(" ")
    # 英語の 1 文字の語（"A small …" "a depth …" "I …"）は、数式フォントか斜体でなければ記号ではない
    english_word = sym in ("A", "a", "I") and not (is_named_math_font(first.font) or first.is_italic)
    if rest:  # 記号と説明が 1 つのスパン（"h Planck’s constant"）
        return len(sym) == 1 and sym.isalpha() and rest[:1].isalpha() and not english_word
    if english_word or t[:1] in "•·∙◦▪–—-*∗" or not (is_named_math_font(first.font) or (len(t) == 1 and t.isalpha())):
        return False
    for a, b in zip(spans, spans[1:]):
        if b.bbox[0] - a.bbox[2] >= size * 0.4:
            return b.text.strip()[:1].isalpha()
        # 記号に続く添字（小さい文字）か数式フォントの記号だけを、記号の一部とする
        if not (is_named_math_font(b.font) or b.size < first.size * 0.85):
            return False
    return False


def split_glossary_blocks(blocks: list[TextBlock]) -> None:
    """記号表（"σ Stephan-Boltzmann constant" のような、記号と説明の行を広い行間で並べたもの）の
    ブロックを、項目ごとのブロックに分ける（blocks を書き換える）。

    複数の項目が 1 つのブロックにまとめられると、1 つの段落として訳され、項目の区切りと記号の位置が失われる。
    行間が文字の 1.45 倍以上（普通の段落は 1.2 倍ほど）で、ほとんどの行が「短い記号＋空白＋説明」のものに限る。
    字下げされた行（説明の折り返し）は前の項目に含める。
    """
    for block in list(blocks):
        lines = block.lines
        if len(lines) < 2:
            continue
        size = _line_size(lines[0])
        pitches = [b.baseline - a.baseline for a, b in zip(lines, lines[1:])]
        if sorted(pitches)[len(pitches) // 2] < size * 1.45:
            continue  # 普通の行間の段落
        x0 = block.bbox[0]
        starts = [not (ln.bbox[0] > x0 + size) and _glossary_entry_start(ln, size) for ln in lines]
        # 先頭の行が、前のブロックの項目の説明の折り返しのこともある（その行は 1 つのまとまりとして残す）
        # 項目が 2 つだけのブロックは、すべての行が項目のときに限る
        if sum(starts) < 2 or sum(starts) < (len(lines) - (not starts[0])) * (0.6 if sum(starts) >= 3 else 1.0):
            continue
        entries: list[list] = []
        for ln, start in zip(lines, starts):
            if start or not entries:
                entries.append([ln])
            else:
                entries[-1].append(ln)
        pos = blocks.index(block)
        next_index = max(b.index for b in blocks) + 1
        block.lines = entries[0]
        block.bbox = _lines_bbox(entries[0])
        for k, group in enumerate(entries[1:], start=1):
            nb = TextBlock(page=block.page, index=next_index, bbox=_lines_bbox(group), lines=group)
            next_index += 1
            blocks.insert(pos + k, nb)


def _lines_bbox(lines: list) -> tuple[float, float, float, float]:
    return (
        min(ln.bbox[0] for ln in lines),
        min(ln.bbox[1] for ln in lines),
        max(ln.bbox[2] for ln in lines),
        max(ln.bbox[3] for ln in lines),
    )


class DocumentClassifier:
    """ページを順に解析し、参考文献セクションなど文書全体の状態を引き継ぐ。"""

    def __init__(self, options: AnalysisOptions, body_size: float, body_font: str = ""):
        self.options = options
        self.body_size = body_size
        self.body_font = body_font
        self.in_references = False
        self.in_index = False  # 索引（"Index" の見出しの後）
        self.index_entries_seen = False  # 索引の中で ", ページ番号" の項目を見たか
        # 1 ページ目のタイトル〜概要の間（著者・所属）
        self.seen_title = False
        self.seen_abstract = False
        self._page_height = 842.0
        # 複数のページの上端・下端に繰り返し現れる 1 行（柱）。(ページ, ブロック番号)
        self.running_headers: set[tuple[int, int]] = set()
        self._graphics: list = []  # 今のページで、図の中身（背景の塗りつぶし以外の描画・画像）の領域

    def analyze_page(self, page: pymupdf.Page, blocks: list[TextBlock] | None = None) -> PageAnalysis:
        blocks = extract_blocks(page) if blocks is None else blocks
        split_glossary_blocks(blocks)
        drawings = read_drawings(page)
        figures = find_figure_rects(page, drawings)
        tables = find_table_rects(page, drawings)
        stats = {b.index: BlockStats(b, self.body_font) for b in blocks}
        tabular = _tabular_blocks(blocks, stats)
        height = float(page.rect.height)
        self._page_height = height
        self._graphics = graphic_rects(page, drawings)
        front = self._front_matter(page.number, blocks, stats)
        decisions = []
        for b in blocks:
            st = stats[b.index]
            kind = self._kind(b, st, height, figures + tables)
            if b.index in front:
                kind, skip = front[b.index]
            else:
                skip = self._skip(b, st, kind, figures, tables, b.index in tabular)
            decisions.append(BlockDecision(block=b, kind=kind, skip=skip))
        _absorb_equation_fragments(decisions, stats, self.body_size)
        _keep_contents_page_lines(decisions)
        return PageAnalysis(
            page=page.number,
            width=float(page.rect.width),
            height=height,
            decisions=decisions,
            figure_rects=figures,
            table_rects=tables,
            drawing_rects=[tuple(d["rect"]) for d in drawings],
        )

    def _front_matter(
        self, pno: int, blocks: list[TextBlock], stats: dict[int, BlockStats]
    ) -> dict[int, tuple[BlockKind, SkipReason | None]]:
        """1 ページ目の Abstract 見出しより前（タイトル・著者・所属・日付）を判定する。

        その範囲で最も大きい文字の行をタイトルとして訳し、それ以外（著者・所属など）は残す。
        Abstract の見出しが見つからない論文では何もしない（従来の判定に任せる）。
        """
        if pno != 0 or self.options.first_page > 0:
            return {}
        idx = next((i for i, b in enumerate(blocks) if _ABSTRACT_HEADING.match(stats[b.index].text)), None)
        if idx is None or idx == 0:
            return {}
        front = [b for b in blocks[:idx] if not stats[b.index].rotated and stats[b.index].words]
        if not front:
            return {}
        # 雑誌名やロゴ（大きいが語数が少ない）をタイトルと取り違えないよう、3 語以上のブロックから選ぶ
        candidates = [b for b in front if stats[b.index].words >= 3] or front
        title_size = max(stats[b.index].size for b in candidates)
        titles = [b for b in candidates if stats[b.index].size >= title_size - 0.5]
        # タイトルの折り返し行（1 語だけの行など）も、すぐ上下にあればタイトルに含める
        for b in front:
            near_title = any(_vertically_adjacent(b, t, title_size) for t in titles)
            if b not in titles and stats[b.index].size >= title_size - 0.5 and near_title:
                titles.append(b)
        result: dict[int, tuple[BlockKind, SkipReason | None]] = {}
        for b in front:
            if b in titles:
                result[b.index] = (BlockKind.TITLE, None)
            else:
                result[b.index] = (BlockKind.BODY, SkipReason.AUTHORS)
        self.seen_title = self.seen_abstract = True
        return result

    # -- 種類 ------------------------------------------------------------

    def _kind(self, b: TextBlock, st: BlockStats, page_height: float, graphics: list = ()) -> BlockKind:
        body = self.body_size
        if _CAPTION.match(st.text) or _bold_label_caption(b) or _label_caption_by_graphic(b, body, list(graphics)):
            return BlockKind.CAPTION
        if b.page == 0 and st.size >= body * 1.35:
            return BlockKind.TITLE
        if (st.all_bold or st.size >= body * 1.15) and st.words <= 18 and len(b.lines) <= 3:
            return BlockKind.HEADING
        if len(b.lines) == 1 and SECTION_NAME.match(st.text):
            return BlockKind.HEADING  # 太字でなくても "ABSTRACT" "References" などは見出し
        if st.size <= body * 0.9 and b.bbox[1] > page_height * 0.6:
            return BlockKind.FOOTNOTE
        return BlockKind.BODY

    # -- 除外判定 ---------------------------------------------------------

    def _caption_over_graphics(self, b: TextBlock) -> bool:
        """キャプションの文字の領域に、図の中身（背景の塗りつぶし以外の描画・画像）が重なっているか。"""
        box = inflate(b.bbox, -1.5)
        return any(rect_area(rect_intersect(box, g)) > 0 for g in self._graphics)

    def _skip(
        self,
        b: TextBlock,
        st: BlockStats,
        kind: BlockKind,
        figures: list,
        tables: list,
        tabular: bool,
    ) -> SkipReason | None:
        opts = self.options
        if b.page < opts.first_page or (opts.last_page is not None and b.page > opts.last_page):
            return SkipReason.OUT_OF_RANGE
        if st.rotated:
            return SkipReason.ROTATED
        # ページ下端の柱（"A125, page 1 of 9" など）
        if b.bbox[1] > self._page_height * 0.93 and len(b.lines) == 1 and st.words <= 6 and re.search(r"\d", st.text):
            return SkipReason.RUNNING_HEADER
        # ページ上端の柱（"Smith et al." や雑誌名など）
        if b.bbox[3] < self._page_height * 0.07 and len(b.lines) == 1 and (
            st.words <= 4
            or "et al" in st.text
            or _PAGE_OF.search(st.text)
            or (_split_header(b, st.size) and re.search(r"\d", st.text))
        ):
            return SkipReason.RUNNING_HEADER

        # 繰り返しで見つけた柱。ただし、ページ番号と題名が左右に離れていない見出し（各ページの先頭の太字の
        # "Problem 1" "Problem 2" …）は、文言が繰り返されても柱ではない
        if (b.page, b.index) in self.running_headers and not (kind == BlockKind.HEADING and not _split_header(b, st.size)):
            return SkipReason.RUNNING_HEADER

        if b.page == 0 and not self.seen_abstract:
            # 表紙（機関リポジトリなど）の著者の並びと、引用の書式（"Citation (APA) Smith, J., … (2021). …"）。
            # 1 ページ目の概要より前だけで見る（本文には当てない）
            names = _AUTHOR_LIST.match(st.text)
            if names and not _SENTENCE.search(st.text) and not _PROSE_RUN.search(st.text, names.end()):
                return SkipReason.AUTHORS
            if opts.skip_references and _CITATION_LABEL.match(st.text) and looks_like_references(st.text):
                return SkipReason.REFERENCES
            if _ABSTRACT.match(st.text):
                self.seen_abstract = True
            elif kind == BlockKind.HEADING and self.seen_title and _NUMBERED_SECTION.match(st.text):
                # 概要の無い文書（本の章など）で本文の節が始まった。見出しも以降の段落も著者として残さない
                self.seen_abstract = True
            elif kind == BlockKind.TITLE:
                if st.words == 0:
                    return SkipReason.NO_WORDS  # ロゴや図の中の記号（スキャンの読み取り誤りなど）
                self.seen_title = True
                return None
            elif self.seen_title and st.words <= 15 and not _SENTENCE.search(st.text):
                return SkipReason.AUTHORS

        # 参考文献セクションの開始・終了
        if _REFERENCES.match(st.text):
            self.in_references = True
            return None  # 見出し自体は訳す
        if self.in_references:
            # 著者名だけの太字の行（"3. Doe AB, Roe C, ..."）で次の節に移らない。
            if kind in (BlockKind.HEADING, BlockKind.TITLE) and not (
                st.text.startswith("[") or reference_author_line(st.text)
            ):
                self.in_references = False
            elif opts.skip_references:
                return SkipReason.REFERENCES

        # 索引の開始・終了。索引の項目（"angular frequency, 13"）を訳すと、ページ番号と項目の並びが失われる
        # 見出し（表の見出しのセルの "Index" ではない）で始まり、次の見出し・題名で終わる
        if kind in (BlockKind.HEADING, BlockKind.TITLE) and len(b.lines) == 1 and _INDEX.match(st.text):
            self.in_index = True
            self.index_entries_seen = False
            return None  # 見出し自体は訳す
        if self.in_index:
            if kind in (BlockKind.HEADING, BlockKind.TITLE):
                self.in_index = False
            elif kind in (BlockKind.BODY, BlockKind.FOOTNOTE):
                full, short = _index_entries(b)
                # 項目の折り返し・親項目の短いブロックは、", ページ番号" の項目を一度見た後だけ（"Index" という名前の
                # 指標の節の短い本文 "Both indices agree well." を項目と見なさないため）
                if full or (short and self.index_entries_seen):
                    self.index_entries_seen = True
                    return SkipReason.TABLE

        fig_overlap = max((overlap_ratio(b.bbox, inflate(r, 4)) for r in figures), default=0.0)
        if kind == BlockKind.CAPTION:
            # 図の領域の中にあっても、その下に図の中身（描画・画像）が無ければ、図の背景（白い塗りつぶし）が
            # 図とキャプションをまとめて覆っているだけなので、キャプションは訳す
            if fig_overlap >= 0.9 and self._caption_over_graphics(b):
                return SkipReason.FIGURE
        else:
            if fig_overlap >= 0.5:
                return SkipReason.FIGURE
            # 図の近くにある小さな文字は図中のラベル
            near_fig = any(overlap_ratio(b.bbox, inflate(r, 20)) > 0 for r in figures)
            if near_fig and st.size < self.body_size * 0.85 and st.words <= 8:
                return SkipReason.FIGURE
            # 図のすぐ上下・左右にある短い 1 行（図のタイトルや軸ラベル）
            adjacent = any(overlap_ratio(b.bbox, inflate(r, 12)) > 0 for r in figures)
            if (
                adjacent
                and kind not in (BlockKind.HEADING, BlockKind.TITLE)
                and len(b.lines) == 1
                and st.words <= 8
                and not st.text.rstrip().endswith((".", ":"))
            ):
                return SkipReason.FIGURE
        if kind != BlockKind.CAPTION and (
            tabular
            or _is_contents(b)
            or any(overlap_ratio(b.bbox, r) >= 0.5 for r in tables)
            or has_column_gaps(b, st.size)
        ):
            return SkipReason.TABLE

        # 箇条書きの項目（"• overconstrained m > n"）は、英単語があれば式ではない
        sentence = _short_sentence(b, st) or (starts_with_bullet(st.text) and _has_lowercase_prose(st.text))
        if not sentence and st.chars and st.math_chars / st.chars > 0.5:
            return SkipReason.MATH
        if not sentence and _looks_like_equation(b, st):
            return SkipReason.MATH
        # 1〜3 行の独立数式（分数の "mv²/r = ke²/r²"、ラベル付きの "Loss Rate = d[A]/dt = J[A]"）。等号があり、語が 4 つ以下で、
        # 小文字の英単語・機能語が無い（大文字で始まる名詞のラベルは数式の一部）
        if (
            not sentence
            and kind in (BlockKind.BODY, BlockKind.FOOTNOTE)
            and len(b.lines) <= 3
            and _EQUATION_SIGN.search(st.text)
            and st.words <= 4
            and not _has_lowercase_prose(st.text)
        ):
            return SkipReason.MATH
        # 本文のフォントだけで組まれた独立数式（"f(r, t) = A0/r cos(kr − ωt). (2.16)"）。等号と章番号付きの式番号があり、
        # 英単語の無い 1〜2 行は、横に数式のブロックが無くても数式
        if _numbered_equation_fragment(b, st) and _EQUATION_SIGN.search(st.text) and not _has_prose_word(st.text):
            return SkipReason.MATH
        if st.cjk > max(3, st.letters * 0.3):
            return SkipReason.ALREADY_JAPANESE
        if st.words == 0:
            return SkipReason.NO_WORDS
        if st.chars and st.code_chars / st.chars > 0.5:
            return SkipReason.CODE
        if _PSEUDOCODE.match(st.text):
            return SkipReason.CODE
        if st.letters + st.digits and st.letters / (st.letters + st.digits) < 0.4 and st.words < 4:
            return SkipReason.NUMERIC

        if kind == BlockKind.CAPTION and not opts.translate_captions:
            return SkipReason.CAPTION_DISABLED
        if kind == BlockKind.FOOTNOTE and not opts.translate_footnotes:
            return SkipReason.FOOTNOTE_DISABLED
        return None
