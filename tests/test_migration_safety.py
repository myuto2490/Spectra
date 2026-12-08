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
