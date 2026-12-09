"""手元に置く利用者のデータを、持ち主だけが読み書きできるようにする（ファイル 600・フォルダ 700）。"""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path

import pytest

from spectra.config import paths, private
from spectra.library import Library
from spectra.library.sync.device import load_device
from spectra.library.sync.state import SyncState
from spectra.translate.cache import TranslationCache, cache_key

posix = pytest.mark.skipif(os.name != "posix", reason="権限のビットは POSIX だけ")


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.fixture
def loose_umask():
    """ほかの利用者も読める権限で作る環境（umask 022）。何もしなければ 644・755 になる。"""
    old = os.umask(0o022)
    yield
    os.umask(old)


@posix
def test_new_caches_databases_and_device_file_are_private(loose_umask):
    cache = TranslationCache(paths.translation_cache_file())
    cache.put_many({cache_key("ns", "text"): "訳"})
    lib = Library()
    state = SyncState(lib.root / "sync.sqlite3")
    state.set_meta("k", "v")
    load_device(paths.device_file())

    db = paths.translation_cache_file()
    for p in (db, db.with_name(db.name + "-wal"), lib.root / "library.sqlite3", lib.root / "state.sqlite3", lib.root / "sync.sqlite3"):
        assert p.exists() and mode(p) == 0o600, p
    assert mode(paths.device_file()) == 0o600
    for d in (paths.cache_dir(), lib.root):
        assert mode(d) == 0o700, d


@posix
def test_backups_are_private(loose_umask):
    lib = Library()
    folder = lib.backup_to(lib.root.parent / "library-backups" / "20260101-000000")
    assert mode(folder.parent) == 0o700 and mode(folder) == 0o700
    for name in ("library.sqlite3", "state.sqlite3"):
        assert mode(folder / name) == 0o600


@posix
def test_the_backup_before_a_migration_is_private(loose_umask, tmp_path, monkeypatch):
    from spectra.library.store import MIGRATIONS

    root = tmp_path / "library"
    lib = Library(root)
    lib._db.execute("INSERT INTO collections (name) VALUES ('A')")  # 空のライブラリでは、移行の前のバックアップを作らない
    lib.close()
    # 移行を 1 段足して、次に開くときに移行（とその前のバックアップ）を起こす
    monkeypatch.setattr("spectra.library.store.MIGRATIONS", [*MIGRATIONS, "ALTER TABLE papers ADD COLUMN x TEXT"])
    Library(root).close()
    backup = root.parent / "library-backups" / "before-migration"
    assert mode(backup) == 0o700
    files = [p for p in backup.iterdir()]
    assert files and all(mode(p) == 0o600 for p in files)


@posix
def test_old_files_are_made_private_on_startup(loose_umask, tmp_path):
    lib_dir = paths.library_dir()
    lib_dir.mkdir(parents=True)
    backups = lib_dir.parent / "library-backups" / "20250101-000000"
    backups.mkdir(parents=True)
    paths.log_dir().mkdir(parents=True)
    paths.cache_dir().mkdir(parents=True)
    paths.config_dir().mkdir(parents=True, exist_ok=True)
    old = [
        paths.translation_cache_file(),
        paths.translation_cache_file().with_name("translations.sqlite3-wal"),
        lib_dir / "library.sqlite3",
        lib_dir / "sync.sqlite3-shm",
        backups / "library.sqlite3",
        paths.log_dir() / "spectra.log",
        paths.log_dir() / "spectra.log.1",
        paths.device_file(),
    ]
    for p in old:
        p.write_text("x")
        os.chmod(p, 0o644)
    # 利用者が選んだ同期フォルダと、バックアップのフォルダからの外へのリンクの先には触らない
    sync = tmp_path / "Spectra Sync"
    sync.mkdir()
    (sync / "format.json").write_text("{}")
    os.chmod(sync / "format.json", 0o644)
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    os.chmod(outside, 0o644)
    (backups / "link").symlink_to(outside)

    private.secure_existing()

    for p in old:
        assert mode(p) == 0o600, p
    for d in (lib_dir, backups, backups.parent, paths.log_dir(), paths.cache_dir()):
        assert mode(d) == 0o700, d
    assert mode(sync / "format.json") == 0o644
    assert mode(outside) == 0o644


@posix
def test_the_log_file_stays_private_after_rotation(loose_umask, tmp_path):
    from spectra.ui.app import _PrivateRotatingFileHandler

    path = tmp_path / "spectra.log"
    handler = _PrivateRotatingFileHandler(path, maxBytes=200, backupCount=2, encoding="utf-8")
    log = logging.getLogger("test.private.log")
    log.addHandler(handler)
    try:
        for i in range(20):
            log.warning("line %d %s", i, "x" * 40)
    finally:
        log.removeHandler(handler)
        handler.close()
    assert (tmp_path / "spectra.log.1").exists()
    for p in tmp_path.glob("spectra.log*"):
        assert mode(p) == 0o600, p


def test_nothing_is_changed_where_permission_bits_do_not_apply(monkeypatch, tmp_path):
    """Windows（POSIX でない）では chmod を呼ばない（読み取り専用の印を変えてしまわない）。例外も出さない。"""
    calls = []
    monkeypatch.setattr(private, "POSIX", False)
    monkeypatch.setattr(private.os, "chmod", lambda *a, **k: calls.append(a))
    (tmp_path / "f").write_text("x")
    private.tighten(tmp_path / "f", private.FILE_MODE)
    private.tighten_tree(tmp_path)
    private.secure_existing()
    private.private_sqlite(tmp_path / "db" / "x.sqlite3")
    private.write_private_text(tmp_path / "t.json", "{}")
    assert calls == []
    assert (tmp_path / "t.json").read_text(encoding="utf-8") == "{}"


@posix
def test_a_file_that_cannot_be_changed_does_not_stop_the_app(monkeypatch, tmp_path, caplog):
    def refuse(*_a, **_k):
        raise PermissionError("not the owner")

    (tmp_path / "f").write_text("x")
    os.chmod(tmp_path / "f", 0o644)
    monkeypatch.setattr(private.os, "chmod", refuse)
    with caplog.at_level(logging.INFO, logger="spectra.config.private"):
        private.tighten(tmp_path / "f", private.FILE_MODE)
    assert "cannot make" in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="同じ確認は POSIX で足りる")
def test_files_that_are_already_private_are_left_alone(monkeypatch, tmp_path):
    (tmp_path / "f").write_text("x")
    os.chmod(tmp_path / "f", 0o600)
    calls = []
    monkeypatch.setattr(private.os, "chmod", lambda *a, **k: calls.append(a))
    private.tighten(tmp_path / "f", private.FILE_MODE)
    assert calls == []


@posix
def test_every_folder_the_app_creates_is_private_on_first_launch(loose_umask, tmp_path, monkeypatch):
    """初回の起動で、無かった親のフォルダ（data/ など）も 700 で作る（mkdir(parents=True) の mode は末端にしか効かない）。"""
    home = tmp_path / "fresh" / "spectra"
    monkeypatch.setenv("SPECTRA_HOME", str(home))
    Library().close()
    private.private_dir(paths.cache_dir() / "a" / "b")
    before = mode(tmp_path)
    for d in (home.parent, home, paths.data_dir(), paths.library_dir(), paths.library_dir() / "files", paths.cache_dir() / "a"):
        assert mode(d) == 0o700, d
    assert mode(tmp_path) == before  # もとからあったフォルダは変えない


@posix
def test_an_existing_parent_folder_is_left_as_it_is(loose_umask, tmp_path):
    parent = tmp_path / "shared"
    parent.mkdir(mode=0o755)
    os.chmod(parent, 0o755)
    private.private_dir(parent / "mine")
    assert mode(parent) == 0o755 and mode(parent / "mine") == 0o700


@posix
def test_tightening_keeps_the_owner_bits(tmp_path):
    """持ち主の権限は足さない: 読み取り専用のファイルに書き込みの権限を付けない。"""
    cases = {"ro.txt": (0o444, 0o400), "rw.txt": (0o644, 0o600), "x.sh": (0o755, 0o600), "wo.txt": (0o266, 0o200)}
    for name, (before, _) in cases.items():
        (tmp_path / name).write_text("x")
        os.chmod(tmp_path / name, before)
    for name, (_, after) in cases.items():
        private.tighten(tmp_path / name, private.FILE_MODE)
        assert mode(tmp_path / name) == after, name
    folder = tmp_path / "ro-dir"
    folder.mkdir()
    os.chmod(folder, 0o555)
    private.tighten(folder, private.DIR_MODE)
    assert mode(folder) == 0o500
    os.chmod(folder, 0o700)


@posix
def test_the_cli_makes_old_files_private(loose_umask, capsys):
    from spectra.cli import main

    lib = Library()
    backup = lib.backup_to(lib.root.parent / "library-backups" / "20260101-000000") / "library.sqlite3"
    lib.close()
    os.chmod(backup, 0o644)  # 以前の版が作ったバックアップ（ライブラリを開くだけでは直らない）
    os.chmod(backup.parent, 0o755)
    assert main(["library", "list"]) == 0
    assert mode(backup) == 0o600 and mode(backup.parent) == 0o700
