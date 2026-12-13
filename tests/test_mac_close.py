"""macOS では、赤い丸（閉じる）でウィンドウを隠すだけで、アプリは終了しない。Cmd+Q・メニューの「終了」で終了する。"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from tests.test_gui import window  # noqa: E402, F401


class _Event:
    def __init__(self, spontaneous: bool):
        self._s = spontaneous
        self.ignored = False

    def spontaneous(self) -> bool:
        return self._s

    def ignore(self) -> None:
        self.ignored = True


@pytest.fixture()
def mac(monkeypatch):
    monkeypatch.setattr("spectra.ui.main_window._is_mac", lambda: True)


def test_red_button_hides_the_window_on_mac(window, mac):  # noqa: F811
    app, w = window
    ev = _Event(spontaneous=True)
    w.closeEvent(ev)
    assert ev.ignored and not w.isVisible()
    assert not w._finalized  # 翻訳・同期は続く（後始末はしない）


def test_quit_requests_are_not_hidden(window, mac):  # noqa: F811
    app, w = window
    assert w._hides_on_close(_Event(spontaneous=True))
    assert not w._hides_on_close(_Event(spontaneous=False))  # Cmd+Q・Dock の「終了」
    w._quitting = True
    assert not w._hides_on_close(_Event(spontaneous=True))  # メニューの「終了」


def test_other_platforms_close_normally(window, monkeypatch):  # noqa: F811
    app, w = window
    monkeypatch.setattr("spectra.ui.main_window._is_mac", lambda: False)
    assert not w._hides_on_close(_Event(spontaneous=True))


def test_hidden_window_is_shown_again(window, mac):  # noqa: F811
    app, w = window
    w.closeEvent(_Event(spontaneous=True))
    assert not w.isVisible()
    w.show_again()
    assert w.isVisible()


def test_finalize_runs_once_and_saves_state(window, mac):  # noqa: F811
    app, w = window
    w.closeEvent(_Event(spontaneous=True))  # 隠すときも、設定を保存する
    assert w.settings.window.get("geometry")
    w.finalize()
    assert w._finalized
    w.finalize()  # 2 回目は何もしない
    w.show_again()  # 終了の後始末のあとは、出さない
    assert not w.isVisible()


def test_close_for_quit_defers_quitting_to_the_event_loop(window, mac, monkeypatch):  # noqa: F811
    """Dock の「終了」は、アプリの終了の途中で閉じる要求を送る。その中で quit を重ねて呼ぶと、macOS では落ちる。"""
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QApplication

    app, w = window
    calls = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: calls.append("quit")))
    w.closeEvent(QCloseEvent())  # spontaneous でない閉じる要求（Cmd+Q・Dock の「終了」）
    assert w._finalized
    assert calls == []  # 閉じる処理の中では、まだ呼ばない
    app.processEvents()
    assert calls == ["quit"]  # イベントループに戻ってから終了する
