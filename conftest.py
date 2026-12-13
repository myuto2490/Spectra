"""リポジトリ全体のテストの共通の設定（tests/ の外に置いたテストにも効かせる）。

どこからテストを走らせても、Spectra のデータの置き場所（SPECTRA_HOME）を使い捨ての一時フォルダにする。
本体の側でも、テストの中で SPECTRA_HOME が一時フォルダの下でなければ止める（spectra.config.paths）。

- pytest_configure: テストを集める前に、セッション全体の一時フォルダを SPECTRA_HOME にする。モジュール・クラスの
  範囲のフィクスチャ（create_app → Settings.load など）は、関数の範囲の自動フィクスチャより先に動くので、それらも
  この一時フォルダを使う。元から SPECTRA_HOME があっても（本物の置き場所でも）、上書きする。
- _isolate_user_data: テストごとに、さらに別の一時フォルダへ切り替える（テストどうしが影響しないように）。
"""

import os
import shutil
import tempfile

import pytest

_SESSION_ENV = ("SPECTRA_HOME", "SPECTRA_NO_UPDATE_CHECK")
_saved: dict[str, str | None] = {}
_session_home: str | None = None


def pytest_configure(config):
    global _session_home
    for name in _SESSION_ENV:
        _saved[name] = os.environ.get(name)
    _session_home = tempfile.mkdtemp(prefix="spectra-test-home-")
    os.environ["SPECTRA_HOME"] = _session_home
    os.environ["SPECTRA_NO_UPDATE_CHECK"] = "1"


def pytest_unconfigure(config):
    for name, value in _saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    if _session_home:
        shutil.rmtree(_session_home, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_user_data(tmp_path_factory, monkeypatch):
    """テストが利用者の設定・ライブラリ・キャッシュ・ログ・API キー（キーチェーン）に触れないようにする。"""
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path_factory.mktemp("spectra-home")))
    monkeypatch.setenv("SPECTRA_NO_UPDATE_CHECK", "1")  # 起動時の更新の確認（GitHub への通信と問い合わせの画面）を止める
    for var in ("SPECTRA_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
