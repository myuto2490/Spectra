"""同期の本体。ライブラリと同期フォルダの間で、書き出しと取り込みを行う。

約束:
- 同期フォルダの読み書きは、UI のスレッドから決して行わない（すべてワーカーから呼ぶ）。
- PDF は手元のライブラリにコピーし、sha256 を検証してから使う。
- 時刻の記録（HLC）は sync.sqlite3 に閉じ込め、UI からは見えない。

1 回の同期（sync_now）の順序:
  途中で落ちた反映の後始末 → 他の端末のファイルの読み込み（変わったものだけ）→ 形式の確認
  → ローカルの走査（変更に HLC を付ける）→ 書き出し → マージと反映 → 端末の情報の更新。
ローカルの走査を反映より先に行うのは、まだ時刻の付いていないローカルの変更が反映で上書きされないようにするため。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ... import __version__
from ...translate.errors import CancelledError
from ..errors import (
    HashMismatch,
    LocalDiskFull,
    PaperNotFound,
    RemoteMissing,
    SyncError,
    SyncUnavailable,
)
from ..models import Author, Metadata, Paper, Translation
from ..store import Library
from . import annotations as AN
from . import files as F
from . import notes as N
from .device import DeviceInfo, clean_device_name, default_name
from .hlc import HLC, ZERO, HybridClock
from .state import SyncState, dumps, loads
from .storage import Progress, SyncStorage

log = logging.getLogger(__name__)

SYNC_DB_NAME = "sync.sqlite3"
FOLDER_NAME = "Spectra Sync"
FORMAT = 1  # 同期フォルダの形式の版（library.sqlite3 の版とは別）
# 更新時刻がこれより新しいファイルは、次の同期でも読み直す。更新時刻の刻みが粗いと（Windows は約 16 ミリ秒、
# FAT は 2 秒）、同じ大きさで書き直されたファイルが (サイズ, mtime) では変わっていないように見えるため
RECENT_SECONDS = 2.0

KINDS = ("added", "metadata", "translation", "removed", "collections", "file", "note", "annotations")


@dataclass(frozen=True)
class RemoteChange:
    """他の端末の変更を反映した結果（UI に知らせる）。

    kind: added / metadata / translation / removed / collections / file / note / annotations
    removed のときの paper_id は削除する前の id、fields は metadata のとき変わった項目。
    """

    kind: str
    sha256: str = ""
    paper_id: int | None = None
    fields: frozenset[str] = frozenset()


@dataclass
class SyncReport:
    """1 回の同期の結果（状態の表示とログ用）。"""

    exported: int = 0
    imported: int = 0
    changes: list[RemoteChange] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    read_only: bool = False  # 同期フォルダの形式が新しすぎるので、同期を止めた（読みも書きもしない）
    disk_full: int = 0  # このパソコンの空き容量が足りずに書き出し・取り込みできなかった件数


@dataclass(frozen=True)
class DeviceSummary:
    """同期している端末の要約（ポップオーバーの表示用）。name はほかの端末から来た文字列なので、リッチテキストとして解釈しないこと。"""

    id: str
    name: str
    app: str
    last_seen: float | None  # その端末が最後に書いた時刻（秒）
    is_self: bool


def snapshot(p: Paper) -> dict:
    """ライブラリの論文の、同期する値（HLC で比べるもの）。"""
    md = p.metadata
    values = {name: getattr(md, name) for name in Metadata.FIELDS}
    values["authors"] = [a.to_dict() for a in md.authors]
    values["source"] = md.source
    values["favorite"] = p.favorite
    return {"values": values, "edited": sorted(p.edited), "alive": p.trashed_at is None, "note": p.note}


def to_metadata(values: dict) -> Metadata:
    kw = {name: values[name] for name in Metadata.FIELDS if name in values}
    kw["authors"] = [Author.from_dict(a) for a in values.get("authors", [])]
    return Metadata(**kw, source=values.get("source", ""))


def translation_info(t: Translation | None) -> dict | None:
    if t is None:
        return None
    return {
        "model": t.model, "formality": t.formality, "first_page": t.first_page, "last_page": t.last_page,
        "options": t.options, "segments": t.segments, "untranslated": t.untranslated, "chars": t.chars,
        "created_at": t.created_at,
    }


def _empty(value) -> bool:
    return value is None or value == "" or value == [] or value is False


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _winner_register(regs: list) -> list | None:
    """[値, HLC] の登録のうち、HLC が最大のもの。"""
    regs = [r for r in regs if r]
    return max(regs, key=lambda r: r[1]) if regs else None


class SyncEngine:
    def __init__(
        self,
        library: Library,
        storage: SyncStorage,
        device: DeviceInfo,
        *,
        clock: HybridClock | None = None,
        state_path: Path | None = None,
    ):
        self.library = library
        self.storage = storage
        self.device = device
        self.state = SyncState(state_path or library.root / SYNC_DB_NAME)
        try:
            saved = self.state.get_meta("clock")
            last = HLC.parse(saved) if saved else ZERO
        except ValueError:
            last = ZERO
        self.clock = clock or HybridClock(device.id, last)
        if clock is not None and last != ZERO:
            self.clock.observe(last)
        self._listeners: list[Callable[[list[RemoteChange]], None]] = []
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._devices: list[DeviceSummary] = []
        self._forget_parsed_by_other_version()

    def _forget_parsed_by_other_version(self) -> None:
        """ほかの版のアプリが解析した、同期フォルダのファイルの中身を捨てる（アップデートの後に 1 回だけ全部読み直す）。

        解析は知らない項目を捨てるので、古い版の解析結果を使い続けると、新しい版で足した項目を、ほかの端末が
        ファイルを書き直すまで読まない（大きさ・時刻が同じなら読み直さないため）。版を下げたときも読み直す。
        """
        parser = f"{__version__}/{FORMAT}/{F.FILE_VERSION}"
        if self.state.get_meta("parsed_by") == parser:
            return
        with self.state.tx() as db:
            db.execute("DELETE FROM remote_files")
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('parsed_by', ?)", (parser,))

    # -- 通知 ------------------------------------------------------------------

    def add_remote_listener(self, fn: Callable[[list[RemoteChange]], None]) -> Callable[[], None]:
        """他の端末の変更を反映したとき、1 回の反映でまとめて 1 回だけ呼ぶ（約束は Library.add_listener と同じ）。"""
        with self._lock:
            self._listeners.append(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._listeners:
                    self._listeners.remove(fn)

        return remove

    def _notify(self, changes: list[RemoteChange]) -> None:
        if not changes:
            return
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(list(changes))
            except Exception:
                log.exception("remote listener failed")

    def set_device_name(self, name: str) -> str:
        """この端末の表示名を変え、正規化した名前を返す（空なら既定の名前に戻す）。

        同期フォルダの devices/<端末ID>.json は次の同期で上書きし、古い名前は手元の記録にも残さない。
        保存は呼び出し側が Settings.device_name に行う（ここでは同期フォルダに触らない）。
        """
        cleaned = clean_device_name(name) or default_name(self.device.id)
        with self._lock:
            self.device = DeviceInfo(self.device.id, cleaned)
            self._devices = [
                DeviceSummary(d.id, cleaned, d.app, d.last_seen, True) if d.is_self else d for d in self._devices
            ]
        self.state.set_meta("device", "")  # 古い名前の記録を消す（次の同期で必ず書き直す）
        with self.state.tx() as db:
            db.execute("DELETE FROM remote_files WHERE path LIKE 'devices/%'")  # 解析済みの自分の古い名前も残さない
        return cleaned

    def devices(self) -> list[DeviceSummary]:
        """最後の sync_now で求めた端末の一覧（自分を含む）。同期フォルダには触らないので、UI のスレッドから呼んでよい。"""
        with self._lock:
            return list(self._devices)

    # -- 同期 ------------------------------------------------------------------

    def sync_now(self, cancel: threading.Event | None = None) -> SyncReport:
        """ローカルを走査して書き出し、他の端末の変更を反映する（ワーカーから呼ぶ）。"""
        with self._sync_lock:
            if not self.storage.available():
                raise SyncUnavailable()
            report = SyncReport()
            self._recover_pending()
            listing = self.storage.list()
            names = {e.path for e in listing}
            # 端末の情報だけを先に読み、形式が新しければ、ほかのファイルは読まずに止める（解析結果も記録しない）
            if self._newer_format(self._refresh_remote(listing, report, devices=True)):
                report.read_only = True
                return report
            remote = self._refresh_remote(listing, report)
            if "format.json" not in names:
                try:
                    self.storage.write_atomic("format.json", F.encode({"format": FORMAT}))
                except LocalDiskFull:
                    report.disk_full += 1
            # 端末の情報（形式の版 format）は、書き出しより先に書く。形式を上げた版の最初の同期で、新しい形のファイルが
            # 端末の情報より先に届くと、その間に同期した古い端末が読み取り専用にならずに読んでしまう
            # 書けなければ、その回は書き出さない（新しい形のファイルだけが届くのを避ける。次の回に書き直す）
            try:
                self._write_device(names)
                announced = True
            except LocalDiskFull:
                report.disk_full += 1
                announced = False
            self._check_cancel(cancel)
            self.backup_before_first_sync()
            self._first_join(remote)
            self._scan_local()
            self._check_cancel(cancel)
            if announced:
                self._export(names, report)
            changes = self._merge(remote, report)
            self.state.set_meta("clock", str(self.clock.last))
            if report.exported:
                self.state.set_meta("last_write", str(time.time()))
            self._summarize_devices(remote)
            report.changes = changes
        self._notify(changes)
        return report

    @staticmethod
    def _check_cancel(cancel: threading.Event | None) -> None:
        if cancel is not None and cancel.is_set():
            raise CancelledError

    # -- 他の端末のファイル ------------------------------------------------------

    def _refresh_remote(self, listing, report: SyncReport, *, devices: bool = False) -> dict:
        """変わった JSON だけを読み直し、解析済みの中身（他の端末の分）を返す。

        devices なら端末の情報（devices/）だけを、そうでなければそれ以外を読み直す（返す中身は、記録のすべて）。
        """

        def mine(key: tuple[str, str] | None) -> bool:
            return key is not None and (key[0] == "devices") == devices

        known = {
            r["path"]: r
            for r in self.state.query("SELECT path, size, mtime FROM remote_files")
            if mine(self._classify(r["path"]))
        }
        now = time.time()
        seen = set()
        for e in listing:
            key = self._classify(e.path)
            if not mine(key):
                continue
            seen.add(e.path)
            row = known.get(e.path)
            if row is not None and row["size"] == e.size and row["mtime"] == e.mtime:
                continue
            try:
                obj = F.decode(self.storage.read_bytes(e.path, limit=F.MAX_JSON_BYTES))
                if obj is not None and key[0] != "devices" and F.newer_file(obj):
                    # この版より新しい形のファイル（v > FILE_VERSION）は、意味を取り違えるおそれがあるので読まない。
                    # 記録も残さない（アプリを更新したら、大きさ・時刻が同じでも読み直す）。端末の情報は対象にしない
                    # （形式の版 format を見て同期を止めるために、v があっても必ず読む）
                    with self.state.tx() as db:
                        db.execute("DELETE FROM remote_files WHERE path = ?", (e.path,))
                    continue
                data = self._parse(key, obj) if obj is not None else None
                if data is not None and data.get("_kind") == "device" and data.get("device") == self.device.id:
                    data = None  # 自分の端末の情報（とその競合コピー）は使わないので、名前を手元に残さない
                blob = dumps(data) if data is not None else None
                if blob is not None:
                    blob.encode("utf-8")  # 保存できない文字（対になっていないサロゲート）が残っていないか
            except SyncUnavailable as err:
                report.errors.append(f"{e.path}: {err}")
                continue
            except (RemoteMissing, ValueError):
                data = blob = None
            except (TypeError, OverflowError, UnicodeError, RecursionError, KeyError, AttributeError) as err:
                # 想定外の値を持つ 1 件のファイルで、同期全体を止めない（そのファイルだけ、届いていないものとして扱う）
                log.warning("ignored a sync file that could not be read (%s): %s", type(err).__name__, e.path)
                data = blob = None
            with self.state.tx() as db:
                db.execute(
                    "INSERT OR REPLACE INTO remote_files (path, size, mtime, data) VALUES (?, ?, ?, ?)",
                    (e.path, e.size, e.mtime if now - e.mtime > RECENT_SECONDS else -1.0, blob),
                )
        gone = set(known) - seen
        if gone:
            with self.state.tx() as db:
                db.executemany("DELETE FROM remote_files WHERE path = ?", [(p,) for p in gone])

        remote: dict = {"papers": {}, "translations": {}, "collections": {}, "annotations": {}, "devices": []}
        areas = {"paper": "papers", "translation": "translations", "collection": "collections", "annotations": "annotations"}
        for r in self.state.query("SELECT data FROM remote_files WHERE data IS NOT NULL"):
            data = loads(r["data"])
            if not isinstance(data, dict):
                continue
            if data.get("_kind") == "device":
                remote["devices"].append(data)
                continue
            if devices:
                continue  # 端末の情報だけを返す（形式の版を確かめる前に、ほかの記録を使わない）
            if F.newer_file({"v": data.get("_v")}):
                continue  # 新しい版が解析して記録した、この版より新しい形のファイル（版を下げても使わない）
            if data.get("device") == self.device.id:
                continue  # 自分のファイル（とその競合コピー）は sync.sqlite3 の記録が正しい
            self._observe(data)
            remote[areas[data["_kind"]]].setdefault(data["_key"], []).append(data)
        return remote

    @staticmethod
    def _classify(path: str) -> tuple[str, str] | None:
        """解析する JSON なら (場所, キー)。名前は問わない（競合コピーも読む）。隠しファイル・一時ファイルは除く。"""
        parts = path.split("/")
        if not path.endswith(".json") or parts[-1].startswith("."):
            return None
        if len(parts) == 3 and parts[0] == "papers" and F.SHA_RE.match(parts[1]):
            return ("papers", parts[1])
        if len(parts) == 3 and parts[0] == "collections" and F.HEX32_RE.match(parts[1]):
            return ("collections", parts[1])
        if len(parts) == 2 and parts[0] == "devices":
            return ("devices", "")
        return None

    @staticmethod
    def _parse(key: tuple[str, str], obj: dict) -> dict | None:
        area, k = key
        if area == "papers":
            if obj.get("kind") == "paper":
                data, kind = F.parse_paper_state(obj, k), "paper"
            elif obj.get("kind") == "translation":
                data, kind = F.parse_translation(obj, k), "translation"
            elif obj.get("kind") == "annotations":
                data, kind = AN.parse_file(obj, k), "annotations"
            else:
                return None
        elif area == "collections":
            data, kind = F.parse_collection(obj, k), "collection"
        else:
            # 端末の情報は形式の版だけを使う。古い・別の書き方（"kind" なし、"id"）も受け付ける
            fmt = obj.get("format")
            if not isinstance(fmt, int) or isinstance(fmt, bool):
                return None
            return {
                "_kind": "device",
                "device": str(obj.get("device") or obj.get("id") or "")[:32],
                "format": fmt,
                "name": F.clean_text(str(obj.get("name") or ""), strict=True)[:100],
                "app": F.clean_text(str(obj.get("app") or ""))[:40],
            }
        if data is None:
            return None
        return {**data, "_kind": kind, "_key": k, "_v": obj.get("v")}

    def _observe(self, data: dict) -> None:
        stamps = [e[1] for e in data.get("fields", {}).values()]
        for key in ("life", "name"):
            if data.get(key):
                stamps.append(data[key][1])
        stamps += [e[1] for e in data.get("collections", {}).values()]
        for reg in data.get("items", {}).values():
            stamps += AN.stamps(reg)
        if data.get("hlc"):
            stamps.append(data["hlc"])
        for s in stamps:
            with contextlib.suppress(ValueError):
                self.clock.observe(HLC.parse(s))

    def _summarize_devices(self, remote: dict) -> None:
        last: dict[str, float] = {}
        for area in ("papers", "translations", "collections"):
            for entries in remote[area].values():
                for data in entries:
                    stamps = [e[1] for e in data.get("fields", {}).values()]
                    stamps += [data[k][1] for k in ("life", "name") if data.get(k)]
                    stamps += [e[1] for e in data.get("collections", {}).values()]
                    if data.get("hlc"):
                        stamps.append(data["hlc"])
                    for s in stamps:
                        with contextlib.suppress(ValueError):
                            wall = HLC.parse(s).wall_ms / 1000
                            last[data["device"]] = max(last.get(data["device"], 0.0), wall)
        summaries = {
            d["device"]: DeviceSummary(d["device"], d.get("name", ""), d.get("app", ""), last.get(d["device"]), False)
            for d in remote["devices"]
            if F.HEX32_RE.match(d.get("device", "")) and d["device"] != self.device.id
        }
        for dev, seen in last.items():
            summaries.setdefault(dev, DeviceSummary(dev, "", "", seen, False))
        mine = self.state.get_meta("last_write")
        me = DeviceSummary(self.device.id, self.device.name, __version__, float(mine) if mine else None, True)
        with self._lock:
            self._devices = [me, *sorted(summaries.values(), key=lambda d: -(d.last_seen or 0))]

    def _newer_format(self, remote: dict) -> bool:
        """ほかの端末が、この版より新しい形式を書いていれば True（その回の同期を最初で止める。ほかの端末の変更も反映しない）。"""
        return any(d["format"] > FORMAT for d in remote["devices"] if d.get("device") != self.device.id)

    def _write_device(self, names: set[str]) -> None:
        """端末の情報。中身が変わったときだけ書く（変更がなければ同期フォルダに書かない）。

        自分の情報の競合コピー（"<端末ID> (1).json" など）は、古い名前を残さないよう消す。
        """
        device = self.device
        body = {"kind": "device", "device": device.id, "name": device.name, "app": __version__, "format": FORMAT}
        path = f"devices/{device.id}.json"
        for other in sorted(names):
            if other.startswith(f"devices/{device.id}") and other != path:
                self.storage.delete(other)
        if path in names and self.state.get_meta("device") == dumps(body):
            return
        self.storage.write_atomic(path, F.encode(body))
        self.state.set_meta("device", dumps(body))

    # -- 初回の接続 ----------------------------------------------------------------

    def backup_before_first_sync(self) -> Path | None:
        """初めて同期する前に一度だけ、手元のライブラリの DB をバックアップしてその場所を返す（sync_now も最初に呼ぶ）。

        場所は library_dir() の隣の library-backups/<日時>/。PDF はコピーしない。2 回目以降と、空のライブラリでは None。
        戻すときは、Library を閉じてから spectra.library.store.restore_backup(path) を呼ぶ。
        """
        if self.state.get_meta("backup") or self.state.get_meta("joined"):
            return None
        if not self.library.papers() and not self.library.trashed_papers() and not self.library.collections():
            self.state.set_meta("backup", "-")
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = self.library.root.parent / "library-backups" / stamp
        n = 1
        while folder.exists():
            n += 1
            folder = folder.with_name(f"{stamp}-{n}")
        self.library.backup_to(folder)
        self.state.set_meta("backup", str(folder))
        return folder

    @property
    def backup_path(self) -> Path | None:
        """初回の同期の前に作ったバックアップ（なければ None）。"""
        value = self.state.get_meta("backup")
        return Path(value) if value and value != "-" else None

    def _first_join(self, remote: dict) -> None:
        """初回だけ、同じ名前のコレクションを 1 つにまとめる（uid のない手元のコレクションを、同期先の uid に対応づける）。"""
        if self.state.get_meta("joined"):
            return
        names: dict[str, str] = {}
        for uid, entries in remote["collections"].items():
            name = _winner_register([e["name"] for e in entries if e.get("name")])
            life = _winner_register([e["life"] for e in entries if e.get("life")])
            if name and (life is None or life[0]):
                names.setdefault(name[0].casefold(), uid)
        mapped = {r["local_id"] for r in self.state.query("SELECT local_id FROM collections WHERE local_id IS NOT NULL")}
        with self.state.tx() as db:
            for c in self.library.collections():
                uid = names.pop(c.name.casefold(), None)
                if c.id in mapped or uid is None:
                    continue
                db.execute(
                    "INSERT OR REPLACE INTO collections (uid, local_id, baseline, own, exported) VALUES (?, ?, ?, ?, 1)",
                    (uid, c.id, dumps({"name": c.name, "alive": True}), dumps({"name": None, "life": None})),
                )
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('joined', '1')")

    # -- ローカルの走査 ------------------------------------------------------------

    def _scan_local(self) -> None:
        """ライブラリと基準を比べ、変わった項目にだけ HLC を付ける（時刻は updated_at を使う）。"""
        self._scan_collections()
        papers = self.library.papers() + self.library.trashed_papers()
        members = self._scan_members(papers)
        rows = {r["sha"]: r for r in self.state.query("SELECT sha, baseline, own FROM papers")}
        trows = {r["sha"]: r for r in self.state.query("SELECT sha, baseline, own, applied FROM translations")}
        present = set()
        with self.state.tx() as db:
            for p in papers:
                present.add(p.sha256)
                snap = snapshot(p)
                row = rows.get(p.sha256)
                base = loads(row["baseline"]) if row else None
                own = loads(row["own"], {}) if row else {}
                own.setdefault("fields", {})
                changed = p.sha256 in members
                if not isinstance(base, dict) or base.get("gone"):
                    at = p.updated_at
                    for name, value in snap["values"].items():
                        if not _empty(value):  # 初めての登録では空の値を書かない（ほかの端末の値を消さないように）
                            own["fields"][name] = [value, str(self.clock.tick(at)), name in p.edited]
                    own["life"] = [snap["alive"], str(self.clock.tick(p.added_at if snap["alive"] else p.trashed_at))]
                    own["file"] = {"name": p.file_name, "pages": p.page_count, "added_at": p.added_at}
                    if p.note:
                        own["note"] = self._note_version(p, own)
                    changed = True
                else:
                    stamp = None
                    old_edited = set(base.get("edited", []))
                    for name, value in snap["values"].items():
                        newly_manual = name in p.edited and name not in old_edited
                        if base["values"].get(name) != value or newly_manual:
                            stamp = stamp or str(self.clock.tick(p.updated_at))
                            own["fields"][name] = [value, stamp, name in p.edited]
                            changed = True
                    if base.get("alive") != snap["alive"]:
                        at = p.updated_at if snap["alive"] else p.trashed_at
                        own["life"] = [snap["alive"], str(self.clock.tick(at))]
                        changed = True
                    if base.get("note", "") != snap["note"]:
                        own["note"] = self._note_version(p, own)
                        changed = True
                    if "file" not in own:
                        own["file"] = {"name": p.file_name, "pages": p.page_count, "added_at": p.added_at}
                if p.last_opened_at and (own.get("opened") or 0) < p.last_opened_at:
                    own["opened"] = p.last_opened_at
                    changed = True
                if changed:
                    db.execute(
                        "INSERT OR REPLACE INTO papers (sha, baseline, own, exported) VALUES (?, ?, ?, 0)",
                        (p.sha256, dumps(snap), dumps(own)),
                    )
                elif base != snap:
                    db.execute("UPDATE papers SET baseline = ? WHERE sha = ?", (dumps(snap), p.sha256))
                self._scan_translation(db, p, trows.get(p.sha256))
            # ライブラリから完全に消えた論文は、削除の記録（tombstone）を書く
            for sha, row in rows.items():
                base = loads(row["baseline"])
                if sha in present or not isinstance(base, dict) or base.get("gone"):
                    continue
                own = loads(row["own"], {})
                own["life"] = [False, str(self.clock.tick())]
                db.execute(
                    "UPDATE papers SET baseline = ?, own = ?, exported = 0 WHERE sha = ?",
                    (dumps({"gone": True}), dumps(own), sha),
                )
        self._scan_annotations(papers)

    def _scan_annotations(self, papers: list[Paper]) -> None:
        """ライブラリの注釈と基準を比べ、変わった注釈の記録に HLC を付ける。消えた注釈は削除の記録にする。"""
        rows = {r["id"]: r for r in self.state.query("SELECT id, sha, baseline, own FROM annotations")}
        shas = {p.sha256 for p in papers}
        present: set[str] = set()
        with self.state.tx() as db:
            for p in papers:
                for a in self.library.annotations(p.id):
                    present.add(a.id)
                    row = rows.get(a.id)
                    base = loads(row["baseline"]) if row else None
                    now = AN.body(a)
                    if base == now:
                        continue
                    own = loads(row["own"], {}) if row else {}
                    reg = AN.local_register(a, base, own, str(self.clock.tick(a.updated_at)), self.device.id)
                    db.execute(
                        "INSERT OR REPLACE INTO annotations (id, sha, baseline, own, exported) VALUES (?, ?, ?, ?, 0)",
                        (a.id, p.sha256, dumps(now), dumps(reg)),
                    )
            for annotation_id, row in rows.items():
                # 論文ごと完全に消えたときは、注釈の削除の記録は書かない（ほかの端末で論文が戻ったときに注釈も残す）
                base = loads(row["baseline"])
                if annotation_id in present or row["sha"] not in shas or base is None:
                    continue
                reg = AN.deleted_register(loads(row["own"], {}), base, str(self.clock.tick()))
                db.execute(
                    "UPDATE annotations SET baseline = NULL, own = ?, exported = 0 WHERE id = ?", (dumps(reg), annotation_id)
                )

    def _note_version(self, p: Paper, own: dict) -> dict:
        """この端末で書いたノートの版。もとにした版は、手元のライブラリにある版（自分の記録の note）。"""
        hlc = str(self.clock.tick(p.note_updated_at or p.updated_at))
        return N.new_version(p.note, hlc, self.device.id, own.get("note"))

    def _scan_translation(self, db, p: Paper, row) -> None:
        info = translation_info(p.translation)
        base = loads(row["baseline"]) if row else None
        if row is not None and base == info:
            return
        own = loads(row["own"], {}) if row else {}
        applied = loads(row["applied"], {}) if row else {}
        exported = 0
        # 知らない項目（新しい版が足したもの）は、その 1 つの訳文（pdf_sha）のことなので、同じ訳文を保存し直したときと、
        # 消したときだけ残す。訳し直して中身が変わったときは捨てる（古い訳文の値を、新しい訳文に付けて出さない）
        unknown = {k: v for k, v in own.items() if k not in ("hlc", "alive", "pdf_sha", "info")}
        if info is not None and p.has_translation_file:
            pdf_sha = _sha_file(p.translated_path)
            if pdf_sha != own.get("pdf_sha"):
                unknown = {}
            own = {**unknown, "hlc": str(self.clock.tick(info["created_at"])), "alive": True, "pdf_sha": pdf_sha, "info": info}
            applied = {"device": self.device.id, "pdf_sha": pdf_sha}
        elif info is None and base is not None:
            own = {**unknown, "hlc": str(self.clock.tick()), "alive": False, "pdf_sha": "", "info": None}
            applied = {}
        elif info is None:
            return
        else:
            exported = 1  # 訳文の情報はあるが手元にファイルがない: 書き出すものはない
        db.execute(
            "INSERT OR REPLACE INTO translations (sha, baseline, own, applied, exported) VALUES (?, ?, ?, ?, ?)",
            (p.sha256, dumps(info), dumps(own), dumps(applied), exported),
        )

    def _scan_collections(self) -> None:
        local = {c.id: c for c in self.library.collections()}
        rows = {r["local_id"]: r for r in self.state.query("SELECT uid, local_id, baseline, own FROM collections")}
        with self.state.tx() as db:
            for cid, c in local.items():
                row = rows.get(cid)
                if row is None:
                    own = {"name": [c.name, str(self.clock.tick())], "life": [True, str(self.clock.tick())]}
                    db.execute(
                        "INSERT INTO collections (uid, local_id, baseline, own, exported) VALUES (?, ?, ?, ?, 0)",
                        (uuid.uuid4().hex, cid, dumps({"name": c.name, "alive": True}), dumps(own)),
                    )
                    continue
                base, own = loads(row["baseline"], {}), loads(row["own"], {})
                if base.get("name") != c.name:
                    own["name"] = [c.name, str(self.clock.tick())]
                    db.execute(
                        "UPDATE collections SET baseline = ?, own = ?, exported = 0 WHERE uid = ?",
                        (dumps({"name": c.name, "alive": True}), dumps(own), row["uid"]),
                    )
            for cid, row in rows.items():
                if cid is None or cid in local:
                    continue
                base, own = loads(row["baseline"], {}), loads(row["own"], {})
                if base.get("alive"):
                    own["life"] = [False, str(self.clock.tick())]
                    db.execute(
                        "UPDATE collections SET local_id = NULL, baseline = ?, own = ?, exported = 0 WHERE uid = ?",
                        (dumps({"name": base.get("name", ""), "alive": False}), dumps(own), row["uid"]),
                    )

    def _scan_members(self, papers: list[Paper]) -> set[str]:
        """コレクションの所属の変更に HLC を付け、変わった論文の sha を返す。"""
        uid_of = {
            r["local_id"]: r["uid"]
            for r in self.state.query("SELECT uid, local_id FROM collections WHERE local_id IS NOT NULL")
        }
        current = {(uid_of[cid], p.sha256) for p in papers for cid in p.collection_ids if cid in uid_of}
        rows = {(r["uid"], r["sha"]): r for r in self.state.query("SELECT uid, sha, baseline FROM members")}
        changed: set[str] = set()
        with self.state.tx() as db:
            for key in current | {k for k, r in rows.items() if r["baseline"]}:
                now_in = key in current
                row = rows.get(key)
                if row is not None and bool(row["baseline"]) == now_in:
                    continue
                db.execute(
                    "INSERT OR REPLACE INTO members (uid, sha, baseline, own) VALUES (?, ?, ?, ?)",
                    (key[0], key[1], int(now_in), dumps([now_in, str(self.clock.tick())])),
                )
                changed.add(key[1])
        return changed

    # -- 書き出し ------------------------------------------------------------------

    def _own_members(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.state.query("SELECT uid, sha, own FROM members"):
            own = loads(r["own"])
            if own:
                out.setdefault(r["sha"], {})[r["uid"]] = own
        return out

    def _export(self, names: set[str], report: SyncReport) -> None:
        members = self._own_members()
        for r in self.state.query("SELECT sha, own FROM papers WHERE exported = 0"):
            sha, own = r["sha"], loads(r["own"], {})
            paper = self.library.find_by_sha(sha)
            # own にある知らない項目（新しい版が足したもの）は、そのまま書き戻す（版を下げても同期フォルダから消さない）
            body = {
                **own,
                "kind": "paper", "v": F.FILE_VERSION, "device": self.device.id, "sha": sha,
                "fields": own.get("fields", {}), "life": own.get("life"), "file": own.get("file", {}),
                "opened": own.get("opened"), "collections": members.get(sha, {}), "note": own.get("note"),
            }
            try:
                if paper is not None and paper.has_original and F.original_path(sha) not in names:
                    self.storage.put_file(F.original_path(sha), paper.pdf_path)
                    names.add(F.original_path(sha))
                self.storage.write_atomic(F.state_path(sha, self.device.id), F.encode(body))
            except LocalDiskFull:
                report.disk_full += 1  # 次の同期で書き出し直す（exported は 0 のまま）
                continue
            with self.state.tx() as db:
                db.execute("UPDATE papers SET exported = 1 WHERE sha = ?", (sha,))
            report.exported += 1
        for r in self.state.query("SELECT sha, own FROM translations WHERE exported = 0"):
            sha, own = r["sha"], loads(r["own"], {})
            if own:
                pdf = F.translation_pdf_path(sha, self.device.id)
                try:
                    if own.get("alive"):
                        paper = self.library.find_by_sha(sha)
                        if paper is None or not paper.has_translation_file:
                            continue
                        self.storage.put_file(pdf, paper.translated_path)
                    elif pdf in names:
                        self.storage.delete(pdf)
                    body = {**own, "kind": "translation", "v": F.FILE_VERSION, "device": self.device.id, "sha": sha}
                    self.storage.write_atomic(F.translation_json_path(sha, self.device.id), F.encode(body))
                except LocalDiskFull:
                    report.disk_full += 1
                    continue
                report.exported += 1
            with self.state.tx() as db:
                db.execute("UPDATE translations SET exported = 1 WHERE sha = ?", (sha,))
        for r in self.state.query("SELECT uid, own FROM collections WHERE exported = 0"):
            own = loads(r["own"], {})
            if own.get("name") or own.get("life"):
                body = {
                    **own,  # 知らない項目も書き戻す（論文と同じ）
                    "kind": "collection", "v": F.FILE_VERSION, "device": self.device.id, "uid": r["uid"],
                    "name": own.get("name"), "life": own.get("life"),
                }
                self.storage.write_atomic(F.collection_path(r["uid"], self.device.id), F.encode(body))
                report.exported += 1
            with self.state.tx() as db:
                db.execute("UPDATE collections SET exported = 1 WHERE uid = ?", (r["uid"],))
        self._export_annotations(names, report)

    def _export_annotations(self, names: set[str], report: SyncReport) -> None:
        """注釈の記録が変わった論文ごとに、自分の注釈のファイルを書き直す。古い削除の記録は外す。"""
        now = time.time()
        for r in self.state.query("SELECT DISTINCT sha FROM annotations WHERE exported = 0"):
            sha = r["sha"]
            items, expired = {}, []
            for row in self.state.query("SELECT id, own FROM annotations WHERE sha = ?", (sha,)):
                reg = loads(row["own"], {})
                if not AN.complete(reg):
                    continue
                if AN.expired(reg, now):
                    expired.append(row["id"])
                else:
                    items[row["id"]] = reg
            path = AN.path(sha, self.device.id)
            try:
                if items:
                    body = {"kind": "annotations", "v": F.FILE_VERSION, "device": self.device.id, "sha": sha, "items": items}
                    self.storage.write_atomic(path, F.encode(body))
                    report.exported += 1
                elif path in names:
                    self.storage.delete(path)
            except LocalDiskFull:
                report.disk_full += 1
                continue
            with self.state.tx() as db:
                db.execute("UPDATE annotations SET exported = 1 WHERE sha = ?", (sha,))
                db.executemany("DELETE FROM annotations WHERE id = ? AND baseline IS NULL", [(x,) for x in expired])

    # -- マージと反映 --------------------------------------------------------------

    def _merge(self, remote: dict, report: SyncReport) -> list[RemoteChange]:
        changes: list[RemoteChange] = []
        changes += self._merge_collections(remote)
        rows = {r["sha"]: r for r in self.state.query("SELECT sha, own FROM papers")}
        own_members = self._own_members()
        for sha in sorted(set(remote["papers"]) | set(rows)):
            row = rows.get(sha)
            own = loads(row["own"], {}) if row else {}
            entries = remote["papers"].get(sha, [])
            if not entries:
                continue  # 自分の記録だけなら、ライブラリはすでにその状態
            try:
                changes += self._merge_paper(sha, own, entries, own_members.get(sha, {}), report)
            except PaperNotFound:
                continue
            except sqlite3.OperationalError as e:
                if "full" not in str(e).lower():
                    raise
                report.disk_full += 1  # 「database or disk is full」: 次の同期で取り込み直す
        changes += self._merge_annotations(remote)
        changes += self._merge_translations(remote)
        return changes

    def _merge_annotations(self, remote: dict) -> list[RemoteChange]:
        changes: list[RemoteChange] = []
        for sha, files in sorted(remote["annotations"].items()):
            paper = self.library.find_by_sha(sha)
            if paper is None:
                continue  # 論文が届いてから反映する（次の同期でもう一度まとめる）
            rows = {r["id"]: r for r in self.state.query("SELECT id, baseline, own FROM annotations WHERE sha = ?", (sha,))}
            ids = sorted({i for f in files for i in f["items"]})
            changed = False
            for annotation_id in ids:
                row = rows.get(annotation_id)
                own = loads(row["own"], {}) if row else {}
                target, comment, merged = AN.merge([own if AN.complete(own) else {}] + [f["items"].get(annotation_id) for f in files])
                if comment is not None and comment != own.get("comment"):
                    # 先に記録する（反映の途中で落ちても、手元のコメントを、まとめた版から書いたものとして扱う）
                    own = {**own, "comment": comment}
                    export = merged and AN.complete(own)
                    with self.state.tx() as db:
                        db.execute(
                            "INSERT INTO annotations (id, sha, baseline, own, exported) VALUES (?, ?, ?, ?, ?)"
                            " ON CONFLICT (id) DO UPDATE SET own = excluded.own"
                            + (", exported = 0" if export else ""),
                            (annotation_id, sha, row["baseline"] if row else None, dumps(own), int(not export)),
                        )
                    row = row or {"baseline": None}
                current = self.library.get_annotation(annotation_id)
                now = AN.body(current) if current is not None else None
                if target != now or (target is not None and merged and not current.comment_merged):
                    with self.library.quiet():
                        if target is None:
                            self.library.sync_delete_annotation(annotation_id)
                        else:
                            keep = current is not None and current.comment == target["comment"] and current.comment_merged
                            self.library.sync_put_annotation(AN.to_annotation(annotation_id, paper.id, target, merged or keep))
                    changed = True
                with self.state.tx() as db:
                    db.execute(
                        "INSERT INTO annotations (id, sha, baseline, own, exported) VALUES (?, ?, ?, '{}', 1)"
                        " ON CONFLICT (id) DO UPDATE SET baseline = excluded.baseline",
                        (annotation_id, sha, dumps(target) if target else None),
                    )
            if changed:
                changes.append(RemoteChange("annotations", sha, paper.id))
        return changes

    def _merge_paper(self, sha: str, own: dict, entries: list[dict], own_members: dict, report: SyncReport) -> list[RemoteChange]:
        lives = ([own["life"]] if own.get("life") else []) + [e["life"] for e in entries if e.get("life")]
        life = _winner_register(lives)
        if life is None:
            return []
        alive = life[0]
        regs: dict[str, list] = {}
        for source in [own.get("fields", {})] + [e["fields"] for e in entries]:
            for name, reg in source.items():
                cur = regs.get(name)
                # 手で直した値を優先し、同じなら HLC の新しいほう
                if cur is None or (reg[2], reg[1]) > (cur[2], cur[1]):
                    regs[name] = reg
        opened = max([x for x in [own.get("opened")] + [e.get("opened") for e in entries] if x] or [0]) or None

        paper = self.library.find_by_sha(sha)
        changes: list[RemoteChange] = []
        if paper is None:
            if not alive:
                return []
            info = min((e["file"] for e in entries), key=lambda f: f.get("added_at") or float("inf"))
            with self.library.quiet():
                paper = self.library.sync_insert(
                    sha, info.get("name") or f"{sha[:12]}.pdf", info.get("pages", 0), info.get("added_at") or time.time()
                )
            changes.append(RemoteChange("added", sha, paper.id))
            report.imported += 1
        snap = snapshot(paper)
        target_values = dict(snap["values"])
        for name, reg in regs.items():
            target_values[name] = reg[0]
        target_edited = {n for n in snap["edited"] if n not in regs} | {n for n, r in regs.items() if r[2]}
        note, merged = N.merge(([own["note"]] if own.get("note") else []) + [e["note"] for e in entries if e.get("note")])
        target = {"values": target_values, "edited": sorted(target_edited), "alive": alive, "note": note["text"] if note else snap["note"]}
        if note is not None and note != own.get("note"):
            self._store_own_note(sha, note, export=merged)
        self._set_pending(sha, target)
        with self.library.quiet():
            if alive and paper.trashed_at is not None:
                self.library.restore(paper.id)
                changes.append(RemoteChange("added", sha, paper.id))
            elif not alive and paper.trashed_at is None:
                self.library.trash(paper.id)
                changes.append(RemoteChange("removed", sha, paper.id))
            diff = frozenset(n for n in target_values if target_values[n] != snap["values"].get(n))
            newer_opened = opened is not None and (paper.last_opened_at or 0) < opened
            if diff or set(target_edited) != set(snap["edited"]) or newer_opened:
                self.library.sync_apply(
                    paper.id,
                    metadata=to_metadata(target_values),
                    edited=target_edited,
                    favorite=bool(target_values.get("favorite")),
                    last_opened_at=max(opened or 0, paper.last_opened_at or 0) or None,
                )
                if diff and not any(c.kind == "added" for c in changes):
                    changes.append(RemoteChange("metadata", sha, paper.id, diff))
            if target["note"] != paper.note:
                self.library.sync_set_note(paper.id, target["note"], merged)
                changes.append(RemoteChange("note", sha, paper.id))
        changes += self._apply_members(paper, own_members, entries)
        self._finish_pending(sha, target)
        return changes

    def _apply_members(self, paper: Paper, own_members: dict, entries: list[dict]) -> list[RemoteChange]:
        regs: dict[str, list] = dict(own_members)
        for e in entries:
            for uid, reg in e.get("collections", {}).items():
                if uid not in regs or reg[1] > regs[uid][1]:
                    regs[uid] = reg
        local_of = {
            r["uid"]: r["local_id"]
            for r in self.state.query("SELECT uid, local_id FROM collections WHERE local_id IS NOT NULL")
        }
        moves = []
        for uid, (present, _hlc) in regs.items():
            cid = local_of.get(uid)
            if cid is None or present == (cid in paper.collection_ids):
                continue
            moves.append((uid, cid, present))
        if not moves:
            return []
        with self.library.quiet():
            for _uid, cid, present in moves:
                if present:
                    self.library.add_to_collection(cid, [paper.id])
                else:
                    self.library.remove_from_collection(cid, [paper.id])
        with self.state.tx() as db:
            for uid, _cid, present in moves:
                row = db.execute("SELECT own FROM members WHERE uid = ? AND sha = ?", (uid, paper.sha256)).fetchone()
                db.execute(
                    "INSERT OR REPLACE INTO members (uid, sha, baseline, own) VALUES (?, ?, ?, ?)",
                    (uid, paper.sha256, int(present), row["own"] if row else "null"),
                )
        return [RemoteChange("collections", paper.sha256, paper.id)]

    def _merge_collections(self, remote: dict) -> list[RemoteChange]:
        rows = {r["uid"]: r for r in self.state.query("SELECT uid, local_id, own, exported FROM collections")}
        changed = False
        for uid in sorted(set(remote["collections"]) | set(rows)):
            entries = remote["collections"].get(uid, [])
            if not entries:
                continue
            row = rows.get(uid)
            own = loads(row["own"], {}) if row else {}
            name = _winner_register(([own["name"]] if own.get("name") else []) + [e["name"] for e in entries if e.get("name")])
            life = _winner_register(([own["life"]] if own.get("life") else []) + [e["life"] for e in entries if e.get("life")])
            if life is None:
                continue
            local_id = row["local_id"] if row else None
            existing = {c.id: c for c in self.library.collections()}
            label = (name[0] if name else "") or "コレクション"
            with self.library.quiet():
                if life[0] and (local_id is None or local_id not in existing):
                    local_id = self.library.create_collection(label).id
                    changed = True
                elif life[0] and existing[local_id].name != label:
                    self.library.rename_collection(local_id, label)
                    changed = True
                elif not life[0] and local_id in existing:
                    self.library.delete_collection(local_id)
                    local_id = None
                    changed = True
            with self.state.tx() as db:
                db.execute(
                    "INSERT OR REPLACE INTO collections (uid, local_id, baseline, own, exported) VALUES (?, ?, ?, ?, ?)",
                    (uid, local_id, dumps({"name": label, "alive": life[0]}),
                     dumps(own or {"name": None, "life": None}), row["exported"] if row else 1),
                )
        return [RemoteChange("collections")] if changed else []

    def _merge_translations(self, remote: dict) -> list[RemoteChange]:
        rows = {r["sha"]: r for r in self.state.query("SELECT sha, own, applied, exported FROM translations")}
        changes = []
        for sha in sorted(remote["translations"]):
            row = rows.get(sha)
            own = loads(row["own"], {}) if row else {}
            applied = loads(row["applied"], {}) if row else {}
            entries = list(remote["translations"][sha])
            if own:
                entries.append({**own, "device": self.device.id})
            deleted = max([e["hlc"] for e in entries if not e["alive"]] or [""])
            alive = [e for e in entries if e["alive"] and e["hlc"] > deleted]
            winner = max(alive, key=F.translation_rank) if alive else None
            paper = self.library.find_by_sha(sha)
            if paper is None:
                continue
            if winner is None:
                if paper.translation is None:
                    continue
                with self.library.quiet():
                    self.library.sync_set_translation(paper.id, None)
                new_applied, base = {}, None
            else:
                if applied.get("device") == winner["device"] and applied.get("pdf_sha") == winner["pdf_sha"]:
                    continue
                new_applied = {"device": winner["device"], "pdf_sha": winner["pdf_sha"]}
                if winner["device"] == self.device.id:
                    base = translation_info(paper.translation)
                else:
                    if not self._translation_arrived(paper, winner, own):
                        continue  # 新しい訳文の PDF がまだ届いていない。旧い訳文を残し、次の同期でもう一度試す
                    info = Translation(paper_id=paper.id, **winner["info"])
                    with self.library.quiet():
                        self.library.sync_set_translation(paper.id, info)
                    base = translation_info(info)
                    if own.get("alive"):
                        # 自分の訳文は負けた: 各端末は自分のファイルだけを消す（手元の訳文は上で別物に置き換わった）
                        self.storage.delete(F.translation_pdf_path(sha, self.device.id))
                        self.storage.delete(F.translation_json_path(sha, self.device.id))
                        own = {}
            with self.state.tx() as db:
                db.execute(
                    "INSERT OR REPLACE INTO translations (sha, baseline, own, applied, exported) VALUES (?, ?, ?, ?, ?)",
                    (sha, dumps(base), dumps(own), dumps(new_applied), row["exported"] if row else 1),
                )
            changes.append(RemoteChange("translation", sha, paper.id))
        return changes

    def _translation_arrived(self, paper: Paper, winner: dict, own: dict) -> bool:
        """ほかの端末の訳文に置き換えてよいか: その PDF が同期フォルダにあり、ハッシュが合うか。

        置き換えると、手元の訳文のファイルと、同期フォルダの自分の訳文が消える。新しい訳文の PDF が届く前
        （同期アプリの遅れ・欠け・途中までのファイル）に消すと、どちらの版も開けなくなるので、確かめてから置き換える。
        失うものがなければ（手元にも同期フォルダにも自分の訳文がない）、これまでどおり確かめずに置き換える
        （PDF は開くときに取得し、そこでハッシュを確かめる）。
        """
        if not paper.has_translation_file and not own.get("alive"):
            return True
        src = F.translation_pdf_path(paper.sha256, winner["device"])
        try:
            if not self.storage.exists(src):
                self.storage.request_download(src)
                return False
            return self.storage.sha256(src) == winner["pdf_sha"]
        except (SyncError, OSError) as e:
            log.info("translation for %s has not arrived yet: %s", paper.sha256[:12], e)
            return False

    # -- 反映の途中で落ちたとき（エコーの防止） ---------------------------------------

    def _store_own_note(self, sha: str, note: dict, export: bool) -> None:
        """手元のライブラリに入れるノートの版を記録する。連結した新しい版だけを書き出す（ほかの端末も同じ版を作れる）。"""
        with self.state.tx() as db:
            row = db.execute("SELECT own FROM papers WHERE sha = ?", (sha,)).fetchone()
            own = loads(row["own"], {}) if row else {}
            own["note"] = note
            if row is None:
                db.execute("INSERT INTO papers (sha, baseline, own, exported) VALUES (?, 'null', ?, ?)", (sha, dumps(own), int(not export)))
            else:
                db.execute(
                    f"UPDATE papers SET own = ?{', exported = 0' if export else ''} WHERE sha = ?", (dumps(own), sha)
                )

    def _set_pending(self, sha: str, target: dict) -> None:
        with self.state.tx() as db:
            db.execute("INSERT OR REPLACE INTO pending_apply (sha, target) VALUES (?, ?)", (sha, dumps(target)))

    def _finish_pending(self, sha: str, target: dict) -> None:
        with self.state.tx() as db:
            self._store_baseline(db, sha, target)
            db.execute("DELETE FROM pending_apply WHERE sha = ?", (sha,))

    @staticmethod
    def _store_baseline(db, sha: str, target: dict) -> None:
        row = db.execute("SELECT sha FROM papers WHERE sha = ?", (sha,)).fetchone()
        if row is None:
            db.execute("INSERT INTO papers (sha, baseline, own, exported) VALUES (?, ?, '{}', 1)", (sha, dumps(target)))
        else:
            db.execute("UPDATE papers SET baseline = ? WHERE sha = ?", (dumps(target), sha))

    def _recover_pending(self) -> None:
        """反映の途中で落ちていたら、ライブラリの今の値と照らして基準を直す（反映が済んでいた部分だけを反映済みとみなす）。"""
        for r in self.state.query("SELECT sha, target FROM pending_apply"):
            target = loads(r["target"], {})
            paper = self.library.find_by_sha(r["sha"])
            with self.state.tx() as db:
                if paper is not None and target:
                    snap = snapshot(paper)
                    row = db.execute("SELECT baseline FROM papers WHERE sha = ?", (r["sha"],)).fetchone()
                    base = loads(row["baseline"]) if row else None
                    fixed = dict(base) if isinstance(base, dict) and not base.get("gone") else dict(snap)
                    if snap["values"] == target.get("values"):
                        fixed["values"], fixed["edited"] = snap["values"], snap["edited"]
                    if snap["alive"] == target.get("alive"):
                        fixed["alive"] = snap["alive"]
                    if snap["note"] == target.get("note"):
                        fixed["note"] = snap["note"]
                    self._store_baseline(db, r["sha"], fixed)
                db.execute("DELETE FROM pending_apply WHERE sha = ?", (r["sha"],))

    # -- 取得と、手元のコピーの削除 -----------------------------------------------------

    def _applied_translation(self, sha: str) -> dict:
        rows = self.state.query("SELECT applied FROM translations WHERE sha = ?", (sha,))
        return loads(rows[0]["applied"], {}) if rows else {}

    def fetch(
        self,
        paper_id: int,
        kind: str,
        progress: Progress | None = None,
        cancel: threading.Event | None = None,
    ) -> Path:
        """原文（original）か訳文（translation）を手元に取得してパスを返す（ワーカーから呼ぶ）。

        手元にあれば同期フォルダに触らずにすぐ返す。失敗は SyncUnavailable / RemoteMissing / HashMismatch、
        論文が無ければ PaperNotFound、キャンセルは CancelledError。
        """
        if kind not in ("original", "translation"):
            raise ValueError(f"unknown kind: {kind}")
        paper = self.library.get(paper_id)
        if paper is None:
            raise PaperNotFound(f"論文が見つかりません（id={paper_id}）")
        if kind == "original":
            if paper.has_original:
                return paper.pdf_path
            src, expected, dest = F.original_path(paper.sha256), paper.sha256, paper.pdf_path
        else:
            if paper.has_translation_file:
                return paper.translated_path
            applied = self._applied_translation(paper.sha256) if paper.translation is not None else {}
            if not applied.get("device"):
                raise RemoteMissing()
            src = F.translation_pdf_path(paper.sha256, applied["device"])
            expected, dest = applied["pdf_sha"], paper.translated_path
        self._check_cancel(cancel)
        if not self.storage.available():
            raise SyncUnavailable()
        if not self.storage.exists(src):
            if self.storage.request_download(src):
                raise RemoteMissing(hint="iCloud からファイルを取り寄せています。しばらく待ってから、もう一度開いてください。")
            raise RemoteMissing()
        tmp = dest.with_name(dest.name + ".tmp")
        actual = self.storage.copy_to(src, tmp, progress, cancel)
        if actual != expected:
            tmp.unlink(missing_ok=True)
            raise HashMismatch()
        os.replace(tmp, dest)
        self._notify([RemoteChange("file", paper.sha256, paper.id)])
        return dest

    def evict(self, paper_id: int) -> None:
        """このパソコンのコピーを削除する（クラウドには残す）。同期先にあるファイルだけを消す（唯一のコピーは消さない）。

        同期先のファイルは、あるかどうかだけでなく中身（sha256）も確かめる。途中までしか届いていない・壊れたファイルを
        当てにして手元を消すと、正しいコピーがどこにも残らないため。
        """
        paper = self.library.get(paper_id)
        if paper is None:
            raise PaperNotFound(f"論文が見つかりません（id={paper_id}）")
        if not self.storage.available():
            raise SyncUnavailable()
        if paper.has_original:
            src = F.original_path(paper.sha256)
            if not self.storage.exists(src):
                raise RemoteMissing("同期先に原文がまだないため、このパソコンのコピーを削除できません。")
            if self.storage.sha256(src) != paper.sha256:
                raise HashMismatch(
                    "同期先の原文が、このパソコンのものと一致しません。",
                    hint="同期先のファイルがまだ届いている途中か、壊れている可能性があります。このパソコンのコピーは残しました。",
                )
            paper.pdf_path.unlink(missing_ok=True)
        if paper.has_translation_file:
            applied = self._applied_translation(paper.sha256)
            if applied.get("device") and applied.get("pdf_sha"):
                src = F.translation_pdf_path(paper.sha256, applied["device"])
                if self.storage.exists(src) and self.storage.sha256(src) == applied["pdf_sha"]:
                    paper.translated_path.unlink(missing_ok=True)
        self._notify([RemoteChange("file", paper.sha256, paper.id)])

    def close(self) -> None:
        self.state.close()
