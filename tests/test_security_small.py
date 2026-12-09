"""監査の中 8・中 9・低 12・低 13 の回帰テスト（合成データだけ。ネットワークは使わない）。"""

import contextlib
import json
import logging
from types import SimpleNamespace

import httpx
import pymupdf
import pytest

from spectra import update
from spectra.config.settings import Settings
from spectra.core import qa
from spectra.library import arxiv, crossref
from spectra.library.errors import LookupFailed
from spectra.translate import gemini
from spectra.translate.base import TranslatorError
from spectra.translate.gemini import GeminiTranslator

SECRET = "Zqxjv Wkpfh Ybnmr"  # 原文の代わりの合成文字列
MARK = "MARK-7f3a"  # 応答の自由記述の代わりの識別文字列


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _deep_json(depth: int = 1_000_000) -> bytes:
    """json が RecursionError を出す深さ（3.14 では 10 万段は読める）。"""
    return b"[" * depth + b"]" * depth


# -- 中 8. 抽出した文字をログに残さない ----------------------------------------------


def test_lost_untranslated_text_is_reported_by_count_only(caplog):
    before = pymupdf.open()
    page = before.new_page()
    page.insert_text((72, 100), SECRET, fontsize=12)
    after = pymupdf.open()
    after.new_page()  # 文字が消えた出力
    bbox = tuple(page.search_for(SECRET)[0])
    decision = SimpleNamespace(translate=False, block=SimpleNamespace(bbox=bbox, text=SECRET))
    analysis = SimpleNamespace(pages=[SimpleNamespace(page=0, decisions=[decision], figure_rects=[], table_rects=[])])
    with caplog.at_level(logging.WARNING):
        report = qa.check(before, after, analysis, pixels=False)
    texts = [i for i in report.issues if i.kind == "text"]
    assert len(texts) == 1 and "文字" in texts[0].message
    for ch in set(SECRET.replace(" ", "")):
        assert ch not in texts[0].message
    assert [r.getMessage().split("] ", 1)[1] for r in caplog.records if "[text]" in r.getMessage()] == [
        texts[0].message
    ]


# -- 中 9. Gemini の応答の型・自由記述・大きさ -----------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        {"promptFeedback": None, "candidates": None},
        {"candidates": [None]},
        {"candidates": [{"content": None}]},
        {"candidates": [{"content": {"parts": [None, {"text": 3}]}}]},
        {"candidates": "x"},
    ],
)
def test_parse_tolerates_odd_shapes(data):
    # 崩れた応答として None を返すか、ブロックとして扱う（AttributeError・TypeError で落ちない）
    with contextlib.suppress(gemini._BlockedError):
        assert gemini.GeminiTranslator._parse(data, 1) is None


def test_unknown_finish_reason_is_not_logged(caplog):
    data = {"candidates": [{"finishReason": MARK, "content": {"parts": [{"text": "not json"}]}}]}
    with caplog.at_level(logging.WARNING):
        assert GeminiTranslator._parse(data, 1) is None
    assert MARK not in caplog.text and "unknown" in caplog.text


def test_deeply_nested_json_text_is_not_a_crash():
    data = {"candidates": [{"content": {"parts": [{"text": _deep_json().decode()}]}}]}
    assert GeminiTranslator._parse(data, 1) is None


@pytest.mark.parametrize("status", [400, 403, 404, 409])
def test_error_message_from_the_service_is_not_passed_on(status):
    r = httpx.Response(status, json={"error": {"message": MARK, "status": "X"}})
    with pytest.raises(TranslatorError) as e:
        GeminiTranslator._raise_for_status(r)
    assert MARK not in str(e.value) and MARK not in (getattr(e.value, "hint", "") or "")


def test_deep_error_body_still_classifies_by_status():
    r = httpx.Response(401, content=_deep_json())
    with pytest.raises(TranslatorError):
        GeminiTranslator._raise_for_status(r)


def test_deeply_nested_response_body_is_a_service_error():
    t = GeminiTranslator(api_key="k", client=_client(lambda r: httpx.Response(200, content=_deep_json())))
    t.sleep = lambda _s: None
    with pytest.raises(gemini.ServiceError):
        t._request([{"id": 0, "text": "a"}])


def test_response_body_is_bounded(monkeypatch):
    monkeypatch.setattr(gemini, "MAX_RESPONSE_BYTES", 1000)
    t = GeminiTranslator(api_key="k", client=_client(lambda r: httpx.Response(200, content=b" " * 5000)))
    t.sleep = lambda _s: None
    with pytest.raises(gemini.ServiceError):
        t._request([{"id": 0, "text": "a"}])


# -- 低 12. 版・JSON・年の解釈 ----------------------------------------------------


@pytest.mark.parametrize("tag", ["v１.0.0", "v٣.0", "v" + "9" * 5000, "v1.0.0.0.0", "v1234567.0"])
def test_odd_version_strings_are_unreadable(tag):
    assert update.parse_version(tag) is None
    assert update.parse_release({"tag_name": tag, "html_url": update.RELEASES_URL}, current="0.1.0") is None


def test_huge_current_version_does_not_raise():
    assert update.is_newer("1.0.0", "9" * 5000) is False


def test_update_deep_json_is_a_known_failure(monkeypatch):
    monkeypatch.setattr(update, "MAX_BODY", 5_000_000)
    with pytest.raises(update.UpdateCheckError):
        update.fetch_latest(_client(lambda r: httpx.Response(200, content=_deep_json())))


def test_crossref_deep_json_is_a_lookup_failure():
    with pytest.raises(LookupFailed):
        crossref.fetch("10.1/x", _client(lambda r: httpx.Response(200, content=_deep_json())))


def test_settings_with_deep_json_fall_back_to_defaults(tmp_path):
    p = tmp_path / "settings.json"
    p.write_bytes(_deep_json())
    assert Settings.load(p) == Settings()


def test_settings_with_odd_found_version_are_cleared(tmp_path):
    p = tmp_path / "settings.json"
    found = {"update_found_version": "9" * 5000, "update_found_url": update.RELEASES_URL}
    p.write_text(json.dumps(found), encoding="utf-8")
    s = Settings.load(p)
    assert s.update_found_version == "" and s.update_found_url == ""


def _atom(published: str, prolog: str = "") -> str:
    return (
        f'<?xml version="1.0"?>{prolog}<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f"<id>http://arxiv.org/abs/0000.00000</id><title>Synthetic</title>"
        f"<published>{published}</published></entry></feed>"
    )


@pytest.mark.parametrize("published", ["²⁰²⁰-01-01", "２０２０-01-01", "20-1-01"])
def test_arxiv_odd_year_is_none(published):
    assert arxiv.parse(_atom(published), "0000.00000").year is None


def test_arxiv_ascii_year_is_read():
    assert arxiv.parse(_atom("2020-01-01T00:00:00Z"), "0000.00000").year == 2020


def test_arxiv_doctype_is_refused():
    prolog = '<!DOCTYPE feed [<!ENTITY e "Synthetic">]>'
    with pytest.raises(LookupFailed):
        arxiv.parse(_atom("2020-01-01", prolog), "0000.00000")


# -- 低 13. 開いてよいのは、リリースの一覧とタグのページだけ ------------------------------


@pytest.mark.parametrize(
    "rest",
    [
        "download/v1.0.0/Spectra.dmg",
        "latest/download/Spectra.dmg",
        "latest",
        "tag/",
        "tag/main",
        "tag/v1.0.0/x",
        "edit/v1.0.0",
    ],
)
def test_only_list_and_tag_pages_are_release_urls(rest):
    assert not update.is_release_url(update.RELEASES_URL + rest)


def test_download_url_from_the_response_falls_back_to_the_list():
    body = {"tag_name": "v99.0.0", "html_url": update.RELEASES_URL + "download/v99.0.0/Spectra.dmg"}
    assert update.parse_release(body, current="0.1.0").url == update.RELEASES_URL


def test_remembered_download_url_is_not_offered():
    url = update.RELEASES_URL + "download/v99.0.0/Spectra.dmg"
    assert update.remembered_update("99.0.0", url, current="0.1.0") is None
