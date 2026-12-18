import pytest


def test_create_product(client):
    response = client.post("/products", json={"name": "Widget", "price": 19.99, "stock": 5})
    assert response.status_code == 201
    body = response.json()
    assert body["id"] > 0
    assert body == {"id": body["id"], "name": "Widget", "price": 19.99, "stock": 5}


def test_name_is_trimmed(client):
    response = client.post("/products", json={"name": "  Gadget  ", "price": 1, "stock": 0})
    assert response.status_code == 201
    assert response.json()["name"] == "Gadget"


def test_duplicate_name_conflicts(client, make_product):
    make_product(name="Widget")
    response = client.post("/products", json={"name": "Widget", "price": 5, "stock": 1})
    assert response.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Bad", "price": 0, "stock": 1},
        {"name": "Bad", "price": -1, "stock": 1},
        {"name": "Bad", "price": 1.999, "stock": 1},
        {"name": "Bad", "price": 1, "stock": -1},
        {"name": "", "price": 1, "stock": 1},
        {"name": "   ", "price": 1, "stock": 1},
        {"price": 1, "stock": 1},
    ],
)
def test_invalid_product_rejected(client, payload):
    assert client.post("/products", json=payload).status_code == 422


def test_list_products(client, make_product):
    first = make_product(name="A")
    second = make_product(name="B")
    response = client.get("/products")
    assert response.status_code == 200
    assert [p["id"] for p in response.json()] == [first["id"], second["id"]]


def test_list_products_pagination(client, make_product):
    for name in "ABC":
        make_product(name=name)
    response = client.get("/products", params={"limit": 1, "offset": 1})
    assert [p["name"] for p in response.json()] == ["B"]


def test_get_product(client, make_product):
    product = make_product()
    response = client.get(f"/products/{product['id']}")
    assert response.status_code == 200
    assert response.json() == product


def test_get_unknown_product(client):
    assert client.get("/products/9999").status_code == 404
