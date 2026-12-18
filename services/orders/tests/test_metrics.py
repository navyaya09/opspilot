from prometheus_client import REGISTRY


def sample(name: str, labels: dict) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_metrics_endpoint_exposes_prometheus_text(client):
    client.get("/health")
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    for name in (
        "http_requests_total",
        "http_request_duration_seconds",
        "orders_created_total",
        "orders_rejected_total",
        "chaos_fault_active",
    ):
        assert name in response.text


def test_requests_are_labelled_with_route_template(client, make_product):
    product = make_product()
    labels = {"method": "GET", "path": "/products/{product_id}", "status": "200"}
    before = sample("http_requests_total", labels)

    client.get(f"/products/{product['id']}")

    assert sample("http_requests_total", labels) == before + 1
    assert f'path="/products/{product["id"]}"' not in client.get("/metrics").text


def test_duration_histogram_records(client):
    labels = {"method": "GET", "path": "/health"}
    before = sample("http_request_duration_seconds_count", labels)
    client.get("/health")
    assert sample("http_request_duration_seconds_count", labels) == before + 1


def test_unknown_paths_share_one_label(client):
    labels = {"method": "GET", "path": "unmatched", "status": "404"}
    before = sample("http_requests_total", labels)
    client.get("/does-not-exist")
    client.get("/also/missing")
    assert sample("http_requests_total", labels) == before + 2
