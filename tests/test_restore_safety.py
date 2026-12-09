"""バックアップから戻すときの安全: 失敗しても今のライブラリを失わない、戻した後の追加で PDF を消さない、など。"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys

import pytest
from pdf_factory import make_library_paper

from spectra.library import Library, LibraryError
from spectra.library.store import (
    DB_NAME,
    MIGRATIONS,
    STATE_DB_NAME,
    migration_backup_dir,
    restore_backup,
)

SYNC_DB_NAME = "sync.sqlite3"
RESTORE_MARKER = "restoring.json"  # 入れ替えの途中を示す印（store.RESTORE_MARKER）

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX のリンク・権限")


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pdf(tmp_path, seed):
    path = tmp_path / f"paper-{seed}.pdf"
    make_library_paper(str(path), seed=seed)
    return path


def _user_version(path) -> int:
    db = sqlite3.connect(path)
    try:
        return int(db.execute("PRAGMA user_version").fetchone()[0])
    finally:
        db.close()


@pytest.fixture()
def root(tmp_path):
    return tmp_path / "data" / "library"


@pytest.fixture()
def backed_up(root, tmp_path):
    """論文 1 本のライブラリのバックアップを取り、その後に 2 本目を足した状態（閉じてある）。(バックアップ, 2 本目) を返す。"""
    lib = Library(root)
    lib.add(_pdf(tmp_path, 1))
    backup = lib.backup_to(tmp_path / "backup")
    second, _ = lib.add(_pdf(tmp_path, 2))
    lib.close()
    return backup, second


def _papers(root):
    lib = Library(root)
    try:
        return sorted(p.id for p in lib.papers())
    finally:
        lib.close()


# -- 写す途中・入れ替える途中の失敗 --------------------------------------------------


def test_a_failed_copy_keeps_the_current_library(root, backed_up, monkeypatch):
    """2 つ目の DB を写す途中で失敗しても、今の DB は消えず、そのまま開ける。"""
    backup, second = backed_up
    before = {n: _digest(root / n) for n in (DB_NAME, STATE_DB_NAME)}
    real = shutil.copyfile
    calls = []

    def flaky(src, dst, *a, **kw):
        calls.append(src)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(shutil, "copyfile", flaky)
    with pytest.raises(LibraryError, match="ライブラリは変更していません"):
        restore_backup(backup, root)
    monkeypatch.setattr(shutil, "copyfile", real)
    assert {n: _digest(root / n) for n in (DB_NAME, STATE_DB_NAME)} == before
    assert second.id in _papers(root)
    assert not [p for p in root.iterdir() if p.name.startswith(".restore-")]


def test_a_failed_swap_puts_the_current_library_back(root, backed_up, monkeypatch):
    """DB を入れ替える途中（今の DB を退避した後）で失敗したら、退避した DB を戻す。"""
    backup, second = backed_up
    before = _digest(root / DB_NAME)
    real = os.replace

    def flaky(src, dst):
        if str(src).endswith(STATE_DB_NAME) and ".restore-" in str(src):
            raise OSError(5, "Input/output error")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(LibraryError, match="今のライブラリはそのまま"):
        restore_backup(backup, root)
    monkeypatch.setattr(os, "replace", real)
    assert _digest(root / DB_NAME) == before
    assert second.id in _papers(root)
    assert not [p for p in root.iterdir() if p.name.startswith((".restore-", ".before-restore-"))]


def test_a_restore_keeps_the_library_it_replaced(root, backed_up):
    """戻せたら、戻す前の DB 一式を library-backups/before-restore-*/ に残す（同期の記録も、戻せば外れる）。"""
    backup, second = backed_up
    lib = Library(root)
    lib.close()
    sqlite3.connect(root / SYNC_DB_NAME).close()
    before = _digest(root / DB_NAME)
    kept = restore_backup(backup, root)
    assert kept is not None and kept.parent == root.parent / "library-backups"
    assert kept.name.startswith("before-restore-")
    assert _digest(kept / DB_NAME) == before and (kept / SYNC_DB_NAME).exists()
    assert not (kept / RESTORE_MARKER).exists()
    assert not (root / SYNC_DB_NAME).exists()
    assert second.id not in _papers(root)


def test_a_newer_backup_is_refused_without_touching_the_library(root, backed_up):
    backup, second = backed_up
    db = sqlite3.connect(backup / DB_NAME)
    db.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    db.close()
    before = _digest(root / DB_NAME)
    with pytest.raises(LibraryError, match="新しいバージョン"):
        restore_backup(backup, root)
    assert _digest(root / DB_NAME) == before and second.id in _papers(root)


def test_a_broken_backup_is_refused_without_touching_the_library(root, backed_up):
    backup, second = backed_up
    (backup / STATE_DB_NAME).write_bytes(b"not a database" * 100)
    before = _digest(root / DB_NAME)
    with pytest.raises(LibraryError):
        restore_backup(backup, root)
    assert _digest(root / DB_NAME) == before and second.id in _papers(root)


# -- 強制終了などで途中で止まった復元を、次に開くときに片付ける -------------------------


def _interrupt_after_moving_aside(root, backup):
    """今の DB 一式を退避し、写した library.sqlite3 だけを入れたところで止まった状態を作る。"""
    from spectra.library import store

    real = os.replace

    def stop(src, dst):
        if str(src).endswith(STATE_DB_NAME) and ".restore-" in str(src):
            raise KeyboardInterrupt  # 強制終了の代わり（OSError ではないので、その場では戻さない）
        return real(src, dst)

    store.os.replace = stop
    try:
        with pytest.raises(KeyboardInterrupt):
            restore_backup(backup, root)
    finally:
        store.os.replace = real


def test_an_interrupted_swap_is_rolled_back_on_the_next_start(root, backed_up):
    backup, second = backed_up
    before = {n: _digest(root / n) for n in (DB_NAME, STATE_DB_NAME)}
    _interrupt_after_moving_aside(root, backup)
    assert [p for p in root.iterdir() if p.name.startswith(".before-restore-")]
    assert not (root / STATE_DB_NAME).exists()
    assert second.id in _papers(root)  # 開くときに、退避した DB を戻す
    assert {n: _digest(root / n) for n in (DB_NAME, STATE_DB_NAME)} == before
    assert not [p for p in root.iterdir() if p.name.startswith((".restore-", ".before-restore-"))]


def test_a_finished_swap_left_in_the_folder_is_kept_as_a_backup(root, backed_up):
    """入れ替えは済み、退避した DB を library-backups/ に移す前に止まっていたら、次に開くときに移す。"""
    backup, second = backed_up
    aside = root / ".before-restore-x"
    aside.mkdir()
    shutil.copyfile(root / DB_NAME, aside / DB_NAME)
    restore_backup(backup, root)
    assert second.id not in _papers(root)
    assert not aside.exists()
    kept = sorted((root.parent / "library-backups").glob("before-restore-*"))
    assert len(kept) == 2


def test_a_leftover_staging_folder_is_removed(root, backed_up):
    _, second = backed_up
    (root / ".restore-x").mkdir()
    (root / ".restore-x" / DB_NAME).write_bytes(b"partial")
    assert second.id in _papers(root)
    assert not (root / ".restore-x").exists()


# -- 戻した後の追加で、残っている PDF を消さない ---------------------------------------


def test_adding_after_a_restore_keeps_the_pdf_of_a_paper_added_after_the_backup(root, backed_up, tmp_path):
    """バックアップ → 2 本目を追加 → 戻す → 3 本目を追加、で 2 本目の files/<id>/ を消さず、同じ ID も使わない。"""
    backup, second = backed_up
    kept = root / "files" / str(second.id) / "original.pdf"
    before = _digest(kept)
    restore_backup(backup, root)
    lib = Library(root)
    try:
        source = _pdf(tmp_path, 3)
        third, existed = lib.add(source)
        assert not existed and third.id > second.id
        assert _digest(third.pdf_path) == _digest(source)
    finally:
        lib.close()
    assert _digest(kept) == before


def test_sync_insert_after_a_restore_skips_the_ids_of_leftover_files(root, backed_up):
    backup, second = backed_up
    restore_backup(backup, root)
    lib = Library(root)
    try:
        paper = lib.sync_insert("0" * 64, "remote.pdf", 1, 0.0)
        assert paper.id > second.id
        assert not paper.pdf_path.exists()  # 残っている 2 本目の PDF を、この論文のものとして見せない
    finally:
        lib.close()
    assert (root / "files" / str(second.id) / "original.pdf").exists()


def test_ids_continue_after_deleted_papers(root, tmp_path):
    """削除した論文の ID も使い回さない（sqlite_sequence を見る）。"""
    lib = Library(root)
    try:
        first, _ = lib.add(_pdf(tmp_path, 1))
        lib.purge(first.id)
        again, _ = lib.add(_pdf(tmp_path, 2))
        assert again.id > first.id
    finally:
        lib.close()


# -- 移行の前のバックアップの入れ替えが途中で止まったとき -------------------------------


def test_the_migration_backup_is_recovered_from_old(root):
    Library(root).close()
    folder = migration_backup_dir(root)
    old = folder.with_name(folder.name + ".old")
    old.mkdir(parents=True)
    (old / DB_NAME).write_bytes(b"backup")
    assert not folder.exists()
    Library(root).close()
    assert (folder / DB_NAME).read_bytes() == b"backup" and not old.exists()


def test_the_migration_backup_is_not_replaced_by_old_when_it_exists(root):
    Library(root).close()
    folder = migration_backup_dir(root)
    folder.mkdir(parents=True)
    (folder / DB_NAME).write_bytes(b"current")
    old = folder.with_name(folder.name + ".old")
    old.mkdir()
    (old / DB_NAME).write_bytes(b"older")
    Library(root).close()
    assert (folder / DB_NAME).read_bytes() == b"current"


# -- 決まった名前の一時ファイルを使わない ----------------------------------------------


@posix_only
def test_writing_a_pdf_does_not_follow_a_planted_tmp_link(tmp_path):
    """前は <名前>.tmp という決まった名前に書いていたので、置かれたリンクの先を書き換えた。"""
    from spectra.library.store import _write_atomic

    target = tmp_path / "outside.txt"
    target.write_text("keep")
    path = tmp_path / "files" / "1" / "original.pdf"
    path.parent.mkdir(parents=True)
    path.with_name(path.name + ".tmp").symlink_to(target)
    _write_atomic(path, b"%PDF data")
    assert path.read_bytes() == b"%PDF data" and not path.is_symlink()
    assert target.read_text() == "keep"


@posix_only
def test_the_key_file_is_private_even_with_a_stale_tmp(tmp_path):
    from spectra.config.secrets import SecretStore

    path = tmp_path / "config" / "credentials.json"
    path.parent.mkdir()
    target = tmp_path / "outside.json"
    target.write_text("keep")
    path.with_suffix(".tmp").symlink_to(target)  # 前の版が使っていた名前
    store = SecretStore(fallback_file=path, use_keyring=False)
    store.set("gemini", "secret-value")
    assert path.stat().st_mode & 0o777 == 0o600
    assert target.read_text() == "keep"
    assert store.get("gemini", use_env=False) == "secret-value"


def test_a_failed_chmod_of_the_key_file_is_logged(tmp_path, monkeypatch, caplog):
    from spectra.config import secrets

    def refuse(*a, **kw):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(secrets.os, "chmod", refuse)
    store = secrets.SecretStore(fallback_file=tmp_path / "credentials.json", use_keyring=False)
    with caplog.at_level(logging.WARNING):
        store.set("gemini", "secret-value")
    assert "permissions of the key file" in caplog.text


@posix_only
def test_copying_from_the_sync_folder_does_not_follow_a_planted_link(tmp_path):
    from spectra.library.sync.storage import FolderStorage

    remote = tmp_path / "remote"
    remote.mkdir()
    (remote / "a.pdf").write_bytes(b"remote data")
    target = tmp_path / "outside.txt"
    target.write_text("keep")
    dest = tmp_path / "local" / "a.pdf.tmp"
    dest.parent.mkdir()
    dest.symlink_to(target)
    FolderStorage(remote).copy_to("a.pdf", dest)
    assert dest.read_bytes() == b"remote data" and not dest.is_symlink()
    assert target.read_text() == "keep"


def test_restore_marker_lists_only_database_files(root, backed_up):
    """印に知らない名前が書かれていても、戻すときに DB 以外のファイルを消さない。"""
    backup, second = backed_up
    _interrupt_after_moving_aside(root, backup)
    aside = next(p for p in root.iterdir() if p.name.startswith(".before-restore-"))
    marker = json.loads((aside / RESTORE_MARKER).read_text())
    (aside / RESTORE_MARKER).write_text(json.dumps({"moved": [*marker["moved"], "../outside"]}))
    (root.parent / "outside").write_text("keep")
    assert second.id in _papers(root)
    assert (root.parent / "outside").read_text() == "keep"
    assert _user_version(root / DB_NAME) == len(MIGRATIONS)


def test_an_empty_aside_left_before_the_marker_is_removed(root, backed_up):
    """退避用のフォルダを作った直後（印を書く前）に止まったら、空のフォルダを before-restore-* として残さない。"""
    _, second = backed_up
    (root / ".before-restore-x").mkdir()
    partial = root / ".before-restore-y"
    partial.mkdir()
    (partial / f".{RESTORE_MARKER}.abc.tmp").write_text("{")  # 印を書いている途中の一時ファイル
    assert second.id in _papers(root)
    assert not (root / ".before-restore-x").exists() and not partial.exists()
    assert not list((root.parent / "library-backups").glob("before-restore-*"))


def test_the_marker_reaches_the_disk_before_anything_is_moved(root, backed_up, monkeypatch):
    """印は fsync してから DB を移す（電源が落ちても「移した後なのに印が空」にならない）。"""
    from spectra.config import private

    backup, _ = backed_up
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        events.append("fsync")
        return real_fsync(fd)

    def replace(src, dst):
        events.append(("replace", os.path.basename(str(dst))))
        return real_replace(src, dst)

    monkeypatch.setattr(private.os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    restore_backup(backup, root)
    marker = events.index(("replace", RESTORE_MARKER))
    first_db = next(i for i, e in enumerate(events) if isinstance(e, tuple) and e[1] == DB_NAME)
    assert "fsync" in events[:marker]  # 印の中身
    if private.POSIX:  # 置き換えたこと（フォルダ）。Windows ではフォルダを開いて fsync できないので、しない
        assert "fsync" in events[marker:first_db]
    assert marker < first_db
