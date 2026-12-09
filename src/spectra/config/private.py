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

import contextlib
import logging
import os
import stat
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)

POSIX = os.name == "posix"
FILE_MODE = 0o600
DIR_MODE = 0o700
SQLITE_SIDECARS = ("", "-wal", "-shm", "-journal")


def tighten(path: Path, mode: int) -> None:
    """path（ファイルかフォルダ）に、持ち主以外の権限があれば外す。無い・リンクなら何もしない。

    持ち主の権限は今のものを基準にし、mode（FILE_MODE・DIR_MODE）にない権限だけを外す。足すことはしない
    （読み取り専用の 0444 のファイルは 0400 にし、書き込みの権限を付けない）。
    """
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
        os.chmod(path, stat.S_IMODE(st.st_mode) & mode & 0o700)
    except OSError as e:
        log.info("cannot make %s private: %s", path, e)


def private_dir(path: Path) -> Path:
    """フォルダを作り（あれば、そのまま）、700 にする。

    無い親のフォルダも、上から順に 700 で作る（mkdir(parents=True) の mode は末端にしか効かず、途中のフォルダは
    umask のまま 755 になる）。もとからあった親のフォルダ（ホームなど）の権限は変えない。
    """
    path = Path(path)
    missing = []
    current = path
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for folder in reversed(missing):
        with contextlib.suppress(FileExistsError):  # 同時に作られた
            folder.mkdir(mode=DIR_MODE)
        tighten(folder, DIR_MODE)  # umask で mode が削られても 700 に（足りない権限は足さない）
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)  # ファイルなどがあれば、ここで FileExistsError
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


def write_atomic(path: Path, data: bytes, *, durable: bool = False) -> None:
    """data を path に書く。同じフォルダに一意の名前の一時ファイル（600。排他で作る）を作って書き、置き換える。

    一時ファイルの名前は毎回違うので、前回の残りや、置かれたシンボリックリンクを開いて書き換えることがない。
    途中で失敗したら一時ファイルを消し、path は前の中身のまま残る。
    durable: 中身と、置き換えたこと（フォルダ）をディスクに書き出してから戻る（電源が落ちても、書いた後の操作より先に残る）。
    """
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            if durable:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if durable:
        _fsync_dir(path.parent)


def _fsync_dir(folder: Path) -> None:
    """フォルダの中の名前の変更（作成・置き換え）をディスクに書き出す。POSIX だけ（Windows ではフォルダを開けない）。"""
    if not POSIX:
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def open_exclusive(path: Path):
    """path を新しく作って書き込み用に開く（600）。同じ名前のもの（前回の残り・リンク）は先に消し、リンクの先は書き換えない。

    消した直後に別のものが置かれたら、開かずに FileExistsError になる（O_EXCL）。
    """
    path = Path(path)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)  # リンクなら、リンクそのものを消す
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, FILE_MODE), "wb")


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
