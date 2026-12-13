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
