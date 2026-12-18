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
| 2 | Kubernetes (kind locally; k3s on AWS in Phase 4) + Prometheus + Grafana + alerts | ✅ done |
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

## Phase 2: Kubernetes and monitoring

The orders service runs on a local [kind](https://kind.sigs.k8s.io/) cluster, monitored by
Prometheus and Grafana from [kube-prometheus-stack](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack).

### Architecture

```mermaid
flowchart LR
  user([You / make traffic]) -->|localhost:8000| svc[orders Service<br/>NodePort]
  subgraph kind["kind cluster 'opspilot'"]
    subgraph ns1["namespace: opspilot"]
      svc --> o1[orders pod 1]
      svc --> o2[orders pod 2]
      o1 --> pg[(Postgres<br/>+ PVC)]
      o2 --> pg
    end
    subgraph ns2["namespace: monitoring"]
      prom[Prometheus] -->|scrapes /metrics<br/>ServiceMonitor| o1
      prom --> o2
      prom -->|kube-state-metrics| ksm[pod and deployment state]
      prom -->|PrometheusRule| am[Alertmanager]
      graf[Grafana] --> prom
    end
  end
  user -->|localhost:3000| graf
  user -->|localhost:9090| prom
```

- **orders**: 2 replicas. The liveness probe hits `/health` (it never checks the DB, so a DB
  outage doesn't restart pods). The readiness probe hits `/ready`, which takes a pod out of the
  Service while it can't reach Postgres. Limits are 500m CPU and 256Mi memory. Config comes from
  a ConfigMap and credentials from a Secret.
- **Postgres**: a single replica with a PersistentVolumeClaim.
- **Monitoring**: a ServiceMonitor scrapes every orders pod. A PrometheusRule defines the alerts
  below, and a Grafana dashboard is loaded automatically from
  [`k8s/monitoring/grafana-dashboard.json`](k8s/monitoring/grafana-dashboard.json).
- The image is built locally and loaded straight into kind with `kind load`, so no registry is needed.

| Path | What it is |
|------|------------|
| [`k8s/kind-config.yaml`](k8s/kind-config.yaml) | Cluster definition and localhost port mappings (8000, 3000, 9090) |
| [`k8s/*.yaml`](k8s) | Namespace, Secret, Postgres and orders manifests (`kubectl apply -k k8s`) |
| [`k8s/monitoring/`](k8s/monitoring) | Helm values, ServiceMonitor, alert rules and dashboard |
| [`k8s/chaos.sh`](k8s/chaos.sh) | Applies chaos to every orders pod (each pod has its own fault state) |
| [`Makefile`](Makefile) | Everything below |

### Running it

Requires Docker, kind, kubectl and helm (`brew install kind kubectl helm`). Docker Compose
must be stopped first, because both use port 8000.

```bash
make up        # create the cluster, build and load the image, install monitoring, deploy (~5 min the first time)
make status    # pods, chaos state per pod, firing alerts
make down      # delete the cluster
```

| URL | |
|-----|-|
| http://localhost:8000 | Orders API (`/docs` for Swagger UI) |
| http://localhost:3000 | Grafana, login `admin` / `opspilot`: open **Dashboards → OpsPilot · Orders service** |
| http://localhost:9090/alerts | Prometheus alert rules and their state |

### Alerts

| Alert | Fires when | Trigger it with |
|-------|------------|-----------------|
| `HighErrorRate` | more than 5% of requests return 5xx, for 1m | `make chaos-errors` |
| `HighLatency` | p95 latency is above 1s, for 2m | `make chaos-latency` |
| `PodRestarting` | any container in `opspilot` restarted in the last 10m | `make chaos-leak` (OOM kill) |
| `ServiceNotReady` | a Deployment has fewer ready replicas than desired, for 2m | `make chaos-db-down` |
| `MemoryGrowing` | an orders process grows by more than 1 MiB/min, for 5m | `make chaos-leak` |

The error and latency alerts are computed from user traffic, so keep requests flowing while you
experiment. Probes, scrapes and admin calls are excluded.

```bash
make traffic &         # 5 minutes of steady requests (DURATION=600 for longer)
make chaos-errors      # 50% of requests fail (ERROR_RATE=1.0 for all of them)
# about 2 minutes later: HighErrorRate goes pending -> firing at localhost:9090/alerts,
# and the Error rate panel in Grafana crosses the 5% line
make chaos-reset
```

An alert is *pending* while its condition holds but its `for:` duration hasn't passed yet, and
*firing* after that. Firing alerts are also forwarded to Alertmanager (not exposed on localhost;
use `kubectl -n monitoring port-forward svc/kube-prometheus-stack-alertmanager 9093` to view it).
Phase 3 will route them to the AI agent.
