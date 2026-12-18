#!/usr/bin/env bash
# Send a chaos command to EVERY orders pod. Chaos state lives inside each process, so going
# through the Service would only reach one replica at random.
#
#   k8s/chaos.sh '{"error_rate": 0.5}'   set faults (replaces the previous config)
#   k8s/chaos.sh reset                   clear all faults and free leaked memory
#   k8s/chaos.sh status                  show each pod's chaos state
#
# The request is made from inside each pod with the pod's own CHAOS_TOKEN, so the token never
# appears on the command line or leaves the cluster.
set -euo pipefail

NS="${NS:-opspilot}"
CONTEXT="${CONTEXT:-kind-opspilot}"
command="${1:?usage: chaos.sh '<json config>' | reset | status}"

pods=$(kubectl --context "$CONTEXT" -n "$NS" get pods -l app.kubernetes.io/name=orders \
  --field-selector=status.phase=Running -o name)
[ -n "$pods" ] || { echo "no running orders pods in namespace $NS" >&2; exit 1; }

for pod in $pods; do
  printf '%-32s ' "${pod#pod/}"
  kubectl --context "$CONTEXT" -n "$NS" exec -i "$pod" -c orders -- python - "$command" <<'PY'
import json, os, sys, urllib.error, urllib.request

command = sys.argv[1]
if command == "status":
    method, body = "GET", None
elif command == "reset":
    method, body = "DELETE", None
else:
    method, body = "POST", command.encode()

request = urllib.request.Request(
    "http://127.0.0.1:8000/admin/chaos",
    data=body,
    method=method,
    headers={"X-Chaos-Token": os.environ["CHAOS_TOKEN"], "content-type": "application/json"},
)
try:
    with urllib.request.urlopen(request, timeout=5) as response:
        state = json.load(response)
except urllib.error.HTTPError as err:
    print(f"HTTP {err.code}: {err.read().decode()}")
    sys.exit(1)

faults = ", ".join(state["active_faults"]) or "none"
config = {k: state[k] for k in ("latency_ms", "error_rate", "leak_kb_per_request", "db_down")}
print(f"faults: {faults:<28} leaked: {state['leaked_kb']} KiB  {json.dumps(config)}")
PY
done
