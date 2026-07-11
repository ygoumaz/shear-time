"""Unit tests for Config.SQLALCHEMY_DATABASE_URI wiring.

Config reads os.getenv('DATABASE_URL', ...) at module-import time, so each
test reloads the `config` module under a controlled environment to observe
the value freshly computed from the current os.environ.

_Requirements: 3.2, 5.1, 5.2_
"""
import importlib
import os

import config as config_module


def _reload_config_with_env(monkeypatch, database_url):
    """Reload the config module with DATABASE_URL set to the given value.

    If database_url is None, DATABASE_URL is removed from the environment
    entirely so the fallback default is exercised.
    """
    if database_url is None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DATABASE_URL", database_url)

    return importlib.reload(config_module)


def test_database_uri_reflects_database_url_when_set(monkeypatch):
    """When DATABASE_URL is set, SQLALCHEMY_DATABASE_URI reflects it."""
    reloaded = _reload_config_with_env(
        monkeypatch, "postgresql://user:pass@localhost:5432/mydb"
    )

    assert (
        reloaded.Config.SQLALCHEMY_DATABASE_URI
        == "postgresql://user:pass@localhost:5432/mydb"
    )


def test_database_uri_falls_back_to_sqlite_default_when_unset(monkeypatch):
    """When DATABASE_URL is unset, SQLALCHEMY_DATABASE_URI falls back to the
    existing SQLite default."""
    reloaded = _reload_config_with_env(monkeypatch, None)

    assert reloaded.Config.SQLALCHEMY_DATABASE_URI == "sqlite:///barber.db"


def teardown_module(module):
    """Restore the config module to reflect the real environment after this
    module's tests are done, so later-imported modules see a consistent
    Config."""
    importlib.reload(config_module)
