"""OS ごとの標準ディレクトリ。環境変数 SPECTRA_HOME で一括変更できる（テスト・ポータブル運用向け）。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from platformdirs import PlatformDirs

from .. import APP_NAME

_dirs = PlatformDirs(APP_NAME, appauthor=False, roaming=True)


def under_test() -> bool:
    """テスト（pytest）の中で動いている。"""
    return "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ


def _home() -> Path | None:
    value = os.environ.get("SPECTRA_HOME")
    home = Path(value) if value else None
    if under_test():
        _check_test_home(home)
    return home


def _check_test_home(home: Path | None) -> None:
    """テストの中では、利用者の本物のデータ（設定・ライブラリ・キャッシュ・ログ・端末の情報）に触れないよう、
    SPECTRA_HOME が一時フォルダの下でなければ止める。外す方法は用意しない（tests/ の外に置いたテストで、
    conftest の SPECTRA_HOME が効かず、本物の置き場所に書き込んだことがある）。
    """
    if home is None:
        raise RuntimeError(
            "テストの中で SPECTRA_HOME が設定されていません。利用者の本物のデータに書き込まないよう止めました"
            "（リポジトリの conftest.py が効く場所でテストを走らせるか、SPECTRA_HOME を一時フォルダにしてください）。"
        )
    temp = Path(tempfile.gettempdir()).resolve()
    resolved = home.expanduser().resolve()
    if not resolved.is_relative_to(temp):
        raise RuntimeError(
            f"テストの中の SPECTRA_HOME（{home}）が一時フォルダ（{temp}）の下にありません。"
            "利用者の本物のデータに書き込まないよう止めました。"
        )


def config_dir() -> Path:
    home = _home()
    return home / "config" if home else Path(_dirs.user_config_dir)


def data_dir() -> Path:
    home = _home()
    return home / "data" if home else Path(_dirs.user_data_dir)


def cache_dir() -> Path:
    home = _home()
    return home / "cache" if home else Path(_dirs.user_cache_dir)


def log_dir() -> Path:
    home = _home()
    return home / "logs" if home else Path(_dirs.user_log_dir)


def settings_file() -> Path:
    return config_dir() / "settings.json"


def translation_cache_file() -> Path:
    return cache_dir() / "translations.sqlite3"


def fulltext_index_file() -> Path:
    """論文の本文の索引（全文検索）。ライブラリの外に置く派生データで、同期・バックアップしない。"""
    return cache_dir() / "fulltext.sqlite3"


def fonts_dir() -> Path:
    return data_dir() / "fonts"


def library_dir() -> Path:
    return data_dir() / "library"


def device_file() -> Path:
    """この端末の ID（同期で使う）。"""
    return config_dir() / "device.json"
