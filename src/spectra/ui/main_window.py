"""メインウィンドウ。

論文を集めて整理する「ライブラリ」と、1 本の論文を原文・訳文で読む「読書画面」の 2 画面で構成する。
読書画面は ツールバー（主操作）・プレビュー（主役）・右のパネル（論文の詳細・翻訳の設定・ノート）の 3 層。
翻訳はライブラリのどちらの画面からでもキューに入れられ、1 本ずつ順にバックグラウンドで進む。
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import pymupdf
from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QDesktopServices,
    QGuiApplication,
    QIcon,
    QIntValidator,
    QKeySequence,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__, update
from ..config import paths
from ..config.quota import QuotaBook
from ..config.secrets import SecretStore, key_chain
from ..config.settings import Settings
from ..core.annotate import apply_annotations
from ..core.export import build_output, finalize
from ..core.options import OutputMode
from ..core.pipeline import JobResult, Progress, TranslationJob, open_document
from ..errors import DocumentError, EncryptedDocumentError, SpectraError
from ..library import Library, LibraryError, Paper, Translation
from ..library.errors import PaperNotFound, RemoteMissing
from ..translate import registry
from ..translate.cache import TranslationCache
from ..translate.errors import (
    AuthenticationError,
    CancelledError,
    MissingKeyError,
    QuotaExceededError,
    reset_time_text,
)
from ..translate.service import PartialTranslationError
from . import icons, theme, worker
from .about import AboutDialog
from .annotation_popover import AnnotationPopover, UndoBar
from .bib_autoexport import BibAutoExporter
from .duplicates_dialog import show_duplicates
from .export_dialog import ExportDialog, suffix_for
from .fulltext_controller import FulltextController
from .inspector import Inspector
from .jobs import LookupQueue, TranslationNotice, TranslationQueue, TranslationRequest
from .library_model import (
    FAVORITE_SHORTCUT,
    TRASH_DAYS,
    favorite_action_text,
    translation_mark_action,
)
from .library_view import LibraryView
from .paper_detail import MetadataDialog
from .pdf_view import ANNOTATION_NAMES, ANNOTATION_RGB, ZOOM_PRESETS, FindBar, NavPane, PreviewPair
from .privacy import display_path
from .settings_dialog import SettingsDialog
from .side_panel import SidePanel
from .sync_controller import ERROR, SYNCING, UNAVAILABLE, SyncController
from .update_prompt import UpdateBanner, start_check
from .widgets import (
    Banner,
    SegmentedControl,
    button,
    label,
    plain_box,
    plain_tooltip,
    refresh_icon,
    tool_button,
)

log = logging.getLogger(__name__)

REPO_URL = "https://github.com/myuto2490/Spectra"
LIBRARY, READER = "library", "reader"
DOWNLOAD_STAGE = "download"  # 翻訳の前に原文を取得している（翻訳キューの進捗として送る）


def _mod(key: str) -> str:
    return f"⌘{key}" if theme.IS_MAC else f"Ctrl+{key}"


class MainWindow(QMainWindow):
    _annotationsEvent = Signal(int)  # 注釈が変わった論文の id（ライブラリの合図は別のスレッドからも来るので、GUI のスレッドに渡す）

    def __init__(
        self,
        settings: Settings | None = None,
        secrets: SecretStore | None = None,
        library: Library | None = None,
        sync_engine_factory=None,
        check_updates: bool | None = None,
    ):
        super().__init__()
        self.settings = settings or Settings.load()
        self.secrets = secrets or SecretStore()
        self.cache = TranslationCache(paths.translation_cache_file())
        self.library = library or Library()
        self._library_lost = False  # バックアップから戻した後に、ライブラリを開き直せなかった（終了する）
        self._quitting = False  # 終了の操作（Cmd+Q・メニューの「終了」・Dock の「終了」）を受けた
        self._finalized = False  # 終了の後始末（保存・同期の停止）を済ませた
        self.queue = TranslationQueue(self._run_translation, self)
        self.lookups = LookupQueue(self.library, self)
        self.sync = SyncController(self.settings, self.library, sync_engine_factory, self)
        self.fulltext = FulltextController(self.settings, self.library, self)
        self.bib_export = BibAutoExporter(self.settings, self.library, self)  # BibTeX の自動書き出し（ui/bib_autoexport.py）
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(QSize(980, 640))
        self.setAcceptDrops(True)
        self.setUnifiedTitleAndToolBarOnMac(True)

        self.screen_mode = LIBRARY
        # 読書画面で開いている論文
        self.paper: Paper | None = None
        self.source_bytes: bytes | None = None
        self.original_doc: pymupdf.Document | None = None
        self.translated_doc: pymupdf.Document | None = None
        self.translated_pdf: bytes | None = None  # 翻訳のみの版（ページ構成は原文と同じ）
        self.translated_range: tuple[int, int | None] = (0, None)  # 翻訳したページの範囲
        self.result: JobResult | None = None  # この画面で翻訳した直後の結果
        self.result_stale = False
        self._estimate_gen = 0
        self._status_message = ""
        self._banner_callback: Callable[[], None] | None = None
        self._job_ids: set[int] = set()

        # 更新の確認（GitHub への問い合わせ）。テストでは環境変数で止める
        self._check_updates = check_updates if check_updates is not None else not os.environ.get("SPECTRA_NO_UPDATE_CHECK")
        self._update_info: update.UpdateInfo | None = None
        self.annotations: list = []  # 読書画面で開いている論文の注釈
        self._popover: AnnotationPopover | None = None
        self._tool_kind = "highlight"  # マーカーの道具の種類（highlight / underline / note）
        self._tool_color = "yellow"
        self._startup_done = False
        self._build_ui()
        self._build_actions()
        self._restore_window()
        self._estimate_timer = QTimer(self, singleShot=True, interval=350, timeout=self._start_estimate)
        self.queue.changed.connect(self._on_queue_changed)
        self.queue.progress.connect(self._on_job_progress)
        self._annotationsEvent.connect(self._on_annotations_changed)
        self._unlisten = self.library.add_listener(self._on_library_event)
        self.queue.notice.connect(self._on_translation_notice)
        self.queue.finished.connect(self._on_job_done)
        self.queue.failed.connect(self._on_job_failed)
        self.lookups.updated.connect(self._on_lookup_updated)
        self.lookups.changed.connect(self._on_lookups_changed)
        self.sync.stateChanged.connect(self._refresh_sync_status)
        self.sync.remoteChanged.connect(self._on_remote_changes)
        self.sync.downloadChanged.connect(self._on_download_changed)
        self.sync.downloadFinished.connect(self._on_download_finished)
        self.sync.downloadFailed.connect(self._on_download_failed)
        self.sync.synced.connect(self._on_synced)
        # 同期は合図を出さずにライブラリを変えるので、同期・取得の後にも本文の索引の差分を取る
        self.sync.synced.connect(lambda _r: self.fulltext.schedule())
        self.sync.synced.connect(self.bib_export.schedule)
        self.bib_export.failed.connect(self._set_status)
        self.fulltext.resultsReady.connect(self._on_fulltext_results)
        self.fulltext.progressChanged.connect(self._refresh_index_status)
        self.library_view.indexCancelRequested.connect(self.fulltext.cancel)
        self.sync.downloadFinished.connect(lambda _pid, _purpose: self.fulltext.schedule())
        self._sync_clock = QTimer(self, interval=30_000, timeout=self._refresh_sync_status)  # 「2 分前」を更新する
        self._sync_clock.start()
        # アプリが前面に来たときにも同期する（ほかのパソコンで変えた内容をすぐ反映するため）
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(
                lambda st: st == Qt.ApplicationState.ApplicationActive and self.sync.sync_now()
            )
        self._first_sync_count: int | None = None  # 接続した直後の論文の数（初回の同期の知らせに使う）
        self.library_view.reload()
        self._refresh_sync_status()
        # 30 日を過ぎたゴミ箱の論文を完全に削除する（同期の有無に関係なく）
        worker.start(lambda _r, _c: self.library.purge_expired(), lambda n: n and self.library_view.reload(), lambda e: log.warning("purge failed: %s", e))
        self.refresh_engine_status()
        self._update_state()
        # 前回、照会が終わる前に閉じた論文の続き
        if self.settings.metadata_lookup:
            pending = [p.id for p in self.library.papers() if p.meta_status == "pending"]
            if pending:
                self.lookups.enqueue(pending)

    # ======================================================================
    # 画面構成
    # ======================================================================

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Window")
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.library_view = LibraryView(self.library, self.settings)
        v.addWidget(self._build_toolbar())

        undo_wrap = QWidget()
        ml = QVBoxLayout(undo_wrap)
        ml.setContentsMargins(16, 12, 16, 0)
        self.undo_bar = UndoBar(self.library)
        self.undo_bar.undone.connect(lambda _a: self._on_annotation_restored())
        self.undo_bar.undone.connect(lambda _a: undo_wrap.hide())
        self.undo_bar.expired.connect(undo_wrap.hide)
        ml.addWidget(self.undo_bar)
        self.undo_wrap = undo_wrap
        undo_wrap.hide()
        v.addWidget(undo_wrap)

        update_wrap = QWidget()
        ul = QVBoxLayout(update_wrap)
        ul.setContentsMargins(16, 12, 16, 0)
        self.update_banner = UpdateBanner()
        self.update_banner.dismissed.connect(self._on_update_later)
        self.update_banner.skipRequested.connect(self._on_update_skip)
        ul.addWidget(self.update_banner)
        self.update_wrap = update_wrap
        update_wrap.hide()
        v.addWidget(update_wrap)

        banner_wrap = QWidget()
        bl = QVBoxLayout(banner_wrap)
        bl.setContentsMargins(16, 12, 16, 0)
        self.banner = Banner()
        self.banner.action.connect(self._on_banner_action)
        bl.addWidget(self.banner)
        self.banner_wrap = banner_wrap
        banner_wrap.hide()
        self.banner.closed.connect(banner_wrap.hide)
        v.addWidget(banner_wrap)

        self.stack = QStackedWidget()
        self.library_view.openRequested.connect(self.open_paper)
        self.library_view.addRequested.connect(self.open_dialog)
        self.library_view.settingsRequested.connect(lambda: self.show_settings("engines"))
        self.library_view.selectionChanged.connect(self._refresh_detail)
        self.library_view.searchReset.connect(lambda: self.search.clear())
        self.library_view.table.customContextMenuRequested.connect(self._table_menu)
        d = self.library_view.detail
        d.readRequested.connect(self.open_paper)
        d.translateRequested.connect(self.translate_papers)
        d.markRequested.connect(self._toggle_translation_mark)
        d.cancelRequested.connect(self.queue.remove)
        d.editRequested.connect(self.edit_metadata)
        d.retryLookupRequested.connect(lambda pid: self._lookup([pid]))
        d.enableLookupRequested.connect(self.enable_lookup)
        d.removeRequested.connect(self.remove_papers)
        d.copyBibtexRequested.connect(self.copy_bibtex)
        d.restoreRequested.connect(self.restore_papers)
        d.purgeRequested.connect(self.purge_papers)
        d.cancelDownloadRequested.connect(self.sync.cancel_download)
        d.retryDownloadRequested.connect(lambda pid: self.sync.download(pid, "open"))
        self.library_view.syncSetupRequested.connect(lambda: self.show_settings("sync"))
        self.library_view.syncStatusClicked.connect(self.show_sync_popover)
        self.library_view.emptyTrashRequested.connect(self.empty_trash)
        self.stack.addWidget(self.library_view)

        reader = QWidget()
        rl = QHBoxLayout(reader)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.nav_pane = NavPane()
        self.nav_pane.hide()
        rl.addWidget(self.nav_pane)
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.find_bar = FindBar()
        cl.addWidget(self.find_bar)
        self.preview = PreviewPair()
        for view in (self.preview.original, self.preview.translated):
            view.pageChanged.connect(lambda _i, _n, v=view: v is self.preview.active_view() and self._refresh_page_indicator())
            view.zoomChanged.connect(self._on_zoom_changed)
        self.preview.linkRequested.connect(self._open_pdf_link)
        self.preview.findRequested.connect(lambda text: self.show_find_bar(text))
        self.preview.annotationRequested.connect(self._on_annotation_requested)
        self.preview.annotationClicked.connect(self._on_annotation_clicked)
        self.preview.annotationDeleteRequested.connect(self._delete_annotation)
        self.preview.notePlaced.connect(self._on_note_placed)
        self.preview.originalRequested.connect(self._on_original_requested)
        self.preview.toolCancelled.connect(lambda: self.marker_btn.setChecked(False))
        self.preview.colorPicked.connect(self._set_tool_color)
        self.preview.add_context_provider(self._annotation_menu_items)
        self.preview.searchChanged.connect(self.find_bar.set_count)
        self.find_bar.queryChanged.connect(self.preview.search)
        self.find_bar.nextRequested.connect(self.preview.find_next)
        self.find_bar.previousRequested.connect(self.preview.find_previous)
        self.find_bar.closed.connect(self._on_find_closed)
        self.nav_pane.pageActivated.connect(self.preview.go_to_page)
        cl.addWidget(self.preview, 1)
        rl.addWidget(center, 1)
        self.inspector = Inspector(self.settings)
        self.inspector.settingsChanged.connect(self._on_settings_changed)
        self.inspector.openSettings.connect(self.show_settings)
        # 右のパネル: 読書画面でも「論文の詳細・AI 翻訳の詳細（今のインスペクタ）・ノート」の 3 つのタブ
        self.side_panel = SidePanel(self.library, self.settings, "reader")
        self.side_panel.set_translation_widget(self.inspector)
        self.side_panel.readRequested.connect(lambda _id: self.preview.active_view().setFocus())
        self.side_panel.editRequested.connect(self.edit_metadata)
        self.side_panel.copyBibtexRequested.connect(self.copy_bibtex)
        self.side_panel.retryLookupRequested.connect(lambda pid: self._lookup([pid]))
        self.side_panel.enableLookupRequested.connect(self.enable_lookup)
        self.side_panel.noteChanged.connect(self._on_reader_note_saved)
        self.side_panel.annotationActivated.connect(self._go_to_annotation)
        self.library_view.side_panel.annotationActivated.connect(self._open_annotation_from_library)
        rl.addWidget(self.side_panel)
        self.content = reader
        self.stack.addWidget(reader)
        v.addWidget(self.stack, 1)

        self.footer = self._build_footer()
        v.addWidget(self.footer)
        self.setCentralWidget(root)

    def _build_toolbar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("Toolbar")
        bar.setFixedHeight(60)
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 10, 16, 10)
        h.setSpacing(8)

        # ライブラリ
        self.sidebar_btn = tool_button("sidebar_left", f"サイドバーを表示/隠す（⌥{_mod('S')}）" if theme.IS_MAC else "サイドバーを表示/隠す（Ctrl+Alt+S）", checkable=True)
        self.sidebar_btn.setChecked(True)
        self.sidebar_btn.toggled.connect(lambda on: self.library_view.side.setVisible(on))
        h.addWidget(self.sidebar_btn)
        self.search = QLineEdit()
        self.search.setObjectName("Search")
        self.search.setPlaceholderText(self._search_placeholder())
        self.search.setAccessibleName("ライブラリを検索")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(440)
        self.search.setMinimumWidth(240)
        self._search_icon = self.search.addAction(
            icons.icon("search", theme.current().secondary, 16), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.textChanged.connect(self.library_view.set_search)
        self.search.textChanged.connect(lambda t: self.fulltext.query(t))
        # Esc（検索を消す）を押せるかは検索語の有無で決まるので、打つたびに状態を更新する
        self.search.textChanged.connect(lambda _t: self._update_state())
        h.addWidget(self.search, 1)

        # 読書画面
        self.back_btn = tool_button("back", f"ライブラリに戻る（{_mod('[')}）")
        self.back_btn.clicked.connect(self.show_library)
        h.addWidget(self.back_btn)
        self.nav_btn = tool_button("pages", f"ページの一覧と目次を表示/隠す（{_mod('Alt+T') if not theme.IS_MAC else '⌥⌘T'}）", checkable=True)
        self.nav_btn.toggled.connect(lambda on: self.nav_pane.setVisible(on and self.screen_mode == READER))
        h.addWidget(self.nav_btn)
        self.find_btn = tool_button("search", f"PDF 内を検索（{_mod('F')}）", checkable=True)
        self.find_btn.clicked.connect(self._toggle_find_bar)
        h.addWidget(self.find_btn)
        self._build_marker_tool(h)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.doc_title = label("", "headline")
        self.doc_subtitle = label("", "caption")
        titles.addWidget(self.doc_title)
        titles.addWidget(self.doc_subtitle)
        h.addSpacing(4)
        h.addLayout(titles, 1)
        h.addStretch(0)

        self.view_mode = SegmentedControl([("original", "原文"), ("both", "対訳"), ("translated", "翻訳")])
        self.view_mode.setAccessibleName("表示")
        h.addWidget(self.view_mode)
        h.addSpacing(8)

        self.secondary_btn = button("")
        self.secondary_btn.clicked.connect(self._on_secondary)
        h.addWidget(self.secondary_btn)
        self.primary_btn = button("翻訳", primary=True)
        self.primary_btn.setMinimumWidth(112)
        self.primary_btn.clicked.connect(self._on_primary)
        h.addWidget(self.primary_btn)
        self.add_btn = button("＋ 論文を追加", primary=True)
        self.add_btn.setToolTip(f"PDF をライブラリに追加（{_mod('O')}）")
        self.add_btn.clicked.connect(self.open_dialog)
        h.addWidget(self.add_btn)
        h.addSpacing(4)
        self.settings_btn = tool_button("gear", "設定")
        self.settings_btn.clicked.connect(lambda: self.show_settings())
        h.addWidget(self.settings_btn)
        self.inspector_btn = tool_button("sidebar", "右のパネルを表示/隠す", checkable=True)
        self.inspector_btn.setChecked(True)
        self.inspector_btn.toggled.connect(lambda on: self.side_panel.setVisible(on))
        h.addWidget(self.inspector_btn)
        self._library_widgets = [self.sidebar_btn, self.search, self.add_btn]
        self._reader_widgets = [self.back_btn, self.nav_btn, self.find_btn, self.marker_btn, self.marker_menu_btn, self.doc_title, self.doc_subtitle, self.view_mode, self.inspector_btn]
        return bar

    def _build_marker_tool(self, h: QHBoxLayout) -> None:
        """ツールバーのマーカーの道具: 押している間は、文字を選ぶとすぐ付ける（付箋はクリックした位置に置く）。▾ で種類と色。"""
        keys = "Ctrl+Alt+H" if not theme.IS_MAC else "⌃⌘H"
        self.marker_btn = tool_button("highlighter", f"マーカーの道具（押している間、選んだ文字にすぐ付ける。選んだ文字に 1 つ付けるのは {keys}）", checkable=True)
        menu = QMenu(self)
        self._kind_group = QActionGroup(self)
        self._kind_actions: dict[str, QAction] = {}
        for kind, text in (("highlight", "マーカー"), ("underline", "下線"), ("note", "付箋（クリックした位置に置く）")):
            a = menu.addAction(text)
            a.setCheckable(True)
            a.setChecked(kind == self._tool_kind)
            self._kind_group.addAction(a)
            a.triggered.connect(lambda _c=False, k=kind: self._set_tool_kind(k))
            self._kind_actions[kind] = a
        menu.addSeparator()
        self._color_group = QActionGroup(self)
        self._color_actions: dict[str, QAction] = {}
        for name, (r, g, b) in ANNOTATION_RGB.items():
            pm = QPixmap(14, 14)
            pm.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pm)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(r, g, b))
            painter.setPen(QColor(0, 0, 0, 70))
            painter.drawEllipse(1, 1, 12, 12)
            painter.end()
            a = menu.addAction(QIcon(pm), ANNOTATION_NAMES[name])
            a.setCheckable(True)
            a.setChecked(name == self._tool_color)
            self._color_group.addAction(a)
            a.triggered.connect(lambda _c=False, n=name: self._set_tool_color(n))
            self._color_actions[name] = a
        self.marker_btn.toggled.connect(self._on_marker_tool_toggled)
        h.addWidget(self.marker_btn)
        # 種類と色を選ぶメニュー（道具のボタンを押す操作とは別のボタンにする）
        self.marker_menu_btn = tool_button("chevron", "マーカーの種類と色")
        self.marker_menu_btn.setIconSize(QSize(12, 12))
        self.marker_menu_btn.setFixedWidth(20)
        self.marker_menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.marker_menu_btn.setMenu(menu)
        h.addWidget(self.marker_menu_btn)

    def _on_marker_tool_toggled(self, on: bool) -> None:
        self.preview.set_tool(self._tool_kind if on else "")
        if on:
            self.preview.original.setFocus()

    def _set_tool_kind(self, kind: str) -> None:
        self._tool_kind = kind
        self._kind_actions[kind].setChecked(True)
        if self.marker_btn.isChecked():
            self.preview.set_tool(kind)

    def _set_tool_color(self, color: str) -> None:
        if color not in ANNOTATION_RGB:
            return
        self._tool_color = color
        self._color_actions[color].setChecked(True)
        self.preview.set_current_color(color)

    def _build_footer(self) -> QWidget:
        outer = QWidget()
        outer.setObjectName("Footer")
        ol = QVBoxLayout(outer)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(0)
        bar = QWidget()  # 1 行目: 進み具合・ページ・ズーム
        bar.setFixedHeight(36)
        ol.addWidget(bar)
        # 2 行目: 翻訳の途中の出来事（キーの自動切り替えなど）。ないときは出さない
        self._translation_notice = ""
        self.notice_label = label("", "caption")
        self.notice_label.setContentsMargins(14, 0, 10, 6)
        self.notice_label.setAccessibleName("翻訳の途中のお知らせ")
        self.notice_label.hide()
        ol.addWidget(self.notice_label)
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 4, 10, 4)
        h.setSpacing(8)
        self.status = label("", "caption")
        h.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFixedWidth(220)
        self.progress.setAccessibleName("翻訳の進捗")
        self.progress.hide()
        h.addWidget(self.progress)
        self.queue_cancel_btn = button("すべて中止")
        self.queue_cancel_btn.clicked.connect(self.cancel_all_translations)
        self.queue_cancel_btn.hide()
        h.addWidget(self.queue_cancel_btn)
        h.addStretch(1)
        # ページ n/N（番号を入れて Enter で移動）
        self.page_prev_btn = tool_button("back", "前のページ")
        self.page_prev_btn.clicked.connect(lambda: self.preview.previous_page())
        self.page_edit = QLineEdit()
        self.page_edit.setObjectName("PageEdit")
        self.page_edit.setValidator(QIntValidator(1, 99999, self))
        self.page_edit.setFixedWidth(48)
        self.page_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_edit.setAccessibleName("ページ番号（入力して Enter で移動）")
        self.page_edit.setToolTip(f"ページ番号を入れて Enter（{_mod('J')}）")
        self.page_edit.returnPressed.connect(self._go_to_typed_page)
        self.page_total = label("", "caption")
        self.page_next_btn = tool_button("forward", "次のページ")
        self.page_next_btn.clicked.connect(lambda: self.preview.next_page())
        # ズーム（倍率の一覧・幅に合わせる・ページ全体に合わせる）
        self.zoom_out_btn = tool_button("zoom_out", "縮小")
        self.zoom_out_btn.clicked.connect(lambda: self._zoom_by(1 / 1.2))
        self.zoom_btn = QToolButton()
        self.zoom_btn.setObjectName("ZoomButton")
        self.zoom_btn.setText("100%")
        self.zoom_btn.setToolTip("倍率を選ぶ")
        self.zoom_btn.setAccessibleName("倍率")
        self.zoom_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.zoom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_btn.setFixedWidth(64)
        self.zoom_menu = QMenu(self.zoom_btn)
        self.zoom_menu.addAction("幅に合わせる", lambda: self.preview.fit_width())
        self.zoom_menu.addAction("ページ全体に合わせる", lambda: self.preview.fit_page())
        self.zoom_menu.addSeparator()
        for z in ZOOM_PRESETS:
            self.zoom_menu.addAction(f"{round(z * 100)}%", lambda z=z: self.preview.set_zoom(z))
        self.zoom_btn.setMenu(self.zoom_menu)
        self.zoom_in_btn = tool_button("zoom_in", "拡大")
        self.zoom_in_btn.clicked.connect(lambda: self._zoom_by(1.2))
        self.fit_btn = tool_button("fit", "幅に合わせる")
        self.fit_btn.clicked.connect(self.preview.fit_width)
        self.fit_page_btn = tool_button("fit_page", "ページ全体に合わせる")
        self.fit_page_btn.clicked.connect(self.preview.fit_page)
        self._zoom_widgets = [
            self.page_prev_btn,
            self.page_edit,
            self.page_total,
            self.page_next_btn,
            self.zoom_out_btn,
            self.zoom_btn,
            self.zoom_in_btn,
            self.fit_btn,
            self.fit_page_btn,
        ]
        for i, w in enumerate(self._zoom_widgets):
            if i == 4:
                h.addSpacing(8)
            h.addWidget(w)
        return outer

    def _build_actions(self) -> None:
        mod = "Ctrl"
        mb = self.menuBar()

        def act(text, slot, shortcut=None, role=None) -> QAction:
            a = QAction(text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            if role is not None:
                a.setMenuRole(role)
            self.addAction(a)
            return a

        file_menu = mb.addMenu("ファイル")
        self.act_open = act("論文を追加…", self.open_dialog, QKeySequence.StandardKey.Open)
        self.act_save = act("PDF出力…", self.save_dialog, QKeySequence.StandardKey.Save)
        self.act_close = act("ライブラリに戻る", self.close_document, QKeySequence.StandardKey.Close)
        file_menu.addActions([self.act_open, self.act_save])
        file_menu.addSeparator()
        file_menu.addAction(self.act_close)
        file_menu.addSeparator()
        file_menu.addAction(act("設定…", lambda: self.show_settings(), QKeySequence.StandardKey.Preferences, QAction.MenuRole.PreferencesRole))
        file_menu.addAction(act("終了", self.quit_app, QKeySequence.StandardKey.Quit, QAction.MenuRole.QuitRole))

        lib = mb.addMenu("ライブラリ")
        self.act_find = act("検索", self.focus_search, QKeySequence.StandardKey.Find)
        self.act_open_paper = act("開く", self._open_selected)
        self.act_favorite = act(favorite_action_text(False), lambda: self.library_view.toggle_favorite(), FAVORITE_SHORTCUT)
        self.act_edit = act("書誌情報を編集…", self._edit_selected, f"{mod}+I")
        self.act_lookup = act("書誌情報を取得し直す", lambda: self._lookup(self.library_view.selected_ids(), ask=True))
        self.act_bibtex = act("BibTeX をコピー", lambda: self.copy_bibtex(self.library_view.selected_ids()), f"{mod}+Shift+C")
        self.act_bibtex_file = act("書誌情報を書き出す（.bib / .ris）…", lambda: self.export_bibtex(), f"{mod}+Shift+E")
        self.act_new_collection = act("新しいコレクション…", self.library_view.create_collection, f"{mod}+Shift+N")
        self.act_duplicates = act("重複の候補を探す…", lambda: show_duplicates(self.library, self, self.sync))
        # 削除のショートカットは検索欄の文字の削除と重ならないよう、一覧にフォーカスがあるときだけ効かせる
        self.act_remove = QAction("ライブラリから削除…", self)
        self.act_remove.setShortcuts([QKeySequence(f"{mod}+Backspace"), QKeySequence(QKeySequence.StandardKey.Delete)])
        self.act_remove.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.act_remove.triggered.connect(lambda: self.remove_papers(self.library_view.selected_ids()))
        self.library_view.table.addAction(self.act_remove)
        lib.addActions([self.act_find, self.act_open_paper])
        lib.addSeparator()
        lib.addActions([self.act_favorite, self.act_edit, self.act_lookup, self.act_bibtex, self.act_bibtex_file])
        lib.addSeparator()
        lib.addAction(self.act_new_collection)
        lib.addSeparator()
        lib.addActions([self.act_duplicates, self.act_remove])

        tr = mb.addMenu("翻訳")
        self.act_translate = act("翻訳を開始", self.start_translation, f"{mod}+Return")
        self.act_cancel = act("キャンセル", self.cancel_translation, "Escape")
        self.act_cancel_all = act("すべての翻訳を中止", self.cancel_all_translations)
        tr.addActions([self.act_translate, self.act_cancel, self.act_cancel_all])

        view = mb.addMenu("表示")
        self.act_library = act("ライブラリ", self.show_library, f"{mod}+[")
        view.addAction(self.act_library)
        view.addAction(act("サイドバー", self.sidebar_btn.toggle, f"{mod}+Alt+S"))
        view.addSeparator()
        self._view_actions = []
        for key, text, sc in (("original", "原文", f"{mod}+1"), ("both", "対訳", f"{mod}+2"), ("translated", "翻訳", f"{mod}+3")):
            a = act(text, lambda _c=False, k=key: self.view_mode.set_current(k), sc)
            self._view_actions.append(a)
            view.addAction(a)
        view.addSeparator()
        self._zoom_actions = [
            act("拡大", lambda: self._zoom_by(1.2), QKeySequence.StandardKey.ZoomIn),
            act("縮小", lambda: self._zoom_by(1 / 1.2), QKeySequence.StandardKey.ZoomOut),
            act("幅に合わせる", self.preview.fit_width, f"{mod}+0"),
            act("ページ全体に合わせる", self.preview.fit_page, f"{mod}+9"),
        ]
        view.addActions(self._zoom_actions)
        view.addSeparator()
        self._page_actions = [
            act("次のページ", lambda: self.preview.next_page(), f"{mod}+Down"),
            act("前のページ", lambda: self.preview.previous_page(), f"{mod}+Up"),
            act("ページを指定…", self._focus_page_edit, f"{mod}+J"),
            act("次の一致", lambda: self.preview.find_next(), f"{mod}+G"),
            act("前の一致", lambda: self.preview.find_previous(), f"{mod}+Shift+G"),
            act("ページの一覧と目次", self.nav_btn.toggle, f"{mod}+Alt+T"),
        ]
        view.addActions(self._page_actions)
        view.addSeparator()
        self.act_inspector = act("右のパネル", self.inspector_btn.toggle, f"{mod}+Alt+I")
        view.addAction(self.act_inspector)

        ann = mb.addMenu("注釈")
        hk, nk = ("Meta+Ctrl+H", "Meta+Ctrl+N") if theme.IS_MAC else ("Ctrl+Alt+H", "Ctrl+Alt+N")
        self._annotation_actions = [
            act("選んだ文字にマーカーを付ける", lambda: self._annotate_selection("highlight"), hk),
            act("選んだ文字にコメントを付ける", lambda: self._annotate_selection("highlight", True), nk),
            act("選んだ文字に下線を引く", lambda: self._annotate_selection("underline"), "Meta+Ctrl+U" if theme.IS_MAC else "Ctrl+Alt+U"),
            act("マーカーの道具", self.marker_btn.toggle),
        ]
        ann.addActions(self._annotation_actions)

        help_menu = mb.addMenu("ヘルプ")
        help_menu.addAction(act(f"{APP_NAME} について", self.show_about, role=QAction.MenuRole.AboutRole))
        help_menu.addAction(act("使い方（GitHub）", lambda: QDesktopServices.openUrl(QUrl(f"{REPO_URL}#readme"))))
        help_menu.addAction(act("問題を報告…", lambda: QDesktopServices.openUrl(QUrl(f"{REPO_URL}/issues/new/choose"))))

        self.view_mode.changed.connect(self.preview.set_mode)
        self.view_mode.changed.connect(lambda _k: QTimer.singleShot(0, self._refresh_page_indicator))

    # ======================================================================
    # 状態の反映
    # ======================================================================

    def _busy(self) -> bool:
        """翻訳キューが動いているか（待っている論文を含む）。"""
        return self.queue.is_active()

    def _paper_job(self) -> str | None:
        return self.queue.state(self.paper.id) if self.paper is not None else None

    def _update_state(self) -> None:
        reader = self.screen_mode == READER and self.original_doc is not None
        # 論文が 1 本もなくてもライブラリ画面を出す（空の状態は一覧の中で案内する）
        self.stack.setCurrentWidget(self.content if reader else self.library_view)
        for w in self._library_widgets:
            w.setVisible(not reader)
        for w in self._reader_widgets:
            w.setVisible(reader)
        self.primary_btn.setVisible(reader)
        self.side_panel.setVisible(reader and self.inspector_btn.isChecked())
        self.nav_pane.setVisible(reader and self.nav_btn.isChecked())
        self.update_wrap.setVisible(not reader and self._update_info is not None)

        job = self._paper_job() if reader else None
        has_result = reader and self.translated_pdf is not None and not self.result_stale
        self.view_mode.set_enabled("both", self.translated_doc is not None)
        self.view_mode.set_enabled("translated", self.translated_doc is not None)
        self.inspector.set_busy(job is not None)
        selected = self.library_view.selected_ids() if not reader else []
        self.act_close.setEnabled(reader)
        self.act_library.setEnabled(reader)
        self.act_save.setEnabled(has_result)
        self.act_translate.setEnabled((reader and job is None) or bool(selected))
        self.act_cancel.setEnabled(job is not None or (not reader and bool(self.search.text())))
        self.act_cancel_all.setEnabled(self._busy())
        self.act_find.setEnabled(True)  # ライブラリでは一覧の検索、読書画面では PDF 内の検索
        for a in (self.act_open_paper, self.act_favorite, self.act_edit, self.act_lookup, self.act_bibtex, self.act_remove):
            a.setEnabled(bool(selected))
        self.act_open_paper.setEnabled(len(selected) == 1)
        selected_papers = [p for p in (self.library_view.model.paper(i) for i in selected) if p is not None]
        self.act_favorite.setText(favorite_action_text(bool(selected_papers) and all(p.favorite for p in selected_papers)))
        self.act_edit.setEnabled(len(selected) == 1)
        self.act_new_collection.setEnabled(not reader)
        for a in (*self._view_actions, *self._zoom_actions, *self._page_actions, *self._annotation_actions, self.act_inspector):
            a.setEnabled(reader)
        for w in self._zoom_widgets:
            w.setVisible(reader)

        if job == "running":
            self.primary_btn.setText("翻訳中…")
            self.primary_btn.setEnabled(False)
            self.secondary_btn.setText("キャンセル")
            self.secondary_btn.setEnabled(not self.queue.is_cancelling())
            self.secondary_btn.setVisible(True)
        elif job == "queued":
            self.primary_btn.setText("待機中…")
            self.primary_btn.setEnabled(False)
            self.secondary_btn.setText("キャンセル")
            self.secondary_btn.setEnabled(True)
            self.secondary_btn.setVisible(True)
        elif has_result:
            self.primary_btn.setText("PDF出力")
            self.primary_btn.setEnabled(True)
            self.secondary_btn.setText("再翻訳")
            self.secondary_btn.setEnabled(True)
            self.secondary_btn.setVisible(True)
        else:
            self.primary_btn.setText("翻訳")
            self.primary_btn.setEnabled(reader)
            self.secondary_btn.setVisible(False)

        if reader and self.paper is not None:
            self.doc_title.setText(_elide(self.paper.display_title, 80))
            self.doc_title.setToolTip(plain_tooltip(self.paper.display_title))
            sub = [s for s in (self.paper.authors_short, f"{self.original_doc.page_count} ページ") if s]
            self.doc_subtitle.setText(" · ".join(sub))
            self.setWindowTitle(f"{self.paper.display_title} — {APP_NAME}")
        else:
            self.doc_title.setText("")
            self.doc_subtitle.setText("")
            self.setWindowTitle(APP_NAME)
        self._refresh_footer()

    def _refresh_footer(self) -> None:
        reader = self.screen_mode == READER and self.original_doc is not None
        current = self.queue.current()
        p = self.queue.last_progress
        waiting = len(self.queue.pending())
        text = ""
        show_progress = False
        if current is not None:
            show_progress = True
            pct = f"（{p.done * 100 // p.total}%）" if isinstance(p, Progress) and p.stage.value == "translate" and p.total else ""
            if self.queue.is_cancelling():
                text = "キャンセルしています…"
            elif p == DOWNLOAD_STAGE:
                text = "ダウンロードしています…"
            elif reader and self.paper is not None and current.paper_id == self.paper.id:
                text = f"{p.label}…{pct}" if isinstance(p, Progress) else "準備しています…"
            else:
                text = f"「{_elide(current.title, 36)}」を翻訳しています…{pct}"
            if waiting:
                text += f" · 残り {waiting} 件"
            if isinstance(p, Progress):
                self.progress.setValue(int(p.fraction * 1000))
            else:
                self.progress.setValue(0)
        elif self.lookups.is_active() and not reader:
            text = "書誌情報を取得しています…"
        downloads = self.sync.active_downloads()
        if downloads:
            # 翻訳と取得が同時に動くときは 1 行にまとめる
            text = f"{text}（ほかに {downloads} 件をダウンロード中）" if text else f"{downloads} 件のファイルを取得しています…"
        if not text:
            text = self._status_message
        self.status.setText(text)
        if current is None:  # 翻訳が終わったら、途中のお知らせは下げる（結果は帯と、訳文の警告に残る）
            self._translation_notice = ""
        self.notice_label.setText(self._translation_notice)
        self.notice_label.setVisible(bool(self._translation_notice))
        self.progress.setVisible(show_progress)
        self.queue_cancel_btn.setVisible(not reader and current is not None)
        self.footer.setVisible(reader or bool(text))

    def refresh_engine_status(self) -> None:
        engine = self.settings.engine
        info = registry.ENGINES.get(engine)
        has_key = (not info.needs_key) if info else False
        if info and info.needs_key:
            has_key = self.secrets.has(engine)
        self.inspector.set_engine_status(has_key)
        self.library_view.set_engine_notice("" if has_key else f"翻訳には {info.name if info else engine} の API キー（無料）が必要です")

    def _set_status(self, text: str) -> None:
        self._status_message = text
        self._refresh_footer()

    # ======================================================================
    # ライブラリへの追加
    # ======================================================================

    def open_dialog(self) -> None:
        start = self.settings.last_open_dir or str(Path.home())
        files, _ = QFileDialog.getOpenFileNames(self, "論文を追加", start, "PDF (*.pdf)")
        if files:
            self.add_files([Path(f) for f in files])

    def open_file(self, path: Path) -> bool:
        """PDF をライブラリに追加して（既にあればそれを）読書画面で開く。"""
        papers = self.add_files([path], open_single=True)
        return bool(papers)

    def add_files(self, files: list[Path], open_single: bool = True) -> list[Paper]:
        """PDF（フォルダなら中の PDF すべて）をライブラリに追加する。1 本だけなら読書画面で開く。"""
        pdfs = _collect_pdfs(files)
        if not pdfs:
            self._alert("PDF が見つかりませんでした", "PDF ファイル、または PDF の入ったフォルダを選んでください。")
            return []
        added: list[Paper] = []
        existing: list[Paper] = []
        errors: list[tuple[str, str]] = []  # (ファイル名, 追加できなかった理由)
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for i, path in enumerate(pdfs):
                if len(pdfs) > 1:
                    self._set_status(f"ライブラリに追加しています…（{i + 1}/{len(pdfs)}）")
                    QApplication.processEvents()
                try:
                    paper, existed = self.library.add(path)
                except SpectraError as e:
                    if len(pdfs) == 1:
                        QGuiApplication.restoreOverrideCursor()
                        title, _, rest = e.user_message().partition("\n")
                        self._alert(title, rest)
                        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                    errors.append((path.name, _add_failure_reason(e)))
                    continue
                except OSError as e:
                    if len(pdfs) == 1:
                        QGuiApplication.restoreOverrideCursor()
                        self._alert("ファイルを読み込めませんでした", str(e))
                        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                    errors.append((path.name, _add_failure_reason(e)))
                    continue
                except Exception as e:  # noqa: BLE001 - 1 つのファイルの想定外の失敗で、残りの追加を止めない
                    log.exception("could not add a PDF")
                    if len(pdfs) == 1:
                        QGuiApplication.restoreOverrideCursor()
                        self._alert("PDF を追加できませんでした", f"{type(e).__name__}: {e}\n\n詳しい内容をログに記録しました。", log_button=True)
                        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                    errors.append((path.name, _add_failure_reason(e)))
                    continue
                (existing if existed else added).append(paper)
        finally:
            QGuiApplication.restoreOverrideCursor()
            self._set_status("")
        self.settings.last_open_dir = str(pdfs[0].parent)
        self.settings.save()
        if len(pdfs) == 1 and errors:
            return []  # 理由はダイアログで知らせた

        for p in added:
            if not self.settings.metadata_lookup:
                self.library.set_meta_status(p.id, "local")
        self.library_view.reload()
        if self.settings.metadata_lookup and added:
            self.lookups.enqueue([p.id for p in added])

        papers = added + existing
        if open_single and len(papers) == 1 and not errors:
            self.open_paper(papers[0].id)
            if existing:
                self._show_banner("info", "この論文は既にライブラリにあります", "ライブラリにある論文を開きました。")
            else:
                self._notify_same_identifier(papers[0])
            return papers

        self._show_screen(LIBRARY)
        for p in papers:
            self.library_view.reveal(p.id)  # 検索や絞り込みで隠れていたら解除する
        self.library_view.select_ids([p.id for p in papers])
        notes = []
        if existing:
            notes.append(f"{len(existing)} 件は既にライブラリにありました。")
        if errors:
            notes.append(f"{len(errors)} 件は追加できませんでした（{_failure_summary(errors)}）。")
        if added:
            self._show_banner("success" if not errors else "warning", f"{len(added)} 件の論文を追加しました", " ".join(notes))
        elif notes:
            self._show_banner("warning" if errors else "info", "新しく追加した論文はありません", " ".join(notes))
        return papers

    def _notify_same_identifier(self, paper: Paper) -> None:
        same = self.library.same_identifier(paper)
        if same:
            other = same[0]
            self._show_banner(
                "info",
                "同じ論文がライブラリに既にあるかもしれません",
                f"「{_elide(other.display_title, 60)}」と DOI（または arXiv ID）が同じです。",
            )

    # -- 書誌情報の照会 ------------------------------------------------------

    def enable_lookup(self) -> None:
        self.settings.metadata_lookup = True
        self.settings.save()
        self._lookup([p.id for p in self.library.papers() if p.meta_status in ("local", "pending")])

    def _lookup(self, ids: list[int], ask: bool = False) -> None:
        """ids の書誌情報を照会する。ask=True（利用者が取得し直しを選んだ）なら、照会がオフでもオンにして取得する。"""
        if not ids:
            return
        if not self.settings.metadata_lookup:
            if ask:
                self.enable_lookup()
            return
        for pid in ids:
            self.library.set_meta_status(pid, "pending")
        self.lookups.enqueue(ids)
        self._on_lookups_changed()

    def _on_lookup_updated(self, paper_id: int) -> None:
        self.library_view.refresh_paper(paper_id)
        if self.paper is not None and self.paper.id == paper_id:
            self.paper = self.library.get(paper_id) or self.paper
            self._refresh_reader_panel()
            self._update_state()

    # ======================================================================
    # 注釈（マーカー・下線・コメント・付箋。原文に付け、訳文には余白の帯で示す）
    # ======================================================================

    def _on_library_event(self, event) -> None:
        """ライブラリの変更の合図（別のスレッドからも来る）。注釈のときだけ、GUI のスレッドに渡す。"""
        if getattr(event, "kind", "") == "annotations":
            self._annotationsEvent.emit(int(event.paper_id or 0))

    def _on_annotations_changed(self, paper_id: int) -> None:
        if self.paper is not None and self.paper.id == paper_id:
            self._reload_annotations()
        self.library_view.side_panel.refresh_annotations()
        self.library_view.refresh_comments()

    # ======================================================================
    # 本文検索
    # ======================================================================

    def _search_placeholder(self) -> str:
        if self.settings.fulltext_search:
            return "タイトル・著者・DOI・本文・メモで検索"
        return "タイトル・著者・雑誌・DOI・メモで検索"

    def _on_fulltext_results(self, text: str, found) -> None:
        self.library_view.set_fulltext(text, found)
        self._refresh_detail()

    def _refresh_index_status(self) -> None:
        ft = self.fulltext
        if ft.progress is not None:
            done, total = ft.progress
            self.library_view.set_index_status(f"本文の索引を作成中 {done}/{total}", cancellable=True)
        elif ft.enabled and ft.unavailable:
            self.library_view.set_index_status("本文を検索できません（タイトル・著者などで検索します）", warning=True)
        else:
            self.library_view.set_index_status("")
        self.search.setPlaceholderText(self._search_placeholder())

    def _reload_annotations(self) -> None:
        """開いている論文の注釈を読み直して、PDF の印と右のパネルの一覧を更新する。"""
        self.annotations = self.library.annotations(self.paper.id) if self.paper is not None else []
        self.preview.set_annotations(self.annotations)
        self.side_panel.refresh_annotations()

    def _annotation(self, annotation_id: str):
        return next((a for a in self.annotations if a.id == annotation_id), None)

    def _annotate_selection(self, kind: str, with_comment: bool = False) -> None:
        """ショートカットなど: 原文で選んでいる文字に、今の色の印を付ける。"""
        if self.screen_mode != READER:
            return
        if not self.preview.original.has_selection():
            self._set_status("原文で文字を選んでから、付けてください")
            return
        self._on_annotation_requested(kind, self._tool_color, with_comment)
        self.preview.original.clear_selection()

    def _on_annotation_requested(self, kind: str, color: str, with_comment: bool) -> None:
        """選んでいる文字（原文）に注釈を付ける。ページをまたぐ選択は、ページごとに 1 件ずつ付ける。"""
        if self.paper is None:
            return
        from ..library.models import MAX_QUOTE

        created = []
        try:
            for page, quads, quote in self.preview.original.selection_parts():
                created.append(
                    self.library.add_annotation(self.paper.id, kind, page, quads, quote=quote[:MAX_QUOTE], color=color)
                )
        except (ValueError, SpectraError) as e:
            self._show_banner("warning", "注釈を付けられませんでした", str(e))
        self._reload_annotations()
        if with_comment and created:
            self._edit_annotation(created[0])

    def _on_note_placed(self, page: int, x: float, y: float) -> None:
        """付箋の道具でクリックした位置に付箋を置き、すぐコメントを書けるようにする。"""
        if self.paper is None:
            return
        try:
            a = self.library.add_annotation(self.paper.id, "note", page, [(x, y, x, y)], color=self._tool_color)
        except (ValueError, SpectraError) as e:
            self._show_banner("warning", "付箋を置けませんでした", str(e))
            return
        self._reload_annotations()
        self._edit_annotation(a)

    def _on_annotation_clicked(self, annotation_id: str, pos: QPoint) -> None:
        a = self._annotation(annotation_id)
        if a is not None:
            self._edit_annotation(a, pos)

    def _edit_annotation(self, annotation, pos: QPoint | None = None) -> None:
        """印の吹き出し（色・種類・コメント・削除）を出す。"""
        if self._popover is not None:
            self._popover.close()
        pop = AnnotationPopover(annotation, self.library, self)
        pop.changed.connect(lambda _a: self._reload_annotations())
        pop.deleted.connect(self._on_annotation_deleted)
        self._popover = pop
        pop.popup_at(pos if pos is not None and not pos.isNull() else self.preview.original.global_pos_of(annotation))

    def _delete_annotation(self, annotation_id: str) -> None:
        """選んでいる印を消す（Delete キー）。5 秒の間は「元に戻す」を出す。"""
        try:
            removed = self.library.delete_annotation(annotation_id)
        except (ValueError, SpectraError) as e:
            self._show_banner("warning", "注釈を削除できませんでした", str(e))
            return
        self._on_annotation_deleted(removed)

    def _on_annotation_deleted(self, annotation) -> None:
        self._reload_annotations()
        self.undo_wrap.show()
        self.undo_bar.show_deleted(annotation)

    def _on_annotation_restored(self) -> None:
        self._reload_annotations()

    def _go_to_annotation(self, annotation_id: str, page: int = 0) -> None:
        """一覧で選んだ注釈の場所へ移って、印を少しの間だけ強調する。"""
        if self.screen_mode == READER and not self.preview.go_to_annotation(annotation_id):
            self.preview.go_to_page(page)

    def _open_annotation_from_library(self, annotation_id: str, page: int) -> None:
        """ライブラリの詳細パネルの一覧から: その論文を読書画面で開いて、注釈の場所へ移る。"""
        paper_id = self.library_view.detail.current_id()
        if paper_id is None or not self.open_paper(paper_id):
            return
        QTimer.singleShot(0, lambda: self._go_to_annotation(annotation_id, page))

    def _on_original_requested(self, page: int) -> None:
        """訳文で選んだ文字に付けたいとき: 原文を表示して、同じページへ移る（注釈は原文に付ける）。"""
        self.view_mode.set_current("original")
        self.preview.set_mode("original")
        QTimer.singleShot(0, lambda: self.preview.original.go_to_page(page))
        self._set_status("注釈は原文に付けます。文字を選び直してください")

    def _annotation_menu_items(self, index: int, pt) -> list:
        """PDF の右クリックのメニューに足す項目（原文の表示のときだけ）。"""
        if self.paper is None or self.preview.active_view() is not self.preview.original:
            return []
        view = self.preview.original
        items: list = []
        hit = view.annotation_at_point(index, pt)
        if view.has_selection():
            for kind, text, comment in (("highlight", "マーカーを付ける", False), ("underline", "下線を付ける", False), ("highlight", "コメントを付ける", True)):
                a = QAction(text, self)
                a.triggered.connect(lambda _c=False, k=kind, c=comment: self._annotate_selection(k, c))
                items.append(a)
        elif hit is not None:
            edit = QAction("注釈を編集…", self)
            edit.triggered.connect(lambda _c=False, h=hit: self._edit_annotation(h))
            delete = QAction("注釈を削除", self)
            delete.triggered.connect(lambda _c=False, h=hit: self._delete_annotation(h.id))
            items += [edit, delete]
        else:
            note = QAction("ここに付箋を付ける", self)
            note.triggered.connect(lambda _c=False: self._on_note_placed(index, float(pt.x), float(pt.y)))
            items.append(note)
        return items

    def _on_reader_note_saved(self, paper_id: int, _text: str) -> None:
        """読書画面で書いたノートを、ライブラリの一覧と右のパネルにも反映する。"""
        self.library_view.refresh_paper(paper_id)
        self._refresh_detail()

    def _refresh_reader_panel(self) -> None:
        """読書画面の右のパネルの「論文の詳細」を、最新の書誌情報に更新する（入力中のノートは触らない）。"""
        if self.paper is not None and self.screen_mode == READER:
            paper = self.library.get(self.paper.id)
            if paper is not None:
                self.side_panel.detail.show_papers(
                    [paper], lookup_enabled=self.settings.metadata_lookup, sync_on=self.sync.enabled()
                )

    def _on_lookups_changed(self) -> None:
        waiting = {p.id for p in self.library_view.model.papers() if self.lookups.is_waiting(p.id)}
        self.library_view.model.set_looking_up(waiting)
        self._refresh_detail()
        self._refresh_footer()

    # ======================================================================
    # ライブラリの操作
    # ======================================================================

    def _show_screen(self, mode: str) -> None:
        if mode != self.screen_mode:
            self.screen_mode = mode
            self._status_message = ""
            self.banner_wrap.hide()
        self._update_state()

    def show_library(self) -> None:
        current = self.paper.id if self.paper is not None else None
        self._release_document()
        self._show_screen(LIBRARY)
        if current is not None:
            self.library_view.refresh_paper(current)  # 読書画面で書いたノートや直した書誌情報を反映する
            self.library_view.reveal(current)
        self._refresh_detail()
        self.library_view.table.setFocus()

    def focus_search(self) -> None:
        """ライブラリでは一覧の検索欄へ、読書画面では PDF 内の検索の帯を開く。"""
        if self.screen_mode == READER:
            self.show_find_bar()
            return
        self.search.setFocus()
        self.search.selectAll()

    def show_find_bar(self, text: str = "") -> None:
        """検索の帯を開く。text（選んでいた文字など）があれば検索欄に入れて、すぐ探す。"""
        if self.screen_mode != READER or self.original_doc is None:
            return
        self.find_bar.open()
        self.find_btn.setChecked(True)
        if text:
            self.find_bar.set_query(text)
        elif self.find_bar.query():
            self.preview.search(self.find_bar.query())

    def _toggle_find_bar(self) -> None:
        """ツールバーの検索ボタン: 検索の帯を開く・閉じる。"""
        if self.find_bar.isHidden():
            self.show_find_bar()
        else:
            self.find_bar.close_bar()
        self.find_btn.setChecked(not self.find_bar.isHidden())

    def _on_find_closed(self) -> None:
        self.find_btn.setChecked(False)
        self.preview.clear_search()
        self.preview.active_view().setFocus()

    def _refresh_detail(self) -> None:
        papers = self.library_view.selected_papers()
        job = None
        if len(papers) == 1:
            job = self.queue.state(papers[0].id) or self.library_view.model.job(papers[0].id)
        self.library_view.detail.show_papers(
            papers,
            job=job,
            looking_up=len(papers) == 1 and self.lookups.is_waiting(papers[0].id),
            lookup_enabled=self.settings.metadata_lookup,
            download=self.sync.download_state(papers[0].id) if len(papers) == 1 else None,
            sync_on=self.sync.enabled(),
            sync_available=self.sync.available() or not self.sync.enabled(),
        )
        if len(papers) == 1:
            self.library_view.detail.set_matches(self.library_view.matches_for(papers[0].id))
        if self.screen_mode == LIBRARY:
            self._update_state()

    def _open_selected(self) -> None:
        ids = self.library_view.selected_ids()
        if len(ids) == 1:
            self.open_paper(ids[0])

    def _edit_selected(self) -> None:
        ids = self.library_view.selected_ids()
        if len(ids) == 1:
            self.edit_metadata(ids[0])

    def edit_metadata(self, paper_id: int) -> None:
        paper = self.library.get(paper_id)
        if paper is None:
            return
        dlg = MetadataDialog(paper, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        md, changed = dlg.result_metadata()
        if not changed:
            return
        self.library.update_metadata(paper_id, md, manual_fields=changed)
        self.library_view.refresh_paper(paper_id)
        if self.paper is not None and self.paper.id == paper_id:
            self.paper = self.library.get(paper_id) or self.paper
            self._refresh_reader_panel()
        if changed & {"doi", "arxiv_id"} and (md.doi or md.arxiv_id):
            self._lookup([paper_id])

    def copy_bibtex(self, ids: list[int]) -> None:
        from ..library.bibtex import to_bibtex_many

        papers = [p for p in (self.library.get(i) for i in ids) if p is not None]
        if not papers:
            return
        QApplication.clipboard().setText(to_bibtex_many(papers))
        self._set_status(f"{len(papers)} 件の BibTeX をコピーしました" if len(papers) > 1 else "BibTeX をコピーしました")

    def export_bibtex(self, ids: list[int] | None = None) -> None:
        """選んだ論文（選んでいなければ、いま一覧に出ている論文すべて）を、.bib か .ris のファイルに書き出す。"""
        from ..library.bibtex import to_bibtex_many
        from ..library.ris import to_ris_many

        ids = list(ids or self.library_view.selected_ids() or self.library_view.visible_ids())
        papers = [p for p in (self.library.get(i) for i in ids) if p is not None and p.trashed_at is None]
        if not papers:
            self._set_status("書き出す論文がありません")
            return
        directory = Path(self.settings.last_save_dir) if self.settings.last_save_dir else Path.home()
        bib_filter, ris_filter = "BibTeX (*.bib)", "RIS (*.ris)"
        path, chosen = QFileDialog.getSaveFileName(
            self, "書誌情報を書き出す", str(directory / "refs.bib"), f"{bib_filter};;{ris_filter}", bib_filter
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() not in (".bib", ".ris"):
            target = target.with_suffix(".ris" if chosen == ris_filter else ".bib")
            # 保存のダイアログが上書きを確かめたのは、拡張子を補う前の名前。補った後の名前のファイルがあれば、ここで確かめる
            if target.exists() and not self._confirm_overwrite(target):
                return
        text = to_ris_many(papers) if target.suffix.lower() == ".ris" else to_bibtex_many(papers)
        try:
            write_file_atomic(target, text.encode("utf-8"))
        except OSError as e:
            self._alert("書き出せませんでした", f"{display_path(str(target))} に書き込めません。\n{e.strerror or e}")
            return
        self.settings.last_save_dir = str(target.parent)
        self.settings.save()
        self._set_status(f"{len(papers)} 件の書誌情報を {display_path(str(target))} に書き出しました")

    def remove_papers(self, ids: list[int]) -> None:
        """「ライブラリから削除」：ゴミ箱に入れる（30 日以内なら戻せる。同期が有効なら、すべてのパソコンから消える）。"""
        papers = [p for p in (self.library.get(i) for i in ids) if p is not None and p.trashed_at is None]
        if not papers:
            return
        running = [p for p in papers if self.queue.state(p.id) == "running"]
        if running:
            self._alert("翻訳中の論文は削除できません", "翻訳をキャンセルしてから、もう一度削除してください。")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        if len(papers) == 1:
            box.setText(f"「{_elide(papers[0].display_title, 60)}」をライブラリから削除しますか？")
        else:
            box.setText(f"{len(papers)} 件の論文をライブラリから削除しますか？")
        everywhere = "すべてのパソコンから削除されます。" if self.sync.enabled() else ""
        box.setInformativeText(f"{everywhere}{TRASH_DAYS} 日以内ならゴミ箱から戻せます。元のファイルは残ります。")
        delete = box.addButton("削除", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        plain_box(box).exec()
        if box.clickedButton() is not delete:
            return
        for p in papers:
            self.queue.remove(p.id)
            self.sync.cancel_download(p.id)
            if self.paper is not None and self.paper.id == p.id:
                self._release_document()
            self.library.trash(p.id)
            self.library_view.refresh_paper(p.id)
        self._set_status(f"{len(papers)} 件の論文をゴミ箱に入れました")
        self._update_state()

    def restore_papers(self, ids: list[int]) -> None:
        for pid in ids:
            p = self.library.get(pid)
            if p is not None and p.trashed_at is not None:
                self.library.restore(pid)
                self.library_view.refresh_paper(pid)
        self._set_status(f"{len(ids)} 件の論文をゴミ箱から戻しました")
        self._update_state()

    def purge_papers(self, ids: list[int]) -> None:
        papers = [p for p in (self.library.get(i) for i in ids) if p is not None and p.trashed_at is not None]
        if not papers:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("完全に削除しますか？" if len(papers) == 1 else f"{len(papers)} 件の論文を完全に削除しますか？")
        everywhere = "すべてのパソコンから削除されます。" if self.sync.enabled() else ""
        box.setInformativeText(f"{everywhere}この操作は取り消せません。")
        delete = box.addButton("完全に削除", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        plain_box(box).exec()
        if box.clickedButton() is not delete:
            return
        for p in papers:
            self.library.purge(p.id)
            self.library_view.refresh_paper(p.id)
        self._update_state()

    def empty_trash(self) -> None:
        n = len(self.library.trashed_papers())
        if not n:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"ゴミ箱の {n} 件を完全に削除しますか？")
        everywhere = "すべてのパソコンから削除されます。" if self.sync.enabled() else ""
        box.setInformativeText(f"{everywhere}この操作は取り消せません。")
        delete = box.addButton("ゴミ箱を空にする", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        plain_box(box).exec()
        if box.clickedButton() is not delete:
            return
        self.library.empty_trash()
        self.library_view.reload()
        self._update_state()

    def _toggle_translation_mark(self, paper: Paper) -> None:
        if self.queue.state(paper.id) or paper.translation is None:
            return
        try:
            changed = self.library.toggle_translation_mark(paper.translation)
        except sqlite3.Error:
            self._show_banner("warning", "翻訳の状態を保存できませんでした")
            return
        if changed:
            self.library_view.model.set_job(paper.id, None)
        else:
            self._set_status("訳文が変更されたため、翻訳の状態を更新しました。")
        self.library_view.refresh_paper(paper.id)

    def _table_menu(self, pos) -> None:
        view = self.library_view
        index = view.table.indexAt(pos)
        if not index.isValid():
            return
        ids = view.selected_ids()
        if not ids:
            return
        papers = view.selected_papers()
        menu = QMenu(self)
        if view.in_trash():
            menu.addAction("ゴミ箱から戻す", lambda: self.restore_papers(ids))
            menu.addAction("完全に削除…", lambda: self.purge_papers(ids))
            menu.exec(view.table.viewport().mapToGlobal(pos))
            return
        if len(ids) == 1:
            menu.addAction("開く", lambda: self.open_paper(ids[0]))
        if any(self.queue.state(i) for i in ids):
            menu.addAction("翻訳をキャンセル", lambda: [self.queue.remove(i) for i in ids])
        else:
            menu.addAction("翻訳キューに追加" if len(ids) > 1 else "翻訳する", lambda: self.translate_papers(ids))
            if len(papers) == 1 and (action := translation_mark_action(papers[0])):
                menu.addAction(action, lambda: self._toggle_translation_mark(papers[0]))
        menu.addSeparator()
        menu.addAction(favorite_action_text(all(p.favorite for p in papers)), lambda: view.toggle_favorite(ids))
        menu.addMenu(view.collection_menu(ids))
        if view.proxy.scope()[0] == "collection":
            menu.addAction("このコレクションから外す", lambda: view.remove_from_current_collection(ids))
        menu.addSeparator()
        if len(ids) == 1:
            menu.addAction("書誌情報を編集…", lambda: self.edit_metadata(ids[0]))
        menu.addAction("書誌情報を取得し直す", lambda: self._lookup(ids, ask=True))
        menu.addAction("BibTeX をコピー", lambda: self.copy_bibtex(ids))
        menu.addAction("書誌情報を書き出す（.bib / .ris）…", lambda: self.export_bibtex(ids))
        if len(ids) == 1 and papers[0].has_original:  # 手元にない論文では出さない
            reveal = "Finder で表示" if theme.IS_MAC else "フォルダを開く"
            menu.addAction(reveal, lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(papers[0].pdf_path.parent))))
        if self.sync.enabled():
            menu.addSeparator()
            missing = [p.id for p in papers if self.sync.needs_download(p)]
            if missing:
                menu.addAction("このパソコンに保存", lambda: [self.sync.download(i, "keep") for i in missing])
            local = [p.id for p in papers if p.has_original and self.queue.state(p.id) is None]
            if local:
                menu.addAction("このパソコンのコピーを削除（クラウドには残す）", lambda: self.evict_papers(local))
        menu.addSeparator()
        menu.addAction("ライブラリから削除…", lambda: self.remove_papers(ids))
        menu.exec(view.table.viewport().mapToGlobal(pos))

    # ======================================================================
    # 読書画面
    # ======================================================================

    def open_paper(self, paper_id: int) -> bool:
        """読書画面で開く。原文が手元になければ、取得のキューに入れ、取得できたら開く（どの入口からでも同じ動き）。"""
        paper = self.library.get(paper_id)
        if paper is None or paper.trashed_at is not None:
            return False
        if not paper.has_original:
            if not self.sync.enabled():
                self._alert("この論文の PDF がこのパソコンにありません", "同期を有効にすると、ほかのパソコンから取得できます。")
                return False
            self.sync.download(paper_id, "open")
            if self.screen_mode == LIBRARY:
                self.library_view.reveal(paper_id)
            return False
        if paper.translation is not None and not paper.has_translation_file and self.sync.enabled():
            self.sync.download(paper_id, "keep")  # 原文は先に開き、訳文は届いたら表示する
        try:
            data = paper.pdf_path.read_bytes()
            doc = open_document(data)
        except SpectraError as e:
            title, _, rest = e.user_message().partition("\n")
            self._alert(title, rest)
            return False
        except OSError as e:
            self._alert("ライブラリの PDF を読み込めませんでした", str(e))
            return False
        self._release_document()
        self.paper, self.source_bytes, self.original_doc = paper, data, doc
        self.inspector.set_page_count(doc.page_count)
        self.side_panel.set_paper(paper)
        self.find_bar.close_bar()
        self.preview.original.set_document(doc)
        self.nav_pane.set_document(doc, self.preview.original.outline())
        mode = "original"
        if self._load_saved_translation(paper):
            mode = "both"
        self.preview.original.restore_view_state(self.settings.reading_state.get(paper.sha256))  # 前回の倍率と位置
        self._reload_annotations()
        self.view_mode.set_current(mode)
        self.preview.set_mode(mode)
        self._refresh_page_indicator()
        self.library.touch_opened(paper.id)
        self._show_screen(READER)
        self._start_estimate()
        return True

    def _load_saved_translation(self, paper: Paper) -> bool:
        t = paper.translation
        if t is None or not paper.translated_path.exists():
            return False
        try:
            pdf = paper.translated_path.read_bytes()
            doc = pymupdf.open(stream=pdf, filetype="pdf")
        except Exception:
            log.warning("saved translation is unreadable: %s", paper.translated_path, exc_info=True)
            return False
        # 訳したページの範囲は translated_range に持つ。「翻訳するページ」の欄は全ページのままにする
        # （前回の範囲を入れると、気づかずに翻訳し直したとき、そのページまでしか訳されない）
        self._set_translation(pdf, doc, (t.first_page, t.last_page))
        return True

    def _set_translation(self, pdf: bytes, doc: pymupdf.Document, page_range: tuple[int, int | None]) -> None:
        self.translated_pdf = pdf
        self.translated_doc = doc
        self.translated_range = page_range
        self.result_stale = False
        self.preview.translated.set_document(doc)

    def _remember_reading(self) -> None:
        """今の論文の倍率と位置を覚える（次に開いたときに戻す）。"""
        if self.paper is None or self.original_doc is None:
            return
        st = self.preview.active_view().view_state()
        self.settings.remember_reading(self.paper.sha256, st["zoom"], st["fit"], st["page"], st["ratio"])

    def _release_document(self) -> None:
        self.side_panel.flush_note()  # 入力中のノートを今すぐ保存する
        if self.paper is not None:
            self._remember_reading()
            self.settings.save()
        self.find_bar.close_bar()
        if self._popover is not None:
            self._popover.close()
            self._popover = None
        self.marker_btn.setChecked(False)
        self.preview.original.set_document(None)
        self.preview.translated.set_document(None)
        self.nav_pane.set_document(None, [])
        self.original_doc = self.translated_doc = None
        self.paper = None
        self.annotations = []
        self.preview.set_annotations([])
        self.source_bytes = None
        self.translated_pdf = None
        self.result = None
        self.result_stale = False
        self.inspector.set_estimate(None)

    def close_document(self) -> None:
        if self.screen_mode == READER:
            self.show_library()

    # -- 見積もり -----------------------------------------------------------

    def _start_estimate(self) -> None:
        if self.source_bytes is None:
            return
        self._estimate_gen += 1
        gen = self._estimate_gen
        self.inspector.set_estimating()
        first, last = self.inspector.page_range()
        translator = registry.create(
            self.settings.engine, api_key="", options=self.settings.translate_options(), model=self.settings.gemini_model
        )
        job = TranslationJob(
            self.source_bytes,
            translator,
            cache=self.cache if self.settings.use_cache else None,
            analysis_options=self.settings.analysis_options(first, last),
            render_options=self.settings.render_options(),
        )

        def done(est):
            if gen == self._estimate_gen:
                self.inspector.set_estimate(est)

        def failed(err):
            if gen == self._estimate_gen:
                self.inspector.set_estimate(None)
                log.warning("estimate failed: %s", err)

        from . import worker

        worker.start(lambda _r, _c: job.estimate(), done, failed)

    def _on_settings_changed(self, reanalyze: bool) -> None:
        if reanalyze:
            self._estimate_timer.start()
            self.refresh_engine_status()
        if self.translated_pdf is not None and reanalyze:
            self.result_stale = True
            self._set_status("設定が変更されました。もう一度翻訳すると反映されます。")
        self._update_state()

    # ======================================================================
    # 翻訳
    # ======================================================================

    def _on_primary(self) -> None:
        if self.translated_pdf is not None and not self.result_stale:
            self.save_dialog()
        else:
            self.start_translation()

    def _on_secondary(self) -> None:
        if self._paper_job() is not None:
            self.cancel_translation()
        else:
            self.start_translation()

    def _api_key(self) -> list | None:
        """翻訳に使うキー（config.secrets.KeyRef のリスト、使う順）。要らないエンジンは空のリスト。
        必要なのに 1 本もなければ、キーの取り方を案内して設定を開く。そこでキーを入れたら、そのまま続ける
        （もう一度「翻訳」を押さなくてよい）。入れなかったら None を返す。"""
        engine = self.settings.engine
        info = registry.ENGINES.get(engine)
        if not (info and info.needs_key):
            return []
        keys = key_chain(self.settings, self.secrets, engine)
        if keys:
            return keys
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"翻訳には {info.name} の API キーが必要です")
        box.setInformativeText(info.key_steps or "キーは設定画面から入力できます。")
        open_btn = box.addButton("設定を開く", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        plain_box(box).exec()
        if box.clickedButton() is not open_btn:
            return None
        self.show_settings("engines")
        return key_chain(self.settings, self.secrets, engine) or None

    def _request(self, paper: Paper, keys: list, first: int = 0, last: int | None = None, allow_partial: bool = False) -> TranslationRequest:
        s = self.settings
        return TranslationRequest(
            paper_id=paper.id,
            title=paper.display_title,
            engine=s.engine,
            model=s.gemini_model,
            api_key="",
            auto_fallback=s.auto_fallback,
            translate_options=s.translate_options(),
            analysis_options=s.analysis_options(first, last),
            render_options=s.render_options(),
            verify=s.verify_layout,
            cache=self.cache if s.use_cache else None,
            allow_partial=allow_partial,
            options={
                "formality": s.formality,
                "captions": s.translate_captions,
                "footnotes": s.translate_footnotes,
                "references": not s.skip_references,
                "font": s.font,
            },
            keys=keys,
            key_auto_switch=s.key_auto_switch,
        )

    def start_translation(self, allow_partial: bool = False) -> None:
        """読書画面では開いている論文を、ライブラリでは選んだ論文を翻訳する。"""
        if self.screen_mode != READER or self.paper is None:
            self.translate_papers(self.library_view.selected_ids())
            return
        if self._paper_job() is not None:
            return
        keys = self._api_key()
        if keys is None:
            return
        first, last = self.inspector.page_range()
        self.banner_wrap.hide()
        self._status_message = ""
        self.queue.enqueue(self._request(self.paper, keys, first, last, allow_partial))
        self._update_state()

    def translate_papers(self, ids: list[int]) -> None:
        papers = [p for p in (self.library.get(i) for i in ids) if p is not None and self.queue.state(p.id) is None]
        if not papers:
            return
        keys = self._api_key()
        if keys is None:
            return
        for p in papers:
            self.queue.enqueue(self._request(p, keys))
        if len(papers) > 1:
            self._show_banner("info", f"{len(papers)} 件の論文を翻訳キューに追加しました", "1 本ずつ順に翻訳します。翻訳中もライブラリや論文を読めます。")

    def _run_translation(self, req: TranslationRequest, report, cancel) -> JobResult:
        """（バックグラウンドのスレッドで）1 本の論文を翻訳し、訳文をライブラリに保存する。"""
        paper = self.library.get(req.paper_id)
        if paper is None or paper.trashed_at is not None:
            raise CancelledError
        if not paper.has_original:
            # 手元にない論文は、翻訳の前に同期先から取得する
            report(DOWNLOAD_STAGE)
            try:
                self.sync.fetch_blocking(req.paper_id, cancel)
            except PaperNotFound:
                raise CancelledError from None
            paper = self.library.get(req.paper_id)
            if paper is None:
                raise CancelledError
        translator = registry.create(
            req.engine,
            api_key=req.api_key,
            options=req.translate_options,
            model=req.model,
            auto_fallback=req.auto_fallback,
            keys=req.keys,
            quota=QuotaBook(),
            key_auto_switch=req.key_auto_switch,
        )
        translator.cancel_event = cancel
        # キーの切り替えなどは、ワーカーのスレッドから呼ばれる。report 経由で GUI のスレッドに渡す
        if hasattr(translator, "on_notice"):
            translator.on_notice = lambda note: report(TranslationNotice(note))
        job = TranslationJob(
            paper.pdf_path,
            translator,
            cache=req.cache,
            analysis_options=req.analysis_options,
            render_options=req.render_options,
            progress=report,
            cancel_event=cancel,
            verify=req.verify,
        )
        try:
            result = job.run(allow_partial=req.allow_partial)
        finally:
            translator.close()
        if cancel.is_set():
            raise CancelledError
        a = req.analysis_options
        info = Translation(
            paper_id=req.paper_id,
            model=req.model if req.engine == "gemini" else req.engine,
            formality=req.options.get("formality", ""),
            first_page=a.first_page,
            last_page=a.last_page,
            options=req.options,
            segments=result.segments,
            untranslated=result.untranslated,
            chars=result.translated_chars,
            created_at=time.time(),
        )
        try:
            self.library.save_translation(req.paper_id, result.translated_pdf, info)
        except PaperNotFound:
            raise CancelledError from None  # 翻訳中に別のパソコンで削除された
        return result

    def cancel_translation(self) -> None:
        if self.screen_mode == READER and self.paper is not None and self._paper_job() is not None:
            self.queue.remove(self.paper.id)
            self._update_state()
        elif self.screen_mode == LIBRARY and self.search.text():
            self.search.clear()

    def cancel_all_translations(self) -> None:
        dropped = self.queue.clear_pending()
        self.queue.cancel_all()
        for r in dropped:
            self.library_view.model.set_job(r.paper_id, None)
        self._update_state()

    def _on_queue_changed(self) -> None:
        model = self.library_view.model
        now = {r.paper_id for r in self.queue.pending()}
        current = self.queue.current()
        if current is not None:
            now.add(current.paper_id)
        for pid in self._job_ids - now:
            if model.job(pid) in ("running", "queued"):
                model.set_job(pid, None)
        for r in self.queue.pending():
            model.set_job(r.paper_id, "queued")
        if current is not None and model.job(current.paper_id) != "running":
            model.set_job(current.paper_id, "running")
        self._job_ids = now
        self._refresh_detail()
        self._update_state()

    def _on_job_progress(self, paper_id: int, p: Progress) -> None:
        percent = p.done * 100 // p.total if p.stage.value == "translate" and p.total else None
        self.library_view.model.set_job(paper_id, "running", percent)
        self._refresh_footer()

    def _on_translation_notice(self, paper_id: int, text: str) -> None:
        """翻訳の途中の出来事（キーを切り替えた、など）を、進み具合の行の下に 1 行出す。"""
        self._translation_notice = text
        self.notice_label.setToolTip(text)
        self._refresh_footer()

    def _on_job_done(self, req: TranslationRequest, result: JobResult) -> None:
        self.library_view.model.set_job(req.paper_id, None)
        self.library_view.refresh_paper(req.paper_id)
        minutes, seconds = divmod(int(result.elapsed), 60)
        took = f"{minutes} 分 {seconds} 秒" if minutes else f"{seconds} 秒"
        summary = f"{result.segments} 段落 · {result.translated_chars:,} 文字 · {took}"
        if self.screen_mode == READER and self.paper is not None and self.paper.id == req.paper_id:
            self.paper = self.library.get(req.paper_id) or self.paper
            self.result = result
            doc = pymupdf.open(stream=result.translated_pdf, filetype="pdf")
            a = req.analysis_options
            self._set_translation(result.translated_pdf, doc, (a.first_page, a.last_page))
            self.view_mode.set_current("both")
            self.preview.set_mode("both")
            self._status_message = summary
            if result.warnings:
                self._show_banner("warning", "翻訳が完了しました", "\n".join(result.warnings), "PDF出力", self.save_dialog)
            else:
                self._show_banner(
                    "success",
                    "翻訳が完了しました",
                    "図表とレイアウトが元のままであることを確認しました。" if result.qa.pages_checked else "",
                    "PDF出力",
                    self.save_dialog,
                )
            self._start_estimate()
        else:
            body = "\n".join(result.warnings) if result.warnings else summary
            self._show_banner(
                "warning" if result.warnings else "success",
                f"「{_elide(req.title, 48)}」の翻訳が完了しました",
                body,
                "読む",
                lambda pid=req.paper_id: self.open_paper(pid),
            )
        self._update_state()
        self.refresh_engine_status()

    def _on_job_failed(self, req: TranslationRequest, err: BaseException) -> None:
        model = self.library_view.model
        here = self.screen_mode == READER and self.paper is not None and self.paper.id == req.paper_id
        if isinstance(err, CancelledError):
            model.set_job(req.paper_id, None)
            self._set_status("キャンセルしました。翻訳済みの段落はキャッシュに保存されています。")
            self._update_state()
            return
        # 訳せた段落があると、原因によらず PartialTranslationError に包まれるので、元の原因で判断する
        cause = err.cause if isinstance(err, PartialTranslationError) else err
        quota = isinstance(cause, QuotaExceededError)
        # 1 日の上限・API キーの問題・接続や混雑は、待っている論文でも同じように失敗するので取りやめる
        # （失敗のダイアログが論文の数だけ続かないように）
        stop_all = isinstance(cause, (QuotaExceededError, MissingKeyError, AuthenticationError)) or getattr(cause, "retryable", False)
        dropped = self.queue.clear_pending() if stop_all else []
        for r in dropped:
            model.set_job(r.paper_id, None)
        dropped_note = f"\n待機中だった {len(dropped)} 件の翻訳は取りやめました。" if dropped else ""
        if isinstance(err, PartialTranslationError):
            model.set_job(req.paper_id, None)
            self._set_status("")
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(err.title)
            box.setInformativeText(
                f"「{_elide(req.title, 48)}」は {len(err.results)} 個の段落を翻訳できました。翻訳できた段落だけで PDF を作成しますか？\n"
                + (
                    f"残りの段落は原文のまま残ります。{reset_time_text()}その後に翻訳し直すと、キャッシュから続きを翻訳できます。"
                    if quota
                    else "残りの段落は原文のまま残り、あとで翻訳し直すとキャッシュから続きを翻訳できます。"
                )
                + dropped_note
            )
            make = box.addButton("翻訳できた分で作成", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
            plain_box(box).exec()
            if box.clickedButton() is make:
                req.allow_partial = True
                self.queue.enqueue(req, front=True)
            self.refresh_engine_status()
            self._update_state()
            return
        if isinstance(err, SpectraError):
            model.set_job(req.paper_id, None if quota else "failed")
            title, _, rest = err.user_message().partition("\n")
            self._set_status(title)
            if isinstance(err, (MissingKeyError, AuthenticationError)):
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setText(title)
                box.setInformativeText(rest + dropped_note)
                open_btn = box.addButton("設定を開く", QMessageBox.ButtonRole.AcceptRole)
                box.addButton("閉じる", QMessageBox.ButtonRole.RejectRole)
                plain_box(box).exec()
                if box.clickedButton() is open_btn:
                    self.show_settings("engines")
            else:
                prefix = "" if here else f"「{_elide(req.title, 48)}」を翻訳できませんでした。\n"
                self._alert(title, prefix + rest + dropped_note)
            self._update_state()
            return
        model.set_job(req.paper_id, "failed")
        log.exception("unexpected error", exc_info=err)
        self._set_status("予期しないエラーが発生しました")
        self._alert("予期しないエラーが発生しました", f"{type(err).__name__}: {err}\n\n詳しい内容をログに記録しました。", log_button=True)
        self._update_state()

    # -- 保存 --------------------------------------------------------------

    def save_dialog(self) -> None:
        """PDF出力：形式を選んでから保存先を決める。"""
        if self.translated_pdf is None or self.paper is None or self.original_doc is None:
            return
        pages = len(self._output_pages())
        annotations = self.library.annotations(self.paper.id)
        dlg = ExportDialog(OutputMode(self.settings.output_mode), pages, self, annotation_count=len(annotations))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        mode = dlg.selected()
        self.settings.output_mode = mode.value
        self.settings.save()
        source = Path(self.paper.source_path) if self.paper.source_path else Path.home()
        directory = Path(self.settings.last_save_dir) if self.settings.last_save_dir else source.parent
        suggested = directory / f"{Path(self.paper.file_name).stem}{suffix_for(mode)}.pdf"
        path, _ = QFileDialog.getSaveFileName(self, "PDF出力", str(suggested), "PDF (*.pdf)")
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".pdf":
            target = target.with_suffix(".pdf")
            # 保存のダイアログが上書きを確かめたのは、拡張子を補う前の名前。補った後の名前のファイルがあれば、ここで確かめる
            if target.exists() and not self._confirm_overwrite(target):
                return
        try:
            write_file_atomic(target, self._output_bytes(mode, annotations=dlg.include_annotations()))
        except OSError as e:
            self._alert("PDF を出力できませんでした", str(e))
            return
        self.settings.last_save_dir = str(target.parent)
        self.settings.save()
        folder = "Finder で表示" if theme.IS_MAC else "フォルダを開く"
        self._show_banner(
            "success", "PDF を出力しました", str(target), folder, lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))
        )

    def _confirm_overwrite(self, target: Path) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"「{_elide(target.name, 60)}」は既にあります。置き換えますか？")
        box.setInformativeText("同じ名前のファイルが、このフォルダにあります。置き換えると、今の内容は失われます。")
        replace_btn = box.addButton("置き換える", QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        plain_box(box).exec()
        return box.clickedButton() is replace_btn

    def _output_pages(self) -> range:
        first, last = self.translated_range
        count = self.original_doc.page_count if self.original_doc is not None else 0
        return range(first, (last if last is not None else count - 1) + 1)

    def _output_bytes(self, mode: OutputMode | None = None, annotations: bool = False) -> bytes:
        """指定した形式の PDF。翻訳結果から作り直すだけなので再翻訳は不要。

        annotations: 注釈（マーカー・下線・コメント・付箋）を PDF の注釈として書き込む。書くのは出力だけで、ライブラリの PDF は変えない。
        """
        assert self.translated_pdf is not None and self.source_bytes is not None
        mode = mode or OutputMode(self.settings.output_mode)
        notes = self.library.annotations(self.paper.id) if annotations and self.paper is not None else []
        if mode == OutputMode.TRANSLATED and not notes:
            return self.translated_pdf
        original = pymupdf.open(stream=self.source_bytes, filetype="pdf")
        translated = pymupdf.open(stream=self.translated_pdf, filetype="pdf")
        out = build_output(original, translated, mode, self._output_pages())
        if notes:
            apply_annotations(out, notes, mode, self._output_pages())
        return finalize(out)

    # ======================================================================
    # その他
    # ======================================================================

    def show_settings(self, tab: str = "engines", focus: str = "") -> None:
        dlg = SettingsDialog(self.settings, self.secrets, self.cache, self, sync=self.sync, fulltext=self.fulltext)
        dlg.syncChanged.connect(self._on_sync_setting)
        dlg.restoreBackupRequested.connect(self.restore_backup)
        dlg.keysChanged.connect(self.refresh_engine_status)
        dlg.settingsChanged.connect(lambda: self._on_settings_changed(True))
        dlg.appearanceChanged.connect(self.apply_appearance)
        dlg.lookupChanged.connect(self._on_lookup_setting)
        dlg.bibAutoExportChanged.connect(self.bib_export.settings_changed)
        dlg.show_tab(tab)
        if focus == "device_name":
            dlg.sync_page.focus_device_name()
        dlg.exec()
        self.refresh_engine_status()

    # ======================================================================
    # 同期
    # ======================================================================

    def _on_sync_setting(self) -> None:
        was = self.sync.enabled()
        self.sync.configure()
        if self.sync.enabled() and not was:
            self._first_sync_count = self.library_view.active_count()
        self._refresh_sync_status()
        self._refresh_detail()

    def restore_backup(self, path) -> bool:
        """同期を始める前のライブラリに戻す（同期はオフになる）。"""
        from ..library.store import restore_backup

        if self._busy():
            self._alert("翻訳中は戻せません", "翻訳が終わるか、キャンセルしてから、もう一度お試しください。")
            return False
        for pid in list(self.sync.downloads):
            self.sync.cancel_download(pid)
        self._release_document()
        self.library_view.side_panel.flush_note()  # 一覧の横で入力中のノートも、閉じる前に保存する
        self._show_screen(LIBRARY)
        root = self.library.root
        self.sync.close()
        self.library.close()
        try:
            restore_backup(path, root)
            restored = True
        except SpectraError as e:
            restored = False
            error = e
        except OSError as e:  # 想定していない失敗も、今のライブラリはそのまま（restore_backup は入れ替えを戻してから止まる）
            log.exception("restoring the library failed")
            restored = False
            error = LibraryError("ライブラリを戻せませんでした。今のライブラリはそのままです。", hint=str(e))
        if restored:
            # 同期をオフにするのは、戻せたときだけ（失敗したら、同期の設定も今のまま続ける）
            self.settings.sync_enabled = False
            self.settings.save()
        try:
            library = Library(root)
        except SpectraError as e:
            # 入れ替えにも、その後の戻しにも失敗した（I/O の失敗が続いた）。元の DB の場所を知らせて終了する
            # （起動のときに開けなかったのと同じ扱い。次に起動すると、もう一度戻す）
            log.exception("could not reopen the library after restoring")
            title, _, rest = e.user_message().partition("\n")
            self._alert(title, f"{rest}\nSpectra を終了します。".lstrip())
            self._library_lost = True
            QTimer.singleShot(0, self.close)
            return False
        self.library = library
        self.library_view.library = self.library
        self.lookups.library = self.library
        self.sync.rebind(self.library)
        self.bib_export.rebind(self.library)
        self.library_view.reload()
        self._refresh_sync_status()
        self._update_state()
        if not restored:
            title, _, rest = error.user_message().partition("\n")
            self._alert(title, rest)
            return False
        self._show_banner("info", "同期を始める前のライブラリに戻しました", "同期はオフになっています。")
        return True

    def _refresh_sync_status(self) -> None:
        """サイドバーの下の 1 行（同期がオフで、保存先もなければ出さない）。"""
        s = self.sync
        downloads = s.active_downloads()
        if not self.settings.sync_folder:
            icon, text, warn = "", "", False
        elif not s.enabled():
            icon, text, warn = "pause", "同期を一時停止中", False
        elif downloads:
            icon, text, warn = "cloud_download", f"取得中… {downloads} 件", False
        elif s.state == SYNCING:
            icon, text, warn = "sync", "同期中…", False
        elif s.state in (ERROR, UNAVAILABLE):
            icon, text, warn = "warning", "同期できませんでした", True
        else:
            # Spectra に分かるのは「同期フォルダに書いた」ところまでなので、「同期済み」ではなく「保存済み」
            from .sync_settings import format_ago

            icon, text, warn = "check", f"保存済み · {format_ago(s.last_saved)}", False
        self.library_view.set_sync_status(icon, text, warn)
        self._refresh_footer()

    def show_sync_popover(self) -> None:
        from .sync_popover import SyncPopover

        pop = SyncPopover(self.settings, self.sync, self)
        pop.settingsRequested.connect(lambda: self.show_settings("sync", focus="device_name"))
        pop.downloadAllRequested.connect(self._download_all)
        btn = self.library_view.sync_status
        pop.show_below(btn)

    def _download_all(self) -> None:
        n = self.sync.download_all()
        self._set_status(f"{n} 件の論文をこのパソコンに取得します" if n else "すべての論文がこのパソコンにあります")

    def evict_papers(self, ids: list[int]) -> None:
        def done():
            for pid in ids:
                self.library_view.refresh_paper(pid)
            self._set_status(f"{len(ids)} 件の論文のコピーを、このパソコンから削除しました（クラウドには残っています）")

        def failed(err):
            for pid in ids:
                self.library_view.refresh_paper(pid)
            if isinstance(err, RemoteMissing):
                self._alert(
                    "まだ同期先に保存されていないため、このパソコンのコピーを削除できません",
                    "同期先への保存が終わってから、もう一度お試しください。",
                )
            else:
                title, _, rest = err.user_message().partition("\n") if isinstance(err, SpectraError) else (str(err), "", "")
                self._alert(title, rest)

        self.sync.evict(ids, done, failed)

    def _on_synced(self, report) -> None:
        if self._first_sync_count is not None and not getattr(report, "errors", None):
            before, self._first_sync_count = self._first_sync_count, None
            self.library_view.reload()
            total = self.library_view.active_count()
            if total > before:
                body = "論文を開くと、ファイルをダウンロードします。"
                if before:
                    body = f"このパソコンの {before} 件と合わせて {total} 件になりました。" + body
                self._show_banner("info", f"ライブラリを同期しました（論文 {total} 件）", body)
        full = getattr(report, "disk_full", 0)
        if full:
            self._show_banner(
                "warning",
                f"このパソコンの空き容量が足りないため、{full} 件の論文を保存できませんでした",
                "空き容量を増やすと、次の同期で自動でやり直します。",
            )
        if getattr(report, "read_only", False):
            self._show_banner(
                "warning",
                "別のパソコンで新しい Spectra が使われています",
                "このパソコンの同期を一時停止しています。Spectra を更新すると、同期が再開します。手元のライブラリはそのまま使えます。",
            )

    def _on_remote_changes(self, changes) -> None:
        """ほかのパソコンの変更を反映した（同期のワーカーから、Qt のシグナルで届く）。"""
        if any(c.kind == "collections" for c in changes) or len(changes) > 50:
            self.library_view.reload()
        for c in changes:
            pid = c.paper_id
            if pid is None and c.sha256:
                found = self.library.find_by_sha(c.sha256)
                pid = found.id if found else None
            if pid is None:
                continue
            here = self.screen_mode == READER and self.paper is not None and self.paper.id == pid
            if c.kind == "removed":
                self.queue.remove(pid)  # 翻訳中なら、ワーカーが PaperNotFound で静かに終わる
                self.sync.cancel_download(pid)
                if here:
                    self.show_library()
                    self._show_banner("info", "この論文は別のパソコンで削除されました")
            elif c.kind == "translation" and here:
                self._show_banner(
                    "info", "別のパソコンで新しい訳文が作られました", "", "開き直す", lambda p=pid: self.open_paper(p)
                )
            elif c.kind == "metadata" and here:
                self.paper = self.library.get(pid) or self.paper
                self._refresh_reader_panel()
                self._update_state()
            elif c.kind == "note" and here:
                self._refresh_reader_panel()  # 入力の途中でなければ、別のパソコンで書いたノートに更新する
            elif c.kind == "annotations":
                self._on_annotations_changed(pid)  # 別のパソコンで付けた・直した・消した注釈
            if c.kind != "collections":
                self.library_view.refresh_paper(pid)
        self._refresh_detail()

    def _on_download_changed(self, paper_id: int) -> None:
        self.library_view.model.set_download(paper_id, self.sync.download_state(paper_id))
        ids = self.library_view.selected_ids()
        if ids == [paper_id]:
            self._refresh_detail()
        self._refresh_sync_status()

    def _on_download_finished(self, paper_id: int, purpose: str) -> None:
        self.library_view.refresh_paper(paper_id)
        here = self.screen_mode == READER and self.paper is not None and self.paper.id == paper_id
        if purpose == "open" and not here:
            self.open_paper(paper_id)
        elif here and self.translated_pdf is None:
            # 開いている論文の訳文が届いた
            paper = self.library.get(paper_id)
            if paper is not None and self._load_saved_translation(paper):
                self.paper = paper
                self.view_mode.set_current("both")
                self.preview.set_mode("both")
                self._update_state()

    def _on_download_failed(self, paper_id: int, err: BaseException) -> None:
        # 理由は行の記号と詳細パネルに出る（再試行もそこから）。開こうとしていた論文なら、その論文を選んで見せる
        if self.screen_mode == LIBRARY:
            self.library_view.reveal(paper_id)
        if isinstance(err, RemoteMissing):
            title = "ほかのパソコンからファイルが届くのを待っています"
        else:
            title = getattr(err, "title", "") or "ファイルを取得できませんでした"
        self._set_status(title)

    def _on_lookup_setting(self, on: bool) -> None:
        if on:
            self._lookup([p.id for p in self.library.papers() if p.meta_status in ("local", "pending")])
        self._refresh_detail()

    def show_about(self) -> None:
        AboutDialog(self).exec()

    def _show_banner(self, kind: str, title: str, body: str = "", action: str = "", callback: Callable[[], None] | None = None) -> None:
        self._banner_callback = callback
        self.banner.show_message(kind, title, body, action if callback else "")
        self.banner_wrap.show()

    def _on_banner_action(self) -> None:
        cb = self._banner_callback
        if cb is not None:
            self.banner_wrap.hide()
            cb()

    def _alert(self, title: str, body: str = "", log_button: bool = False) -> None:
        """log_button: 「ログフォルダを開く」を付ける（原因のわからない失敗で、問い合わせに添えるログの場所を示す）。"""
        # エラー文に含まれるパスも、ホームは「~」に（スクリーンショットや問い合わせにユーザー名が写らないように）
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(display_path(title))
        box.setInformativeText(display_path(body))
        open_btn = None
        if log_button:
            open_btn = box.addButton("ログフォルダを開く", QMessageBox.ButtonRole.ActionRole)
            box.setDefaultButton(box.addButton("閉じる", QMessageBox.ButtonRole.RejectRole))
        plain_box(box).exec()
        if open_btn is not None and box.clickedButton() is open_btn:
            folder = paths.log_dir()
            folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _zoom_by(self, factor: float) -> None:
        view = self.preview.active_view()
        view.set_zoom(view.zoom() * factor)

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_btn.setText(f"{round(zoom * 100)}%")

    def _refresh_page_indicator(self) -> None:
        view = self.preview.active_view()
        index, total = view.current_page(), view.page_count()
        if not self.page_edit.hasFocus():  # 入力している間は書き換えない
            self.page_edit.setText(str(index + 1) if total else "")
        self.page_total.setText(f"/ {total}" if total else "")
        self.page_edit.setEnabled(total > 0)
        self.page_prev_btn.setEnabled(total > 0 and index > 0)
        self.page_next_btn.setEnabled(total > 0 and index < total - 1)
        self.nav_pane.set_current_page(index)

    def _go_to_typed_page(self) -> None:
        text = self.page_edit.text().strip()
        if text.isdigit():
            self.preview.go_to_page(int(text) - 1)
        self.page_edit.clearFocus()
        self.preview.active_view().setFocus()
        self._refresh_page_indicator()

    def _focus_page_edit(self) -> None:
        if self.screen_mode == READER:
            self.page_edit.setFocus()
            self.page_edit.selectAll()

    def _open_pdf_link(self, url: str) -> None:
        """PDF の中の外へのリンク。http(s) と mailto だけ、確認してから開く。"""
        if QUrl(url).scheme().lower() not in ("http", "https", "mailto"):
            self._show_banner("warning", "このリンクは開けません", "安全のため、Web のページとメールのリンクだけを開きます。")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("この PDF のリンクを、ブラウザで開きますか？")
        box.setInformativeText(url if len(url) <= 200 else url[:200] + "…")
        open_btn = box.addButton("開く", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        plain_box(box).exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl(url))

    # -- 更新の通知 ------------------------------------------------------------

    def _startup_update_check(self) -> None:
        """設定でオンなら（既定）、前回から 24 時間以上たっていれば新しい版を確かめる。見つかれば上の帯で知らせる。

        前回の確認で見つけた版を覚えていれば、問い合わせる前に（24 時間以内でも、通信せずに）帯を出す。
        アップデートして今の版が覚えた版以上になっていれば、覚えた版を消す。
        """
        s = self.settings
        if not self._check_updates or s.update_check != "on":
            return
        if s.update_found_version:
            info = update.remembered_update(
                s.update_found_version, s.update_found_url, s.update_skipped_version, current=__version__
            )
            if info is not None:
                self._show_update(info)
            elif not update.is_newer(s.update_found_version, __version__):
                self._remember_update(None)
                s.save()
        if not update.should_check_on_startup(s.update_check, s.update_last_checked):
            return
        start_check(self._on_update_found, on_none=self._on_update_none, skipped=s.update_skipped_version)

    def _record_update_check(self) -> None:
        self.settings.update_last_checked = time.time()
        self.settings.save()

    def _remember_update(self, info: update.UpdateInfo | None) -> None:
        self.settings.update_found_version = info.version if info else ""
        self.settings.update_found_url = info.url if info else ""

    def _show_update(self, info: update.UpdateInfo) -> None:
        self._update_info = info
        self.update_banner.show_update(info)
        self._update_state()

    def _on_update_none(self) -> None:
        self._remember_update(None)  # 新しい版は無い（か、「この版を通知しない」の版だけ）
        self._record_update_check()
        if self._update_info is not None:  # 覚えていた版で出した帯（その版のリリースが取り下げられたなど）
            self._update_info = None
            self.update_banner.hide()
            self._update_state()

    def _on_update_found(self, info: update.UpdateInfo) -> None:
        self._remember_update(info)
        self._record_update_check()
        self._show_update(info)

    def _on_update_later(self) -> None:
        self._update_info = None
        self._update_state()

    def _on_update_skip(self, version: str) -> None:
        self.settings.update_skipped_version = version
        self.settings.save()
        self._update_info = None
        self._update_state()

    def apply_appearance(self) -> None:
        theme.set_appearance(self.settings.appearance)
        theme.apply(QApplication.instance())
        self.refresh_theme()

    def refresh_theme(self) -> None:
        for b in (
            self.sidebar_btn,
            self.back_btn,
            self.nav_btn,
            self.find_btn,
            self.marker_btn,
            self.marker_menu_btn,
            self.settings_btn,
            self.inspector_btn,
            self.page_prev_btn,
            self.page_next_btn,
            self.zoom_in_btn,
            self.zoom_out_btn,
            self.fit_btn,
            self.fit_page_btn,
            self.find_bar.prev_btn,
            self.find_bar.next_btn,
            self.find_bar.close_btn,
            self.banner._close,
        ):
            refresh_icon(b)
        self._search_icon.setIcon(icons.icon("search", theme.current().secondary, 16))
        self.library_view.refresh_theme()
        self.refresh_engine_status()
        for view in (self.preview.original, self.preview.translated):
            view.viewport().update()

    # -- ドラッグ＆ドロップ ------------------------------------------------------

    @staticmethod
    def _paths_from_event(event) -> list[Path]:
        md = event.mimeData()
        out = []
        if md.hasUrls():
            for url in md.urls():
                if not url.isLocalFile():
                    continue
                p = Path(url.toLocalFile())
                if p.is_dir() or p.suffix.lower() == ".pdf":
                    out.append(p)
        return out

    def dragEnterEvent(self, event) -> None:
        if self._paths_from_event(event):
            event.acceptProposedAction()
            self.library_view.set_drag_active(True)

    def dragLeaveEvent(self, event) -> None:
        self.library_view.set_drag_active(False)

    def dropEvent(self, event) -> None:
        self.library_view.set_drag_active(False)
        paths = self._paths_from_event(event)
        if paths:
            event.acceptProposedAction()
            # 読書画面へのドロップも、ライブラリ画面へのドロップも同じく「追加」。1 本なら開く
            self.add_files(paths)

    # -- ウィンドウ ---------------------------------------------------------

    def _restore_window(self) -> None:
        geo = self.settings.window.get("geometry")
        if geo:
            self.restoreGeometry(QByteArray.fromBase64(geo.encode()))
        else:
            self.resize(1320, 860)
        self.inspector_btn.setChecked(self.settings.window.get("inspector", True))
        self.sidebar_btn.setChecked(self.settings.window.get("sidebar", True))
        self.nav_btn.setChecked(self.settings.window.get("nav_pane", False))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._startup_done:
            self._startup_done = True
            QTimer.singleShot(0, self._startup_update_check)
        if self.library_view.paper_count() == 0:
            self.library_view.empty_add_btn.setFocus()
        else:
            self.library_view.table.setFocus()

    def quit_app(self) -> None:
        """メニューの「終了」。macOS でも、ウィンドウを隠さずに終了する。"""
        self._quitting = True
        self.close()
        if not self._finalized:  # 確認で「キャンセル」を選んだ
            self._quitting = False

    def _hides_on_close(self, event) -> bool:
        """macOS の赤い丸（閉じる）は、ウィンドウを隠すだけでアプリは終了しない（Cmd+Q・Dock の「終了」で終了する）。

        赤い丸の操作だけが spontaneous な閉じる要求で、メニューや Cmd+Q・Dock の「終了」は、そうでない要求になる。
        翻訳・同期・全文検索の処理は、ウィンドウを隠しても続く。
        """
        return (
            _is_mac()
            and event.spontaneous()
            and not self._quitting
            and not self._library_lost
        )

    def closeEvent(self, event) -> None:
        if self._hides_on_close(event):
            event.ignore()
            self._save_state()
            self.hide()
            return
        if self._busy():
            waiting = len(self.queue.pending())
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setText("翻訳を中止して終了しますか？")
            note = f"待機中の {waiting} 件の翻訳は破棄されます。" if waiting else ""
            box.setInformativeText(note + "翻訳済みの段落はキャッシュに保存されているため、次回は続きから翻訳できます。")
            quit_btn = box.addButton("終了", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
            plain_box(box).exec()
            if box.clickedButton() is not quit_btn:
                event.ignore()
                return
        self.finalize()
        super().closeEvent(event)
        # macOS では、最後のウィンドウを閉じても終了しない設定にしているので、ここで終わらせる。
        # その場では呼ばず、イベントループに戻ってから呼ぶ。Dock の「終了」やログアウトでは、すでにアプリの終了の
        # 途中でここに来る。その中で quit を重ねて呼ぶと、Cocoa が後片付けの前にプロセスを終わらせ、落ちる（SIGSEGV）
        QTimer.singleShot(0, QApplication.quit)

    def _save_state(self) -> None:
        """ノート・ウィンドウの位置・読んでいた位置を保存する（隠すときと終了のときに呼ぶ）。"""
        if not self._library_lost:  # ライブラリを開き直せなかったときは、閉じた DB に書かない
            self.side_panel.flush_note()
            self.library_view.side_panel.flush_note()
        self.settings.window = {
            "geometry": bytes(self.saveGeometry().toBase64()).decode(),
            "inspector": self.inspector_btn.isChecked(),
            "sidebar": self.sidebar_btn.isChecked(),
            "nav_pane": self.nav_btn.isChecked(),
        }
        self._remember_reading()
        self.settings.save()

    def finalize(self) -> None:
        """終了の後始末。翻訳を止め、保存して、同期と全文検索を閉じる。2 回目からは何もしない。

        ウィンドウを隠したまま Dock の「終了」で終わるときは、closeEvent が呼ばれないので、アプリの終了後にも呼ぶ。
        """
        if self._finalized:
            return
        self._finalized = True
        if self._busy():
            self.queue.cancel_all()
        self._save_state()
        self._unlisten()
        self.sync.close()
        self.fulltext.close()
        self.bib_export.close()

    def show_again(self) -> None:
        """Dock のアイコンを押したときなど、隠れているウィンドウを出す。"""
        if self._finalized or self._quitting or self.isVisible():
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()


def _is_mac() -> bool:
    return sys.platform == "darwin"


def _elide(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def write_file_atomic(target: Path, data: bytes) -> None:
    """同じフォルダの一時ファイルに書いてから置き換える（書いている途中で失敗しても、元のファイルを壊さない）。"""
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _collect_pdfs(paths: list[Path]) -> list[Path]:
    """ファイルはそのまま、フォルダは中の PDF をすべて（下のフォルダも含めて）集める。"""
    out: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        if p.is_dir():
            found = sorted(q for q in p.rglob("*") if q.suffix.lower() == ".pdf" and q.is_file() and not q.name.startswith("."))
        elif p.suffix.lower() == ".pdf":
            found = [p]
        else:
            found = []
        for q in found:
            r = q.resolve()
            if r not in seen:
                seen.add(r)
                out.append(q)
    return out


def _add_failure_reason(err: BaseException) -> str:
    """論文を追加できなかった理由の短い言い方（複数のファイルをまとめて追加したときの一覧に使う）。"""
    if isinstance(err, EncryptedDocumentError):
        return "パスワードで保護されています"
    if isinstance(err, DocumentError):
        return "壊れているか、PDF ではありません"
    return "読み込めませんでした"


def _failure_summary(errors: list[tuple[str, str]], names: int = 2) -> str:
    """「理由: ファイル名、ファイル名 など」を理由ごとにまとめる。"""
    groups: dict[str, list[str]] = {}
    for name, reason in errors:
        groups.setdefault(reason, []).append(name)
    return "／".join(
        f"{reason}: {'、'.join(_elide(n, 40) for n in found[:names])}{' など' if len(found) > names else ''}"
        for reason, found in groups.items()
    )
