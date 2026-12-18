# OpsPilot local environment: kind cluster + orders service + kube-prometheus-stack.
# Run `make help` for the list of targets.

CLUSTER      := opspilot
CONTEXT      := kind-$(CLUSTER)
NS           := opspilot
MON_NS       := monitoring
IMAGE        := opspilot-orders:dev
PG_IMAGE     := postgres:16-alpine
AGENT_IMAGE  := opspilot-agent:dev
# Keys copied from .env into the agent's Secret; anything else in .env stays on your machine.
AGENT_ENV_KEYS := GROQ_API_KEY GITHUB_TOKEN GITHUB_REPO LLM_PROVIDER LLM_MODEL OLLAMA_URL
KPS_RELEASE  := kube-prometheus-stack
KPS_VERSION  := 96.8.1
KUBECTL      := kubectl --context $(CONTEXT)

ERROR_RATE   ?= 0.5
LATENCY_MS   ?= 1500
LEAK_KB      ?= 2048
DURATION     ?= 300

.DEFAULT_GOAL := help
.PHONY: help tools up down cluster image load monitoring deploy seed traffic \
        chaos-errors chaos-latency chaos-leak chaos-db-down chaos-reset status urls \
        agent-up agent-secret agent-image agent-load agent-deploy agent-logs agent-ui investigate

help: ## Show this help
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

tools: ## Check that docker, kind, kubectl and helm are installed
	@for t in docker kind kubectl helm; do \
	  command -v $$t >/dev/null || { echo "missing: $$t (install with: brew install $$t)"; exit 1; }; \
	done
	@docker info >/dev/null 2>&1 || { echo "Docker is not running"; exit 1; }

up: tools cluster image load monitoring deploy urls ## Create the cluster, build + load the image, deploy everything

down: ## Delete the kind cluster (and everything in it)
	kind delete cluster --name $(CLUSTER)

cluster:
	@kind get clusters 2>/dev/null | grep -qx $(CLUSTER) \
	  && echo "kind cluster '$(CLUSTER)' already exists" \
	  || kind create cluster --config k8s/kind-config.yaml --wait 120s

image:
	docker build -t $(IMAGE) services/orders

# The kind node has its own image store. Loading images from local Docker avoids pulling them
# again inside the cluster (Postgres is used by both the database and the orders init container).
load:
	@docker image inspect $(PG_IMAGE) >/dev/null 2>&1 || docker pull $(PG_IMAGE)
	kind load docker-image $(IMAGE) $(PG_IMAGE) --name $(CLUSTER)

monitoring:
	helm repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
	helm upgrade --install $(KPS_RELEASE) prometheus-community/kube-prometheus-stack \
	  --version $(KPS_VERSION) --kube-context $(CONTEXT) \
	  --namespace $(MON_NS) --create-namespace \
	  -f k8s/monitoring/values.yaml --wait --timeout 10m

deploy:
	@existed=$$($(KUBECTL) -n $(NS) get deployment orders -o name 2>/dev/null); \
	$(KUBECTL) apply -k k8s && \
	$(KUBECTL) apply -k k8s/monitoring && \
	if [ -n "$$existed" ]; then \
	  echo "restarting orders to pick up the freshly loaded image"; \
	  $(KUBECTL) -n $(NS) rollout restart deployment/orders; \
	fi
	$(KUBECTL) -n $(NS) rollout status deployment/postgres --timeout=180s
	$(KUBECTL) -n $(NS) rollout status deployment/orders --timeout=180s

seed: ## Create a few products (ignores ones that already exist)
	@for p in '{"name":"Keyboard","price":49.90,"stock":100000}' \
	          '{"name":"Mouse","price":19.90,"stock":100000}' \
	          '{"name":"Monitor","price":189.00,"stock":100000}'; do \
	  curl -s -o /dev/null -w "POST /products -> %{http_code}\n" -X POST localhost:8000/products \
	    -H 'content-type: application/json' -d "$$p"; \
	done

traffic: seed ## Send steady traffic (DURATION seconds, default 300) so rate-based alerts can fire
	@echo "Sending traffic to localhost:8000 for $(DURATION)s (Ctrl-C to stop)..."
	@end=$$(( $$(date +%s) + $(DURATION) )); \
	while [ $$(date +%s) -lt $$end ]; do \
	  curl -s -o /dev/null localhost:8000/products; \
	  curl -s -o /dev/null localhost:8000/products/1; \
	  curl -s -o /dev/null -X POST localhost:8000/orders -H 'content-type: application/json' \
	    -d '{"product_id":1,"quantity":1}'; \
	  sleep 0.2; \
	done

chaos-errors: ## Make ERROR_RATE (default 0.5) of requests fail with 500 on every pod
	@k8s/chaos.sh '{"error_rate": $(ERROR_RATE)}'

chaos-latency: ## Add LATENCY_MS (default 1500) of latency to every request on every pod
	@k8s/chaos.sh '{"latency_ms": $(LATENCY_MS)}'

chaos-leak: ## Leak LEAK_KB (default 2048) per request until pods are OOM-killed
	@k8s/chaos.sh '{"leak_kb_per_request": $(LEAK_KB)}'

chaos-db-down: ## Simulate a database outage (pods turn unready)
	@k8s/chaos.sh '{"db_down": true}'

chaos-reset: ## Clear all faults on every pod
	@k8s/chaos.sh reset

status: ## Show pods, chaos state per pod and firing alerts
	@echo "== Pods ($(NS))"; $(KUBECTL) -n $(NS) get pods -o wide
	@echo; echo "== Chaos"; k8s/chaos.sh status || true
	@echo; echo "== Alerts (Prometheus)"
	@curl -s localhost:9090/api/v1/alerts | python3 -c 'import json, sys; \
	alerts = [a for a in json.load(sys.stdin)["data"]["alerts"] if a["labels"].get("alertname") != "Watchdog"]; \
	print("\n".join("  %-8s %-22s %s" % (a["state"], a["labels"]["alertname"], a["annotations"].get("summary", "")) for a in alerts) or "  none")' \
	  2>/dev/null || echo "  Prometheus not reachable on localhost:9090"

# --- Phase 3: the OpsPilot agent ------------------------------------------------------------

agent-up: tools agent-secret agent-image agent-load monitoring agent-deploy ## Build and deploy the AI agent (needs .env) and route alerts to it
	@echo ""
	@echo "  Agent UI      http://localhost:8080  (if the port isn't mapped: make agent-ui)"
	@echo ""

agent-secret: ## Create/update the agent Secret from .env (values are never printed)
	@python3 scripts/env_to_secret.py .env opspilot-agent-env $(NS) $(AGENT_ENV_KEYS) \
	  | $(KUBECTL) apply -f - >/dev/null

agent-image:
	docker build -t $(AGENT_IMAGE) services/agent

agent-load:
	kind load docker-image $(AGENT_IMAGE) --name $(CLUSTER)

agent-deploy:
	@existed=$$($(KUBECTL) -n $(NS) get deployment opspilot-agent -o name 2>/dev/null); \
	$(KUBECTL) apply -k k8s/monitoring && \
	$(KUBECTL) apply -k k8s/agent && \
	if [ -n "$$existed" ]; then $(KUBECTL) -n $(NS) rollout restart deployment/opspilot-agent; fi
	$(KUBECTL) -n $(NS) rollout status deployment/opspilot-agent --timeout=180s

agent-logs: ## Follow the agent's logs
	$(KUBECTL) -n $(NS) logs -f deployment/opspilot-agent

agent-ui: ## Open the agent UI on localhost:8080 (port-forward; Ctrl-C to stop)
	@curl -s -o /dev/null localhost:8080/health 2>/dev/null \
	  && echo "already reachable: http://localhost:8080" \
	  || { echo "http://localhost:8080  (Ctrl-C to stop)"; $(KUBECTL) -n $(NS) port-forward svc/opspilot-agent 8080:8080; }

investigate: ## Investigate an alert now: make investigate ALERT=HighErrorRate
	@test -n "$(ALERT)" || { echo "usage: make investigate ALERT=<AlertName>"; exit 2; }
	@$(KUBECTL) -n $(NS) exec deployment/opspilot-agent -- python -m app.cli "$(ALERT)"

urls: ## Print the local URLs
	@echo ""
	@echo "  Orders API    http://localhost:8000      (docs: http://localhost:8000/docs)"
	@echo "  Grafana       http://localhost:3000      (admin / opspilot) -> dashboard 'OpsPilot · Orders service'"
	@echo "  Prometheus    http://localhost:9090/alerts"
	@echo ""
