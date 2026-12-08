"""過去の版の保存形式の fixtures（tests/fixtures/compat/<名前>/）を作る。

過去のリリースのタグを worktree に取り出し、その版のコードで作り物のライブラリ・設定・同期フォルダ・訳文のキャッシュを作って、
SQL のダンプと JSON で書き出す。実際の論文・利用者のデータは使わない（題名・著者などはすべて作り物）。

    git -C <repo> worktree add --detach ~/.spectra-dev/compat-<タグ> <タグ>
    PYTHONPATH=~/.spectra-dev/compat-<タグ>/src python scripts/make_compat_fixture.py <出力先のフォルダ> --tag <タグ>

PYTHONPATH で過去の版の src を指すこと（このスクリプトは spectra を import するだけで、今の版のコードには依存しない）。
Gemini の API は呼ばない（翻訳器はキャッシュのキーを計算するために作るだけ）。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

PLACEHOLDER = "/compat"  # 生成した一時フォルダの場所は、この文字列に置き換えて書き出す


def make_pdf(path: Path, label: str, pages: int) -> None:
    import pymupdf

    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), f"{label} page {n + 1}", fontname="helv", fontsize=14)
        page.insert_text((72, 130), "Synthetic text for compatibility fixtures.", fontname="helv", fontsize=10)
    doc.set_metadata({})
    doc.save(str(path), garbage=4, deflate=True, no_new_id=True)
    doc.close()


def build(work: Path, tag: str) -> dict:
    import spectra
    from spectra.config.settings import Settings
    from spectra.core.options import Formality, TranslateOptions
    from spectra.library import Library
    from spectra.library.models import Author, Metadata, Translation
    from spectra.library.sync import DeviceInfo, FolderStorage, SyncEngine
    from spectra.translate.cache import TranslationCache, cache_key
    from spectra.translate.gemini import GeminiTranslator

    assert spectra.__version__ == tag.lstrip("v"), f"PYTHONPATH の版 {spectra.__version__} がタグ {tag} と違う"
    pdfs = work / "pdfs"
    pdfs.mkdir()
    for name, pages in (("alpha", 3), ("beta", 2), ("gamma", 1), ("delta", 1)):
        make_pdf(pdfs / f"{name}.pdf", f"Synthetic {name}", pages)

    # -- 端末 A のライブラリ -------------------------------------------------------
    lib = Library(work / "A" / "library")
    alpha, _ = lib.add(pdfs / "alpha.pdf")
    beta, _ = lib.add(pdfs / "beta.pdf")
    gamma, _ = lib.add(pdfs / "gamma.pdf")
    lib.update_metadata(
        alpha.id,
        Metadata(
            title="Synthetic Paper Alpha", authors=[Author("Tester", "Ada"), Author("Sample", "Bo")], year=2024,
            venue="Journal of Fixtures", volume="7", issue="2", pages="1-10", doi="10.0000/compat.alpha",
            abstract="An abstract written only for tests.", url="https://example.org/alpha", source="manual",
        ),
        status="done", manual_fields={"title", "authors", "year"},
    )
    lib.update_metadata(beta.id, Metadata(title="Synthetic Paper Beta", arxiv_id="0000.00000", year=2023, source="arxiv"))
    lib.update_metadata(gamma.id, Metadata(title="Synthetic Paper Gamma (trashed)"))
    lib.set_favorite(alpha.id, True)
    lib.set_note(alpha.id, "ノートの本文（作り物）\n2 行目")
    reading = lib.create_collection("Reading list")
    lib.create_collection("Empty collection")
    lib.add_to_collection(reading.id, [alpha.id, beta.id])
    lib.add_annotation(alpha.id, "highlight", 0, [[72, 90, 300, 104]], quote="Synthetic alpha page 1", color="yellow",
                       comment="ハイライトのコメント")
    lib.add_annotation(alpha.id, "underline", 1, [[72, 120, 280, 132]], quote="Synthetic text", color="blue")
    lib.add_annotation(beta.id, "note", 0, [[400, 400, 400, 400]], color="pink", comment="付箋のコメント")
    lib.save_translation(
        alpha.id, (pdfs / "alpha.pdf").read_bytes(),
        Translation(alpha.id, "gemini-3.5-flash-lite", "plain", 0, None, {"translate_captions": True}, 12, 1, 345, 1_700_000_000.0),
    )
    lib.trash(gamma.id)

    # -- 同期（2 台）---------------------------------------------------------------
    root = work / "Spectra Sync"
    root.mkdir()
    dev_a = DeviceInfo("a" * 32, "Fixture A")
    dev_b = DeviceInfo("b" * 32, "Fixture B")
    lib_b = Library(work / "B" / "library")
    eng_a = SyncEngine(lib, FolderStorage(root), dev_a)
    eng_b = SyncEngine(lib_b, FolderStorage(root), dev_b)
    eng_a.sync_now()
    eng_b.sync_now()
    delta, _ = lib_b.add(pdfs / "delta.pdf")
    lib_b.update_metadata(delta.id, Metadata(title="Synthetic Paper Delta (from B)"))
    eng_b.sync_now()
    eng_a.sync_now()
    for _ in range(2):  # 往復して落ち着かせる
        eng_b.sync_now()
        eng_a.sync_now()
    eng_a.close()
    eng_b.close()

    # -- 設定（既定と違う値にして、失われたら分かるようにする）--------------------------------
    settings = Settings(
        output_mode="side_by_side",
        formality=Formality.POLITE.value, translate_footnotes=False, skip_references=False, font="noto-serif",
        verify_layout=False, appearance="dark", metadata_lookup=False, sync_enabled=True,
        sync_folder=str(work), device_name="Fixture A", update_check="off", update_last_checked=1_700_000_000.0,
        update_skipped_version="9.9.9", side_panel_tab="note",
        api_keys=[{"id": "default", "provider": "gemini", "label": "メイン"}],
        reading_state={lib.find_by_sha(alpha.sha256).sha256: {"zoom": 1.5, "fit": "width", "page": 1, "ratio": 0.25}},
        last_open_dir=str(pdfs), last_save_dir=str(work), window={"geometry": "AAAA"},
    )
    for name, value in (("fulltext_search", False), ("fulltext_translations", False)):
        if hasattr(settings, name):
            setattr(settings, name, value)
    settings.save(work / "settings.json")

    # -- 訳文のキャッシュ -------------------------------------------------------------
    translator = GeminiTranslator(api_key="unused", options=TranslateOptions(formality=Formality.POLITE), model="gemini-3.5-flash-lite")
    namespace = translator.cache_namespace()
    cache = TranslationCache(work / "translations.sqlite3")
    cache_items = {"Synthetic sentence one.": "作り物の文その 1。", "Synthetic sentence two.": "作り物の文その 2。"}
    cache.put_many({cache_key(namespace, k): v for k, v in cache_items.items()})
    cache.close()

    expected = {
        "tag": tag,
        "device": {"id": dev_a.id, "name": dev_a.name},
        "library": _library_view(lib),
        "settings": {k: v for k, v in dataclasses.asdict(Settings.load(work / "settings.json")).items()},
        "cache": {"engine": "gemini", "model": "gemini-3.5-flash-lite", "formality": Formality.POLITE.value, "namespace": namespace,
                  "items": cache_items},
    }
    lib.close()
    lib_b.close()
    return expected


def _library_view(lib) -> dict:
    """ライブラリの中身のうち、版が変わっても同じでなければならないもの。"""
    cols = {c.id: c.name for c in lib.collections()}
    papers = []
    for p in sorted(lib.papers() + lib.trashed_papers(), key=lambda p: p.sha256):
        md = p.metadata
        t = p.translation
        papers.append({
            "sha256": p.sha256, "file_name": p.file_name, "page_count": p.page_count, "favorite": p.favorite,
            "trashed": p.trashed_at is not None, "meta_status": p.meta_status, "edited": sorted(p.edited),
            "metadata": {**{f: getattr(md, f) for f in ("title", "year", "venue", "volume", "issue", "pages", "doi",
                                                        "arxiv_id", "abstract", "url", "source")},
                         "authors": [a.to_dict() for a in md.authors]},
            "collections": sorted(cols[c] for c in p.collection_ids),
            "note": p.note,
            "translation": None if t is None else {
                k: getattr(t, k) for k in ("model", "formality", "first_page", "last_page", "options", "segments",
                                           "untranslated", "chars", "created_at")},
            "annotations": [
                {"id": a.id, "kind": a.kind, "page": a.page, "quads": [list(q) for q in a.quads], "quote": a.quote,
                 "color": a.color, "comment": a.comment}
                for a in lib.annotations(p.id)
            ],
        })
    return {"collections": sorted(cols.values()), "papers": papers}


def dump(db_path: Path, out: Path, attach: Path | None = None) -> None:
    db = sqlite3.connect(str(db_path))
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        lines = [f"PRAGMA user_version = {version};", *db.iterdump()]
    finally:
        db.close()
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_fixture(work: Path, out: Path, expected: dict) -> None:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    lib_root = work / "A" / "library"
    dump(lib_root / "library.sqlite3", out / "library.sql")
    dump(lib_root / "state.sqlite3", out / "state.sql")
    dump(lib_root / "sync.sqlite3", out / "sync.sql")
    dump(work / "translations.sqlite3", out / "translations.sql")
    shutil.copy2(work / "settings.json", out / "settings.json")
    sync_out = out / "sync"
    for f in sorted((work / "Spectra Sync").rglob("*.json")):
        dest = sync_out / f.relative_to(work / "Spectra Sync")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
    (out / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    # 生成した一時フォルダの場所を書き出さない
    real = str(work.resolve())
    for f in out.rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            text = text.replace(real, PLACEHOLDER).replace(str(work), PLACEHOLDER)
            f.write_text(text, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", type=Path, help="出力先（tests/fixtures/compat/<名前>）")
    ap.add_argument("--tag", required=True, help="PYTHONPATH の版のタグ（例: v1.2.3）")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="spectra-compat-") as tmp:
        work = Path(tmp)
        os.environ["SPECTRA_HOME"] = str(work / "home")  # 本物の設定・ライブラリに触らない
        expected = build(work, args.tag)
        write_fixture(work, args.out, expected)
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
