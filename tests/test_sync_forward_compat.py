"""同期の前方互換（docs/COMPATIBILITY.md の R2・R3・R4）。古い端末が、新しい版の端末のデータを壊さない・取り違えない。

新しい版の端末は、モジュールの版（FORMAT・FILE_VERSION）を一時的に上げて再現する。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from pdf_factory import make_library_paper

from spectra.library import Library, Metadata
from spectra.library.sync import DeviceInfo, HybridClock, SyncEngine
from spectra.library.sync import engine as engine_module
from spectra.library.sync import files as F
from spectra.library.sync.testing import FakeFolderStorage


class _Device:
    def __init__(self, root: Path, home: Path, name: str, number: int):
        self.lib = Library(home / name / "library")
        self.storage = FakeFolderStorage(root)
        self.info = DeviceInfo(f"{number:032x}", name)
        self.engine = SyncEngine(self.lib, self.storage, self.info, clock=HybridClock(self.info.id))

    def sync(self):
        return self.engine.sync_now()


@pytest.fixture()
def devices(tmp_path):
    made: list[_Device] = []
    root = tmp_path / "cloud" / "Spectra Sync"

    def make(name: str) -> _Device:
        d = _Device(root, tmp_path, name, len(made) + 1)
        made.append(d)
        return d

    yield make
    for d in made:
        d.engine.close()
        d.lib.close()


@pytest.fixture()
def pdf(tmp_path):
    def make(name: str = "paper.pdf", seed: int = 0) -> Path:
        path = tmp_path / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        make_library_paper(str(path), seed=seed)
        return path

    return make


def _state_file(d: _Device, sha: str) -> Path:
    return d.storage.root / F.state_path(sha, d.info.id)


# -- R3: v（FILE_VERSION）が新しいファイルは読まない ------------------------------------------


def test_file_with_newer_v_is_not_applied_and_is_read_again_after_update(devices, pdf, monkeypatch):
    a, b = devices("A"), devices("B")
    paper = a.lib.add(pdf(seed=1))[0]
    a.lib.update_metadata(paper.id, Metadata(title="Old Title"), manual_fields={"title"})
    a.sync()
    b.sync()
    assert b.lib.find_by_sha(paper.sha256).metadata.title == "Old Title"

    # 新しい版の端末が、同じ場所に意味の変わった（v=2 の）ファイルを書いた
    a.lib.update_metadata(paper.id, Metadata(title="New Title"), manual_fields={"title"})
    a.sync()
    path = _state_file(a, paper.sha256)
    obj = json.loads(path.read_text(encoding="utf-8"))
    obj["v"] = F.FILE_VERSION + 1
    path.write_text(json.dumps(obj), encoding="utf-8")

    b.sync()
    assert b.lib.find_by_sha(paper.sha256).metadata.title == "Old Title"  # 取り違えて反映しない

    # この端末を更新すると（大きさ・時刻が同じでも）読み直して反映する
    monkeypatch.setattr(F, "FILE_VERSION", F.FILE_VERSION + 1)
    b.sync()
    assert b.lib.find_by_sha(paper.sha256).metadata.title == "New Title"


# -- R2: 形式を上げた端末は、書き出しより先に端末の情報を書く ------------------------------------


def test_device_with_newer_format_announces_it_before_exporting(devices, pdf, monkeypatch):
    a, b = devices("A"), devices("B")
    a.lib.add(pdf(seed=1))
    a.sync()
    b.sync()

    # A を新しい形式の版に更新した最初の同期が、書き出しの後で止まった（その間に B が同期する）
    a.lib.add(pdf(name="second.pdf", seed=2))

    def stop(*_args, **_kw):
        raise RuntimeError("stopped after export")

    with monkeypatch.context() as m:
        m.setattr(engine_module, "FORMAT", engine_module.FORMAT + 1)
        m.setattr(a.engine, "_merge", stop)
        with pytest.raises(RuntimeError):
            a.sync()

    writes = len(b.storage.writes)
    report = b.sync()
    assert report.read_only is True
    assert len(b.storage.writes) == writes
    assert len(b.lib.papers()) == 1  # 新しい形式のファイルを読んでいない


# -- R4: own の知らない項目を、書き出しで落とさない ----------------------------------------------


def test_unknown_keys_in_own_paper_record_are_written_back(devices, pdf):
    a = devices("A")
    paper = a.lib.add(pdf(seed=1))[0]
    a.sync()
    # 新しい版のアプリが、この端末の記録に項目を足していた（その後、版を下げた）
    with a.engine.state.tx() as db:
        row = db.execute("SELECT own FROM papers WHERE sha = ?", (paper.sha256,)).fetchone()
        own = json.loads(row["own"])
        own["future"] = {"x": [1, "hlc"]}
        db.execute("UPDATE papers SET own = ? WHERE sha = ?", (json.dumps(own), paper.sha256))

    a.lib.update_metadata(paper.id, Metadata(title="Edited"), manual_fields={"title"})
    a.sync()
    obj = json.loads(_state_file(a, paper.sha256).read_text(encoding="utf-8"))
    assert obj["future"] == {"x": [1, "hlc"]}
    assert obj["kind"] == "paper" and obj["v"] == F.FILE_VERSION  # 決まった項目は own で上書きされない
    assert obj["fields"]["title"][0] == "Edited"


def test_unknown_keys_in_own_collection_record_are_written_back(devices):
    a = devices("A")
    cid = a.lib.create_collection("Reading").id
    a.sync()
    with a.engine.state.tx() as db:
        row = db.execute("SELECT uid, own FROM collections WHERE local_id = ?", (cid,)).fetchone()
        uid, own = row["uid"], json.loads(row["own"])
        own["future"] = "kept"
        db.execute("UPDATE collections SET own = ? WHERE uid = ?", (json.dumps(own), uid))

    a.lib.rename_collection(cid, "Reading list")
    a.sync()
    obj = json.loads((a.storage.root / F.collection_path(uid, a.info.id)).read_text(encoding="utf-8"))
    assert obj["future"] == "kept"
    assert obj["name"][0] == "Reading list"


# -- 古い版の解析結果を、アップデートの後に使い続けない ---------------------------------------------


def test_files_parsed_by_an_older_version_are_read_again_after_update(devices, pdf, monkeypatch):
    a, b = devices("A"), devices("B")
    paper = a.lib.add(pdf(seed=1))[0]
    a.sync()
    path = F.state_path(paper.sha256, a.info.id)
    old = time.time() - 3600  # 最近変わったファイルは毎回読み直すので、時刻を古くする
    os.utime(a.storage.root / path, (old, old))
    b.sync()
    parsed = b.engine.state.query("SELECT data FROM remote_files WHERE path = ?", (path,))
    assert "future_field" not in json.loads(parsed[0]["data"])
    b.engine.close()

    # B を、新しい項目を読む版に更新した（A のファイルは書き直されていない）
    original = F.parse_paper_state

    def newer_parser(obj, sha):
        data = original(obj, sha)
        return {**data, "future_field": True} if data is not None else None

    monkeypatch.setattr(F, "parse_paper_state", newer_parser)
    monkeypatch.setattr(engine_module, "__version__", "99.0.0")
    b.engine = SyncEngine(b.lib, b.storage, b.info, clock=HybridClock(b.info.id))
    reads = len(b.storage.reads)
    b.sync()
    assert path in b.storage.reads[reads:]  # 大きさ・時刻が同じでも読み直す
    parsed = b.engine.state.query("SELECT data FROM remote_files WHERE path = ?", (path,))
    assert json.loads(parsed[0]["data"])["future_field"] is True

    # 同じ版のまま起動し直したときは読み直さない
    b.engine.close()
    b.engine = SyncEngine(b.lib, b.storage, b.info, clock=HybridClock(b.info.id))
    reads = len(b.storage.reads)
    b.sync()
    assert path not in b.storage.reads[reads:]


def test_newer_format_stops_before_reading_other_files(devices, pdf):
    a, b = devices("A"), devices("B")
    a.lib.add(pdf(seed=1))
    a.sync()
    b.sync()
    a.lib.add(pdf(name="second.pdf", seed=2))
    a.sync()  # B がまだ読んでいない論文のファイル
    future = b.storage.root / "devices" / f"{'f' * 32}.json"
    future.write_text(json.dumps({"kind": "device", "device": "f" * 32, "format": 999}), encoding="utf-8")

    reads = len(b.storage.reads)
    before = b.engine.state.query("SELECT path, data FROM remote_files WHERE path NOT LIKE 'devices/%' ORDER BY path")
    assert b.sync().read_only is True
    assert all(p.startswith("devices/") for p in b.storage.reads[reads:])  # 端末の情報のほかは読まない
    after = b.engine.state.query("SELECT path, data FROM remote_files WHERE path NOT LIKE 'devices/%' ORDER BY path")
    assert [tuple(r) for r in after] == [tuple(r) for r in before]  # 解析結果も記録しない


def test_device_info_with_a_newer_v_is_still_read_to_stop_sync(devices, pdf):
    a, b = devices("A"), devices("B")
    a.lib.add(pdf(seed=1))
    results = (a.sync(), b.sync())
    assert not any(r.read_only for r in results)
    future = b.storage.root / "devices" / f"{'f' * 32}.json"
    body = {"kind": "device", "v": F.FILE_VERSION + 1, "device": "f" * 32, "format": 999}
    future.write_text(json.dumps(body), encoding="utf-8")
    assert b.sync().read_only is True  # 端末の情報に v が付いても、format を見て止める


def test_nothing_is_exported_when_the_device_info_cannot_be_written(devices, pdf, monkeypatch):
    from spectra.library.errors import LocalDiskFull

    a, b = devices("A"), devices("B")
    a.lib.add(pdf(seed=1))
    a.storage.fail_next(f"devices/{a.info.id}.json", LocalDiskFull())
    with monkeypatch.context() as m:
        m.setattr(engine_module, "FORMAT", engine_module.FORMAT + 1)
        report = a.sync()
    assert report.disk_full == 1 and report.exported == 0
    assert not any(p.startswith("papers/") for p in a.storage.writes)
    b.sync()
    assert b.lib.papers() == []
    report = a.sync()  # 次の回には書き出す
    assert report.exported > 0


def test_cached_file_of_a_newer_v_is_not_used_after_a_downgrade(devices, pdf, monkeypatch):
    a, b = devices("A"), devices("B")
    paper = a.lib.add(pdf(seed=1))[0]
    a.lib.update_metadata(paper.id, Metadata(title="Old Title"), manual_fields={"title"})
    a.sync()
    b.sync()
    a.lib.update_metadata(paper.id, Metadata(title="New Title"), manual_fields={"title"})
    a.sync()
    path = _state_file(a, paper.sha256)
    obj = json.loads(path.read_text(encoding="utf-8"))
    obj["v"] = F.FILE_VERSION + 1
    path.write_text(json.dumps(obj), encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))

    # 新しい版の B が解析して記録したところで止まり、同じエンジンのまま前の版に戻った
    def stop(*_args, **_kw):
        raise InterruptedError

    with monkeypatch.context() as m:
        m.setattr(F, "FILE_VERSION", F.FILE_VERSION + 1)
        m.setattr(b.engine, "_merge", stop)
        with pytest.raises(InterruptedError):
            b.sync()
    b.sync()
    assert b.lib.find_by_sha(paper.sha256).metadata.title == "Old Title"


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        pytest.param("resave-same-pdf", True, id="resave-same-pdf"),  # 同じ訳文を保存し直す（情報だけ変わる）
        pytest.param("retranslate", False, id="retranslate"),  # 訳し直して中身（pdf_sha）が変わる
        pytest.param("remove", True, id="remove"),
    ],
)
def test_unknown_keys_in_own_translation_record_belong_to_that_translation(devices, pdf, change, kept):
    """own の知らない項目は、その 1 つの訳文のこと。同じ訳文・消したときは残し、別の訳文には持ち越さない。"""
    from spectra.library import Translation

    a = devices("A")
    paper = a.lib.add(pdf(seed=1))[0]
    translated = pdf(name="translated.pdf", seed=2).read_bytes()
    info = Translation(paper.id, "dummy", "default", 0, None, {}, 1, 0, 15, 1700000000)
    a.lib.save_translation(paper.id, translated, info)
    a.sync()
    with a.engine.state.tx() as db:
        own = json.loads(db.execute("SELECT own FROM translations WHERE sha = ?", (paper.sha256,)).fetchone()["own"])
        own["future"] = ["glossary-hash", 2]
        db.execute("UPDATE translations SET own = ? WHERE sha = ?", (json.dumps(own), paper.sha256))

    later = replace(info, model="other", created_at=1700000010)
    if change == "resave-same-pdf":
        a.lib.save_translation(paper.id, translated, later)
    elif change == "retranslate":
        a.lib.save_translation(paper.id, pdf(name="retranslated.pdf", seed=3).read_bytes(), later)
    else:
        a.lib.remove_translation(paper.id)
    a.sync()
    obj = json.loads((a.storage.root / F.translation_json_path(paper.sha256, a.info.id)).read_text(encoding="utf-8"))
    assert obj["alive"] is (change != "remove")
    assert ("future" in obj) is kept
    if kept:
        assert obj["future"] == ["glossary-hash", 2]
