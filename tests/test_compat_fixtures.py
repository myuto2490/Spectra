"""後方互換: 過去の版が作ったデータ（tests/fixtures/compat/）を、今の版で開けて、中身が変わらないこと。

fixtures は scripts/make_compat_fixture.py で、過去のタグのコードと作り物のデータから作った。作り方は tests/fixtures/compat/README.md。
fixtures のファイルは変更しない（一時フォルダに組み立ててから開く）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from spectra.config.settings import SCHEMA_VERSION, Settings
from spectra.core.options import Formality, TranslateOptions
from spectra.library import Library
from spectra.library.store import MIGRATIONS, STATE_MIGRATIONS
from spectra.library.sync import DeviceInfo, FolderStorage, SyncEngine
from spectra.library.sync import state as sync_state
from spectra.translate.cache import TranslationCache, cache_key
from spectra.translate.gemini import GeminiTranslator

COMPAT = Path(__file__).parent / "fixtures" / "compat"
FIXTURES = sorted(p.name for p in COMPAT.iterdir() if (p / "expected.json").is_file())


def test_fixtures_exist():
    assert FIXTURES, "tests/fixtures/compat/ に fixtures がない"


def _restore(sql: Path, dest: Path) -> None:
    db = sqlite3.connect(str(dest))
    try:
        db.executescript(sql.read_text(encoding="utf-8"))
    finally:
        db.close()


def _digest(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture(params=FIXTURES)
def old(request, tmp_path):
    """過去の版のデータを一時フォルダに組み立てる。fixtures 自体は書き換えていないことを最後に確かめる。"""
    src = COMPAT / request.param
    before = _digest(src)
    root = tmp_path / "library"
    (root / "files").mkdir(parents=True)
    _restore(src / "library.sql", root / "library.sqlite3")
    _restore(src / "state.sql", root / "state.sqlite3")
    _restore(src / "sync.sql", root / "sync.sqlite3")
    _restore(src / "translations.sql", tmp_path / "translations.sqlite3")
    shutil.copy2(src / "settings.json", tmp_path / "settings.json")
    shutil.copytree(src / "sync", tmp_path / "Spectra Sync")
    expected = json.loads((src / "expected.json").read_text(encoding="utf-8"))
    yield {"root": root, "tmp": tmp_path, "expected": expected, "name": request.param}
    assert _digest(src) == before, "fixtures のファイルが変わった"


def view(lib: Library) -> dict:
    """ライブラリの中身のうち、版が変わっても同じでなければならないもの（scripts/make_compat_fixture.py の _library_view と同じ形）。"""
    cols = {c.id: c.name for c in lib.collections()}
    papers = []
    for p in sorted(lib.papers() + lib.trashed_papers(), key=lambda p: p.sha256):
        md, t = p.metadata, p.translation
        papers.append({
            "sha256": p.sha256, "file_name": p.file_name, "page_count": p.page_count, "favorite": p.favorite,
            "trashed": p.trashed_at is not None, "meta_status": p.meta_status, "edited": sorted(p.edited),
            "metadata": {**{f: getattr(md, f) for f in ("title", "year", "venue", "volume", "issue", "pages", "doi",
                                                        "arxiv_id", "abstract", "url", "source")},
                         "authors": [a.to_dict() for a in md.authors]},
            "collections": sorted(cols[c] for c in p.collection_ids),
            "note": p.note,
            "translation": None if t is None else {
                k: getattr(t, k) for k in ("model", "formality", "first_page", "last_page", "options", "segments",
                                           "untranslated", "chars", "created_at")},
            "annotations": [
                {"id": a.id, "kind": a.kind, "page": a.page, "quads": [list(q) for q in a.quads], "quote": a.quote,
                 "color": a.color, "comment": a.comment}
                for a in lib.annotations(p.id)
            ],
        })
    return {"collections": sorted(cols.values()), "papers": papers}


def test_library_opens_with_the_same_contents(old):
    lib = Library(old["root"])
    try:
        assert view(lib) == old["expected"]["library"]
        assert lib.schema_version == len(MIGRATIONS)
    finally:
        lib.close()
    lib = Library(old["root"])  # 2 回目に開いても変わらない（移行を二重に流さない）
    try:
        assert view(lib) == old["expected"]["library"]
    finally:
        lib.close()
    db = sqlite3.connect(str(old["root"] / "state.sqlite3"))
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(STATE_MIGRATIONS)
    finally:
        db.close()


def test_library_keeps_working_after_opening(old):
    """開いた後も、編集・注釈・ゴミ箱の操作ができ、閉じて開き直しても残る。"""
    lib = Library(old["root"])
    try:
        alive = sorted(lib.papers(), key=lambda p: p.sha256)
        target = alive[0]
        lib.set_note(target.id, "開いた後のノート")
        lib.add_annotation(target.id, "highlight", 0, [[10, 10, 50, 20]], quote="q")
        lib.trash(target.id)
        sha = target.sha256
    finally:
        lib.close()
    lib = Library(old["root"])
    try:
        p = lib.find_by_sha(sha)
        assert p.trashed_at is not None and p.note == "開いた後のノート"
        assert any(a.quote == "q" for a in lib.annotations(p.id))
    finally:
        lib.close()


def test_settings_keep_every_value(old):
    s = Settings.load(old["tmp"] / "settings.json")
    expected = dict(old["expected"]["settings"])
    assert expected.pop("schema") <= SCHEMA_VERSION
    for name, value in expected.items():
        assert getattr(s, name) == value, name
    # 保存して読み直しても同じ
    s.save(old["tmp"] / "settings.json")
    again = Settings.load(old["tmp"] / "settings.json")
    for name, value in expected.items():
        assert getattr(again, name) == value, name


# 設定の移行で、意図して値を変えるもの: {項目: {(移行前の schema, 移行前の値): 移行後の値}}。
# 既定値を変える移行（schema を上げる）を足したら、ここに書く。利用者が自分で選んだ値（fixtures の値）は変えないこと
INTENDED_SETTINGS_MIGRATIONS: dict[str, dict[tuple[int, object], object]] = {
    "update_check": {(6, "ask"): "on"},  # schema 7: 更新の確認を既定でオン（初回の問い合わせをやめた）
}


@pytest.mark.parametrize(
    ("name", "before", "after"),
    [(n, k, v) for n, m in INTENDED_SETTINGS_MIGRATIONS.items() for k, v in m.items()] or [pytest.param("", (0, None), None, marks=pytest.mark.skip(reason="意図した移行はまだない"))],
)
def test_settings_intended_migrations(old, name, before, after):
    """過去の版の既定値のままの設定は、新しい既定値に移る（利用者が選んだ値は test_settings_keep_every_value で守る）。"""
    schema, value = before
    if old["expected"]["settings"]["schema"] > schema:
        pytest.skip("この fixture はもう移行後の schema")
    path = old["tmp"] / "settings.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw[name], raw["schema"] = value, schema
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert getattr(Settings.load(path), name) == after


def test_translation_cache_is_still_used(old):
    """過去の版の訳文のキャッシュが、同じ設定の翻訳で今も当たる（版を足しても既存のキャッシュを引き継ぐ）。"""
    c = old["expected"]["cache"]
    translator = GeminiTranslator(
        api_key="unused", options=TranslateOptions(formality=Formality(c["formality"])), model=c["model"]
    )
    namespace = translator.cache_namespace()
    assert namespace == c["namespace"]
    cache = TranslationCache(old["tmp"] / "translations.sqlite3")
    try:
        keys = {cache_key(namespace, text): tr for text, tr in c["items"].items()}
        assert cache.get_many(list(keys)) == keys
    finally:
        cache.close()


def test_sync_continues_with_the_same_contents(old):
    """過去の版の同期の記録と同期フォルダのまま、今の版で同期を続けられ、ライブラリの中身が変わらない。"""
    lib = Library(old["root"])
    dev = old["expected"]["device"]
    engine = SyncEngine(lib, FolderStorage(old["tmp"] / "Spectra Sync"), DeviceInfo(dev["id"], dev["name"]))
    try:
        report = engine.sync_now()
        assert not report.read_only
        assert report.errors == []
        assert view(lib) == old["expected"]["library"]
        assert engine.backup_before_first_sync() is None  # 初回の同期は済んでいる（バックアップを作り直さない）
        report = engine.sync_now()
        assert report.errors == [] and view(lib) == old["expected"]["library"]
    finally:
        engine.close()
        lib.close()
    db = sqlite3.connect(str(old["root"] / "sync.sqlite3"))
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(sync_state.MIGRATIONS)
    finally:
        db.close()
