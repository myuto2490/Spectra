"""BibTeX の自動書き出し：ライブラリの論文・書誌情報が変わったら、設定の .bib を書き直す（LaTeX から参照するため）。

- 保存先（Settings.bib_autoexport_path）が空ならオフ。
- 合図は、論文の追加・書誌情報の編集・ゴミ箱への出し入れ（ライブラリの合図 added / metadata / removed）と、同期の取り込み
  （同期は合図を出さずにライブラリを変えるので、main_window が sync.synced から schedule を呼ぶ）。注釈・ノートなどは対象にしない。
- 連続する変更は、約 2 秒待ってから 1 回にまとめる。起動時にも 1 回確かめる。
- 中身が保存先のファイルと同じなら書かない。論文が 0 件なら空のファイルを書く（保存先を消さない）。
- 失敗は、続けて失敗している間は 1 回だけ知らせる（成功したら、また知らせる）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from ..config.settings import Settings, clean_bib_autoexport_path
from ..library import Library
from ..library.bibtex import to_bibtex_many
from .privacy import display_path

log = logging.getLogger(__name__)

DELAY_MS = 2000
# 書き出す中身が変わりうるライブラリの合図（注釈・ノート・お気に入り・開いた日時・訳文・コレクションは、.bib に出ない）
KINDS = frozenset({"added", "metadata", "removed"})


def bibtex_for(library: Library) -> str:
    """ゴミ箱に入っていない論文すべての BibTeX。論文の ID の順（追加した順）に並べ、引用キーが変わりにくいようにする。"""
    papers = sorted((p for p in library.papers() if p.trashed_at is None), key=lambda p: p.id)
    return to_bibtex_many(papers)


def _default_write(target: Path, data: bytes) -> None:
    # main_window がこのモジュールを読むので、使うときに読む
    from .main_window import write_file_atomic

    write_file_atomic(target, data)


class BibAutoExporter(QObject):
    """ライブラリの変更を受けて、遅れを入れて .bib を書き直す。GUI のスレッドで使う。"""

    failed = Signal(str)  # 状態の表示に出す文（続けて失敗している間は 1 回だけ）
    _changed = Signal()  # ライブラリの変更（どのスレッドからでも送れる）

    def __init__(
        self,
        settings: Settings,
        library: Library,
        parent: QObject | None = None,
        *,
        delay_ms: int = DELAY_MS,
        write: Callable[[Path, bytes], None] | None = None,
    ):
        super().__init__(parent)
        self.settings = settings
        self.library = library
        self._write = write or _default_write
        self._failing = False
        self._closed = False
        self._timer = QTimer(self, singleShot=True, interval=delay_ms, timeout=self.export_now)
        self._changed.connect(self.schedule)
        self._unlisten = library.add_listener(self._on_library_event)
        self.schedule()  # 起動時にも 1 回確かめる（前回の終了後に、同期などで変わっていることがある）

    @property
    def target(self) -> Path | None:
        path = clean_bib_autoexport_path(self.settings.bib_autoexport_path)
        return Path(path) if path else None

    def _on_library_event(self, event) -> None:
        if getattr(event, "kind", "") in KINDS:
            self._changed.emit()

    def schedule(self, *_args) -> None:
        """少し待ってから書き直す（待つ間に来た変更は、まとめて 1 回にする）。オフ・終了の後は何もしない。"""
        if not self._closed and self.target is not None:
            self._timer.start()

    def settings_changed(self) -> None:
        """保存先が変わった（設定の画面）。すぐに書き、失敗の知らせもやり直す。"""
        self._failing = False
        if self.target is None:
            self._timer.stop()
        elif not self._closed:
            self._timer.start(0)

    def rebind(self, library: Library) -> None:
        """ライブラリを開き直した（バックアップから戻したときなど）。"""
        self._unlisten()
        self.library = library
        self._unlisten = library.add_listener(self._on_library_event)
        self.schedule()

    def export_now(self) -> bool:
        """今のライブラリで .bib を書く。書いた・同じだったら True、オフ・失敗なら False。"""
        self._timer.stop()
        target = self.target
        if self._closed or target is None:
            return False
        try:
            data = bibtex_for(self.library).encode("utf-8")
            try:
                if target.read_bytes() == data:
                    self._failing = False
                    return True  # 中身が同じ（書かない。同期フォルダや LaTeX の監視を無駄に起こさない）
            except FileNotFoundError:
                pass
            self._write(target, data)
        except Exception as e:  # noqa: BLE001 - 保存先の問題でアプリを止めない
            log.warning("BibTeX auto-export to %s failed: %s", display_path(str(target)), e)
            if not self._failing:
                self._failing = True
                reason = e.strerror if isinstance(e, OSError) and e.strerror else type(e).__name__
                self.failed.emit(f"BibTeX を自動で書き出せませんでした（{display_path(str(target))}: {reason}）")
            return False
        self._failing = False
        return True

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        self._unlisten()
