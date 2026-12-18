#!/usr/bin/env bash
# Build the deploy bundle for one release: rendered manifests + Helm values + the remote script.
#
#   scripts/aws-bundle.sh <ecr-registry> <image-tag> <region> <out.tar.gz>
#
# Contains no secrets: those are created on the node (see k8s/overlays/aws/deploy-remote.sh).
# Needs kubectl (its built-in kustomize); GitHub's ubuntu runners have it.
set -euo pipefail

registry="${1:?usage: aws-bundle.sh <ecr-registry> <image-tag> <region> <out.tar.gz>}"
tag="${2:?missing image tag}"
region="${3:?missing region}"
out="${4:?missing output path}"

root="$(cd "$(dirname "$0")/.." && pwd)"
kps_version=$(awk '$1 == "KPS_VERSION" {print $3}' "$root/Makefile")
[ -n "$kps_version" ] || { echo "KPS_VERSION not found in Makefile" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

kubectl kustomize --load-restrictor LoadRestrictionsNone "$root/k8s/overlays/aws" \
  | sed -e "s#__ECR_REGISTRY__#${registry}#g" -e "s#__IMAGE_TAG__#${tag}#g" > "$work/app.yaml"
if grep -q '__ECR_REGISTRY__\|__IMAGE_TAG__' "$work/app.yaml"; then
  echo "unreplaced placeholder in app.yaml" >&2; exit 1
fi
kubectl kustomize "$root/k8s/monitoring" > "$work/monitoring.yaml"

cp "$root/k8s/monitoring/values.yaml" "$work/values.yaml"
cp "$root/k8s/overlays/aws/values-aws.yaml" "$work/values-aws.yaml"
cp "$root/k8s/overlays/aws/deploy-remote.sh" "$work/deploy-remote.sh"
cp "$root/k8s/chaos.sh" "$work/chaos.sh"
chmod +x "$work/deploy-remote.sh" "$work/chaos.sh"
printf 'TAG=%s\nREGISTRY=%s\nREGION=%s\nKPS_VERSION=%s\n' "$tag" "$registry" "$region" "$kps_version" > "$work/release.env"

COPYFILE_DISABLE=1 tar --no-xattrs -czf "$out" -C "$work" .
echo "bundle $out ($(du -h "$out" | cut -f1)) for tag $tag"
