"""リポジトリ全体のテストの共通の設定（tests/ の外に置いたテストにも効かせる）。

どこからテストを走らせても、Spectra のデータの置き場所（SPECTRA_HOME）を使い捨ての一時フォルダにする。
本体の側でも、テストの中で SPECTRA_HOME が一時フォルダの下でなければ止める（spectra.config.paths）。
"""

import pytest


@pytest.fixture(autouse=True)
def _isolate_user_data(tmp_path_factory, monkeypatch):
    """テストが利用者の設定・ライブラリ・キャッシュ・ログ・API キー（キーチェーン）に触れないようにする。"""
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path_factory.mktemp("spectra-home")))
    monkeypatch.setenv("SPECTRA_NO_UPDATE_CHECK", "1")  # 起動時の更新の確認（GitHub への通信と問い合わせの画面）を止める
    for var in ("SPECTRA_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
