"""ライブラリ DB の移行の安全: 版の確認の順序、移行の前のバックアップ、失敗したときの案内。"""

import hashlib
import sqlite3

import pytest

from spectra.library import Library, LibraryError
from spectra.library.store import DB_NAME, MIGRATIONS, STATE_DB_NAME, STATE_MIGRATIONS


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _user_version(path) -> int:
    db = sqlite3.connect(path)
    try:
        return int(db.execute("PRAGMA user_version").fetchone()[0])
    finally:
        db.close()


def _set_user_version(path, version: int) -> None:
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {version}")
    db.close()


@pytest.fixture()
def root(tmp_path):
    root = tmp_path / "data" / "library"
    Library(root).close()
    return root


def test_newer_state_db_stops_before_library_db_is_migrated(root, monkeypatch):
    """state.sqlite3 だけが新しい版なら、library.sqlite3 を移行する前に止まり、library.sqlite3 は変わらない。"""
    _set_user_version(root / STATE_DB_NAME, len(STATE_MIGRATIONS) + 1)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, "ALTER TABLE papers ADD COLUMN x TEXT"])
    before = _digest(root / DB_NAME)
    with pytest.raises(LibraryError, match="新しいバージョン"):
        Library(root)
    assert _user_version(root / DB_NAME) == len(MIGRATIONS)
    assert _digest(root / DB_NAME) == before


def test_newer_library_db_writes_nothing(root):
    """library.sqlite3 が新しい版なら、どちらの DB にも書かずに止まる。"""
    _set_user_version(root / DB_NAME, len(MIGRATIONS) + 1)
    before = {name: _digest(root / name) for name in (DB_NAME, STATE_DB_NAME)}
    with pytest.raises(LibraryError, match="新しいバージョン"):
        Library(root)
    assert {name: _digest(root / name) for name in (DB_NAME, STATE_DB_NAME)} == before


# -- 移行の前のバックアップ（W5） -------------------------------------------------

NEXT = "ALTER TABLE papers ADD COLUMN x TEXT"


def _with_collection(root, name="Collection A"):
    lib = Library(root)
    lib._db.execute("INSERT INTO collections (name) VALUES (?)", (name,))
    lib.close()


def _backups(root):
    return sorted(p.name for p in (root.parent / "library-backups").iterdir())


def test_backup_is_made_before_a_migration(root, monkeypatch):
    from spectra.library.store import RESTORE_README, migration_backup_dir

    _with_collection(root)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    Library(root).close()
    folder = migration_backup_dir(root)
    assert _user_version(folder / DB_NAME) == len(MIGRATIONS)  # 移行の前の版のまま
    assert _user_version(root / DB_NAME) == len(MIGRATIONS) + 1
    db = sqlite3.connect(folder / DB_NAME)
    assert db.execute("SELECT name FROM collections").fetchall() == [("Collection A",)]
    db.close()
    assert (folder / STATE_DB_NAME).is_file()
    assert (folder / RESTORE_README).read_text(encoding="utf-8")
    assert not list(folder.glob("*.pdf"))


def test_no_backup_without_a_migration(root):
    _with_collection(root)
    Library(root).close()
    assert not (root.parent / "library-backups").exists()


def test_no_backup_for_a_new_library(tmp_path, monkeypatch):
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    root = tmp_path / "data" / "library"
    Library(root).close()
    assert not (root.parent / "library-backups").exists()


def test_backup_keeps_only_the_latest_generation(root, monkeypatch):
    from spectra.library.store import migration_backup_dir

    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    Library(root).close()
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT, "ALTER TABLE papers ADD COLUMN y TEXT"])
    Library(root).close()
    assert _backups(root) == ["before-migration"]
    assert _user_version(migration_backup_dir(root) / DB_NAME) == len(MIGRATIONS) + 1


def test_backup_leaves_sync_backups_alone(root, monkeypatch):
    sync_backup = root.parent / "library-backups" / "20260101-000000"
    sync_backup.mkdir(parents=True)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    Library(root).close()
    assert _backups(root) == ["20260101-000000", "before-migration"]


def test_migration_stops_when_the_backup_fails(root, monkeypatch):
    """バックアップを作れなければ、移行せずに止まる。"""
    (root.parent / "library-backups").write_text("not a folder")
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    with pytest.raises(LibraryError, match="バックアップを作れません"):
        Library(root)
    assert _user_version(root / DB_NAME) == len(MIGRATIONS)


def test_failed_migration_points_to_the_backup(root, monkeypatch):
    from spectra.library.store import migration_backup_dir

    _with_collection(root)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, "ALTER TABLE no_such_table ADD COLUMN x"])
    with pytest.raises(LibraryError) as info:
        Library(root)
    assert str(migration_backup_dir(root)) in info.value.user_message()
    assert _user_version(root / DB_NAME) == len(MIGRATIONS)  # 失敗した段は戻る
    assert _user_version(migration_backup_dir(root) / DB_NAME) == len(MIGRATIONS)


def test_backup_restores_with_restore_backup(root, monkeypatch):
    """移行の前のバックアップは、同期のバックアップと同じ restore_backup で戻せる。"""
    from spectra.library.store import migration_backup_dir, restore_backup

    _with_collection(root)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    Library(root).close()
    restore_backup(migration_backup_dir(root), root)
    assert _user_version(root / DB_NAME) == len(MIGRATIONS)


def test_backup_of_an_unfinished_migration_is_kept_until_it_succeeds(root, monkeypatch):
    """移行が途中で失敗したら、成功するまで最初のバックアップを残し、成功したら次の移行では新しく取る。"""
    from spectra.library.store import MIGRATION_PENDING, migration_backup_dir

    folder = migration_backup_dir(root)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT])
    monkeypatch.setattr("spectra.library.store.STATE_MIGRATIONS", [*STATE_MIGRATIONS, "SELECT * FROM state.no_such_table"])
    for _ in range(2):
        with pytest.raises(LibraryError):
            Library(root)
        assert (folder / MIGRATION_PENDING).is_file()
        assert _user_version(folder / DB_NAME) == len(MIGRATIONS)  # 途中まで移行した DB で上書きしない
    monkeypatch.setattr("spectra.library.store.STATE_MIGRATIONS", [*STATE_MIGRATIONS, "CREATE TABLE state.x (v)"])
    Library(root).close()
    assert not (folder / MIGRATION_PENDING).exists()
    assert _user_version(folder / DB_NAME) == len(MIGRATIONS)
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, NEXT, "ALTER TABLE papers ADD COLUMN y TEXT"])
    Library(root).close()
    assert _user_version(folder / DB_NAME) == len(MIGRATIONS) + 1  # 次の移行では、新しく取り直す


def test_backup_is_retaken_after_restoring_it_and_using_the_old_version(root, monkeypatch):
    """移行に失敗 → バックアップから戻す → 古い版で変更 → もう一度失敗、の順なら、戻した後の変更を含めて取り直す。"""
    from spectra.library.store import migration_backup_dir, restore_backup

    folder = migration_backup_dir(root)
    future = [*MIGRATIONS, NEXT]
    failing_state = [*STATE_MIGRATIONS, "SELECT * FROM state.no_such_table"]
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", future)
    monkeypatch.setattr("spectra.library.store.STATE_MIGRATIONS", failing_state)
    with pytest.raises(LibraryError):
        Library(root)
    restore_backup(folder, root)
    # 古い版の Spectra で使う（古い版は印を知らないので、印はバックアップのフォルダに残る）
    db = sqlite3.connect(root / DB_NAME)
    db.execute("INSERT INTO collections (name) VALUES ('Added after restoring')")
    db.commit()
    db.close()
    with pytest.raises(LibraryError):
        Library(root)
    db = sqlite3.connect(folder / DB_NAME)
    assert db.execute("SELECT name FROM collections").fetchall() == [("Added after restoring",)]
    db.close()
