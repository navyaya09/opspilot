#!/usr/bin/env bash
# Runs ON the EC2 node (as root, via SSM Run Command) from an unpacked deploy bundle.
# scripts/aws-deploy.sh uploads the bundle to S3 and starts this; never run it on your Mac.
#
# Bundle contents (built by scripts/aws-bundle.sh):
#   release.env       TAG, REGISTRY, REGION, KPS_VERSION
#   app.yaml          k8s/overlays/aws rendered with the ECR image names for TAG
#   monitoring.yaml   k8s/monitoring rendered (ServiceMonitor, alerts, Grafana dashboard)
#   values.yaml       kube-prometheus-stack values (shared with kind)
#   values-aws.yaml   AWS overrides
#   chaos.sh          the chaos helper, so `make aws-chaos-*` can run it here
#
# Secret values are generated or fetched here and piped straight into kubectl: they never
# appear in arguments, in this script's output, or in the SSM command text.
set -euo pipefail

cd "$(dirname "$0")"
# shellcheck source=/dev/null
source ./release.env
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
export HOME="${HOME:-/root}" # helm keeps its repository cache under $HOME
NS=opspilot
MON_NS=monitoring

log() { echo "[$(date -u +%H:%M:%S)] $*"; }

log "release $TAG"

# 1. k3s is up (after a reboot it can take a little while)
for _ in $(seq 1 60); do kubectl get --raw /readyz >/dev/null 2>&1 && break; sleep 5; done
kubectl wait --for=condition=Ready node --all --timeout=300s >/dev/null

# 2. Namespaces (app.yaml also declares opspilot, with labels)
for ns in "$NS" "$MON_NS"; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
done

# 3. App secrets: random on the first deploy, kept afterwards (Postgres stores the password in
#    its volume on first start, so it must not change).
if ! kubectl -n "$NS" get secret opspilot-secrets >/dev/null 2>&1; then
  python3 - <<'PY' | kubectl apply -f - >/dev/null
import json, secrets
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
    "metadata": {"name": "opspilot-secrets", "namespace": "opspilot",
                 "labels": {"app.kubernetes.io/part-of": "opspilot"}},
    "stringData": {
        "POSTGRES_USER": "opspilot",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(24),
        "POSTGRES_DB": "orders",
        "CHAOS_TOKEN": secrets.token_urlsafe(24),
    },
}))
PY
  log "created opspilot-secrets with random values"
fi

if ! kubectl -n "$MON_NS" get secret grafana-admin >/dev/null 2>&1; then
  python3 - <<'PY' | kubectl apply -f - >/dev/null
import json, secrets
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
    "metadata": {"name": "grafana-admin", "namespace": "monitoring"},
    "stringData": {"admin-user": "admin", "admin-password": secrets.token_urlsafe(18)},
}))
PY
  log "created grafana-admin with a random password"
fi

# 4. ECR pull secret (a timer refreshes it every 6h; refresh now so new images can be pulled)
/usr/local/bin/opspilot-ecr-refresh
log "refreshed ecr-pull"

# 5. Agent secrets from SSM Parameter Store /opspilot/agent/* (written by `make aws-secrets`)
python3 - "$REGION" <<'PY' | kubectl apply -f - >/dev/null
import json, subprocess, sys

out = subprocess.run(
    ["aws", "ssm", "get-parameters-by-path", "--region", sys.argv[1], "--path", "/opspilot/agent/",
     "--recursive", "--with-decryption", "--output", "json"],
    check=True, capture_output=True, text=True,
).stdout
values = {p["Name"].rsplit("/", 1)[1]: p["Value"] for p in json.loads(out)["Parameters"]}
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
    "metadata": {"name": "opspilot-agent-env", "namespace": "opspilot",
                 "labels": {"app.kubernetes.io/part-of": "opspilot"}},
    "stringData": values,
}))
print("agent secret keys: " + (", ".join(sorted(values)) or "(none: run make aws-secrets)"), file=sys.stderr)
PY

# 6. Monitoring stack. Skipped when this chart version and these values are already deployed.
values_sum=$(cat values.yaml values-aws.yaml | sha256sum | cut -c1-16)
current=$(kubectl -n "$MON_NS" get configmap opspilot-kps-release -o jsonpath='{.data.release}' 2>/dev/null || true)
if [ "$current" != "$KPS_VERSION/$values_sum" ]; then
  log "installing kube-prometheus-stack $KPS_VERSION (this takes a few minutes the first time)"
  helm repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
  helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
    --version "$KPS_VERSION" --namespace "$MON_NS" \
    -f values.yaml -f values-aws.yaml --wait --timeout 10m >/dev/null
  kubectl -n "$MON_NS" create configmap opspilot-kps-release --from-literal=release="$KPS_VERSION/$values_sum" \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null
else
  log "kube-prometheus-stack $KPS_VERSION already up to date"
fi
kubectl apply -f monitoring.yaml >/dev/null
log "applied ServiceMonitor, alerts and dashboard"

# 7. The application. Images are tagged with the git SHA, so a new release changes the pod
#    template and Kubernetes rolls the pods; re-deploying the same tag changes nothing.
kubectl apply -f app.yaml >/dev/null
log "applied app manifests"
for d in postgres orders opspilot-agent; do
  kubectl -n "$NS" rollout status "deployment/$d" --timeout=300s
done

# Keep the last 5 releases on disk
ls -1dt /opt/opspilot/releases/*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf

log "deployed $TAG"
kubectl -n "$NS" get pods -o wide
