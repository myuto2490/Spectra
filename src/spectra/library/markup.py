"""書誌情報（題名・雑誌名・著者名）に含まれる HTML・JATS・MathML の書式のタグを除く。

Crossref の題名は、化学式の添字や学名の斜体を "HC<sub>5</sub>N" "<i>E. coli</i>" のようにタグで書くことがある。
PDF の XMP の題名は、それがエスケープされて "&lt;sub&gt;" になっていることがある。
添字・上付きは、すべての字に Unicode の添字の字があれば、それに置き換え（"CO₂" "10⁶"）、なければタグだけを除く。
"""

from __future__ import annotations

import html
import re
from functools import lru_cache

_SUB = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
_SUP = str.maketrans("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ")
_SUB_CHARS = set("0123456789+-=()aehijklmnoprstuvx")
_SUP_CHARS = set("0123456789+-=()in")

MAX_CHARS = 2_000  # 取り込む題名・雑誌名の長さの上限（同期で受け付ける題名の長さに合わせる）
_MAX_INPUT = 10_000  # strip_markup が調べる長さの上限（以前の版で保存した長い値も、表示のたびに長く調べない）

# 書式のタグ。"a < b" のような題名の中の不等号を消さないよう、知っている名前のタグだけを対象にする。
# 細工した入力で時間がかからないよう、どの繰り返しにも上限を付け、タグの中に "<" を含めない
_SIMPLE = r"sub|sup|i|b|em|strong|u|tt|sc|scp|small|big|italic|bold|underline|sub-?script|super-?script"
_TAG = re.compile(
    rf"<\s{{0,8}}/?\s{{0,8}}(?:(?:{_SIMPLE})\s{{0,8}}|br\s{{0,8}}/?\s{{0,8}}"
    r"|(?:span|font|a|math|inline-formula|named-content)(?:\s[^<>]{0,500})?"
    r"|(?:mml|jats|m):[\w.-]{1,64}(?:\s[^<>]{0,500})?)>",
    re.IGNORECASE,
)
# 添字・上付き。中身は字と、4 個までの入れ子のタグ（"<sub><i>x</i></sub>"）。入れ子のタグに添字・上付きのタグを
# 含めない（"H<sub>2</sub>O and CH<sub>4</sub>" を、1 つ目の開きから 2 つ目の閉じまでの 1 つの添字にしない）
_SCRIPT = re.compile(
    r"<\s{0,8}(sub|sup)\s{0,8}>([^<>]{0,100}(?:<(?!\s{0,8}/?\s{0,8}su[bp]\s{0,8}>)[^<>]{0,64}>[^<>]{0,100}){0,4})"
    r"<\s{0,8}/\s{0,8}\1\s{0,8}>",
    re.IGNORECASE,
)
_SPACES = re.compile(r"\s+")


@lru_cache(maxsize=4096)
def strip_markup(text: str) -> str:
    """書式のタグを除いた文字列。タグがなければ、そのまま返す（空白の整理もしない）。

    一覧の表示・並べ替えのたびに呼ぶので、結果を覚えておく。時間は入力の長さに比例する（長さにも上限がある）。
    """
    if "<" not in text and "&" not in text:
        return text
    text = text[:_MAX_INPUT]
    if "&lt;" in text.lower() or "&#60;" in text:  # エスケープされたタグ
        text = html.unescape(text)[:_MAX_INPUT]
    if not _TAG.search(text) and not _SCRIPT.search(text):
        return html.unescape(text) if "&" in text else text
    text = _TAG.sub("", _scripts(text))
    return _SPACES.sub(" ", html.unescape(text)).strip()


def _scripts(text: str) -> str:
    """添字・上付きのタグを、Unicode の添字の字（なければ中身の字）に置き換える。

    タグの前の空白は整形のためのものなので除く。後ろの空白は、前にも空白があり（整形）、続きが大文字か数字
    （"HC <sub>5</sub> N" の化学式の続き）なら除く。
    """
    out: list[str] = []
    pos = 0
    for m in _SCRIPT.finditer(text):
        head = text[pos : m.start()]
        kept = head.rstrip()
        before = len(kept) < len(head)
        end = m.end()
        while end < len(text) and text[end].isspace():
            end += 1
        inner = _TAG.sub("", m.group(2)).strip()
        chars, table = (_SUB_CHARS, _SUB) if m.group(1).lower() == "sub" else (_SUP_CHARS, _SUP)
        body = inner.translate(table) if inner and set(inner) <= chars else inner
        joined = before and end < len(text) and (text[end] in "0123456789(" or text[end].isupper())
        out += [kept, body, " " if end > m.end() and not joined else ""]
        pos = end
    out.append(text[pos:])
    return "".join(out)
