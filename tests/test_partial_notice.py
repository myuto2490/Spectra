"""訳せなかった段落の注意：本物の英語だけを数え、本文と短い語句を分けて伝える。英語のまま返った文は強く頼み直す。

文はすべて合成（実在の論文の文ではない）。ネットワークは使わない（MockTransport）。
"""

import json

import httpx
import pymupdf
import pytest

from spectra.core.analysis import analyze_document
from spectra.core.models import BlockKind, Segment, SkipReason
from spectra.core.options import AnalysisOptions
from spectra.core.pipeline import TranslationJob, untranslated_notice
from spectra.core.textnorm import looks_like_references, needs_translation
from spectra.translate.dummy import DummyTranslator
from spectra.translate.gemini import INSIST_RULE, MAX_EXTRA_REQUESTS, GeminiTranslator

PROSE = "We show that the proposed filter removes most of the noise while keeping the edges of the images sharp."


def test_bold_author_lines_do_not_end_references():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 120), "References", fontname="hebo", fontsize=13)
    page.insert_text((60, 155), "3. Doe AB, Roe C, Lane J,", fontname="hebo", fontsize=10)
    page.insert_text((75, 185), "Poe T, Howe Z, Smith R.", fontname="hebo", fontsize=10)
    page = doc.new_page()
    reference = "The stability of the proposed method in a changing environment."
    page.insert_text((75, 120), reference, fontsize=10)
    page.insert_text((60, 155), "4. Supplementary methods", fontname="hebo", fontsize=13)
    page.insert_text((60, 190), PROSE, fontsize=10)

    job = TranslationJob(doc.tobytes(), DummyTranslator())
    first, second = job.analyze().pages
    assert first.decisions[0].translate
    assert len(first.decisions) == 3
    assert all(d.skip == SkipReason.REFERENCES for d in first.decisions[1:])
    assert second.decisions[0].skip == SkipReason.REFERENCES
    assert all(d.translate for d in second.decisions[1:])
    assert analyze_document(doc, AnalysisOptions(skip_references=False)).pages[1].decisions[0].translate

    result = job.run()
    assert result.untranslated == 0 and result.qa.ok
    out = pymupdf.open(stream=result.pdf, filetype="pdf")
    assert reference in out[1].get_text() and "擬似" in out[1].get_text()


def test_missing_heading_has_a_reason_but_accepted_original_does_not(paper_path):
    class MissingHeading(DummyTranslator):
        def _translate_batch(self, texts):
            return [None if "Introduction" in t else t if "Abstract" in t else self._fake(t) for t in texts]

    result = TranslationJob(paper_path, MissingHeading()).run()
    assert result.untranslated == 1
    assert any("短い語句 1 個" in w and "該当ページ：1" in w for w in result.warnings)


# -- 参考文献の行・擬似コードは、原文のまま返っても訳し漏れではない ----------------------------


@pytest.mark.parametrize(
    "text",
    [
        # 物理誌の形。太字の巻は保護要素になり、項目の途中から始まる
        'tering of slow widgets in a lattice. Phys. Rev. Lett. <x id="0"/>, 123456 (2015). <x id="1"/> Doe, J. et al.'
        " Measuring the drift of synthetic gadgets",
        'random synthetic circuits. Nat. Phys. <x id="0"/>, 321 (2018). <x id="1"/> Roe, R. Synthetic states. Found. Phys.',
        # 医学誌の形「姓 頭文字 (年) 書名. 誌名 巻: ページ」
        "Doe JA, Roe RB, et al. (2004) Reporting synthetic outcomes in imaginary trials: A comparison of methods. "
        "Synth Med 12: 345–356. 8. Poe EA (2003) Another imaginary study.",
        # 機械学習の会議の形「姓, 頭文字., 姓, 頭文字., and 姓, 頭文字. 書名. In 会議, 年.」
        "Doe, J., Roe, R., and Poe, E. A. Learning synthetic features with imaginary networks for testing. In CVPR, 2012.",
        "12. Doe, J., Roe, R. B. &amp; Poe, E. Synthetic models for imaginary protein design. in Proc. Synth. Conf. 2019.",
    ],
)
def test_reference_fragments_are_references(text):
    assert looks_like_references(text)
    assert not needs_translation(text)


@pytest.mark.parametrize(
    "text",
    [
        'total := total + <x id="0"/> (mod <x id="1"/> endif endfor',
        '// enumerate the missing values and go to the right branch <x id="0"/> in sorted(<x id="1"/>)',
    ],
)
def test_pseudocode_is_not_english_prose(text):
    assert not needs_translation(text)


@pytest.mark.parametrize(
    "text",
    [
        PROSE,
        # 本文の引用（著者名と年）があっても本文
        "Previous work (Doe et al., 2019; Roe and Poe, 2020) trained the model on synthetic data, which was then"
        " evaluated on a held-out set of 1,000 images.",
        "Following Doe, J. and Roe, R. (2012), we initialise the weights randomly and train the network for 30 epochs.",
        # 本文中の「巻: ページ」に似た数値（時刻・比）
        "The ratio was 3: 12–15 in the first trial, and the measurements were repeated at 10:30 every day.",
        "5.3 Custom caching of tensor buffers",  # 見出し
        "Total compute used for training the model",  # 図の中の語でも、英語の語句は訳すべき側
    ],
)
def test_real_english_still_needs_translation(text):
    assert needs_translation(text)


# -- 注意の文言 -----------------------------------------------------------------------


def _seg(kind: BlockKind, source: str) -> Segment:
    return Segment(id="s", kind=kind, source=source, runs={}, regions=[])


def test_notice_counts_prose_and_short_phrases_separately():
    left = [
        _seg(BlockKind.BODY, PROSE),
        _seg(BlockKind.BODY, PROSE + " Again."),
        _seg(BlockKind.HEADING, "3.2 Results on synthetic data sets"),
        _seg(BlockKind.BODY, "Total compute used for training"),
        _seg(BlockKind.BODY, "ACME Corp., Springfield"),  # 固有名詞だけ
        _seg(BlockKind.BODY, '<x id="0"/> = 0.5'),  # 記号だけ
    ]
    notice = untranslated_notice(left)
    assert "本文の 2 段落が、訳されずに原文のまま残っています" in notice
    assert "短い語句 2 個" in notice


def test_only_short_phrases_left_are_reported_as_phrases():
    notice = untranslated_notice(
        [_seg(BlockKind.HEADING, "3.2 Results on synthetic data sets")], "無料枠の上限に達しました"
    )
    assert notice.startswith("無料枠の上限に達しました。")
    assert "短い語句 1 個が、訳されずに原文のまま残っています" in notice and "本文" not in notice


def test_no_notice_when_only_names_symbols_or_references_are_left():
    left = [
        _seg(BlockKind.BODY, "ACME Corp., Springfield"),
        _seg(BlockKind.BODY, '<x id="0"/> = 0.5'),
        _seg(BlockKind.BODY, "Doe, J., Roe, R., and Poe, E. A. Learning synthetic features. In CVPR, 2012."),
    ]
    assert untranslated_notice(left) == ""


def test_stopping_midway_always_reports_what_was_left():
    """途中で止まった（無料枠の超過など）ときは、送ってもいない段落も残るので、絞り込まずにすべて数える。"""
    left = [
        _seg(BlockKind.HEADING, "Related Work"),
        _seg(BlockKind.HEADING, "Introduction"),
        _seg(BlockKind.BODY, PROSE),
    ]
    notice = untranslated_notice(left, "無料枠の 1 日あたりの上限に達しました")
    assert notice.startswith("無料枠の 1 日あたりの上限に達しました。")
    assert "本文の 1 段落" in notice and "短い語句 2 個" in notice
    assert untranslated_notice(left[:2], "無料枠の 1 日あたりの上限に達しました") != ""


# -- 英語のまま返った文は、強い指示で 1 回だけ頼み直す -----------------------------------------


def _reply(items):
    body = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(items, ensure_ascii=False)}]}, "finishReason": "STOP"}
        ]
    }
    return httpx.Response(200, json=body)


def _translator(handler) -> GeminiTranslator:
    t = GeminiTranslator("gkey", client=httpx.Client(transport=httpx.MockTransport(handler)), auto_fallback=False)
    t.sleep = lambda s: None
    return t


def _handler(calls, translate_when_insisted=True):
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        insisted = INSIST_RULE in body["systemInstruction"]["parts"][0]["text"]
        items = json.loads(body["contents"][0]["parts"][0]["text"])
        calls.append((insisted, len(items)))
        out = [
            {
                "id": it["id"],
                "text": "訳した文。" if (insisted and translate_when_insisted) or it["text"] != PROSE else it["text"],
            }
            for it in items
        ]
        return _reply(out)

    return handler


def test_echoed_sentence_is_asked_again_firmly():
    calls = []
    t = _translator(_handler(calls))
    assert t.translate([PROSE, "Another synthetic sentence that we translate without trouble."]) == ["訳した文。"] * 2
    assert calls[-1] == (True, 1)  # 最後の 1 件だけ、強い指示で
    assert sum(1 for insisted, _ in calls if insisted) == 1
    assert len(calls) - 1 <= MAX_EXTRA_REQUESTS


def test_still_english_after_insisting_stays_untranslated():
    calls = []
    t = _translator(_handler(calls, translate_when_insisted=False))
    assert t.translate([PROSE]) == [None]
    assert sum(1 for insisted, _ in calls if insisted) == 1
    assert len(calls) - 1 <= MAX_EXTRA_REQUESTS


@pytest.mark.parametrize("status", [429, 503])
def test_failure_while_insisting_does_not_fail_the_batch(status):
    """強い指示での送り直しは「おまけ」。失敗しても、最初の答え（訳せなかった）で終える。"""
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        if INSIST_RULE in body["systemInstruction"]["parts"][0]["text"]:
            calls.append("insist")
            return httpx.Response(status, json={"error": {"status": "UNAVAILABLE"}})
        calls.append("first")
        items = json.loads(body["contents"][0]["parts"][0]["text"])
        return _reply([{"id": it["id"], "text": it["text"]} for it in items])

    t = _translator(handler)
    t.retry_delays = ()
    assert t.translate([PROSE]) == [None]
    assert calls == ["first", "insist"]


def test_insisting_does_not_change_the_cache_namespace():
    t = _translator(_handler([]))
    before = t.cache_namespace()
    t.translate([PROSE])
    assert t.cache_namespace() == before
