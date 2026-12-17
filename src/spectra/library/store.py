"""論文ライブラリの保存（SQLite + PDF ファイル）。

library_dir()/
    library.sqlite3
    state.sqlite3                     この端末だけの状態（ゴミ箱）。library.sqlite3 の版を上げずに済むよう別ファイルにする
    files/<paper_id>/original.pdf     取り込んだ PDF のコピー
    files/<paper_id>/translated.pdf   訳文のみの版（出力形式は PDF出力のときに作り直す）
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from ..config import paths
from ..config.private import (
    FILE_MODE,
    private_dir,
    private_sqlite,
    tighten,
    tighten_tree,
    write_atomic,
    write_private_text,
)
from ..core.pipeline import open_document
from . import annotations as A
from .errors import LibraryError, PaperNotFound
from .metadata import extract_local
from .models import (
    LOCAL_MARK_KEY,
    MAX_ANNOTATIONS,
    META_STATUSES,
    NOTE_MAX_CHARS,
    AddResult,
    Annotation,
    Author,
    Collection,
    LibraryEvent,
    Metadata,
    Paper,
    Translation,
)

log = logging.getLogger(__name__)

DB_NAME = "library.sqlite3"
STATE_DB_NAME = "state.sqlite3"
TRASH_DAYS = 30
SYNC_DB_NAME = "sync.sqlite3"  # 同期の記録（spectra.library.sync が作る）
# DB 一式（復元で入れ替えるもの）
DB_FILES = tuple(f"{n}{s}" for n in (DB_NAME, STATE_DB_NAME, SYNC_DB_NAME) for s in ("", "-wal", "-shm"))
RESTORE_MARKER = "restoring.json"  # 復元の入れ替えの途中の印（退避したフォルダの中。退避した DB の名前を書く）
MIGRATION_BACKUP_NAME = "before-migration"  # library-backups/ の中の、移行の前のバックアップ（直近 1 世代）
RESTORE_README = "README.txt"
MIGRATION_PENDING = "migration-pending"  # バックアップの中の印。移行が全部終わるまで残し、その間はバックアップを作り直さない

# 1 要素が 1 バージョン。PRAGMA user_version に適用済みの数を記録し、足りない分を順に流す。
# 既存の要素は書き換えず、変更は末尾に追加すること。
MIGRATIONS: list[str] = [
    """
    CREATE TABLE papers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sha256 TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        source_path TEXT NOT NULL DEFAULT '',
        page_count INTEGER NOT NULL DEFAULT 0,
        added_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_opened_at REAL,
        favorite INTEGER NOT NULL DEFAULT 0,
        meta_status TEXT NOT NULL DEFAULT 'pending',
        meta_source TEXT NOT NULL DEFAULT '',
        edited TEXT NOT NULL DEFAULT '[]',
        title TEXT NOT NULL DEFAULT '',
        authors TEXT NOT NULL DEFAULT '[]',
        year INTEGER,
        venue TEXT NOT NULL DEFAULT '',
        volume TEXT NOT NULL DEFAULT '',
        issue TEXT NOT NULL DEFAULT '',
        pages TEXT NOT NULL DEFAULT '',
        doi TEXT NOT NULL DEFAULT '',
        arxiv_id TEXT NOT NULL DEFAULT '',
        abstract TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX papers_doi ON papers (doi);
    CREATE INDEX papers_arxiv ON papers (arxiv_id);
    CREATE TABLE collections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL
    );
    CREATE TABLE collection_papers (
        collection_id INTEGER NOT NULL REFERENCES collections (id) ON DELETE CASCADE,
        paper_id INTEGER NOT NULL REFERENCES papers (id) ON DELETE CASCADE,
        PRIMARY KEY (collection_id, paper_id)
    );
    CREATE TABLE translations (
        paper_id INTEGER PRIMARY KEY REFERENCES papers (id) ON DELETE CASCADE,
        model TEXT NOT NULL DEFAULT '',
        formality TEXT NOT NULL DEFAULT '',
        first_page INTEGER NOT NULL DEFAULT 0,
        last_page INTEGER,
        options TEXT NOT NULL DEFAULT '{}',
        segments INTEGER NOT NULL DEFAULT 0,
        untranslated INTEGER NOT NULL DEFAULT 0,
        chars INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    );
    """,
]

# state.sqlite3（ATTACH して "state" として使う）の移行。考え方は MIGRATIONS と同じ
STATE_MIGRATIONS: list[str] = [
    """
    CREATE TABLE state.trash (
        paper_id INTEGER PRIMARY KEY,
        trashed_at REAL NOT NULL
    );
    """,
]

# ノート（v0.4）。表を足すだけなので版は上げない（上げると、v0.3 以前でライブラリを開けなくなる）。古い版はこの表を無視する
NOTES_TABLE = """
CREATE TABLE IF NOT EXISTS state.notes (
    paper_id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    updated_at REAL,
    merged INTEGER NOT NULL DEFAULT 0   -- 同期で同時の編集を連結した
)
"""

# 注釈（v0.4）。ノートと同じく、表を足すだけで版は上げない
ANNOTATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS state.annotations (
    id TEXT PRIMARY KEY,
    paper_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    page INTEGER NOT NULL,
    quads TEXT NOT NULL,                -- [[x0, y0, x1, y1], …]（原文のページの座標）
    quote TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    comment_merged INTEGER NOT NULL DEFAULT 0
)
"""
ANNOTATIONS_INDEX = "CREATE INDEX IF NOT EXISTS state.annotations_paper ON annotations (paper_id)"

_TEXT_FIELDS = ("title", "venue", "volume", "issue", "pages", "doi", "arxiv_id", "abstract", "url")


class Library:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else paths.library_dir()
        # ライブラリ（論文・書誌情報・ノート・注釈）は持ち主だけが読めるようにする（フォルダは 700、DB は 600）
        private_dir(self.root)
        # 前回、復元や移行の前のバックアップの入れ替えの途中で止まっていたら、DB を開く（無ければ作る）前に戻す
        _recover_interrupted_restore(self.root)
        _recover_migration_backup(self.root)
        private_dir(self.root / "files")
        for name in (DB_NAME, STATE_DB_NAME):
            private_sqlite(self.root / name)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.root / DB_NAME), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._listeners: list[Callable[[LibraryEvent], None]] = []
        self._quiet = threading.local()
        with self._lock:
            self._db.execute("PRAGMA foreign_keys=ON")
            # 版の確認は、どちらの DB にも書き込む前に両方について行う（state だけが新しいときに、
            # library.sqlite3 だけが先に移行された状態で止まらないように）
            self._check_version("main", len(MIGRATIONS))
            self._db.execute("ATTACH DATABASE ? AS state", (str(self.root / STATE_DB_NAME),))
            self._check_version("state", len(STATE_MIGRATIONS))
            backup = self._backup_before_migration()
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA state.journal_mode=WAL")
            try:  # 移行の失敗だけを「更新できませんでした」にする（WAL の設定の失敗は、そのままの例外で出す）
                self._migrate()
                self._migrate_state()
            except sqlite3.Error as e:
                log.exception("library migration failed")
                self._db.close()
                hint = (
                    f"移行の前のバックアップが {backup} にあります。戻し方は、そのフォルダの {RESTORE_README} を見てください。"
                    if backup
                    else f"ライブラリのフォルダ（{self.root}）に書き込めるかを確かめてください。"
                )
                raise LibraryError("ライブラリを新しい形式に更新できませんでした。", hint=hint) from e
            # 移行が全部終わったので、次の移行では新しくバックアップを取ってよい
            (migration_backup_dir(self.root) / MIGRATION_PENDING).unlink(missing_ok=True)
            self._db.execute(NOTES_TABLE)
            self._db.execute(ANNOTATIONS_TABLE)
            self._db.execute(ANNOTATIONS_INDEX)
            # 完全に削除するときは 2 つの DB にまたがるので、途中で落ちた分の残りを掃除する
            self._db.execute("DELETE FROM state.trash WHERE paper_id NOT IN (SELECT id FROM main.papers)")
            self._db.execute("DELETE FROM state.notes WHERE paper_id NOT IN (SELECT id FROM main.papers)")
            self._db.execute("DELETE FROM state.annotations WHERE paper_id NOT IN (SELECT id FROM main.papers)")

    # -- 接続・移行 ----------------------------------------------------------

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _version(self, schema: str) -> int:
        return int(self._db.execute(f"PRAGMA {schema}.user_version").fetchone()[0])

    def _check_version(self, schema: str, known: int) -> None:
        """schema の版がこのアプリの知っている数より大きければ、何も書かずに閉じて止まる。"""
        if self._version(schema) > known:
            self._db.close()
            raise LibraryError(
                "新しいバージョンの Spectra で作成されたライブラリです。",
                hint="Spectra を最新版に更新してください。",
            )

    def _backup_before_migration(self) -> Path | None:
        """移行が走るときだけ、その前に DB を library-backups/before-migration/ に写す（直近 1 世代。PDF は写さない）。

        新しいライブラリ（まだ何も入っていない版 0）と、移行がないときは何もしない。写せなければ、何も変えずに止まる。
        前の移行が途中で失敗したまま（印 MIGRATION_PENDING が残っている）で、DB の版がバックアップのときより進んでいれば、
        作り直さずにそのバックアップを使う（途中まで移行した DB で上書きすると、移行の前の内容を取り戻せなくなる）。
        版がバックアップのときと同じなら、DB は移行の前の中身のまま（移行は 1 段ずつトランザクション）なので取り直す
        （バックアップから戻した後に、古い版で加えた変更を含めるため）。
        """
        main, state = self._version("main"), self._version("state")
        if main == 0 or (main >= len(MIGRATIONS) and state >= len(STATE_MIGRATIONS)):
            return None
        folder = migration_backup_dir(self.root)
        if (folder / MIGRATION_PENDING).is_file() and (folder / DB_NAME).is_file():
            try:
                taken = json.loads((folder / MIGRATION_PENDING).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                taken = None
            if taken != {"main": main, "state": state}:
                log.info("keeping the backup of an unfinished migration")
                return folder
        tmp, old = folder.with_name(folder.name + ".tmp"), folder.with_name(folder.name + ".old")
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            self.backup_to(tmp)
            write_private_text(tmp / RESTORE_README, _restore_readme(self.root, main, state))
            write_private_text(tmp / MIGRATION_PENDING, json.dumps({"main": main, "state": state}))
            # 前の世代は、新しい写しが揃ってから入れ替える（途中で失敗したら、前の世代を元の名前に戻す）
            shutil.rmtree(old, ignore_errors=True)
            moved = folder.exists()
            if moved:
                folder.rename(old)
            try:
                tmp.rename(folder)
            except OSError:
                if moved and not folder.exists():
                    old.rename(folder)
                raise
            shutil.rmtree(old, ignore_errors=True)
        except (OSError, sqlite3.Error) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            log.exception("backup before migration failed")
            self._db.close()
            raise LibraryError(
                "ライブラリを新しい形式に更新する前の、バックアップを作れませんでした。ライブラリは変更していません。",
                hint=f"{folder.parent} に書き込めるか、空き容量があるかを確かめてから、もう一度起動してください。",
            ) from e
        log.info("backed up the library before migration (library %d, state %d)", main, state)
        return folder

    def _migrate(self) -> None:
        self._check_version("main", len(MIGRATIONS))
        version = self._version("main")
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            log.info("migrating library to version %d", number)
            try:
                self._db.executescript(f"BEGIN;\n{script.strip().rstrip(';')};\nPRAGMA user_version = {number};\nCOMMIT;")
            except sqlite3.Error:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def _migrate_state(self) -> None:
        self._check_version("state", len(STATE_MIGRATIONS))
        version = self._version("state")
        for number, script in enumerate(STATE_MIGRATIONS[version:], version + 1):
            try:
                self._db.executescript(
                    f"BEGIN;\n{script.strip().rstrip(';')};\nPRAGMA state.user_version = {number};\nCOMMIT;"
                )
            except sqlite3.Error:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    # -- 変更の合図 ------------------------------------------------------------

    def add_listener(self, fn: Callable[[LibraryEvent], None]) -> Callable[[], None]:
        """変更の合図を受け取る関数を登録し、登録を解除する関数を返す。

        約束: コミットしてロックを離した後に呼ぶ。呼ばれるスレッドは決まっていない。
        例外はログに書いて握りつぶす（変更の操作は失敗させない）。受け取る側は合図だけを受け取り、重い処理はしない。
        """
        with self._lock:
            self._listeners.append(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._listeners:
                    self._listeners.remove(fn)

        return remove

    @contextmanager
    def quiet(self) -> Iterator[None]:
        """このスレッドでの変更の合図を止める（同期が他の端末の変更を反映するときに使う）。

        合図は「走査してほしい」というきっかけにすぎず、走査は全件を比べるので、止めても変更は失われない。
        """
        self._quiet.on = getattr(self._quiet, "on", 0) + 1
        try:
            yield
        finally:
            self._quiet.on -= 1

    def _emit(self, kind: str, paper_id: int | None = None, sha256: str = "") -> None:
        if getattr(self._quiet, "on", 0):
            return
        with self._lock:
            listeners = list(self._listeners)
        event = LibraryEvent(kind, paper_id, sha256)
        for fn in listeners:
            try:
                fn(event)
            except Exception:
                log.exception("library listener failed")

    # -- バックアップ ------------------------------------------------------------

    def backup_to(self, folder: Path) -> Path:
        """DB（library.sqlite3・state.sqlite3）を folder にコピーする（PDF はコピーしない）。WAL のままでも一貫した写しを作る。"""
        folder = Path(folder)
        private_dir(folder.parent)  # library-backups/（中身は持ち主だけが読めるように）
        private_dir(folder)
        with self._lock:
            for schema, name in (("main", DB_NAME), ("state", STATE_DB_NAME)):
                dest = sqlite3.connect(str(private_sqlite(folder / name)))
                try:
                    self._db.backup(dest, name=schema)
                finally:
                    dest.close()
        return folder

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- 論文 ----------------------------------------------------------------

    def add(self, path: Path, metadata: Metadata | None = None) -> tuple[Paper, bool]:
        """PDF を取り込む。同じ内容のファイルが既にあれば (既存の論文, True) を返す。"""
        result = self.add_detailed(path, metadata)
        return result.paper, result.status != "new"

    def add_detailed(self, path: Path, metadata: Metadata | None = None) -> AddResult:
        """add と同じだが、新規・既存・ゴミ箱から戻した、を区別して返す。"""
        path = Path(path)
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if existing := self.find_by_sha(sha):
            if existing.trashed_at is None:
                return AddResult(existing, "existing")
            self.restore(existing.id)  # ゴミ箱の論文をもう一度追加したら、ゴミ箱から戻す
            return AddResult(self._require(existing.id), "restored")
        doc = open_document(data)
        try:
            page_count = doc.page_count
            if metadata is not None:
                md = metadata
            else:
                try:
                    md = extract_local(doc, path.name)
                except Exception:
                    # 一部のページが壊れた PDF でも、追加はできるようにする（書誌情報は後から編集・照会できる）
                    log.warning("could not read metadata from the PDF", exc_info=True)
                    md = Metadata()
        finally:
            doc.close()
        now = time.time()
        try:
            with self._tx() as db:
                paper_id = self._next_paper_id(db)
                db.execute(
                    "INSERT INTO papers (id, sha256, file_name, source_path, page_count, added_at, updated_at, meta_status)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
                    (paper_id, sha, path.name, str(path.resolve()), page_count, now, now),
                )
                self._write_metadata(paper_id, md)
                _write_atomic(self.root / "files" / str(paper_id) / "original.pdf", data)
        except sqlite3.IntegrityError:
            # 別スレッドが同じファイルを先に取り込んだ
            if existing := self.find_by_sha(sha):
                return AddResult(existing, "existing")
            raise
        self._emit("added", paper_id, sha)
        return AddResult(self._require(paper_id), "new")

    def _next_paper_id(self, db: sqlite3.Connection) -> int:
        """新しい論文の ID。DB の採番と、files/ に残っているフォルダの ID の、どちらよりも後にする。

        バックアップから DB を戻すと採番も戻るが、その後に追加した論文の files/<id>/ は残る。同じ ID を使い回すと、
        残っている PDF を消すか、別の論文のものとして見せてしまうので、残っているフォルダの ID は飛ばす（フォルダは消さない）。
        """
        largest = int(db.execute("SELECT COALESCE(MAX(id), 0) FROM papers").fetchone()[0])
        seq = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'papers'").fetchone()
        largest = max(largest, int(seq[0]) if seq else 0, self._largest_file_id())
        return largest + 1

    def _largest_file_id(self) -> int:
        """files/ の下にある、数字の名前のフォルダ・ファイルの最大の ID（無ければ 0）。"""
        try:
            ids = [int(p.name) for p in (self.root / "files").iterdir() if p.name.isascii() and p.name.isdigit() and len(p.name) <= 15]
        except OSError:
            ids = []
        return max(ids, default=0)

    def get(self, paper_id: int) -> Paper | None:
        papers = self._load("WHERE p.id = ?", (paper_id,))
        return papers[0] if papers else None

    def papers(self) -> list[Paper]:
        """ゴミ箱にない論文を、追加日時の新しい順に返す。"""
        return self._load("WHERE t.trashed_at IS NULL ORDER BY p.added_at DESC, p.id DESC")

    def trashed_papers(self) -> list[Paper]:
        """ゴミ箱の論文を、入れた時刻の新しい順に返す。"""
        return self._load("WHERE t.trashed_at IS NOT NULL ORDER BY t.trashed_at DESC, p.id DESC")

    def find_by_sha(self, sha256: str) -> Paper | None:
        papers = self._load("WHERE p.sha256 = ?", (sha256,))
        return papers[0] if papers else None

    def same_identifier(self, paper: Paper) -> list[Paper]:
        """DOI か arXiv ID が同じ別の論文（プレプリントと出版版など）。"""
        md = paper.metadata
        if not md.doi and not md.arxiv_id:
            return []
        return self._load(
            "WHERE p.id != ? AND t.trashed_at IS NULL"
            " AND ((p.doi != '' AND p.doi = ?) OR (p.arxiv_id != '' AND p.arxiv_id = ?))"
            " ORDER BY p.added_at DESC",
            (paper.id, md.doi, md.arxiv_id),
        )

    def update_metadata(
        self, paper_id: int, md: Metadata, *, status: str | None = None, manual_fields: set[str] | None = None
    ) -> Paper:
        """書誌情報を更新する。

        manual_fields を渡すと、その項目を md の値で上書きして「利用者が編集した項目」に加える。
        渡さない場合（自動更新）は、編集済みの項目と md 側が空の項目を変えない。
        """
        if status is not None:
            _check_status(status)
        current = self._require(paper_id)
        edited = set(current.edited)
        values = {}
        if manual_fields is not None:
            unknown = set(manual_fields) - set(Metadata.FIELDS)
            if unknown:
                raise ValueError(f"unknown metadata fields: {sorted(unknown)}")
            values = {name: getattr(md, name) for name in manual_fields}
            edited |= set(manual_fields)
            source = md.source or current.metadata.source
        else:
            for name in Metadata.FIELDS:
                value = getattr(md, name)
                if name not in edited and value not in (None, "", []):
                    values[name] = value
            source = md.source or current.metadata.source
        merged = Metadata(**{**{n: getattr(current.metadata, n) for n in Metadata.FIELDS}, **values}, source=source)
        with self._tx() as db:
            self._write_metadata(paper_id, merged)
            db.execute("UPDATE papers SET edited = ? WHERE id = ?", (json.dumps(sorted(edited)), paper_id))
            if status is not None:
                db.execute("UPDATE papers SET meta_status = ? WHERE id = ?", (status, paper_id))
        self._emit("metadata", paper_id, current.sha256)
        return self._require(paper_id)

    def set_meta_status(self, paper_id: int, status: str) -> None:
        """照会の状態はこの端末だけのものなので、updated_at を進めず、合図も出さない。"""
        _check_status(status)
        with self._tx() as db:
            db.execute("UPDATE papers SET meta_status = ? WHERE id = ?", (status, paper_id))

    def set_favorite(self, paper_id: int, on: bool) -> None:
        self._update(paper_id, "favorite = ?", (int(bool(on)),))
        self._emit("favorite", paper_id)

    def set_note(self, paper_id: int, text: str) -> None:
        """ノートを保存する。書誌情報とは別に扱い、updated_at は進めない（同期では note_updated_at で時刻を付ける）。"""
        if not isinstance(text, str) or len(text) > NOTE_MAX_CHARS:
            raise ValueError(f"note must be a string of at most {NOTE_MAX_CHARS} characters")
        paper = self._require(paper_id)
        if text == paper.note and not paper.note_merged:
            return
        self._write_note(paper_id, text, merged=False)
        self._emit("note", paper_id, paper.sha256)

    def sync_set_note(self, paper_id: int, text: str, merged: bool) -> None:
        """他の端末のノートを反映する（merged: 同時の編集を連結した結果）。"""
        self._require(paper_id)
        self._write_note(paper_id, text[:NOTE_MAX_CHARS], merged)
        self._emit("note", paper_id)

    def _write_note(self, paper_id: int, text: str, merged: bool) -> None:
        with self._tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO state.notes (paper_id, text, updated_at, merged) VALUES (?, ?, ?, ?)",
                (paper_id, text, time.time(), int(merged)),
            )

    # -- 注釈 ------------------------------------------------------------------

    def annotations(self, paper_id: int) -> list[Annotation]:
        """論文の注釈（ページ順 → 上から → 左から）。"""
        with self._lock:
            rows = self._db.execute("SELECT * FROM state.annotations WHERE paper_id = ?", (paper_id,)).fetchall()
        items = [_annotation(r) for r in rows]
        return sorted(items, key=lambda a: (a.page, a.rect[1], a.rect[0], a.created_at))

    def annotation_comments(self) -> dict[int, str]:
        """論文ごとの注釈のコメントを 1 つにつないだもの（ライブラリの検索に使う）。コメントのない論文は含めない。"""
        with self._lock:
            rows = self._db.execute(
                "SELECT paper_id, comment FROM state.annotations WHERE comment != '' ORDER BY page, created_at"
            ).fetchall()
        out: dict[int, list[str]] = {}
        for r in rows:
            if str(r[1]).strip():
                out.setdefault(int(r[0]), []).append(str(r[1]))
        return {pid: "\n".join(parts) for pid, parts in out.items()}

    def get_annotation(self, annotation_id: str) -> Annotation | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM state.annotations WHERE id = ?", (annotation_id,)).fetchone()
        return _annotation(row) if row else None

    def add_annotation(
        self, paper_id: int, kind: str, page: int, quads, *, quote: str = "", color: str = "yellow", comment: str = ""
    ) -> Annotation:
        """注釈を足す。不正な値は ValueError、1 本の論文の上限（MAX_ANNOTATIONS）を超えると LibraryError。"""
        paper = self._require(paper_id)
        A.check(kind, page, color, quote, comment)
        if paper.page_count and page >= paper.page_count:
            raise ValueError(f"page {page} is out of range")
        now = time.time()
        ann = Annotation(uuid.uuid4().hex, paper_id, kind, page, A.clean_quads(quads), quote, color, comment, now, now)
        with self._tx() as db:
            count = db.execute("SELECT COUNT(*) FROM state.annotations WHERE paper_id = ?", (paper_id,)).fetchone()[0]
            if count >= MAX_ANNOTATIONS:
                raise LibraryError(f"1 本の論文に付けられる注釈は {MAX_ANNOTATIONS:,} 件までです。")
            _write_annotation(db, ann)
        self._emit("annotations", paper_id, paper.sha256)
        return ann

    def update_annotation(
        self, annotation_id: str, *, kind: str | None = None, color: str | None = None, comment: str | None = None
    ) -> Annotation:
        """注釈の種類・色・コメントを変える（None の項目は変えない）。コメントを保存すると連結の印を消す。"""
        old = self._require_annotation(annotation_id)
        new = replace(
            old,
            kind=old.kind if kind is None else kind,
            color=old.color if color is None else color,
            comment=old.comment if comment is None else comment,
            comment_merged=old.comment_merged and comment is None,
        )
        A.check(new.kind, new.page, new.color, new.quote, new.comment)
        if new == old:
            return old
        new = replace(new, updated_at=time.time())
        with self._tx() as db:
            _write_annotation(db, new)
        self._emit_annotations(new.paper_id)
        return new

    def delete_annotation(self, annotation_id: str) -> Annotation:
        """注釈を消し、消したものを返す（restore_annotation で元に戻せる）。"""
        old = self._require_annotation(annotation_id)
        with self._tx() as db:
            db.execute("DELETE FROM state.annotations WHERE id = ?", (annotation_id,))
        self._emit_annotations(old.paper_id)
        return old

    def restore_annotation(self, annotation: Annotation) -> Annotation:
        """消した注釈を、同じ id で戻す（「元に戻す」）。"""
        self._require(annotation.paper_id)
        A.check(annotation.kind, annotation.page, annotation.color, annotation.quote, annotation.comment)
        ann = replace(annotation, quads=A.clean_quads(annotation.quads), updated_at=time.time())
        with self._tx() as db:
            _write_annotation(db, ann)
        self._emit_annotations(ann.paper_id)
        return ann

    def sync_put_annotation(self, annotation: Annotation) -> None:
        """他の端末の注釈を、そのまま書き込む（同期が検証してから呼ぶ）。"""
        with self._tx() as db:
            _write_annotation(db, annotation)
        self._emit_annotations(annotation.paper_id)

    def sync_delete_annotation(self, annotation_id: str) -> None:
        with self._lock:
            row = self._db.execute("SELECT paper_id FROM state.annotations WHERE id = ?", (annotation_id,)).fetchone()
        if row is None:
            return
        with self._tx() as db:
            db.execute("DELETE FROM state.annotations WHERE id = ?", (annotation_id,))
        self._emit_annotations(int(row[0]))

    def _require_annotation(self, annotation_id: str) -> Annotation:
        ann = self.get_annotation(annotation_id)
        if ann is None:
            raise PaperNotFound(f"注釈が見つかりません（id={annotation_id}）")
        return ann

    def _emit_annotations(self, paper_id: int) -> None:
        paper = self.get(paper_id)
        self._emit("annotations", paper_id, paper.sha256 if paper else "")

    def touch_opened(self, paper_id: int) -> None:
        with self._tx() as db:
            db.execute("UPDATE papers SET last_opened_at = ? WHERE id = ?", (time.time(), paper_id))
        self._emit("opened", paper_id)

    # -- ゴミ箱と削除 ----------------------------------------------------------

    def trash(self, paper_id: int) -> None:
        """ゴミ箱に入れる（「ライブラリから削除」）。ファイルと書誌情報は purge するまで残す。"""
        paper = self._require(paper_id)
        if paper.trashed_at is not None:
            return
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO state.trash (paper_id, trashed_at) VALUES (?, ?)", (paper_id, time.time()))
        self._emit("removed", paper_id, paper.sha256)

    def restore(self, paper_id: int) -> None:
        """ゴミ箱から戻す。"""
        paper = self._require(paper_id)
        if paper.trashed_at is None:
            return
        with self._tx() as db:
            db.execute("DELETE FROM state.trash WHERE paper_id = ?", (paper_id,))
            # 戻した操作も変更なので、同期で時刻を付けられるよう updated_at を進める
            db.execute("UPDATE papers SET updated_at = ? WHERE id = ?", (time.time(), paper_id))
        self._emit("added", paper_id, paper.sha256)

    def purge(self, paper_id: int) -> None:
        """レコードと PDF ファイルを完全に削除する（ゴミ箱を経ない）。"""
        with self._lock:
            row = self._db.execute("SELECT sha256 FROM papers WHERE id = ?", (paper_id,)).fetchone()
        if row is None:
            return
        with self._tx() as db:
            db.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
        with self._tx() as db:  # 別の DB。落ちても起動時に掃除する
            db.execute("DELETE FROM state.trash WHERE paper_id = ?", (paper_id,))
            db.execute("DELETE FROM state.notes WHERE paper_id = ?", (paper_id,))
            db.execute("DELETE FROM state.annotations WHERE paper_id = ?", (paper_id,))
        shutil.rmtree(self.root / "files" / str(paper_id), ignore_errors=True)
        self._emit("removed", paper_id, row["sha256"])

    remove = purge  # v0.2.0 からの名前

    # -- 同期からの反映（spectra.library.sync だけが使う） --------------------------

    def sync_insert(self, sha256: str, file_name: str, page_count: int, added_at: float) -> Paper:
        """他の端末にある論文を、PDF なしで登録する（PDF は開くときに取得する）。"""
        now = time.time()
        with self._tx() as db:
            paper_id = self._next_paper_id(db)  # 残っている files/<id>/ の PDF を、この論文のものとして見せない
            db.execute(
                "INSERT INTO papers (id, sha256, file_name, source_path, page_count, added_at, updated_at, meta_status)"
                " VALUES (?, ?, ?, '', ?, ?, ?, 'done')",
                (paper_id, sha256, file_name, int(page_count), added_at, now),
            )
        self._emit("added", paper_id, sha256)
        return self._require(paper_id)

    def sync_apply(
        self,
        paper_id: int,
        *,
        metadata: Metadata,
        edited: set[str],
        favorite: bool,
        last_opened_at: float | None,
    ) -> Paper:
        """他の端末の変更を反映した結果を、そのまま書き込む（edited も含めて置き換える）。"""
        self._require(paper_id)
        with self._tx() as db:
            self._write_metadata(paper_id, metadata)
            db.execute(
                "UPDATE papers SET edited = ?, favorite = ?, last_opened_at = ? WHERE id = ?",
                (json.dumps(sorted(edited & set(Metadata.FIELDS))), int(bool(favorite)), last_opened_at, paper_id),
            )
        self._emit("metadata", paper_id)
        return self._require(paper_id)

    def sync_set_translation(self, paper_id: int, info: Translation | None) -> None:
        """他の端末の訳文の情報を記録する。手元の訳文ファイルは別物になるので消す（開くときに取得する）。"""
        with self._tx() as db:
            if info is None:
                db.execute("DELETE FROM translations WHERE paper_id = ?", (paper_id,))
            else:
                db.execute(
                    "INSERT OR REPLACE INTO translations (paper_id, model, formality, first_page, last_page, options,"
                    " segments, untranslated, chars, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        paper_id, info.model, info.formality, info.first_page, info.last_page,
                        json.dumps(info.options, ensure_ascii=False), info.segments, info.untranslated, info.chars,
                        info.created_at,
                    ),
                )
        (self.root / "files" / str(paper_id) / "translated.pdf").unlink(missing_ok=True)
        self._emit("translation", paper_id)

    def empty_trash(self) -> int:
        """ゴミ箱を空にし、消した件数を返す。"""
        papers = self.trashed_papers()
        for p in papers:
            self.purge(p.id)
        return len(papers)

    def purge_expired(self, max_age_days: float = TRASH_DAYS, *, now: float | None = None) -> int:
        """ゴミ箱に入れてから max_age_days を過ぎた論文を完全に削除し、件数を返す（起動時に呼ぶ）。"""
        limit = (now if now is not None else time.time()) - max_age_days * 86400
        expired = [p for p in self.trashed_papers() if p.trashed_at is not None and p.trashed_at <= limit]
        for p in expired:
            self.purge(p.id)
        return len(expired)

    # -- コレクション ----------------------------------------------------------

    def collections(self) -> list[Collection]:
        with self._lock:
            rows = self._db.execute("SELECT id, name FROM collections ORDER BY name COLLATE NOCASE, id").fetchall()
        return [Collection(int(r["id"]), r["name"]) for r in rows]

    def create_collection(self, name: str) -> Collection:
        name = _collection_name(name)
        with self._tx() as db:
            cur = db.execute("INSERT INTO collections (name) VALUES (?)", (name,))
        self._emit("collections")
        return Collection(int(cur.lastrowid), name)

    def rename_collection(self, collection_id: int, name: str) -> None:
        name = _collection_name(name)
        with self._tx() as db:
            db.execute("UPDATE collections SET name = ? WHERE id = ?", (name, collection_id))
        self._emit("collections")

    def delete_collection(self, collection_id: int) -> None:
        """コレクションだけを消す（中の論文は残る）。"""
        with self._tx() as db:
            db.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
        self._emit("collections")

    def add_to_collection(self, collection_id: int, paper_ids) -> None:
        with self._tx() as db:
            db.executemany(
                "INSERT OR IGNORE INTO collection_papers (collection_id, paper_id) VALUES (?, ?)",
                [(collection_id, pid) for pid in paper_ids],
            )
        self._emit("collections")

    def remove_from_collection(self, collection_id: int, paper_ids) -> None:
        with self._tx() as db:
            db.executemany(
                "DELETE FROM collection_papers WHERE collection_id = ? AND paper_id = ?",
                [(collection_id, pid) for pid in paper_ids],
            )
        self._emit("collections")

    # -- 訳文 ------------------------------------------------------------------

    def save_translation(self, paper_id: int, translated_pdf: bytes, info: Translation) -> Paper:
        """訳文の PDF を保存し、以前の訳文と置き換える。"""
        paper = self._require(paper_id)
        with self._tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO translations (paper_id, model, formality, first_page, last_page, options,"
                " segments, untranslated, chars, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    paper_id, info.model, info.formality, info.first_page, info.last_page,
                    json.dumps(info.options, ensure_ascii=False), info.segments, info.untranslated, info.chars,
                    info.created_at,
                ),
            )
            db.execute("UPDATE papers SET updated_at = ? WHERE id = ?", (time.time(), paper_id))
            _write_atomic(paper.translated_path, translated_pdf)
        self._emit("translation", paper_id, paper.sha256)
        return self._require(paper_id)

    def toggle_translation_mark(self, expected: Translation) -> bool:
        """表示中の訳文に限って完了の印を切り替える。PDF・翻訳日時・同期の対象は変えない。"""
        with self._tx() as db:
            paper = self.get(expected.paper_id)
            if paper is None or paper.trashed_at is not None or paper.translation != expected or expected.complete:
                return False
            options = dict(expected.options)
            if not expected.marked_complete:
                options[LOCAL_MARK_KEY] = True
            db.execute(
                "UPDATE translations SET options = ? WHERE paper_id = ?",
                (json.dumps(options, ensure_ascii=False), expected.paper_id),
            )
        return True

    def remove_translation(self, paper_id: int) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM translations WHERE paper_id = ?", (paper_id,))
        (self.root / "files" / str(paper_id) / "translated.pdf").unlink(missing_ok=True)
        self._emit("translation", paper_id)

    # -- 内部 ------------------------------------------------------------------

    def _require(self, paper_id: int) -> Paper:
        paper = self.get(paper_id)
        if paper is None:
            raise PaperNotFound(f"論文が見つかりません（id={paper_id}）")
        return paper

    def _update(self, paper_id: int, assignment: str, params: tuple) -> None:
        with self._tx() as db:
            db.execute(f"UPDATE papers SET {assignment}, updated_at = ? WHERE id = ?", (*params, time.time(), paper_id))

    def _write_metadata(self, paper_id: int, md: Metadata) -> None:
        self._db.execute(
            f"UPDATE papers SET {', '.join(f'{n} = ?' for n in _TEXT_FIELDS)}, authors = ?, year = ?,"
            " meta_source = ?, updated_at = ? WHERE id = ?",
            (
                *(getattr(md, n) or "" for n in _TEXT_FIELDS),
                json.dumps([a.to_dict() for a in md.authors], ensure_ascii=False),
                md.year,
                md.source,
                time.time(),
                paper_id,
            ),
        )

    def _load(self, where: str, params: tuple = ()) -> list[Paper]:
        with self._lock:
            rows = self._db.execute(
                "SELECT p.*, t.trashed_at AS trashed_at, n.text AS note, n.updated_at AS note_updated_at, n.merged AS note_merged"
                f" FROM papers p LEFT JOIN state.trash t ON t.paper_id = p.id LEFT JOIN state.notes n ON n.paper_id = p.id {where}",
                params,
            ).fetchall()
            if not rows:
                return []
            ids = [int(r["id"]) for r in rows]
            marks = ",".join("?" * len(ids))
            members: dict[int, set[int]] = {}
            for r in self._db.execute(
                f"SELECT paper_id, collection_id FROM collection_papers WHERE paper_id IN ({marks})", ids
            ):
                members.setdefault(int(r[0]), set()).add(int(r[1]))
            translations = {
                int(r["paper_id"]): r
                for r in self._db.execute(f"SELECT * FROM translations WHERE paper_id IN ({marks})", ids)
            }
        return [self._paper(r, frozenset(members.get(int(r["id"]), ())), translations.get(int(r["id"]))) for r in rows]

    def _paper(self, r: sqlite3.Row, collection_ids: frozenset[int], t: sqlite3.Row | None) -> Paper:
        md = Metadata(
            **{n: r[n] for n in _TEXT_FIELDS},
            authors=[Author.from_dict(a) for a in _json(r["authors"], [])],
            year=r["year"],
            source=r["meta_source"],
        )
        translation = None
        if t is not None:
            # ローカルの印は訳文の設定から分離し、同期や再翻訳に引き継がない
            options = _json(t["options"], {})
            if not isinstance(options, dict):
                options = {}
            marked = options.pop(LOCAL_MARK_KEY, False) is True
            translation = Translation(
                paper_id=int(t["paper_id"]),
                model=t["model"],
                formality=t["formality"],
                first_page=int(t["first_page"]),
                last_page=t["last_page"],
                options=options,
                marked_complete=marked,
                segments=int(t["segments"]),
                untranslated=int(t["untranslated"]),
                chars=int(t["chars"]),
                created_at=float(t["created_at"]),
            )
        return Paper(
            id=int(r["id"]),
            sha256=r["sha256"],
            file_name=r["file_name"],
            source_path=r["source_path"],
            page_count=int(r["page_count"]),
            added_at=float(r["added_at"]),
            updated_at=float(r["updated_at"]),
            last_opened_at=r["last_opened_at"],
            favorite=bool(r["favorite"]),
            meta_status=r["meta_status"],
            metadata=md,
            edited=frozenset(_json(r["edited"], [])),
            collection_ids=collection_ids,
            translation=translation,
            root=self.root,
            has_original=(self.root / "files" / str(r["id"]) / "original.pdf").exists(),
            has_translation_file=translation is not None
            and (self.root / "files" / str(r["id"]) / "translated.pdf").exists(),
            trashed_at=r["trashed_at"],
            note=r["note"] or "",
            note_updated_at=r["note_updated_at"],
            note_merged=bool(r["note_merged"]),
        )



def migration_backup_dir(root: Path | None = None) -> Path:
    """移行の前のバックアップの場所（ライブラリのフォルダの隣の library-backups/before-migration/）。"""
    root = Path(root) if root else paths.library_dir()
    return root.parent / "library-backups" / MIGRATION_BACKUP_NAME


def _restore_readme(root: Path, main: int, state: int) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"Spectra のライブラリを新しい形式に更新する前のバックアップです（{stamp}、"
        f"library.sqlite3 の版 {main}、state.sqlite3 の版 {state}）。\n"
        "論文の PDF は入っていません（PDF は更新で変わりません）。\n\n"
        "更新の後にライブラリが開けなくなったときの戻し方:\n"
        "1. Spectra を終了する。\n"
        f"2. ライブラリのフォルダ（{root}）から、library.sqlite3・state.sqlite3・sync.sqlite3 と、"
        "それぞれの名前の後に -wal・-shm が付いたファイルを、別の場所へ移す。\n"
        "3. このフォルダの library.sqlite3 と state.sqlite3 を、ライブラリのフォルダにコピーする。\n"
        "4. 更新の前に使っていた版の Spectra で開く（新しい版で開くと、もう一度更新が走ります）。\n"
        "同期を使っている場合、同期は最初からやり直しになります（ほかのパソコンのデータは消えません）。\n"
    )


def restore_backup(backup: Path, root: Path | None = None) -> Path | None:
    """backup_to で作ったバックアップを、ライブラリの DB に書き戻す。Library を閉じてから呼ぶこと。

    同期の記録（sync.sqlite3）も外すので、同期は初回の状態に戻る（同期を続けるかは利用者が選び直す）。
    PDF は戻さない（バックアップの後に消えた論文は、手元にファイルがない状態になる）。

    今の DB を消してから写すと、写す途中で失敗したときに、今の DB も戻す DB も失う。そこで:
    1. バックアップを、ライブラリのフォルダの中の作業用のフォルダに写し、両方の DB が壊れていないこと・この版で
       開けることを確かめる（だめなら、何も変えずに止まる）。
    2. 今の DB 一式を退避用のフォルダに移し（先に、移すものの名前を印に書く）、写した DB を入れる。途中で失敗したら、
       退避した DB を戻す。強制終了などで途中で止まったら、次に開くときに戻す（_recover_interrupted_restore）。
    3. 入れ替えが済んだら、退避した DB 一式を library-backups/before-restore-<日時>/ に残し、その場所を返す。
    """
    backup = Path(backup)
    root = Path(root) if root else paths.library_dir()
    for name in (DB_NAME, STATE_DB_NAME):
        if not (backup / name).is_file():
            raise LibraryError("バックアップが見つかりません。", hint=str(backup))
    private_dir(root)
    staging = Path(tempfile.mkdtemp(dir=root, prefix=".restore-"))
    try:
        for name in (DB_NAME, STATE_DB_NAME):
            shutil.copyfile(backup / name, staging / name)
            tighten(staging / name, FILE_MODE)
        _check_restorable(staging)
    except (OSError, sqlite3.Error) as e:
        shutil.rmtree(staging, ignore_errors=True)
        log.exception("could not prepare the backup to restore")
        raise LibraryError(
            "バックアップを読めませんでした。ライブラリは変更していません。",
            hint=f"{root} に書き込めるか、空き容量があるかを確かめてください。",
        ) from e
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        aside = _swap_in(root, staging)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return _keep_before_restore(root, aside)


def _check_restorable(folder: Path) -> None:
    """folder の 2 つの DB が壊れておらず、この版で開ける（新しい版のものでない）ことを確かめる。"""
    for name, known in ((DB_NAME, len(MIGRATIONS)), (STATE_DB_NAME, len(STATE_MIGRATIONS))):
        db = sqlite3.connect(str(folder / name))
        try:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise LibraryError("バックアップが壊れています。ライブラリは変更していません。", hint=str(folder))
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
        finally:
            db.close()  # 最後の接続を閉じると -wal・-shm も片付く
        if version > known:
            raise LibraryError(
                "このバックアップは、新しいバージョンの Spectra で作られています。ライブラリは変更していません。",
                hint="Spectra を最新版に更新してから、もう一度お試しください。",
            )


def _swap_in(root: Path, staging: Path) -> Path:
    """今の DB 一式を退避用のフォルダに移し、staging の 2 つの DB を入れる。退避用のフォルダを返す。途中で失敗したら戻す。"""
    aside = Path(tempfile.mkdtemp(dir=root, prefix=".before-restore-"))
    present = [n for n in DB_FILES if (root / n).exists()]
    try:
        # 何かを移す前に、印をディスクまで書き終える（電源が落ちても「移した後なのに印が空」にならない）
        write_atomic(aside / RESTORE_MARKER, json.dumps({"moved": present}).encode("utf-8"), durable=True)
        for name in present:
            os.replace(root / name, aside / name)
        for name in (DB_NAME, STATE_DB_NAME):
            os.replace(staging / name, root / name)
    except OSError as e:
        log.exception("could not swap in the restored library")
        try:
            _roll_back_restore(root, aside)
        except (OSError, ValueError):
            log.exception("could not put the library back; it is kept in %s", aside)
            raise LibraryError(
                "ライブラリを戻す途中で失敗し、元に戻せませんでした。",
                hint=f"元のデータベースは {aside} に残っています。Spectra を起動し直すと、もう一度戻します。",
            ) from e
        raise LibraryError(
            "ライブラリを戻せませんでした。今のライブラリはそのままです。",
            hint=f"{root} に書き込めるか、空き容量があるかを確かめてください。",
        ) from e
    (aside / RESTORE_MARKER).unlink()
    return aside


def _roll_back_restore(root: Path, aside: Path) -> None:
    """途中で止まった入れ替えを戻す。退避した DB を元の場所に戻し、復元で入れたもの（退避していない名前）は消す。

    印を読めなければ（印を書いている途中で止まった＝まだ何も移していない）、退避した分だけを戻し、何も消さない。
    """
    try:
        moved = json.loads((aside / RESTORE_MARKER).read_text(encoding="utf-8"))["moved"]
        moved = {n for n in moved if n in DB_FILES}
    except (OSError, ValueError, KeyError, TypeError):
        moved = None
    for name in DB_FILES:
        if (aside / name).exists():
            os.replace(aside / name, root / name)
        elif moved is not None and name not in moved:
            (root / name).unlink(missing_ok=True)  # 復元で入れた DB（今のライブラリには無かった名前）
    (aside / RESTORE_MARKER).unlink(missing_ok=True)
    shutil.rmtree(aside)


def _keep_before_restore(root: Path, aside: Path) -> Path | None:
    """入れ替えが済んで退避した DB 一式を、library-backups/before-restore-<日時>/ に移して残す（戻した前の状態）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backups = private_dir(root.parent / "library-backups")
    dest = backups / f"before-restore-{stamp}"
    n = 1
    while dest.exists():
        n += 1
        dest = backups / f"before-restore-{stamp}-{n}"
    try:
        os.replace(aside, dest)
    except OSError:
        log.warning("could not move %s to %s; it stays in the library folder", aside, dest, exc_info=True)
        return None
    tighten_tree(dest)
    return dest


def _recover_interrupted_restore(root: Path) -> None:
    """前回の復元が途中で止まっていたら、起動のときに片付ける（Library が DB を開く前に呼ぶ）。

    - 写しを確かめていた作業用のフォルダ（.restore-*）: 今の DB は触っていないので、消す。
    - 退避用のフォルダ（.before-restore-*）に印があれば、入れ替えの途中で止まった。退避した DB を戻す。
      印が無く DB があれば、入れ替えは済んでいた。library-backups/ に移す。印も DB も無ければ（印を書く前に
      止まった）、空のフォルダなので消す。
    """
    try:
        leftovers = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for folder in leftovers:
        if folder.name.startswith(".restore-"):
            shutil.rmtree(folder, ignore_errors=True)
        elif folder.name.startswith(".before-restore-"):
            if (folder / RESTORE_MARKER).exists():
                log.warning("restoring the library was interrupted; putting the previous database back")
                try:
                    _roll_back_restore(root, folder)
                except OSError as e:
                    raise LibraryError(
                        "前回、ライブラリを戻す途中で止まっていて、元のデータベースを戻せませんでした。",
                        hint=f"元のデータベースは {folder} に残っています。",
                    ) from e
            elif any((folder / n).exists() for n in DB_FILES):
                _keep_before_restore(root, folder)
            else:
                shutil.rmtree(folder, ignore_errors=True)  # 何も移す前に止まった（空）。残す意味がない


def _recover_migration_backup(root: Path) -> None:
    """移行の前のバックアップの入れ替えの途中（正規の名前を .old に移した後）で止まっていたら、.old を正規の名前に戻す。

    .tmp（作りかけの写し）は、揃っているか確かめられないので、戻さない（次にバックアップを取るときに消す）。
    """
    folder = migration_backup_dir(root)
    old = folder.with_name(folder.name + ".old")
    if folder.exists() or not old.is_dir() or old.is_symlink():
        return
    try:
        old.rename(folder)
        log.warning("recovered the backup before migration from an interrupted replacement")
    except OSError:
        log.warning("could not recover %s", old, exc_info=True)


def _annotation(r: sqlite3.Row) -> Annotation:
    return Annotation(
        id=r["id"],
        paper_id=int(r["paper_id"]),
        kind=r["kind"],
        page=int(r["page"]),
        quads=tuple(tuple(float(v) for v in q) for q in _json(r["quads"], [])),
        quote=r["quote"],
        color=r["color"],
        comment=r["comment"],
        created_at=float(r["created_at"]),
        updated_at=float(r["updated_at"]),
        comment_merged=bool(r["comment_merged"]),
    )


def _write_annotation(db: sqlite3.Connection, a: Annotation) -> None:
    db.execute(
        "INSERT OR REPLACE INTO state.annotations (id, paper_id, kind, page, quads, quote, color, comment,"
        " created_at, updated_at, comment_merged) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            a.id, a.paper_id, a.kind, a.page, json.dumps([list(q) for q in a.quads]), a.quote, a.color, a.comment,
            a.created_at, a.updated_at, int(a.comment_merged),
        ),
    )


def _write_atomic(path: Path, data: bytes) -> None:
    """PDF を書く（一意の名前の一時ファイルに書いてから置き換える。前回の残りやリンクを書き換えない）。"""
    private_dir(path.parent)
    write_atomic(path, data)


def _json(raw: str | None, default):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def _check_status(status: str) -> None:
    if status not in META_STATUSES:
        raise ValueError(f"unknown meta_status: {status}")


def _collection_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("collection name must not be empty")
    return name
