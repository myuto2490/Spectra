"""原文テキストの除去と訳文の描画。

除去は redaction で「文字だけ」を対象にし、画像とベクター描画には触れない。
翻訳対象外のブロックは一切変更しない。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

import pymupdf

from .extract import TEXT_FLAGS
from .fontbook import FontBook, FontRole
from .layout import Frame, LayoutResult, PlacedGlyphs, PlacedRun, layout
from .markup import parse, to_plain
from .models import (
    DocumentAnalysis,
    InlineRun,
    PageAnalysis,
    Rect,
    Region,
    RestoreGlyph,
    Segment,
    erase_rect,
    inflate,
    rect_area,
    rect_intersect,
    rect_union,
)
from .options import RenderOptions
from .redact import apply_redactions, erase_text, stub_forms
from .scan import cover, cover_rect, image_dpi, is_scanned, paper_color
from .textnorm import normalize_translation

log = logging.getLogger(__name__)

SHRINK_WARNING = 0.7  # これ未満に縮小した段落は報告する


@dataclass
class SegmentReport:
    segment_id: str
    page: int
    scale: float
    fits: bool


@dataclass
class RenderReport:
    segments: list[SegmentReport] = field(default_factory=list)
    # 訳文が収まらない・他の訳文と重なるため、原文のまま残した段落
    kept_original: list[SegmentReport] = field(default_factory=list)
    # 消去に巻き込まれた翻訳対象外の記号を、原文から戻せなかったページ（0 始まり）
    restore_failed: list[int] = field(default_factory=list)
    # ページ（0 始まり）ごとの、描いた訳文の範囲 (段落, 枠の番号, 範囲, 1 行の高さ)。レイアウト検査で重なりを調べる
    drawn: dict[int, list[tuple[str, int, Rect, float]]] = field(default_factory=lambda: defaultdict(list))

    @property
    def shrunk(self) -> list[SegmentReport]:
        return [s for s in self.segments if s.scale < SHRINK_WARNING or not s.fits]


def _color(rgb: int) -> tuple[float, float, float]:
    return ((rgb >> 16 & 255) / 255, (rgb >> 8 & 255) / 255, (rgb & 255) / 255)


def _used_text(segments: list[Segment]) -> str:
    chars: set[str] = set()
    for seg in segments:
        chars.update(seg.translated or "")
        for run in seg.runs.values():
            chars.update(run.text)
    return "".join(sorted(chars))


def _unchanged(seg: Segment) -> bool:
    """訳文が原文と同じ（固有名詞だけの見出しなど）。描き直さずに原文を残す。"""
    return to_plain(normalize_translation(seg.translated or "")).split() == to_plain(seg.source).split()


def _rendered(segments: list[Segment]) -> list[Segment]:
    return [s for s in segments if s.translated and not _unchanged(s)]


def _overlapping(layouts: list[tuple[Segment, LayoutResult]]) -> set[str]:
    """描いた訳文の行の範囲が、別の枠（他の段落、または同じ段落の別の枠）の行と重なる段落。"""
    boxes: dict[int, list[tuple[str, int, Rect]]] = defaultdict(list)
    result_of = {seg.id: result for seg, result in layouts}
    for seg, result in layouts:
        for i, (pno, rect) in enumerate(result.used):
            boxes[pno].append((seg.id, i, rect))
    out: set[str] = set()
    for items in boxes.values():
        items.sort(key=lambda t: t[2][1])
        for k, (sid, fi, a) in enumerate(items):
            for sid2, fi2, b in items[k + 1 :]:
                if b[1] >= a[3]:
                    break
                if (sid, fi) == (sid2, fi2):
                    continue
                w = min(a[2], b[2]) - max(a[0], b[0])
                h = min(a[3], b[3]) - max(a[1], b[1])
                # 行の範囲は字面より上下に広いので、上下に並ぶ段落の行が少し接するのは重なりとしない。
                # 1 行の高さの 3 割以上重なるものだけを数える
                line = min(result_of[sid].line_height, result_of[sid2].line_height)
                if w > 1.0 and h > line * 0.3:
                    out.update((sid, sid2))
    return out


def _same_rect(a: Rect, b: Rect, tol: float = 0.3) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _restore_box(glyph: RestoreGlyph) -> Rect:
    """戻す字形の切り抜き範囲。字の輪郭から求めた範囲はぎりぎりなので、にじみの分だけ少し広げる
    （縦に積んだ大きな括弧の部品の継ぎ目が欠けないように）。"""
    return inflate(glyph.ink, 0.5)


def _run_target(run: InlineRun, pr: PlacedRun, box: Rect | None = None) -> Rect:
    """段落中の数式（の box の範囲。省略時は文字の範囲）を移した先の範囲。"""
    x0, y0, x1, y1 = box or run.bbox  # type: ignore[misc]
    ox, oy = run.origin  # type: ignore[misc]
    f = pr.factor
    return (pr.x + (x0 - ox) * f, pr.baseline + (y0 - oy) * f, pr.x + (x1 - ox) * f, pr.baseline + (y1 - oy) * f)


def _complement(page: Rect, keep: list[Rect]) -> list[Rect]:
    """page から keep の矩形群を除いた領域を、重ならない矩形の集まりで返す。"""
    ys = sorted({page[1], page[3], *[min(max(k[1], page[1]), page[3]) for k in keep], *[min(max(k[3], page[1]), page[3]) for k in keep]})
    out: list[Rect] = []
    for ya, yb in zip(ys, ys[1:]):
        if yb - ya <= 0:
            continue
        spans = sorted((k[0], k[2]) for k in keep if k[1] < yb and k[3] > ya)
        x = page[0]
        for a, b in spans:
            if a > x:
                out.append((x, ya, a, yb))
            x = max(x, b)
        if x < page[2]:
            out.append((x, ya, page[2], yb))
    return out


def _merge_rects(rects: list[Rect], gap: float = 2.0) -> list[Rect]:
    """同じ行で隣り合う範囲を 1 つにまとめる（消去の指定が多いと処理が非常に遅くなるため）。"""
    rows: dict[tuple[int, int], list[Rect]] = defaultdict(list)
    for r in rects:
        rows[(round(r[1] * 2), round(r[3] * 2))].append(r)
    merged: list[Rect] = []
    for row in rows.values():
        row.sort(key=lambda r: r[0])
        cur = row[0]
        for r in row[1:]:
            if r[0] - cur[2] <= gap:
                cur = (cur[0], min(cur[1], r[1]), max(cur[2], r[2]), max(cur[3], r[3]))
            else:
                merged.append(cur)
                cur = r
        merged.append(cur)
    return merged


class PageGeometry:
    """領域拡張の判定に使う、ページ上の障害物（他のテキスト・図・表・罫線）。"""

    def __init__(self, page: pymupdf.Page, pa: PageAnalysis):
        self.page_rect: Rect = tuple(page.rect)  # type: ignore[assignment]
        self.blocks: list[tuple[int, Rect]] = [(d.block.index, d.block.bbox) for d in pa.decisions]
        self.others: list[Rect] = list(pa.figure_rects) + list(pa.table_rects)
        page_area = page.rect.width * page.rect.height
        self.others += [r for r in pa.drawing_rects if rect_area(r) < page_area * 0.5]
        self.others += _image_rules(page)
        xs = [b[1] for b in self.blocks if (b[1][2] - b[1][0]) > 0]
        if xs:
            self.content: Rect = (
                min(r[0] for r in xs),
                min(r[1] for r in xs),
                max(r[2] for r in xs),
                max(r[3] for r in xs),
            )
        else:
            self.content = self.page_rect
        self.columns = _two_columns(pa, self.content)

    def obstacles(self, exclude_blocks: set[int], own: Rect) -> list[Rect]:
        result = [r for idx, r in self.blocks if idx not in exclude_blocks]
        # 自分を内包する背景の枠などは障害物ではない
        result += [r for r in self.others if rect_area(rect_intersect(r, own)) <= 0]
        return result


def _image_rules(page: pymupdf.Page) -> list[Rect]:
    """細長い画像で描いた罫線（dvips などが 1×1 の画像を引き伸ばして描く、表の枠の線）の範囲。"""
    try:
        infos = page.get_image_info()
    except Exception:
        return []
    out = []
    for info in infos:
        x0, y0, x1, y1 = info["bbox"]
        w, h = x1 - x0, y1 - y0
        if min(w, h) <= 1.5 and max(w, h) >= 8:
            out.append((x0, y0, x1, y1))
    return out


def _two_columns(pa: PageAnalysis, content: Rect) -> tuple[float, float] | None:
    """2 段組のページなら (左の段の右端, 右の段の左端)。1 段組なら None。

    左右の半分のそれぞれに、本文の段落（2 行以上で、文字の範囲の幅の 35% 以上）が 2 つ以上あるページを 2 段組とする。
    """
    mid = (content[0] + content[2]) / 2
    wide = (content[2] - content[0]) * 0.35
    paragraphs = [d.block.bbox for d in pa.decisions if len(d.block.lines) >= 2 and d.block.bbox[2] - d.block.bbox[0] >= wide]
    left = [b for b in paragraphs if b[2] <= mid]
    right = [b for b in paragraphs if b[0] >= mid]
    if len(left) < 2 or len(right) < 2:
        return None
    return (max(b[2] for b in left), min(b[0] for b in right))


def _expand(region: Region, geo: PageGeometry, own_blocks: set[int], horizontal: bool, vertical: bool) -> Rect:
    x0, y0, x1, y1 = region.rect
    size = region.style.size
    obstacles = geo.obstacles(own_blocks, region.rect)
    margin = max(1.5, size * 0.3)

    if horizontal:
        band = [o for o in obstacles if o[1] < y1 - 0.5 and o[3] > y0 + 0.5]
        right_limit = min([o[0] for o in band if o[0] >= x1 - 0.5] + [geo.content[2] + margin]) - margin
        left_limit = max([o[2] for o in band if o[2] <= x0 + 0.5] + [geo.content[0] - margin]) + margin
        # 2 段組のページでは、段の間の余白に広げない（左の段は左の段の右端まで、右の段は右の段の左端まで）
        if geo.columns is not None:
            left_edge, right_edge = geo.columns
            gutter = (left_edge + right_edge) / 2  # 段の間の余白の中央より左にある枠は、左の段の枠
            if x1 <= gutter:
                right_limit = min(right_limit, max(x1, left_edge))
            if x0 >= gutter:
                left_limit = max(left_limit, min(x0, right_edge))
        if region.style.align.value == "center":
            room = max(0.0, min(right_limit - x1, x0 - left_limit))
            x0, x1 = x0 - room, x1 + room
        else:
            x1 = max(x1, right_limit)

    if vertical:
        # 下にある障害物。上端が枠の下端より少し上にはみ出しているもの（表の隣の行など）も含め、その場合は広げない
        below = [
            max(o[1], y1) for o in obstacles if o[3] > y1 + 0.5 and o[1] > y0 + 0.5 and o[0] < x1 - 0.5 and o[2] > x0 + 0.5
        ]
        # 枠の下端に重なる横線（表の罫線・囲みの下の線）。枠と重なるので障害物から外れるが、
        # 枠の幅いっぱいに引かれていれば、その線より下へは広げない（訳文が線をまたがないように）
        below += [y1 for o in geo.others if _closes_below(o, x0, y0, x1, y1)]
        bottom = min(below + [geo.content[3] + 0.5])
        limit = y1 + region.style.line_pitch * 3
        y1 = max(y1, min(bottom - size * 0.5, limit))
    return (x0, y0, x1, y1)


def _closes_below(o: Rect, x0: float, y0: float, x1: float, y1: float) -> bool:
    """o が、枠 (x0, y0, x1, y1) の下端に重なり、枠の幅いっぱいに引かれた細い横線か。"""
    thin = o[3] - o[1] <= 1.5
    return thin and o[1] > y0 + 0.5 and y1 - 1.5 <= o[3] <= y1 + 0.5 and o[0] <= x0 + 1.0 and o[2] >= x1 - 1.0


class Renderer:
    def __init__(
        self,
        doc: pymupdf.Document,
        analysis: DocumentAnalysis,
        options: RenderOptions,
        source: pymupdf.Document | None = None,
    ):
        """source: 翻訳前の元の文書。渡すと、段落中の数式を元の見た目のまま移して配置する。"""
        self.source = source
        self.doc = doc
        self.analysis = analysis
        self.options = options
        self.fonts = FontBook(options.font_path, serif=options.font_is_serif, jp_bold_path=options.bold_font_path)
        self._geo: dict[int, PageGeometry] = {}
        self._kept: dict[int, list[Rect]] = {}
        self._regions_by_page: dict[int, list[tuple[str, Rect]]] = {}
        self._pa = {pa.page: pa for pa in analysis.pages}
        self._scanned = {pa.page: pa.scanned for pa in analysis.pages if pa.scanned is not None}
        self.restore_failed: list[int] = []  # 消去に巻き込まれた記号を戻せなかったページ
        self._trial: pymupdf.Document | None = None  # 記号を貼れるかを試すための文書
        # 段落中の数式を移すときの切り抜きの範囲（文字の範囲より長い分数の横線などを含めたもの）
        self._extent: dict[int, Rect] = {}
        # 段落中の数式に付随する線（分数の横線・根号の上線など）の範囲。切り抜きの上下を決めるのに使う
        self._run_lines: dict[int, list[Rect]] = defaultdict(list)
        self._source_glyphs: dict[int, list[tuple[str, tuple[float, float], Rect]]] = {}

    def geometry(self, pno: int) -> PageGeometry:
        if pno not in self._geo:
            self._geo[pno] = PageGeometry(self.doc[pno], self._pa[pno])
        return self._geo[pno]

    def scanned(self, pno: int) -> bool:
        """スキャンしたページ（見えている原文は画像で、文字は透明な OCR テキスト）か。"""
        if pno not in self._scanned:
            self._scanned[pno] = is_scanned((self.source or self.doc)[pno])
            if self._scanned[pno]:
                log.info("page %d: scanned page, covering source lines", pno + 1)
        return self._scanned[pno]

    # -- 組版 ------------------------------------------------------------

    def _frames(self, seg: Segment, expand: bool) -> list[Frame]:
        frames = []
        own: dict[int, set[int]] = defaultdict(set)
        for r in seg.regions:
            own[r.page].add(r.block_index)
        for i, r in enumerate(seg.regions):
            rect = r.rect
            # スキャン画像の数式や図は OCR に現れない部分もあるため、段落の外に枠を広げない。
            if expand and not self.scanned(r.page):
                single_line = len(r.line_rects) == 1 and len(seg.regions) == 1
                last = i == len(seg.regions) - 1
                rect = _expand(r, self.geometry(r.page), own[r.page], horizontal=single_line, vertical=last)
            earlier = [f.rect for f in frames if f.page == r.page]
            clipped = self._clip_to_neighbors(seg, r.page, rect, earlier, own=r.rect)
            offset = None if r.first_baseline is None else r.first_baseline - r.rect[1]
            if offset is not None:
                offset -= clipped[1] - rect[1]  # 上端を下げた分、原文の 1 行目の位置は枠の上端に近づく
                offset = offset if offset > 0 else None
            room = 0.0 if self.scanned(r.page) else self._room_below(seg, i, clipped)
            frames.append(Frame(page=r.page, rect=clipped, style=r.style, first_baseline_offset=offset, room_below=room))
        return frames

    def _room_below(self, seg: Segment, index: int, rect: Rect) -> float:
        """枠 rect の下端から、すぐ下にあるもの（他の段落の枠・訳さないテキスト・図表・罫線）までの空き（pt）。

        最後の行の字は、この空きの分だけ枠の下にはみ出してよい（layout._frame_capacity）。
        """
        r = seg.regions[index]
        x0, y0, x1, y1 = rect
        own = {o.block_index for o in seg.regions if o.page == r.page}
        geo = self.geometry(r.page)
        below = list(geo.obstacles(own, r.rect))
        below += [o for sid, o in self._translated_rects(r.page) if sid != seg.id]
        below += [o.rect for k, o in enumerate(seg.regions) if k != index and o.page == r.page]
        below += [o for o in geo.others if _closes_below(o, x0, y0, x1, y1)]  # 枠の下端の罫線より下にははみ出さない
        tops = [o[1] for o in below if min(x1, o[2]) - max(x0, o[0]) > 1 and o[3] > y1 and o[1] > y0]
        bottom = min(tops + [geo.page_rect[3]])
        return max(0.0, bottom - y1)

    def _clip_to_neighbors(
        self, seg: Segment, pno: int, rect: Rect, earlier: list[Rect] = (), own: Rect | None = None
    ) -> Rect:
        """他の段落の枠と重なる部分を削る（訳文どうしが重なって書かれることを防ぐ）。

        上下の段落の枠が重なるとき、境目は下の段落の枠の上端にする（上の段落の枠の下端をそこまで削る）。
        上の段落の最終行の矩形は、数式の記号の高い字形の枠で下に伸びていることがあり、下の段落の上端も
        上の枠の下端まで下げると、どちらの段落にも属さない帯ができて、両方の段落が縮み、下の段落が下にずれる。
        own: この枠の元の領域（広げる前）。上の段落がこの領域と左右に重なるなら、上の段落の側で削られる。

        earlier: 同じ段落の、このページの前の枠。段落の続きの枠が前の枠と上下に重なっている
        （1 行が数式で左右のブロックに分かれ、続きのブロックが前の行の高さから始まる）と、
        両方の枠に行を書いて重なるので、続きの枠の上端を前の枠の下に下げる。
        """
        x0, y0, x1, y1 = rect
        for o in earlier:
            if min(x1, o[2]) - max(x0, o[0]) > 1 and o[1] < y0 < o[3]:
                y0 = min(y1 - 1, o[3] + 0.5)
        for other_id, o in self._translated_rects(pno):
            if other_id == seg.id or min(x1, o[2]) - max(x0, o[0]) <= 1:
                continue
            if o[1] >= y0 and o[1] < y1:  # 下にある枠に食い込んでいる
                y1 = max(y0 + 1, o[1] - 0.5)
            elif o[3] <= y1 and o[3] > y0 and o[1] < y0:  # 上にある枠が食い込んでいる
                if own is not None and min(own[2], o[2]) - max(own[0], o[0]) > 1 and o[1] < own[1]:
                    continue  # 上の段落の枠が、この枠の上端で削られる
                y0 = min(y1 - 1, o[3] + 0.5)
        return (x0, y0, x1, y1)

    def _translated_rects(self, pno: int) -> list[tuple[str, Rect]]:
        if pno not in self._regions_by_page:
            self._regions_by_page[pno] = [
                (s.id, r.rect) for s in _rendered(self.analysis.segments) for r in s.regions if r.page == pno
            ]
        return self._regions_by_page[pno]

    def _kept_spans(self, pno: int) -> list[Rect]:
        """翻訳しない文字の範囲（消してはいけない）。"""
        if pno not in self._kept:
            self._kept[pno] = [
                inflate(s.bbox, -0.5)
                for d in self._pa[pno].decisions
                if not d.translate
                for s in d.block.spans
                if s.text.strip()
            ]
        return self._kept[pno]

    def _erase_rects_for(self, region: Region) -> list[Rect]:
        """通常は行単位で消し、翻訳しない文字と重なる行だけスパン単位で消す（指定の数を抑えて高速にする）。"""
        kept = self._kept_spans(region.page)
        out: list[Rect] = []
        spans_per_line = region.span_rects or [[r] for r in region.line_rects]
        for line, spans in zip(region.line_rects, spans_per_line):
            e = erase_rect(line)
            if any(rect_area(rect_intersect(e, k)) > 0.5 for k in kept):
                out.extend(spans)
            else:
                out.append(line)
        return out

    def layout_segment(self, seg: Segment) -> LayoutResult:
        tokens = parse(normalize_translation(seg.translated or ""), set(seg.runs))
        opts = self.options
        transplant = self.source is not None
        result = layout(tokens, seg.runs, self._frames(seg, expand=False), self.fonts, opts.text_scale, transplant=transplant)
        if result.fits and result.scale >= opts.text_scale - 1e-6:
            return result
        expanded = layout(tokens, seg.runs, self._frames(seg, expand=True), self.fonts, opts.text_scale, transplant=transplant)
        if (expanded.fits, expanded.scale) > (result.fits, result.scale):
            return expanded
        return result

    # -- 描画 ------------------------------------------------------------

    def render(
        self,
        progress: Callable[[int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> RenderReport:
        report = RenderReport()
        by_page: dict[int, list[PlacedGlyphs]] = defaultdict(list)
        erase: dict[int, list[Rect]] = defaultdict(list)
        moves: list[tuple[InlineRun, PlacedRun]] = []
        transplants: list[tuple[InlineRun, PlacedRun]] = []
        segments = _rendered(self.analysis.segments)
        self.fonts.prepare(_used_text(segments))
        total = len(segments) + len(self._pa)
        done = 0
        layouts: list[tuple[Segment, LayoutResult]] = []
        for seg in segments:
            if should_cancel and should_cancel():
                raise InterruptedError
            layouts.append((seg, self.layout_segment(seg)))
        # 収まらない（末尾の行が描かれない）段落と、訳文が他の訳文と重なる段落は、原文のまま残す（迷ったら訳さない）
        keep = {seg.id for seg, result in layouts if not result.fits} | _overlapping(layouts)
        # 消去に巻き込まれる字形を戻すとき、戻した字形が訳文と重なるなら、その段落は原文のまま残す
        restores, clash = self._restores([(seg, r) for seg, r in layouts if seg.id not in keep])
        keep |= clash
        restores = [(pno, g) for pno, g, sid in restores if sid not in keep]
        for seg, result in layouts:
            if seg.id in keep:
                log.warning("render %s: translation does not fit or overlaps; kept the original", seg.id)
                report.kept_original.append(SegmentReport(seg.id, seg.regions[0].page, result.scale, result.fits))
                seg.translated = None
        layouts = [(seg, result) for seg, result in layouts if seg.id not in keep]
        for seg, result in layouts:
            movable = {rid for rid, run in seg.runs.items() if self._can_transplant(run)}
            for g in result.placed:
                if g.run_id is not None and g.run_id in movable:
                    continue  # 元の見た目のまま移すので、代用フォントでは描かない
                by_page[g.page].append(g)
            for r in seg.regions:
                erase[r.page].extend(self._erase_rects_for(r))
            for pr in result.runs:
                run = seg.runs.get(pr.run_id)
                if run is not None and run.bbox is not None and run.origin is not None:
                    moves.append((run, pr))
                    if pr.run_id in movable:
                        transplants.append((run, pr))
            report.segments.append(SegmentReport(seg.id, seg.regions[0].page, result.scale, result.fits))
            for i, (pno, rect) in enumerate(result.used):
                report.drawn[pno].append((seg.id, i, rect, result.line_height))
            done += 1
            if progress:
                progress(done, total)

        # 数式に付随するベクター線（根号の上線・分数の横線など）を数式と一緒に移動する
        vectors = self._collect_inline_vectors(moves)
        stamps = self._make_stamps(transplants, restores)

        for pno in sorted(self._pa):
            if should_cancel and should_cancel():
                raise InterruptedError
            page = self.doc[pno]
            if erase.get(pno):
                scanned = self.scanned(pno)  # 消す前に判定する
                paper = paper_color(page) if scanned else None
                self._erase(page, erase[pno])
                if paper:
                    # 透明な文字を消しても、画像の中の原文は見えたまま残るので紙の色で塗る
                    cover(page, [cover_rect(r) for r in erase[pno]], paper)
            originals = [d for d, _, _ in vectors if d["_page"] == pno]
            if originals:
                self._erase_vectors(page, originals)
        for pno in sorted(self._pa):
            page = self.doc[pno]
            if by_page.get(pno):
                self._write(page, by_page[pno])
            for d, run, pr in vectors:
                # 元の見た目のまま移す数式は、線も一緒に移るので描き直さない
                if pr.page == pno and not self._can_transplant(run):
                    self._redraw(page, d, run, pr)
            for run, pr in transplants:
                if pr.page == pno:
                    self._transplant(page, run, pr, stamps)
            self._restore(page, [g for rpno, g in restores if rpno == pno], stamps)
            done += 1
            if progress:
                progress(done, total)
        report.restore_failed = sorted(set(self.restore_failed))
        return report

    def _can_transplant(self, run: InlineRun) -> bool:
        return self.source is not None and run.bbox is not None and run.origin is not None and run.page is not None

    def _restores(
        self, layouts: list[tuple[Segment, LayoutResult]]
    ) -> tuple[list[tuple[int, RestoreGlyph, str]], set[str]]:
        """描く段落の消去に巻き込まれる字形 (ページ, 字形, 段落) と、戻す字形が訳文と重なる段落の集まり。"""
        owner: dict[tuple[int, int], str] = {}
        for seg, _ in layouts:
            for r in seg.regions:
                owner[(r.page, r.block_index)] = seg.id
        drawn: dict[int, list[Rect]] = defaultdict(list)
        for seg, result in layouts:
            for pno, rect in result.used:
                drawn[pno].append(rect)
            for pr in result.runs:
                run = seg.runs.get(pr.run_id)
                if run is not None and run.bbox is not None and run.origin is not None:
                    drawn[pr.page].append(_run_target(run, pr))
        found: list[tuple[int, RestoreGlyph, str]] = []
        clash: set[str] = set()
        for pno, pa in self._pa.items():
            for g in pa.restore:
                sid = owner.get((pno, g.block_index))
                if sid is None:
                    continue
                box = _restore_box(g)
                if (
                    self.source is None
                    or any(rect_area(rect_intersect(box, inflate(d, 0.3))) > 0 for d in drawn[pno])
                    or not self._can_restore(pno, box)
                ):
                    log.warning("render %s: a kept glyph would be lost or overlapped; kept the original", sid)
                    clash.add(sid)
                    continue
                found.append((pno, g, sid))
        return found, clash

    def _can_restore(self, pno: int, box: Rect) -> bool:
        """原文から字形を切り抜いて貼れるか、消す前に試す（貼れないまま消すと記号が失われるため）。"""
        try:
            if self._trial is None:
                self._trial = pymupdf.open()
            trial = self._trial
            if trial.page_count > 50:  # 試しに貼ったページが溜まらないよう、ときどき作り直す
                trial = self._trial = pymupdf.open()
            page = trial.new_page(width=self.source[pno].rect.width, height=self.source[pno].rect.height)  # type: ignore[index]
            r = pymupdf.Rect(box)
            page.show_pdf_page(r, self.source, pno, clip=r, keep_proportion=False, overlay=True)
            return True
        except Exception:
            log.debug("page %d: cannot restore kept glyphs", pno + 1, exc_info=True)
            return False

    def _restore(
        self, page: pymupdf.Page, glyphs: list[RestoreGlyph], stamps: dict[int, tuple[pymupdf.Document, int]]
    ) -> None:
        """消去に巻き込まれて消えた翻訳対象外の字形を、元の文書から切り抜いて同じ位置に戻す。

        同じスパンの字形（縦に積んだ括弧の部品など）は、継ぎ目が出ないよう 1 つの範囲にまとめて戻す。
        """
        if not glyphs or self.scanned(page.number):
            return
        boxes: dict[Rect, Rect] = {}
        for g in glyphs:
            if self._glyph_lost(page, g):
                box = _restore_box(g)
                boxes[g.span] = rect_union(boxes[g.span], box) if g.span in boxes else box
        sources = [stamps.get(page.number, (self.source, page.number)), (self.source, page.number)]
        for box in boxes.values():
            r = pymupdf.Rect(box)
            for src_doc, src_page in sources:  # 切り抜き用のページで失敗したら、元の文書から直接貼る
                try:
                    page.show_pdf_page(r, src_doc, src_page, clip=r, keep_proportion=False, overlay=True)
                    break
                except Exception:
                    log.debug("page %d: could not restore a kept glyph", page.number + 1, exc_info=True)
            else:
                log.warning("page %d: could not restore a kept glyph", page.number + 1)
                self.restore_failed.append(page.number)

    @staticmethod
    def _glyph_lost(page: pymupdf.Page, glyph: RestoreGlyph) -> bool:
        """字形が消えたか。元の字形と同じ文字が、同じ原点に残っていなければ消えている。"""
        if glyph.origin is None:
            return False
        gx, gy = glyph.origin
        data = page.get_text("rawdict", flags=TEXT_FLAGS, clip=pymupdf.Rect(inflate(glyph.span, 1.0)))
        for b in data["blocks"]:
            for ln in b.get("lines", ()):
                for sp in ln["spans"]:
                    for c in sp.get("chars", ()):
                        x, y = c["origin"]
                        if c["c"] == glyph.text and abs(x - gx) < 0.5 and abs(y - gy) < 0.5:
                            return False
        return True

    def _make_stamps(
        self, transplants: list[tuple[InlineRun, PlacedRun]], restores: list[tuple[int, RestoreGlyph]] = ()
    ) -> dict[int, tuple[pymupdf.Document, int]]:
        """数式の部分だけを残した「切り抜き用のページ」を作る。

        元のページをそのまま貼り込むと、切り抜きで隠れた部分（図の大量の図形など）も PDF に残り、
        表示が重くなる。数式の範囲の外にある文字・図形・画像を消したページから移すことで、
        貼り込む中身を数式だけにする。
        """
        by_page: dict[int, list[Rect]] = defaultdict(list)
        for run, _pr in transplants:
            if not self.scanned(run.page):  # type: ignore[arg-type]
                by_page[run.page].append(inflate(self._extent.get(id(run), run.bbox), 1.0))  # type: ignore[arg-type]
        for pno, glyph in restores:
            if not self.scanned(pno):
                by_page[pno].append(inflate(glyph.span, 1.0))
        if not by_page or self.source is None:
            return {}
        stamp_doc = pymupdf.open()
        stamps: dict[int, tuple[pymupdf.Document, int]] = {}
        for pno, keep in sorted(by_page.items()):
            stamp_doc.insert_pdf(self.source, from_page=pno, to_page=pno)
            sp = stamp_doc[-1]
            # 段落中の数式は図の部品（フォーム XObject）の中には無いので、部品は空にしておく
            # （残すと消去処理が部品を複製し、ファイルが膨らんで処理も遅くなる）
            stub_forms(stamp_doc, sp)
            for r in _complement(tuple(sp.rect), keep):
                sp.add_redact_annot(pymupdf.Rect(r), fill=False, cross_out=False)
            apply_redactions(
                sp,
                images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                text=pymupdf.PDF_REDACT_TEXT_REMOVE,
            )
            stamps[pno] = (stamp_doc, sp.number)
        return stamps

    def _clip_box(self, run: InlineRun) -> Rect:
        """段落中の数式を移すときの切り抜きの範囲。

        文字の範囲（字形の枠）は、大きな括弧などで原文の隣の行まで伸びることがあり、そのまま切り抜くと
        隣の行の字も一緒に移って訳文に重なる。上下だけ、数式の字形の実際の輪郭と付随する線の範囲まで狭める。
        字形の輪郭を調べられないとき（スキャンしたページなど）は狭めない。
        """
        box = self._extent.get(id(run), run.bbox)
        if box is None or run.page is None or self.source is None or self.scanned(run.page):
            return box  # type: ignore[return-value]
        ink = [*self._run_glyph_boxes(run), *self._run_lines.get(id(run), ())]
        if not ink:
            return box
        pad = 0.5
        y0 = max(box[1], min(r[1] for r in ink) - pad)
        y1 = min(box[3], max(r[3] for r in ink) + pad)
        return (box[0], y0, box[2], y1) if y1 > y0 else box

    def _run_glyph_boxes(self, run: InlineRun) -> list[Rect]:
        """数式を構成するスパンの字形の実際の範囲。

        スパンは、文字列・左端・ベースラインの位置が要素と一致するものに限る（同じ字が別の行の同じ位置にあっても取り違えない）。
        """
        if run.origin is None or run.base_size is None or run.bbox is None:
            return []
        if run.page not in self._source_glyphs:
            self._source_glyphs[run.page] = self._glyph_spans(run.page)  # type: ignore[index]
        visible = [p for p in run.pieces if p.text.strip()]
        if not visible or any(p.dx_ratio is None for p in visible):
            return []
        x0, base = run.origin
        size = run.base_size
        pieces = [(p.text.strip(), x0 + p.dx_ratio * size, base - p.rise_ratio * size) for p in visible]  # type: ignore[operator]
        bx0, by0, bx1, by1 = run.bbox
        boxes: list[Rect] = []
        matched: set[int] = set()
        for text, (left, y), ink in self._source_glyphs[run.page]:  # type: ignore[index]
            cx, cy = (ink[0] + ink[2]) / 2, (ink[1] + ink[3]) / 2
            if not (bx0 - 1 <= cx <= bx1 + 1 and by0 - 1 <= cy <= by1 + 1):
                continue
            hits = {i for i, (t, px, py) in enumerate(pieces) if text == t and abs(left - px) < 0.6 and abs(y - py) < 1.0}
            if hits:
                matched |= hits
                boxes.append(ink)
        # 対応の取れない要素が 1 つでもあれば、その字形の範囲が分からないので狭めない（数式を欠けさせない）
        return boxes if len(matched) == len(pieces) else []

    def _glyph_spans(self, pno: int) -> list[tuple[str, tuple[float, float], Rect]]:
        """元のページのスパンごとの (文字列, 始点（左端とベースライン）, 字形の実際の範囲)。"""
        out: list[tuple[str, tuple[float, float], Rect]] = []
        try:
            raw = self.source[pno].get_text("rawdict", flags=TEXT_FLAGS | pymupdf.TEXT_ACCURATE_BBOXES)  # type: ignore[index]
        except Exception:
            return out
        for b in raw.get("blocks", ()):
            for ln in b.get("lines", ()):
                for s in ln.get("spans", ()):
                    chars = [c for c in s.get("chars", ()) if c["c"].strip()]
                    if not chars:
                        continue
                    text = "".join(c["c"] for c in s["chars"]).strip()
                    boxes = [c["bbox"] for c in chars]
                    ink = (min(r[0] for r in boxes), min(r[1] for r in boxes), max(r[2] for r in boxes), max(r[3] for r in boxes))
                    out.append((text, tuple(s["chars"][0]["origin"]), ink))
        return out

    def _transplant(
        self, page: pymupdf.Page, run: InlineRun, pr: PlacedRun, stamps: dict[int, tuple[pymupdf.Document, int]]
    ) -> None:
        """元の文書の数式部分を、そのままの見た目で新しい位置へ配置する。

        字形・分数の線・根号のほか、文字コードの対応が分からない記号（Δ など）も正しく再現できる。
        配置した部分の外側は切り抜かれ、文字の抽出にも含まれない。
        """
        box = self._clip_box(run)
        target = pymupdf.Rect(_run_target(run, pr, box))  # type: ignore[arg-type]
        if target.is_empty:
            return
        if self.scanned(run.page):  # type: ignore[arg-type]
            self._transplant_scanned(page, run, target, box)  # type: ignore[arg-type]
            return
        src_doc, src_page = stamps.get(run.page, (self.source, run.page))  # type: ignore[arg-type]
        try:
            page.show_pdf_page(target, src_doc, src_page, clip=pymupdf.Rect(box), keep_proportion=False, overlay=True)
        except Exception:
            log.warning("page %d: could not place inline math", page.number + 1, exc_info=True)

    def _transplant_scanned(self, page: pymupdf.Page, run: InlineRun, target: pymupdf.Rect, box: Rect) -> None:
        """スキャンしたページの数式は、画像の該当部分を切り出して配置する。

        ページをそのまま貼り込むと、透明な OCR テキストも一緒に入り、文字の抽出に紛れ込む。
        """
        src = self.source[run.page]  # type: ignore[index]
        dpi = min(600.0, max(150.0, image_dpi(src)))
        try:
            pix = src.get_pixmap(clip=pymupdf.Rect(box), dpi=round(dpi), alpha=False)
            page.insert_image(target, pixmap=pix, keep_proportion=False, overlay=True)
        except Exception:
            log.warning("page %d: could not place inline math", page.number + 1, exc_info=True)

    def _collect_inline_vectors(self, moves: list[tuple[InlineRun, PlacedRun]]) -> list[tuple[dict, InlineRun, PlacedRun]]:
        by_page: dict[int, list[tuple[InlineRun, PlacedRun]]] = defaultdict(list)
        for run, pr in moves:
            if run.page is not None:
                by_page[run.page].append((run, pr))
        found: list[tuple[dict, InlineRun, PlacedRun]] = []
        for pno, items in by_page.items():
            try:
                drawings = self.doc[pno].get_drawings()
            except Exception:
                continue
            taken: set[int] = set()
            for run, pr in items:
                zone = inflate(run.bbox, 0.8)  # type: ignore[arg-type]
                # 分数の横線は分子・分母の文字より少し長いことがあるので、細い横線は左右に字の 1/4 まで許す
                reach = max(0.8, (run.base_size or 10.0) * 0.25)
                wide = (run.bbox[0] - reach, zone[1], run.bbox[2] + reach, zone[3])  # type: ignore[index]
                for i, d in enumerate(drawings):
                    r = tuple(d["rect"])
                    if i in taken:
                        continue
                    inside = zone[0] <= r[0] and zone[1] <= r[1] and r[2] <= zone[2] and r[3] <= zone[3]
                    bar = r[3] - r[1] < 1.0 and wide[0] <= r[0] and wide[1] <= r[1] and r[2] <= wide[2] and r[3] <= wide[3]
                    if not (inside or bar):
                        continue
                    taken.add(i)
                    found.append(({**d, "_page": pno}, run, pr))
                    half = (d.get("width") or 1.0) / 2
                    self._run_lines[id(run)].append((r[0] - half, r[1] - half, r[2] + half, r[3] + half))
                    if bar and (r[0] < run.bbox[0] or r[2] > run.bbox[2]):  # type: ignore[index]
                        # 移すときの切り抜きを、文字の範囲からはみ出した横線の端まで広げる（左右だけ）
                        w = (d.get("width") or 1.0) / 2
                        box = self._extent.get(id(run), run.bbox)
                        self._extent[id(run)] = (min(box[0], r[0] - w), box[1], max(box[2], r[2] + w), box[3])  # type: ignore[index]
        return found

    @staticmethod
    def _erase_vectors(page: pymupdf.Page, drawings: list[dict]) -> None:
        """drawings（移す数式の線など）を消す。

        MuPDF は、並んだ複数の線を 1 回の消去でまとめて消せず、一部が残ることがある（2 本の太い横線のうち
        1 本だけが消える）。残ったものだけを指定し直して、消えなくなるまで繰り返す。
        """
        remaining = list(drawings)
        for _ in range(8):
            for d in remaining:
                r = pymupdf.Rect(d["rect"])
                w = (d.get("width") or 1.0) / 2 + 0.3
                page.add_redact_annot(pymupdf.Rect(r.x0 - w, r.y0 - w, r.x1 + w, r.y1 + w), fill=False, cross_out=False)
            apply_redactions(
                page,
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                text=pymupdf.PDF_REDACT_TEXT_NONE,
            )
            if len(remaining) < 2:  # 1 本だけなら 1 回で消える（確かめるためにページ全体の図形を読まない）
                return
            try:
                now = [tuple(x["rect"]) for x in page.get_cdrawings()]
            except Exception:
                return
            left = [d for d in remaining if any(_same_rect(tuple(d["rect"]), r) for r in now)]
            if not left or len(left) == len(remaining):
                return
            remaining = left

    @staticmethod
    def _redraw(page: pymupdf.Page, d: dict, run: InlineRun, pr: PlacedRun) -> None:
        ox, oy = run.origin  # type: ignore[misc]
        f = pr.factor

        def tp(p) -> pymupdf.Point:
            return pymupdf.Point(pr.x + (p.x - ox) * f, pr.baseline + (p.y - oy) * f)

        shape = page.new_shape()
        for item in d.get("items", []):
            kind = item[0]
            if kind == "l":
                shape.draw_line(tp(item[1]), tp(item[2]))
            elif kind == "re":
                r = pymupdf.Rect(item[1])
                shape.draw_rect(pymupdf.Rect(tp(r.tl), tp(r.br)))
            elif kind == "qu":
                q = item[1]
                shape.draw_quad(pymupdf.Quad(tp(q.ul), tp(q.ur), tp(q.ll), tp(q.lr)))
            elif kind == "c":
                shape.draw_bezier(tp(item[1]), tp(item[2]), tp(item[3]), tp(item[4]))
        width = d.get("width")
        shape.finish(
            color=d.get("color"),
            fill=d.get("fill"),
            width=(width if width is not None else 1.0) * f,
            closePath=bool(d.get("closePath")),
            even_odd=bool(d.get("even_odd")),
            stroke_opacity=d.get("stroke_opacity") or 1,
            fill_opacity=d.get("fill_opacity") or 1,
        )
        shape.commit(overlay=True)

    @staticmethod
    def _erase(page: pymupdf.Page, rects: list[Rect]) -> None:
        erase_text(page, _merge_rects(rects))

    def _write(self, page: pymupdf.Page, glyphs: list[PlacedGlyphs]) -> None:
        writers: dict[int, pymupdf.TextWriter] = {}
        bold_jp: list[PlacedGlyphs] = []
        for g in glyphs:
            if g.bold and g.role == FontRole.JP:
                bold_jp.append(g)
                continue
            tw = writers.get(g.color)
            if tw is None:
                tw = writers[g.color] = pymupdf.TextWriter(page.rect)
            tw.append((g.x, g.y), g.text, font=self.fonts.font(g.role), fontsize=g.size)
        # TextWriter は PDF の左下を基準にする変換で、下の余白の代わりに上の余白を加える。
        # 上下の切り抜き量が違うページではその差を戻す（insert_text は補正不要）。
        crop = page.cropbox
        offset = page.mediabox.height - crop.y1 - crop.y0
        shift = pymupdf.Matrix(1, 0, 0, 1, 0, offset) if offset else None
        for color, tw in writers.items():
            tw.write_text(page, color=_color(color), matrix=shift)
        if bold_jp:
            # 内蔵和文フォントには太字が無いため、輪郭線を重ねて太らせる
            name = "SpectraJP"
            page.insert_font(fontname=name, fontbuffer=self.fonts.jp.buffer)
            for g in bold_jp:
                c = _color(g.color)
                page.insert_text(
                    (g.x, g.y), g.text, fontname=name, fontsize=g.size,
                    color=c, fill=c, render_mode=2, border_width=0.035,
                )
