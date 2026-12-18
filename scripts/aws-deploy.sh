#!/usr/bin/env bash
# Deploy a release whose images are already in ECR (pushed by CI) to the k3s node, over SSM.
#
#   scripts/aws-deploy.sh <image-tag>
#
# Reads AWS_REGION, AWS_DEPLOY_BUCKET and ECR_REGISTRY from the environment (GitHub repository
# variables in CI; `make aws-deploy` fills them from terraform output). AWS_INSTANCE_ID is optional:
# without it the running instance tagged Name=opspilot-k3s is used, so replacing the instance
# needs no change in GitHub.
# Steps: check both images exist -> build the bundle -> upload it to S3 -> SSM Run Command
# downloads it on the node and runs deploy-remote.sh. Nothing is built here.
set -euo pipefail

tag="${1:?usage: aws-deploy.sh <image-tag>}"
: "${AWS_REGION:?}" "${AWS_DEPLOY_BUCKET:?}" "${ECR_REGISTRY:?}"
if [ -z "${AWS_INSTANCE_ID:-}" ]; then
  AWS_INSTANCE_ID=$(aws ec2 describe-instances --region "$AWS_REGION" \
    --filters "Name=tag:Name,Values=${AWS_INSTANCE_NAME:-opspilot-k3s}" Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].InstanceId' --output text)
  case "$AWS_INSTANCE_ID" in
    i-*[[:space:]]*) echo "more than one running opspilot-k3s instance: $AWS_INSTANCE_ID" >&2; exit 1 ;;
    i-*) ;;
    *) echo "no running instance tagged Name=${AWS_INSTANCE_NAME:-opspilot-k3s}" >&2; exit 1 ;;
  esac
fi
root="$(cd "$(dirname "$0")/.." && pwd)"
# Tags are git SHAs (hex) or simple names; refuse anything that could break the remote script.
[[ "$tag" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "invalid tag: $tag" >&2; exit 1; }

for repo in opspilot-orders opspilot-agent; do
  aws ecr describe-images --region "$AWS_REGION" --repository-name "$repo" \
    --image-ids imageTag="$tag" --query 'imageDetails[0].imageTags[0]' --output text >/dev/null \
    || { echo "image $repo:$tag is not in ECR (CI pushes images on every push to main)" >&2; exit 1; }
done

bundle=$(mktemp -d)/opspilot-$tag.tar.gz
"$root/scripts/aws-bundle.sh" "$ECR_REGISTRY" "$tag" "$AWS_REGION" "$bundle"
key="bundles/$tag.tar.gz"
aws s3 cp "$bundle" "s3://$AWS_DEPLOY_BUCKET/$key" --region "$AWS_REGION" --only-show-errors
rm -rf "$(dirname "$bundle")"
echo "uploaded s3://$AWS_DEPLOY_BUCKET/$key"

echo "deploying $tag to $AWS_INSTANCE_ID ..."
"$root/scripts/aws-ssm.sh" "$AWS_INSTANCE_ID" "$AWS_REGION" 1200 <<REMOTE
set -euo pipefail
release=/opt/opspilot/releases/$tag
rm -rf "\$release" && mkdir -p "\$release"
aws s3 cp "s3://$AWS_DEPLOY_BUCKET/$key" /tmp/opspilot-bundle.tar.gz --region "$AWS_REGION" --only-show-errors
tar -xzf /tmp/opspilot-bundle.tar.gz -C "\$release" && rm -f /tmp/opspilot-bundle.tar.gz
ln -sfn "\$release" /opt/opspilot/current
"\$release/deploy-remote.sh"
REMOTE
