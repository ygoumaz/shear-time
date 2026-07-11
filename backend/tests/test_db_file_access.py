"""Unit tests for the Fly_Database file-access startup check.

app._validate_database_file_access(database_uri) is a no-op for non-sqlite
URIs, and for sqlite:/// URIs raises RuntimeError naming the file path
when the target directory does not exist or is not writable
(Requirement 5.4).

_Requirements: 5.4_
"""
import os

import pytest

from app import _validate_database_file_access


def test_non_sqlite_uri_is_a_no_op():
    """A non-sqlite (e.g. postgresql://) URI is not checked for file
    access and does not raise."""
    _validate_database_file_access("postgresql://user:pass@localhost:5432/mydb")


def test_sqlite_uri_with_missing_directory_raises(tmp_path):
    """A sqlite:/// URI pointing at a file inside a directory that does
    not exist raises RuntimeError naming the path."""
    missing_dir = tmp_path / "does-not-exist"
    db_path = missing_dir / "barber.db"
    database_uri = f"sqlite:///{db_path}"

    with pytest.raises(RuntimeError) as exc_info:
        _validate_database_file_access(database_uri)

    assert "Fly_Database file is not accessible" in str(exc_info.value)
    assert str(db_path) in str(exc_info.value)


def test_sqlite_uri_with_non_writable_directory_raises(tmp_path, monkeypatch):
    """A sqlite:/// URI pointing at a directory that exists but is not
    writable raises RuntimeError.

    Real filesystem permission bits are unreliable to set up cross
    platform (notably on Windows), so non-writability is simulated by
    monkeypatching os.access to return False.
    """
    db_path = tmp_path / "barber.db"
    database_uri = f"sqlite:///{db_path}"

    monkeypatch.setattr(os, "access", lambda *args, **kwargs: False)

    with pytest.raises(RuntimeError) as exc_info:
        _validate_database_file_access(database_uri)

    assert "Fly_Database file is not accessible" in str(exc_info.value)
    assert str(db_path) in str(exc_info.value)


def test_sqlite_uri_with_writable_directory_does_not_raise(tmp_path):
    """A sqlite:/// URI pointing at a directory that exists and is
    writable (a real writable temp directory) does not raise."""
    db_path = tmp_path / "barber.db"
    database_uri = f"sqlite:///{db_path}"

    _validate_database_file_access(database_uri)
