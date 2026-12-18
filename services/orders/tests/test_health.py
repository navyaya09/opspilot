from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import db
from app.main import app


class BrokenEngine:
    """Stands in for an engine whose database is unreachable."""

    url = db.engine.url

    def connect(self):
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    begin = connect


def test_health_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "orders"}


def test_request_id_generated(client):
    response = client.get("/health")
    assert len(response.headers["x-request-id"]) == 32


def test_request_id_propagated(client):
    response = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert response.headers["x-request-id"] == "abc-123"


def test_ready_ok(client):
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_ready_reports_unreachable_database(client, monkeypatch):
    monkeypatch.setattr(db, "engine", BrokenEngine())
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unreachable"}


def test_database_error_during_request_returns_503(client, monkeypatch):
    def broken_session():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    app.dependency_overrides[db.get_db] = broken_session
    try:
        response = client.get("/products")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503
    assert response.json() == {"detail": "database unavailable"}


def test_starts_without_database_and_recovers(monkeypatch):
    real_engine = db.engine
    monkeypatch.setattr(db, "_schema_ready", False)
    monkeypatch.setattr(db, "engine", BrokenEngine())

    with TestClient(app) as client:  # startup must not crash
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 503

        monkeypatch.setattr(db, "engine", real_engine)  # database comes back
        assert client.get("/ready").status_code == 200
        assert db._schema_ready
