"""崩れた保護要素のタグを訳文に描かない。訳文の行が入らない枠を、空白のまま残さない。

翻訳エンジンが '<x id="8`/>' のように引用符を崩して返すと、タグと読めずに本文の文字として描かれていた。
複数のページにまたがる段落で、訳文が原文より短いと、後ろのページの枠に 1 行も入らず、原文を消した跡が
空白になっていた（注意も出なかった）。
"""

import pytest

from spectra.core.fontbook import FontBook
from spectra.core.layout import Frame, layout
from spectra.core.markup import parse, placeholders_match
from spectra.core.models import Align, TextStyle
from spectra.translate.cache import TranslationCache, cache_key
from spectra.translate.gemini import _escape_text
from spectra.translate.service import translate_texts

SRC = 'The flow <x id="7"/> is obtained by solving <x id="8"/> for all times.'


def _tokens(answer):
    """Gemini の答え（生の文字列）を、受け取ったときと同じ形にしてから parse する。"""
    return [t.run_id if t.run_id is not None else t.text for t in parse(_escape_text(answer), {7, 8})]


@pytest.mark.parametrize("tag", ['<x id="8`/>', "<x id=“8”/>", "<x id=‘8’/>", "<x id=＂8＂/>"])
def test_a_tag_with_broken_quotes_is_read_as_the_formula(tag):
    answer = f'流れ <x id="7"/> は、すべての時刻で {tag} を解いて得られる。'
    assert _tokens(answer) == ["流れ ", 7, " は、すべての時刻で ", 8, " を解いて得られる。"]
    assert placeholders_match(SRC, _escape_text(answer))


def test_tag_debris_is_not_drawn_and_counts_as_a_mismatch():
    """読めなかったタグの残骸（エスケープされた "&lt;x id=…&gt;"）は描かず、要素の合わない訳として扱う。"""
    answer = '流れ <x id="7"/> は、すべての時刻で &lt;x id="8"/&gt; を解いて得られる。'
    tokens = _tokens(answer)
    assert not any("x id" in t for t in tokens if isinstance(t, str))
    assert tokens[-1] == 8  # 数式は末尾に補う
    assert not placeholders_match(SRC, _escape_text(answer))


def test_a_translation_with_tag_debris_is_not_cached(tmp_path):
    answer = _escape_text('流れ <x id="7"/> は、すべての時刻で &lt;x id="8"/&gt; を解いて得られる。')

    class Fixed:
        def cache_namespace(self):
            return "test"

        def batches(self, texts):
            return [texts]

        def translate(self, texts):
            return [answer for _ in texts]

    cache = TranslationCache(tmp_path / "c.sqlite3")
    assert translate_texts([SRC], Fixed(), cache) == {SRC: answer}
    assert cache.get_many([cache_key("test", SRC)]) == {}


def test_plain_less_than_signs_in_the_text_are_kept():
    assert _tokens('a が b より小さい（a < b）。<x id="7"/><x id="8"/>')[0] == "a が b より小さい（a < b）。"


@pytest.fixture(scope="module")
def fonts():
    return FontBook()


def _frame(page, y0, y1):
    st = TextStyle(size=10.0, color=0, bold=False, serif=True, line_pitch=12.0, first_indent=0.0, align=Align.JUSTIFY)
    return Frame(page, (100.0, y0, 400.0, y1), st)


def test_a_short_translation_still_reaches_the_next_page(fonts):
    """前のページの 3 行と次のページの 4 行にまたがる段落。訳文が 2 行でも、次のページの枠を空けない。"""
    frames = [_frame(0, 700.0, 736.0), _frame(1, 100.0, 148.0)]
    r = layout(parse("これは短い訳である。" * 8, set()), {}, frames, fonts, text_scale=1.0)
    assert r.fits
    assert sorted({page for page, _ in r.used}) == [0, 1]


def test_frames_right_below_each_other_are_filled_in_order(fonts):
    """同じページですぐ下に続く枠は、これまでどおり上から詰める（段落の途中に空きを作らない）。"""
    frames = [_frame(0, 100.0, 148.0), _frame(0, 148.0, 196.0)]
    r = layout(parse("これは短い訳である。" * 3, set()), {}, frames, fonts, text_scale=1.0)
    assert r.fits and [page for page, _ in r.used] == [0] and r.used[0][1][1] < 110.0


def test_nothing_to_draw_keeps_the_original(fonts):
    r = layout(parse('<x id="9"/>', set()), {}, [_frame(0, 100.0, 148.0)], fonts)
    assert not r.fits and r.placed == []


def _fraction():
    from spectra.core.models import InlinePiece, InlineRun

    num = InlinePiece("a", 0.7, 0.6, True, False, 0, True, dx_ratio=0.0)
    den = InlinePiece("b", 0.7, -0.5, True, False, 0, True, dx_ratio=0.0)
    return InlineRun((num, den), width_ratio=0.6)


def test_the_size_is_chosen_from_all_frames_together(fonts):
    """分数で行間を広げる段落が 2 ページにまたがる。1 つ目の枠に詰めて小さくせず、両方の枠を使って組む。"""
    frames = [_frame(0, 700.0, 736.0), _frame(1, 100.0, 136.0)]
    runs = {i: _fraction() for i in range(5)}
    text = "".join(f'これは分数を含む訳文の一部である <x id="{i}"/> 。' for i in range(5))
    r = layout(parse(text, set(runs)), runs, frames, fonts, text_scale=1.0)
    assert r.fits and sorted({page for page, _ in r.used}) == [0, 1]
    assert r.scale > 0.9
