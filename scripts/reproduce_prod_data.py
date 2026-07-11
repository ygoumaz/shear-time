"""Orchestration script for reproducing Production_Database into Fly_Database.

# Feature: fly-io-migration, Requirement 6: Production Data Reproduction

This script implements the seven-step data reproduction procedure described in
the design document ("Data reproduction procedure"). Since Production_Database
is PostgreSQL and Fly_Database is a SQLite file, a binary ``pg_dump``/
``pg_restore`` flow cannot be used end to end. Instead this script reads every
row from Production_Database over SQLAlchemy and writes it into a *new* SQLite
file using the same ``backend/models.py`` mapped tables (``Customer``,
``Appointment``), so column types and constraints are handled by the ORM's
table metadata rather than by hand-translating PostgreSQL's dump format.

Procedure (see :func:`reproduce`):

1. Open a **read-only** connection to Production_Database. Any statement sent
   to the Production_Database engine is passed through the write-guard
   classifier (:func:`scripts.write_guard.enforce_read_only`) via a
   ``before_cursor_execute`` event listener *before* it reaches the database,
   so any non-read-only statement raises
   :class:`~scripts.write_guard.WriteAttemptError` and aborts the procedure
   without touching production. This structurally satisfies Requirement 6
   Acceptance Criteria 6 and 7 rather than relying on runtime detection of a
   completed write. The guard is attached ONLY to the production engine; the
   new-file engine (which legitimately runs ``CREATE TABLE``/``INSERT``) is
   left unguarded.
2. Read all ``Customer`` rows, then all ``Appointment`` rows (foreign-key-safe
   order), recording ``expected_counts`` per table.
3. Write the rows into a NEW, empty SQLite file (``<live_path>.new``), never
   the live file: create the schema there via ``db.metadata.create_all`` bound
   to a separate engine, then bulk-insert the rows preserving primary keys so
   ``Appointment.customer_id`` foreign keys stay valid (customers first).
4. Count the rows in the new file and run
   :func:`scripts.verification.verify_row_counts`.
5. On a row-count mismatch, print each ``TableMismatch`` to stderr, delete the
   incomplete new file, and exit non-zero WITHOUT touching the live file.
6. On a match, run the content-level sampling check: for each table, fetch
   ``sample_size(row_count)`` rows ordered by primary key from both the new
   file and Production_Database and compare them field by field.
7. Only once both checks pass, atomically ``os.replace()`` the live file with
   the new file (atomic on the same filesystem/volume).

The core logic lives in :func:`reproduce`, which returns a process exit code so
it can be called directly by the integration test (task 5.8) against temporary
files. The ``if __name__ == "__main__"`` wrapper reads the production
connection string and target file path from the ``PROD_DATABASE_URL`` and
``FLY_DATABASE_PATH`` environment variables (or ``--prod-url`` /
``--live-db-path`` arguments) and calls :func:`reproduce`.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# --- Robust import path setup -------------------------------------------------
# This module lives in ``scripts/`` and depends on the mapped tables defined in
# ``backend/models.py`` and on its sibling helper modules ``write_guard`` and
# ``verification``. Add both directories to ``sys.path`` so the script works
# whether it is run as ``python scripts/reproduce_prod_data.py`` or imported as
# ``from scripts.reproduce_prod_data import reproduce`` (as task 5.8 does).
_SCRIPTS_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _SCRIPTS_DIR.parent
_BACKEND_DIR = _ROOT_DIR / "backend"
for _p in (str(_BACKEND_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from alembic.runtime.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine, event, func, insert, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from models import Appointment, Customer, db  # noqa: E402
from verification import sample_size, verify_row_counts  # noqa: E402
from write_guard import WriteAttemptError, enforce_read_only  # noqa: E402

__all__ = ["reproduce"]

# Foreign-key-safe order: Customer must be written before Appointment because
# Appointment.customer_id references Customer.id.
_TABLES_FK_ORDER = (Customer.__table__, Appointment.__table__)

# The Alembic migrations directory backing backend/models.py's schema. Used to
# stamp the new SQLite file with the current head revision (see
# ``_stamp_alembic_head``) so ``flask db upgrade`` on the deployed Machine sees
# the schema as already up to date instead of trying to recreate tables that
# ``db.metadata.create_all`` already created.
_MIGRATIONS_DIR = _BACKEND_DIR / "migrations"


def _stamp_alembic_head(engine: Engine) -> None:
    """Write an ``alembic_version`` row recording the current head revision.

    ``_write_new_file`` creates the schema via ``db.metadata.create_all``,
    which bypasses Alembic entirely, so the new file has every table but no
    ``alembic_version`` row. Without this stamp, the backend's boot command
    (``flask db upgrade``) would try to replay every migration from scratch
    against a file that already has the tables, failing with
    ``OperationalError: table ... already exists``.

    This uses Alembic's ``MigrationContext.stamp`` directly against ``engine``
    -- the same primitive ``flask db stamp`` calls -- rather than resolving a
    hardcoded revision id, so it stays correct automatically as new migrations
    are added to ``backend/migrations/versions`` in the future. It does not
    require a Flask application context (unlike ``backend/migrations/env.py``,
    which is only exercised by ``flask db`` commands, not by this helper).
    """
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    with engine.begin() as conn:
        context = MigrationContext.configure(conn)
        context.stamp(script, "head")


def _attach_write_guard(engine: Engine) -> None:
    """Route every statement sent to ``engine`` through the write-guard.

    The listener runs :func:`enforce_read_only` *before* the cursor executes
    the statement, so a non-read-only statement raises
    :class:`WriteAttemptError` and the statement never reaches
    Production_Database (Requirement 6 Acceptance Criteria 6 and 7).
    """

    @event.listens_for(engine, "before_cursor_execute")
    def _guard(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        enforce_read_only(statement)


def _read_all_rows(prod_engine: Engine) -> dict[str, list[dict]]:
    """Read all rows for each mapped table from Production_Database.

    Returns a mapping of table name -> list of row dicts, read in
    foreign-key-safe order and ordered by primary key. Only ``SELECT``
    statements are issued, so the write-guard permits them.
    """
    rows_by_table: dict[str, list[dict]] = {}
    with prod_engine.connect() as prod_conn:
        for table in _TABLES_FK_ORDER:
            stmt = select(table).order_by(table.c.id)
            rows = [dict(row) for row in prod_conn.execute(stmt).mappings().all()]
            rows_by_table[table.name] = rows
    return rows_by_table


def _write_new_file(new_engine: Engine, rows_by_table: dict[str, list[dict]]) -> None:
    """Create the schema in the new file and bulk-insert the rows.

    Primary keys are preserved because each row dict already carries its ``id``
    value, so foreign keys remain valid. Customers are inserted before
    appointments (dicts are iterated in ``_TABLES_FK_ORDER``).
    """
    db.metadata.create_all(new_engine)
    _stamp_alembic_head(new_engine)
    with new_engine.begin() as new_conn:
        for table in _TABLES_FK_ORDER:
            rows = rows_by_table[table.name]
            if rows:
                new_conn.execute(insert(table), rows)


def _count_rows(engine: Engine) -> dict[str, int]:
    """Return per-table row counts for the mapped tables in ``engine``."""
    counts: dict[str, int] = {}
    with engine.connect() as conn:
        for table in _TABLES_FK_ORDER:
            counts[table.name] = conn.execute(
                select(func.count()).select_from(table)
            ).scalar_one()
    return counts


def _sampling_check(
    prod_engine: Engine,
    new_engine: Engine,
    expected_counts: dict[str, int],
) -> bool:
    """Compare sampled rows field-by-field between prod and the new file.

    For each table, ``sample_size(row_count)`` rows ordered by primary key are
    fetched from both databases and compared. Returns ``True`` when every
    sampled row matches, ``False`` (after printing details to stderr) on the
    first difference. Empty tables (sample size 0) are trivially consistent.
    """
    with prod_engine.connect() as prod_conn, new_engine.connect() as new_conn:
        for table in _TABLES_FK_ORDER:
            limit = sample_size(expected_counts[table.name])
            if limit == 0:
                continue
            stmt = select(table).order_by(table.c.id).limit(limit)
            prod_sample = [dict(r) for r in prod_conn.execute(stmt).mappings().all()]
            new_sample = [dict(r) for r in new_conn.execute(stmt).mappings().all()]
            if prod_sample != new_sample:
                print(
                    f"Content sampling check failed for table '{table.name}': "
                    f"sampled {limit} row(s) differ between Production_Database "
                    f"and the new Fly_Database file.",
                    file=sys.stderr,
                )
                for index, (expected_row, actual_row) in enumerate(
                    zip(prod_sample, new_sample)
                ):
                    if expected_row != actual_row:
                        print(
                            f"  row {index}: expected {expected_row!r}, "
                            f"actual {actual_row!r}",
                            file=sys.stderr,
                        )
                return False
    return True


def _remove_file(path: Path) -> None:
    """Delete ``path`` if it exists, ignoring a missing file."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _atomic_replace(src: Path, dst: Path) -> None:
    """Atomically replace ``dst`` with ``src``.

    ``os.replace`` is atomic on every supported platform. On POSIX (the Fly.io
    target) it succeeds on the first attempt regardless of whether ``dst`` has
    open handles. On Windows, however, replacing a destination that still has a
    lingering SQLite handle (whose release the OS can briefly defer) fails with
    ``PermissionError`` (WinError 5). To stay robust across platforms, retry a
    few times with a short backoff so a transient Windows lock does not surface
    as a spurious failure; the final attempt re-raises so a genuine, persistent
    lock is still reported.
    """
    delays = (0.05, 0.1, 0.2, 0.4)
    for delay in delays:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    # Last attempt: let a persistent failure propagate to the caller.
    os.replace(src, dst)


def reproduce(prod_url: str, live_db_path: str) -> int:
    """Reproduce Production_Database into the Fly_Database SQLite file.

    :param prod_url: SQLAlchemy connection string for Production_Database. In
        production this is a ``postgresql://`` URL; the integration test passes
        a ``sqlite://`` URL for a seeded test database.
    :param live_db_path: filesystem path to the live Fly_Database SQLite file
        that will be atomically replaced on success. The new file is written to
        ``<live_db_path>.new`` on the same filesystem so the final
        ``os.replace`` is atomic.
    :returns: ``0`` on success (both checks passed and the live file was
        replaced), non-zero otherwise. The live file is never modified on any
        failure path.
    """
    live_path = Path(live_db_path)
    new_path = live_path.with_name(live_path.name + ".new")

    # Start from a clean slate: remove any stale new file from a prior aborted
    # run so we never merge old partial data.
    _remove_file(new_path)

    prod_engine = create_engine(prod_url)
    _attach_write_guard(prod_engine)
    new_engine = create_engine(f"sqlite:///{new_path}")

    try:
        # Step 2: read every row from Production_Database (read-only).
        rows_by_table = _read_all_rows(prod_engine)
        expected_counts = {
            name: len(rows) for name, rows in rows_by_table.items()
        }

        # Step 3: write the rows into the new file, preserving primary keys.
        _write_new_file(new_engine, rows_by_table)

        # Step 4: count the rows actually written and verify.
        actual_counts = _count_rows(new_engine)
        result = verify_row_counts(expected_counts, actual_counts)

        # Step 5: on a row-count mismatch, report and abort without touching
        # the live file.
        if not result.matched:
            for mismatch in result.mismatches:
                print(
                    f"Row-count mismatch in table '{mismatch.table_name}': "
                    f"expected {mismatch.expected_count}, "
                    f"actual {mismatch.actual_count}",
                    file=sys.stderr,
                )
            new_engine.dispose()
            _remove_file(new_path)
            return 1

        # Step 6: content-level sampling check.
        if not _sampling_check(prod_engine, new_engine, expected_counts):
            new_engine.dispose()
            _remove_file(new_path)
            return 1

        # Step 7: atomically swap the new file in for the live file. Dispose
        # the engine first so no open handle blocks the replace on Windows.
        new_engine.dispose()
        _atomic_replace(new_path, live_path)

        total = sum(expected_counts.values())
        summary = ", ".join(
            f"{name}={count}" for name, count in expected_counts.items()
        )
        print(
            f"Reproduction succeeded: {total} row(s) copied ({summary}). "
            f"Replaced live database file at {live_path}."
        )
        return 0

    except WriteAttemptError as exc:
        # A write was attempted against Production_Database: abort immediately
        # (Requirement 6 Acceptance Criterion 7). The live file is untouched.
        print(
            f"Aborting: attempted a non-read-only statement against "
            f"Production_Database: {exc}",
            file=sys.stderr,
        )
        new_engine.dispose()
        _remove_file(new_path)
        return 2
    except Exception:
        # Any other failure: clean up the partial new file and re-raise so the
        # caller sees the error. The live file is never touched here.
        new_engine.dispose()
        _remove_file(new_path)
        raise
    finally:
        prod_engine.dispose()


def _main(argv: list[str] | None = None) -> int:
    """CLI entry point: resolve configuration then call :func:`reproduce`."""
    import argparse

    parser = argparse.ArgumentParser(
        description=(
            "Reproduce Production_Database into the Fly_Database SQLite file."
        )
    )
    parser.add_argument(
        "--prod-url",
        default=os.environ.get("PROD_DATABASE_URL"),
        help="SQLAlchemy connection string for Production_Database "
        "(default: $PROD_DATABASE_URL).",
    )
    parser.add_argument(
        "--live-db-path",
        default=os.environ.get("FLY_DATABASE_PATH", "/data/app.db"),
        help="Path to the live Fly_Database SQLite file to replace "
        "(default: $FLY_DATABASE_PATH or /data/app.db).",
    )
    args = parser.parse_args(argv)

    if not args.prod_url:
        print(
            "Error: no Production_Database URL provided. Set PROD_DATABASE_URL "
            "or pass --prod-url.",
            file=sys.stderr,
        )
        return 2

    return reproduce(args.prod_url, args.live_db_path)


if __name__ == "__main__":
    sys.exit(_main())
