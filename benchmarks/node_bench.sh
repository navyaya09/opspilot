# Benchmark operations that run ON the EC2 node (as root, via SSM). benchmarks/run_benchmark.py
# sends this file with a leading `set -- <command> [args]` line, like scripts/aws-ops.sh does.
#
#   state                   one JSON document: node time, OpsPilot alerts, latest incidents, health
#   inject <fault>          errors | latency | db_down | leak | oom | bad_image | bad_config
#   reset [restart]         clear faults, restore the orders Deployment, optionally restart it
#   investigate <alert>     manual investigation (the agent's /investigate), prints a short JSON
#   export <id> <chunk>     incident <id> with its evidence, gzip + base64, in 20 000-char chunks
#
# Fault injection uses the same mechanisms as the make targets: the chaos API inside each orders
# process (k8s/chaos.sh), or an ordinary bad rollout (`kubectl set image` / `kubectl set env`).
# The agent sees none of this; it only gets alerts, metrics, logs and Kubernetes state.
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
NS=opspilot
CURRENT=/opt/opspilot/current
# shellcheck source=/dev/null
source "$CURRENT/release.env" # TAG, REGISTRY
RELEASE_IMAGE="$REGISTRY/opspilot-orders:$TAG"
MISSING_IMAGE="$REGISTRY/opspilot-orders:does-not-exist"

chaos() { CONTEXT=default NS="$NS" "$CURRENT/chaos.sh" "$1"; }
now() { date -u +%s.%N; }

case "${1:?command}" in
  state)
    chaos_status=$(chaos status 2>&1 || true)
    CHAOS_STATUS="$chaos_status" RELEASE_IMAGE="$RELEASE_IMAGE" python3 - <<'PY'
import json, os, subprocess, time

def kubectl(*args):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=True).stdout

def raw(path):
    try:
        return json.loads(kubectl("get", "--raw", path))
    except Exception as exc:
        return {"error": type(exc).__name__}

alerts = raw("/api/v1/namespaces/monitoring/services/kube-prometheus-stack-prometheus:9090/proxy/api/v1/alerts")
alerts = [
    {"name": a["labels"]["alertname"], "state": a["state"], "active_at": a.get("activeAt"),
     "pod": a["labels"].get("pod"), "deployment": a["labels"].get("deployment")}
    for a in (alerts.get("data", {}).get("alerts", []) if isinstance(alerts, dict) else [])
    if a["labels"].get("team") == "opspilot"
]
incidents = raw("/api/v1/namespaces/opspilot/services/opspilot-agent:8080/proxy/incidents?limit=15")
if isinstance(incidents, dict):  # agent unreachable
    incidents = []

deployments = {
    d["metadata"]["name"]: {
        "desired": d["spec"]["replicas"],
        "updated": d["status"].get("updatedReplicas", 0),
        "ready": d["status"].get("readyReplicas", 0),
        "available": d["status"].get("availableReplicas", 0),
        "total": d["status"].get("replicas", 0),
        "image": d["spec"]["template"]["spec"]["containers"][0]["image"],
        "env": [e["name"] for e in d["spec"]["template"]["spec"]["containers"][0].get("env", [])],
    }
    for d in json.loads(kubectl("-n", "opspilot", "get", "deployments", "-o", "json"))["items"]
}
pods = [
    {
        "name": p["metadata"]["name"],
        "app": p["metadata"]["labels"].get("app.kubernetes.io/name"),
        "phase": p["status"].get("phase"),
        "ready": all(c.get("ready") for c in p["status"].get("containerStatuses", [{}])),
        "restarts": sum(c.get("restartCount", 0) for c in p["status"].get("containerStatuses", [])),
        "deleting": "deletionTimestamp" in p["metadata"],
    }
    for p in json.loads(kubectl("-n", "opspilot", "get", "pods", "-o", "json"))["items"]
]
chaos_lines = [l for l in os.environ["CHAOS_STATUS"].splitlines() if "faults:" in l]
orders = deployments.get("orders", {})
problems = []
for name, d in deployments.items():
    if not (d["desired"] == d["updated"] == d["ready"] == d["available"] == d["total"]):
        problems.append(f"deployment {name} not settled: {d}")
if orders.get("image") != os.environ["RELEASE_IMAGE"]:
    problems.append(f"orders image is {orders.get('image')}")
if "LOG_LEVEL" in orders.get("env", []):
    problems.append("orders has a LOG_LEVEL override")
for p in pods:
    if p["deleting"] or p["phase"] != "Running" or not p["ready"]:
        problems.append(f"pod {p['name']} {p['phase']} ready={p['ready']} deleting={p['deleting']}")
    elif p["app"] == "orders" and p["restarts"]:
        problems.append(f"pod {p['name']} has {p['restarts']} restarts")
if not chaos_lines or any("faults: none" not in l for l in chaos_lines):
    problems.append("chaos active or unknown: " + "; ".join(chaos_lines))
for a in alerts:
    problems.append(f"alert {a['name']} {a['state']}")

print(json.dumps({"node_time": time.time(), "alerts": alerts, "incidents": incidents,
                  "healthy": not problems, "problems": problems}))
PY
    ;;

  inject)
    fault="${2:?fault}"
    case "$fault" in
      errors)     chaos '{"error_rate": 0.5}' >/dev/null ;;
      latency)    chaos '{"latency_ms": 1500}' >/dev/null ;;
      db_down)    chaos '{"db_down": true}' >/dev/null ;;
      leak)       chaos '{"leak_kb_per_request": 16}' >/dev/null ;;   # slow: MemoryGrowing, no OOM for ~25 min
      oom)        chaos '{"leak_kb_per_request": 2048}' >/dev/null ;; # fast: OOMKilled within seconds
      bad_image)  kubectl -n "$NS" set image deployment/orders orders="$MISSING_IMAGE" >/dev/null ;;
      bad_config) kubectl -n "$NS" set env deployment/orders LOG_LEVEL=VERBOSE >/dev/null ;;
      *) echo "unknown fault: $fault" >&2; exit 2 ;;
    esac
    echo "{\"fault\": \"$fault\", \"injected_at\": $(now)}"
    ;;

  reset)
    chaos reset >/dev/null 2>&1 || true
    image=$(kubectl -n "$NS" get deployment orders -o jsonpath='{.spec.template.spec.containers[0].image}')
    if [ "$image" != "$RELEASE_IMAGE" ]; then
      kubectl -n "$NS" set image deployment/orders orders="$RELEASE_IMAGE" >/dev/null
    fi
    if [ -n "$(kubectl -n "$NS" get deployment orders -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="LOG_LEVEL")].name}')" ]; then
      kubectl -n "$NS" set env deployment/orders LOG_LEVEL- >/dev/null
    fi
    kubectl -n "$NS" rollout status deployment/orders --timeout=300s >/dev/null
    restarts=$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=orders -o jsonpath='{range .items[*]}{.status.containerStatuses[0].restartCount}{"\n"}{end}' | awk '{s += $1} END {print s + 0}')
    # A restart gives fresh processes (leaked memory back, restart counters at zero, so
    # PodRestarting resolves instead of lingering for its 10-minute window).
    if [ "${2:-}" = restart ] || [ "$restarts" -gt 0 ]; then
      kubectl -n "$NS" rollout restart deployment/orders >/dev/null
      kubectl -n "$NS" rollout status deployment/orders --timeout=300s >/dev/null
    fi
    echo "{\"reset_at\": $(now), \"restarted\": $([ "${2:-}" = restart ] || [ "$restarts" -gt 0 ] && echo true || echo false)}"
    ;;

  investigate)
    alert="${2:?alert name}"
    started=$(now)
    body=$(python3 -c 'import json, sys; print(json.dumps({"alert": sys.argv[1]}))' "$alert")
    curl -s -m 290 -X POST http://127.0.0.1:30880/investigate -H 'content-type: application/json' -d "$body" \
      | STARTED="$started" python3 -c 'import json, os, sys
d = json.load(sys.stdin)
print(json.dumps({"id": d.get("id"), "status": d.get("status"), "requested_at": float(os.environ["STARTED"])}))'
    ;;

  export)
    python3 - "${2:?incident id}" "${3:-0}" <<'PY'
import base64, gzip, subprocess, sys
incident_id, chunk = int(sys.argv[1]), int(sys.argv[2])
raw = subprocess.run(
    ["kubectl", "get", "--raw", f"/api/v1/namespaces/opspilot/services/opspilot-agent:8080/proxy/incidents/{incident_id}"],
    capture_output=True, check=True,
).stdout
blob = base64.b64encode(gzip.compress(raw, mtime=0)).decode()
size = 20000
print(f"chunks {(len(blob) + size - 1) // size}")
print(blob[chunk * size:(chunk + 1) * size])
PY
    ;;

  *)
    echo "unknown command: $1" >&2
    exit 2
    ;;
esac
