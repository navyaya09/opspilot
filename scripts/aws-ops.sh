#!/usr/bin/env bash
# Run one of the node operations in k8s/overlays/aws/node-ops.sh on the EC2 node, over SSM.
#
#   scripts/aws-ops.sh status
#   scripts/aws-ops.sh chaos '{"error_rate": 0.5}'
#
# Instance and region come from terraform output (scripts/aws-env.sh).
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
eval "$("$root/scripts/aws-env.sh")"
{
  printf 'set --'; printf ' %q' "$@"; printf '\n'
  cat "$root/k8s/overlays/aws/node-ops.sh"
} | "$root/scripts/aws-ssm.sh" "$AWS_INSTANCE_ID" "$AWS_REGION" "${OPS_TIMEOUT:-300}"
