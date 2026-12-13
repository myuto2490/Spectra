"""論文を BibTeX のエントリに変換する。"""

from __future__ import annotations

import re
import unicodedata

from .markup import strip_markup
from .models import Paper

_STOP_WORDS = {"a", "an", "the", "on", "of", "in", "for", "to", "and", "with", "towards", "toward"}
_SPECIAL = re.compile(r"[&%$#_{}\\~^]")
_REPLACEMENTS = {
    **{c: f"\\{c}" for c in "&%$#_{}"},
    "\\": r"\textbackslash{}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_UNSAFE_VERBATIM = re.compile(r"[{}\\\s\x00-\x1f\x7f]")


def cite_key(paper: Paper) -> str:
    """筆頭著者の姓 + 年 + タイトルの最初の（冠詞などを除いた）語。例: vaswani2017attention"""
    md = paper.metadata
    family = md.authors[0].family if md.authors else ""
    words = [w for w in re.findall(r"[^\W_]+", _ascii(_plain(md.title)).lower()) if w not in _STOP_WORDS]
    key = f"{_ascii(family).lower()}{md.year or ''}{words[0] if words else ''}"
    key = re.sub(r"[^a-z0-9]", "", key)
    return key or f"paper{paper.id}"


def to_bibtex_many(papers: list[Paper]) -> str:
    """複数の論文を、空行で区切って並べる。引用キーが重なったら、後の方に a・b・c… を付けて区別する
    （同じ著者・年・題名の最初の語になる論文は、珍しくない）。"""
    used: set[str] = set()
    entries: list[str] = []
    for paper in papers:
        key = base = cite_key(paper)
        n = 0
        while key.lower() in used:  # BibTeX はキーの大文字小文字を区別しない
            n += 1
            key = f"{base}{_suffix(n)}"
        used.add(key.lower())
        entries.append(to_bibtex(paper, key))
    return "\n".join(entries)


def _suffix(n: int) -> str:
    """1 → a、26 → z、27 → aa"""
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(97 + r) + out
    return out


def to_bibtex(paper: Paper, key: str | None = None) -> str:
    """書誌情報は PDF・Crossref・ほかの端末から来るので、どの項目も TeX の命令や波括弧として働かない形にして書く。"""
    md = paper.metadata
    is_article = bool(md.venue and md.venue != "arXiv" and (md.volume or md.doi))
    pages = _escape(md.pages)
    fields: list[tuple[str, str]] = [
        ("title", f"{{{_escape(_plain(md.title) or paper.display_title)}}}"),
        ("author", " and ".join(_author(a.family, a.given) for a in md.authors)),
        ("year", str(md.year or "")),
        ("journal" if is_article else "howpublished", _escape(_plain(md.venue))),
        ("volume", _escape(md.volume)),
        ("number", _escape(md.issue)),
        ("pages", pages.replace("-", "--") if "--" not in pages else pages),
        ("doi", _verbatim(md.doi)),
    ]
    if md.arxiv_id:
        fields += [("eprint", _verbatim(md.arxiv_id)), ("archivePrefix", "arXiv")]
    fields.append(("url", _verbatim(md.url)))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields if value)
    return f"@{'article' if is_article else 'misc'}{{{key or cite_key(paper)},\n{body}\n}}\n"


def _plain(text: str) -> str:
    """書式のタグ（"CO<sub>2</sub>"）を除き、添字の字も普通の字にする（pdfLaTeX で読めない字を書かない）。"""
    return unicodedata.normalize("NFKC", strip_markup(text))


def _author(family: str, given: str) -> str:
    family, given = _escape(family), _escape(given)
    return f"{family}, {given}" if given else family


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _escape(text: str) -> str:
    """文章の項目: TeX の特殊文字をそのままの文字として出るようにし、改行などの制御文字は空白にする。"""
    return _SPECIAL.sub(lambda m: _REPLACEMENTS[m.group(0)], _CONTROL.sub(" ", text))


def _verbatim(text: str) -> str:
    """DOI・URL・arXiv ID: そのまま書く項目なので、エスケープせずに、項目を閉じたり命令になったりする文字を取り除く。"""
    return _UNSAFE_VERBATIM.sub("", text)
