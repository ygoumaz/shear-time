"""Unit test simulating a database migration failure at startup.

Design context (see design.md): on fly.io, `flask db upgrade` is executed
as the `release_command` in `backend/fly.toml`. fly.io runs the
release_command as a separate, one-off Machine step that must exit zero
*before* the app's serving Machine is created. If the release_command
exits non-zero, flyctl aborts the deploy and the serving Machine is never
started (this is fly.io's built-in release_command mechanism, not
application code in this repo).

There is no code path in `backend/app.py` (or elsewhere) that itself
invokes `flask db upgrade` as part of `create_app()` or request serving,
so this test exercises the actual `flask db upgrade` Flask-Migrate CLI
command in isolation, against a database engineered to make Alembic fail
to resolve the migration chain (a sqlite file whose `alembic_version`
table points at a revision that does not exist under
`backend/migrations/versions/`).

Because the test only ever invokes `flask db upgrade` as a standalone
subprocess -- never the full app or a request-serving process -- a
non-zero exit code from that subprocess is, by construction, a case where
no serving process runs. This mirrors exactly what fly.io's
release_command guarantees in production: a failing `flask db upgrade`
never leads to a serving Machine starting.

_Requirements: 3.4_
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _seed_bad_alembic_version(db_path: Path, bogus_revision: str) -> None:
    """Create a sqlite file with an alembic_version table pointing at a
    revision id that does not exist in migrations/versions, forcing
    Alembic to fail to resolve the migration chain on upgrade."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.execute(
            "INSERT INTO alembic_version (version_num) VALUES (?)",
            (bogus_revision,),
        )
        conn.commit()
    finally:
        conn.close()


def test_flask_db_upgrade_fails_on_unresolvable_revision(tmp_path):
    """`flask db upgrade` exits non-zero when the database's recorded
    alembic revision does not exist in the migration chain (e.g. a bad
    revision), simulating a migration failure at startup.

    This exercises the same command fly.io runs as its release_command.
    Because flyctl only starts the serving Machine after the
    release_command exits zero, a non-zero exit here demonstrates the
    scenario in which the serving Machine (and thus request serving)
    never starts (Requirement 3.4).
    """
    db_path = tmp_path / "broken.db"
    bogus_revision = "doesnotexist12"
    _seed_bad_alembic_version(db_path, bogus_revision)

    env = os.environ.copy()
    env["FLASK_APP"] = "app"
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    env["CORS_ALLOWED_ORIGINS"] = "https://example.com"

    result = subprocess.run(
        [sys.executable, "-m", "flask", "db", "upgrade"],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert bogus_revision in output
