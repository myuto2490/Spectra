"""日本語組版エンジン。

訳文（テキストと保護要素の列）を、1 つ以上の矩形領域へ流し込む。

- 組版単位（Atom）: 和文 1 字 / 欧文の塊（空白で区切られた単語） / 空白 / 保護要素（数式など）
- 禁則処理: 行頭禁則文字は前の行に追い込み、収まらなければ直前の 1 字ごと次行へ追い出す
- 和欧間: 和文と欧文・数式の間に 1/4 em を自動で空ける
- 両端揃え: 段落の最終行以外は行幅いっぱいに均等配置
- 縮小: 収まる最大の倍率を二分探索で求める。領域からはみ出すことはない
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from enum import Enum

from .fontbook import FontBook, FontRole
from .markup import Token
from .models import LINE_ART_CHAR, Align, InlineRun, Rect, TextStyle

# 行頭禁則（行の先頭に来てはいけない）
NO_START = set("、。，．・：；？！゛゜ヽヾゝゞ々ー）］｝」』】〕〉》〙〗’”ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ…‥%),.:;!?]}")
# 行末禁則（行の末尾に来てはいけない）
NO_END = set("（［｛「『【〔〈《〘〖‘“([{")
# 和欧間スペースを入れない和文側の約物
_CJK_PUNCT = set("、。，．・：；？！（）［］｛｝「」『』【】〔〕〈〉《》〘〙〖〗‘’“”…‥")

_CJK_RE = re.compile(
    r"[　-〿぀-ゟ゠-ヿㇰ-ㇿ㐀-䶿一-鿿"
    r"豈-﫿＀-￯]"
)

AUTOSPACE_EM = 0.25
ASCENT = 0.88  # 和文グリフの上端（em 比）
DESCENT = 0.12
EPS = 0.01


class AtomKind(Enum):
    CJK = 1
    LATIN = 2
    SPACE = 3
    INLINE = 4


@dataclass
class Glyphs:
    """同一フォント・サイズ比・持ち上げ量で描く文字列。"""

    text: str
    role: FontRole
    size_ratio: float = 1.0
    rise_ratio: float = 0.0
    color: int | None = None  # None なら段落の色
    bold: bool = False
    unit_width: float = 0.0  # size=1 のときの幅
    dx: float | None = None  # 単位の左端からの位置（em）。None なら直前の続きに置く


@dataclass
class Atom:
    kind: AtomKind
    glyphs: list[Glyphs]
    unit_width: float  # size=1 のときの幅
    no_break_before: bool = False
    no_break_after: bool = False
    cjk_punct: bool = False
    run_id: int | None = None
    scale: float = 1.0  # 保護要素を行に収めるための縮小率


@dataclass
class PlacedGlyphs:
    page: int
    x: float
    y: float  # ベースライン
    text: str
    role: FontRole
    size: float
    color: int
    bold: bool
    run_id: int | None = None  # 保護要素（数式など）のグリフなら、その番号


@dataclass
class PlacedRun:
    """保護要素の配置結果。原文の位置からの移動量の計算に使う。"""

    run_id: int
    page: int
    x: float  # 左端
    baseline: float
    factor: float  # 原文に対する拡大率


@dataclass
class Frame:
    """流し込み先の領域。"""

    page: int
    rect: Rect
    style: TextStyle
    first_baseline_offset: float | None = None  # 原文の 1 行目ベースラインの rect 上端からの距離
    # 最後の行の字が rect の下端からはみ出してよい量（pt）。下にある別の段落・図などまでの空き。
    # None なら字の大きさの 0.25 倍まで（下に何があるか分からないとき）
    room_below: float | None = None


@dataclass
class LayoutResult:
    placed: list[PlacedGlyphs]
    scale: float  # 原文サイズに対する実際の倍率
    fits: bool
    line_count: int
    used: list[tuple[int, Rect]] = field(default_factory=list)  # 領域ごとの使用範囲（ページ, 矩形）
    runs: list[PlacedRun] = field(default_factory=list)
    line_height: float = 0.0  # 描いた 1 行の高さ（字の上端から下端まで）


# ---- 組版単位への分解 --------------------------------------------------------


def is_cjk(ch: str) -> bool:
    return bool(_CJK_RE.match(ch))


def build_atoms(
    tokens: list[Token], runs: dict[int, InlineRun], fonts: FontBook, bold: bool, transplant: bool = False
) -> list[Atom]:
    atoms: list[Atom] = []
    for tok in tokens:
        tok_bold = bold or tok.bold  # 段落全体の太字、または <b>…</b> で囲まれた部分
        text_role = FontRole.LATIN_BOLD if tok_bold else FontRole.LATIN
        if tok.run_id is not None:
            run = runs.get(tok.run_id)
            if run is not None and run.text.strip():
                atom = _inline_atom(run, fonts, transplant)
                atom.run_id = tok.run_id
                atoms.append(atom)
            continue
        _text_atoms(tok.text, fonts, text_role, tok_bold, atoms)
    # 先頭・末尾・連続する空白を整理
    cleaned: list[Atom] = []
    for a in atoms:
        if a.kind == AtomKind.SPACE and (not cleaned or cleaned[-1].kind == AtomKind.SPACE):
            continue
        cleaned.append(a)
    while cleaned and cleaned[-1].kind == AtomKind.SPACE:
        cleaned.pop()
    return cleaned


def _text_atoms(text: str, fonts: FontBook, latin_role: FontRole, bold: bool, out: list[Atom]) -> None:
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace() and ch != "　":
            j = i
            while j < n and text[j].isspace() and text[j] != "　":
                j += 1
            w = fonts.width(" ", latin_role, 1.0)
            out.append(Atom(AtomKind.SPACE, [Glyphs(" ", latin_role, unit_width=w)], w))
            i = j
            continue
        if is_cjk(ch):
            role = fonts.resolve(ch, fonts.jp_role(bold))
            w = fonts.width(ch, role, 1.0)
            out.append(
                Atom(
                    AtomKind.CJK,
                    [Glyphs(ch, role, bold=bold and role == FontRole.JP, unit_width=w)],
                    w,
                    no_break_before=ch in NO_START,
                    no_break_after=ch in NO_END,
                    cjk_punct=ch in _CJK_PUNCT,
                )
            )
            i += 1
            continue
        j = i
        while j < n and not text[j].isspace() and not is_cjk(text[j]):
            j += 1
        word = text[i:j]
        glyphs = []
        for part, role in fonts.split_by_coverage(word, latin_role):
            glyphs.append(Glyphs(part, role, bold=bold and role == FontRole.JP, unit_width=fonts.width(part, role, 1.0)))
        out.append(
            Atom(
                AtomKind.LATIN,
                glyphs,
                sum(g.unit_width for g in glyphs),
                no_break_before=word[0] in NO_START,
                no_break_after=word[-1] in NO_END,
            )
        )
        i = j


# 保護要素が上下にはみ出してよい範囲（em）。これを超える分数などは縮める。はみ出した分は行間を広げて
# 前後の行に重ならないようにする（_extra_leading）ので、段落中の分数が読めないほど小さくならない程度に取る
_RUN_TOP, _RUN_BOTTOM = 1.35, -0.6


def _run_fit_scale(run: InlineRun) -> float:
    top = max((p.rise_ratio + p.size_ratio * 0.75 for p in run.pieces), default=0.0)
    bottom = min((p.rise_ratio - p.size_ratio * 0.2 for p in run.pieces), default=0.0)
    scale = 1.0
    if top > _RUN_TOP:
        scale = min(scale, _RUN_TOP / top)
    if bottom < _RUN_BOTTOM:
        scale = min(scale, _RUN_BOTTOM / bottom)
    return max(scale, 0.7)


def _inline_atom(run: InlineRun, fonts: FontBook, transplant: bool = False) -> Atom:
    glyphs: list[Glyphs] = []
    positioned = run.width_ratio is not None and all(p.dx_ratio is not None for p in run.pieces)
    fit = _run_fit_scale(run)
    for p in run.pieces:
        if not p.text or p.text == LINE_ART_CHAR:  # 行の中の図形は字形を持たない（原文の見た目のまま移す）
            continue
        if p.math and p.italic:
            base = FontRole.MATH_ITALIC
        elif p.math:
            base = FontRole.MATH
        elif p.italic:
            base = FontRole.LATIN_ITALIC
        elif p.bold:
            base = FontRole.LATIN_BOLD
        else:
            base = FontRole.LATIN
        # 下付き・上付きの大きさとずれは原文の比率を保ちつつ極端な値を抑える
        size_ratio = min(max(p.size_ratio, 0.45), 1.6) * fit
        rise_ratio = min(max(p.rise_ratio, -0.6), 0.8) * fit
        dx = p.dx_ratio * fit if positioned and p.dx_ratio is not None else None
        for part, role in fonts.split_by_coverage(p.text, base):
            w = fonts.width(part, role, 1.0) * size_ratio
            glyphs.append(
                Glyphs(
                    part,
                    role,
                    size_ratio=size_ratio,
                    rise_ratio=rise_ratio,
                    color=p.color,
                    bold=p.bold and role == FontRole.JP,
                    unit_width=w,
                    dx=dx,
                )
            )
            if dx is not None:
                dx += w
    if positioned:
        if transplant and run.bbox is not None:
            # 元の見た目のまま移すので、幅は原文どおり（根号の上線 "ffiffi…" などを代替フォントで測らない）
            return Atom(AtomKind.INLINE, glyphs, (run.width_ratio or 0.0) * fit, scale=fit)
        # 原文の幅を基準にしつつ、代替フォントで幅が広がった場合も重ならないようにする
        natural = max((g.dx or 0.0) + g.unit_width for g in glyphs) if glyphs else 0.0
        return Atom(AtomKind.INLINE, glyphs, max((run.width_ratio or 0.0) * fit, natural), scale=fit)
    return Atom(AtomKind.INLINE, glyphs, sum(g.unit_width for g in glyphs), scale=fit)


def _split_long(atom: Atom, max_unit_width: float, fonts: FontBook) -> list[Atom]:
    """1 行に収まらない長い欧文（URL 等）を文字単位で分割する。"""
    pieces: list[Atom] = []
    cur: list[Glyphs] = []
    cur_w = 0.0
    for g in atom.glyphs:
        for ch in g.text:
            w = fonts.width(ch, g.role, 1.0) * g.size_ratio
            if cur and cur_w + w > max_unit_width:
                pieces.append(Atom(atom.kind, cur, cur_w))
                cur, cur_w = [], 0.0
            if cur and cur[-1].role == g.role and cur[-1].size_ratio == g.size_ratio and cur[-1].rise_ratio == g.rise_ratio:
                cur[-1] = Glyphs(cur[-1].text + ch, g.role, g.size_ratio, g.rise_ratio, g.color, g.bold, cur[-1].unit_width + w)
            else:
                cur.append(Glyphs(ch, g.role, g.size_ratio, g.rise_ratio, g.color, g.bold, w))
            cur_w += w
    if cur:
        pieces.append(Atom(atom.kind, cur, cur_w))
    return pieces


# ---- 行分割 ----------------------------------------------------------------


def _autospace(prev: Atom, cur: Atom) -> float:
    """和欧間の空き（em 単位）。"""
    kinds = {prev.kind, cur.kind}
    if AtomKind.CJK in kinds and kinds & {AtomKind.LATIN, AtomKind.INLINE}:
        cjk = prev if prev.kind == AtomKind.CJK else cur
        if not cjk.cjk_punct:
            return AUTOSPACE_EM
    return 0.0


@dataclass
class _Line:
    atoms: list[Atom]
    natural: float  # em 単位の自然幅（和欧間を含む）
    avail: float  # em 単位の利用可能幅
    last: bool = False


def _measure(atoms: list[Atom]) -> float:
    w = 0.0
    for i, a in enumerate(atoms):
        w += a.unit_width + (_autospace(atoms[i - 1], a) if i else 0.0)
    return w


def break_lines(atoms: list[Atom], widths_em: list[float], fonts: FontBook, overflow_width_em: float) -> list[_Line]:
    """widths_em[i] は i 行目の利用可能幅（em）。範囲外の行は overflow_width_em を使う。"""
    lines: list[_Line] = []
    cur: list[Atom] = []
    cur_w = 0.0
    queue = list(atoms)

    def avail_now() -> float:
        idx = len(lines)
        return widths_em[idx] if idx < len(widths_em) else overflow_width_em

    def finish(next_atoms: list[Atom]) -> None:
        nonlocal cur, cur_w
        while cur and cur[-1].kind == AtomKind.SPACE:
            cur.pop()
        lines.append(_Line(cur, _measure(cur), avail_now()))
        cur = list(next_atoms)
        while cur and cur[0].kind == AtomKind.SPACE:
            cur.pop(0)
        cur_w = _measure(cur)

    i = 0
    while i < len(queue):
        a = queue[i]
        avail = avail_now()
        if not cur and a.kind == AtomKind.SPACE:
            i += 1
            continue
        gap = _autospace(cur[-1], a) if cur else 0.0
        w = a.unit_width + gap
        if cur_w + w <= avail + EPS:
            cur.append(a)
            cur_w += w
            i += 1
            continue
        if not cur:
            # 1 単位だけで行幅を超える：分割するか、分割できなければそのまま置く
            if a.kind == AtomKind.LATIN and len("".join(g.text for g in a.glyphs)) > 1:
                queue[i : i + 1] = _split_long(a, avail, fonts)
                continue
            cur.append(a)
            cur_w += w
            i += 1
            finish([])
            continue
        if a.kind == AtomKind.SPACE:
            i += 1
            finish([])
            continue
        if a.no_break_before and cur_w + w <= avail + 0.5:
            # 追い込み：約物の半角分までは字間を詰めて収める
            cur.append(a)
            cur_w += w
            i += 1
            finish([])
            continue
        carry: list[Atom] = []
        # 追い出し：行頭禁則文字の前の 1 字も一緒に次行へ
        if a.no_break_before and len(cur) > 1 and cur[-1].kind != AtomKind.SPACE:
            carry.insert(0, cur.pop())
        # 行末禁則（開き括弧など）は次行へ送る
        while len(cur) > 1 and cur[-1].no_break_after:
            carry.insert(0, cur.pop())
        finish(carry)
    if cur:
        finish([])
    if lines:
        lines[-1].last = True
    return lines


# ---- 流し込みと縮小 ---------------------------------------------------------


# 両端揃えで字の間に足す空きの上限（em）。次の行が分けられない長い数式で始まり、行が短く終わるときに
# 字の間を大きく広げると読みにくいので、その行は左に寄せる
_MAX_JUSTIFY_GAP = 0.15
_OVERSHOOT = 0.25  # 最後の行の字が枠の下端からはみ出してよい量の上限（em）


def _frame_capacity(frame: Frame, size: float, pitch: float) -> int:
    """枠に入る行数。

    枠は原文の行の矩形なので、和文の字（高さ 1 em）を原文と同じ行送りで並べると、最後の行が枠の下端から少し
    はみ出す。はみ出してよいのは、下の空き（room_below）の分だけ（上限 0.25 em）。下の段落に接している枠で
    はみ出すと、最後の行が下の段落の 1 行目に重なる。
    """
    h = frame.rect[3] - frame.rect[1] - _top_pad(frame, frame.style)
    over = size * _OVERSHOOT
    if frame.room_below is not None:
        over = max(0.0, min(over, frame.room_below))
    if h + over < size:
        return 0
    return 1 + max(0, math.floor((h - size + over) / pitch + 1e-6))


def _line_slots(frames: list[Frame], size: float, pitch: float, indent: float) -> list[tuple[int, float]]:
    """各行の (frame 番号, 利用可能幅 pt)。"""
    slots: list[tuple[int, float]] = []
    for fi, fr in enumerate(frames):
        width = fr.rect[2] - fr.rect[0]
        for _ in range(_frame_capacity(fr, size, pitch)):
            w = width - (indent if not slots else 0.0)
            slots.append((fi, max(w, size)))
    return slots


@dataclass
class _Trial:
    lines: list[_Line]
    slots: list[tuple[int, float]]
    size: float
    pitch: float
    fits: bool
    leading: list[float] = field(default_factory=list)  # 各行の前に足す空き（pt）


# 段落中の数式の字形の上端・下端の見積もり（字の大きさに対する比。括弧や分子・分母の字を大きめに見る）と、
# 上下の行の字との間に空ける最小の空き（em）
_INK_TOP, _INK_BOTTOM, _LINE_GAP = 0.8, 0.25, 0.1
# これより上・下に届かない数式（普通の上付き・下付き文字。上に 0.96、下に 0.43 ほど）では行間を広げない。
# 広げると、CH₄ のような下付き文字のある段落の行がすべて広がり、段落が枠からあふれる
_TALL_UP, _DEEP_DOWN = 0.98, 0.45


def _line_extent(line: _Line) -> tuple[float, float]:
    """行の字形がベースラインから上・下に届く量（em）。分数などで普通の添字より大きくはみ出す分だけを数える。"""
    up, down = ASCENT, DESCENT
    for atom in line.atoms:
        if atom.kind != AtomKind.INLINE:
            continue
        for g in atom.glyphs:
            top = g.rise_ratio + g.size_ratio * _INK_TOP
            bottom = g.size_ratio * _INK_BOTTOM - g.rise_ratio
            if top > _TALL_UP:
                up = max(up, top)
            if bottom > _DEEP_DOWN:
                down = max(down, bottom)
    return up, down


def _extra_leading(lines: list[_Line], slots: list[tuple[int, float]], size: float, pitch: float) -> list[float]:
    """各行の前に足す空き（pt）。分数などの高い数式のある行だけ、同じ枠の前の行との間を広げる（TeX と同じ考え方）。"""
    out: list[float] = []
    prev: tuple[int, float] | None = None  # (枠の番号, 前の行の下に届く量)
    for li, line in enumerate(lines):
        up, down = _line_extent(line)
        fi = slots[li][0] if li < len(slots) else -1
        extra = 0.0
        if prev is not None and prev[0] == fi:
            extra = max(0.0, (prev[1] + up + _LINE_GAP) * size - pitch)
        out.append(extra)
        prev = (fi, down)
    return out


def _leading_fits(frames: list[Frame], slots: list[tuple[int, float]], leading: list[float], size: float, pitch: float) -> bool:
    """広げた行間を含めても、各枠の行が枠に収まるか。

    広げた分は、その枠で使っていない行の分の余白（空いている行数 × 行送り）にだけ入れる。_frame_capacity は
    最後の行の字が枠の下端を少し越えることを許しているので、その余りまで使うと、最後の行が次の段落に重なる。
    """
    count: dict[int, int] = {}
    extra: dict[int, float] = {}
    for li, add in enumerate(leading[: len(slots)]):
        fi = slots[li][0]
        count[fi] = count.get(fi, 0) + 1
        extra[fi] = extra.get(fi, 0.0) + add
    for fi, n in count.items():
        if extra[fi] > (_frame_capacity(frames[fi], size, pitch) - n) * pitch + 1e-6:
            return False
    return True


def _trial(atoms: list[Atom], frames: list[Frame], style: TextStyle, size: float, pitch: float, fonts: FontBook) -> _Trial:
    indent = style.first_indent * (size / style.size) if style.size else 0.0
    return _trial_in(atoms, frames, _line_slots(frames, size, pitch, indent), size, pitch, fonts)


def _trial_in(
    atoms: list[Atom], frames: list[Frame], slots: list[tuple[int, float]], size: float, pitch: float, fonts: FontBook
) -> _Trial:
    widths_em = [w / size for _, w in slots]
    last_width = (frames[-1].rect[2] - frames[-1].rect[0]) / size
    lines = break_lines(atoms, widths_em, fonts, last_width)
    leading = _extra_leading(lines, slots, size, pitch)
    fits = (
        len(lines) <= len(slots)
        and all(ln.natural <= ln.avail + 0.5 + EPS for ln in lines)
        and _leading_fits(frames, slots, leading, size, pitch)
    )
    return _Trial(lines, slots, size, pitch, fits, leading)


def layout(
    tokens: list[Token],
    runs: dict[int, InlineRun],
    frames: list[Frame],
    fonts: FontBook,
    text_scale: float = 0.95,
    min_scale: float = 0.2,
    transplant: bool = False,
) -> LayoutResult:
    """訳文を frames に流し込み、配置済みグリフを返す。

    transplant: 段落中の数式を元の文書から移して配置する（数式の幅を原文どおりに取る）。
    """
    if not frames:
        return LayoutResult([], 1.0, False, 0)
    style = frames[0].style
    atoms = build_atoms(tokens, runs, fonts, style.bold, transplant)
    if not atoms:
        # 描くものが無い（訳が空になった）。原文を消して何も描かないことにならないよう、収まらないとして原文を残す
        return LayoutResult([], 1.0, False, 0)

    base_size = style.size * text_scale
    # 行送りは原文を基準に、和文として最低限の行間（1.15 倍）を確保する
    base_pitch = max(style.line_pitch, base_size * 1.15)

    def attempt(scale: float) -> _Trial:
        t = _trial(atoms, frames, style, base_size * scale, base_pitch * scale, fonts)
        if len(frames) > 1 and (not t.fits or not _reaches_all(t, frames)):
            # ページ・段をまたぐ段落は、行を枠のまとまりに振り分けても組んでみる（字の大きさを枠の合計で決める）
            spread = _spread(atoms, frames, t, fonts)
            if spread is not None:
                return spread
        return t

    best = attempt(1.0)
    scale = 1.0
    if not best.fits:
        lo, hi = min_scale, 1.0
        low_trial = attempt(lo)
        if low_trial.fits:
            best = low_trial
            scale = lo
            for _ in range(14):
                mid = (lo + hi) / 2
                t = attempt(mid)
                if t.fits:
                    lo, best, scale = mid, t, mid
                else:
                    hi = mid
                if hi - lo < 0.004:
                    break
        else:
            best, scale = low_trial, lo

    if best.fits and len(frames) > 1 and not _reaches_all(best, frames) and _leaves_blank(best, frames):
        # 訳文の行が入らない、数行分の枠が残る（その枠の原文は消えて空白になる）。収まらないとして原文を残す
        best = replace(best, fits=False)
    placed, used, placed_runs = _place(best, frames, style)
    line_height = best.size * (ASCENT + DESCENT)
    return LayoutResult(placed, scale * text_scale, best.fits, len(best.lines), used, placed_runs, line_height)


def _spread(atoms: list[Atom], frames: list[Frame], trial: _Trial, fonts: FontBook) -> _Trial | None:
    """どの枠にも訳文の行が 1 行以上入るように、行を枠の行数に比例して振り分ける。

    行は枠に順に詰めるので、訳文が原文より短いと、後ろの枠（次のページ・次の段に続く段落の続き）に 1 行も
    入らない。その枠の原文は消すので、そこが空白になる。後ろの枠が空くときだけ、各枠に使う行数を枠の
    行数に比例させて組み直す。どう振り分けても空く枠が残るなら None。
    """
    part = _frame_groups(frames, trial.size)
    groups: dict[int, list[tuple[int, float]]] = {}
    for slot in trial.slots:
        groups.setdefault(part[slot[0]], []).append(slot)  # 1 行も入らない細い枠（行の切れ端）は含まれない
    if trial.fits and _reaches_all(trial, frames):
        return trial
    order = sorted(groups)
    if len(order) < 2:
        return None
    caps = [len(groups[fi]) for fi in order]
    first = max(len(trial.lines), len(order))
    for total in range(first, min(sum(caps), first + 3) + 1):  # 行数より少し多いところまで（行の分け方で 1〜2 行増える）
        for later in (False, True):
            alloc = _allocate(total, caps, later)
            slots = [slot for k, fi in enumerate(order) for slot in groups[fi][: alloc[k]]]
            t = _trial_in(atoms, frames, slots, trial.size, trial.pitch, fonts)
            if t.fits and len(t.lines) > len(slots) - alloc[-1]:
                return t
    return None


def _reaches_all(trial: _Trial, frames: list[Frame]) -> bool:
    """訳文の行が、行の入る枠のまとまりすべてに 1 行以上入っているか。"""
    part = _frame_groups(frames, trial.size)
    used = {part[trial.slots[i][0]] for i in range(min(len(trial.lines), len(trial.slots)))}
    return used >= {part[fi] for fi, _ in trial.slots}


def _frame_groups(frames: list[Frame], size: float) -> list[int]:
    """枠をまとまりに分ける（枠ごとのまとまりの番号）。すぐ下に続く同じ段の枠は、前の枠と同じまとまり。

    同じまとまりの後ろの枠が空いても、段落の下が空くだけで目立たない。ページ・段が変わる枠や、離れた枠は
    別のまとまりで、そこが空くと、原文を消した跡が空白として残る。
    """
    out: list[int] = []
    for i, fr in enumerate(frames):
        if i == 0:
            out.append(0)
            continue
        prev = frames[i - 1].rect
        r = fr.rect
        overlap = min(prev[2], r[2]) - max(prev[0], r[0])
        below = fr.page == frames[i - 1].page and -size <= r[1] - prev[3] <= size * 1.5
        same = below and overlap > min(prev[2] - prev[0], r[2] - r[0]) * 0.5
        out.append(out[-1] if same else out[-1] + 1)
    return out


def _leaves_blank(trial: _Trial, frames: list[Frame]) -> bool:
    """訳文の行が入らないまとまりに、2 行以上・8 字幅以上の大きさのものがあるか（目に見える空白になる）。

    次のページに 1 語だけ続く細い枠や、行の切れ端の枠は、空いても目立たないので数えない。
    """
    part = _frame_groups(frames, trial.size)
    used = {part[trial.slots[i][0]] for i in range(min(len(trial.lines), len(trial.slots)))}
    caps: dict[int, int] = {}
    width: dict[int, float] = {}
    for fi, _ in trial.slots:
        caps[part[fi]] = caps.get(part[fi], 0) + 1
        width[part[fi]] = max(width.get(part[fi], 0.0), frames[fi].rect[2] - frames[fi].rect[0])
    return any(g not in used and caps[g] >= 2 and width[g] >= trial.size * 8 for g in caps)


def _allocate(total: int, caps: list[int], later: bool = False) -> list[int]:
    """total 行を、各枠の行数 caps に比例して（どの枠にも 1 行以上、caps 以下で）振り分ける。

    later: 割り切れない分を、後ろの枠から先に足す（前の枠を広く使うと、後ろの枠が空くことがあるため）。
    """
    whole = sum(caps)
    shares = [total * c / whole for c in caps]
    alloc = [min(c, max(1, int(x))) for c, x in zip(caps, shares)]
    order = sorted(range(len(caps)), key=lambda i: (shares[i] - int(shares[i]), i if later else -i), reverse=True)
    while sum(alloc) < total:
        grown = False
        for i in order:
            if sum(alloc) < total and alloc[i] < caps[i]:
                alloc[i] += 1
                grown = True
        if not grown:
            break
    while sum(alloc) > total:
        i = max(range(len(caps)), key=lambda k: (alloc[k], -k if later else k))
        alloc[i] -= 1
    return alloc


def _place(
    trial: _Trial, frames: list[Frame], style: TextStyle
) -> tuple[list[PlacedGlyphs], list[tuple[int, Rect]], list[PlacedRun]]:
    size, pitch = trial.size, trial.pitch
    placed: list[PlacedGlyphs] = []
    placed_runs: list[PlacedRun] = []
    used: list[Rect] = []
    frame_line_index: dict[int, int] = {}
    frame_leading: dict[int, float] = {}  # 枠ごとの、それまでに広げた行間の合計
    indent = style.first_indent * (size / style.size) if style.size else 0.0
    for li, line in enumerate(trial.lines):
        if li >= len(trial.slots):
            break  # 収まらない行は描かない（fits=False として報告済み）
        fi, avail_pt = trial.slots[li]
        fr = frames[fi]
        k = frame_line_index.get(fi, 0)
        frame_line_index[fi] = k + 1
        if li < len(trial.leading):
            frame_leading[fi] = frame_leading.get(fi, 0.0) + trial.leading[li]
        top_pad = _top_pad(fr, style)
        baseline = fr.rect[1] + top_pad + ASCENT * size + k * pitch + frame_leading.get(fi, 0.0)
        x0 = fr.rect[0] + (indent if li == 0 else 0.0)

        natural_pt = line.natural * size
        gaps = len(line.atoms) - 1
        extra = avail_pt - natural_pt
        align = fr.style.align
        gap_add = 0.0
        if align == Align.JUSTIFY and not line.last and gaps > 0 and extra / gaps <= size * _MAX_JUSTIFY_GAP:
            gap_add = extra / gaps
        elif extra < 0 and gaps > 0:
            gap_add = extra / gaps  # 追い込み分を字間で吸収
        elif align == Align.CENTER:
            x0 += max(0.0, extra) / 2

        x = x0
        for ai, atom in enumerate(line.atoms):
            if ai:
                x += _autospace(line.atoms[ai - 1], atom) * size + gap_add
            atom_x = x
            if atom.run_id is not None:
                factor = (size / style.size if style.size else 1.0) * atom.scale
                placed_runs.append(PlacedRun(atom.run_id, fr.page, atom_x, baseline, factor))
            for g in atom.glyphs:
                gsize = size * g.size_ratio
                gx = atom_x + g.dx * size if g.dx is not None else x
                if atom.kind != AtomKind.SPACE:
                    placed.append(
                        PlacedGlyphs(
                            page=fr.page,
                            x=gx,
                            y=baseline - g.rise_ratio * size,
                            text=g.text,
                            role=g.role,
                            size=gsize,
                            color=style.color if g.color is None else g.color,
                            bold=g.bold,
                            run_id=atom.run_id,
                        )
                    )
                x = gx + g.unit_width * size
            x = max(x, atom_x + atom.unit_width * size)
        line_right = min(x, fr.rect[2])
        rect = (fr.rect[0], baseline - ASCENT * size, max(line_right, fr.rect[0]), baseline + DESCENT * size)
        if len(used) <= fi:
            used.extend([None] * (fi + 1 - len(used)))  # type: ignore[list-item]
        prev = used[fi]
        used[fi] = rect if prev is None else (min(prev[0], rect[0]), min(prev[1], rect[1]), max(prev[2], rect[2]), max(prev[3], rect[3]))
    return placed, [(frames[i].page, u) for i, u in enumerate(used) if u is not None], placed_runs


def _top_pad(frame: Frame, style: TextStyle) -> float:
    """原文の 1 行目の位置に合わせるための上余白（大きくなりすぎないよう制限）。"""
    if frame.first_baseline_offset is None:
        return 0.0
    pad = frame.first_baseline_offset - ASCENT * style.size
    return min(max(pad, 0.0), style.size * 0.3)
