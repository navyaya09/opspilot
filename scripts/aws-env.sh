#!/usr/bin/env bash
# Print `export` lines with the (non-secret) AWS settings from Terraform's outputs, for
# `eval "$(scripts/aws-env.sh)"`. Variables already set in the environment win.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
terraform -chdir="$root/infra/terraform" output -json | python3 -c '
import json, os, sys
out = {k: v["value"] for k, v in json.load(sys.stdin).items()}
for var, key in [("AWS_REGION", "region"), ("AWS_INSTANCE_ID", "instance_id"),
                 ("AWS_DEPLOY_BUCKET", "deploy_bucket"), ("ECR_REGISTRY", "ecr_registry")]:
    if key not in out:
        sys.exit("terraform output %s missing: has infra/terraform been applied?" % key)
    print("export %s=%s" % (var, os.environ.get(var) or out[key]))
'
