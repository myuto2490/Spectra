"""重複した論文の候補の検出と統合（library/duplicates.py）。論文は合成のもの。"""

import time

import pytest
from pdf_factory import make_library_paper

from spectra.library import Library, Metadata, Translation
from spectra.library.duplicates import (
    MergeError,
    annotation_line,
    find_duplicate_groups,
    merge_papers,
    normalize_title,
)


@pytest.fixture()
def library(tmp_path):
    lib = Library(tmp_path / "lib")
    yield lib
    lib.close()


@pytest.fixture()
def add(library, tmp_path):
    count = [0]

    def make(**md):
        count[0] += 1
        path = tmp_path / f"paper{count[0]}.pdf"
        make_library_paper(str(path), title="Synthetic Paper", seed=count[0])
        paper = library.add(path)[0]
        if md:
            paper = library.update_metadata(paper.id, Metadata(**md))
        time.sleep(0.002)  # 追加の時刻を分ける
        return paper

    return make


def _ids(groups):
    return [sorted(p.id for p in g.papers) for g in groups]


def test_normalize_title_ignores_markup_symbols_and_case():
    assert normalize_title("CO<sub>2</sub> in the Atmosphere!") == normalize_title("co₂ IN the atmosphere")
    assert normalize_title("A Study: Part 1") == "astudypart1"


def test_same_doi_arxiv_or_title_and_year_are_grouped(library, add):
    a = add(title="Synthetic Paper One", doi="10.5555/one", year=2020)
    b = add(title="A Different Title For The Published Version", doi="10.5555/one", year=2021)
    c = add(title="Preprint of Two", arxiv_id="2401.00001", year=2024)
    d = add(title="Published Two", arxiv_id="2401.00001", year=2024)
    e = add(title="Shared <i>Title</i> of Three!", year=2019)
    f = add(title="shared title of three", year=2019)
    add(title="Shared Title of Three", year=2018)  # 年が違う
    add(title="Unrelated Synthetic Paper", year=2020)
    add(title="Intro", year=2020)
    add(title="Intro", year=2020)  # 短すぎる題名では候補にしない

    groups = find_duplicate_groups(library)
    assert sorted(_ids(groups)) == sorted([sorted([a.id, b.id]), sorted([c.id, d.id]), sorted([e.id, f.id])])
    reasons = {tuple(sorted(p.id for p in g.papers)): g.reasons for g in groups}
    assert reasons[tuple(sorted([a.id, b.id]))] == {"doi"}
    assert reasons[tuple(sorted([e.id, f.id]))] == {"title"}
    # 同じ DOI・arXiv ID の決まりは、取り込みのときの注意（same_identifier）と同じ
    assert {p.id for p in library.same_identifier(library.get(a.id))} == {b.id}


def test_trashed_papers_are_not_candidates(library, add):
    a = add(doi="10.5555/x")
    b = add(doi="10.5555/x")
    library.trash(b.id)
    assert find_duplicate_groups(library) == []
    assert a.id


def test_default_keeper_prefers_translation_then_annotations_then_older(library, add):
    old = add(doi="10.5555/k")
    annotated = add(doi="10.5555/k")
    translated = add(doi="10.5555/k")
    library.add_annotation(annotated.id, "highlight", 0, ((10, 10, 50, 20),), quote="q")
    assert find_duplicate_groups(library)[0].papers[0].id == annotated.id
    info = Translation(
        paper_id=translated.id, model="dummy", formality="default", first_page=0, last_page=None, options={},
        segments=1, untranslated=0, chars=1, created_at=time.time(),
    )
    library.save_translation(translated.id, b"%PDF-1.4 synthetic", info)
    order = [p.id for p in find_duplicate_groups(library)[0].papers]
    assert order == [translated.id, annotated.id, old.id]


def test_annotation_line():
    from spectra.library import Annotation

    a = Annotation("0" * 32, 1, "highlight", 2, ((0, 0, 1, 1),), "Some  quoted\ntext", "yellow", "My comment", 0, 0)
    assert annotation_line(a) == "p.3 〔黄〕『Some quoted text』— My comment"
    n = Annotation("1" * 32, 1, "note", 0, ((0, 0, 0, 0),), "", "blue", "Sticky", 0, 0)
    assert annotation_line(n) == "p.1 〔青・付箋〕— Sticky"


def _setup_merge(library, add):
    keep = add(title="Synthetic Paper", doi="10.5555/m", year=2020)
    other = add(title="Synthetic Paper", doi="10.5555/m", venue="Synthetic Journal", volume="7")
    library.set_note(keep.id, "Keep note.")
    library.set_note(other.id, "Other note.")
    ann = library.add_annotation(other.id, "highlight", 0, ((10, 10, 50, 20),), quote="Quoted words", comment="A comment")
    coll = library.create_collection("Synthetic Collection")
    library.add_to_collection(coll.id, [other.id])
    library.set_favorite(other.id, True)
    return library.get(keep.id), library.get(other.id), ann, coll


def test_merge_moves_note_annotations_collections_favorite_and_fills_metadata(library, add):
    keep, other, ann, coll = _setup_merge(library, add)
    result = merge_papers(library, keep.id, [other.id])

    got = library.get(keep.id)
    assert result.trashed == [other.id]
    assert got.note.startswith("Keep note.\n\n■ 統合した論文「Synthetic Paper」（")
    assert "Other note." in got.note and "p.1 〔黄〕『Quoted words』— A comment" in got.note
    assert coll.id in got.collection_ids and got.favorite
    assert (got.metadata.venue, got.metadata.volume, got.metadata.year) == ("Synthetic Journal", "7", 2020)
    assert library.annotations(keep.id) == []  # 注釈そのものは移さない（位置は元の PDF の上の位置）
    trashed = library.get(other.id)
    assert trashed.trashed_at is not None
    assert [a.id for a in library.annotations(other.id)] == [ann.id]  # ゴミ箱の論文に残る（ID も同じ）
    assert trashed.note == "Other note."
    library.restore(other.id)  # 30 日以内なら戻せる
    assert library.get(other.id).trashed_at is None


@pytest.mark.parametrize("fail_at", ["update_metadata", "set_favorite", "add_to_collection", "trash"])
def test_failed_merge_rolls_back_what_was_added(library, add, monkeypatch, fail_at):
    keep, other, _, coll = _setup_merge(library, add)
    third = add(doi="10.5555/m")
    before = library.get(keep.id)
    calls = {"n": 0}
    original = getattr(library, fail_at)

    def failing(*args, **kwargs):
        calls["n"] += 1
        if fail_at != "trash" or calls["n"] == 2:  # trash は 2 本目で失敗（1 本目は入った後に戻す）
            raise OSError("synthetic failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(library, fail_at, failing)
    with pytest.raises(OSError):
        merge_papers(library, keep.id, [other.id, third.id])
    monkeypatch.undo()

    after = library.get(keep.id)
    assert after.note == before.note
    assert after.metadata == before.metadata and after.edited == before.edited
    assert after.favorite == before.favorite and after.collection_ids == before.collection_ids
    assert library.get(other.id).trashed_at is None and library.get(third.id).trashed_at is None
    assert library.get(other.id).note == "Other note."


def test_merge_refuses_trashed_or_missing_papers_and_too_long_notes(library, add, monkeypatch):
    keep, other, _, _ = _setup_merge(library, add)
    with pytest.raises(MergeError):
        merge_papers(library, keep.id, [])
    with pytest.raises(MergeError):
        merge_papers(library, keep.id, [99999])
    monkeypatch.setattr("spectra.library.duplicates.NOTE_MAX_CHARS", 20)
    with pytest.raises(MergeError):
        merge_papers(library, keep.id, [other.id])
    assert library.get(other.id).trashed_at is None and library.get(keep.id).note == "Keep note."
