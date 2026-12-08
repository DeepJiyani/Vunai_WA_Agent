"""Loading and checking migration files (U13); no database needed."""

from pathlib import Path

import pytest

from app.db.migrate import MIGRATIONS_DIR, MigrationError, checksum, load_migrations


def write(directory: Path, files: dict[str, str]) -> Path:
    for name, sql in files.items():
        (directory / name).write_text(sql, encoding="utf-8")
    return directory


def test_files_are_sorted_by_number(tmp_path: Path) -> None:
    write(tmp_path, {"010_late.sql": "SELECT 10;", "002_early.sql": "SELECT 2;", "001_a.sql": ""})
    assert [m.label for m in load_migrations(tmp_path)] == ["001_a", "002_early", "010_late"]


@pytest.mark.parametrize(
    "bad_name", ["1_short.sql", "001-dash.sql", "001_Upper.sql", "001_x.txt", "notes.md"]
)
def test_badly_named_file_is_rejected(tmp_path: Path, bad_name: str) -> None:
    write(tmp_path, {"001_ok.sql": "", bad_name: ""})
    with pytest.raises(MigrationError, match="NNN_name.sql"):
        load_migrations(tmp_path)


def test_repeated_number_is_rejected(tmp_path: Path) -> None:
    write(tmp_path, {"001_one.sql": "", "001_two.sql": ""})
    with pytest.raises(MigrationError, match="also used"):
        load_migrations(tmp_path)


def test_checksum_ignores_line_endings() -> None:
    assert checksum("A;\r\nB;\r\n") == checksum("A;\nB;\n") == checksum("A;\rB;\r")
    assert checksum("A;\n") != checksum("B;\n")


def test_real_migration_folder_is_valid() -> None:
    migrations = load_migrations(MIGRATIONS_DIR)
    assert migrations[0].label == "001_extensions"
