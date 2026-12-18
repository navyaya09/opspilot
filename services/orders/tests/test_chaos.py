import dataclasses
import time

import pytest
from prometheus_client import REGISTRY

from app import routes


def fault_gauge(fault: str) -> float:
    return REGISTRY.get_sample_value("chaos_fault_active", {"fault": fault})


# --- admin API ----------------------------------------------------------------------------


@pytest.mark.parametrize("headers", [{}, {"X-Chaos-Token": "wrong"}])
def test_admin_requires_valid_token(client, headers):
    assert client.get("/admin/chaos", headers=headers).status_code == 401
    assert client.post("/admin/chaos", json={}, headers=headers).status_code == 401
    assert client.delete("/admin/chaos", headers=headers).status_code == 401


def test_admin_disabled_without_configured_token(client, chaos_headers, monkeypatch):
    monkeypatch.setattr(routes, "settings", dataclasses.replace(routes.settings, chaos_token=""))
    assert client.get("/admin/chaos", headers=chaos_headers).status_code == 503


def test_default_status_has_no_faults(client, chaos_headers):
    response = client.get("/admin/chaos", headers=chaos_headers)
    assert response.status_code == 200
    assert response.json() == {
        "latency_ms": 0,
        "error_rate": 0.0,
        "leak_kb_per_request": 0,
        "db_down": False,
        "leaked_kb": 0,
        "active_faults": [],
    }


@pytest.mark.parametrize(
    "payload",
    [{"error_rate": 1.5}, {"error_rate": -0.1}, {"latency_ms": -1}, {"leak_kb_per_request": -5}],
)
def test_invalid_chaos_config_rejected(client, chaos_headers, payload):
    assert client.post("/admin/chaos", json=payload, headers=chaos_headers).status_code == 422


# --- faults -------------------------------------------------------------------------------


def test_error_rate_one_fails_business_endpoints_only(client, chaos_headers):
    response = client.post("/admin/chaos", json={"error_rate": 1.0}, headers=chaos_headers)
    assert response.json()["active_faults"] == ["errors"]
    assert fault_gauge("errors") == 1

    assert client.get("/products").status_code == 500
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/admin/chaos", headers=chaos_headers).status_code == 200


def test_injected_errors_are_counted_under_route_template(client, chaos_headers):
    labels = {"method": "GET", "path": "/products/{product_id}", "status": "500"}
    before = REGISTRY.get_sample_value("http_requests_total", labels) or 0.0
    client.post("/admin/chaos", json={"error_rate": 1.0}, headers=chaos_headers)
    client.get("/products/1")
    assert REGISTRY.get_sample_value("http_requests_total", labels) == before + 1


def test_latency_delays_business_endpoints_only(client, chaos_headers):
    client.post("/admin/chaos", json={"latency_ms": 300}, headers=chaos_headers)

    start = time.perf_counter()
    assert client.get("/products").status_code == 200
    assert time.perf_counter() - start >= 0.3

    start = time.perf_counter()
    client.get("/health")
    assert time.perf_counter() - start < 0.3


def test_memory_leak_grows_per_request(client, chaos_headers):
    client.post("/admin/chaos", json={"leak_kb_per_request": 64}, headers=chaos_headers)
    for _ in range(3):
        client.get("/products")
    client.get("/health")  # exempt: must not leak

    assert client.get("/admin/chaos", headers=chaos_headers).json()["leaked_kb"] == 192
    assert fault_gauge("memory_leak") == 1


def test_db_down_fails_business_endpoints_and_readiness(client, chaos_headers):
    client.post("/admin/chaos", json={"db_down": True}, headers=chaos_headers)

    assert client.get("/products").status_code == 503
    assert client.post("/orders", json={"product_id": 1, "quantity": 1}).status_code == 503
    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.json() == {"status": "unavailable", "database": "unreachable"}  # same as real
    assert client.get("/health").status_code == 200
    assert fault_gauge("db_down") == 1


def test_simulated_faults_look_like_real_failures(client, chaos_headers, caplog):
    """Responses and log messages must not reveal that a fault was injected."""
    client.post("/admin/chaos", json={"error_rate": 1.0}, headers=chaos_headers)
    with caplog.at_level("INFO"):
        response = client.get("/products")
    assert response.json() == {"detail": "internal server error"}
    assert "unhandled error" in caplog.messages

    client.post("/admin/chaos", json={"db_down": True}, headers=chaos_headers)
    caplog.clear()
    with caplog.at_level("INFO"):
        response = client.get("/products")
        client.get("/ready")
    assert response.json() == {"detail": "database unavailable"}
    assert {"database error", "readiness check failed"} <= set(caplog.messages)
    for record in caplog.records:
        if record.getMessage() != "request":  # request lines carry the chaos field on purpose
            assert "chaos" not in record.getMessage().lower()
            assert "chaos" not in str(getattr(record, "error", "")).lower()


def test_delete_resets_everything(client, chaos_headers):
    client.post(
        "/admin/chaos",
        json={"error_rate": 1.0, "leak_kb_per_request": 8, "db_down": True},
        headers=chaos_headers,
    )
    client.get("/products")

    response = client.delete("/admin/chaos", headers=chaos_headers)

    assert response.status_code == 200
    assert response.json()["active_faults"] == []
    assert response.json()["leaked_kb"] == 0
    assert client.get("/products").status_code == 200
    assert client.get("/ready").status_code == 200
    for fault in ("latency", "errors", "memory_leak", "db_down"):
        assert fault_gauge(fault) == 0
