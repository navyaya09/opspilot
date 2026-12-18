# Operations that run ON the EC2 node through SSM. scripts/aws-ops.sh sends this file with a
# leading `set -- <command> [args]` line, so changes here take effect without a redeploy.
#
#   status                  release, pods, chaos state, firing alerts, latest incidents
#   chaos <json|reset|status>  chaos on every orders pod (same helper as kind: k8s/chaos.sh)
#   traffic <seconds>       seed products, then send steady traffic in the background
#   traffic-stop            stop the background traffic
#   grafana-password        print Grafana's admin password (only `make aws-grafana-password` asks)
#   investigate <alert>     run an investigation now, like `make investigate` on kind
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
NS=opspilot
CURRENT=/opt/opspilot/current
ORDERS=http://127.0.0.1:30080

# Prometheus and the agent through the API server's service proxy: no extra ports involved.
svc_get() { kubectl get --raw "/api/v1/namespaces/$1/services/$2/proxy$3"; }

case "${1:-status}" in
  status)
    echo "== Release: $(sed -n 's/^TAG=//p' "$CURRENT/release.env" 2>/dev/null || echo 'none deployed')"
    echo; echo "== Pods ($NS)"
    kubectl -n "$NS" get pods -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[*].ready,STATUS:.status.phase,RESTARTS:.status.containerStatuses[*].restartCount,IMAGE:.spec.containers[*].image' \
      | sed -E 's#[0-9]+\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/##; s#(:[0-9a-f]{12})[0-9a-f]{28}#\1#g'
    echo; echo "== Monitoring"
    kubectl -n monitoring get pods --no-headers | awk '{split($2, r, "/"); total++; if (r[1] == r[2] && $3 == "Running") ok++}
      END {printf "  %d/%d pods ready\n", ok, total}'
    echo; echo "== Chaos"
    if [ -x "$CURRENT/chaos.sh" ]; then CONTEXT=default NS="$NS" "$CURRENT/chaos.sh" status 2>&1 || true; else echo "  no release deployed"; fi
    echo; echo "== Alerts (Prometheus)"
    svc_get monitoring kube-prometheus-stack-prometheus:9090 /api/v1/alerts 2>/dev/null | python3 2>/dev/null -c 'import json, sys
alerts = [a for a in json.load(sys.stdin)["data"]["alerts"] if a["labels"].get("alertname") != "Watchdog"]
print("\n".join("  %-8s %-22s %s" % (a["state"], a["labels"]["alertname"], a["annotations"].get("summary", "")) for a in alerts) or "  none")' \
      || echo "  Prometheus not reachable"
    echo; echo "== Incidents (agent, latest 5)"
    svc_get "$NS" opspilot-agent:8080 "/incidents?limit=5" 2>/dev/null | python3 2>/dev/null -c 'import json, sys
rows = json.load(sys.stdin)
for i in rows:
    conf = "%.0f%%" % (100 * i["confidence"]) if i["confidence"] is not None else "-"
    print("  #%-3s %-17s %-10s %-22s %5s  %s" % (i["id"], i["alert_name"], i["status"], i["root_cause_category"] or "-", conf, (i["created_at"] or "")[:19]))
print("  none") if not rows else None' \
      || echo "  agent not reachable"
    ;;

  chaos)
    CONTEXT=default NS="$NS" "$CURRENT/chaos.sh" "${2:?chaos needs a JSON config, reset or status}"
    ;;

  traffic)
    duration="${2:-300}"
    for p in '{"name":"Keyboard","price":49.90,"stock":100000}' \
             '{"name":"Mouse","price":19.90,"stock":100000}' \
             '{"name":"Monitor","price":189.00,"stock":100000}'; do
      curl -s -o /dev/null -w "POST /products -> %{http_code}\n" -X POST "$ORDERS/products" \
        -H 'content-type: application/json' -d "$p"
    done
    systemctl stop opspilot-traffic 2>/dev/null || true
    systemd-run --quiet --collect --unit opspilot-traffic --property=RuntimeMaxSec="$duration" \
      bash -c "while :; do
        curl -s -o /dev/null $ORDERS/products
        curl -s -o /dev/null $ORDERS/products/1
        curl -s -o /dev/null -X POST $ORDERS/orders -H 'content-type: application/json' -d '{\"product_id\":1,\"quantity\":1}'
        sleep 0.2
      done"
    echo "sending traffic to orders for ${duration}s on the node (stop: make aws-traffic-stop)"
    ;;

  traffic-stop)
    systemctl stop opspilot-traffic 2>/dev/null && echo "traffic stopped" || echo "no traffic running"
    ;;

  grafana-password)
    kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d
    ;;

  investigate)
    kubectl -n "$NS" exec deployment/opspilot-agent -- python -m app.cli "${2:?investigate needs an alert name}"
    ;;

  *)
    echo "unknown command: $1" >&2
    exit 2
    ;;
esac
