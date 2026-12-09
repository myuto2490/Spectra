"""著者名と ORCID の URL だけの段落は、原文のまま返っても「訳せなかった」にしない。

URL の "//" や "/" が数式として保護され、"https:<x id="0"/>orcid.org<x id="1"/>…" と途切れると、URL として
除かれず、"https" "orcid" "org" が小文字の英単語として数えられ、訳すべき英語の段落と判定されていた。
翻訳エンジンが原文のまま返すと、「一部の段落を翻訳できませんでした」と出ていた。
"""

from spectra.core.textnorm import has_words, looks_untranslated, needs_translation
from spectra.translate.cache import TranslationCache, cache_key
from spectra.translate.service import translate_texts

ORCID = (
    'Alice Example https:<x id="0"/>orcid.org<x id="1"/>0000-0001-2345-6789 '
    'Bob Sample https:<x id="2"/>orcid.org<x id="3"/>0000-0002-3456-7890 '
    'Carol Placeholder https:<x id="4"/>orcid.org<x id="5"/>0000-0003-4567-8901'
)


def test_names_and_broken_orcid_links_need_no_translation():
    assert not needs_translation(ORCID)
    assert not looks_untranslated(ORCID, ORCID)


def test_a_sentence_with_a_broken_link_still_needs_translation():
    text = 'The data are available at https:<x id="0"/>example.org<x id="1"/>data and were reduced with the usual pipeline.'
    assert needs_translation(text)
    assert has_words(text)


def test_an_echoed_orcid_line_counts_as_done(tmp_path):
    class Echo:
        def cache_namespace(self):
            return "test"

        def batches(self, texts):
            return [texts]

        def translate(self, texts):
            return list(texts)

    cache = TranslationCache(tmp_path / "c.sqlite3")
    assert translate_texts([ORCID], Echo(), cache) == {ORCID: ORCID}
    assert cache.get_many([cache_key("test", ORCID)]) == {cache_key("test", ORCID): ORCID}
