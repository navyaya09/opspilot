#!/usr/bin/env bash
# Run a shell script on the OpsPilot node via SSM Run Command (no SSH) and print its output.
#
#   echo 'kubectl get pods -A' | scripts/aws-ssm.sh <instance-id> <region> [timeout-seconds]
#
# The script comes from stdin. It runs as root with KUBECONFIG pointing at k3s. Never put secret
# values in it: SSM keeps command text in its history. Exits non-zero if the command fails.
set -euo pipefail

instance="${1:?usage: aws-ssm.sh <instance-id> <region> [timeout-seconds] < script}"
region="${2:?usage: aws-ssm.sh <instance-id> <region> [timeout-seconds] < script}"
timeout="${3:-600}"

body="$(cat)"
marker=OPSPILOT_SCRIPT_EOF
if grep -qx "$marker" <<<"$body"; then echo "script contains the line $marker" >&2; exit 1; fi
# AWS-RunShellScript runs commands with /bin/sh (dash). Save the script to a file and run it with
# bash, stdin closed (so nothing in it can swallow the rest of the script).
script="f=\$(mktemp /tmp/opspilot-ssm.XXXXXX)
cat > \"\$f\" <<'$marker'
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
# Use the node's IAM role (instance profile). If Systems Manager's Default Host Management is on
# in the account, the agent hands commands its own credentials file instead; ignore it.
unset AWS_SHARED_CREDENTIALS_FILE
$body
$marker
bash \"\$f\" </dev/null
rc=\$?
rm -f \"\$f\"
exit \$rc"
params=$(python3 -c 'import json, sys; print(json.dumps({"commands": [sys.stdin.read()], "executionTimeout": [sys.argv[1]]}))' "$timeout" <<<"$script")

command_id=$(aws ssm send-command \
  --region "$region" \
  --instance-ids "$instance" \
  --document-name AWS-RunShellScript \
  --comment "opspilot" \
  --parameters "$params" \
  --query Command.CommandId --output text)

deadline=$(( $(date +%s) + timeout + 120 ))
status=Pending
while :; do
  sleep 3
  status=$(aws ssm get-command-invocation --region "$region" --command-id "$command_id" \
    --instance-id "$instance" --query Status --output text 2>/dev/null || echo Pending)
  case "$status" in
    Pending|InProgress|Delayed) ;;
    *) break ;;
  esac
  if [ "$(date +%s)" -gt "$deadline" ]; then
    echo "timed out waiting for SSM command $command_id" >&2
    exit 1
  fi
done

aws ssm get-command-invocation --region "$region" --command-id "$command_id" --instance-id "$instance" \
  --query '[StandardOutputContent, StandardErrorContent]' --output json \
  | python3 -c 'import json, sys
out, err = json.load(sys.stdin)
sys.stdout.write(out)
if err.strip():
    sys.stderr.write(err)'

if [ "$status" != "Success" ]; then
  echo "SSM command $command_id finished with status: $status" >&2
  exit 1
fi
