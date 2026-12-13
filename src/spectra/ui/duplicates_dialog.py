"""重複の候補の一覧と統合のダイアログ（ライブラリ → 重複の候補を探す…）。"""

from __future__ import annotations

import logging
import time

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
from ..library.duplicates import DuplicateGroup, find_duplicate_groups, merge_papers
from .widgets import button, label, plain_box, plain_tooltip

log = logging.getLogger(__name__)

REASONS = {"doi": "同じ DOI", "arxiv": "同じ arXiv ID", "title": "同じ題名と年"}
COLUMNS = ["残す", "題名", "年", "DOI / arXiv ID", "訳文", "注釈", "ノート", "追加日"]
CONFIRM_NOTE = (
    "注釈は文としてノートに足され、訳文はゴミ箱に入る論文に残ります。\n"
    "ノート・コレクション・お気に入り・空の書誌情報は、残す論文に移します。ゴミ箱の論文は 30 日以内なら戻せます。"
)


class DuplicatesDialog(QDialog):
    def __init__(self, library: Library, parent: QWidget | None = None):
        super().__init__(parent)
        self.library = library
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
            reasons = "・".join(REASONS[r] for r in ("doi", "arxiv", "title") if r in group.reasons)
            top = QTreeWidgetItem([f"グループ {n}（{len(group.papers)} 本・{reasons}）"])
            top.setData(0, Qt.ItemDataRole.UserRole, n - 1)
            self.tree.addTopLevelItem(top)
            top.setFirstColumnSpanned(True)
            keepers = QButtonGroup(self.tree)
            for i, paper in enumerate(group.papers):
                child = QTreeWidgetItem(["", *self._columns(paper)])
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
        for col in (2, 3, 4, 5, 6, 7):
            self.tree.resizeColumnToContents(col)
        self.tree.setColumnWidth(0, self.tree.indentation() + 48)  # 字下げの分と、ラジオボタン
        self.tree.setVisible(bool(self.groups))
        self.empty.setVisible(not self.groups)
        if self.groups:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._update_buttons()

    def _columns(self, p: Paper) -> list[str]:
        md = p.metadata
        ident = md.doi or (f"arXiv:{md.arxiv_id}" if md.arxiv_id else "")
        return [
            p.display_title,
            str(md.year) if md.year else "",
            ident,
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
            merge_papers(self.library, keep.id, [p.id for p in others])
        except Exception as e:  # 足したものは戻してある（merge_papers の補償）
            log.exception("merge failed")
            box = QMessageBox(QMessageBox.Icon.Warning, "統合できませんでした", str(e) or type(e).__name__, parent=self)
            box.setInformativeText("残す論文は、統合の前の状態に戻しました。")
            plain_box(box).exec()
        self.reload()

    def confirm(self, keep: Paper, others: list[Paper]) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("論文を統合")
        lines = [f"残す: {keep.display_title}（{keep.file_name}）", "", "ゴミ箱に入れる:"]
        lines += [f"・{p.display_title}（{p.file_name}）" for p in others]
        box.setText("\n".join(lines))
        box.setInformativeText(CONFIRM_NOTE)
        ok = box.addButton("統合", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(ok)
        plain_box(box).exec()
        return box.clickedButton() is ok


def show_duplicates(library: Library, parent: QWidget | None = None) -> None:
    DuplicatesDialog(library, parent).exec()
