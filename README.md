# OpsPilot

OpsPilot is a hands-on platform for practising production operations: build a small service,
make it observable, deploy it, break it on purpose, and learn to detect and fix the damage.

The core is an **orders service** (FastAPI + Postgres) with built-in **fault injection**:
latency, random errors, memory leaks and a simulated database outage can be switched on at
runtime. Later phases build the monitoring, deployment and incident-response tooling around it.

## Roadmap

| Phase | Focus | Status |
|-------|-------|--------|
| 1 | Orders service with tests, Docker and CI | ✅ done |
| 2 | Kubernetes (k3s) + Prometheus + Grafana + alerts | planned |
| 3 | AI agent: alert → logs and metrics → LangGraph + RAG → root-cause report → GitHub issue | planned |
| 4 | AWS infrastructure with Terraform, deployed via GitHub Actions | planned |
| 5 | Benchmark: inject failures and measure diagnosis accuracy | planned |
| 6 | Docs, architecture diagram and demo | planned |

## Orders service

Code lives in [`services/orders`](services/orders).

| Endpoint | Purpose |
|----------|---------|
| `GET /health` | Liveness: the process is up (no DB access) |
| `GET /ready` | Readiness: the database is reachable (503 if not) |
| `GET /metrics` | Prometheus metrics |
| `POST /products`, `GET /products`, `GET /products/{id}` | Product catalogue |
| `POST /orders`, `GET /orders/{id}` | Place and fetch orders |
| `GET/POST/DELETE /admin/chaos` | Read, set or reset faults (needs `X-Chaos-Token`) |

Placing an order locks the product row (`SELECT … FOR UPDATE`) so concurrent orders can't
oversell. It returns `404` for an unknown product and `409` if there isn't enough stock.

**Configuration** (environment variables):

| Variable | Default | |
|----------|---------|-|
| `DATABASE_URL` | `sqlite:///./orders.db` | Any SQLAlchemy URL; `postgresql://` uses psycopg 3 |
| `CHAOS_TOKEN` | *(empty)* | Secret for `/admin/chaos`; empty disables the chaos API |
| `SERVICE_NAME` | `orders` | Included in every log line |
| `LOG_LEVEL` | `INFO` | |

**Metrics:** `http_requests_total{method,path,status}`, `http_request_duration_seconds`,
`orders_created_total`, `orders_rejected_total{reason}`, `chaos_fault_active{fault}`, plus the
standard `process_*` metrics. `path` is the route template (`/products/{product_id}`), and
unknown URLs are grouped under `unmatched`.

**Logs:** one JSON object per line on stdout (`ts`, `level`, `service`, `msg`, plus fields such
as `request_id`, `route`, `status`, `duration_ms`). Every response carries an `x-request-id`
header; send one in the request to have it propagated.

## Running it

### With Docker Compose (Postgres)

```bash
docker compose up --build
curl localhost:8000/ready
```

### Locally (SQLite)

```bash
cd services/orders
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
CHAOS_TOKEN=dev uvicorn app.main:app --reload
```

### Try it

```bash
curl -X POST localhost:8000/products -H 'content-type: application/json' \
  -d '{"name": "Widget", "price": 9.99, "stock": 5}'
curl -X POST localhost:8000/orders -H 'content-type: application/json' \
  -d '{"product_id": 1, "quantity": 2}'
curl localhost:8000/metrics | grep orders_
```

### Break it

Faults apply to business endpoints only; `/health`, `/ready`, `/metrics` and `/admin` keep
working (except that `/ready` reports the simulated DB outage). Use the token you set
(`change-me` under Compose by default).

```bash
# 300 ms extra latency and 20% errors
curl -X POST localhost:8000/admin/chaos -H 'X-Chaos-Token: change-me' \
  -H 'content-type: application/json' -d '{"latency_ms": 300, "error_rate": 0.2}'

# leak 1 MB per request, or simulate a database outage
curl -X POST localhost:8000/admin/chaos -H 'X-Chaos-Token: change-me' \
  -H 'content-type: application/json' -d '{"leak_kb_per_request": 1024}'
curl -X POST localhost:8000/admin/chaos -H 'X-Chaos-Token: change-me' \
  -H 'content-type: application/json' -d '{"db_down": true}'

# inspect, then reset everything (also frees leaked memory)
curl localhost:8000/admin/chaos -H 'X-Chaos-Token: change-me'
curl -X DELETE localhost:8000/admin/chaos -H 'X-Chaos-Token: change-me'
```

Each `POST` replaces the whole fault config. The memory leak is capped at 512 MiB per process.

### Tests

```bash
cd services/orders
pytest                                    # in-memory SQLite
TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/orders_test pytest
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs the tests against Postgres 16,
then builds the Docker image and smoke-tests it.
