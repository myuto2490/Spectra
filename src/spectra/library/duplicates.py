"""重複した論文の候補を探し、1 本にまとめる（Qt 非依存）。

候補: 同じ DOI・同じ arXiv ID（Library.same_identifier と同じ決まり）、または、題名（書式のタグ・記号・大文字小文字を
無視したもの）と年が同じ論文。ゴミ箱の論文は対象外。

統合: 残す論文に、ほかの論文のノート・注釈（文として）・コレクションへの所属・お気に入り・空の書誌情報の項目を移し、
ほかの論文はゴミ箱に入れる（30 日以内なら戻せる）。注釈の位置は、その PDF の上の位置なので、注釈そのものは移さない
（プレプリントと出版版では PDF の中身が違う）。訳文も移さない。どちらも、ゴミ箱に入る論文に残る。
論文の ID・注釈の ID・同期の記録の形は変えず、Library の既存の操作だけを使う。操作は 1 つずつが別の取引なので、
途中で失敗したら、それまでに足したものを元に戻す（補償）。ゴミ箱に入れる側からは、何も消さない。
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from .errors import LibraryError
from .markup import strip_markup
from .models import NOTE_MAX_CHARS, Annotation, Paper
from .store import Library

log = logging.getLogger(__name__)

COLOR_LABELS = {"yellow": "黄", "green": "緑", "blue": "青", "pink": "桃", "purple": "紫"}
KIND_LABELS = {"highlight": "", "underline": "下線", "note": "付箋"}  # マーカーは色だけで表す
MIN_TITLE_CHARS = 10  # 正規化した題名がこれより短いときは、題名では候補にしない（"Introduction" などの取り違え）


class MergeError(LibraryError):
    """統合できない（論文が見つからない・ゴミ箱にある・ノートが長くなりすぎる）。"""


@dataclass
class DuplicateGroup:
    """重複の候補の 1 グループ。papers は、残す候補として勧める順（先頭が既定）。"""

    papers: list[Paper]
    reasons: set[str] = field(default_factory=set)  # "doi" / "arxiv" / "title"


def normalize_title(title: str) -> str:
    """書式のタグ・記号・空白・大文字小文字を無視した題名（比べるためだけに使う）。"""
    text = unicodedata.normalize("NFKC", strip_markup(title or "")).casefold()
    return re.sub(r"[\W_]+", "", text)


def find_duplicate_groups(library: Library, annotation_counts: dict[int, int] | None = None) -> list[DuplicateGroup]:
    """重複の候補のグループ。2 本以上の論文を含むものだけを、追加の新しいグループから返す。

    annotation_counts: 論文ごとの注釈の数（並べる順に使う。渡さなければ数える）。
    """
    papers = library.papers()  # ゴミ箱の論文は含まない
    parent = {p.id: p.id for p in papers}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    reasons: dict[tuple[int, int], set[str]] = {}

    def union(a: int, b: int, reason: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
        reasons.setdefault((min(a, b), max(a, b)), set()).add(reason)

    for reason, key in (
        ("doi", lambda p: p.metadata.doi),
        ("arxiv", lambda p: p.metadata.arxiv_id),
        ("title", _title_key),
    ):
        first: dict[object, int] = {}
        for p in papers:
            k = key(p)
            if not k:
                continue
            if k in first:
                union(first[k], p.id, reason)
            else:
                first[k] = p.id

    members: dict[int, list[Paper]] = {}
    for p in papers:
        members.setdefault(find(p.id), []).append(p)
    groups = []
    for ps in members.values():
        if len(ps) < 2:
            continue
        ids = {p.id for p in ps}
        why = set().union(*(r for (a, b), r in reasons.items() if a in ids and b in ids))
        counts = annotation_counts if annotation_counts is not None else {p.id: len(library.annotations(p.id)) for p in ps}
        groups.append(DuplicateGroup(rank_keepers(ps, counts), why))
    groups.sort(key=lambda g: -max(p.added_at for p in g.papers))
    return groups


def _title_key(p: Paper) -> tuple[str, int | None] | None:
    title = normalize_title(p.metadata.title)
    return (title, p.metadata.year) if len(title) >= MIN_TITLE_CHARS else None


def rank_keepers(papers: Sequence[Paper], annotation_counts: dict[int, int]) -> list[Paper]:
    """残す候補として勧める順: 訳文がある → 注釈が多い → ノートが長い → 追加が古い。"""
    return sorted(
        papers,
        key=lambda p: (
            p.translation is None,
            -annotation_counts.get(p.id, 0),
            -len(p.note.strip()),
            p.added_at,
            p.id,
        ),
    )


# -- 統合 --------------------------------------------------------------------------


def annotation_line(a: Annotation) -> str:
    """注釈を、ノートに足す 1 行の文にする。例: 「p.3 〔黄〕『引用』— コメント」"""
    label = COLOR_LABELS.get(a.color, a.color)
    kind = KIND_LABELS.get(a.kind, a.kind)
    head = f"p.{a.page + 1} 〔{label}{'・' + kind if kind else ''}〕"
    quote = " ".join(a.quote.split())
    comment = a.comment.strip()
    return head + (f"『{quote}』" if quote else "") + (f"— {comment}" if comment else "")


def merged_note(keep: Paper, others: Sequence[Paper], annotations: dict[int, list[Annotation]]) -> str:
    """残す論文のノートの末尾に、ほかの論文のノートと注釈（文）を、どの論文から来たかの見出しを付けて足したもの。"""
    parts = [keep.note.rstrip()] if keep.note.strip() else []
    for o in others:
        anns = sorted(annotations.get(o.id, []), key=lambda a: (a.page, a.rect[1], a.rect[0], a.created_at))
        if not o.note.strip() and not anns:
            continue
        lines = [f"■ 統合した論文「{o.display_title}」（{o.file_name}）から"]
        if o.note.strip():
            lines.append(o.note.strip())
        if anns:
            lines.append("注釈:")
            lines += [annotation_line(a) for a in anns]
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


@dataclass
class MergeResult:
    keep: Paper
    trashed: list[int]


def merge_papers(library: Library, keep_id: int, other_ids: Sequence[int]) -> MergeResult:
    """other_ids の論文を keep_id の論文にまとめ、other_ids をゴミ箱に入れる。

    途中で失敗したら、残す論文に足したもの（ノート・書誌情報・お気に入り・コレクション）と、ゴミ箱に入れた論文を
    元に戻して、例外をそのまま送出する。
    """
    other_ids = [i for i in dict.fromkeys(other_ids) if i != keep_id]
    if not other_ids:
        raise MergeError("統合するほかの論文がありません。")
    keep = _alive(library, keep_id)
    others = [_alive(library, i) for i in other_ids]
    annotations = {o.id: library.annotations(o.id) for o in others}
    note = merged_note(keep, others, annotations)
    if len(note) > NOTE_MAX_CHARS:
        raise MergeError(f"まとめたノートが長すぎます（{NOTE_MAX_CHARS:,} 字まで）。ノートを短くしてから統合してください。")

    undo: list[Callable[[], None]] = []
    try:
        if note != keep.note:
            library.set_note(keep.id, note)
            undo.append(lambda: library.sync_set_note(keep.id, keep.note, keep.note_merged))
        metadata = keep.metadata
        for o in others:
            metadata = metadata.merged(o.metadata)
        favorite = keep.favorite or any(o.favorite for o in others)
        if metadata != keep.metadata or favorite != keep.favorite:
            undo.append(
                lambda: library.sync_apply(
                    keep.id, metadata=keep.metadata, edited=set(keep.edited), favorite=keep.favorite,
                    last_opened_at=keep.last_opened_at,
                )
            )
            if metadata != keep.metadata:
                library.update_metadata(keep.id, metadata)
            if favorite != keep.favorite:
                library.set_favorite(keep.id, True)
        for cid in sorted(set().union(*(o.collection_ids for o in others)) - keep.collection_ids):
            library.add_to_collection(cid, [keep.id])
            undo.append(lambda cid=cid: library.remove_from_collection(cid, [keep.id]))
        for o in others:  # ゴミ箱に入れるのは最後（ここで失敗しても、入れた分を戻す）
            library.trash(o.id)
            undo.append(lambda o=o: library.restore(o.id))
    except Exception:
        log.exception("merging papers failed; rolling back")
        for step in reversed(undo):
            try:
                step()
            except Exception:
                log.exception("rolling back a merge step failed")
        raise
    return MergeResult(library.get(keep.id) or keep, [o.id for o in others])


def _alive(library: Library, paper_id: int) -> Paper:
    paper = library.get(paper_id)
    if paper is None:
        raise MergeError(f"論文が見つかりません（id={paper_id}）")
    if paper.trashed_at is not None:
        raise MergeError(f"ゴミ箱にある論文は統合できません（id={paper_id}）")
    return paper
