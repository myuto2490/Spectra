"""訳文の表記を日本語の論文として自然な形に整える。

- 全角括弧の内側の余分な空白を取る：「（ Moses, 1992 ）」→「（Moses, 1992）」
- 中身が英数字・記号だけの全角括弧は半角にする：「（Moses, 1992）」→「(Moses, 1992)」
  （半角括弧と和文の間には組版時に 1/4 em の空きが入る）
- 翻訳エンジンが数式などを MathML・HTML のタグで書いてしまった場合は、タグを取って中身だけ残す：
  「<math><mi>p</mi></math>」→「p」
- 翻訳エンジンの出力が崩れて生じる、結合文字（アクセント記号など）の連続を取り除く
"""

from __future__ import annotations

import re

_TAG = r'<x id="\d+"/>'
_INNER_SPACE_OPEN = re.compile(r"（[ 　]+")
_INNER_SPACE_CLOSE = re.compile(r"(?<![ 　])[ 　]+）")  # 空白の並びの先頭からだけ試す（長い空白で時間がかからないように）
# 中身に和文（かな・漢字・全角記号）を含まない全角括弧
_LATIN_PAREN = re.compile(r"（((?:[\x20-\x7E -ɏͰ-Ͽ‐-‧′-″−]|" + _TAG + r")+?)）")
# マークアップの上ではエスケープされている（&lt;mi&gt;）
_LEAKED_TAG = re.compile(
    r"&lt;/?(?:math|mi|mo|mn|ms|mtext|mrow|msub|msup|msubsup|mfrac|msqrt|mroot|mover|munder|munderover|mspace"
    r"|mstyle|mfenced|mtable|mtr|mtd|semantics|annotation|sub|sup|i|em|strong|span|br)\b(?:(?!&gt;).)*?/?&gt;",
    re.IGNORECASE,
)
_COMBINING_RUN = re.compile(r"[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]{3,}")


def is_degenerate(text: str) -> bool:
    """翻訳エンジンの出力が崩れている（結合文字が延々と続くなど）か。"""
    return _COMBINING_RUN.search(text) is not None


_TAG = re.compile(r"<[^<>]*>")  # タグの中に "<" を含めない（閉じない "<" が並ぶ入力で時間がかからないように）
_JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
# 訳す語を含まない部分：URL・DOI・メールアドレスと、論文の定型句（著作権表示・連絡先の見出し）
_NOT_WORDS = re.compile(
    r"(?:https?://|www\.)\S+|\bdoi:\s*\S+|\b10\.\d{4,}/\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\bsee front matter\b|\ball rights reserved\b|\bpublished by\b|\be-?mail(?: address(?:es)?)?\b"
    r"|\bcorresponding authors?\b",
    re.IGNORECASE,
)
# 保護要素で途切れた URL（"https:<x id="0"/>orcid.org<x id="1"/>0000-…"。"//" や "/" が数式として保護される）
# （タグの中に "<" を含めず、長さに上限を付ける。閉じない "<" が並ぶ入力で時間がかからないように）
_URL_WITH_TAGS = re.compile(r"(?:https?:|www\.)(?:<[^<>]{0,64}>|[^\s<>])*", re.IGNORECASE)
# 保護要素の括弧でまとめたメールアドレス（"{alice, bob}@example.org" の "{" "}" が保護される）
_EMAIL_WITH_TAGS = re.compile(r"<[^<>]{0,64}>[^<>@]{0,200}?<[^<>]{0,64}>\s*@[\w-]+(?:\.[\w-]+)+")
_WORD = re.compile(r"[A-Za-z]+")
_ENGLISH_WORD = re.compile(r"\b[a-z]{3,}\b")
# 数式によく出る、小文字の関数名・略号（英語の文の語としては数えない）
_MATH_WORDS = frozenset(
    {
        "min", "max", "sin", "cos", "tan", "sec", "csc", "cot", "sinh", "cosh", "tanh", "arcsin",
        "arccos", "arctan", "log", "exp", "lim", "sup", "inf", "det", "arg", "mod", "lat", "lon",
        "long", "deg", "rad", "sgn", "erf",
    }
)
# 英語の文によく出る機能語
_FUNCTION_WORDS = frozenset(
    {
        "a", "an", "the", "of", "in", "on", "at", "to", "for", "from", "by", "with", "as", "and",
        "or", "but", "nor", "is", "are", "was", "were", "be", "been", "being", "has", "have", "had",
        "this", "that", "these", "those", "which", "who", "whom", "whose", "it", "its", "we", "our",
        "they", "their", "than", "then", "there", "here", "not", "no", "can", "may", "might",
        "will", "would", "should", "could", "into", "onto", "over", "under", "between", "through",
        "during", "after", "before", "while", "where", "when", "also", "both", "each", "such",
        "only",
    }
)


# 参考文献の項目の形：「Surname, A. B.,」「A. B. Surname,」の著者名、出版年、ページ範囲・DOI
_REF_AUTHOR = re.compile(r"\b[A-Z][^\W\d_]+(?:[-'’ ][A-Z]?[^\W\d_]+)?,\s(?:[A-Z]\.\s?-?){1,3}")
_REF_AUTHOR_FIRST = re.compile(r"(?:\b[A-Z]\.\s?-?){1,3}\s?[A-Z][^\W\d_]+(?:-[A-Z][^\W\d_]+)?,")
_REF_YEAR = re.compile(r"\((?:19|20)\d{2}[a-z]?\)|\b(?:19|20)\d{2}[a-z]?\b")
# 誌名のあとの「, 巻, 始–終ページ」（", 12, 345–356" ", 115(3), E1–E9"）か DOI。
# 単位つきの数値の範囲（"10–20 um"）や年の範囲（"2019–2020"）は数えない
_REF_LOCATOR = re.compile(
    r"\bdoi:|\b10\.\d{4,}/|,\s[A-Z]?\d{1,4}(?:\(\d+\))?,\s[A-Z]?\d{1,6}[–-][A-Z]?\d{1,6}(?![\w–-])(?!\s?[a-zµμ°])",
    re.IGNORECASE,
)
# 医学誌（PLOS など）の著者名「姓 頭文字」（"Ioannidis JP," "Senn SJ (2001)"）と、「et al.」
_REF_AUTHOR_INITIALS = re.compile(r"\b[A-Z][^\W\d_]+(?:-[A-Z][^\W\d_]+)?\s[A-Z]{1,3}(?=,|\s\()|\bet al\.")
# 誌名の略記（"Phys. Rev." "Nat. Phys." "Ann. Stat." "Phys. Rev. A"）
_REF_JOURNAL = re.compile(r"\b[A-Z][a-z]{0,7}\.\s(?:[A-Z][a-z]{0,8}\.|[A-Z]\b)")
# 物理誌・Nature の形「誌名 巻, ページ (年)」。太字の巻は保護要素になる（"Nat. Phys. <x id="0"/>, 595 (2018)"）
_REF_LOCATOR_YEAR = re.compile(
    r"(?:<x id=\"\d+\"/>|\b\d{1,4}),?\s[A-Z]?\d{1,6}(?:[–-][A-Z]?\d{1,6})?(?:\([A-Z]\))?\s\((?:19|20)\d{2}\)"
)
# 「巻: 始–終ページ」（"Lancet 361: 865–872" "Neural Computation, 18:1527–1554"）
_REF_LOCATOR_COLON = re.compile(r"\b\d{1,4}(?:\(\d{1,4}\))?:\s?[A-Z]?\d{1,6}[–-][A-Z]?\d{1,6}\b")
# 項目の頭の番号（"19. "）
_REF_NUMBER = re.compile(r"^\s*\d{1,3}\.\s")
# 文らしさ：本文に出て、参考文献の書名にはほとんど出ない語。
# 1 人称・謝辞の語が 1 つでも、時制のある動詞・関係詞などが 2 種類以上あれば、参考文献とみなさない
_FIRST_PERSON = frozenset({"we", "our", "us", "thank", "thanks"})
_SENTENCE_WORDS = frozenset({"was", "were", "has", "have", "had", "been", "which", "these", "here", "found", "confirm"})


def looks_like_references(source: str) -> bool:
    """参考文献の項目（の並び）か。迷うときは偽（訳すべき側）にする。

    次をすべて満たすときだけ真：著者名の形（「姓, 頭文字.」「頭文字. 姓,」）が 2 つ以上、出版年、
    誌名のあとの「, 巻, 始–終ページ」か DOI があり、文らしい語（we, thank や、was, which など 2 種類以上）が無い。
    参考文献の項目は、翻訳エンジンが原文のまま返すことが多い（書名・誌名・人名は訳さない）。
    本文の引用（"(Moses, 1992; Romani et al., 1993)"）や、謝辞・観測の説明のように人名と数値の範囲を含む
    文は当てはまらない。
    """
    text = _TAG.sub(" ", source)
    if not _REF_YEAR.search(text) or not (_reference_locator(source, text) or _starts_with_authors(text)):
        return False
    words = {w.lower() for w in _WORD.findall(_NOT_WORDS.sub(" ", text))}
    return not (words & _FIRST_PERSON) and len(words & _SENTENCE_WORDS) < 2


def _authors(text: str) -> list[re.Match]:
    found = [*_REF_AUTHOR.finditer(text), *_REF_AUTHOR_FIRST.finditer(text), *_REF_AUTHOR_INITIALS.finditer(text)]
    return sorted(found, key=lambda m: m.start())


def reference_author_line(text: str) -> bool:
    """参考文献内の著者名の並び。番号付きの先頭行のほか、折り返しで頭文字から始まる行もある。"""
    head = " ".join(text[:160].split())
    authors = _authors(head)
    return len(authors) >= 2 or bool(authors and _REF_NUMBER.match(head))


def _reference_locator(source: str, text: str) -> bool:
    """著者名と、誌名のあとの巻・ページ（か DOI）がそろうか。

    途中で切れた項目（前の項目の書名の続きから始まる段落）は著者名が 1 つしか無いことがあるので、
    「誌名の略記 巻, ページ (年)」の形があれば、著者名の数は問わない。
    """
    if _REF_LOCATOR_YEAR.search(source) and _REF_JOURNAL.search(text):
        return True
    if not (_REF_LOCATOR.search(text) or _REF_LOCATOR_YEAR.search(source) or _REF_LOCATOR_COLON.search(text)):
        return False
    return len(_authors(text)) >= 2


def _starts_with_authors(text: str) -> bool:
    """段落が著者名の並び（3 人以上）で始まるか（"LeCun, Y., Boser, B., and Jackel, L. D. 書名. In CVPR, 2012."）。"""
    head = _REF_NUMBER.sub("", text.lstrip(), count=1)[:160]
    found = _authors(head)
    return len(found) >= 3 and found[0].start() == 0


def _words_part(source: str) -> str:
    """訳す語を数える部分：URL（保護要素で途切れたものも）・DOI・メールアドレス・定型句・タグを除いた文字列。"""
    return _NOT_WORDS.sub(" ", _TAG.sub(" ", _EMAIL_WITH_TAGS.sub(" ", _URL_WITH_TAGS.sub(" ", source))))


# 擬似コード・プログラムの行（"endif endfor"、行頭の "// コメント"）。訳さずにそのまま残してよい
_PSEUDOCODE = re.compile(r"\bend(?:for|if|while)\b|^\s*//")


def needs_translation(source: str) -> bool:
    """原文に、訳すべき英語の文（または見出し）が含まれるか。

    URL・DOI・メールアドレス・論文の定型句・タグを除いたうえで、次をどちらも満たすときだけ「英語」とみなす：
    - 数式の語（min, cos など）を除いた小文字の単語（3 文字以上）が 3 つ以上
    - 英字の語のうち小文字で始まる語が 4 割以上、または機能語（the, of, is など）が 4 種類以上
      （所属・住所・人名の並びは大文字で始まる語ばかりで、機能語も少ない）
    当てはまらないもの：DOI や URL だけの行、所属とメールアドレス、著作権表示、ORCID、数式の切れ端、
    固有名詞だけの見出しなど。翻訳エンジンが原文のまま返しても、訳せなかったことにはしない。
    """
    if looks_like_references(source) or _PSEUDOCODE.search(source):
        return False
    text = _words_part(source)
    prose = [w for w in _ENGLISH_WORD.findall(text) if w not in _MATH_WORDS]
    if len(prose) < 3:
        return False
    # 機能語（of, and, with, are など）のほかに、小文字の語がある。所属（"A and B are with Department of
    # Physics, University of …"）や人名の並びは、機能語のほかは大文字で始まる語ばかり
    if not any(w not in _FUNCTION_WORDS for w in prose):
        return False
    words = [w for w in _WORD.findall(text) if len(w) > 1]  # 人名の頭文字（J. K.）は数えない
    if sum(1 for w in words if w[0].islower()) / len(words) >= 0.4:
        return True
    return len({w.lower() for w in words} & _FUNCTION_WORDS) >= 4


SHORT_PHRASE_WORDS = 6


def is_short_phrase(source: str) -> bool:
    """語が SHORT_PHRASE_WORDS 個に満たない短い語句か（見出し・図表の中の語・記号の説明など。文の段落ではない）。"""
    return len([w for w in _WORD.findall(_words_part(source)) if len(w) > 1]) < SHORT_PHRASE_WORDS


_ANY_WORD = re.compile(r"[A-Za-z]{3,}")


def has_words(source: str) -> bool:
    """URL・DOI・メールアドレス・定型句・タグを除いて、訳せそうな語（3 文字以上）が 1 つでもあるか。

    数式の語（min, cos など）と、すべて大文字の略語（DOI, NASA など）は数えない。
    "Introduction" や "2. Related Work" のような見出しは語があるので True。
    """
    text = _words_part(source)
    return any(w.lower() not in _MATH_WORDS and not w.isupper() for w in _ANY_WORD.findall(text))


def looks_untranslated(source: str, translated: str) -> bool:
    """訳文が英語のまま（かなも漢字も無い）で、原文が訳すべき英語の文（needs_translation）だったか。

    翻訳エンジンが原文をそのまま返すことがある。そのまま使うと、訳されないまま「訳した」ことになる。
    固有名詞だけの見出し（"NASA Ames"）や URL・DOI だけの行などは、原文のまま返っても当てはまらない。
    """
    if _JAPANESE.search(translated):
        return False
    return needs_translation(source)


def normalize_translation(markup: str) -> str:
    text = _LEAKED_TAG.sub("", markup)
    text = _COMBINING_RUN.sub("", text)
    text = _INNER_SPACE_OPEN.sub("（", text)
    text = _INNER_SPACE_CLOSE.sub("）", text)
    return _LATIN_PAREN.sub(lambda m: "(" + m.group(1).strip() + ")", text)
