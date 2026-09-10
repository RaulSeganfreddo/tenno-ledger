import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

RUNTIME_MODULES = ("PySide6", "requests", "sqlite3", "lzma")


def test_python_version_meets_project_floor() -> None:
    assert sys.version_info >= (3, 14), (
        f"Tenno Ledger requires Python 3.14+, found {sys.version_info}"
    )


def test_runtime_modules_import() -> None:
    for module_name in RUNTIME_MODULES:
        __import__(module_name)


def test_package_entry_point_prints_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "tenno_ledger", "--version"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    from tenno_ledger import config

    assert result.stdout.strip() == f"Tenno Ledger {config.APP_VERSION}"
