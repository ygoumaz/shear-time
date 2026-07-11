"""Integration test for the Production_Database -> Fly_Database reproduction.

# Feature: fly-io-migration, Requirement 6: Production Data Reproduction

Validates: Requirements 6.1, 6.5, 6.6

This test exercises the full orchestration in ``scripts/reproduce_prod_data.py``
end to end against a *seeded* stand-in for Production_Database. Because
:func:`scripts.reproduce_prod_data.reproduce` accepts any SQLAlchemy URL for the
source database, the test uses a temporary SQLite file as the "prod" database
(the real prod is PostgreSQL; the reproduction logic is identical for any
source that speaks SQLAlchemy). The live Fly_Database is likewise a temporary
SQLite file inside ``tmp_path``.

Covered behaviors:

    * 6.1 -- the procedure copies every ``Customer`` and ``Appointment`` row
      from the source into the live file, preserving primary keys and content.
    * 6.5 -- the procedure is re-runnable: running it a second time in
      succession succeeds again and yields the same row counts (idempotent
      refresh).
    * 6.6 -- the source (prod) database is never modified by any run; its row
      counts and contents are unchanged after both runs, and no leftover
      ``<live_db_path>.new`` temp file remains after a successful run.
    * empty-source edge case -- a 0-row source still succeeds and produces an
      empty live file.

Import/path convention mirrors the sibling tests (run from the repo root via
``python -m pytest scripts/...``): ``from scripts.reproduce_prod_data import
reproduce``. Importing that module also puts ``backend/`` on ``sys.path`` (it
does so at import time), so ``from models import db, Customer, Appointment``
resolves to ``backend/models.py`` -- the same mapped tables the reproduction
uses.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import create_engine, func, insert, select

# Importing reproduce_prod_data adds both ``backend/`` and ``scripts/`` to
# sys.path (see that module's import-path setup), so the subsequent
# ``from models import ...`` resolves against backend/models.py.
from scripts.reproduce_prod_data import reproduce
from models import Appointment, Customer, db  # noqa: E402


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------

# 12 customers so the sampling check (min(10, row_count)) caps at 10 and is
# exercised meaningfully; a handful of appointments with valid customer FKs.
_SEED_CUSTOMERS = [
    {"id": i, "name": f"Customer {i}", "phone": f"07000000{i:02d}"}
    for i in range(1, 13)
]

_SEED_APPOINTMENTS = [
    {
        "id": 1,
        "customer_id": 1,
        "date": datetime(2024, 1, 15, 9, 0, 0),
        "duration_minutes": 60,
        "group_id": None,
        "service_code": "CPH",
        "block_index": 0,
        "assignee": "marie",
    },
    {
        "id": 2,
        "customer_id": 2,
        "date": datetime(2024, 1, 15, 10, 30, 0),
        "duration_minutes": 90,
        "group_id": "grp-1",
        "service_code": "DYE_BRUSH",
        "block_index": 0,
        "assignee": "chantal",
    },
    {
        "id": 3,
        "customer_id": 2,
        "date": datetime(2024, 1, 15, 12, 0, 0),
        "duration_minutes": 30,
        "group_id": "grp-1",
        "service_code": "DYE_BRUSH",
        "block_index": 1,
        "assignee": "chantal",
    },
    {
        "id": 4,
        "customer_id": 7,
        "date": datetime(2024, 2, 1, 14, 15, 0),
        "duration_minutes": 45,
        "group_id": None,
        "service_code": "CPH",
        "block_index": 0,
        "assignee": "marie",
    },
    {
        "id": 5,
        "customer_id": 12,
        "date": datetime(2024, 2, 2, 16, 0, 0),
        "duration_minutes": 60,
        "group_id": None,
        "service_code": None,
        "block_index": 0,
        "assignee": "marie",
    },
]


def _seed_prod(prod_path, customers, appointments):
    """Create the mapped schema in a fresh SQLite file and insert seed rows.

    Uses a dedicated (unguarded) engine so the CREATE TABLE / INSERT statements
    used purely to build the test fixture are allowed. Returns nothing; the
    file at ``prod_path`` is left populated and the engine disposed so no handle
    remains open (matters on Windows).
    """
    engine = create_engine(f"sqlite:///{prod_path}")
    try:
        db.metadata.create_all(engine)
        with engine.begin() as conn:
            if customers:
                conn.execute(insert(Customer.__table__), customers)
            if appointments:
                conn.execute(insert(Appointment.__table__), appointments)
    finally:
        engine.dispose()


def _read_all(db_path):
    """Return (customer_rows, appointment_rows) as ordered lists of dicts."""
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            customers = [
                dict(r)
                for r in conn.execute(
                    select(Customer.__table__).order_by(Customer.__table__.c.id)
                ).mappings().all()
            ]
            appointments = [
                dict(r)
                for r in conn.execute(
                    select(Appointment.__table__).order_by(
                        Appointment.__table__.c.id
                    )
                ).mappings().all()
            ]
        return customers, appointments
    finally:
        engine.dispose()


def _counts(db_path):
    """Return {'customer': n, 'appointment': m} row counts for a SQLite file."""
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.connect() as conn:
            return {
                "customer": conn.execute(
                    select(func.count()).select_from(Customer.__table__)
                ).scalar_one(),
                "appointment": conn.execute(
                    select(func.count()).select_from(Appointment.__table__)
                ).scalar_one(),
            }
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_reproduce_copies_data_and_is_rerunnable(tmp_path):
    """End-to-end: seed a prod db, run reproduce twice, verify faithful copy,
    re-runnability, source immutability, and temp-file cleanup."""
    prod_path = tmp_path / "prod.db"
    live_path = tmp_path / "live.db"
    prod_url = f"sqlite:///{prod_path}"
    new_path = live_path.with_name(live_path.name + ".new")

    _seed_prod(prod_path, _SEED_CUSTOMERS, _SEED_APPOINTMENTS)
    seeded_counts = {
        "customer": len(_SEED_CUSTOMERS),
        "appointment": len(_SEED_APPOINTMENTS),
    }
    # Snapshot the source before any run so we can prove it is untouched (6.6).
    prod_customers_before, prod_appts_before = _read_all(prod_path)

    # --- First run: live file does not exist yet ---------------------------
    assert not live_path.exists()
    assert reproduce(prod_url, str(live_path)) == 0
    assert live_path.exists()

    # Row counts in the live file match the seeded counts (6.1).
    assert _counts(str(live_path)) == seeded_counts

    # Contents (including preserved primary keys) match the seed row-for-row.
    live_customers, live_appts = _read_all(str(live_path))
    assert live_customers == _SEED_CUSTOMERS
    assert live_appts == _SEED_APPOINTMENTS

    # Spot-check a couple of specific fields survived the round trip.
    assert live_customers[0]["id"] == 1
    assert live_customers[0]["name"] == "Customer 1"
    assert live_appts[1]["group_id"] == "grp-1"
    assert live_appts[1]["date"] == datetime(2024, 1, 15, 10, 30, 0)

    # No leftover temp file after a successful run.
    assert not new_path.exists()

    # --- Second run in succession: idempotent refresh (6.5) ----------------
    assert reproduce(prod_url, str(live_path)) == 0
    assert live_path.exists()
    assert _counts(str(live_path)) == seeded_counts
    live_customers_2, live_appts_2 = _read_all(str(live_path))
    assert live_customers_2 == _SEED_CUSTOMERS
    assert live_appts_2 == _SEED_APPOINTMENTS
    assert not new_path.exists()

    # --- Source database is unchanged by either run (6.6) ------------------
    assert _counts(str(prod_path)) == seeded_counts
    prod_customers_after, prod_appts_after = _read_all(prod_path)
    assert prod_customers_after == prod_customers_before
    assert prod_appts_after == prod_appts_before


def test_reproduce_handles_empty_source(tmp_path):
    """A 0-row source succeeds and produces an empty live file."""
    prod_path = tmp_path / "prod_empty.db"
    live_path = tmp_path / "live_empty.db"
    prod_url = f"sqlite:///{prod_path}"
    new_path = live_path.with_name(live_path.name + ".new")

    # Seed an empty database (schema only, no rows).
    _seed_prod(prod_path, [], [])

    assert reproduce(prod_url, str(live_path)) == 0
    assert live_path.exists()
    assert _counts(str(live_path)) == {"customer": 0, "appointment": 0}

    # Source still empty, no temp file left behind.
    assert _counts(str(prod_path)) == {"customer": 0, "appointment": 0}
    assert not new_path.exists()


def test_reproduce_write_guard_blocks_writes_to_source(tmp_path):
    """The write-guard used to protect the source rejects non-read-only
    statements before they reach Production_Database (6.6/6.7).

    This is a targeted check on the same guard the reproduction attaches to the
    prod engine: it must classify a data-modifying statement as a write and
    raise, so the source can never be mutated by the procedure.
    """
    from scripts.write_guard import WriteAttemptError, enforce_read_only, is_read_only

    # A representative write statement is blocked...
    assert is_read_only("DELETE FROM customer") is False
    try:
        enforce_read_only("UPDATE customer SET name = 'x'")
        raise AssertionError("expected WriteAttemptError for an UPDATE statement")
    except WriteAttemptError:
        pass

    # ...while the SELECTs the reproduction actually issues are allowed.
    assert is_read_only("SELECT id FROM customer ORDER BY id") is True
    enforce_read_only("SELECT * FROM appointment")  # must not raise
