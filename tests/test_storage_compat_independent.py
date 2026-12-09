"""保存形式の互換性を、合成データと故障注入で検証する。"""

import errno
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from pdf_factory import make_library_paper

from spectra.config.settings import SCHEMA_VERSION, Settings
from spectra.library import Author, Library, LibraryError, Metadata, Translation
from spectra.library.errors import LocalDiskFull
from spectra.library.store import DB_NAME, STATE_DB_NAME
from spectra.library.sync import DeviceInfo, SyncEngine
from spectra.library.sync import device as device_module
from spectra.library.sync import engine as engine_module
from spectra.library.sync import files as sync_files
from spectra.library.sync.testing import FakeFolderStorage
from spectra.translate.cache import TranslationCache, cache_key


def _sql(path, script):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(script)


def _rows(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def _snapshot(folder):
    return {
        path.relative_to(folder): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.fixture()
def old_library(tmp_path):
    root = tmp_path / "library"
    pdf = tmp_path / "synthetic.pdf"
    make_library_paper(str(pdf), seed=19)
    with closing(Library(root)) as lib:
        paper, _ = lib.add(pdf, Metadata(title="Synthetic title", authors=[Author("Author", "Sample")]))
        lib.set_note(paper.id, "Synthetic note")
        collection = lib.create_collection("Synthetic collection")
        lib.add_to_collection(collection.id, [paper.id])
    return root, paper.id


@pytest.mark.parametrize("db_name", [DB_NAME, STATE_DB_NAME])
def test_future_database_stops_without_changing_either_database(old_library, db_name):
    root, _ = old_library
    for name in (DB_NAME, STATE_DB_NAME):
        _sql(root / name, "PRAGMA journal_mode=DELETE;")
    _sql(root / db_name, "CREATE TABLE future_data (value); INSERT INTO future_data VALUES ('preserve'); PRAGMA user_version=99;")
    before = _snapshot(root)

    with pytest.raises(LibraryError, match="新しいバージョン"):
        Library(root)

    assert _snapshot(root) == before


def test_legacy_library_settings_and_cache_keep_content(old_library, tmp_path):
    root, paper_id = old_library
    config = tmp_path / "legacy-settings.json"
    config.write_text(json.dumps({"schema": 2, "metadata_lookup_asked": True, "metadata_lookup": False, "output_mode": "interleave"}))
    cached = tmp_path / "legacy-cache.sqlite3"
    namespace, source = "synthetic|ja", "Source fragment"
    legacy_key = hashlib.sha256(f"{namespace}\0{source}".encode()).hexdigest()
    with closing(sqlite3.connect(cached)) as db, db:
        db.execute("CREATE TABLE translations (key TEXT PRIMARY KEY, translated TEXT NOT NULL, created INTEGER NOT NULL)")
        db.execute("INSERT INTO translations VALUES (?, ?, ?)", (legacy_key, "合成訳文", 1700000000))

    with closing(Library(root)) as lib:
        paper = lib.get(paper_id)
        assert paper.metadata.title == "Synthetic title"
        assert paper.metadata.authors == [Author("Author", "Sample")]
        assert paper.note == "Synthetic note"
        assert paper.pdf_path.read_bytes() == (tmp_path / "synthetic.pdf").read_bytes()
        assert [entry.name for entry in lib.collections()] == ["Synthetic collection"]
    settings = Settings.load(config)
    settings.save(config)
    reopened = Settings.load(config)
    assert reopened.metadata_lookup is False
    assert reopened.output_mode == "interleave"
    with closing(TranslationCache(cached)) as cache:
        assert cache.get_many([cache_key(namespace, source)]) == {legacy_key: "合成訳文"}


def test_future_settings_survive_saving_an_unrelated_preference(tmp_path):
    config = tmp_path / "settings.json"
    future = {
        "schema": SCHEMA_VERSION + 1,
        "output_mode": "parallel_future",
        "metadata_lookup": 1,
        "future_panel": {"tabs": ["sample"], "compact": True},
    }
    config.write_text(json.dumps(future))

    settings = Settings.load(config)
    settings.appearance = "dark"
    settings.save(config)

    saved = json.loads(config.read_text())
    assert saved["appearance"] == "dark"
    assert saved["schema"] == future["schema"]
    assert saved["output_mode"] == future["output_mode"]
    assert saved["future_panel"] == future["future_panel"]
    assert type(saved["metadata_lookup"]) is int
    assert saved["metadata_lookup"] == 1


def test_future_cache_database_is_untouched(tmp_path):
    path = tmp_path / "translations.sqlite3"
    _sql(path, "CREATE TABLE translations (key TEXT PRIMARY KEY, translated TEXT, created INTEGER); PRAGMA user_version=99;")
    before = path.read_bytes()
    with closing(TranslationCache(path)) as cache:
        cache.put_many({"synthetic-key": "一時的な訳文"})
        assert cache.get_many(["synthetic-key"]) == {"synthetic-key": "一時的な訳文"}
    assert path.read_bytes() == before


def test_failed_backup_keeps_both_live_databases_unchanged(old_library, monkeypatch):
    from spectra.library import store

    root, _ = old_library
    before = _snapshot(root)
    backup_dir = root.parent / "library-backups"
    backup_dir.write_text("合成の障害")
    monkeypatch.setattr(store, "MIGRATIONS", [*store.MIGRATIONS, "ALTER TABLE papers ADD COLUMN sample TEXT"])

    with pytest.raises(LibraryError, match="バックアップを作れません"):
        Library(root)

    assert _snapshot(root) == before


def test_failed_upgrade_retry_keeps_original_pre_migration_backup(old_library, monkeypatch):
    from spectra.library import store

    root, _ = old_library
    other = [*store.STATE_MIGRATIONS, "CREATE TABLE state.missing_new_table AS SELECT * FROM state.missing_source"]
    version = len(store.MIGRATIONS)
    monkeypatch.setattr(store, "MIGRATIONS", [*store.MIGRATIONS, "UPDATE papers SET title = 'After conversion'"])
    monkeypatch.setattr(store, "STATE_MIGRATIONS", other)
    snapshot = root.parent / "library-backups" / "before-migration"

    for _ in range(2):
        with pytest.raises(LibraryError, match="新しい形式に更新できません"):
            Library(root)
        assert _rows(snapshot / DB_NAME, "PRAGMA user_version") == [(version,)]
        assert _rows(snapshot / DB_NAME, "SELECT title FROM papers") == [("Synthetic title",)]
        assert _rows(snapshot / STATE_DB_NAME, "SELECT text FROM notes") == [("Synthetic note",)]


def test_backup_promotion_failure_leaves_last_backup_at_restore_path(old_library, monkeypatch):
    from spectra.library import store

    root, paper_id = old_library
    first = [*store.MIGRATIONS, "ALTER TABLE papers ADD COLUMN sample TEXT"]
    monkeypatch.setattr(store, "MIGRATIONS", first)
    with closing(Library(root)) as lib:
        lib.set_note(paper_id, "Changed after first migration")
    backup = root.parent / "library-backups" / "before-migration"
    previous = _snapshot(backup)
    before = _snapshot(root)
    rename = Path.rename

    def fail_promotion(source, dest):
        if source == backup.with_name("before-migration.tmp") and dest == backup:
            raise OSError(errno.ENOSPC, "synthetic promotion failure")
        return rename(source, dest)

    monkeypatch.setattr(store, "MIGRATIONS", [*first, "ALTER TABLE papers ADD COLUMN second_sample TEXT"])
    monkeypatch.setattr(Path, "rename", fail_promotion)

    with pytest.raises(LibraryError, match="バックアップを作れません"):
        Library(root)

    assert _snapshot(root) == before
    assert _snapshot(backup) == previous


@pytest.fixture()
def sync_pair(tmp_path):
    with closing(Library(tmp_path / "a" / "library")) as a, closing(Library(tmp_path / "b" / "library")) as b:
        cloud = tmp_path / "cloud"
        storage_a, storage_b = FakeFolderStorage(cloud), FakeFolderStorage(cloud)
        with (
            closing(SyncEngine(a, storage_a, DeviceInfo("a" * 32, "Synthetic A"))) as first,
            closing(SyncEngine(b, storage_b, DeviceInfo("b" * 32, "Synthetic B"))) as second,
        ):
            yield first, second


def test_old_peer_does_not_write_into_a_newer_format_folder(sync_pair, monkeypatch):
    first, second = sync_pair
    second.sync_now()
    second.library.create_collection("Pending on old peer")

    first.library.create_collection("From new peer")
    with monkeypatch.context() as newer:
        newer.setattr(engine_module, "FORMAT", engine_module.FORMAT + 1)
        first.sync_now()

    before = _snapshot(first.storage.root)
    report = second.sync_now()
    assert report.read_only
    assert _snapshot(first.storage.root) == before
    assert [item.name for item in second.library.collections()] == ["Pending on old peer"]


def test_device_announcement_failure_prevents_export(sync_pair, monkeypatch):
    first, second = sync_pair
    first.library.create_collection("Only the newer format can interpret this")
    first.storage.fail_next(f"devices/{first.device.id}.json", LocalDiskFull())

    with monkeypatch.context() as newer:
        newer.setattr(engine_module, "FORMAT", engine_module.FORMAT + 1)
        report = first.sync_now()

    assert report.disk_full == 1
    assert report.exported == 0
    second.sync_now()
    assert second.library.collections() == []


def test_downgraded_reader_rechecks_cached_file_version(sync_pair, monkeypatch):
    first, second = sync_pair
    uid = "c" * 32
    path = sync_files.collection_path(uid, first.device.id)
    stamp = f"1700000000000.000000.{first.device.id}"
    version = sync_files.FILE_VERSION + 1
    first.storage.write_atomic(
        path,
        sync_files.encode(
            {"kind": "collection", "v": version, "device": first.device.id, "uid": uid,
             "name": ["Future collection", stamp], "life": [True, stamp]},
        ),
    )
    os.utime(first.storage.root / path, (1700000000, 1700000000))
    def interrupt_before_apply(*_args):
        raise InterruptedError("synthetic interruption before applying remote data")

    # 新しい読み手が解析を保存した直後に中断し、前の版で同期を再開する。
    with monkeypatch.context() as newer:
        newer.setattr(sync_files, "FILE_VERSION", version)
        newer.setattr(second, "_merge", interrupt_before_apply)
        with pytest.raises(InterruptedError):
            second.sync_now()
    assert second.library.collections() == []
    before = (first.storage.root / path).read_bytes()
    second.sync_now()

    assert second.library.collections() == []
    assert (first.storage.root / path).read_bytes() == before


def test_future_fingerprint_preserves_id_and_file(tmp_path, monkeypatch):
    path = tmp_path / "device.json"
    monkeypatch.setattr(device_module, "_raw_fingerprint", lambda: "synthetic host and MAC")
    device_id = "d" * 32
    path.write_text(
        json.dumps({"id": device_id, "name": "Old generated name", "fingerprint": device_module._fingerprint(device_id),
                    "fingerprint_version": 99, "future_fingerprint": "synthetic"}),
    )
    before = path.read_bytes()

    assert device_module.load_device(path).id == device_id
    assert path.read_bytes() == before


def test_old_peer_skips_future_file_when_announcement_is_delayed(sync_pair, monkeypatch):
    first, second = sync_pair
    first.library.create_collection("Future collection")
    first.storage.hold()
    with monkeypatch.context() as newer:
        newer.setattr(engine_module, "FORMAT", engine_module.FORMAT + 1)
        newer.setattr(sync_files, "FILE_VERSION", sync_files.FILE_VERSION + 1)
        first.sync_now()

    delivered = first.storage.deliver(lambda path: path.startswith("collections/"))
    assert len(delivered) == 1
    future_path = first.storage.root / delivered[0]
    before = future_path.read_bytes()
    second.sync_now()

    assert second.library.collections() == []
    assert future_path.read_bytes() == before


def test_replacing_translation_preserves_unknown_own_fields(sync_pair, tmp_path):
    first, _ = sync_pair
    source = tmp_path / "synthetic.pdf"
    translated = tmp_path / "synthetic-translation.pdf"
    make_library_paper(str(source), seed=21)
    make_library_paper(str(translated), seed=22)
    paper, _ = first.library.add(source, Metadata(title="Synthetic title"))
    info = Translation(paper.id, "synthetic", "default", 0, None, {}, 1, 0, 15, 1700000000)
    first.library.save_translation(paper.id, translated.read_bytes(), info)
    first.sync_now()

    extension = {"synthetic_provenance": ["sample", 2]}
    with first.state.tx() as db:
        own = json.loads(db.execute("SELECT own FROM translations WHERE sha = ?", (paper.sha256,)).fetchone()[0])
        db.execute("UPDATE translations SET own = ? WHERE sha = ?", (json.dumps({**own, **extension}), paper.sha256))

    updated = replace(info, model="synthetic-v2", created_at=1700000010)
    first.library.save_translation(paper.id, translated.read_bytes(), updated)
    assert first.sync_now().exported > 0

    path = first.storage.root / sync_files.translation_json_path(paper.sha256, first.device.id)
    published = json.loads(path.read_bytes())
    assert published["info"]["model"] == updated.model
    assert published.get("synthetic_provenance") == extension["synthetic_provenance"]
