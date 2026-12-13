"""SyncController.paused: 統合などの間、裏の同期を止める（実行中の同期は終わるまで待ち、抜けたら同期する）。"""

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")


class GateEngine:
    """sync_now が gate を待つだけの合成のエンジン（同期フォルダに触らない）。"""

    def __init__(self):
        self.gate = threading.Event()
        self.started = threading.Event()
        self.calls = 0

    def add_remote_listener(self, _fn):
        return lambda: None

    def sync_now(self, cancel=None):
        self.calls += 1
        self.started.set()
        self.gate.wait(5)
        return None

    def close(self):
        pass


@pytest.fixture()
def controller(tmp_path):
    from spectra.config.settings import Settings
    from spectra.library import Library
    from spectra.ui.app import create_app
    from spectra.ui.sync_controller import SyncController

    app = create_app([])
    lib = Library(tmp_path / "lib")
    engine = GateEngine()
    settings = Settings(engine="dummy", metadata_lookup=False, sync_enabled=True, sync_folder=str(tmp_path / "cloud"))
    c = SyncController(settings, lib, lambda _settings, _library: engine)
    yield app, c, engine
    engine.gate.set()
    c.close()
    lib.close()


def _pump(app, until, seconds=5):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


def test_paused_waits_for_a_running_sync_and_syncs_afterwards(controller):
    app, c, engine = controller
    assert engine.started.wait(5) and c._running  # configure で始まった同期が、gate で止まっている
    threading.Timer(0.2, engine.gate.set).start()
    with c.paused(wait=5):
        assert c._sync_done.is_set()  # 実行中の同期が終わってから入る
        calls = engine.calls
        c.sync_now()  # 一時停止の間は、同期を始めない
        assert engine.calls == calls
    assert _pump(app, lambda: engine.calls > calls)  # 抜けたら同期する


def test_paused_refuses_when_the_sync_does_not_finish(controller):
    from spectra.ui.sync_controller import SyncBusy

    _, c, engine = controller
    assert engine.started.wait(5)
    ran = []
    with pytest.raises(SyncBusy), c.paused(wait=0.1):
        ran.append(True)
    assert ran == [] and c._paused == 0
