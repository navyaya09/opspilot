import os

# Must be set before the app is imported: the engine and settings are built at import time.
# Default is in-memory SQLite (db.make_engine gives it a StaticPool so every session shares
# the one connection); CI sets TEST_DATABASE_URL to a real Postgres.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")
os.environ["CHAOS_TOKEN"] = "test-chaos-token"
os.environ.setdefault("LOG_LEVEL", "WARNING")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.chaos import state as chaos_state  # noqa: E402
from app.main import app  # noqa: E402

CHAOS_TOKEN = os.environ["CHAOS_TOKEN"]


@pytest.fixture(autouse=True)
def fresh_state():
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    chaos_state.reset()
    yield
    chaos_state.reset()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def chaos_headers() -> dict:
    return {"X-Chaos-Token": CHAOS_TOKEN}


@pytest.fixture
def make_product(client):
    def _make(name: str = "Widget", price: float = 9.99, stock: int = 10) -> dict:
        response = client.post("/products", json={"name": name, "price": price, "stock": stock})
        assert response.status_code == 201, response.text
        return response.json()

    return _make
