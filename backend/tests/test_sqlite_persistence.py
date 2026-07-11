"""Integration test for Fly_Database (SQLite) persistence across restarts.

The Fly_Database is a SQLite file stored on a Fly Volume attached to the
Fly_Backend_Deployment's Machine, so data written to it must still be
present after the process restarts against the same volume-backed file
(Requirement 5.3).

This test writes a marker Customer row through one `create_app()`
instance, then simulates a process restart by disposing of that app's
SQLAlchemy engine and dropping all references to the app/session, before
building a brand-new `create_app()` instance pointed at the SAME sqlite
file path and confirming the marker row is still retrievable with the
expected field values.

`create_app()` reads DATABASE_URL / CORS_ALLOWED_ORIGINS at startup, and
Config reads DATABASE_URL at import time, so the `config` and `app`
modules are reloaded after setting the env vars, matching the convention
used in test_crud_integration.py.

_Requirements: 5.3_
"""
import importlib

import config as config_module


def _build_app(db_file):
    """Set env vars for the given sqlite file path, reload `config` and
    `app` so they pick up the fresh DATABASE_URL, and return a new
    create_app() instance."""
    import os

    os.environ["DATABASE_URL"] = f"sqlite:///{db_file}"
    os.environ["CORS_ALLOWED_ORIGINS"] = "https://example.com"

    importlib.reload(config_module)
    import app as app_module
    importlib.reload(app_module)

    return app_module.create_app()


def test_marker_row_survives_simulated_process_restart(tmp_path):
    """A row written before a simulated restart is still present, with
    the same field values, when a brand-new app instance is created
    against the same volume-backed sqlite file (Requirement 5.3)."""
    db_file = tmp_path / "persistence.db"

    from models import db, Customer

    # --- First "process": create schema and write the marker row.
    first_app = _build_app(db_file)
    with first_app.app_context():
        db.create_all()
        db.session.add(Customer(name="Marker Customer", phone="0000000000"))
        db.session.commit()

    # --- Simulate a process restart: tear down the engine/session
    # completely and drop references to the first app, so nothing about
    # the next app instance depends on in-memory state from this one.
    with first_app.app_context():
        db.session.remove()
        db.engine.dispose()
    del first_app

    # --- Second "process": brand-new app instance, same file path.
    second_app = _build_app(db_file)
    with second_app.app_context():
        db.create_all()  # no-op: schema already exists on disk

        survivors = Customer.query.filter_by(name="Marker Customer").all()
        assert len(survivors) == 1
        marker = survivors[0]
        assert marker.name == "Marker Customer"
        assert marker.phone == "0000000000"

        db.session.remove()
        db.engine.dispose()


def teardown_module(module):
    """Restore the config module to reflect the real environment after
    this module's tests, so later-imported modules see a consistent
    Config."""
    importlib.reload(config_module)
