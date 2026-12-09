"""手元に置く利用者のデータ（訳文のキャッシュ・ライブラリの DB・バックアップ・ログ・端末の情報）を、持ち主だけが
読み書きできるようにする。ファイルは 600、フォルダは 700（本文検索の索引と同じ）。

- 新しく作るファイルは、はじめから 600 で作る（SQLite の -wal・-shm は本体と同じ権限で作られる）。
- 以前の版が作った既存のファイルは、起動のときに secure_existing() で 600・700 に直す。
- 対象は、Spectra が自分の場所（設定・データ・キャッシュ・ログのフォルダ）に作るものだけ。同期フォルダなど、利用者が
  選んだ場所のファイルには触らない。シンボリックリンクはたどらない。
- 権限のビットは POSIX（macOS・Linux）のものなので、Windows では何もしない（Windows の os.chmod は読み取り専用の
  印を変えるだけで、ほかの利用者から隠すことはできない。既定でユーザーのフォルダは本人だけが読める）。
- 直せなかったとき（ほかの利用者のファイル・読み取り専用のディスクなど）は、ログに残して先へ進む（起動は止めない）。
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

log = logging.getLogger(__name__)

POSIX = os.name == "posix"
FILE_MODE = 0o600
DIR_MODE = 0o700
SQLITE_SIDECARS = ("", "-wal", "-shm", "-journal")


def tighten(path: Path, mode: int) -> None:
    """path（ファイルかフォルダ）に、持ち主以外の権限があれば外して mode にする。無い・リンクなら何もしない。"""
    if not POSIX:
        return
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as e:
        log.info("cannot check permissions of %s: %s", path, e)
        return
    if stat.S_ISLNK(st.st_mode) or not (st.st_mode & 0o077):
        return
    try:
        os.chmod(path, mode)
    except OSError as e:
        log.info("cannot make %s private: %s", path, e)


def private_dir(path: Path) -> Path:
    """フォルダを作り（あれば、そのまま）、700 にする。"""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    tighten(path, DIR_MODE)
    return path


def private_sqlite(path: Path) -> Path:
    """SQLite の DB を開く前に呼ぶ。入れるフォルダを 700 にし、DB が無ければ 600 で作り、あれば -wal・-shm とともに 600 にする。"""
    path = Path(path)
    private_dir(path.parent)
    if POSIX and not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, FILE_MODE))
    for suffix in SQLITE_SIDECARS:
        tighten(path.with_name(path.name + suffix), FILE_MODE)
    return path


def write_private_text(path: Path, text: str) -> None:
    """text を 600 のファイルに書く（あれば中身を置き換える）。"""
    path = Path(path)
    if POSIX:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        tighten(path, FILE_MODE)  # 以前の版が 644 で作ったファイル（os.open の mode は新しく作るときだけ効く）
    else:
        path.write_text(text, encoding="utf-8")


def tighten_tree(root: Path) -> None:
    """root とその中のフォルダを 700、ファイルを 600 にする（リンクはたどらない）。"""
    root = Path(root)
    if not POSIX or not root.is_dir() or root.is_symlink():
        return
    tighten(root, DIR_MODE)
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs:
            tighten(Path(current) / name, DIR_MODE)
        for name in files:
            tighten(Path(current) / name, FILE_MODE)


def secure_existing() -> None:
    """以前の版が作ったファイル・フォルダの権限を、起動のときに直す（何度呼んでもよい）。"""
    if not POSIX:
        return
    from . import paths

    library = paths.library_dir()
    for folder in (paths.config_dir(), paths.data_dir(), paths.cache_dir(), paths.log_dir(), library):
        tighten(folder, DIR_MODE)
    for name in (paths.settings_file(), paths.device_file()):
        tighten(name, FILE_MODE)
    for db in (paths.translation_cache_file(), paths.fulltext_index_file()):
        for suffix in SQLITE_SIDECARS:
            tighten(db.with_name(db.name + suffix), FILE_MODE)
    for db in _sqlite_files(library):
        tighten(db, FILE_MODE)
    tighten_tree(library.parent / "library-backups")
    log_dir = paths.log_dir()
    if log_dir.is_dir():
        for p in log_dir.glob("spectra.log*"):
            tighten(p, FILE_MODE)


def _sqlite_files(folder: Path) -> list[Path]:
    """folder の直下の SQLite の DB（library.sqlite3・state.sqlite3・sync.sqlite3）と、その -wal・-shm・-journal。"""
    try:
        return sorted(p for p in folder.glob("*.sqlite3*") if p.is_file() and not p.is_symlink())
    except OSError:
        return []
