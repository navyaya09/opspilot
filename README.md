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
| 3 | AI agent: alert → logs and metrics → LangGraph + RAG → root-cause report → GitHub issue | ✅ done |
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

## Phase 3: the AI agent

The agent in [`services/agent`](services/agent) investigates every OpsPilot alert. It collects
metrics, logs and Kubernetes state, retrieves the matching runbook, asks an LLM for a structured
root-cause diagnosis, stores the incident and (optionally) opens a GitHub issue.

### How it works

```mermaid
flowchart TD
  am([Alertmanager webhook]) --> parse_alert
  manual([POST /investigate]) --> parse_alert
  parse_alert --> gather_metrics[gather_metrics<br/>PromQL: error rate, p95, memory,<br/>ready replicas, restarts]
  gather_metrics --> gather_logs[gather_logs<br/>pod logs, errors first, trimmed]
  gather_logs --> gather_k8s[gather_k8s<br/>pod status, OOMKilled, events]
  gather_k8s --> retrieve_runbooks[retrieve_runbooks<br/>BM25 over runbooks/*.md]
  retrieve_runbooks --> diagnose[diagnose<br/>LLM -> JSON diagnosis]
  diagnose -->|"confidence < 0.6<br/>(first attempt only)"| widen_window[widen_window<br/>15 -> 60 minutes]
  widen_window --> gather_metrics
  diagnose -->|otherwise| report[report<br/>save incident, GitHub issue]
```

- **Trigger:** Alertmanager sends every alert labelled `team="opspilot"` to
  `POST /webhook/alertmanager`. The agent replies `202` and investigates in the background. One
  alert firing (name + fingerprint + start time) becomes exactly one incident, so Alertmanager's
  repeat notifications are ignored.
- **Diagnosis:** `root_cause_category` (`app_errors`, `high_latency`, `memory_leak`,
  `database_unavailable`, `oom_crash_loop` or `unknown`), `summary`, `confidence` (0-1),
  `evidence`, `suggested_fix` and `runbook_used`. If confidence is below 0.6, the agent looks
  again once over a 60-minute window before reporting.
- **Fair by design:** the agent never sees the fault-injection settings. It doesn't query the
  `chaos_fault_active` metric, and it drops chaos log lines, `/admin` requests and the
  per-request `chaos` field from its evidence. Simulated faults also log exactly what the real
  failures would, so the agent has to diagnose from symptoms. `tests/test_chaos_exclusion.py`
  checks this end to end.
- **LLM:** `LLM_PROVIDER=groq` (default) or `ollama`, with `LLM_MODEL` to choose the model. The
  default is `openai/gpt-oss-120b`, because Groq currently offers no Llama chat model. Use
  `LLM_PROVIDER=ollama LLM_MODEL=llama3.1:8b` to run a Llama model locally.
- **Storage:** incidents go to a separate `agent` database on the same Postgres, including the
  exact prompt and evidence each diagnosis was based on.
- **Permissions:** the agent's ServiceAccount can only read pods, pod logs, events and
  deployments in the `opspilot` namespace ([`k8s/agent/rbac.yaml`](k8s/agent/rbac.yaml)).

| Endpoint | |
|----------|-|
| `GET /` | HTML list of incidents and their diagnoses |
| `GET /incidents`, `GET /incidents/{id}` | Incidents as JSON (the detail view includes the evidence and prompt) |
| `POST /investigate` `{"alert": "HighErrorRate"}` | Investigate now and return the diagnosis. Add `"open_issue": true` to also open a GitHub issue. |
| `POST /webhook/alertmanager` | Alertmanager webhook receiver |

### Running it

Create `.env` in the project root (it is gitignored and never committed):

```bash
GROQ_API_KEY=...          # required for LLM_PROVIDER=groq
GITHUB_TOKEN=...          # optional: open an issue per incident (needs Issues: write)
GITHUB_REPO=owner/repo    # optional: where to open them
# LLM_PROVIDER=ollama     # optional overrides
# LLM_MODEL=llama3.1:8b
```

```bash
make up                              # Phase 2 environment, if it isn't running yet
make agent-up                        # Secret from .env, build + load + deploy the agent, route alerts to it
make agent-ui                        # http://localhost:8080 (port-forward; clusters created from the
                                     # current kind-config.yaml expose it directly)
make investigate ALERT=HighErrorRate # run an investigation now and print the diagnosis
make agent-logs                      # follow the agent's logs
```

`make agent-secret` copies only the agent's keys from `.env` into the `opspilot-agent-env`
Secret and never prints their values.

To watch it work, break something and wait for the alert:

```bash
make traffic &          # keep requests flowing
make chaos-errors       # HighErrorRate fires after ~2 min; the incident appears seconds later
make chaos-reset
make chaos-db-down      # ServiceNotReady fires after ~2.5 min
make chaos-reset
```

### Example incident report

A real diagnosis from the end-to-end test: the simulated database outage, triggered by
`ServiceNotReady`. It arrived 11 seconds after the alert fired, and the investigation took 4 seconds.

> **ServiceNotReady → `database_unavailable` (97% confidence)** · runbook: `database-unavailable.md`
>
> The orders pods cannot connect to the Postgres database (connection refused), causing
> readiness probes to return 503 and the deployment to have 0 ready replicas. The database
> connection failures appear in logs and readiness events, while pods remain running without
> restarts.
>
> **Evidence**
> - ERROR "database error" psycopg.OperationalError connection refused to postgres:5432
> - WARNING "readiness check failed" psycopg.OperationalError connection refused to postgres:5432
> - Readiness probe failed: HTTP probe failed with statuscode: 503 (x24)
> - ready_replicas dropped from 2 to 0 as readiness probes failed
> - requests_by_status shows 503 responses (71x) and 0 ready pods
>
> **Suggested fix:** Verify the Postgres pod status (`kubectl -n opspilot get pods -l
> app.kubernetes.io/name=postgres`); if it is down or restarting, restart it or check its logs.
> Ensure the `postgres` Service resolves to a ready endpoint, and check the credentials in the
> `opspilot-secrets` Secret. Once the database is reachable, the orders pods pass readiness again.
> Consider a Postgres replica and connection retries.

In the same test, 50% injected application errors produced `HighErrorRate → app_errors`
(93% confidence).
