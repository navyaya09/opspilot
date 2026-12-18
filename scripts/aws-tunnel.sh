#!/usr/bin/env bash
# Open SSM port-forwarding sessions from this Mac to the services' NodePorts on the EC2 node.
# No inbound ports are open on the instance: the Session Manager plugin tunnels over HTTPS.
#
#   scripts/aws-tunnel.sh <instance-id> <region>        (Ctrl-C closes every tunnel)
#
# Local ports default to 8000/3000/8080/9090; override with ORDERS_PORT, GRAFANA_PORT,
# AGENT_PORT and PROMETHEUS_PORT (for example when the kind cluster already uses them).
set -euo pipefail  # macOS bash 3.2 compatible

instance="${1:?usage: aws-tunnel.sh <instance-id> <region>}"
region="${2:?usage: aws-tunnel.sh <instance-id> <region>}"
command -v session-manager-plugin >/dev/null \
  || { echo "install the Session Manager plugin: brew install --cask session-manager-plugin" >&2; exit 1; }

# name  local-port                  node-port
tunnels="orders     ${ORDERS_PORT:-8000}     30080
grafana    ${GRAFANA_PORT:-3000}    30300
agent      ${AGENT_PORT:-8080}      30880
prometheus ${PROMETHEUS_PORT:-9090} 30090"

pids=()
cleanup() { kill ${pids[@]+"${pids[@]}"} 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

while read -r name local remote; do
  if lsof -nP -iTCP:"$local" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "port $local is already in use (kind?); set $(echo "$name" | tr a-z A-Z)_PORT=<free port>" >&2
    exit 1
  fi
  aws ssm start-session --region "$region" --target "$instance" \
    --document-name AWS-StartPortForwardingSession \
    --parameters "portNumber=$remote,localPortNumber=$local" >/dev/null &
  pids+=($!)
done <<<"$tunnels"

sleep 4
echo ""
while read -r name local _; do
  case "$name" in
    orders)     echo "  Orders API    http://localhost:$local   (docs: /docs)" ;;
    grafana)    echo "  Grafana       http://localhost:$local   (admin / password: make aws-grafana-password)" ;;
    agent)      echo "  Agent UI      http://localhost:$local" ;;
    prometheus) echo "  Prometheus    http://localhost:$local/alerts" ;;
  esac
done <<<"$tunnels"
echo ""
echo "Tunnels open through SSM (Ctrl-C to close)."
wait
