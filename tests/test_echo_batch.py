"""Issue #3: 長いバッチを丸ごと原文のまま（英語のまま）返されたときの送り直し。

以前は、英語のまま返った項目が上限（3 件）を超えると 1 件も訳し直さず、再試行しても同じ組み合わせで
送り直すため、毎回同じ段落が英語のまま残っていた。段落はすべて作り物。
"""

import json
import logging

import pytest
from test_overlap import _SENTENCES, _counting_gemini

from spectra.translate import gemini as gemini_module
from spectra.translate.cache import TranslationCache
from spectra.translate.errors import TranslatorError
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
    # 残りの回数（5）以下の、半分ずつ小さくなる塊に分けて送り直す（以前は [20] で、20 件とも原文のまま）
    assert calls == [20, 10, 5, 3, 1, 1]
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


def test_resend_budget_is_shared_by_split_batches(monkeypatch):
    """件数が合わない応答で 2 件 + 2 件に分けたとき、どちらも英語のままなら、送り直しは 2 つの合計で上限まで。"""
    from test_translators import gemini, gemini_reply

    monkeypatch.setattr(gemini_module, "MAX_EXTRA_REQUESTS", 2)
    calls: list[int] = []

    def handler(req):
        items = json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        calls.append(len(items))
        if len(calls) == 1:
            return gemini_reply([{"id": 0, "text": "訳文。"}])  # 件数が合わない → 半分に分けて送り直す
        return gemini_reply([{"id": i, "text": it["text"]} for i, it in enumerate(items)])  # 英語のまま

    out = gemini(handler).translate(_SENTENCES[:4])
    assert calls[:2] == [4, 2]
    assert calls.count(1) == 2  # 分けた 2 つで共有しなければ 4 回
    assert out == [None] * 4


def _echo_then_error(status):
    """1 回目は原文のまま返し、2 回目以降は status（429・503）を返す Gemini を模す。"""
    import httpx
    from test_translators import gemini, gemini_reply

    calls: list[int] = []

    def handler(req):
        items = json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        calls.append(len(items))
        if len(calls) == 1:
            return gemini_reply([{"id": i, "text": it["text"] if i else "訳文。"} for i, it in enumerate(items)])
        return httpx.Response(status, json={"error": {"code": status, "status": "UNAVAILABLE", "message": "busy"}})

    return gemini(handler, auto_fallback=False), calls


def test_rate_limit_while_resending_keeps_the_first_answer():
    for status in (429, 503):
        t, calls = _echo_then_error(status)
        out = t.translate(_LONG_BATCH[:10])
        # 送り直しの 1 回目で止める。最初の応答（訳せた 1 件）は捨てず、バッチ全体を送り直さない
        assert calls == [10, 5], (status, calls)
        assert out == ["訳文。"] + [None] * 9


def test_malformed_answers_while_resending_count_against_the_limit():
    """送り直しの応答が件数の合わないものでも、分けて送るリクエストを上限から数える（際限なく分けない）。"""
    from test_translators import gemini, gemini_reply

    calls: list[int] = []

    def handler(req):
        items = json.loads(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        calls.append(len(items))
        if len(calls) == 1:
            return gemini_reply([{"id": i, "text": it["text"]} for i, it in enumerate(items)])  # 英語のまま
        if len(items) > 1:
            return gemini_reply([{"id": 0, "text": "訳文。"}])  # 件数が合わない
        return gemini_reply([{"id": 0, "text": "訳文。"}])

    out = gemini(handler).translate(_LONG_BATCH)
    assert calls[0] == 20 and len(calls) - 1 <= gemini_module.MAX_EXTRA_REQUESTS
    assert all(o is None or o == "訳文。" for o in out)


@pytest.mark.parametrize("limit", [1, 3, 5, 12])
def test_every_retry_makes_progress_when_the_model_echoes_batches_above_a_size(tmp_path, limit):
    """limit 件を超えるバッチは丸ごと原文のまま返すモデルでも、訳し直すたびに訳せた段落が増え、いずれ訳しきる。

    均等な塊（26 件なら 6, 6, 6, 6, 2）だと、塊が limit より大きいと毎回すべて原文のまま返り、
    何度訳し直しても進まなかった（Issue #3 と同じ症状）。
    """
    texts = [f"The example paragraph {i} describes how the observed brightness changes with latitude." for i in range(26)]
    t, calls = _echo_large_batches(limit)
    cache = TranslationCache(tmp_path / "cache.db")
    done: dict = {}
    for _ in range(40):
        before, sent = len(done), len(calls)
        try:
            done = translate_texts(texts, t, cache)
        except TranslatorError as e:
            done = getattr(e, "results", None) or {}
        assert len(calls) - sent <= 1 + gemini_module.MAX_EXTRA_REQUESTS  # 1 回の訳し直しで送る回数の上限
        if len(done) == len(texts):
            break
        assert len(done) > before, (limit, len(done))
    assert len(done) == len(texts)
