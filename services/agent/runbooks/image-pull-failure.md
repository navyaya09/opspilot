# Image pull failure after a deploy

Category: `image_pull_failure`
Typical alerts: ImagePullFailing, ServiceNotReady

## Symptoms
- A new pod stays in `Pending` with its container waiting: `ErrImagePull`, then
  `ImagePullBackOff`. It never starts, so it has no logs and no restarts.
- Warning events on the pod: `Failed to pull image "<registry>/<name>:<tag>"`, `not found`,
  `manifest unknown`, `unauthorized` or `no basic auth credentials`, followed by `BackOff`.
- The rollout is stuck: the deployment has an extra, never-ready pod. With a rolling update that
  keeps old pods until new ones are ready, the previous version keeps serving, so error rate and
  latency stay normal.

## How to confirm
1. `kubectl -n opspilot describe pod <pod>`: the Events section shows the exact image reference
   and the registry's error.
2. Check that the tag exists in the registry (for ECR: `aws ecr describe-images
   --repository-name <repo> --image-ids imageTag=<tag>`).
3. `not found` / `manifest unknown` means a wrong name or tag (typo, image never pushed, build
   failed). `unauthorized` / `no basic auth credentials` means an expired or missing pull secret.

## Not this runbook if
- The container starts and then exits with an error -> config-error.md
- The container was OOMKilled -> oom-crash-loop.md

## Fix
- Roll back to the last working image: `kubectl -n opspilot rollout undo deployment/orders`.
- Deploy a tag that exists (build and push it first), or fix the image reference.
- For authentication errors, refresh the pull secret (on the AWS node:
  `opspilot-ecr-refresh`).
