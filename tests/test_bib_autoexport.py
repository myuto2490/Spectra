"""BibTeX の自動書き出し: 設定の保存先が空ならオフ。ライブラリの論文・書誌情報が変わったら、遅れを入れて .bib を書き直す。"""

import json
import os
import threading
import time
from pathlib import Path

import pytest
from pdf_factory import make_library_paper

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from spectra.config.settings import Settings, clean_bib_autoexport_path  # noqa: E402
from spectra.library import Author, Library, Metadata  # noqa: E402
from spectra.library.models import LibraryEvent  # noqa: E402
from spectra.ui.bib_autoexport import BibAutoExporter, bibtex_for  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def library(tmp_path):
    lib = Library(tmp_path / "lib")
    yield lib
    lib.close()


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


def _pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


def _add(library, tmp_path, seed, title="Synthetic paper", family="Tester"):
    path = tmp_path / f"p{seed}.pdf"
    make_library_paper(str(path), seed=seed)
    paper, _ = library.add(path, Metadata())
    return library.update_metadata(paper.id, Metadata(title=title, authors=[Author(family, "A")], year=2020))


class Recorder:
    """書き込みを数えながら、実際にファイルに書く。fail を真にすると OSError を出す。"""

    def __init__(self):
        self.calls = 0
        self.fail = False

    def __call__(self, target: Path, data: bytes) -> None:
        self.calls += 1
        if self.fail:
            raise PermissionError(13, "Permission denied")
        target.write_bytes(data)


def _exporter(library, target, delay_ms=30, **kw):
    settings = Settings(bib_autoexport_path=str(target) if target else "")
    write = Recorder()
    exp = BibAutoExporter(settings, library, delay_ms=delay_ms, write=write, **kw)
    return exp, write, settings


# -- 設定 ----------------------------------------------------------------------


def test_setting_defaults_to_off_and_bad_values_become_empty(tmp_path):
    assert Settings().bib_autoexport_path == ""
    good = str(tmp_path / "refs.bib")
    assert clean_bib_autoexport_path(good) == good
    assert clean_bib_autoexport_path(str(tmp_path / "REFS.BIB")) == str(tmp_path / "REFS.BIB")
    for bad in ("refs.bib", str(tmp_path / "refs.txt"), str(tmp_path / "refs"), str(tmp_path / "a\x00.bib"),
                "/" + "x" * 5000 + ".bib", "   ", 123, None):
        assert clean_bib_autoexport_path(bad) == "", bad
    for raw in (123, "relative.bib", str(tmp_path / "notes.txt")):
        assert Settings.from_dict({"bib_autoexport_path": raw}).bib_autoexport_path == ""


def test_setting_round_trips_and_older_files_load_as_off(tmp_path):
    path = tmp_path / "settings.json"
    target = str(tmp_path / "library.bib")
    Settings(bib_autoexport_path=target).save(path)
    assert Settings.load(path).bib_autoexport_path == target
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("bib_autoexport_path")  # この項目を知らない、前の版の設定
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert Settings.load(path).bib_autoexport_path == ""


# -- 書き出し ----------------------------------------------------------------------


def test_off_writes_nothing(app, library, tmp_path):
    _add(library, tmp_path, 1)
    exp, write, _ = _exporter(library, None)
    _pump(0.15)
    assert write.calls == 0 and not exp._timer.isActive()
    assert exp.export_now() is False
    exp.close()


def test_writes_once_at_startup_and_skips_unchanged_content(app, library, tmp_path):
    _add(library, tmp_path, 1)
    target = tmp_path / "out" / "library.bib"
    target.parent.mkdir()
    exp, write, _ = _exporter(library, target)
    assert _wait(lambda: write.calls == 1)
    assert target.read_text(encoding="utf-8") == bibtex_for(library)
    assert "tester2020synthetic" in target.read_text(encoding="utf-8")
    exp.schedule()
    _pump(0.15)
    assert write.calls == 1  # 中身が同じなら書かない
    exp.close()


def test_burst_of_changes_is_written_once_after_the_delay(app, library, tmp_path):
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target, delay_ms=150)
    assert _wait(lambda: write.calls == 1)  # 起動時（論文 0 件でも、空のファイルを書く）
    assert target.read_bytes() == b""
    for seed in range(2, 5):
        _add(library, tmp_path, seed, title=f"Synthetic paper {seed}")  # 追加と書誌情報の編集が続く
    assert write.calls == 1  # まだ書かない（遅れの間）
    assert _wait(lambda: write.calls == 2)
    _pump(0.3)
    assert write.calls == 2
    assert target.read_text(encoding="utf-8").count("@") == 3
    exp.close()


def test_edit_trash_and_restore_rewrite_the_file(app, library, tmp_path):
    a = _add(library, tmp_path, 1, family="Alpha")
    _add(library, tmp_path, 2, family="Beta")
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target)
    assert _wait(lambda: "beta2020" in target.read_text(encoding="utf-8") if target.exists() else False)
    library.update_metadata(a.id, Metadata(title="Renamed", authors=[Author("Gamma", "A")], year=2021))
    assert _wait(lambda: "gamma2021renamed" in target.read_text(encoding="utf-8"))
    library.trash(a.id)
    assert _wait(lambda: "gamma" not in target.read_text(encoding="utf-8"))
    library.restore(a.id)
    assert _wait(lambda: "gamma2021renamed" in target.read_text(encoding="utf-8"))
    exp.close()


def test_no_papers_leaves_an_empty_file_instead_of_deleting_it(app, library, tmp_path):
    a = _add(library, tmp_path, 1)
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target)
    assert _wait(lambda: target.exists() and target.stat().st_size > 0)
    library.trash(a.id)
    assert _wait(lambda: target.exists() and target.stat().st_size == 0)
    exp.close()


def test_annotation_and_other_events_do_not_schedule(app, library, tmp_path):
    exp, write, _ = _exporter(library, tmp_path / "library.bib")
    assert _wait(lambda: write.calls == 1)
    for kind in ("annotations", "note", "favorite", "opened", "translation", "collections"):
        exp._on_library_event(LibraryEvent(kind, 1))
    _pump(0.1)
    assert not exp._timer.isActive()
    exp._on_library_event(LibraryEvent("metadata", 1))
    _pump(0.01)
    assert exp._timer.isActive()
    exp.close()


def test_events_from_another_thread_are_handled_on_the_gui_thread(app, library, tmp_path):
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target)
    assert _wait(lambda: write.calls == 1)
    t = threading.Thread(target=lambda: _add(library, tmp_path, 7, family="Threaded"))
    t.start()
    t.join()
    assert _wait(lambda: "threaded2020" in target.read_text(encoding="utf-8"))
    exp.close()


def test_failure_is_reported_once_until_it_succeeds_again(app, library, tmp_path):
    _add(library, tmp_path, 1)
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target)
    messages = []
    exp.failed.connect(messages.append)
    write.fail = True
    assert _wait(lambda: write.calls == 1)
    for _ in range(3):
        assert exp.export_now() is False
    assert len(messages) == 1 and "BibTeX" in messages[0] and "library.bib" in messages[0]
    write.fail = False
    assert exp.export_now() is True
    write.fail = True
    _add(library, tmp_path, 2, family="Second")
    assert _wait(lambda: len(messages) == 2)  # 一度成功した後の失敗は、また知らせる
    exp.close()


def test_missing_folder_is_reported_with_the_real_writer(app, library, tmp_path):
    _add(library, tmp_path, 1)
    settings = Settings(bib_autoexport_path=str(tmp_path / "missing" / "library.bib"))
    exp = BibAutoExporter(settings, library, delay_ms=10)  # 既定の書き込み（write_file_atomic）
    messages = []
    exp.failed.connect(messages.append)
    assert _wait(lambda: len(messages) == 1)
    assert not (tmp_path / "missing").exists()
    settings.bib_autoexport_path = str(tmp_path / "library.bib")
    exp.settings_changed()
    assert _wait(lambda: (tmp_path / "library.bib").exists())
    assert (tmp_path / "library.bib").read_text(encoding="utf-8") == bibtex_for(library)
    exp.close()


def test_turning_off_stops_a_pending_write_and_close_stops_listening(app, library, tmp_path):
    target = tmp_path / "library.bib"
    exp, write, settings = _exporter(library, target, delay_ms=200)
    assert _wait(lambda: write.calls == 1)
    _add(library, tmp_path, 1)
    settings.bib_autoexport_path = ""
    exp.settings_changed()
    _pump(0.4)
    assert write.calls == 1
    settings.bib_autoexport_path = str(target)
    exp.close()
    _add(library, tmp_path, 2, family="After")
    _pump(0.4)
    assert write.calls == 1


def test_rebind_follows_the_reopened_library(app, library, tmp_path):
    target = tmp_path / "library.bib"
    exp, write, _ = _exporter(library, target)
    assert _wait(lambda: write.calls == 1)
    other = Library(tmp_path / "other")
    try:
        exp.rebind(other)
        _add(other, tmp_path, 3, family="Other")
        assert _wait(lambda: "other2020" in target.read_text(encoding="utf-8"))
        calls = write.calls
        _add(library, tmp_path, 4, family="Old")  # 前のライブラリの合図は、もう受けない
        _pump(0.2)
        assert write.calls == calls
    finally:
        exp.close()
        other.close()


def test_cite_keys_stay_stable_when_a_newer_paper_shares_the_key(app, library, tmp_path):
    _add(library, tmp_path, 1, title="Same start")
    target = tmp_path / "library.bib"
    exp, _write, _ = _exporter(library, target)
    assert _wait(lambda: target.exists() and "tester2020same," in target.read_text(encoding="utf-8"))
    _add(library, tmp_path, 2, title="Same again")
    assert _wait(lambda: "tester2020samea," in target.read_text(encoding="utf-8"))
    assert "tester2020same," in target.read_text(encoding="utf-8")  # 先に入れた論文のキーは変わらない
    exp.close()


# -- 画面 ----------------------------------------------------------------------


@pytest.fixture()
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SPECTRA_DEV", "1")
    from spectra.config.secrets import SecretStore
    from spectra.ui.app import create_app
    from spectra.ui.main_window import MainWindow

    qapp = create_app([])
    settings = Settings(engine="dummy", metadata_lookup=False, bib_autoexport_path=str(tmp_path / "library.bib"))
    w = MainWindow(settings=settings, secrets=SecretStore(use_keyring=False))
    yield qapp, w
    w.close()
    w.library.close()


def test_main_window_writes_on_change_and_after_sync(window, tmp_path):
    _qapp, w = window
    target = tmp_path / "library.bib"
    w.bib_export._timer.setInterval(20)
    assert _wait(lambda: target.exists())  # 起動時
    _add(w.library, tmp_path, 1, family="Window")
    assert _wait(lambda: "window2020" in target.read_text(encoding="utf-8"))
    # 同期は合図を出さずにライブラリを変える。sync.synced で書き直す
    with w.library.quiet():
        _add(w.library, tmp_path, 2, family="Synced")
    _pump(0.1)
    assert "synced2020" not in target.read_text(encoding="utf-8")
    w.sync.synced.emit(object())
    assert _wait(lambda: "synced2020" in target.read_text(encoding="utf-8"))


def test_settings_dialog_sets_and_clears_the_path(window, tmp_path, monkeypatch):
    _qapp, w = window
    from spectra.ui.settings_dialog import SettingsDialog

    dlg = SettingsDialog(w.settings, w.secrets, w.cache, w, sync=w.sync, fulltext=w.fulltext)
    seen = []
    dlg.bibAutoExportChanged.connect(lambda: seen.append(w.settings.bib_autoexport_path))
    assert dlg.bib_off_btn.isEnabled()
    dlg._set_bib_path("")
    assert w.settings.bib_autoexport_path == "" and seen == [""]
    assert dlg.bib_path_info.text() == "オフ" and not dlg.bib_off_btn.isEnabled()
    dlg._set_bib_path("relative.bib")  # 使えない値は、オフのまま（知らせない）
    assert seen == [""]
    chosen = tmp_path / "picked"
    monkeypatch.setattr("spectra.ui.settings_dialog.QFileDialog.getSaveFileName", lambda *a, **k: (str(chosen), ""))
    dlg._choose_bib_path()  # 拡張子を補う
    assert w.settings.bib_autoexport_path == str(tmp_path / "picked.bib") and len(seen) == 2
    assert Settings.load().bib_autoexport_path == str(tmp_path / "picked.bib")  # 保存した
    dlg.close()
