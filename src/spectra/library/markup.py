"""書誌情報（題名・雑誌名・著者名）に含まれる HTML・JATS・MathML の書式のタグを除く。

Crossref の題名は、化学式の添字や学名の斜体を "HC<sub>5</sub>N" "<i>E. coli</i>" のようにタグで書くことがある。
PDF の XMP の題名は、それがエスケープされて "&lt;sub&gt;" になっていることがある。
添字・上付きは、すべての字に Unicode の添字の字があれば、それに置き換え（"CO₂" "10⁶"）、なければタグだけを除く。
"""

from __future__ import annotations

import html
import re

_SUB = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
_SUP = str.maketrans("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ")
_SUB_CHARS = set("0123456789+-=()aehijklmnoprstuvx")
_SUP_CHARS = set("0123456789+-=()in")

# 書式のタグ。"a < b" のような題名の中の不等号を消さないよう、知っている名前のタグだけを対象にする
_SIMPLE = r"sub|sup|i|b|em|strong|u|tt|sc|scp|small|big|italic|bold|underline|sub-?script|super-?script"
_TAG = re.compile(
    rf"<\s*/?\s*(?:(?:{_SIMPLE})\s*|br\s*/?\s*|(?:span|font|a|math|inline-formula|named-content)(?:\s[^<>]*)?"
    r"|(?:mml|jats|m):[\w.-]+(?:\s[^<>]*)?)>",
    re.IGNORECASE,
)
# 添字・上付き。タグの前の空白（"HC <sub>5</sub> N" のような整形の空白）も含める
_SCRIPT = re.compile(r"(\s*)<\s*(sub|sup)\s*>(.*?)<\s*/\s*\2\s*>(\s*)", re.IGNORECASE | re.DOTALL)
_SPACES = re.compile(r"\s+")


def strip_markup(text: str) -> str:
    """書式のタグを除いた文字列。タグがなければ、そのまま返す（空白の整理もしない）。"""
    if "<" not in text and "&" not in text:
        return text
    if "&lt;" in text.lower() or "&#60;" in text:  # エスケープされたタグ
        text = html.unescape(text)
    if not _TAG.search(text) and not _SCRIPT.search(text):
        return html.unescape(text) if "&" in text else text
    text = _SCRIPT.sub(_script, text)
    text = _TAG.sub("", text)
    return _SPACES.sub(" ", html.unescape(text)).strip()


def _script(m: re.Match) -> str:
    before, kind, inner, after = m.group(1), m.group(2).lower(), _TAG.sub("", m.group(3)).strip(), m.group(4)
    chars, table = (_SUB_CHARS, _SUB) if kind == "sub" else (_SUP_CHARS, _SUP)
    body = inner.translate(table) if inner and set(inner) <= chars else inner
    # 添字の前の空白は整形のためのもの。後ろの空白は、前にも空白があり（整形）、続きが大文字か数字（化学式の続き）なら除く
    keep_after = after and not (before and m.end() < len(m.string) and re.match(r"[A-Z0-9(]", m.string[m.end()]))
    return body + (" " if keep_after else "")
