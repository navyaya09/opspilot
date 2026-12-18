import pytest
from prometheus_client import REGISTRY


def sample(name: str, labels: dict | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


def test_create_order_decrements_stock(client, make_product):
    product = make_product(stock=10)
    created_before = sample("orders_created_total")

    response = client.post("/orders", json={"product_id": product["id"], "quantity": 3})

    assert response.status_code == 201
    order = response.json()
    assert order["product_id"] == product["id"]
    assert order["quantity"] == 3
    assert order["status"] == "confirmed"
    assert order["created_at"]
    assert client.get(f"/products/{product['id']}").json()["stock"] == 7
    assert sample("orders_created_total") == created_before + 1


def test_order_can_take_all_remaining_stock(client, make_product):
    product = make_product(stock=2)
    assert client.post("/orders", json={"product_id": product["id"], "quantity": 2}).status_code == 201
    assert client.get(f"/products/{product['id']}").json()["stock"] == 0


def test_insufficient_stock_conflicts(client, make_product):
    product = make_product(stock=2)
    labels = {"reason": "insufficient_stock"}
    rejected_before = sample("orders_rejected_total", labels)

    response = client.post("/orders", json={"product_id": product["id"], "quantity": 3})

    assert response.status_code == 409
    assert "available 2" in response.json()["detail"]
    assert client.get(f"/products/{product['id']}").json()["stock"] == 2
    assert sample("orders_rejected_total", labels) == rejected_before + 1


def test_unknown_product_not_found(client):
    labels = {"reason": "unknown_product"}
    rejected_before = sample("orders_rejected_total", labels)

    response = client.post("/orders", json={"product_id": 9999, "quantity": 1})

    assert response.status_code == 404
    assert sample("orders_rejected_total", labels) == rejected_before + 1


@pytest.mark.parametrize("quantity", [0, -1, 101])
def test_quantity_out_of_range(client, make_product, quantity):
    product = make_product()
    response = client.post("/orders", json={"product_id": product["id"], "quantity": quantity})
    assert response.status_code == 422


def test_get_order(client, make_product):
    product = make_product()
    created = client.post("/orders", json={"product_id": product["id"], "quantity": 1}).json()
    response = client.get(f"/orders/{created['id']}")
    assert response.status_code == 200
    assert response.json() == created


def test_get_unknown_order(client):
    assert client.get("/orders/9999").status_code == 404
