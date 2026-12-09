"""翻訳対象ブロックを翻訳単位（Segment）に変換する。"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, replace

from .extract import starts_with_bullet
from .fonts import (
    base_name,
    decode_symbol_font,
    is_math_font,
    is_math_span,
    is_named_math_font,
    is_sans_font,
    is_symbol_run,
)
from .markup import BOLD_CLOSE, BOLD_OPEN, escape, placeholder, to_plain
from .models import (
    LINE_ART_FONT,
    Align,
    BlockDecision,
    BlockKind,
    InlinePiece,
    InlineRun,
    Line,
    Region,
    Segment,
    Span,
    TextBlock,
    TextStyle,
)

# 数式の前後に付く記号・数字（CMR の "=" "6" "(" など）
_OPERATOR_ONLY = re.compile(r"^[\s0-9=+\-−×·/()\[\]{},.;:|<>≤≥≠≈∼~^_′'!*]+$")
_CITATION = re.compile(r"\[\d+(?:\s*[,–\-]\s*\d+)*\]")
_MATH_ITALIC = re.compile(r"^(CMMI|CMBX?MI|LMMathItalic|txmi|pxmi|ntxmi|MTMI)|Math.?Italic", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?:。．！？：]\s*(<x id=\"\d+\"/>)?\s*$")


@dataclass
class _Piece:
    """セグメント化途中の要素：通常テキストか保護対象スパンか。"""

    span: Span
    text: str
    protected: bool
    baseline: float
    exact: bool = True  # span の bbox がこの text の範囲と一致するか（部分文字列なら False）
    cite: bool = False  # 複数のスパンにまたがる引用番号（" [" "36" "]."）の一部。数式に取り込まない


# ---- 書式の推定 ------------------------------------------------------------


def _dominant(values: list[tuple[object, int]], default):
    c: Counter = Counter()
    for v, w in values:
        c[v] += w
    return c.most_common(1)[0][0] if c else default


def _is_neutral(rgb: int) -> bool:
    r, g, b = rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255
    return max(r, g, b) - min(r, g, b) < 40


def _body_color(spans: list[Span]) -> int:
    """段落の文字色。リンク色（青など）の引用が多い段落でも、黒やグレーの本文があればそちらを使う。"""
    weights: Counter = Counter()
    for s in spans:
        weights[s.color] += len(s.text.strip())
    if not weights:
        return 0
    total = sum(weights.values())
    neutral = [(c, w) for c, w in weights.items() if _is_neutral(c)]
    if neutral:
        c, w = max(neutral, key=lambda cw: cw[1])
        if w >= total * 0.2:
            return c
    return weights.most_common(1)[0][0]


def block_style(block: TextBlock, kind: BlockKind, page_width: float) -> TextStyle:
    plain = [s for s in block.spans if s.text.strip() and not is_math_font(s.font)] or block.spans
    size = _dominant([(round(s.size, 2), len(s.text.strip())) for s in plain], plain[0].size)
    color = _body_color(plain)
    bold_chars = sum(len(s.text.strip()) for s in plain if s.is_bold)
    total = sum(len(s.text.strip()) for s in plain) or 1
    font = _dominant([(base_name(s.font), len(s.text.strip())) for s in plain], "")

    baselines = [ln.baseline for ln in block.lines]
    gaps = [b - a for a, b in zip(baselines, baselines[1:]) if b - a > size * 0.5]
    pitch = statistics.median(gaps) if gaps else size * 1.22

    xs = [ln.bbox[0] for ln in block.lines]
    first_indent = 0.0
    if len(block.lines) >= 2:
        diff = xs[0] - min(xs[1:])
        if diff > size * 0.5:
            first_indent = diff

    return TextStyle(
        size=size,
        color=color,
        bold=bold_chars >= total * 0.6,
        serif=not is_sans_font(font),
        line_pitch=pitch,
        first_indent=first_indent,
        align=_detect_align(block, kind, page_width, size),
    )


def _detect_align(block: TextBlock, kind: BlockKind, page_width: float, size: float) -> Align:
    x0, _, x1, _ = block.bbox
    center = (x0 + x1) / 2
    lines = block.lines
    if kind == BlockKind.TITLE:
        # タイトルは両端揃えにしない。原文でページの中央に置かれていれば、幅や行数によらず中央揃え
        return Align.CENTER if abs(center - page_width / 2) < page_width * 0.03 else Align.LEFT
    if len(lines) == 1:
        # ページ中央に置かれ、左余白より内側から始まる 1 行は中央揃え（タイトル・見出し・短いキャプション）。
        # 本文の、太字のラベルで始まる 1 行（表の行 "JFT 1: …"）は、中央にあっても左揃え（行頭を揃える）
        centered = abs(center - page_width / 2) < page_width * 0.03 and x0 > page_width * 0.12
        if centered and not (kind == BlockKind.BODY and bold_label_left(lines[0]) is not None):
            return Align.CENTER
        return Align.LEFT
    centers = [(ln.bbox[0] + ln.bbox[2]) / 2 for ln in lines]
    lefts = [ln.bbox[0] for ln in lines[1:]]
    if max(centers) - min(centers) < size * 0.6 and max(lefts) - min(lefts) > size * 0.6:
        return Align.CENTER
    rights = [ln.bbox[2] for ln in lines[:-1]]
    if len(rights) >= 1 and max(rights) - min(rights) < size * 0.8:
        return Align.JUSTIFY
    return Align.LEFT


def bold_label_left(line: Line) -> float | None:
    """行が太字の短いラベル（":" で終わる。"JFT 1:" など）で始まり、続きが太字でなければ、ラベルの左端。"""
    spans = [s for s in line.spans if s.text.strip()]
    label = []
    for s in spans:
        if not s.is_bold:
            break
        label.append(s)
    text = "".join(s.text for s in label).strip()
    if not label or len(label) == len(spans) or not text.endswith(":") or len(text) > 25:
        return None
    return label[0].bbox[0]


# ---- 保護対象の検出 ---------------------------------------------------------


def _pieces_for_line(line: Line, base_size: float, body_font: str, has_math: bool) -> list[_Piece]:
    baseline = line.baseline
    pieces: list[_Piece] = []
    prev: Span | None = None
    for span in line.spans:
        # 座標上は離れているのに空白文字が無い場合（見出し番号と題名など）は空白を補う
        if (
            prev is not None
            and span.bbox[0] - prev.bbox[2] > base_size * 0.2
            and not prev.text[-1:].isspace()
            and not span.text[:1].isspace()
        ):
            pieces.append(_Piece(span, " ", False, baseline, exact=False))
        prev = span
        raised = abs(span.origin[1] - baseline) > base_size * 0.15
        small = span.size < base_size * 0.8
        math = span.font == LINE_ART_FONT or is_math_font(span.font) or is_symbol_run(span.text) or (
            is_math_span(span.font, span.text, body_font) and (has_math or len(span.text.strip()) <= 4)
        )
        if math or (raised and small):
            pieces.append(_Piece(span, span.text, True, baseline))
            continue
        # 引用番号は保護（色と表記を保つ）
        pos = 0
        whole = not _CITATION.search(span.text)
        for m in _CITATION.finditer(span.text):
            if m.start() > pos:
                pieces.append(_Piece(span, span.text[pos : m.start()], False, baseline, exact=False))
            pieces.append(_Piece(span, m.group(0), True, baseline, exact=False))
            pos = m.end()
        if pos < len(span.text):
            pieces.append(_Piece(span, span.text[pos:], False, baseline, exact=whole))

    _mark_citations(pieces)
    # 数式に隣接する記号・数字だけのスパン（CMR10 の "= 6" など）を数式に取り込む
    changed = True
    while changed:
        changed = False
        for i, p in enumerate(pieces):
            if p.protected or p.cite or not _OPERATOR_ONLY.match(p.text) or not p.text.strip():
                continue
            # 数式の直後の句読点（". Black…" の "."）は文の区切りなので数式に含めない
            following = pieces[i + 1].text if i + 1 < len(pieces) else ""
            if p.text.strip() in (".", ",", ";", ":") and (p.text[-1:].isspace() or following[:1].isspace()):
                continue
            left = i > 0 and pieces[i - 1].protected and not _CITATION.fullmatch(pieces[i - 1].text)
            right = i + 1 < len(pieces) and pieces[i + 1].protected and not _CITATION.fullmatch(pieces[i + 1].text)
            cm_font = base_name(p.span.font).upper().startswith(("CMR", "LMROMAN", "CMBX"))
            if (left and right) or ((left or right) and (cm_font or len(p.text.strip()) <= 1)):
                p.protected = True
                changed = True

    _protect_scripts(pieces)

    # 下付きの添字が直に付いた斜体の名前（noise_ν、sky_trans_ν など）は変数名なので数式に含める
    for i, p in enumerate(pieces):
        lowered = p.span.origin[1] - baseline > base_size * 0.1
        if not (p.protected and is_math_font(p.span.font) and lowered) or i == 0:
            continue
        name = pieces[i - 1]
        if name.protected or not _italic_word(name) or p.span.bbox[0] - name.span.bbox[2] > 0.5:
            continue
        j = i - 1
        while j >= 0 and not pieces[j].protected and _italic_word(pieces[j]):
            pieces[j].protected = True
            j -= 1
    return _release_open_brackets(_extend_formulas(pieces))


def _protect_scripts(pieces: list[_Piece]) -> None:
    """隣の数式の字より小さく、ベースラインが上下にずれた要素（式の添字の英単語）を保護する。

    式の行（"dG² normally aligned = dS₁ ..."）では、添字の英単語の字数が多いと段落の字の大きさが添字の大きさに
    なり、本文の字の大きさとの比較では添字と分からない。隣（空白を飛ばした次の要素）が数式で、それより
    0.8 倍未満に小さく、その字の大きさの 0.15 倍を超えて上下にずれているものだけを添字とみなす。
    """
    for i, p in enumerate(pieces):
        if p.protected or not p.text.strip():
            continue
        for step in (-1, 1):
            other, _ = _neighbor(pieces, i, step)
            if other is None or not other.protected or _CITATION.fullmatch(other.text.strip()):
                continue
            ref = other.span
            if p.span.size < ref.size * 0.8 and abs(p.span.origin[1] - ref.origin[1]) > ref.size * 0.15:
                p.protected = True
                break


# 式の中で、隣の項とつながる記号（関係・演算・矢印）
_JOINING = set("=<>≤≥≠≈∼~≃≅≡∝→←↔⇒⇐⇔↦+−-×·÷/±∓")
_NUMBER = r"[−-]?\d+(?:\.\d+)?"
_HEAD_NUMBER = re.compile(rf"^(\s*{_NUMBER})(?![A-Za-z0-9]|\.\d)")
_TAIL_NUMBER = re.compile(rf"(?:^|(?<=[\s(]))({_NUMBER}\s*)$")
# 式の中の関数名（"−1/ ln g" の "ln"）。英単語と紛れない、数式でしか使わない名前だけ
_FUNCTIONS = frozenset(
    {"ln", "log", "exp", "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh"}
    | {"arcsin", "arccos", "arctan", "det", "tr", "arg", "sgn", "dist", "diam"}
)
_FUNCTION_TAIL = re.compile(r"(?:^|[^A-Za-z])(?:" + "|".join(sorted(_FUNCTIONS)) + r")$")


def _neighbor(pieces: list[_Piece], i: int, step: int) -> tuple[_Piece | None, bool]:
    """i から step の向きで、空白だけでない最初の要素と、間に空白があったか。"""
    j = i + step
    spaced = False
    while 0 <= j < len(pieces) and not pieces[j].text.strip():
        spaced = True
        j += step
    if not 0 <= j < len(pieces):
        return None, spaced
    return pieces[j], spaced


def _joins(formula: _Piece, piece: _Piece, spaced: bool, side: str) -> bool:
    """保護した式 formula が、隣の要素 piece の側（side: "right" なら piece は式の右）で項を求めているか。

    式の端が関係・演算の記号（"ωl →" の "→"）か関数名（"−1/ ln" の "ln"）なら、空白をはさんでも次の項につながる。
    空白をはさまずに直に接する要素（"−0." と "75"、"n" と "λ/2π"）は、同じ式の続き。
    """
    if not formula.protected or _CITATION.fullmatch(formula.text.strip()):
        return False
    text = formula.text.strip()
    edge = text[-1:] if side == "right" else text[:1]
    if edge in _JOINING or (side == "right" and _FUNCTION_TAIL.search(text)):
        return True
    # 空白をはさまずに直に接する要素（"n" と "λ/2π"、"−0." と "75"）は、同じ式の続き
    return not spaced


def _split_piece(p: _Piece, start: int, end: int) -> list[_Piece]:
    """p の text[start:end] を保護した要素にし、前後を通常の要素に分ける（どれも部分文字列なので exact=False）。"""
    parts = [(p.text[:start], False), (p.text[start:end], True), (p.text[end:], False)]
    return [_Piece(p.span, t, prot, p.baseline, exact=False, cite=p.cite) for t, prot in parts if t]


def _mark_citations(pieces: list[_Piece]) -> None:
    """行の中で、複数の要素にまたがる引用番号（" [" "36" "]." と分かれたスパン）に当たる通常の要素に印を付ける。

    引用番号は数式の項ではない。数式に続く "[" や番号を数式に取り込むと、訳文で "]" だけが数式の外に残り、
    括弧が崩れる（"α = 0.6 [38" と "]."）。
    """
    pos = 0
    ranges = []
    for p in pieces:
        ranges.append((pos, pos + len(p.text)))
        pos += len(p.text)
    text = "".join(p.text for p in pieces)
    for m in _CITATION.finditer(text):
        inside = [p for p, (a, b) in zip(pieces, ranges) if a < m.end() and b > m.start()]
        # 中に数式の要素がある "[0, 1]"（区間・ベクトル）は引用番号ではない
        if any(p.protected for p in inside):
            continue
        for p in inside:
            p.cite = True


def _extend_formulas(pieces: list[_Piece]) -> list[_Piece]:
    """保護した式に、つながる項（数・斜体の 1 文字の変数）を取り込み、式が数の途中や項の手前で切れないようにする。

    "g = −0.75" が "=−0." と "75" に、"ωl → 0 as l → ∞" が "ωl →" と "→∞" に分かれると、訳文で項が式から離れ、
    語順が崩れる。取り込むのは、式につながる数・斜体の 1 文字の変数・関数名（"ln" "dist"）と、式の中で開いた
    括弧を閉じる ")" だけ（英単語は取り込まない）。
    """
    changed = True
    while changed:
        changed = False
        for i, p in enumerate(pieces):
            if p.protected or p.cite or not p.text.strip():
                continue
            left, left_spaced = _neighbor(pieces, i, -1)
            right, right_spaced = _neighbor(pieces, i, 1)
            from_left = left is not None and _joins(left, p, left_spaced, "right")
            from_right = right is not None and _joins(right, p, right_spaced, "left")
            if _short_variable(p) and right is not None and not right_spaced and _script_of(right, p):
                p.protected = True  # 添字の付いた変数（"dG²" "dS₁"）
                changed = True
                break
            if not (from_left or from_right):
                continue
            if (
                (_italic_word(p) and len(p.text.strip()) == 1)
                or (p.exact and p.text.strip().lstrip("(") in _FUNCTIONS)
                or (_italic_word(p) and len(p.text.strip()) == 2 and _after_operator(left, from_left))
                or (from_left and _small_index(p, left))
            ):
                p.protected = True
                changed = True
                break
            if from_left and p.text.strip() == "," and _closes_after(pieces, i) and _unclosed(_formula_before(pieces, i)):
                p.protected = True  # "(θ, φ)" の "," は式の中の区切り
                changed = True
                break
            if from_left and p.text.lstrip().startswith(")") and _unclosed(_formula_before(pieces, i)):
                start = len(p.text) - len(p.text.lstrip())
                if p.text.strip() == ")":
                    p.protected = True
                else:
                    pieces[i : i + 1] = _split_piece(p, 0, start + 1)
                changed = True
                break
            head = _HEAD_NUMBER.match(p.text) if from_left else None
            tail = _TAIL_NUMBER.search(p.text) if from_right else None
            whole_head = head is not None and head.end() == len(p.text.rstrip())
            whole_tail = tail is not None and tail.start(1) == len(p.text) - len(p.text.lstrip())
            if whole_head or whole_tail:
                p.protected = True  # 要素全体が数
            elif head:
                pieces[i : i + 1] = _split_piece(p, 0, head.end())
            elif tail:
                pieces[i : i + 1] = _split_piece(p, tail.start(1), len(p.text))
            else:
                continue
            changed = True
            break
    return pieces


def _release_open_brackets(pieces: list[_Piece]) -> list[_Piece]:
    """式に取り込んだ開き括弧だけの要素（"K [= G in this case]" の "["）を、閉じ括弧が式の外にあるなら本文に戻す。

    "[" と "=" が 1 つの式になり "]" が本文に残ると、訳文で括弧の対応が崩れる（"]" が消える・離れる）。
    閉じ括弧が同じ行の本文にあるときだけ戻す（"(θ, φ)" のように式の中で閉じる括弧はそのまま）。
    """
    pairs = {"(": ")", "[": "]", "{": "}"}
    for i, p in enumerate(pieces):
        t = p.text.strip()
        if not (p.protected and t in pairs) or is_math_font(p.span.font):
            continue
        close = pairs[t]
        depth, j = 1, i + 1
        # 同じ式（保護した要素と間の空白）の中で閉じるか
        while j < len(pieces) and depth > 0 and (pieces[j].protected or not pieces[j].text.strip()):
            depth += pieces[j].text.count(t) - pieces[j].text.count(close)
            j += 1
        if depth > 0 and any(close in q.text for q in pieces[j:] if not q.protected):
            p.protected = False
    return pieces


def _formula_before(pieces: list[_Piece], i: int) -> str:
    """i の直前に続く、保護した要素（と間の空白）をつないだ文字列。"""
    j = i
    while j > 0 and (pieces[j - 1].protected or not pieces[j - 1].text.strip()):
        j -= 1
    return "".join(p.text for p in pieces[j:i])


def _short_variable(p: _Piece) -> bool:
    """斜体の 1〜2 文字の名前（"dS" "dG"）。"""
    return _italic_word(p) and len(p.text.strip()) <= 2


def _script_of(script: _Piece, name: _Piece) -> bool:
    """script が name の添字（name の字より小さく、保護した要素か、小さな数）か。"""
    if script.span.size >= name.span.size * 0.8:
        return False
    return script.protected or re.fullmatch(r"\s*\d{1,2}\s*", script.text) is not None


def _after_operator(left: _Piece | None, from_left: bool) -> bool:
    """左の式が関係・演算の記号で終わるか（"= dS" の "dS" のような 2 文字の変数を式に取り込むため）。"""
    return from_left and left is not None and left.text.strip()[-1:] in _JOINING


def _small_index(p: _Piece, left: _Piece | None) -> bool:
    """式の直後の、式の字より小さい数（"dS₁" の "1"。ベースラインが同じ位置に組まれた添字）か。"""
    return (
        left is not None
        and re.fullmatch(r"\s*\d{1,2}\s*", p.text) is not None
        and p.span.size < left.span.size * 0.8
    )


def _closes_after(pieces: list[_Piece], i: int) -> bool:
    """i の後に、保護した要素と "," と空白だけをはさんで、")" で始まる要素が続くか（"(θ, φ)" の "," のため）。"""
    seen = False
    for p in pieces[i + 1 :]:
        t = p.text.strip()
        if p.protected and t:
            if t.endswith(")") and seen:
                return True
            seen = True
        elif t.startswith(")"):
            return seen
        elif t and t != ",":
            return False
    return False


def _unclosed(text: str) -> bool:
    """式の中で開いたまま閉じていない括弧があるか（"(< 1" の後の ")" を式に戻すため）。"""
    return text.count("(") > text.count(")")


def _italic_word(p: _Piece) -> bool:
    return p.exact and p.span.is_italic and not is_math_font(p.span.font) and bool(re.fullmatch(r"[A-Za-z\s]+", p.text))


def _inline_piece(p: _Piece, base_size: float) -> InlinePiece:
    s = p.span
    return InlinePiece(
        text=decode_symbol_font(s.font, p.text),
        size_ratio=s.size / base_size if base_size else 1.0,
        rise_ratio=(p.baseline - s.origin[1]) / base_size if base_size else 0.0,
        italic=bool(_MATH_ITALIC.search(base_name(s.font))) or s.is_italic,
        bold=s.is_bold,
        color=s.color,
        math=is_math_font(s.font),
    )


# ---- マークアップ化 ---------------------------------------------------------


@dataclass
class _Unit:
    """1 ブロック分の翻訳単位候補。"""

    decision: BlockDecision
    markup: str
    runs: dict[int, InlineRun]
    region: Region


def _join(markup: str, nxt: str) -> str:
    if not markup:
        return nxt
    if markup.endswith("-") and len(markup) >= 2 and markup[-2].isalpha() and nxt[:1].islower():
        return markup[:-1] + nxt  # 行末ハイフネーションの解除
    if markup.endswith((" ", " ")) or nxt.startswith(" "):
        return markup + nxt
    return markup + " " + nxt


def build_unit(decision: BlockDecision, page_width: float, body_font: str = "") -> _Unit | None:
    block = decision.block
    style = block_style(block, decision.kind, page_width)
    runs: dict[int, InlineRun] = {}
    markup = ""
    has_math = any(is_named_math_font(s.font) for s in block.spans)
    pending: list[_Piece] = []

    def flush() -> str:
        """溜めた保護要素を 1 つのプレースホルダにして返す。"""
        if not pending:
            return ""
        rid = len(runs)
        trailing_space = pending[-1].text[-1:].isspace()
        runs[rid] = _make_run(pending, style.size, block.page)
        pending.clear()
        return placeholder(rid) + (" " if trailing_space else "")

    in_bold = False  # 段落の中の太字（段落全体が太字の見出しは書式で太字にするので囲まない）
    for line in block.lines:
        line_markup = ""
        for p in _pieces_for_line(line, style.size, body_font, has_math):
            if p.protected:
                # 空白は数式の一部として保持しつつ、前後の空白は外へ出す
                if not pending and p.text[:1].isspace():
                    line_markup += " "
                pending.append(p)
                continue
            if pending and not p.text.strip():
                pending.append(p)
                continue
            line_markup += flush()
            want_bold = p.span.is_bold and not style.bold
            if p.text.strip() and want_bold != in_bold:
                body = p.text.lstrip()
                line_markup += escape(p.text[: len(p.text) - len(body)])
                line_markup += BOLD_OPEN if want_bold else BOLD_CLOSE
                in_bold = want_bold
                line_markup += escape(body)
            else:
                line_markup += escape(p.text)
        line_markup += flush()
        markup = _join(markup, re.sub(r"\s+", " ", line_markup).strip())

    if in_bold:
        markup += BOLD_CLOSE
    markup = re.sub(r"\s+", " ", markup).strip()
    markup = re.sub(r"<b>\s*</b>", "", markup).replace(" </b>", "</b> ")
    if decision.kind in (BlockKind.HEADING, BlockKind.TITLE):
        from .classify import squeeze_letter_spacing

        markup = squeeze_letter_spacing(markup)  # "A B S T R A C T" → "ABSTRACT"
    if not to_plain(markup).strip():
        return None
    region = Region(
        page=block.page,
        rect=block.bbox,
        line_rects=[ln.bbox for ln in block.lines],
        span_rects=[[s.bbox for s in ln.spans if s.text.strip()] for ln in block.lines],
        style=style,
        source_chars=len(to_plain(markup)),
        block_index=block.index,
        first_baseline=block.lines[0].baseline,
    )
    return _Unit(decision, markup, runs, region)


def _make_run(pieces: list[_Piece], base_size: float, page: int) -> InlineRun:
    """保護要素を作る。前後の空白は落とし（訳文側で間隔を入れ直す）、可能なら原文の横位置を記録する。"""
    items = list(pieces)
    while items and not items[0].text.strip():
        items.pop(0)
    while items and not items[-1].text.strip():
        items.pop()
    if not items:
        return InlineRun(())
    inline = [_inline_piece(p, base_size) for p in items]
    inline[0] = replace(inline[0], text=inline[0].text.lstrip())
    inline[-1] = replace(inline[-1], text=inline[-1].text.rstrip())
    # 間に補った空白は位置を持たないが、塊の位置の判断には関係しない
    if all(p.exact or not p.text.strip() for p in items) and base_size > 0:
        visible = [p for p in items if p.text.strip()]
        x0 = min(p.span.bbox[0] for p in visible)
        x1 = max(p.span.bbox[2] for p in visible)
        inline = [
            replace(ip, dx_ratio=(p.span.bbox[0] - x0) / base_size) if p.text.strip() else ip
            for ip, p in zip(inline, items)
        ]
        # 空白だけの要素は位置を持たないので除く
        inline = [ip for ip in inline if ip.text.strip()]
        y0 = min(p.span.bbox[1] for p in visible)
        y1 = max(p.span.bbox[3] for p in visible)
        return InlineRun(
            tuple(inline),
            width_ratio=(x1 - x0) / base_size,
            page=page,
            bbox=(x0, y0, x1, y1),
            origin=(x0, items[0].baseline),
            base_size=base_size,
        )
    return InlineRun(tuple(inline))


# ---- 段・ページを跨ぐ段落の結合 -----------------------------------------------


def _continues(prev: _Unit, nxt: _Unit) -> bool:
    if prev.decision.kind != BlockKind.BODY or nxt.decision.kind != BlockKind.BODY:
        return False
    # 結合するのは段の切り替わり（次が上方にある）かページ跨ぎのときだけ。
    # 同じ段で下に続く場合は間に数式などがあるため、結合すると訳文の位置が入れ替わる恐れがある
    p_rect, n_rect = prev.region.rect, nxt.region.rect
    if prev.region.page == nxt.region.page and n_rect[1] >= p_rect[3] - 1:
        return False
    # 添字や分数で高くなった行のため、すぐ下の段落と上下が少し重なることがある。同じ段のすぐ下で、前の段落の
    # 最終行が右端まで届かずに終わっている（段落が終わっている）なら、段の切り替わりではない
    size = prev.region.style.size
    width = min(p_rect[2] - p_rect[0], n_rect[2] - n_rect[0])
    same_column = min(p_rect[2], n_rect[2]) - max(p_rect[0], n_rect[0]) > width * 0.5
    p_lines, n_lines = prev.decision.block.lines, nxt.decision.block.lines
    # 前の段落の最終行が右端より手前で終わり、次の段落がその下の行から始まる（同じ行の右に続くのではない）
    ended = bool(p_lines and n_lines) and p_lines[-1].bbox[2] < p_rect[2] - size * 2
    ended = ended and n_lines[0].baseline > p_lines[-1].baseline + size * 0.5
    ended = ended and n_lines[0].bbox[0] < p_lines[-1].bbox[2]
    if prev.region.page == nxt.region.page and same_column and ended and n_rect[1] >= p_rect[3] - size * 1.5:
        return False
    if nxt.region.page - prev.region.page > 1:
        return False
    if _SENTENCE_END.search(prev.markup):
        return False
    if nxt.decision.block.lines and starts_with_bullet(nxt.decision.block.lines[0].text):
        return False  # 箇条書きの次の項目
    # 記号表の項目（記号で始まる 1 行）どうし。段の最後の項目と次の段の最初の項目は別の項目
    one_line = all(u.region.rect[3] - u.region.rect[1] <= u.region.style.size * 2 for u in (prev, nxt))
    if one_line and prev.markup.startswith("<x") and nxt.markup.startswith("<x"):
        return False
    head = to_plain(nxt.markup).lstrip()
    # 文の途中で切れた段落の続き: 小文字・数式で始まるか、括弧で始まる（"… profile" の次ページが "(3–7 K rather …"）
    if not head or not (head[0].islower() or nxt.markup.startswith("<x") or head[0] in "(["):
        return False
    a, b = prev.region.style.size, nxt.region.style.size
    return abs(a - b) <= max(0.3, a * 0.05)


def _title_continues(prev: _Unit, nxt: _Unit) -> bool:
    a, b = prev.region, nxt.region
    if a.page != b.page or abs(a.style.size - b.style.size) > 0.6:
        return False
    gap = b.rect[1] - a.rect[3]
    return -a.style.size * 0.5 <= gap <= a.style.size * 1.5


def _renumber(markup: str, runs: dict[int, InlineRun], offset: int) -> tuple[str, dict[int, InlineRun]]:
    if not offset:
        return markup, runs
    new = re.sub(r'<x id="(\d+)"/>', lambda m: placeholder(int(m.group(1)) + offset), markup)
    return new, {rid + offset: r for rid, r in runs.items()}


def build_segments(
    decisions_by_page: list[tuple[float, list[BlockDecision]]],
    merge: bool = True,
    body_font: str = "",
) -> list[Segment]:
    """ページ順・ブロック順に翻訳単位を作る。

    decisions_by_page: (ページ幅, そのページの判定結果) の列
    """
    units: list[_Unit] = []
    for width, decisions in decisions_by_page:
        for d in decisions:
            if not d.translate:
                continue
            u = build_unit(d, width, body_font)
            if u is not None:
                units.append(u)

    segments: list[Segment] = []
    last_body: Segment | None = None
    last_unit: _Unit | None = None
    last_title: tuple[Segment, _Unit] | None = None
    for u in units:
        # 複数行のタイトルが行ごとに別のブロックになっている場合は 1 つの文として訳す
        if u.decision.kind == BlockKind.TITLE and last_title is not None and _title_continues(last_title[1], u):
            seg, _ = last_title
            markup, runs = _renumber(u.markup, u.runs, len(seg.runs))
            seg.source = _join(seg.source, markup)
            seg.runs.update(runs)
            seg.regions.append(u.region)
            last_title = (seg, u)
            continue
        if merge and last_body is not None and last_unit is not None and _continues(last_unit, u):
            markup, runs = _renumber(u.markup, u.runs, len(last_body.runs))
            last_body.source = _join(last_body.source, markup)
            last_body.runs.update(runs)
            last_body.regions.append(u.region)
            last_unit = u
            continue
        b = u.decision.block
        seg = Segment(
            id=f"p{b.page}-b{b.index}",
            kind=u.decision.kind,
            source=u.markup,
            runs=dict(u.runs),
            regions=[u.region],
        )
        segments.append(seg)
        last_title = (seg, u) if u.decision.kind == BlockKind.TITLE else None
        if u.decision.kind == BlockKind.BODY:
            last_body, last_unit = seg, u
        elif u.decision.kind in (BlockKind.HEADING, BlockKind.TITLE):
            last_body = last_unit = None
    return segments
