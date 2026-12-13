"""重複した論文の候補の検出と統合（library/duplicates.py）。論文は合成のもの。"""

import time

import pytest
from pdf_factory import make_library_paper

from spectra.library import Author, Library, Metadata, Translation
from spectra.library.duplicates import (
    MergeError,
    MergeRollbackError,
    annotation_line,
    find_duplicate_groups,
    identifier_linked,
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


# -- 識別子が食い違う論文を束ねない（レビュー 1） ----------------------------------------------


def test_title_match_does_not_group_papers_with_different_identifiers(library, add):
    # 雑誌名を題名として読んだ PDF: 題名と年が同じでも、DOI が違えば別の論文
    add(title="Journal of Synthetic Studies", year=2020, doi="10.5555/j1")
    add(title="Journal of Synthetic Studies", year=2020, doi="10.5555/j2")
    add(title="Synthetic arXiv Paper Title", year=2021, arxiv_id="2101.00001")
    add(title="Synthetic arXiv Paper Title", year=2021, arxiv_id="2101.00002")
    assert find_duplicate_groups(library) == []


def test_title_match_keeps_a_preprint_without_doi(library, add):
    pre = add(title="Synthetic Preprint Title", year=2022, arxiv_id="2201.00001")
    pub = add(title="Synthetic Preprint Title", year=2022, doi="10.5555/pub")
    groups = find_duplicate_groups(library)
    assert _ids(groups) == [sorted([pre.id, pub.id])]
    assert groups[0].title_only and groups[0].matches[pre.id] == {"title"}


def test_chain_never_joins_papers_with_different_dois(library, add):
    # c と d は DOI、d と e は題名と年で一致するが、e は c と別の DOI。c と e は同じグループに入らない
    c = add(title="First Synthetic Name", year=2018, doi="10.5555/c")
    d = add(title="Chained Synthetic Title", year=2020, doi="10.5555/c")
    e = add(title="Chained Synthetic Title", year=2020, doi="10.5555/e")
    groups = find_duplicate_groups(library)
    assert len(groups) == 1
    ids = {p.id for p in groups[0].papers}
    assert ids == {c.id, d.id} and e.id not in ids
    assert groups[0].matches[c.id] == {"doi"}
    assert not groups[0].title_only


def test_merge_fills_doi_only_from_identifier_matches(library, add):
    keep = add(title="Synthetic Merge Identifier", year=2020, arxiv_id="2001.00001")
    by_title = add(title="Synthetic Merge Identifier", year=2020, doi="10.5555/title-only", venue="Title Venue")
    assert identifier_linked(keep, [by_title]) == set()
    merge_papers(library, keep.id, [by_title.id])
    md = library.get(keep.id).metadata
    assert md.doi == "" and md.arxiv_id == "2001.00001"  # 題名だけの一致からは DOI を埋めない
    assert md.venue == ""  # 雑誌名などの書誌情報も埋めない

    keep2 = add(title="Second Synthetic Keep", year=2021, arxiv_id="2101.00009")
    linked = add(title="Second Synthetic Keep", year=2021, arxiv_id="2101.00009", doi="10.5555/linked")
    assert identifier_linked(keep2, [linked]) == {linked.id}
    merge_papers(library, keep2.id, [linked.id])
    assert library.get(keep2.id).metadata.doi == "10.5555/linked"


def test_failed_rollback_is_reported_separately(library, add, monkeypatch):
    keep, other, _, _ = _setup_merge(library, add)

    def fail(*args, **kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(library, "trash", fail)
    monkeypatch.setattr(library, "sync_set_note", fail)  # ノートを戻す操作も失敗する
    with pytest.raises(MergeRollbackError) as info:
        merge_papers(library, keep.id, [other.id])
    assert not isinstance(info.value, MergeError)
    assert isinstance(info.value.__cause__, OSError)


def test_arxiv_doi_counts_as_the_arxiv_id(library, add):
    # プレプリントは arXiv の DOI、出版版は雑誌の DOI と同じ arXiv ID: DOI の食い違いにせず、束ねる
    pre = add(title="Synthetic Preprint", year=2023, doi="10.48550/arXiv.2301.01234")
    pub = add(title="Synthetic Published Version", year=2024, doi="10.5555/journal", arxiv_id="2301.01234")
    groups = find_duplicate_groups(library)
    assert _ids(groups) == [sorted([pre.id, pub.id])] and groups[0].reasons == {"arxiv"}
    assert identifier_linked(library.get(pub.id), [library.get(pre.id)]) == {pre.id}
    # 題名と年でも一致する組（arXiv ID の欄も埋まっている）も、同じく束ねる
    a = add(title="Another Synthetic Preprint", year=2022, doi="10.48550/arxiv.2201.00042v2", arxiv_id="2201.00042")
    b = add(title="Another Synthetic Preprint", year=2022, doi="10.5555/other", arxiv_id="2201.00042")
    assert sorted([a.id, b.id]) in _ids(find_duplicate_groups(library))
    # arXiv の DOI どうしでも、別の arXiv ID なら束ねない
    add(title="Third Synthetic Preprint", year=2021, doi="10.48550/arXiv.2101.00001")
    add(title="Third Synthetic Preprint", year=2021, doi="10.48550/arXiv.2101.00002")
    assert len(find_duplicate_groups(library)) == 2


def test_title_only_merge_moves_notes_and_membership_but_no_metadata(library, add):
    keep = add(title="Synthetic Title Only Keep", year=2020)
    other = add(
        title="Synthetic Title Only Keep", year=2020, doi="10.5555/x", venue="Journal X", volume="3", pages="1-9",
        authors=[Author(family="Synthetic", given="Author")],
    )
    library.set_note(other.id, "Other note.")
    library.add_annotation(other.id, "highlight", 0, ((10, 10, 50, 20),), quote="Quoted words")
    coll = library.create_collection("Synthetic Collection")
    library.add_to_collection(coll.id, [other.id])
    library.set_favorite(other.id, True)
    before = library.get(keep.id).metadata
    merge_papers(library, keep.id, [other.id])
    got = library.get(keep.id)
    assert got.metadata == before  # 書誌情報は何も埋めない
    assert "Other note." in got.note and "『Quoted words』" in got.note
    assert coll.id in got.collection_ids and got.favorite
