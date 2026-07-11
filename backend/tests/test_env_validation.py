"""Unit tests for required environment variable validation at startup.

app._validate_required_env_vars() checks that each variable in
REQUIRED_ENV_VARS (DATABASE_URL, CORS_ALLOWED_ORIGINS) is set and
non-empty, raising RuntimeError naming the first missing/empty variable
otherwise (Requirement 3.6).

_Requirements: 3.6_
"""
import pytest

from app import _validate_required_env_vars


def test_missing_database_url_raises_with_variable_name(monkeypatch):
    """When DATABASE_URL is missing (and CORS_ALLOWED_ORIGINS is set),
    validation raises RuntimeError naming DATABASE_URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")

    with pytest.raises(RuntimeError) as exc_info:
        _validate_required_env_vars()

    assert "DATABASE_URL" in str(exc_info.value)


def test_missing_cors_allowed_origins_raises_with_variable_name(monkeypatch):
    """When CORS_ALLOWED_ORIGINS is missing (and DATABASE_URL is set),
    validation raises RuntimeError naming CORS_ALLOWED_ORIGINS."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/mydb")
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        _validate_required_env_vars()

    assert "CORS_ALLOWED_ORIGINS" in str(exc_info.value)


def test_empty_database_url_raises_with_variable_name(monkeypatch):
    """An empty-string DATABASE_URL is treated the same as missing."""
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")

    with pytest.raises(RuntimeError) as exc_info:
        _validate_required_env_vars()

    assert "DATABASE_URL" in str(exc_info.value)


def test_empty_cors_allowed_origins_raises_with_variable_name(monkeypatch):
    """An empty-string CORS_ALLOWED_ORIGINS is treated the same as missing."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/mydb")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "")

    with pytest.raises(RuntimeError) as exc_info:
        _validate_required_env_vars()

    assert "CORS_ALLOWED_ORIGINS" in str(exc_info.value)


def test_both_vars_set_does_not_raise(monkeypatch):
    """When both required variables are set and non-empty, no exception
    is raised."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/mydb")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")

    _validate_required_env_vars()
