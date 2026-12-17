"""文書全体の解析：抽出 → 判定 → セグメント化。"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable
from itertools import groupby

import pymupdf

from .classify import (
    DocumentClassifier,
    estimate_body_font,
    estimate_body_size,
    find_running_headers,
)
from .extract import TEXT_FLAGS, extract_blocks
from .fonts import (
    advance_widths,
    base_name,
    build_font_profile,
    find_text_fonts,
    font_profile,
    has_numbered_adv_fonts,
    is_math_font,
    text_fonts,
    widths_are_uniform,
)
from .models import (
    LINE_ART_CHAR,
    LINE_ART_FONT,
    BlockDecision,
    BlockKind,
    DocumentAnalysis,
    PageAnalysis,
    RestoreGlyph,
    SkipReason,
    Span,
    TextBlock,
    erase_rect,
    inflate,
    rect_area,
    rect_intersect,
    rect_union,
)
from .options import AnalysisOptions
from .scan import is_scanned
from .segment import bold_label_left, build_segments

ProgressFn = Callable[[int, int], None]
log = logging.getLogger(__name__)


def page_range(doc: pymupdf.Document, options: AnalysisOptions) -> range:
    last = doc.page_count - 1 if options.last_page is None else min(options.last_page, doc.page_count - 1)
    return range(max(0, options.first_page), last + 1)


def analyze_document(
    doc: pymupdf.Document,
    options: AnalysisOptions | None = None,
    progress: ProgressFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> DocumentAnalysis:
    options = options or AnalysisOptions()
    pages = page_range(doc, options)
    # 抽出と本文の推定は名前だけで判定する。進捗の通知の中などで別の文書を解析しているときも、その文書の判定を使わない
    with font_profile(None), text_fonts(_document_text_fonts(doc, pages)):
        return _analyze(doc, options, pages, progress, should_cancel)


def _document_text_fonts(doc: pymupdf.Document, pages: range) -> frozenset[str]:
    """名前が記号フォントと区別できない Elsevier のフォント（AdvP4DF60E など）のうち、本文を組んでいるもの。"""
    if not any(has_numbered_adv_fonts(f[3] for f in doc.get_page_fonts(pno)) for pno in pages):
        return frozenset()
    spans = (
        (s["font"], s["text"])
        for pno in pages
        for b in doc[pno].get_text("dict", flags=TEXT_FLAGS)["blocks"]
        for ln in b.get("lines", ())
        for s in ln["spans"]
    )
    return find_text_fonts(spans)


def _analyze(
    doc: pymupdf.Document,
    options: AnalysisOptions,
    pages: range,
    progress: ProgressFn | None,
    should_cancel: Callable[[], bool] | None,
) -> DocumentAnalysis:
    blocks = {pno: extract_blocks(doc[pno]) for pno in pages}
    all_blocks = [b for bl in blocks.values() for b in bl]
    body_size = estimate_body_size(all_blocks)
    body_font = estimate_body_font(all_blocks)
    # 抽出・本文の推定は名前だけで判定し、ブロックの判定からは、文書の中での使われ方による判定も加える
    # 判定の根拠は文書全体から取る（ページの範囲を指定して訳すときも、範囲の外の本文を見て、範囲だけで
    # 解析したときに本文を数式と判定しないようにする）。範囲の外のページは、そのときだけ読む
    # 範囲の外のページは一度だけ抽出し、フォントの判定と柱（繰り返す書名）の判定の根拠にする（範囲の外は訳さない）
    outside = {p: extract_blocks(doc[p]) for p in range(doc.page_count) if p not in pages}
    lines = [[(s.font, s.text) for s in ln.spans] for bl in (blocks, outside) for b in _flat(bl) for ln in b.lines]
    profile = build_font_profile(lines, body_font, uniform_widths=_uniform_widths_checker(doc, range(doc.page_count)))
    for name, reason in profile.reasons.items():
        log.debug("font %s: %s", name, reason)
    with font_profile(profile):
        return _classify(doc, options, pages, blocks, outside, body_size, body_font, progress, should_cancel)


def _flat(blocks_by_page: dict[int, list]) -> list:
    return [b for bl in blocks_by_page.values() for b in bl]


def _uniform_widths_checker(doc: pymupdf.Document, pages: range) -> Callable[[str], bool]:
    """フォント名を受け取り、その名前のフォント（すべての xref）の送り幅がすべて同じかを返す関数。

    送り幅は、等幅の候補になったフォントについてだけ、xref ごとに 1 回読む。読めないときは等幅としない。
    """
    xrefs: dict[str, set[tuple[int, str]]] = defaultdict(set)
    for pno in pages:
        for xref, _ext, ftype, basefont, *_ in doc.get_page_fonts(pno):
            xrefs[base_name(basefont)].add((xref, ftype))

    def check(name: str) -> bool:
        # スパンのフォント名が BaseFont の先頭だけのことがある（"UnlistedTerminal" と "UnlistedTerminal Regular"）。
        # その名前で始まるものが複数あれば、すべての送り幅が揃っているときだけ等幅とする
        found = xrefs.get(name) or {
            x for key, xs in xrefs.items() if key.replace(" ", "").startswith(name.replace(" ", "")) for x in xs
        }
        return bool(found) and all(_widths_are_uniform(doc, xref, ftype) for xref, ftype in found)

    return check


def _widths_are_uniform(doc: pymupdf.Document, xref: int, ftype: str) -> bool:
    try:
        cid = ftype == "Type0"
        if cid:
            m = re.search(r"(\d+) 0 R", doc.xref_get_key(xref, "DescendantFonts")[1])
            if not m:
                return False
            xref = int(m.group(1))
        kind, value = doc.xref_get_key(xref, "W" if cid else "Widths")
        if kind == "xref":
            value = doc.xref_object(int(value.split()[0]))
        elif kind != "array":
            return False
        default_width = None
        if cid:
            dw_kind, dw = doc.xref_get_key(xref, "DW")
            default_width = float(dw) if dw_kind in ("int", "float") else None
        return widths_are_uniform(advance_widths(value.encode(), cid), default_width)
    except (RuntimeError, ValueError):
        return False


def _classify(
    doc: pymupdf.Document,
    options: AnalysisOptions,
    pages: range,
    blocks: dict[int, list],
    outside: dict[int, list],
    body_size: float,
    body_font: str,
    progress: ProgressFn | None,
    should_cancel: Callable[[], bool] | None,
) -> DocumentAnalysis:
    classifier = DocumentClassifier(options, body_size, body_font)
    classifier.running_headers = find_running_headers(blocks, outside)
    analyses: list[PageAnalysis] = []
    for i, pno in enumerate(pages):
        if should_cancel and should_cancel():
            raise InterruptedError
        analyses.append(classifier.analyze_page(doc[pno], blocks[pno]))
        if progress:
            progress(i + 1, len(pages))
    for pa in analyses:
        pa.scanned = is_scanned(doc[pa.page])
        if pa.scanned:
            protect_scanned_equations(pa, body_size)
        split_footnotes(pa)
        split_label_rows(pa)
        drop_duplicate_layers(pa)
        mark_figure_and_table_text(pa, doc[pa.page])
        guard_overlaps(pa, doc[pa.page])
        attach_line_art(pa, doc[pa.page])
    segments = build_segments(
        [(pa.width, pa.decisions) for pa in analyses],
        merge=options.merge_split_paragraphs,
        body_font=body_font,
    )
    return DocumentAnalysis(pages=analyses, segments=segments, body_size=body_size)


_OCR_PROSE = re.compile(
    r"\b(?:eqs?|figs?|tables?|equations?|is|are|and|the|where|for|with|by|from|in|of|to|has|have|one|we|it|this|that)\b|\+\+",
    re.I,
)
_OCR_NUMBER = re.compile(r"\(\s*\d{1,3}(?:\.\d{1,3})?[a-z]?\s*\)\s*$")
_OCR_OPERATOR = re.compile(r"[=≈∼^∑√∂∫]|\+|_{2,}")


def protect_scanned_equations(pa: PageAnalysis, size: float) -> None:
    """本文と同じフォントで OCR された独立数式を、前後の本文から切り離す。

    式番号の直前の広い空白や演算子を目印にする。分数や行列では、式番号・分子・分母などが
    それぞれ別の行になるので、式の近くにある短い記号や変数の断片も元の画像のまま残す。
    """
    lines = [ln for d in pa.decisions for ln in d.block.lines if abs(ln.direction[1]) < 1e-3]
    equations = []
    fragments = []
    for ln in lines:
        text = ln.text.strip()
        if _OCR_PROSE.search(text):
            continue
        number = _OCR_NUMBER.search(text)
        wide = any(not s.text.strip() and s.bbox[2] - s.bbox[0] > size * 2 for s in ln.spans)
        words = re.findall(r"[A-Za-z]{3,}", text)
        words = [w for w in words if w.lower() not in {"sin", "cos", "tan", "log", "exp"}]
        if (number and wide) or (len(words) <= 1 and (_OCR_OPERATOR.search(text) or number)):
            equations.append(ln)
        elif len(words) <= 2 and all(len(w) <= 4 or w.isupper() or re.fullmatch(r"[a-z]{1,2}d[a-z]{1,2}", w) for w in words):
            if len(text) > 3 and all(len(w) >= 3 and w.isalpha() and not w.startswith("d") for w in text.split()):
                continue  # 通常の語だけからなる短い行（見出しなど）は残す
            fragments.append(ln)
    if not equations:
        return
    protected = {id(ln) for ln in equations}
    for ln in fragments:
        x0, y0, x1, y1 = ln.bbox
        for eq in equations:
            a, b, c, d = eq.bbox
            # 番号だけが右端に置かれる場合は、同じ段の左端までが候補。
            if x1 < pa.width / 2 < a:
                continue
            if max(y0 - d, b - y1) <= 3 * size and x0 <= c + 2 * size and a <= x1 + 22 * size:
                protected.add(id(ln))
                break

    def starts(dec: BlockDecision) -> list[int]:
        if not dec.translate:
            return [0]
        flags = [id(ln) in protected for ln in dec.block.lines]
        return [0] + [i for i in range(1, len(flags)) if flags[i] != flags[i - 1]]

    _split_blocks(pa, starts)
    for dec in pa.decisions:
        if dec.translate and id(dec.block.lines[0]) in protected:
            dec.skip = SkipReason.MATH


# 脚注の番号（上付きの数字・記号）。"1" "12" "*" "†" "‡" "§" "¶" "a"
_FOOTNOTE_MARK = re.compile(r"^(\d{1,3}|[*†‡§¶‖#]{1,3}|[a-z])$")


def split_footnotes(pa: PageAnalysis) -> None:
    """1 つのブロックにまとめて抽出された複数の脚注を、行頭の番号ごとに別のブロックに分ける。

    行頭の番号は、続く字より小さい（上付きの）数字・記号の 1 スパン。2 行目以降にそれがあれば、その行から新しい
    脚注とする。脚注は段落の結合の対象外なので、分けたまま別の段落として訳す。
    """
    def starts(d: BlockDecision) -> list[int]:
        if d.kind != BlockKind.FOOTNOTE:
            return []
        return [0] + [i for i, ln in enumerate(d.block.lines) if i and _starts_with_footnote_mark(ln)]

    _split_blocks(pa, starts)


def split_label_rows(pa: PageAnalysis) -> None:
    """どの行も、太字の短いラベル（"JFT 1:" "JFT 2:" …）で同じ位置から始まるブロックを、行ごとの段落に分ける。

    枠で囲んだ表の行が 1 つのブロックに抽出されると、行がつながって 1 つの訳になり、行頭が揃わず枠からはみ出す。
    段落の途中の行が太字のラベルで始まることはない（折り返しの行はラベルで始まらない）ので、すべての行がラベルで
    始まるときだけ分ける。
    """

    def starts(d: BlockDecision) -> list[int]:
        lines = d.block.lines
        if not d.translate or d.kind != BlockKind.BODY or len(lines) < 2:
            return []
        lefts = [bold_label_left(ln) for ln in lines]
        if any(x is None for x in lefts) or max(lefts) - min(lefts) > 1.0:
            return []
        return list(range(len(lines)))

    _split_blocks(pa, starts)


def _split_blocks(pa: PageAnalysis, starts: Callable[[BlockDecision], list[int]]) -> None:
    """starts が返す行の位置（先頭の 0 を含む）で、ブロックを別のブロック（同じ種類・判定）に分ける。"""
    out: list[BlockDecision] = []
    next_index = max((d.block.index for d in pa.decisions), default=-1) + 1
    for d in pa.decisions:
        out.append(d)
        at = starts(d) if len(d.block.lines) >= 2 else []
        if len(at) < 2:
            continue
        groups = [d.block.lines[a:b] for a, b in zip(at, at[1:] + [len(d.block.lines)])]
        d.block.lines = groups[0]
        d.block.bbox = _bbox_of_lines(groups[0])
        for lines in groups[1:]:
            block = TextBlock(page=d.block.page, index=next_index, bbox=_bbox_of_lines(lines), lines=lines)
            next_index += 1
            out.append(BlockDecision(block=block, kind=d.kind, skip=d.skip))
    pa.decisions = out


def _starts_with_footnote_mark(line) -> bool:
    spans = [s for s in line.spans if s.text.strip()]
    if len(spans) < 2 or not _FOOTNOTE_MARK.match(spans[0].text.strip()):
        return False
    return spans[0].size <= spans[1].size * 0.8


def _bbox_of_lines(lines: list) -> tuple[float, float, float, float]:
    return (
        min(ln.bbox[0] for ln in lines),
        min(ln.bbox[1] for ln in lines),
        max(ln.bbox[2] for ln in lines),
        max(ln.bbox[3] for ln in lines),
    )


_FRAGMENT_REASONS = (SkipReason.MATH, SkipReason.NO_WORDS, SkipReason.NUMERIC)


def drop_duplicate_layers(pa: PageAnalysis) -> None:
    """同じ位置に重ねた文字の層（スキャンに二重に付けた OCR テキストなど）は、最初の 1 つだけ訳す。

    重なった層の文字は、最初の段落を消すときに一緒に消える。
    """
    kept: list = []
    for d in list(pa.decisions):
        if d.translate and any(k.translate and _same_place(d.block.bbox, k.block.bbox) for k in kept):
            pa.decisions.remove(d)
        else:
            kept.append(d)


def _same_place(a, b) -> bool:
    return rect_area(rect_intersect(a, b)) >= max(rect_area(a), rect_area(b)) * 0.8


def guard_overlaps(pa: PageAnalysis, page: pymupdf.Page | None = None) -> None:
    """消す範囲が翻訳対象外の文字に重なる段落を処理する（図表・数式を守ることを優先する）。

    - 重なりは文字の並び（スパン）単位で判定する（独立数式の外枠は分数などで縦に大きく広がるため）
    - 重なる相手が 1〜3 文字の小さな数式の断片なら、段落に取り込んで訳文と一緒に動かす
    - 重なりが字形の枠だけで、実際の字形（大きな Σ や括弧の上半分など）が段落の外にあるなら、訳したうえで
      消去に巻き込まれる字形を pa.restore に記録する（描画時に原文から切り抜いて戻す）。page が必要
    - それ以外の重なりがある段落は訳さない
    1 つを訳さないことにすると、その段落が新たに他の段落の障害になり得るため、変化が無くなるまで繰り返す。
    """
    ink = _InkFinder(page)
    changed = True
    while changed:
        changed = False
        kept = [d for d in pa.decisions if not d.translate]
        for d in pa.decisions:
            if not d.translate:
                continue
            # 描画時と同じく、重なる行はスパン単位で消すので、判定もスパン単位で行う
            rects = [erase_rect(s.bbox) for s in d.block.spans if s.text.strip()]
            hits = [k for k in kept if _overlaps(rects, k)]
            if not hits:
                continue
            # 字形の枠だけが重なる（実際の字形は段落の外にある）相手は、取り込まずにその場に残し、消えたら戻す。
            # これを許すのは文章の段落だけ（数式の断片を本文と取り違えたブロックは、従来どおり訳さない）
            prose = _prose(d)
            clear = [
                k for k in hits
                if prose and not _is_paragraph_tail(k, d) and ink.clear(_hit_spans(rects, k), d.block.bbox, rects)
            ]
            merge = [k for k in hits if k not in clear and (_is_fragment(k) or _is_paragraph_tail(k, d))]
            others = [k for k in hits if k not in clear and k not in merge]
            if others:
                d.skip = SkipReason.OVERLAP
                changed = True
                break
            if merge:
                for k in merge:
                    d.block.lines.extend(k.block.lines)
                    d.block.lines.sort(key=lambda ln: (round(ln.baseline, 1), ln.bbox[0]))
                    d.block.bbox = rect_union(d.block.bbox, k.block.bbox)
                    pa.decisions.remove(k)
                changed = True
                break
    # 訳すことにした段落の消去に巻き込まれる字形を記録する
    pa.restore = []
    kept = [d for d in pa.decisions if not d.translate]
    for d in pa.decisions:
        if not d.translate:
            continue
        rects = [erase_rect(s.bbox) for s in d.block.spans if s.text.strip()]
        for k in kept:
            for s in _hit_spans(rects, k):
                for ch, box, origin in ink.glyphs(s):
                    pa.restore.append(
                        RestoreGlyph(ink=box, span=s.bbox, block_index=d.block.index, text=ch, origin=origin)
                    )


# ---- 図・表の中の文字（本文として訳さない） ---------------------------------------------

_TABLE_CAPTION = re.compile(r"^\s*table\s*([A-Z]?\d+|[ivxlc]+)", re.IGNORECASE)


def mark_figure_and_table_text(pa: PageAnalysis, page: pymupdf.Page) -> None:
    """図・表として検出されなかった図表の中の文字を、訳さないことにする（訳す側に変えることはしない）。

    - 語と語の間に長い矢印・線が引かれた 1 行（"measurand ──→ measurement(s)" のような図の中のラベル）
    - グラフの下端の目盛り線と位置が揃う数値の行と、その直下にまとまった軸名
    - "TABLE x" の見出しのすぐ下の横線と、同じ幅の下の横線に挟まれた、表の行（罫線の少ない表）
    - 表のすぐ上下に切り離された、表と同じ左端・同じ列の位置を持つ 1 行（表の最後の行など）
    """
    try:
        drawings = page.get_cdrawings()
    except Exception:
        return
    rules = [_hrule(d) for d in drawings]
    rules = [r for r in rules if r is not None]
    _mark_diagram_lines(pa, drawings)
    _mark_plot_axes(pa, page, drawings)
    _mark_ruled_tables(pa, rules)
    _join_table_rows(pa)


def _hrule(d: dict) -> tuple[float, float, float] | None:
    """横線なら (左端, 右端, 高さの位置)。線（太さのある直線）と、細い塗りの四角を横線とみなす。

    細い四角を塗りと線の両方で描く（type "fs"）文書もある（AAS の論文の表の罫線）ので、塗りの四角と同じに扱う。
    """
    x0, y0, x1, y1 = d["rect"]
    if x1 - x0 < 20:
        return None
    kind = d.get("type")
    if kind == "s" and y1 - y0 < 0.5 or kind in ("f", "fs") and y1 - y0 < 1.5:
        return (x0, x1, (y0 + y1) / 2)
    return None


def _mark_diagram_lines(pa: PageAnalysis, drawings: list[dict]) -> None:
    for d in pa.decisions:
        if not d.translate or len(d.block.lines) != 1:
            continue
        ln = d.block.lines[0]
        spans = [s for s in ln.spans if s.text.strip()]
        size = max((s.size for s in spans), default=10.0)
        top, bottom, base = ln.bbox[1], ln.bbox[3], ln.baseline
        # 短いラベルの並びで、文として終わっていない（"measurand → measurement(s)"）
        labels = not ln.text.rstrip().endswith((".", "?", "!")) and all(len(s.text.split()) <= 5 for s in spans)
        for a, b in zip(spans, spans[1:]):
            g0, g1 = a.bbox[2] - 1, b.bbox[0] + 1
            if g1 - g0 < size * 2:
                continue
            for dr in drawings:
                x0, y0, x1, y1 = dr["rect"]
                if not (g0 <= x0 and x1 <= g1 and x1 - x0 >= size * 2 and top <= y0 and y1 <= bottom):
                    continue
                # ベースライン付近の線は、穴埋めの空欄や記入欄の下線（"is ______ degrees" "Name: ______"）
                if abs((y0 + y1) / 2 - base) < size * 0.2:
                    continue
                if _arrow_like(dr) or labels:
                    d.skip = SkipReason.FIGURE
                    break
            if d.skip is not None:
                break


def _arrow_like(dr: dict) -> bool:
    """矢印らしい図形（軸と矢じりを 1 つの塗りの図形で描いたもの: 多角形で、細い線より太い）。"""
    x0, y0, x1, y1 = dr["rect"]
    kinds = {item[0] for item in dr.get("items", ())}
    return "f" in (dr.get("type") or "") and "l" in kinds and y1 - y0 >= 1.5


_TICK_NUMBER = re.compile(r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)")


def _mark_plot_axes(pa: PageAnalysis, page: pymupdf.Page, drawings: list[dict]) -> None:
    if not pa.figure_rects:
        return
    # 図の下端と接する短い縦線を、目盛り線の候補にする。
    strokes = []
    for dr in drawings:
        x0, y0, x1, y1 = dr["rect"]
        if dr["type"] == "s" and x1 - x0 <= 0.5 and 0.5 <= y1 - y0 <= 8:
            strokes.append(((x0 + x1) / 2, y0, y1))
    ink = _InkFinder(page)
    for d in pa.decisions:
        if not d.translate or d.kind not in (BlockKind.BODY, BlockKind.HEADING) or len(d.block.lines) != 2:
            continue
        numbers, title = d.block.lines
        spans = [s for s in numbers.spans if s.text.strip()]
        if not spans or not all(_TICK_NUMBER.fullmatch(word) for s in spans for word in s.text.split()):
            continue
        size = max(s.size for s in spans)
        label = title.text.strip()
        if (
            not 1 <= len(label.split()) <= 5
            or label.endswith((".", ":", "?", "!"))
            or not 0 < title.baseline - numbers.baseline <= size * 1.5
        ):
            continue
        for left, _, right, bottom in pa.figure_rects:
            if (
                not -1 <= numbers.bbox[1] - bottom <= size * 0.6
                or numbers.bbox[0] < left - size * 1.5
                or numbers.bbox[2] > right + size * 1.5
                or title.bbox[0] < left - size / 2
                or title.bbox[2] > right + size / 2
                or abs((title.bbox[0] + title.bbox[2] - left - right) / 2) > size
            ):
                continue
            ticks = {x for x, y0, y1 in strokes if left - 1 <= x <= right + 1 and y0 - 0.5 <= bottom <= y1 + 0.5}
            if len(ticks) >= 3 and _matches_plot_ticks(spans, ticks, ink):
                d.skip = SkipReason.FIGURE
                break


def _matches_plot_ticks(spans: list[Span], ticks: set[float], ink: _InkFinder) -> bool:
    def nearest(x: float) -> float:
        return min(ticks, key=lambda tick: abs(tick - x))

    matched = set()
    for span in spans:
        center = (span.bbox[0] + span.bbox[2]) / 2
        tick = nearest(center)
        if _TICK_NUMBER.fullmatch(span.text.strip()) and abs(tick - center) <= 1:
            matches = {tick}
        else:
            # 間隔が狭いと複数の値が同じスパンにまとまり、値の間の空白も失われる。
            # 個々の字形を最寄りの目盛りに割り当て、数値と目盛りの対応を確認する。
            glyphs = sorted(ink.glyphs(span), key=lambda g: g[1][0])
            matches = set()
            for tick, glyph_group in groupby(glyphs, key=lambda g: nearest((g[1][0] + g[1][2]) / 2)):
                group = list(glyph_group)
                value = "".join(g[0] for g in group)
                center = (group[0][1][0] + group[-1][1][2]) / 2
                if not _TICK_NUMBER.fullmatch(value) or abs(tick - center) > 1:
                    return False
                matches.add(tick)
            if len(matches) < 2:
                return False
        if matched & matches:
            return False
        matched.update(matches)
    return len(matched) >= 3


def _mark_ruled_tables(pa: PageAnalysis, rules: list[tuple[float, float, float]]) -> None:
    for cap in pa.decisions:
        if not _TABLE_CAPTION.match(cap.block.text):
            continue
        cb = cap.block.bbox
        size = max((s.size for s in cap.block.spans), default=10.0)
        # 見出し（と、そのすぐ下の表題の行）の下、数行以内にある横線を表の上端とする
        tops = sorted((r for r in rules if cb[3] - 1 <= r[2] <= cb[3] + size * 4), key=lambda r: r[2])
        if not tops:
            continue
        x0, x1, top = tops[0]
        same = sorted((r for r in rules if r[2] > top + size and abs(r[0] - x0) < 1.5 and abs(r[1] - x1) < 1.5), key=lambda r: r[2])
        if not same:
            continue
        # 下端は、上端の次の同じ幅の線。その上が見出しの 1 行だけなら（見出しの下の線）、その次の線
        bottom = same[0][2]
        above = [d for d in pa.decisions if top < d.block.bbox[1] and d.block.bbox[3] <= bottom + size * 0.5]
        if len(same) >= 2 and len({round(d.block.lines[0].baseline) for d in above if d.block.lines}) <= 1:
            bottom = same[1][2]
        # 横線の間にあるブロック。文章の段落（4 行以上、または文が続くもの）が 1 つでもあれば表とみなさない
        inside = [
            d for d in pa.decisions
            if d is not cap and x0 - 2 <= d.block.bbox[0] and d.block.bbox[2] <= x1 + 2
            and top - size * 0.5 <= d.block.bbox[1] and d.block.bbox[3] <= bottom + size * 0.5
        ]
        if not inside or any(len(d.block.lines) > 3 for d in inside):
            continue
        # 訳すと列がつながって崩れる、複数の列を 1 行にまとめたブロックだけを訳さない（1 つのセルは従来どおり訳す）。
        # 列の間が狭い行も、他の行で分かった列の位置から始まる部分があれば、複数の列をまとめた行とみなす
        columns = {x for d in inside for x in _column_starts(d.block)}
        for d in inside:
            if d.translate and (_spans_columns(d.block) or _starts_at_column(d.block, columns)):
                d.skip = SkipReason.TABLE


def _column_starts(block) -> list[float]:
    """列の間ほどの大きな空き（字の 1.5 倍以上）の後に始まる部分の左端。"""
    starts = []
    for ln in block.lines:
        spans = [s for s in ln.spans if s.text.strip()]
        size = max((s.size for s in spans), default=10.0)
        starts += [b.bbox[0] for a, b in zip(spans, spans[1:]) if b.bbox[0] - a.bbox[2] > size * 1.5]
    return starts


def _spans_columns(block) -> bool:
    return bool(_column_starts(block))


def _starts_at_column(block, columns: set[float]) -> bool:
    """行の途中に、表の列の位置（columns）から始まる部分があるか。"""
    for ln in block.lines:
        spans = [s for s in ln.spans if s.text.strip()]
        for a, b in zip(spans, spans[1:]):
            if b.bbox[0] - a.bbox[2] > 0.5 and any(abs(b.bbox[0] - c) <= 2 for c in columns):
                return True
    return False


def _join_table_rows(pa: PageAnalysis) -> None:
    tables = [d for d in pa.decisions if d.skip == SkipReason.TABLE and len(d.block.lines) >= 2]
    for d in pa.decisions:
        if not d.translate or len(d.block.lines) != 1:
            continue
        ln = d.block.lines[0]
        spans = [s for s in ln.spans if s.text.strip()]
        size = max((s.size for s in spans), default=10.0)
        starts = [s.bbox[0] for a, s in zip(spans, spans[1:]) if s.bbox[0] - a.bbox[2] > size * 1.5]
        if not starts:
            continue
        for t in tables:
            tb = t.block.bbox
            touching = -size <= d.block.bbox[1] - tb[3] <= size or -size <= tb[1] - d.block.bbox[3] <= size
            if not touching or abs(d.block.bbox[0] - tb[0]) > 2:
                continue
            # 表の行の、列の間の空きの後の位置（2 列目以降の始まり）と揃っているか
            cols = set(_column_starts(t.block))
            if all(any(abs(x - c) <= 2 for c in cols) for x in starts):
                d.skip = SkipReason.TABLE
                break


def attach_line_art(pa: PageAnalysis, page: pymupdf.Page) -> None:
    """訳す段落の行で、語と語の間の空きに描かれた小さなベクター図形を、仮のスパンとして行に加える。

    元の組版で記号の代わりに描かれた図形（黒い四角・線で描いた記号など）は、訳文に置き換えると元の位置に残って
    訳文と重なる。段落中の数式と同じく保護要素として扱い、訳文の中の位置へ原文の見た目のまま移す。
    図・表・罫線を巻き込まないよう、行の高さに収まり、語の間の空きの内側にある、小さな図形だけを対象にする。
    """
    lines = [ln for d in pa.decisions if d.translate for ln in d.block.lines]
    if not lines:
        return
    try:
        drawings = page.get_cdrawings()  # get_drawings より速い（範囲と線の太さだけを使う）
    except Exception:
        return
    inks = [_ink_rect(d) for d in drawings]
    blocked = list(pa.figure_rects) + list(pa.table_rects)
    for ln in lines:
        spans = [s for s in ln.spans if s.text.strip()]
        if len(spans) < 2:
            continue
        size = max(s.size for s in spans)
        height = ln.bbox[3] - ln.bbox[1]
        added = []
        for a, b in zip(spans, spans[1:]):
            g0, g1 = a.bbox[2] - 0.5, b.bbox[0] + 0.5
            if g1 - g0 < 1:
                continue
            # 数式の中（数式フォントや斜体の変数名の間。下線で描いた "sky_trans_ν" の "_" など）の図形は、
            # 数式と一緒に 1 つの保護要素として移す既存の処理に任せる（ここで分けると数式が途切れる）
            if any(is_math_font(s.font) or s.is_italic for s in (a, b)):
                continue
            found = [
                r for r in inks
                if g0 <= r[0] and r[2] <= g1
                and ln.bbox[1] - 1 <= r[1] and r[3] <= ln.bbox[3] + 1
                and r[2] - r[0] <= size * 4 and r[3] - r[1] <= height
            ]
            if not found or len(found) > 4:
                continue
            box = (min(r[0] for r in found), min(r[1] for r in found), max(r[2] for r in found), max(r[3] for r in found))
            if any(rect_area(rect_intersect(inflate(box, 1), f)) > 0 for f in blocked):
                continue
            added.append(Span(LINE_ART_CHAR, LINE_ART_FONT, size, 0, 0, box, (box[0], ln.baseline)))
        if added:
            ln.spans = sorted([*ln.spans, *added], key=lambda s: s.bbox[0])


def _ink_rect(d: dict) -> tuple[float, float, float, float]:
    """図形の描かれる範囲（線は太さの分だけ広げる）。"""
    x0, y0, x1, y1 = d["rect"]
    w = (d.get("width") or 0.0) / 2 if d.get("color") is not None else 0.0
    return (x0 - w, y0 - w, x1 + w, y1 + w)


_PROSE_WORD = re.compile(r"[A-Za-z]{3,}")


def _prose(d) -> bool:
    """文章の段落らしいか（3 文字以上の英単語が 6 語以上）。"""
    return len(_PROSE_WORD.findall(d.block.text)) >= 6


def _overlaps(rects: list, other) -> bool:
    return bool(_hit_spans(rects, other))


def _hit_spans(rects: list, other) -> list:
    hits = []
    for s in other.block.spans:
        if not s.text.strip():
            continue
        sb = inflate(s.bbox, -0.5)
        if any(rect_area(rect_intersect(r, sb)) > 0.5 for r in rects):
            hits.append(s)
    return hits


class _InkFinder:
    """スパンの実際の字形の範囲（フォントの枠ではなく、字の輪郭から求めた範囲）を調べる。"""

    def __init__(self, page: pymupdf.Page | None):
        self.page = page
        self._cache: dict = {}

    def glyphs(self, span) -> list[tuple[str, tuple[float, float, float, float], tuple[float, float]]]:
        """スパンの字形ごとの (文字, 実際の範囲, 原点)。調べられなければ空。"""
        if self.page is None:
            return []
        key = (span.bbox, span.text)
        if key not in self._cache:
            self._cache[key] = self._find(span)
        return self._cache[key]

    def of(self, span) -> tuple[float, float, float, float] | None:
        boxes = [box for _, box, _ in self.glyphs(span)]
        if not boxes:
            return None
        return (min(r[0] for r in boxes), min(r[1] for r in boxes), max(r[2] for r in boxes), max(r[3] for r in boxes))

    def _find(self, span):
        try:
            clip = pymupdf.Rect(inflate(span.bbox, 1.0))
            data = self.page.get_text("rawdict", flags=TEXT_FLAGS | pymupdf.TEXT_ACCURATE_BBOXES, clip=clip)
        except Exception:
            return []
        want = {c for c in span.text if not c.isspace()}
        zone = inflate(span.bbox, 0.5)
        found = []
        for b in data.get("blocks", ()):
            for ln in b.get("lines", ()):
                for s in ln["spans"]:
                    for c in s.get("chars", ()):
                        x, y = c["origin"]
                        if c["c"] in want and zone[0] <= x <= zone[2] and zone[1] <= y <= zone[3]:
                            found.append((c["c"], tuple(c["bbox"]), (x, y)))
        # 1 文字でも範囲を測れない（幅や高さが 0 の Type3 フォントの字など）、または見つからない字があれば、
        # 一部の字だけで「重ならない」と判定しないよう、スパン全体を測れないものとする
        if len(found) != sum(1 for c in span.text if not c.isspace()):
            return []
        if any(r[2] <= r[0] or r[3] <= r[1] for _, r, _ in found):
            return []
        return found

    def clear(self, spans: list, para: tuple, erase: list) -> bool:
        """spans の実際の字形が、段落の範囲にも消す範囲にも重ならないか（字形の枠だけが重なっているか）。"""
        if not spans:
            return False
        zone = inflate(para, 0.5)
        for s in spans:
            box = self.of(s)
            if box is None or rect_area(rect_intersect(box, zone)) > 0:
                return False
            if any(rect_area(rect_intersect(box, r)) > 0 for r in erase):
                return False
        return True


def _is_paragraph_tail(k, para) -> bool:
    """段落から切り離された、上付き・下付きの数値を含む段落の最後の行（例: "18.64 (Orton 1992)."）。

    段落のすぐ下（または重なる位置）にあって段の幅に収まる、数値・数式中心の短い 1 行は段落の一部とみなす。
    等号を含んで中央に置かれた行は独立した数式の可能性が高いので取り込まない。
    """
    if k.skip not in _FRAGMENT_REASONS or len(k.block.lines) != 1 or k.block.char_count > 40:
        return False
    kb, pb = k.block.bbox, para.block.bbox
    size = max((s.size for s in para.block.spans), default=10.0)
    within = kb[0] >= pb[0] - 2 and kb[2] <= pb[2] + 2
    below = pb[3] - size <= kb[1] <= pb[3] + size * 0.8
    text = k.block.text
    centered = abs((kb[0] + kb[2]) / 2 - (pb[0] + pb[2]) / 2) < size and kb[0] - pb[0] > size * 2
    display_math = ("=" in text or "≈" in text) and centered
    return within and below and not display_math


def _is_fragment(d) -> bool:
    return d.skip in _FRAGMENT_REASONS and len(d.block.lines) == 1 and d.block.char_count <= 3
