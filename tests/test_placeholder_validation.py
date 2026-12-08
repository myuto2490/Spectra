"""訳文が、原文の数式などの要素（<x id="N"/>）を落とした・取り違えたときは、使わずに訳し直す。

以前は、要素を落とした訳もそのまま使い（落ちた数式は段落の末尾に補われる）、キャッシュにも入れていた。
"""

import json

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


def test_a_mixed_up_translation_is_not_used_or_cached(tmp_path):
    cache = TranslationCache(tmp_path / "c.sqlite3")
    other = "This is another sentence."
    t = _Fixed({SRC: SWAPPED, other: "これは別の文である。"})
    results = translate_texts([SRC, other], t, cache)
    assert SRC not in results and other in results
    assert cache.get_many([cache_key("test", SRC)]) == {}


def test_a_mixed_up_translation_in_the_cache_is_translated_again(tmp_path):
    cache = TranslationCache(tmp_path / "c.sqlite3")
    cache.put_many({cache_key("test", SRC): SWAPPED})
    assert plan([SRC], "test", cache).pending == [SRC]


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


def test_gemini_gives_up_on_an_item_that_stays_mixed_up():
    t, _ = _gemini([{SRC: SWAPPED}])
    assert t.translate([SRC]) == [None]
