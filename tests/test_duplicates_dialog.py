"""重複の候補のダイアログ（ライブラリ → 重複の候補を探す…）。論文は合成のもの。"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from pdf_factory import make_library_paper  # noqa: E402
from test_gui import window  # noqa: E402, F401

from spectra.library import Metadata  # noqa: E402


def _add(w, tmp_path, n, **md):
    path = tmp_path / f"dup{n}.pdf"
    make_library_paper(str(path), title="Synthetic Paper", seed=n)
    paper = w.library.add(path)[0]
    return w.library.update_metadata(paper.id, Metadata(**md))


def test_menu_has_the_duplicates_action(window):  # noqa: F811
    _, w = window
    texts = [a.text() for m in w.menuBar().actions() if m.menu() for a in m.menu().actions()]
    assert "重複の候補を探す…" in texts


def test_dialog_lists_groups_and_merges_the_chosen_keeper(window, tmp_path, monkeypatch):  # noqa: F811
    from spectra.ui.duplicates_dialog import DuplicatesDialog

    _, w = window
    a = _add(w, tmp_path, 1, title="Synthetic Paper", doi="10.5555/dlg")
    w.library.set_note(a.id, "Note A")
    b = _add(w, tmp_path, 2, title="Synthetic Paper", doi="10.5555/dlg")
    _add(w, tmp_path, 3, title="Another Synthetic Paper", year=2001)

    d = DuplicatesDialog(w.library, w)
    assert len(d.groups) == 1 and d.tree.topLevelItemCount() == 1
    assert d.keeper(0).id == a.id  # 既定: ノートがある論文
    d._keepers[0].button(b.id).setChecked(True)  # 利用者が、もう片方を残すと選ぶ
    assert d.keeper(0).id == b.id

    shown = {}

    def confirm(keep, others):
        shown["keep"], shown["others"] = keep.id, [p.id for p in others]
        return True

    monkeypatch.setattr(d, "confirm", confirm)
    d.merge_current()
    assert shown == {"keep": b.id, "others": [a.id]}
    assert w.library.get(a.id).trashed_at is not None
    assert "Note A" in w.library.get(b.id).note
    assert d.groups == [] and d.empty.isVisibleTo(d)
    d.close()


def test_cancelled_confirmation_changes_nothing(window, tmp_path, monkeypatch):  # noqa: F811
    from spectra.ui.duplicates_dialog import DuplicatesDialog

    _, w = window
    a = _add(w, tmp_path, 1, doi="10.5555/c")
    b = _add(w, tmp_path, 2, doi="10.5555/c")
    d = DuplicatesDialog(w.library, w)
    monkeypatch.setattr(d, "confirm", lambda keep, others: False)
    d.merge_current()
    assert w.library.get(a.id).trashed_at is None and w.library.get(b.id).trashed_at is None
    assert len(d.groups) == 1
    d.close()


# -- レビューの指摘（識別子・訳文の注意・既定のボタン・失敗の文言・同期の一時停止） ------------------------


def _translate(w, paper):
    import time

    from spectra.library import Translation

    info = Translation(
        paper_id=paper.id, model="dummy", formality="default", first_page=0, last_page=None, options={},
        segments=1, untranslated=0, chars=1, created_at=time.time(),
    )
    w.library.save_translation(paper.id, b"%PDF-1.4 synthetic", info)
    return w.library.get(paper.id)


def test_title_only_groups_and_rows_are_marked(window, tmp_path):  # noqa: F811
    from spectra.ui.duplicates_dialog import TITLE_ONLY, DuplicatesDialog, confirm_texts

    _, w = window
    a = _add(w, tmp_path, 1, title="Synthetic Title Only Match", year=2020, arxiv_id="2001.00002")
    b = _add(w, tmp_path, 2, title="Synthetic Title Only Match", year=2020, doi="10.5555/t")
    d = DuplicatesDialog(w.library, w)
    top = d.tree.topLevelItem(0)
    assert TITLE_ONLY in top.text(0)
    assert {top.child(i).text(4) for i in range(top.childCount())} == {TITLE_ONLY}
    text, info, _ = confirm_texts(w.library.get(a.id), [w.library.get(b.id)])
    assert TITLE_ONLY in text and TITLE_ONLY in info
    d.close()


def test_confirmation_warns_when_the_translation_would_go_to_the_trash(window, tmp_path):  # noqa: F811
    from spectra.ui.duplicates_dialog import confirm_texts

    _, w = window
    keep = _add(w, tmp_path, 1, doi="10.5555/tr")
    other = _translate(w, _add(w, tmp_path, 2, doi="10.5555/tr"))
    _, info, warn = confirm_texts(w.library.get(keep.id), [other])
    assert warn and "30 日後" in info and "訳文のある論文を残す" in info
    _, info, warn = confirm_texts(other, [w.library.get(keep.id)])
    assert not warn and "30 日後" not in info


def test_confirmation_defaults_to_cancel(window, tmp_path):  # noqa: F811
    from spectra.ui.duplicates_dialog import DuplicatesDialog

    _, w = window
    a = _add(w, tmp_path, 1, doi="10.5555/def")
    b = _add(w, tmp_path, 2, doi="10.5555/def")
    d = DuplicatesDialog(w.library, w)
    box, ok = d.confirm_box(a, [b])
    assert box.defaultButton().text() == "キャンセル" and box.defaultButton() is not ok
    assert box.escapeButton() is box.defaultButton()
    box.deleteLater()
    d.close()


def test_failure_texts_distinguish_nothing_changed_rolled_back_and_rollback_failed():
    from spectra.library.duplicates import MergeError, MergeRollbackError
    from spectra.ui.duplicates_dialog import failure_text
    from spectra.ui.sync_controller import SyncBusy

    assert failure_text(MergeError("x")) == "何も変えていません。"
    assert failure_text(SyncBusy()) == "何も変えていません。"
    assert "戻しました" in failure_text(OSError("x"))
    rollback = failure_text(MergeRollbackError("x"))
    assert "戻しました" not in rollback and "元に戻せなかった" in rollback


def test_merge_pauses_sync_and_syncs_afterwards(window, tmp_path, monkeypatch):  # noqa: F811
    import contextlib

    from spectra.ui.duplicates_dialog import DuplicatesDialog

    _, w = window
    a = _add(w, tmp_path, 1, doi="10.5555/p")
    b = _add(w, tmp_path, 2, doi="10.5555/p")
    events = []

    class FakeSync:
        @contextlib.contextmanager
        def paused(self):
            events.append("pause")
            yield
            events.append("resume")

    real = __import__("spectra.ui.duplicates_dialog", fromlist=["merge_papers"]).merge_papers

    def merge(*args):
        events.append("merge")
        return real(*args)

    monkeypatch.setattr("spectra.ui.duplicates_dialog.merge_papers", merge)
    d = DuplicatesDialog(w.library, w, FakeSync())
    monkeypatch.setattr(d, "confirm", lambda keep, others: True)
    d.merge_current()
    assert events == ["pause", "merge", "resume"]
    assert w.library.get(b.id).trashed_at is not None or w.library.get(a.id).trashed_at is not None
    d.close()
