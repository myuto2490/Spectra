"""Issue #3: 長いバッチを丸ごと原文のまま（英語のまま）返されたときの送り直し。

以前は、英語のまま返った項目が上限（3 件）を超えると 1 件も訳し直さず、再試行しても同じ組み合わせで
送り直すため、毎回同じ段落が英語のまま残っていた。段落はすべて作り物。
"""

import json
import logging

from test_overlap import _SENTENCES, _counting_gemini

from spectra.translate import gemini as gemini_module
from spectra.translate.cache import TranslationCache
from spectra.translate.service import translate_texts


def test_many_items_back_in_english_are_not_retried_one_by_one():
    t, calls = _counting_gemini(lambda text, n: text)  # すべて英語のまま返す
    out = t.translate(_SENTENCES)
    # 1 件ずつ（1 + 10 回）は送らない。小さく分けて送り直すのは、1 バッチにつき MAX_EXTRA_REQUESTS 回まで
    assert calls[0] == 10 and len(calls) - 1 <= gemini_module.MAX_EXTRA_REQUESTS
    assert out == [None] * 10


_LONG_BATCH = [f"The example paragraph {i} describes how the observed brightness changes with latitude." for i in range(20)]


def _echo_large_batches(limit):
    """limit 件より多いバッチは原文のまま返し、それ以下なら訳す Gemini を模す。"""
    from test_translators import gemini, gemini_reply

    calls: list[int] = []

    def handler(req):
        items = json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        calls.append(len(items))
        echo = len(items) > limit
        return gemini_reply([{"id": i, "text": it["text"] if echo else f"訳文 {i}。"} for i, it in enumerate(items)])

    return gemini(handler), calls


def test_whole_batch_echo_is_resent_in_smaller_batches():
    t, calls = _echo_large_batches(10)
    out = t.translate(_LONG_BATCH)
    assert calls == [20, 10, 10]  # 以前は [20] で、20 件とも原文のまま
    assert all(o and o.startswith("訳文") for o in out)


def test_whole_batch_echo_is_resolved_on_retry_from_the_service(tmp_path):
    t, calls = _echo_large_batches(5)
    cache = TranslationCache(tmp_path / "cache.db")
    done = translate_texts(_LONG_BATCH, t, cache)
    assert len(calls) - 1 <= gemini_module.MAX_EXTRA_REQUESTS
    assert len(done) > 0  # 1 回目で訳せた段落はキャッシュに入る
    # 再試行（同じ論文を訳し直す）では、残りの段落だけを送り、さらに小さく分けて訳しきる
    for _ in range(3):
        done = translate_texts(_LONG_BATCH, t, cache)
    assert len(done) == len(_LONG_BATCH)


def test_echo_is_logged_with_counts_but_without_text(caplog):
    t, _calls = _counting_gemini(lambda text, n: text)
    with caplog.at_level(logging.WARNING, logger="spectra.translate.gemini"):
        t.translate(_LONG_BATCH)
    first = caplog.records[0].getMessage()
    assert "20 of 20" in first and "echoed 20" in first and "whole batch" in first
    assert not any("example paragraph" in r.getMessage() for r in caplog.records)  # 段落の中身はログに出さない
