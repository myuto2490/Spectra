"""テストが利用者の本物のデータ（~/Library/Application Support/Spectra など）に書き込まないためのガード。"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

from spectra.config import paths

ROOT = Path(__file__).resolve().parent.parent
RESOLVERS = (
    paths.config_dir, paths.data_dir, paths.cache_dir, paths.log_dir, paths.settings_file, paths.library_dir,
    paths.translation_cache_file, paths.fulltext_index_file, paths.fonts_dir, paths.device_file,
)


def test_the_conftest_puts_the_data_in_a_temporary_folder():
    home = Path(os.environ["SPECTRA_HOME"]).resolve()
    assert home.is_relative_to(Path(tempfile.gettempdir()).resolve())
    assert paths.under_test()
    for resolve in RESOLVERS:
        assert resolve().resolve().is_relative_to(home), resolve.__name__


@pytest.mark.parametrize("resolve", RESOLVERS, ids=lambda f: f.__name__)
def test_every_location_refuses_without_spectra_home(monkeypatch, resolve):
    monkeypatch.delenv("SPECTRA_HOME")
    with pytest.raises(RuntimeError, match="SPECTRA_HOME"):
        resolve()


def test_a_home_outside_the_temporary_folder_is_refused(monkeypatch):
    monkeypatch.setenv("SPECTRA_HOME", str(Path.home() / "spectra-should-not-be-used"))
    with pytest.raises(RuntimeError, match="一時フォルダ"):
        paths.library_dir()
    assert not (Path.home() / "spectra-should-not-be-used").exists()


def test_a_home_that_escapes_the_temporary_folder_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path / ".." / ".." / ".." / ".." / ".." / ".." / ".." / "x"))
    with pytest.raises(RuntimeError):
        paths.config_dir()


def test_a_home_inside_the_temporary_folder_is_used(monkeypatch, tmp_path):
    monkeypatch.setenv("SPECTRA_HOME", str(tmp_path / "home"))
    assert paths.library_dir() == tmp_path / "home" / "data" / "library"


def test_the_key_store_does_not_use_the_real_keychain_in_tests(monkeypatch):
    from spectra.config.secrets import SecretStore

    monkeypatch.setattr(paths, "_check_test_home", lambda home: None)  # SPECTRA_HOME の確認とは別に確かめる
    monkeypatch.delenv("SPECTRA_HOME")
    store = SecretStore(fallback_file=Path(tempfile.mkdtemp()) / "credentials.json")
    assert store._keyring is None


def _run_pytest(test_file: Path, cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("SPECTRA_HOME", "PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), env.get("PYTHONPATH", "")])
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-o", "addopts=", "-q", "-p", "no:cacheprovider"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
    )


PROBE = textwrap.dedent(
    """
    import os, tempfile
    from pathlib import Path

    from spectra.config import paths

    def test_probe():
        home = Path(os.environ["SPECTRA_HOME"]).resolve()
        assert home.is_relative_to(Path(tempfile.gettempdir()).resolve())
        assert paths.library_dir().resolve().is_relative_to(home)
    """
)


@pytest.mark.parametrize("cwd", ["root", "tests", "folder"])
def test_a_test_outside_tests_gets_a_temporary_home(cwd):
    """tests/ の外（リポジトリの中の別のフォルダ）に置いたテストにも、ルートの conftest.py が効く。"""
    folder = Path(tempfile.mkdtemp(prefix="tmp-guard-", dir=ROOT))
    try:
        probe = folder / "test_probe_outside.py"
        probe.write_text(PROBE, encoding="utf-8")
        result = _run_pytest(probe, {"root": ROOT, "tests": ROOT / "tests", "folder": folder}[cwd])
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1 passed" in result.stdout
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_a_test_outside_the_repository_is_stopped_by_the_guard(tmp_path):
    """リポジトリの外のテストには conftest.py が効かないが、本体のガードで止まる（本物の置き場所に書かない）。"""
    probe = tmp_path / "test_probe_elsewhere.py"
    probe.write_text(
        textwrap.dedent(
            """
            import pytest
            from spectra.config import paths

            def test_probe():
                with pytest.raises(RuntimeError, match="SPECTRA_HOME"):
                    paths.library_dir()
            """
        ),
        encoding="utf-8",
    )
    result = _run_pytest(probe, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


MODULE_PROBE = textwrap.dedent(
    """
    import os, tempfile
    from pathlib import Path

    import pytest

    from spectra.config import paths

    @pytest.fixture(scope="module")
    def early():
        # モジュールの範囲のフィクスチャは、関数の範囲の自動フィクスチャより先に動く（create_app → Settings.load など）
        return paths.settings_file()

    def test_probe(early):
        temp = Path(tempfile.gettempdir()).resolve()
        assert early.resolve().is_relative_to(temp)
    """
)


def test_module_scoped_fixtures_also_get_a_temporary_home(tmp_path):
    """CI と同じく SPECTRA_HOME の無い環境で、ルートから pytest を走らせても、モジュールの範囲のフィクスチャが止まらない。"""
    folder = Path(tempfile.mkdtemp(prefix="tmp-guard-", dir=ROOT))
    try:
        probe = folder / "test_probe_module.py"
        probe.write_text(MODULE_PROBE, encoding="utf-8")
        result = _run_pytest(probe, ROOT)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1 passed" in result.stdout
    finally:
        shutil.rmtree(folder, ignore_errors=True)
