"""訳文のキャッシュの版: CACHE_VERSION（名前空間）と DB の user_version。"""

import hashlib
import sqlite3

from spectra.translate.cache import TranslationCache, cache_key

NS = "echo|en|ja"


def _legacy_key(namespace: str, text: str) -> str:
    """版を付ける前（v0.5.2 まで）のキーの作り方。"""
    return hashlib.sha256(f"{namespace}\0{text}".encode()).hexdigest()


def _old_cache(path, rows):
    """版を付ける前の形の DB（user_version 0、WAL ではない）。"""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE translations (key TEXT PRIMARY KEY, translated TEXT NOT NULL, created INTEGER NOT NULL)")
    db.executemany("INSERT INTO translations VALUES (?, ?, 0)", rows)
    db.commit()
    db.close()


def _user_version(path) -> int:
    db = sqlite3.connect(path)
    try:
        return int(db.execute("PRAGMA user_version").fetchone()[0])
    finally:
        db.close()


def test_version_1_keeps_the_existing_keys(tmp_path):
    """版 1 のキーは以前と同じで、以前のキャッシュの訳文がそのまま当たる。DB には版が付く。"""
    path = tmp_path / "translations.sqlite3"
    _old_cache(path, [(_legacy_key(NS, "Hello."), "こんにちは。")])
    cache = TranslationCache(path)
    try:
        key = cache_key(NS, "Hello.")
        assert key == _legacy_key(NS, "Hello.")
        assert cache.get_many([key]) == {key: "こんにちは。"}
    finally:
        cache.close()
    assert _user_version(path) == 1


def test_new_cache_version_uses_new_keys_and_keeps_old_entries(tmp_path, monkeypatch):
    """版を上げると別のキーになり、古い版の訳文は使われないが消えない。"""
    path = tmp_path / "translations.sqlite3"
    _old_cache(path, [(_legacy_key(NS, "Hello."), "こんにちは。")])
    monkeypatch.setattr("spectra.translate.cache.CACHE_VERSION", 2)
    key = cache_key(NS, "Hello.")
    assert key != _legacy_key(NS, "Hello.")
    cache = TranslationCache(path)
    try:
        assert cache.get_many([key]) == {}
        cache.put_many({key: "やあ。"})
        assert cache.count() == 2
        assert cache.get_many([_legacy_key(NS, "Hello.")]) == {_legacy_key(NS, "Hello."): "こんにちは。"}
    finally:
        cache.close()


def test_cache_from_a_newer_spectra_is_left_untouched(tmp_path):
    """新しい版の Spectra が作った（表の形の版が大きい）キャッシュには書き込まない。翻訳はメモリ上のキャッシュで続ける。"""
    path = tmp_path / "translations.sqlite3"
    _old_cache(path, [(_legacy_key(NS, "Hello."), "こんにちは。")])
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    before = path.read_bytes()
    cache = TranslationCache(path)
    try:
        cache.put_many({cache_key(NS, "Bye."): "さようなら。"})
        assert cache.get_many([cache_key(NS, "Bye.")]) == {cache_key(NS, "Bye."): "さようなら。"}
    finally:
        cache.close()
    assert path.read_bytes() == before
    assert not (tmp_path / "translations.sqlite3-wal").exists()
