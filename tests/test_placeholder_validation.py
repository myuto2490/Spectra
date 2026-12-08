"""訳文が、原文の数式などの要素（<x id="N"/>）を落とした・取り違えたときは、訳し直す。

訳し直しても合わなければ、英語で残すより訳を優先して使い（parse が要素を直して描く）、キャッシュには入れない。
以前は、要素を落とした訳もそのまま使い（落ちた数式は段落の末尾に補われる）、キャッシュにも入れていた。
"""

import json
import logging

import httpx

from spectra.translate.cache import TranslationCache, cache_key
from spectra.translate.gemini import GeminiTranslator
from spectra.translate.service import plan, translate_texts

SRC = 'Starting at <x id="10"/>, the solution <x id="14"/> on <x id="15"/> is fine.'
GOOD = '<x id="15"/> 上で <x id="10"/> から出発する解 <x id="14"/> は良い。'
SWAPPED = '<x id="10"/> 上で <x id="10"/> から出発する解 <x id="14"/> は良い。'  # 15 の代わりに 10


def test_placeholders_must_be_used_once_each():
    from spectra.core.markup import placeholders_match

    assert placeholders_match(SRC, GOOD)
    assert not placeholders_match(SRC, SWAPPED)  # 取り違え（10 を 2 回、15 が無い）
    assert not placeholders_match(SRC, '<x id="10"/> から出発する解 <x id="14"/> は良い。')  # 落とした
    assert not placeholders_match(SRC, GOOD + ' <x id="3"/>')  # 原文に無い id
    assert placeholders_match("No formulas here.", "数式は無い。")


def test_placeholders_are_counted_in_every_form_parse_accepts():
    """parse が受け付ける書き方（空白、一重引用符、引用符なし、閉じタグ、大文字）も、同じ要素として数える。"""
    from spectra.core.markup import placeholders_match

    src = 'The energy <x id="1"/> decays.'
    for form in ('<x id="1" />', "<x id='1'/>", "<x id=1/>", '<x id="1"></x>', '<X ID="1"/>'):
        assert placeholders_match(src, f"エネルギー {form} は減衰する。"), form
        assert not placeholders_match(src, f"エネルギー {form} は {form} のように減衰する。"), form


class _Fixed:
    """決まった訳を返す翻訳エンジン（キャッシュの名前空間だけを持つ）。"""

    def __init__(self, answers):
        self.answers = answers
        self.sent = []

    def cache_namespace(self):
        return "test"

    def batches(self, texts):
        return [texts]

    def translate(self, texts):
        self.sent.append(list(texts))
        return [self.answers[t] for t in texts]


def test_a_mixed_up_translation_is_used_but_not_cached(tmp_path, caplog):
    cache = TranslationCache(tmp_path / "c.sqlite3")
    other = "This is another sentence."
    t = _Fixed({SRC: SWAPPED, other: "これは別の文である。"})
    with caplog.at_level(logging.WARNING):
        results = translate_texts([SRC, other], t, cache)
    assert results == {SRC: SWAPPED, other: "これは別の文である。"}  # 英語で残さない
    assert cache.get_many([cache_key("test", SRC)]) == {}  # 次の翻訳で訳し直す
    assert "1 item(s) with missing or mixed-up placeholders" in caplog.text
    assert "エネルギー" not in caplog.text and "Starting" not in caplog.text  # 段落の中身は出さない


def test_only_mixed_up_translations_still_count_as_translated(tmp_path):
    """訳せた段落がすべて要素の合わない訳でも、「訳せた段落が 0」（NoValidResponseError）にしない。"""
    src = 'The energy <x id="1"/> decays as <x id="2"/> when the time grows.'
    bad = 'エネルギー <x id="1"/> は、時間とともに <x id="1"/> のように減衰する。'
    results = translate_texts([src], _Fixed({src: bad}), TranslationCache(tmp_path / "c.sqlite3"))
    assert results == {src: bad}


def test_a_mixed_up_translation_in_the_cache_is_translated_again(tmp_path):
    cache = TranslationCache(tmp_path / "c.sqlite3")
    cache.put_many({cache_key("test", SRC): SWAPPED})
    assert plan([SRC], "test", cache).pending == [SRC]
    t = _Fixed({SRC: GOOD})
    assert translate_texts([SRC], t, cache) == {SRC: GOOD}
    assert t.sent == [[SRC]]
    assert cache.get_many([cache_key("test", SRC)]) == {cache_key("test", SRC): GOOD}


def test_a_mixed_up_cached_translation_is_used_when_it_cannot_be_redone(tmp_path):
    """キャッシュにある要素の合わない訳は、訳し直せなかった（英語のまま・答えが無い）ときに使う。"""
    for answer in (None, SRC):
        cache = TranslationCache(tmp_path / f"c{answer is None}.sqlite3")
        cache.put_many({cache_key("test", SRC): SWAPPED})
        assert translate_texts([SRC], _Fixed({SRC: answer}), cache) == {SRC: SWAPPED}


def _gemini(answers: list[dict[int, str]]):
    """呼ばれるたびに answers の次の答え（項目の id → 訳）を返す Gemini。"""
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        items = json.loads(body["contents"][0]["parts"][0]["text"])
        calls.append([it["text"] for it in items])
        answer = answers[min(len(calls), len(answers)) - 1]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        [{"id": it["id"], "text": answer[it["text"]]} for it in items],
                                        ensure_ascii=False,
                                    )
                                }
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    t = GeminiTranslator("gkey", client=httpx.Client(transport=httpx.MockTransport(handler)))
    t.sleep = lambda s: None
    return t, calls


def test_gemini_resends_an_item_with_mixed_up_placeholders():
    other = "This is another sentence."
    t, calls = _gemini([{SRC: SWAPPED, other: "これは別の文である。"}, {SRC: GOOD}])
    out = t.translate([SRC, other])
    assert out == [GOOD, "これは別の文である。"]
    assert calls[1] == [SRC]  # 取り違えた項目だけを送り直す


def test_gemini_uses_an_item_that_stays_mixed_up():
    """送り直しても要素が合わない項目は、英語で残さず、その訳を返す（呼び出し側はキャッシュに入れない）。"""
    t, _ = _gemini([{SRC: SWAPPED}])
    assert t.translate([SRC]) == [SWAPPED]
    other = "This is another sentence."
    t, calls = _gemini([{SRC: SWAPPED, other: "これは別の文である。"}])
    assert t.translate([SRC, other]) == [SWAPPED, "これは別の文である。"]
    assert len(calls) > 1  # 送り直してはいる


def test_gemini_keeps_the_mixed_up_item_when_the_resend_comes_back_in_english():
    other = "This is another sentence."
    t, _ = _gemini([{SRC: SWAPPED, other: "これは別の文である。"}, {SRC: SRC}])
    assert t.translate([SRC, other]) == [SWAPPED, "これは別の文である。"]
