"""重複の候補の一覧と統合のダイアログ（ライブラリ → 重複の候補を探す…）。"""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..library import Library, Paper
from ..library.duplicates import (
    DuplicateGroup,
    MergeError,
    MergeRollbackError,
    find_duplicate_groups,
    identifier_linked,
    merge_papers,
)
from .sync_controller import SyncBusy
from .widgets import button, label, plain_box, plain_tooltip

log = logging.getLogger(__name__)

REASONS = {"doi": "同じ DOI", "arxiv": "同じ arXiv ID", "title": "同じ題名と年"}
TITLE_ONLY = "題名と年だけの一致"
COLUMNS = ["残す", "題名", "年", "DOI / arXiv ID", "一致", "訳文", "注釈", "ノート", "追加日"]
MATCH_LABELS = {"doi": "DOI", "arxiv": "arXiv ID", "title": "題名と年"}
CONFIRM_NOTE = (
    "注釈は文としてノートに足され、訳文はゴミ箱に入る論文に残ります。\n"
    "ノート・コレクション・お気に入り・空の書誌情報は、残す論文に移します（題名と年だけの一致の論文からは、"
    "書誌情報は移さず、ノート・注釈の文・コレクション・お気に入りだけを移します）。ゴミ箱の論文は 30 日以内なら戻せます。"
)


def group_label(n: int, group: DuplicateGroup) -> str:
    if group.title_only:
        why = f"{TITLE_ONLY}。DOI・arXiv ID では確かめられません"
    else:
        why = "・".join(REASONS[r] for r in ("doi", "arxiv", "title") if r in group.reasons)
    return f"グループ {n}（{len(group.papers)} 本・{why}）"


def match_label(group: DuplicateGroup, paper: Paper) -> str:
    """その論文が、グループのほかの論文と何で一致したか（題名と年だけなら、そう示す）。"""
    found = group.matches.get(paper.id, set())
    if found == {"title"}:
        return TITLE_ONLY
    return "・".join(MATCH_LABELS[r] for r in ("doi", "arxiv", "title") if r in found)


def confirm_texts(keep: Paper, others: list[Paper]) -> tuple[str, str, bool]:
    """確認の画面の (本文, 補足, 注意が要るか)。"""
    linked = identifier_linked(keep, others)
    lines = [f"残す: {keep.display_title}（{keep.file_name}）", "", "ゴミ箱に入れる:"]
    for p in others:
        how = "" if p.id in linked else f"（{TITLE_ONLY}）"
        lines.append(f"・{p.display_title}（{p.file_name}）{how}")
    notes = []
    lost = [p for p in others if p.translation is not None] if keep.translation is None else []
    if lost:
        notes.append(
            "注意: 残す論文には訳文がありません。ゴミ箱に入れる論文の訳文は、30 日後にゴミ箱と一緒に完全に削除されます。"
            "訳文のある論文を残すことをお勧めします。"
        )
    if len(linked) < len(others):
        notes.append(f"{TITLE_ONLY}の論文があります。同じ論文か、題名・年・雑誌名などを確かめてから統合してください。")
    notes.append(CONFIRM_NOTE)
    return "\n".join(lines), "\n\n".join(notes), bool(lost)


def failure_text(err: BaseException) -> str:
    """統合できなかったときの補足（何が起きたか）。"""
    if isinstance(err, (MergeError, SyncBusy)):
        return "何も変えていません。"
    if isinstance(err, MergeRollbackError):
        return "元に戻せなかった変更があります。残す論文のノート・書誌情報と、ゴミ箱を確かめてください。"
    return "残す論文は、統合の前の状態に戻しました。"


class DuplicatesDialog(QDialog):
    def __init__(self, library: Library, parent: QWidget | None = None, sync=None):
        super().__init__(parent)
        self.library = library
        self.sync = sync  # SyncController（統合の間、裏の同期を止める）
        self.setWindowTitle("重複の候補")
        self.resize(900, 520)
        self.groups: list[DuplicateGroup] = []
        self._keepers: list[QButtonGroup] = []

        lay = QVBoxLayout(self)
        lay.addWidget(
            label(
                "同じ DOI・arXiv ID、または同じ題名と年の論文です。グループごとに残す論文を選んで「統合…」を押すと、"
                "ほかの論文はゴミ箱に入ります。",
                "caption",
                wrap=True,
            )
        )
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(COLUMNS)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tree, 1)
        self.empty = label("重複の候補は見つかりませんでした。", wrap=True)
        lay.addWidget(self.empty)
        row = QHBoxLayout()
        row.addStretch(1)
        self.merge_btn = button("統合…", primary=True)
        self.merge_btn.clicked.connect(self.merge_current)
        close = button("閉じる")
        close.clicked.connect(self.reject)
        row.addWidget(self.merge_btn)
        row.addWidget(close)
        lay.addLayout(row)
        self.tree.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.reload()

    # -- 一覧 --------------------------------------------------------------------

    def reload(self) -> None:
        self.tree.clear()
        self._keepers = []
        self.groups = find_duplicate_groups(self.library)
        for n, group in enumerate(self.groups, 1):
            top = QTreeWidgetItem([group_label(n, group)])
            top.setData(0, Qt.ItemDataRole.UserRole, n - 1)
            self.tree.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)
            keepers = QButtonGroup(self.tree)
            for i, paper in enumerate(group.papers):
                child = QTreeWidgetItem(["", *self._columns(paper, group)])
                child.setData(0, Qt.ItemDataRole.UserRole, n - 1)
                child.setToolTip(1, plain_tooltip(f"{paper.display_title}\n{paper.file_name}"))
                top.addChild(child)
                radio = QRadioButton()
                radio.setAccessibleName(f"{paper.display_title} を残す")
                radio.setChecked(i == 0)  # 既定: 訳文がある → 注釈・ノートが多い → 追加が古い
                keepers.addButton(radio, paper.id)
                self.tree.setItemWidget(child, 0, radio)
            self._keepers.append(keepers)
            top.setExpanded(True)
        for col in range(2, len(COLUMNS)):
            self.tree.resizeColumnToContents(col)
        self.tree.setColumnWidth(0, self.tree.indentation() + 48)  # 字下げの分と、ラジオボタン
        self.tree.setVisible(bool(self.groups))
        self.empty.setVisible(not self.groups)
        if self.groups:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._update_buttons()

    def _columns(self, p: Paper, group: DuplicateGroup) -> list[str]:
        md = p.metadata
        ident = md.doi or (f"arXiv:{md.arxiv_id}" if md.arxiv_id else "")
        return [
            p.display_title,
            str(md.year) if md.year else "",
            ident,
            match_label(group, p),
            "あり" if p.translation is not None else "",
            str(n) if (n := len(self.library.annotations(p.id))) else "",
            "あり" if p.note.strip() else "",
            time.strftime("%Y-%m-%d", time.localtime(p.added_at)),
        ]

    def current_group(self) -> int | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        index = item.data(0, Qt.ItemDataRole.UserRole)
        return index if isinstance(index, int) and 0 <= index < len(self.groups) else None

    def keeper(self, index: int) -> Paper:
        chosen = self._keepers[index].checkedId()
        papers = self.groups[index].papers
        return next((p for p in papers if p.id == chosen), papers[0])

    def _update_buttons(self) -> None:
        self.merge_btn.setEnabled(self.current_group() is not None)

    # -- 統合 --------------------------------------------------------------------

    def merge_current(self) -> None:
        index = self.current_group()
        if index is None:
            return
        keep = self.keeper(index)
        others = [p for p in self.groups[index].papers if p.id != keep.id]
        if not self.confirm(keep, others):
            return
        try:
            # 裏の同期と重なると、統合の結果が上書きされうるので、統合の間は同期を止める（抜けたら同期する）
            with self.sync.paused() if self.sync is not None else nullcontext():
                merge_papers(self.library, keep.id, [p.id for p in others])
        except Exception as e:
            log.exception("merge failed")
            self.show_failure(e)
        self.reload()

    def show_failure(self, err: BaseException) -> None:
        if isinstance(err, SyncBusy):
            message = "同期の途中です。少し待ってから、もう一度お試しください。"
        else:
            message = str(err) or type(err).__name__
        box = QMessageBox(QMessageBox.Icon.Warning, "統合できませんでした", message, parent=self)
        box.setInformativeText(failure_text(err))
        plain_box(box).exec()

    def confirm_box(self, keep: Paper, others: list[Paper]) -> tuple[QMessageBox, object]:
        """確認の画面と「統合」のボタン。既定のボタンは「キャンセル」（Enter でそのままゴミ箱に入れない）。"""
        text, info, warn = confirm_texts(keep, others)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if warn else QMessageBox.Icon.Question)
        box.setWindowTitle("論文を統合")
        box.setText(text)
        box.setInformativeText(info)
        ok = box.addButton("統合", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        return plain_box(box), ok

    def confirm(self, keep: Paper, others: list[Paper]) -> bool:
        box, ok = self.confirm_box(keep, others)
        box.exec()
        return box.clickedButton() is ok


def show_duplicates(library: Library, parent: QWidget | None = None, sync=None) -> None:
    DuplicatesDialog(library, parent, sync).exec()
