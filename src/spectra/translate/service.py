"""キャッシュを考慮した一括翻訳。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core.markup import placeholders_match
from ..core.textnorm import has_words, looks_untranslated
from .base import Translator
from .cache import TranslationCache, cache_key
from .errors import CancelledError, NoValidResponseError, TranslatorError

log = logging.getLogger(__name__)

ProgressFn = Callable[[int, int], None]  # (完了文字数, 全文字数)


@dataclass
class TranslationPlan:
    """翻訳前の見積もり。"""

    unique_texts: list[str]
    cached: dict[str, str]
    total_chars: int
    cached_chars: int
    # キャッシュにある、数式などの要素だけが合わない訳。使わずに訳し直し、訳し直せなかったときだけ使う
    fallback: dict[str, str] = field(default_factory=dict)

    @property
    def pending(self) -> list[str]:
        return [t for t in self.unique_texts if t not in self.cached]

    @property
    def pending_chars(self) -> int:
        return self.total_chars - self.cached_chars


def plan(texts: list[str], namespace: str, cache: TranslationCache | None) -> TranslationPlan:
    unique = list(dict.fromkeys(texts))
    cached: dict[str, str] = {}
    fallback: dict[str, str] = {}
    if cache is not None and unique:
        keys = {t: cache_key(namespace, t) for t in unique}
        hits = cache.get_many(list(keys.values()))
        # 以前に英語のまま返された訳・数式の要素を落とした（取り違えた）訳（キャッシュに残っている）は使わず、訳し直す
        cached = {t: hits[k] for t, k in keys.items() if k in hits and _usable(t, hits[k])}
        fallback = {t: hits[k] for t, k in keys.items() if k in hits and t not in cached and _translated(t, hits[k])}
    total = sum(len(t) for t in unique)
    return TranslationPlan(unique, cached, total, sum(len(t) for t in cached), fallback)


def _translated(source: str, translated: str | None) -> bool:
    """訳されているか（空でも英語のままでもない）。数式などの要素が合わなくても、parse が直して描ける。"""
    return bool(translated and translated.strip()) and not looks_untranslated(source, translated)


def _usable(source: str, translated: str) -> bool:
    """そのまま使え、キャッシュに入れてよい訳か（訳されていて、原文の数式などの要素をすべて 1 回ずつ使っている）。"""
    return _translated(source, translated) and placeholders_match(source, translated)


class PartialTranslationError(TranslatorError):
    """途中で失敗した。訳せた分は results に入っている（キャッシュにも保存済み）。"""

    def __init__(self, cause: TranslatorError, results: dict[str, str]):
        super().__init__(cause.detail, hint=cause.hint)
        self.title = cause.title
        self.cause = cause
        self.results = results


def translate_texts(
    texts: list[str],
    translator: Translator,
    cache: TranslationCache | None = None,
    progress: ProgressFn | None = None,
) -> dict[str, str]:
    """texts を翻訳し {原文: 訳文} を返す。訳せたバッチから順にキャッシュへ保存する。"""
    namespace = translator.cache_namespace()
    p = plan(texts, namespace, cache)
    results = dict(p.cached)
    done = p.cached_chars
    if progress:
        progress(done, p.total_chars)
    try:
        for batch in translator.batches(p.pending):
            translated = translator.translate(batch)
            # 英語の文が英語のまま返った項目も、訳せなかったものとして扱う（原文のまま残し、警告に出す）。
            # 訳す語の無い段落（URL・DOI だけの行、所属とメールアドレスなど）は、原文のまま返れば訳し終えた
            new = {s: t for s, t in zip(batch, translated) if t and t.strip() and _usable(s, t)}
            # 数式などの要素を落とした・取り違えた訳（送り直しても合わなかった）は、英語で残すより訳を優先して使う
            # （parse が要素を直して描く）。キャッシュには入れず、次の翻訳で訳し直す。キャッシュにある同じ形の訳は、
            # 訳し直せなかったときに使う
            mixed = {s: t for s, t in zip(batch, translated) if s not in new and _translated(s, t)}
            mixed.update({s: p.fallback[s] for s in batch if s not in new and s not in mixed and s in p.fallback})
            if mixed:
                log.warning(
                    "translate: %d item(s) with missing or mixed-up placeholders were used with the formulas moved",
                    len(mixed),
                )
            # 空で返った項目は、訳せそうな語が 1 つも無い段落（URL・DOI だけの行、数式の切れ端など）に限り、
            # 原文のまま「訳し終えた」ことにする（キャッシュにも入れ、次からは送り直さない）。
            # 見出しや短い文は、空で返っても確定しない（訳せなかったものとし、次の翻訳で送り直す）。
            # 答えが返らなかった（ブロック・崩れなどで None）段落も、これまでどおり訳せなかったものとする
            as_is = {s: s for s, t in zip(batch, translated) if t is not None and not t.strip() and not has_words(s)}
            if as_is:
                log.info("translate: %d item(s) with nothing to translate were kept as they are", len(as_is))
            new.update(as_is)
            results.update(mixed)
            results.update(new)
            if cache is not None:
                cache.put_many({cache_key(namespace, s): t for s, t in new.items()})
            done += sum(len(s) for s in batch)
            if progress:
                progress(done, p.total_chars)
    except TranslatorError as e:
        if results and not isinstance(e, (PartialTranslationError, CancelledError)):
            raise PartialTranslationError(e, results) from e
        raise
    if p.pending and not results:
        # 1 件も訳せなかった（原文のままの PDF を「完了」として作らない）
        raise NoValidResponseError("訳せた段落が 1 つもありませんでした。")
    return results
