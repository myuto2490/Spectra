"""Gemini API による翻訳。Google AI Studio で発行した API キーで、無料枠で使える。

https://ai.google.dev/api/generate-content

- 段落を JSON の配列でまとめて送り、同じ件数・順序の JSON で受け取る（構造化出力）
- 数式などの保護要素 ``<x id="N"/>`` は、そのまま残して語順に合う位置へ置くよう指示する
- 無料枠は 1 分・1 日あたりの回数に上限があるため、429 では指定された時間だけ待って再試行する
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

import httpx

from ..core.markup import _TAG, placeholder, placeholders_match
from ..core.options import Formality, TranslateOptions
from ..core.textnorm import is_degenerate, looks_untranslated, needs_translation
from .base import Translator, Usage
from .errors import (
    AuthenticationError,
    MissingKeyError,
    NetworkError,
    QuotaExceededError,
    RateLimitError,
    ServiceError,
    TranslatorError,
)

log = logging.getLogger(__name__)

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
PROMPT_VERSION = 2  # 指示文を変えたら上げる（キャッシュを分けるため）
# 1 つのバッチについて、英語のまま・空・崩れて返った項目の送り直しに使ってよい追加のリクエストの回数
# （無料枠を使いすぎないため）。長いバッチを丸ごと原文のまま返されても、分けて送れば訳せることが多い（Issue #3）
MAX_EXTRA_REQUESTS = 5



@dataclass(frozen=True)
class ModelInfo:
    name: str
    description: str
    thinking: tuple[str, ...]  # 試す思考レベル（最小から）。対応していなければ次を試し、最後は指定なし
    fallback: bool = True  # 混雑・上限時の自動切り替え先に含めるか
    caution: str = ""


# 表示順。翻訳は深い推論を必要としないため、思考は各モデルで指定できる最小限にする（速度と無料枠の節約）
MODELS: dict[str, ModelInfo] = {
    "gemini-3.5-flash-lite": ModelInfo(
        "Gemini 3.5 Flash-Lite", "標準。速く、無料枠の回数にも余裕があります（おすすめ）", ("minimal",)
    ),
    "gemini-3.1-flash-lite": ModelInfo("Gemini 3.1 Flash-Lite", "軽量。最も軽く、混雑時の代わりに向いています", ("minimal",)),
    "gemini-3.5-flash": ModelInfo("Gemini 3.5 Flash", "バランス型。訳文の自然さを少し重視する場合に", ("minimal", "low")),
    "gemini-3.6-flash": ModelInfo("Gemini 3.6 Flash", "高品質。専門用語の多い論文に", ("minimal", "low")),
    "gemini-3.7-flash": ModelInfo("Gemini 3.7 Flash", "高品質。長く複雑な文の多い論文に", ("minimal", "low")),
    "gemini-3.8-flash": ModelInfo(
        "Gemini 3.8 Flash",
        "最高品質",
        ("low",),
        fallback=False,
        caution="混雑しやすく、無料枠をすぐに使い切ることがあります。通常は他のモデルをおすすめします。",
    ),
}
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# 自動切り替えの順序（3.8 Flash は含めない）
FALLBACK_ORDER = [m for m, info in MODELS.items() if info.fallback]

_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"id": {"type": "INTEGER"}, "text": {"type": "STRING"}},
        "required": ["id", "text"],
    },
}
# 返ってきたタグの表記ゆれ（<x id='0'></x> など）も受け付ける
# 受信時に残すタグ：保護要素 <x id="N"/> と太字 <b> </b>
_KEEP = re.compile(_TAG.pattern + r"|<(/?)b\s*>", re.IGNORECASE)
# 応答の本文の上限（展開後のバイト数）。出力の上限 32768 トークンの訳文でも、数百 KB に収まる
MAX_RESPONSE_BYTES = 8_000_000
_BLOCKED = {"SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "OTHER", "LANGUAGE"}
# ログに出してよい finishReason（API の列挙値）。これ以外の値は、外部の文字列なので "unknown" として出す
_FINISH_REASONS = _BLOCKED | {"STOP", "MAX_TOKENS", "FINISH_REASON_UNSPECIFIED", "MALFORMED_FUNCTION_CALL"}


def _as_dict(value: object) -> dict:
    """応答の入れ子の値。辞書でなければ（None・リスト・文字列など）空の辞書とみなす。"""
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def system_prompt(options: TranslateOptions) -> str:
    style = "です・ます調" if options.formality == Formality.POLITE else "である調"
    return f"""あなたは学術論文を専門とする翻訳者です。英語の論文の段落を、日本語の学術論文として自然で正確な文章に翻訳してください。

入力は JSON の配列で、各要素は {{"id": 番号, "text": 原文}} です。
出力も JSON の配列とし、すべての要素について {{"id": 同じ番号, "text": 訳文}} を、入力と同じ件数・同じ順序で返してください。

翻訳の規則:
1. 文体は{style}で統一する。
2. 原文の意味を省略・追加せずに訳す。各要素は独立した段落・見出し・キャプションなので、要素をまたいで文を移動しない。
3. <x id="0"/> のようなタグは数式・記号・引用番号を表す。タグは一字一句変えずに、すべて 1 回ずつ訳文に含め、日本語の語順で自然な位置に置く。タグの中身を推測して書き換えない。
   <b>…</b> で囲まれた部分は原文の太字（段落先頭の小見出しなど）。対応する訳語を同じ <b>…</b> で囲む。
4. 専門用語は分野で一般的な日本語訳を使う。定訳のない用語、手法名・モデル名・データセット名・人名・製品名は原語のまま残す。
5. 略語（例: CNN, BLEU）、変数名、URL、メールアドレス、コードは原文のまま残す。
6. 見出しの章番号（例: 3.2）や「Figure 1:」などの番号は残し、「Figure」は「図」、「Table」は「表」と訳す。
   論文の定型の見出しは次のように訳す: Abstract → 概要、Introduction → はじめに、Related Work → 関連研究、
   Conclusion(s) → 結論、Acknowledg(e)ments → 謝辞、References → 参考文献、Appendix → 付録、Keywords → キーワード。
7. 句読点は「、」「。」を使い、英数字は半角のままにする。漢字は日本語で一般的な字体を使い、中国語の簡体字を使わない。
   括弧の内側に空白を入れない。中身が英数字だけの括弧（引用など）は半角の ( ) を使う。
8. 訳文以外の説明や注記は書かない。"""


# 英語のまま返った文を、最後に 1 件だけ送り直すときに足す規則（送り直し専用。キャッシュの名前空間は変えない）
INSIST_RULE = """
9. この要素は、前回の依頼で英語のまま返されました。英語の文なので、必ず日本語に訳してください。
   原語のまま残してよいのは、規則 4・5 の固有名詞・略語・変数名などだけです。原文をそのまま返さないでください。"""


class ModelUnavailableError(TranslatorError):
    title = "このモデルは現在使えません"
    retryable = False


class GeminiTranslator(Translator):
    engine_id = "gemini"
    display_name = "Gemini API"
    max_items = 30
    max_chars = 15_000  # 1 回にまとめて送り、リクエスト回数を節約する（応答が長くなりすぎない範囲）
    supports_formality = True
    # 無料枠の 1 分あたりの上限に当たった場合に備え、長めに待つ（RetryInfo があればそれを優先）
    retry_delays: ClassVar[tuple[float, ...]] = (5.0, 10.0, 20.0, 40.0, 60.0)
    # 切り替え先のモデルがある場合は、待ち続けずに早めに切り替える
    fallback_retry_delays: ClassVar[tuple[float, ...]] = (5.0, 10.0)

    def __init__(
        self,
        api_key: str = "",
        options: TranslateOptions | None = None,
        model: str = DEFAULT_MODEL,
        auto_fallback: bool = True,
        keys: list | None = None,
        quota=None,
        key_auto_switch: bool = True,
        **kwargs,
    ):
        """keys（config.secrets.KeyRef のリスト）を渡すと、api_key の代わりにその順でキーを使い、
        1 日の上限に達したら次のキーに切り替える（key_auto_switch）。quota（config.quota.QuotaBook）に上限を記録する。"""
        super().__init__(api_key, options, **kwargs)
        self.requested_model = model if model in MODELS else DEFAULT_MODEL
        self.model = self.requested_model
        self.auto_fallback = auto_fallback
        self.notices: list[str] = []  # 自動切り替えなど、利用者に伝える出来事
        self.on_notice: Callable[[str], None] | None = None  # 出来事を、翻訳の途中で知らせる
        self._tried: set[str] = {self.model}
        self._thinking_index: dict[str, int] = {}
        self.keys = list(keys or [])
        self.quota = quota
        self.key_auto_switch = key_auto_switch
        self.key = None  # 使っているキー（KeyRef）
        self._bad_keys: set[str] = set()  # 正しくない・読めないキー
        self._keys_tried: set[str] = set()  # 今のモデルで試したキー

    def cache_namespace(self) -> str:
        # 自動切り替え後の訳文も、選んだモデルの訳文として再利用する
        formality = "polite" if self.options.formality == Formality.POLITE else "plain"
        return f"{super().cache_namespace()}|{self.requested_model}|{formality}|p{PROMPT_VERSION}"

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise MissingKeyError(hint="設定 → 翻訳エンジン で Gemini API キーを入力してください。")
        return {"x-goog-api-key": self.api_key}

    # -- 翻訳（自動切り替えつき） -----------------------------------------------

    def translate(self, texts: list[str], on_batch=None) -> list[str | None]:
        out: list[str | None] = []
        for batch in self.batches(texts):
            self._check_cancel()
            result = self._translate_with_fallback(batch)
            if len(result) != len(batch):
                raise ServiceError(f"翻訳結果の件数が一致しません（{len(batch)} 件中 {len(result)} 件）")
            out.extend(result)
            if on_batch:
                on_batch(len(batch))
        return out

    def _next_model(self) -> str | None:
        if not self.auto_fallback:
            return None
        return next((m for m in FALLBACK_ORDER if m not in self._tried), None)

    def _translate_with_fallback(self, batch: list[str]) -> list[str | None]:
        while True:
            if self.keys and self.key is None and not self._pick_key():
                # 今のモデルでは、どのキーも上限（または使えない）
                if self._switch_model(QuotaExceededError()):
                    continue
                raise self._quota_error()
            more = self._next_model() or self._key_candidates()
            self.retry_delays = self.fallback_retry_delays if more else type(self).retry_delays
            try:
                return self._with_retry(lambda: self._translate_batch(batch))
            except QuotaExceededError as e:
                if self.key is not None and self.quota is not None:
                    self.quota.mark(self.key.id, self.model)
                if self._switch_key("今日の上限に達した") or self._switch_model(e):
                    continue
                raise self._quota_error() from e
            except RateLimitError as e:
                if self._switch_key("回数の上限に達した") or self._switch_model(e):
                    continue
                raise
            except AuthenticationError:
                # 先頭のキーが正しくなければ、今までどおり止めて知らせる。切り替えた先のキーなら飛ばす
                if self.key is None or self.key.id == self.keys[0].id:
                    raise
                self._bad_keys.add(self.key.id)
                if self._switch_key("正しくない"):
                    continue
                raise
            except (ServiceError, ModelUnavailableError) as e:
                if not self._switch_model(e):
                    raise

    def _switch_model(self, e: Exception) -> bool:
        nxt = self._next_model()
        if nxt is None:
            return False
        reason = {
            QuotaExceededError: "1 日の無料枠の上限に達した",
            RateLimitError: "回数の上限に達した",
            ServiceError: "混雑している",
            ModelUnavailableError: "使えなかった",
        }.get(type(e), "使えなかった")
        self._notice(f"{MODELS[self.model].name} が{reason}ため、{MODELS[nxt].name} に切り替えて翻訳しました。")
        self.model = nxt
        self._tried.add(nxt)
        # 新しいモデルでは、キーを先頭から選び直す（上限はモデルごとに数えられる）
        self._keys_tried.clear()
        if self.keys:
            self.key = None
        return True

    # -- キーの切り替え ------------------------------------------------------------

    def _key_candidates(self) -> list:
        """今のモデルで、まだ試していない使えるキー（自動切り替えがオフなら先頭のキーだけ）。"""
        keys = self.keys if self.key_auto_switch else self.keys[:1]
        return [
            k for k in keys
            if k.id not in self._keys_tried and k.id not in self._bad_keys
            and not (self.quota is not None and self.quota.until(k.id, self.model))
        ]

    def _pick_key(self) -> bool:
        """次のキーを読んで使う。使えるキーがなければ False。"""
        for k in self._key_candidates():
            self._keys_tried.add(k.id)
            try:
                value = k.read().strip()
            except Exception:
                log.warning("gemini: could not read an API key", exc_info=True)
                value = ""
            if value:
                self.key, self.api_key = k, value
                return True
            self._bad_keys.add(k.id)
        self.key = None
        return False

    def _switch_key(self, reason: str) -> bool:
        if not self.key_auto_switch or self.key is None:
            return False
        old = self.key
        if not self._pick_key():
            return False
        self._notice(f"API キー「{old.label}」が{reason}ため、「{self.key.label}」に切り替えました。")
        return True

    def _quota_error(self) -> QuotaExceededError:
        if len(self.keys) > 1 and self.key_auto_switch:
            return QuotaExceededError(all_keys=True)
        return QuotaExceededError()

    def _notice(self, note: str) -> None:
        log.info("gemini: %s", note)
        if note in self.notices:
            return
        self.notices.append(note)
        if self.on_notice is not None:
            try:
                self.on_notice(note)
            except Exception:
                log.exception("notice handler failed")

    def _translate_batch(
        self, texts: list[str], budget: list[int] | None = None, resending: bool = False
    ) -> list[str | None]:
        """budget: 訳し直しに使ってよい残りのリクエストの回数。分割したバッチどうしで共有し、元のバッチ全体で数える。

        resending: 送り直しの中で呼ばれた。件数が合わない・ブロックされた応答を分けて送り直すときも、
        budget から数える（送り直しでない最初のバッチは、これまでどおり回数を数えずに分ける）。
        """
        if budget is None:
            budget = [MAX_EXTRA_REQUESTS]
        items = [{"id": i, "text": _unescape(t)} for i, t in enumerate(texts)]
        try:
            result = self._request(items)
        except _BlockedError:
            result = None
        if result is None:
            self._bad_response("blocked, empty or malformed")
        else:
            self._good_response()
        if result is not None and len(result) == len(texts):
            if len(texts) > 1:
                bad = [i for i, (s, t) in enumerate(zip(texts, result)) if _unusable(s, t)]
                if bad:
                    self._log_bad(texts, result, bad)
                    self._resend(texts, result, bad, budget)
                return result
            # 1 件で送っても駄目だった（段落の中身はログに出さない）。
            # 空の答えは "" のまま返し、原文として確定してよいかは呼び出し側（translate_texts）が決める
            s, t = texts[0], result[0]
            if t is None:
                log.warning("gemini: one item came back garbled")
            elif not t.strip():
                log.warning("gemini: one item came back empty")
                return [""]
            elif looks_untranslated(s, t):
                # 最後に 1 回だけ、「必ず日本語に訳す」規則を足して送り直す（残りの回数があるときだけ）
                if budget[0] >= 1:
                    budget[0] -= 1
                    insisted = self._insist(s)
                    if insisted is not None:
                        log.info("gemini: one item came back in English; translated when asked again firmly")
                        return [insisted]
                log.warning("gemini: one item came back in English")
                return [None]
            elif not placeholders_match(s, t):
                # 訳を優先する（parse が要素を直して描く。呼び出し側はキャッシュに入れず、次の翻訳で訳し直す）
                log.warning("gemini: one item came back with missing or mixed-up placeholders; using it as it is")
            return result
        # 件数が合わない・ブロックされた場合は分割してやり直す（1 件でも訳せなければ None）
        if len(texts) == 1:
            log.warning("gemini: could not translate one item")
            return [None]
        if resending:
            if budget[0] < 2:
                return [None] * len(texts)
            budget[0] -= 2
        mid = len(texts) // 2
        return self._translate_batch(texts[:mid], budget, resending) + self._translate_batch(texts[mid:], budget, resending)

    def _insist(self, text: str) -> str | None:
        """英語のまま返った 1 件を、強い指示（INSIST_RULE）で送り直す。訳されて返れば訳文、だめなら None。

        この送り直しは「おまけ」なので、回数の上限・混雑・通信の失敗などでも例外を上に出さない（_resend と同じ扱い。
        出すと、訳せていたバッチまで失敗になり、待ってから最初から送り直すことになる）。
        """
        try:
            result = self._request([{"id": 0, "text": _unescape(text)}], insist=True)
        except _BlockedError:
            return None
        except (RateLimitError, ServiceError, NetworkError, ModelUnavailableError, QuotaExceededError,
                httpx.TimeoutException, httpx.TransportError) as e:
            if isinstance(e, QuotaExceededError) and self.key is not None and self.quota is not None:
                self.quota.mark(self.key.id, self.model)
            log.warning("gemini: gave up asking again firmly after %s", type(e).__name__)
            return None
        if result is None or len(result) != 1 or _rank(text, result[0]) == 0:
            return None
        return result[0]

    def _resend(self, texts: list[str], result: list[str | None], bad: list[int], budget: list[int]) -> None:
        """崩れた・英語のまま・空で返った項目（bad）だけを送り直し、result を書き換える。

        bad を、残りの回数（budget）以下の数の塊に分けて 1 回ずつ送る（少なければ 1 件ずつ）。塊は半分ずつ小さくし
        （26 件なら 13, 7, 3, 2, 1）、すべての項目を 1 回は送りつつ、必ず小さい塊を含める。ある件数を超えると
        丸ごと原文のまま返すモデルでも、小さい塊は訳せるので、訳し直すたびに訳せた段落が増える（均等な塊では、
        塊がその件数より大きいと毎回すべて英語のまま返り、何度訳し直しても進まない）。
        budget は、この送り直しの前に塊の数だけ減らすので、塊の中でまた英語のまま返った項目は、残りがあれば
        さらに送り直し、なければ訳せなかったもの（None）とする。空の項目は "" のまま残し、呼び出し側が決める。
        送り直しで回数の上限（429）・混雑・通信の失敗などが起きたら、そこで送り直しをやめる（最初の応答で
        訳せた項目は捨てない。待ってから最初からやり直すと、訳せた項目まで送り直すことになるため）。
        ここでの回数は 1 回の _translate_batch の中のもので、その外の再試行・モデルの切り替えで
        バッチ全体を送り直すときは、また MAX_EXTRA_REQUESTS 回から数える。
        """
        groups = _shrinking_groups(bad, budget[0])
        budget[0] -= len(groups)
        sent: set[int] = set()
        for group in groups:
            try:
                answers = self._translate_batch([texts[i] for i in group], budget, resending=True)
            except (RateLimitError, ServiceError, NetworkError, ModelUnavailableError, QuotaExceededError,
                    httpx.TimeoutException, httpx.TransportError) as e:
                if isinstance(e, QuotaExceededError) and self.key is not None and self.quota is not None:
                    self.quota.mark(self.key.id, self.model)
                log.warning("gemini: stopped resending items after %s", type(e).__name__)
                break
            for i, t in zip(group, answers):
                # 送り直しで英語のまま・崩れて返っても、最初の、要素だけが合わない訳は捨てない
                if _rank(texts[i], t) >= _rank(texts[i], result[i]):
                    result[i] = t
            sent.update(group)
        for i in bad:
            if i not in sent and _rank(texts[i], result[i]) == 0 and result[i] is not None and result[i].strip():
                result[i] = None  # 送り直せなかった、英語のまま返った項目

    def _log_bad(self, texts: list[str], result: list[str | None], bad: list[int]) -> None:
        """訳せなかった項目の内訳をログに出す（段落の中身は出さない）。

        訳す語の無い項目（needs_translation が偽）は原文のまま返るのが正常なので、バッチ全体が原文のまま
        返ったか（whole batch）は、訳すべき項目が 1 件も訳されていないかで見る。
        """
        echoed = sum(1 for i in bad if result[i] is not None and result[i] == texts[i])
        empty = sum(1 for i in bad if result[i] is not None and not result[i].strip())
        garbled = sum(1 for i in bad if result[i] is None)
        tags = sum(
            1
            for i in bad
            if result[i] is not None and result[i].strip() and not looks_untranslated(texts[i], result[i])
        )
        english = len(bad) - echoed - empty - garbled - tags
        needed = [i for i, s in enumerate(texts) if needs_translation(s)]
        whole = bool(needed) and set(needed) <= set(bad)
        log.warning(
            "gemini: %d of %d items came back untranslated (echoed %d, other English %d, empty %d, garbled %d, "
            "placeholders %d%s); model=%s, batch of %d chars",
            len(bad), len(texts), echoed, english, empty, garbled, tags, "; whole batch" if whole else "",
            self.model, sum(len(t) for t in texts),
        )

    def _post(self, url: str, body: dict) -> httpx.Response:
        """POST して、本文を MAX_RESPONSE_BYTES（展開後）までだけ読んだ応答を返す。超えたら ServiceError。"""
        with self.client.stream("POST", url, headers=self._headers(), json=body) as r:
            data = bytearray()
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > MAX_RESPONSE_BYTES:
                    raise ServiceError("Gemini の応答が大きすぎます")
            headers = {"content-type": r.headers.get("content-type", "")}
            return httpx.Response(r.status_code, headers=headers, content=bytes(data), request=r.request)

    def _request(self, items: list[dict], insist: bool = False) -> list[str | None] | None:
        config: dict = {
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
            "maxOutputTokens": 32768,
        }
        levels = MODELS[self.model].thinking
        idx = self._thinking_index.get(self.model, 0)
        if idx < len(levels):
            config["thinkingConfig"] = {"thinkingLevel": levels[idx]}
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt(self.options) + (INSIST_RULE if insist else "")}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(items, ensure_ascii=False)}]}],
            "generationConfig": config,
        }
        url = f"{API_BASE}/models/{self.model}:generateContent"
        r = self._post(url, body)
        if r.status_code == 400 and "thinkingConfig" in config and "thinking" in r.text.lower():
            # その思考レベルに対応していないモデルは、次のレベル（最後は指定なし）で送り直す
            self._thinking_index[self.model] = idx + 1
            return self._request(items, insist)
        self._raise_for_status(r)
        try:
            data = r.json()
        except (ValueError, RecursionError) as e:  # 深すぎる入れ子も、解釈できない応答として扱う
            raise ServiceError("Gemini の応答を解釈できませんでした") from e
        if not isinstance(data, dict):
            raise ServiceError("Gemini の応答を解釈できませんでした")
        return self._parse(data, len(items))

    @staticmethod
    def _parse(data: dict, expected: int) -> list[str | None] | None:
        # 入れ子の型は想定しない（null・リスト・文字列が来ても、崩れた応答として扱う）
        data = _as_dict(data)
        if _as_dict(data.get("promptFeedback")).get("blockReason"):
            raise _BlockedError
        candidates = _as_list(data.get("candidates"))
        if not candidates:
            raise _BlockedError
        cand = _as_dict(candidates[0])
        finish = cand.get("finishReason")
        finish = finish if isinstance(finish, str) and finish in _FINISH_REASONS else ("unknown" if finish else "none")
        if finish in _BLOCKED:
            raise _BlockedError
        parts = [_as_dict(p) for p in _as_list(_as_dict(cand.get("content")).get("parts"))]
        text = "".join(p["text"] for p in parts if isinstance(p.get("text"), str) and not p.get("thought"))
        try:
            arr = json.loads(text)
        except (ValueError, RecursionError):
            log.warning("gemini: response is not valid JSON (finishReason=%s)", finish)
            return None
        if not isinstance(arr, list):
            return None
        by_id: dict[int, str] = {}
        for obj in arr:
            if isinstance(obj, dict) and isinstance(obj.get("id"), int) and isinstance(obj.get("text"), str):
                by_id.setdefault(obj["id"], obj["text"])
        if len(by_id) != expected or set(by_id) != set(range(expected)):
            return None
        return [None if is_degenerate(by_id[i]) else _escape_text(by_id[i]) for i in range(expected)]

    # -- 確認 ------------------------------------------------------------

    def verify(self) -> Usage | None:
        """モデル情報の取得でキーを確認する（無料枠の回数を消費しない）。"""
        r = self.client.get(f"{API_BASE}/models/{self.model}", headers=self._headers())
        self._raise_for_status(r)
        return None

    @staticmethod
    def _raise_for_status(r: httpx.Response) -> None:
        if r.status_code < 400:
            return
        # エラーの本文は、分類（キーが正しくない・1 日の上限など）にだけ使う。外部の自由記述（message）は、
        # ログ・例外・画面に出さない
        status, message, reasons, retry_after, per_day = "", "", set(), None, False
        with contextlib.suppress(ValueError, AttributeError, TypeError, RecursionError):
            err = _as_dict(_as_dict(r.json()).get("error"))
            status = err.get("status") if isinstance(err.get("status"), str) else ""
            message = err.get("message") if isinstance(err.get("message"), str) else ""
            for d in map(_as_dict, _as_list(err.get("details"))):
                if isinstance(d.get("reason"), str):
                    reasons.add(d["reason"])
                if d.get("retryDelay"):
                    delay = float(str(d["retryDelay"])[:32].rstrip("s") or 0)
                    retry_after = delay if math.isfinite(delay) and delay > 0 else None
                for v in map(_as_dict, _as_list(d.get("violations"))):
                    quota = f"{v.get('quotaId', '')}{v.get('quotaMetric', '')}"
                    if "perday" in quota.lower():
                        per_day = True
        low = message.lower()
        if "API_KEY_INVALID" in reasons or "api key not valid" in low or r.status_code == 401:
            raise AuthenticationError(hint="Google AI Studio で発行した API キーを確認してください。")
        if r.status_code == 403:
            raise AuthenticationError("アクセスが拒否されました。", hint="API キーの制限や、Gemini API が使える地域かを確認してください。")
        if r.status_code == 404:
            raise ModelUnavailableError("モデルが見つかりません（HTTP 404）。", hint="設定で別のモデルを選んでください。")
        if r.status_code == 429 or status == "RESOURCE_EXHAUSTED":
            if per_day or "per day" in low:
                raise QuotaExceededError()
            err = RateLimitError("無料枠の 1 分あたりの上限に達したため、少し待ってから再開します。")
            err.retry_after = retry_after  # type: ignore[attr-defined]
            raise err
        if r.status_code >= 500:
            raise ServiceError(f"HTTP {r.status_code}（Gemini が混み合っています）")
        raise TranslatorError(f"Gemini がリクエストを拒否しました（HTTP {r.status_code}）")


def _unusable(source: str, translated: str | None) -> bool:
    """崩れた・空・英語のまま・数式などの要素を落とした（取り違えた）答え。送り直す。"""
    if translated is None or not translated.strip():
        return True
    return looks_untranslated(source, translated) or not placeholders_match(source, translated)


def _rank(source: str, translated: str | None) -> int:
    """訳の良さ。2: そのまま使える、1: 訳されているが数式などの要素が合わない（parse で直して使う）、0: 使えない。"""
    if translated is None or not translated.strip() or looks_untranslated(source, translated):
        return 0
    return 2 if placeholders_match(source, translated) else 1


def _shrinking_groups(items: list[int], count: int) -> list[list[int]]:
    """items を、count 個以下の、半分ずつ小さくなる塊に分ける（26 件・5 個なら 13, 7, 3, 2, 1）。

    残りの件数が残りの塊の数以下になったら、残りは 1 件ずつにする。count が 0 なら空。
    """
    groups: list[list[int]] = []
    rest = list(items)
    while rest and len(groups) < count:
        left = count - len(groups)
        if len(rest) <= left:
            groups.extend([i] for i in rest)
            break
        size = len(rest) if left == 1 else math.ceil(len(rest) / 2)
        groups.append(rest[:size])
        rest = rest[size:]
    return groups


class _BlockedError(Exception):
    """安全フィルタなどで応答が得られなかった。"""


def _unescape(markup: str) -> str:
    """送信用：XML のエスケープを戻し、タグはそのまま残す。"""
    return markup.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _escape_text(text: str) -> str:
    """受信した訳文を、タグ以外の部分だけ XML エスケープしたマークアップに戻す。"""
    out, pos = [], 0
    for m in _KEEP.finditer(text):
        out.append(text[pos : m.start()].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
        if m.group(1) is not None:
            out.append(placeholder(int(m.group(1))))
        else:
            out.append("</b>" if m.group(2) else "<b>")
        pos = m.end()
    out.append(text[pos:].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(out)
