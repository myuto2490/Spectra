"""論文を RIS のレコードに変換する（Mendeley・Zotero・EndNote などが読める形式）。"""

from __future__ import annotations

import re

from .bibtex import _plain
from .models import Paper

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _clean(text: str) -> str:
    """RIS は 1 行 1 項目なので、改行などの制御文字は空白にする。"""
    return _CONTROL.sub(" ", text).strip()


def to_ris(paper: Paper) -> str:
    md = paper.metadata
    is_article = bool(md.venue and md.venue != "arXiv" and (md.volume or md.doi))
    pages = _clean(md.pages)
    first, *rest = re.split(r"\s*[-–—]+\s*", pages, maxsplit=1) if pages else [""]
    start, end = first, (rest[0] if rest else "")
    lines: list[tuple[str, str]] = [("TY", "JOUR" if is_article else "GEN"), ("TI", _clean(_plain(md.title) or paper.display_title))]
    lines += [("AU", f"{_clean(a.family)}, {_clean(a.given)}" if a.given else _clean(a.family)) for a in md.authors]
    lines += [
        ("PY", str(md.year or "")),
        ("JO" if is_article else "T2", _clean(_plain(md.venue))),
        ("VL", _clean(md.volume)),
        ("IS", _clean(md.issue)),
        ("SP", start),
        ("EP", end),
        ("DO", _clean(md.doi)),
        ("UR", _clean(md.url) or (f"https://arxiv.org/abs/{_clean(md.arxiv_id)}" if md.arxiv_id else "")),
        ("AB", _clean(md.abstract)),
    ]
    if md.arxiv_id:
        lines.append(("N1", f"arXiv:{_clean(md.arxiv_id)}"))
    body = "\n".join(f"{tag}  - {value}" for tag, value in lines if value)
    return f"{body}\nER  - \n"


def to_ris_many(papers: list[Paper]) -> str:
    return "\n".join(to_ris(p) for p in papers)
