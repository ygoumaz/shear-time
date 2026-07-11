"""End-to-end CRUD integration test for Customer and Appointment.

Exercises the Backend_Service API (backend/routes.py) end-to-end through
Flask's test client, against a fresh temp-file SQLite database per test.
For both a Customer record and an Appointment record this confirms, per
Requirement 7.1 (a)/(b)/(c), that:
  (a) creating the record returns a success response and the record
      becomes retrievable with field values matching the input,
  (b) updating the record returns a success response and a subsequent
      read reflects the updated field values, and
  (c) deleting the record returns a success response and a subsequent
      read confirms the record is no longer retrievable.

`create_app()` reads DATABASE_URL / CORS_ALLOWED_ORIGINS at startup and
performs a sqlite file-access check plus a WAL pragma, so the fixture sets
those env vars to a writable temp-file sqlite DB (not in-memory) and
reloads the `config` and `app` modules so the freshly-set DATABASE_URL is
picked up (Config reads it at import time). The schema is created with
db.create_all() inside an app context.

_Requirements: 7.1_
"""
import importlib

import pytest

import config as config_module


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Build a fresh app + client backed by a per-test temp sqlite file.

    Env vars are set before reloading `config` (which reads DATABASE_URL
    at import time) and `app` (which binds to the reloaded Config), so
    each test gets an isolated database and a fully-initialized app.
    """
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://example.com")

    importlib.reload(config_module)
    import app as app_module
    importlib.reload(app_module)

    flask_app = app_module.create_app()

    from models import db
    with flask_app.app_context():
        db.create_all()

    yield flask_app.test_client()

    with flask_app.app_context():
        db.session.remove()
        db.drop_all()


def _get_customers(client):
    resp = client.get("/customers")
    assert resp.status_code == 200
    return resp.get_json()


def _get_appointments(client):
    resp = client.get("/appointments")
    assert resp.status_code == 200
    return resp.get_json()


def test_customer_create_update_delete_end_to_end(client):
    """Full create -> update -> delete lifecycle for a Customer, asserting
    each step's success response and that reads reflect the expected
    state (Requirement 7.1 (a)/(b)/(c))."""
    # (a) CREATE
    resp = client.post(
        "/customers", json={"name": "Alice", "phone": "0123456789"}
    )
    assert resp.status_code == 201
    assert resp.get_json() == {"message": "Customer added!"}

    customers = _get_customers(client)
    created = [c for c in customers if c["name"] == "Alice"]
    assert len(created) == 1
    customer = created[0]
    assert customer["phone"] == "0123456789"
    customer_id = customer["id"]

    # (b) UPDATE
    resp = client.put(
        f"/customers/{customer_id}",
        json={"name": "Alice Smith", "phone": "0987654321"},
    )
    assert resp.status_code == 200
    assert resp.get_json() == {"message": "Customer updated!"}

    customers = _get_customers(client)
    updated = [c for c in customers if c["id"] == customer_id]
    assert len(updated) == 1
    assert updated[0]["name"] == "Alice Smith"
    assert updated[0]["phone"] == "0987654321"

    # (c) DELETE
    resp = client.delete(f"/customers/{customer_id}")
    assert resp.status_code == 200
    assert resp.get_json() == {"message": "Customer deleted!"}

    customers = _get_customers(client)
    assert all(c["id"] != customer_id for c in customers)


def test_appointment_create_update_delete_end_to_end(client):
    """Full create -> update -> delete lifecycle for an Appointment via the
    legacy duration-based path, asserting each step's success response and
    that reads reflect the expected state (Requirement 7.1 (a)/(b)/(c))."""
    # An appointment needs an owning customer.
    resp = client.post(
        "/customers", json={"name": "Bob", "phone": "0111222333"}
    )
    assert resp.status_code == 201
    customer_id = _get_customers(client)[0]["id"]

    # (a) CREATE (legacy duration-based path: no service_code)
    resp = client.post(
        "/appointments",
        json={
            "customer_id": customer_id,
            "date": "2024-01-15T09:00",
            "duration_minutes": 45,
        },
    )
    assert resp.status_code == 201
    assert resp.get_json() == {"message": "Appointment created!"}

    appointments = _get_appointments(client)
    assert len(appointments) == 1
    appt = appointments[0]
    assert appt["customer"] == "Bob"
    # GET returns date.isoformat(), which includes seconds.
    assert appt["date"] == "2024-01-15T09:00:00"
    assert appt["duration_minutes"] == 45
    appointment_id = appt["id"]

    # (b) UPDATE the date
    resp = client.put(
        f"/appointments/{appointment_id}",
        json={"date": "2024-01-16T14:30"},
    )
    assert resp.status_code == 200
    assert resp.get_json() == {"message": "Appointment updated!"}

    appointments = _get_appointments(client)
    updated = [a for a in appointments if a["id"] == appointment_id]
    assert len(updated) == 1
    assert updated[0]["date"] == "2024-01-16T14:30:00"

    # (c) DELETE
    resp = client.delete(f"/appointments/{appointment_id}")
    assert resp.status_code == 200
    assert resp.get_json() == {"message": "Appointment deleted!"}

    appointments = _get_appointments(client)
    assert all(a["id"] != appointment_id for a in appointments)


def teardown_module(module):
    """Restore the config module to reflect the real environment after this
    module's tests, so later-imported modules see a consistent Config."""
    importlib.reload(config_module)
