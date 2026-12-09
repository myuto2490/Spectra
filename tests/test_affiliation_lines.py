"""著者の所属とメールアドレスだけの段落は、原文のまま返っても「訳せなかった」にしない。

所属（"A and B are with Department of …, University of …"）は、機能語（are, with, of, and）のほかは大文字で
始まる語ばかりで、訳す語が実質的に無い。機能語を英語の文の語として数えていたため、訳すべき英語の段落と
判定され、翻訳エンジンが原文のまま返すと「一部の段落を翻訳できませんでした」と出ていた。
括弧でまとめたメールアドレス（"{alice, bob}@example.org"）は、括弧が保護されて途切れ、利用者名が小文字の
英単語として数えられていた。
"""

import pytest

from spectra.core.textnorm import looks_untranslated, needs_translation

AFFILIATION = (
    "A. Example, B. Sample and C. Placeholder are with Department of Physics, Faculty of Science, Example University."
)
WITH_EMAIL = (
    "D. Sample is with School of Engineering, Example Institute of Technology, 1-2-3 Somewhere, Japan. "
    'E-mail: <x id="0"/>alice, bob, carol<x id="1"/>@mail.example.ac.jp'
)


@pytest.mark.parametrize("line", [AFFILIATION, WITH_EMAIL])
def test_affiliation_lines_need_no_translation(line):
    assert not needs_translation(line)
    assert not looks_untranslated(line, line)


@pytest.mark.parametrize(
    "sentence",
    [
        "which can be rewritten as",
        'where <x id="0"/> and <x id="1"/> are constants.',
        "The samples were measured at the University of Example with a new spectrometer.",
    ],
)
def test_short_sentences_still_need_translation(sentence):
    """機能語のほかに小文字の語が 1 つでもある文は、これまでどおり訳す（原文のまま返れば訳せなかったもの）。"""
    assert needs_translation(sentence)
